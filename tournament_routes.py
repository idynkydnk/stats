"""Browser and iPhone scorecards and opt-in live spectator links."""
from contextlib import closing
from functools import wraps
import secrets

from flask import abort, flash, jsonify, redirect, render_template, request, session, url_for

from account_lifecycle import AccountBusy
from doubles_division import default_division
from draft_tournament import BEACH_LINEUP, schedule_text
from game_locations import CATALOG, game_location
from private_accounts import connect_data
from tournament_sharing import init_sharing, link_token, live_card
from tournament_store import CardChanged, change_event, create_event, event_list, linked_event, read_card


def register_tournaments(app, service):
    site_path = service._stats_db_path()
    init_sharing(site_path)

    def owner():
        return session['username']

    def preset():
        return BEACH_LINEUP if owner().casefold() == 'kyle' else []

    def directory():
        # Use the same account-scoped history as game entry, without a recent
        # limit. A tournament can have a location before its first score.
        with closing(connect_data(site_path)) as conn:
            events = event_list(conn, owner())
            places = [venue['place'] for venue in CATALOG['venues']]
            places.extend(service._game_location_form_context()['locations'])
            places.extend(event['location'] for event in events)
            if conn.execute("SELECT 1 FROM sqlite_master WHERE name='tournaments'").fetchone():
                places.extend(row[0] for row in conn.execute('SELECT DISTINCT location FROM tournaments'))
        labels = {}
        for place in places:
            label = game_location(place, historical=False)
            if label:
                labels.setdefault(label.casefold(), label)
        return dict(events=events, preset=preset(), locations=sorted(labels.values(), key=str.casefold))

    def token():
        if not session.get('tournament_csrf'):
            session['tournament_csrf'] = secrets.token_urlsafe(32)
        return session['tournament_csrf']

    def protected(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not session.get('logged_in') or not session.get('username'):
                if request.path.startswith('/api/'):
                    return jsonify(error='Sign in to manage tournaments.'), 401
                return redirect(url_for('login', next=request.path))
            # The private account middleware has already validated bearer tokens.
            if request.method == 'POST' and not request.headers.get('Authorization', '').startswith('Bearer '):
                csrf = request.headers.get('X-Tournament-CSRF') or request.form.get('csrf_token', '')
                if not csrf or not secrets.compare_digest(csrf.encode(), token().encode()):
                    return jsonify(error='Refresh the scorecard before saving.'), 400
            try:
                response = app.make_response(view(*args, **kwargs))
            except ValueError as exc:
                status = 409 if isinstance(exc, CardChanged) else 400
                if (request.path.startswith('/api/') or request.headers.get('X-Scorecard')
                        or request.accept_mimetypes.best == 'application/json'):
                    return jsonify(error=str(exc)), status
                if request.method == 'GET':
                    abort(409, description=str(exc))
                flash(str(exc), 'error')
                return redirect(request.path)
            response.headers['Cache-Control'] = 'private, no-store'
            return response
        return wrapped

    def body():
        if request.is_json:
            values = request.get_json(silent=True)
            if not isinstance(values, dict):
                raise ValueError('Enter tournament details.')
            return values
        return dict(request.form, players=request.form.getlist('players'))

    def create():
        with closing(connect_data(site_path)) as conn, conn:
            return create_event(conn, owner(), body())

    def card_for(ident, entry=None):
        if request.method == 'POST' and entry is None:
            entry = body()
        action = entry.get('action') if entry is not None else None
        with closing(connect_data(site_path)) as conn, conn:
            if entry is not None and action not in ('share', 'unshare'):
                card, change = change_event(conn, owner(), ident, entry)
            else:
                conn.execute('BEGIN')
                card, change = read_card(conn, owner(), ident), None
        if not card:
            abort(404)
        if change:
            action, game_id, removed_players = change
            if action == 'Added':
                card['added_game_id'] = game_id
            service.clear_stats_cache()
            service.log_activity(f'{action} tournament game', target='doubles_game', target_id=game_id,
                                 summary=f"{card['name']} · {card['day']}")
            try:
                if removed_players:
                    from stat_functions import recompute_players_after_delete
                    from ios_api import record_deletion
                    recompute_players_after_delete(removed_players)
                    record_deletion('doubles_game', game_id)
                else:
                    service._remember_game_location(card['location'])
                service.update_kobs()
            except Exception:
                app.logger.exception('Could not refresh derived game data after tournament save')
        card['schedule'] = schedule_text(card)
        # Sharing is independent of the score version, including an Add Game
        # form already open on a second device.
        grant = link_token(site_path, owner(), ident, action)
        base = (app.config.get('SITE_BASE_URL') or request.url_root).rstrip('/')
        card['share_url'] = base + url_for('tournament_public', token=grant) if grant else None
        return card

    @app.get('/tournament/live/<token>')
    def tournament_public(token):
        try:
            card = live_card(site_path, token, session.get('username') or '', request.args.get('since'))
        except AccountBusy:
            return '', 503
        if card is None:
            response = app.make_response((render_template('tournament_public.html', card=None), 404))
        elif not card:
            response = app.make_response(('', 204))
        elif 'since' in request.args:
            response = app.make_response(render_template('partials/tournament_public.html', card=card))
        else:
            response = app.make_response(render_template('tournament_public.html', card=card))
        response.headers['Cache-Control'] = 'private, no-store'
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['X-Robots-Tag'] = 'noindex, nofollow, noarchive'
        return response

    @app.route('/api/tournaments/draft', methods=['GET', 'POST'])
    @protected
    def api_tournament_events():
        if request.method == 'POST':
            card = create()
            return jsonify(dict(card, schedule=schedule_text(card))), 201
        return jsonify(directory())

    @app.route('/api/tournaments/draft/<ident>', methods=['GET', 'POST'])
    @protected
    def api_tournament_card(ident):
        return jsonify(card_for(ident))

    @app.route('/tournaments/new/', methods=['GET', 'POST'])
    @protected
    def tournament_new():
        values = {}
        if request.method == 'GET' and request.args.get('repeat'):
            previous = card_for(request.args['repeat'])
            values = {k: previous[k] for k in ('name', 'location', 'buy_in', 'division', 'players')}
        if request.method == 'POST':
            try:
                return redirect(url_for('tournament_detail', ident=create()['id']))
            except ValueError as exc:
                flash(str(exc), 'error')
                values = body()
        players = service.entry_player_names(
            site_path, service.all_players_ordered_for_doubles(current_username=owner()),
            owner(), service.is_admin(owner()))
        return render_template('tournament_new.html', values=values, **directory(),
                               roster=players, day=service.stats_today().isoformat(),
                               division=default_division(owner()), csrf=token())

    @app.route('/tournaments/<ident>/', methods=['GET', 'POST'])
    @protected
    def tournament_detail(ident):
        card = card_for(ident)
        if request.headers.get('X-Scorecard'):
            return render_template('partials/tournament_card.html', card=card, csrf=token())
        if request.method == 'POST':
            return redirect(url_for('tournament_detail', ident=ident))
        return render_template('tournament_detail.html', card=card, csrf=token())

    @app.route('/tournaments/<ident>/add/', methods=['GET', 'POST'])
    @protected
    def tournament_add_game(ident):
        entry = dict(body(), action='add') if request.method == 'POST' else None
        card = card_for(ident, entry)
        remaining = [game for game in card['games'] if not game['game_id']]
        # The last save opens on the championship. Revisiting a finished
        # entry form still jumps straight to the full stat tables.
        anchor = 'totals' if card['complete'] and not entry else None
        if not card['complete'] and not remaining:
            anchor = 'draft'
        back = url_for('tournament_detail', ident=ident, _anchor=anchor)
        if entry and request.accept_mimetypes.best == 'application/json':
            game = next(g for g in card['games'] if g['game_id'] == card['added_game_id'])
            receipt = dict(title=game['heading'],
                           winners=' & '.join(game['winner']), losers=' & '.join(game['loser']),
                           winner_score=max(game['a'], game['b']), loser_score=min(game['a'], game['b']),
                           location=card['location'], comment=game['comment'])
            return jsonify(saved_game=receipt, version=card['version'], remaining=remaining,
                           stage=card['stage'], played=card['played'], back=back)
        if entry or not remaining:
            return redirect(back)
        return render_template('add_game.html', tournament=card, remaining=remaining,
                               scorecard_url=back, csrf=token(), players=card['players'],
                               form_action=request.path, year=card['day'][:4], games=[], saved_game=None,
                               doubles_division=card['division'])

    @app.before_request
    def edit_linked_game_on_card():
        # Generic doubles editors can change partners, delete earlier rounds,
        # or reverse a semifinal while its placement games are still recorded.
        if request.endpoint not in {'update', 'delete_game', 'api_doubles_update', 'api_doubles_delete',
                                    'api_delete_games'} or not session.get('logged_in'):
            return
        if request.endpoint == 'api_delete_games':
            data = request.get_json(silent=True) or {}
            if data.get('game_type', 'doubles') != 'doubles':
                return
            ids = data.get('game_ids', [])
        else:
            ids = [request.view_args.get('game_id', request.view_args.get('id'))]
        with closing(connect_data(site_path)) as conn:
            for game_id in ids:
                ident = linked_event(conn, game_id)
                if not ident:
                    continue
                message = 'Edit or clear this game in Tournaments so the playoff bracket stays correct.'
                if request.path.startswith('/api/'):
                    return jsonify(error=message), 409
                flash(message)
                if conn.execute('SELECT 1 FROM draft_events WHERE id=? AND owner=?', (ident, owner())).fetchone():
                    return redirect(url_for('tournament_detail', ident=ident, _anchor=f'game-{game_id}'))
                return redirect(url_for('tournaments'))
