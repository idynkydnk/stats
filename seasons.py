"""Cross-device seasons with a public directory of shared, read-only seasons."""
from contextlib import closing, contextmanager
from functools import wraps
import re
import secrets
import sqlite3
from urllib.parse import urlencode
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from flask import Response, abort, current_app, flash, has_request_context, jsonify, redirect, render_template, request, session, url_for

from season_stats import AWARDS_EXPLANATION, MINIMUM_EXPLANATION, season_results, season_status
from season_visuals import preview_version, season_date, season_share_image, season_theme
from stats_date_filter import validate_date_range

ENDPOINTS = {'seasons_list', 'season_create', 'season_detail', 'season_edit', 'season_delete',
             'season_share', 'season_public', 'season_preview_image', 'api_seasons', 'api_season', 'api_season_share', 'api_shared_season'}


def available_seasons():
    """Lightweight season choices using the directory's visibility rules."""
    return current_app.extensions['season_access']['choices']()


@contextmanager
def read_available_season(season_id):
    """Recheck access for previews, queued generation, and remakes."""
    if not isinstance(season_id, str):
        raise ValueError('Choose an available season.')
    with current_app.extensions['season_access']['read'](season_id=season_id, optional=True) as season:
        if season is None:
            raise ValueError('This season is no longer available. Choose another season or no season.')
        yield season


def available_season_results(season_id):
    with read_available_season(season_id) as season:
        return season, season_results(current_app.extensions['season_access']['site_path'], season)


def validate_season(body):
    if not isinstance(body, dict):
        raise ValueError('Enter the season details.')
    name = body.get('name')
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
        raise ValueError('Give the season a name of 1–80 characters.')
    start, end = body.get('start_date', ''), body.get('end_date', '')
    if not validate_date_range(start, end):
        raise ValueError('Choose both a start day and an end day.')
    mode = body.get('minimum_mode', 'automatic')
    if not isinstance(mode, str) or mode not in {'automatic', 'fixed'}:
        raise ValueError('Choose automatic or fixed minimum games.')
    minimum = None
    if mode == 'fixed':
        raw = body.get('minimum_games')
        if isinstance(raw, bool) or not re.fullmatch(r'[0-9]{1,6}', str(raw)) or not 1 <= int(raw) <= 100000:
            raise ValueError('Minimum games must be a whole number from 1 to 100,000.')
        minimum = int(raw)
    timezone = body.get('timezone') or 'America/Los_Angeles'
    try:
        ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        raise ValueError('Choose a valid time zone.') from None
    return dict(name=name.strip(), start_date=start, end_date=end, minimum_games=minimum, timezone=timezone)


def register_seasons(app, service):
    app.add_template_filter(season_date, 'season_date')
    app.jinja_env.globals['season_theme'] = season_theme
    site_path = service._stats_db_path()
    with sqlite3.connect(site_path) as conn:
        conn.execute('''CREATE TABLE IF NOT EXISTS seasons (
            id TEXT PRIMARY KEY, owner TEXT NOT NULL COLLATE NOCASE,
            name TEXT NOT NULL, start_date TEXT NOT NULL, end_date TEXT NOT NULL,
            minimum_games INTEGER, timezone TEXT NOT NULL,
            share_token TEXT UNIQUE, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CHECK(minimum_games IS NULL OR minimum_games >= 1), CHECK(start_date <= end_date)
        )''')
        conn.execute('CREATE INDEX IF NOT EXISTS seasons_owner ON seasons(owner, start_date)')

    def username():
        return session.get('username') if has_request_context() and session.get('logged_in') else None

    def csrf_token():
        if not session.get('season_csrf'):
            session['season_csrf'] = secrets.token_urlsafe(32)
        return session['season_csrf']

    def require_csrf():
        # Bearer identity is validated by the existing account middleware.
        if request.headers.get('Authorization', '').startswith('Bearer '):
            return
        supplied = request.headers.get('X-Season-CSRF') or request.form.get('csrf_token', '')
        if not supplied or not secrets.compare_digest(supplied, session.get('season_csrf', '')):
            abort(400, description='This form expired. Reload the page and try again.')

    def authenticated(fn):
        @wraps(fn)
        def wrapped(*args, **kwargs):
            if not username():
                if request.path.startswith('/api/'):
                    return jsonify(error='Sign in to manage your seasons.'), 401
                return redirect(url_for('login', next=request.path))
            if request.method not in {'GET', 'HEAD'}:
                require_csrf()
            return fn(*args, **kwargs)
        return wrapped

    def public_reads(fn):
        """Browsing is public; every mutation still needs identity and CSRF."""
        protected = authenticated(fn)
        @wraps(fn)
        def wrapped(*args, **kwargs):
            return fn(*args, **kwargs) if request.method in {'GET', 'HEAD'} else protected(*args, **kwargs)
        return wrapped

    def rows(query, params=()):
        with closing(sqlite3.connect(site_path)) as conn:
            conn.row_factory = sqlite3.Row
            return [dict(r) for r in conn.execute(query, params)]

    def owned(season_id):
        result = rows('SELECT * FROM seasons WHERE id=? AND owner=? COLLATE NOCASE', (season_id, username()))
        if not result:
            abort(404)
        return result[0]

    def is_owner(season):
        return season['owner'].casefold() == (username() or '').casefold()

    @contextmanager
    def reading(season_id=None, token=None, optional=False):
        from account_lifecycle import AccountBusy, account_lock
        from content_safety import restricted_authors

        def lookup():
            result = rows('''SELECT s.* FROM seasons s JOIN site_users u ON u.username=s.owner COLLATE NOCASE
                             WHERE u.active=1 AND ''' + ('s.share_token=?' if token else 's.id=?'),
                          (token or season_id,))
            if not result:
                return None
            season = result[0]
            if season['owner'].casefold() in restricted_authors(username() or ''):
                return None
            return season if season['share_token'] or (not token and is_owner(season)) else None

        def unavailable():
            if optional:
                return
            abort(401 if not username() and not token and request.path.startswith('/api/') else 404)

        season = lookup()
        if season is None:
            unavailable()
            yield None
            return
        try:
            # Recheck permissions under the owner's lock, including during deletion.
            with account_lock(site_path, season['owner']):
                current = lookup()
                if current is None:
                    unavailable()
                yield current
        except AccountBusy:
            abort(409, description='This season is being updated. Please try again in a moment.')

    def public_data(season, owner=False):
        data = {key: season[key] for key in ('id', 'name', 'start_date', 'end_date', 'minimum_games', 'timezone')}
        data.update(status=season_status(season), minimum_mode='automatic' if season['minimum_games'] is None else 'fixed')
        data.update(can_manage=owner, owner=season['owner'])
        data['share_url'] = url_for('season_public', token=season['share_token'], _external=True) if season['share_token'] else None
        return data

    def payload(season, owner=False, with_player=False):
        results = season_results(site_path, season,
                                 request.args.get('player') if with_player else None,
                                 request.args.get('group') if with_player else None)
        if results is None:
            abort(404)
        return dict(season=public_data(season, owner), **results,
                    minimum_explanation=MINIMUM_EXPLANATION, awards_explanation=AWARDS_EXPLANATION)

    def entries():
        return rows('''SELECT s.id FROM seasons s JOIN site_users u ON u.username=s.owner COLLATE NOCASE
                          WHERE u.active=1 AND (s.share_token IS NOT NULL OR s.owner=? COLLATE NOCASE)
                          ORDER BY s.start_date DESC, s.created_at DESC''', (username(),))

    def choices():
        result = []
        for entry in entries():
            with reading(season_id=entry['id'], optional=True) as season:
                if season is not None:
                    result.append(public_data(season, is_owner(season)))
        return result

    def recap_results(owner, game_keys, *, public_only):
        """Read only the creator's seasons, with the same checks as the directory."""
        result = []
        candidates = rows('''SELECT id FROM seasons WHERE owner=? COLLATE NOCASE
                             AND (share_token IS NOT NULL OR owner=? COLLATE NOCASE)
                             ORDER BY start_date DESC, created_at DESC, id''',
                          (owner, None if public_only else username()))
        for entry in candidates:
            with reading(season_id=entry['id'], optional=True) as season:
                if not season or (public_only and not season['share_token']):
                    continue
                standings = season_results(site_path, season, recap_keys=game_keys)
                if standings:
                    result.append(dict(season, status=season_status(season), groups=standings['groups']))
        return result

    app.extensions['season_access'] = dict(read=reading, choices=choices, site_path=site_path,
                                           recap_results=recap_results)

    def library():
        seasons = []
        champions = []
        for entry in entries():
            with reading(season_id=entry['id'], optional=True) as season:
                if season is None:
                    continue
                seasons.append(public_data(season, is_owner(season)))
                if season_status(season) == 'Completed':
                    for group in season_results(site_path, season)['groups']:
                        for champion in group['champions']:
                            champions.append(dict(season_id=season['id'], season_name=season['name'],
                                                  start_date=season['start_date'], end_date=season['end_date'],
                                                  group_id=group['id'], group_title=group['title'], **champion))
        return dict(seasons=seasons, champions=champions)

    def save(body, existing=None):
        # Editing dates or minimums does not change the account, link, or time zone.
        body = dict(body) if isinstance(body, dict) else body
        if existing and isinstance(body, dict):
            body['timezone'] = existing['timezone']
        values = validate_season(body)
        season_id = existing['id'] if existing else secrets.token_hex(16)
        with sqlite3.connect(site_path) as conn:
            if existing:
                conn.execute('''UPDATE seasons SET name=:name, start_date=:start_date, end_date=:end_date,
                    minimum_games=:minimum_games, updated_at=CURRENT_TIMESTAMP WHERE id=:id AND owner=:owner''',
                    dict(values, id=season_id, owner=username()))
            else:
                conn.execute('''INSERT INTO seasons (id,owner,name,start_date,end_date,minimum_games,timezone)
                    VALUES (:id,:owner,:name,:start_date,:end_date,:minimum_games,:timezone)''',
                    dict(values, id=season_id, owner=username()))
        return owned(season_id)

    def delete(season):
        with sqlite3.connect(site_path) as conn:
            conn.execute('DELETE FROM seasons WHERE id=? AND owner=? COLLATE NOCASE', (season['id'], username()))

    def share(season, enabled):
        token = (season['share_token'] or secrets.token_urlsafe(32)) if enabled else None
        with sqlite3.connect(site_path) as conn:
            conn.execute('UPDATE seasons SET share_token=? WHERE id=? AND owner=? COLLATE NOCASE', (token, season['id'], username()))
        return owned(season['id'])

    @app.after_request
    def season_headers(response):
        if request.endpoint in ENDPOINTS:
            response.headers['Cache-Control'] = 'no-store'
            response.headers['Referrer-Policy'] = 'no-referrer'
            response.headers['X-Robots-Tag'] = 'noindex, nofollow'
        return response

    @app.route('/api/seasons', methods=['GET', 'POST'])
    @public_reads
    def api_seasons():
        if request.method in {'GET', 'HEAD'}:
            return jsonify(library())
        try:
            season = save(request.get_json(silent=True))
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        return jsonify(payload(season, owner=True)), 201

    @app.get('/api/seasons/shared/<token>')
    def api_shared_season(token):
        # Resolve a live share token on every read, including player lookups.
        with reading(token=token) as season:
            return jsonify(payload(season, with_player=True))

    @app.route('/api/seasons/<season_id>', methods=['GET', 'PUT', 'DELETE'])
    @public_reads
    def api_season(season_id):
        if request.method in {'GET', 'HEAD'}:
            with reading(season_id=season_id) as season:
                return jsonify(payload(season, owner=is_owner(season), with_player=True))
        season = owned(season_id)
        if request.method == 'DELETE':
            delete(season)
            return jsonify(ok=True)
        if request.method == 'PUT':
            try:
                season = save(request.get_json(silent=True), season)
            except ValueError as exc:
                return jsonify(error=str(exc)), 400
        return jsonify(payload(season, owner=True, with_player=True))

    @app.route('/api/seasons/<season_id>/share', methods=['POST', 'DELETE'])
    @authenticated
    def api_season_share(season_id):
        return jsonify(season=public_data(share(owned(season_id), request.method == 'POST'), True))

    @app.get('/seasons/')
    def seasons_list():
        return render_template('seasons.html', **library())

    def editor(existing=None):
        values = public_data(existing, True) if existing else dict(name='', start_date='', end_date='', minimum_mode='automatic', minimum_games=1)
        error = None
        if request.method == 'POST':
            values = request.form.to_dict()
            values.setdefault('timezone', session.get('timezone') or 'America/Los_Angeles')
            try:
                saved = save(values, existing)
            except ValueError as exc:
                error = str(exc)
            else:
                return redirect(url_for('season_detail', season_id=saved['id'],
                                        group=request.form.get('group') or None))
        cancel_url = (url_for('season_detail', season_id=existing['id'], group=request.values.get('group') or None)
                      if existing else url_for('seasons_list'))
        return render_template('season_form.html', values=values, season=existing, editing=bool(existing), error=error,
                               cancel_url=cancel_url, season_back_url=cancel_url,
                               season_back_label='Back to season' if existing else 'Seasons',
                               csrf_token=csrf_token(), minimum_explanation=MINIMUM_EXPLANATION), 400 if error else 200

    @app.route('/seasons/new/', methods=['GET', 'POST'])
    @authenticated
    def season_create():
        return editor()

    @app.route('/seasons/<season_id>/edit/', methods=['GET', 'POST'])
    @authenticated
    def season_edit(season_id):
        return editor(owned(season_id))

    @app.post('/seasons/<season_id>/delete/')
    @authenticated
    def season_delete(season_id):
        delete(owned(season_id))
        flash('Season deleted. Your game records are unchanged.', 'success')
        return redirect(url_for('seasons_list'))

    @app.post('/seasons/<season_id>/share/')
    @authenticated
    def season_share(season_id):
        share(owned(season_id), request.form.get('action') != 'stop')
        return redirect(url_for('season_detail', season_id=season_id,
                                group=request.form.get('group') or None, sharing='1'))

    def show(season, is_owner):
        data = payload(season, owner=is_owner, with_player=True)
        selected = next((group['id'] for group in data['groups'] if group['id'] == request.args.get('group')),
                        data['groups'][0]['id'] if data['groups'] else '')
        player_back_url = request.path + '?' + urlencode({'group': selected})
        back_url = player_back_url if data.get('player') else url_for('seasons_list')
        version = preview_version(season)
        preview_url = (url_for('season_preview_image', token=season['share_token'], v=version, _external=True)
                       if season['share_token'] else None)
        share_url = (url_for('season_public', token=season['share_token'], preview=version, _external=True)
                     if season['share_token'] else None)
        return render_template('season_detail.html', **data, is_owner=is_owner,
                               selected_group=selected, season_back_url=back_url,
                               season_back_label='Back to season' if data.get('player') else 'Seasons',
                               csrf_token=csrf_token() if is_owner else None,
                               detail_url=request.path, share_preview_url=share_url,
                               share_preview_version=version,
                               og_image_url=preview_url, og_image_type='image/png', og_type='website',
                               og_image_alt=season['name'] + ' season emblem',
                               og_description=f"{season_date(season['start_date'])} – {season_date(season['end_date'])}. "
                                              'Follow the season standings, player stats, and awards.')

    @app.get('/seasons/<season_id>/')
    def season_detail(season_id):
        with reading(season_id=season_id) as season:
            return show(season, is_owner(season))

    @app.get('/season/s/<token>/')
    def season_public(token):
        with reading(token=token) as season:
            return show(season, False)

    @app.get('/season/s/<token>/image.png')
    def season_preview_image(token):
        # Recheck sharing and account access before serving even a cached image.
        with reading(token=token) as season:
            return Response(season_share_image(season['name'], season['start_date'], season['end_date'], season['id']),
                            mimetype='image/png')
