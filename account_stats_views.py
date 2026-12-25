"""Selected databases are combined for browsing only; writes keep their owner."""
import os
from contextlib import contextmanager, closing
from pathlib import Path
import secrets
import sqlite3
import tempfile
from urllib.parse import urlencode, urlsplit, parse_qsl
from time_display import stats_today

from flask import abort, current_app, flash, g, has_request_context, jsonify, redirect, render_template, request, session, url_for
from itsdangerous import BadSignature, URLSafeSerializer
from account_names import database_display_names
from shared_game_copies import independently_entered_duplicates, shared_game_links

GAME_TABLES = ('games', 'vollis_games', 'other_games')
SOURCE_ID_STRIDE = 1 << 32
PERSONAL_WEB_ENDPOINTS = {
    'review_2026',
    'index', 'stats', 'stats_default', 'stats_by_date', 'games', 'games_default',
    'vollis_stats', 'vollis_stats_default', 'vollis_games', 'vollis_games_default',
    'other_stats', 'other_stats_default', 'other_games', 'other_games_default',
    'other_games_by_name', 'player_stats', 'vollis_player_stats', 'other_player_stats',
    'single_game_stats', 'single_game_stats_with_year', 'volleyball_stats',
    'volleyball_stats_default', 'volleyball_player_stats', 'game_name_stats',
    'game_name_stats_with_year', 'player_game_stats', 'player_list',
    'login', 'logout', 'static', 'add_game', 'add_vollis_game', 'add_other_game',
    'edit_stats', 'edit_games', 'edit_games_default', 'edit_vollis_games',
    'edit_vollis_games_default', 'edit_other_games', 'edit_other_games_default',
    'update', 'update_vollis_game', 'update_other_game', 'delete_game',
    'delete_vollis_game', 'delete_other_game', 'add_player', 'edit_player',
    'get_players', 'get_vollis_players', 'get_other_players',
    'api_delete_games', 'api_delete_player',
}
BROWSE_ENDPOINTS = {
    'api_years', 'api_doubles_stats', 'api_doubles_player', 'api_doubles_list',
    'api_doubles_get', 'api_vollis_stats', 'api_vollis_player', 'api_vollis_list',
    'api_vollis_get', 'api_other_stats', 'api_other_player', 'api_other_list',
    'api_other_get', 'api_other_game_types', 'api_volleyball_stats', 'api_players', 'api_player_profile',
    'api_search_all_players', 'api_doubles_players', 'api_vollis_players',
    'get_other_game_players',
} | (PERSONAL_WEB_ENDPOINTS - {
    'login', 'logout', 'static', 'add_game', 'add_vollis_game', 'add_other_game',
    'edit_stats', 'edit_games', 'edit_games_default', 'edit_vollis_games',
    'edit_vollis_games_default', 'edit_other_games', 'edit_other_games_default',
    'update', 'update_vollis_game', 'update_other_game', 'delete_game',
    'delete_vollis_game', 'delete_other_game', 'add_player', 'edit_player',
    'get_players', 'get_vollis_players', 'get_other_players', 'api_delete_games', 'api_delete_player',
})


def init_stats_views(path):
    with sqlite3.connect(path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        columns = {row[1] for row in conn.execute('PRAGMA table_info(private_accounts)')}
        if 'share_stats' not in columns:
            conn.execute('ALTER TABLE private_accounts ADD COLUMN share_stats INTEGER NOT NULL DEFAULT 0')
        conn.execute('''CREATE TABLE IF NOT EXISTS account_stats_sources (
            viewer TEXT NOT NULL COLLATE NOCASE,
            owner TEXT NOT NULL COLLATE NOCASE,
            enabled INTEGER NOT NULL DEFAULT 1,
            PRIMARY KEY(viewer, owner)
        )''')
        from migrations.enable_existing_stats_sources import migrate
        migrate(conn)


def _has_saved_games(path):
    """Check the owner's own history without provisioning a missing database."""
    try:
        with closing(sqlite3.connect(Path(path).absolute().as_uri() + '?mode=ro', uri=True, timeout=0.2)) as conn:
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            return any(conn.execute(f'SELECT 1 FROM {table} LIMIT 1').fetchone()
                       for table in GAME_TABLES if table in tables)
    except sqlite3.Error:
        # A missing or unavailable account must not break everyone else's list.
        return False


def sources_for_user(path, username, admin=False, *, selected_only=False, review_owners=()):
    """Resolve authorization before preferences; never accept client database paths."""
    from private_accounts import account_for_user
    if not username:
        return []
    own = account_for_user(path, username)
    with sqlite3.connect(path) as conn:
        conn.row_factory = sqlite3.Row
        display_names = database_display_names(conn)
        selected = {r['owner'].casefold(): bool(r['enabled']) for r in conn.execute(
            'SELECT owner, enabled FROM account_stats_sources WHERE viewer=?', (username,))}
        rows = conn.execute('''SELECT a.rowid AS source_number, a.* FROM private_accounts a
            JOIN site_users u ON u.username=a.username COLLATE NOCASE WHERE u.active=1
            ORDER BY a.username COLLATE NOCASE''').fetchall()
    from content_safety import restricted_authors
    restricted = restricted_authors(username)
    sources = []
    if username.casefold() == 'kyle':
        # Keep the own-stats control even when disabled to prevent a KT fallback.
        sources.append(dict(owner='kyle', title='My stats (KT Stats)', enabled=selected.get('kyle', True),
                            number=0, account_id=None))
    if own and 'kyle' not in restricted:
        sources.append(dict(owner='kyle', title='KT Stats', enabled=selected.get('kyle', bool(own['show_starter_stats'])), number=1, account_id=None))
    # A Florida recap also needs KT when the viewer disabled it in ordinary
    # stats. Keep the override request-local, including for Kyle's own toggle.
    if 'kyle' in review_owners:
        for source in sources:
            if not source['enabled']:
                source.update(enabled=True, review_only=True)
    for row in rows:
        owner = row['username']
        if owner.casefold() in restricted:
            continue
        if owner.casefold() == username.casefold():
            continue
        if not admin and not row['share_stats']:
            continue
        enabled = selected.get(owner.casefold(), False)
        review_only = not enabled and owner.casefold() in review_owners
        # Ordinary stats requests only need to open selected personal databases.
        if selected_only and not (enabled or review_only):
            continue
        source = dict(owner=owner, title=display_names[owner.casefold()] + "’s stats", enabled=enabled,
                      number=row['source_number'] + 1, account_id=row['id'])
        if review_only:
            source.update(enabled=True, review_only=True)
        if _has_saved_games(_database_path(path, source)):
            sources.append(source)
    return sources


def _includes_own_stats(sources):
    # Namespace zero represents the viewer's database. Accounts without an
    # explicit own-source choice keep the existing always-included behavior.
    return next((source['enabled'] for source in sources if source.get('number') == 0), True)


def _selected_databases(site_path, own_path, sources):
    databases = [(own_path, 0)] if _includes_own_stats(sources) else []
    return databases + [(_database_path(site_path, source), source['number'])
                        for source in sources if source['enabled'] and source.get('number') != 0]


def _needs_stats_snapshot(sources):
    return not _includes_own_stats(sources) or any(
        source['enabled'] and source.get('number') != 0 for source in sources)


def _database_path(site_path, source):
    # Browsing never creates somebody else's missing database.
    if source['account_id'] is None:
        return site_path
    root = Path(os.environ.get('STATS_PRIVATE_DATA_DIR') or str(Path(site_path).resolve().parent / 'private_data'))
    return str(root / (source['account_id'] + '.db'))


def recap_authors_for_viewer(site_path):
    """Personal recap directories include the owner and optionally KT Stats."""
    if not session.get('logged_in'):
        return {'kyle'}
    account = getattr(g, 'private_account', None)
    if not account:
        return None
    username = account['username']
    authors = {username.casefold()}
    if any(source['owner'].casefold() == 'kyle' and source['enabled']
           for source in sources_for_user(site_path, username, selected_only=True)):
        authors.add('kyle')
    return authors


def may_read_private_profile_fields():
    """Contact details and birthdays belong to the database owner, not a share link."""
    if (not has_request_context() or not session.get('logged_in')
            or getattr(g, 'stats_shared_read_only', False)):
        return False
    username = (session.get('username') or '').casefold()
    account = getattr(g, 'private_account', None)
    if account:
        return bool(getattr(g, 'private_database', None)) and account['username'].casefold() == username
    # A legacy login without a personal database is not the public archive's
    # owner. Admin privileges likewise do not grant another owner's details.
    return username == 'kyle'


def build_stats_view(site_path, own_path, sources):
    """Ephemeral data-only snapshot. External IDs cannot collide with owned IDs."""
    from private_accounts import DATA_TABLES
    fd, snapshot = tempfile.mkstemp(prefix='stats-view-', suffix='.db')
    os.close(fd)  # mkstemp uses 0600; no identity tables are copied.
    try:
        with closing(sqlite3.connect('file:' + str(site_path) + '?mode=ro', uri=True)) as schema, closing(sqlite3.connect(snapshot)) as target, target:
            for name, ddl in schema.execute("SELECT name, sql FROM sqlite_master WHERE type='table'"):
                if name in DATA_TABLES and ddl:
                    target.execute(ddl)
            from other_game_outcomes import ensure_other_game_outcome_column
            ensure_other_game_outcome_column(target)
            from mobile_game_sync import ensure_receipts
            ensure_receipts(target)
            # Owner first: their player metadata wins when names overlap.
            databases = _selected_databases(site_path, own_path, sources)
            names = set()
            shared_games = set()
            unlinked_games = {table: [] for table in GAME_TABLES}
            for priority, (path, namespace) in enumerate(databases):
                if not Path(path).is_file():
                    continue
                with closing(sqlite3.connect('file:' + str(path) + '?mode=ro', uri=True)) as source:
                    source.row_factory = sqlite3.Row
                    source.execute('BEGIN')
                    game_links = shared_game_links(source)
                    if namespace == 0 and source.execute("SELECT 1 FROM sqlite_master WHERE name='mobile_game_receipts'").fetchone():
                        target.executemany('INSERT INTO mobile_game_receipts VALUES (?, ?, ?, ?, ?)',
                                           source.execute('SELECT owner, client_id, kind, payload_hash, game_id FROM mobile_game_receipts'))
                    # Custom 1v1 names follow the same selected sources as games.
                    if source.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='one_on_one_formats'").fetchone():
                        target.execute('CREATE TABLE IF NOT EXISTS one_on_one_formats (name_key TEXT PRIMARY KEY, name TEXT NOT NULL)')
                        target.executemany('INSERT OR IGNORE INTO one_on_one_formats VALUES (?, ?)',
                                           source.execute('SELECT name_key, name FROM one_on_one_formats'))
                    for table in (*GAME_TABLES, 'players'):
                        dest_cols = {r[1] for r in target.execute('PRAGMA table_info("' + table + '")')}
                        if not dest_cols or not source.execute("SELECT 1 FROM sqlite_master WHERE name=? AND type='table'", (table,)).fetchone():
                            continue
                        cols = [r[1] for r in source.execute('PRAGMA table_info("' + table + '")') if r[1] in dest_cols]
                        quoted = ','.join('"' + c + '"' for c in cols)
                        insert = 'INSERT INTO "' + table + '" (' + quoted + ') VALUES (' + ','.join('?' for _ in cols) + ')'
                        batch = []
                        for row in source.execute('SELECT ' + quoted + ' FROM "' + table + '"'):
                            values = dict(row)
                            if table in GAME_TABLES:
                                shared_id = game_links.get((table, values.get('id')))
                                if shared_id:
                                    identity = (table, shared_id)
                                    if identity in shared_games:
                                        continue
                                    shared_games.add(identity)
                            if table == 'players':
                                name = (values.get('full_name') or '').strip().casefold()
                                if name in names:
                                    continue
                                names.add(name)
                                if namespace:
                                    # Selected foreign databases share sports profiles,
                                    # never their owners' private contact details.
                                    for field in ('email', 'date_of_birth'):
                                        if field in values:
                                            values[field] = None
                            if namespace and values.get('id') is not None:
                                if not 0 < values['id'] < SOURCE_ID_STRIDE:
                                    raise ValueError('Game ID outside supported range')
                                values['id'] += namespace * SOURCE_ID_STRIDE
                            if table in GAME_TABLES and not shared_id and len(databases) > 1:
                                unlinked_games[table].append((priority, values))
                            batch.append([values[c] for c in cols])
                            if len(batch) == 500:
                                target.executemany(insert, batch)
                                batch.clear()
                        if batch:
                            target.executemany(insert, batch)
            # Collapse only the disposable browse view. Owned IDs and mobile
            # receipts survive, so each account can still edit/sync its copy.
            for table, records in unlinked_games.items():
                if records:
                    target.executemany(f'DELETE FROM {table} WHERE id=?',
                                       ((game_id,) for game_id in independently_entered_duplicates(table, records)))
        return snapshot
    except BaseException:
        os.unlink(snapshot)
        raise


@contextmanager
def selected_stats_context():
    """Read selected sources briefly without changing the owner's AI assets or writes."""
    settings = current_app.extensions.get('stats_view_sources') if has_request_context() else None
    username = session.get('username') if has_request_context() else None
    if not settings or not username:
        yield
        return
    from private_accounts import private_database
    site_path, is_admin = settings
    sources = sources_for_user(site_path, username, is_admin(username), selected_only=True)
    if not _needs_stats_snapshot(sources):
        yield
        return
    snapshot = build_stats_view(site_path, private_database() or site_path, sources)
    previous = g.get('stats_view_database')
    g.stats_view_database = snapshot
    try:
        yield
    finally:
        if previous is None:
            g.pop('stats_view_database', None)
        else:
            g.stats_view_database = previous
        os.unlink(snapshot)


def register_stats_views(app, service, site_path):
    from stats_response_cache import StatsResponseCache, RESPONSE_ENDPOINTS, local_cache_directory
    from doubles_division import active_doubles_division
    response_cache = StatsResponseCache(
        app.config.get('STATS_RESPONSE_CACHE_DIR') or
        os.environ.get('STATS_RESPONSE_CACHE_DIR') or local_cache_directory(site_path, app.secret_key))
    app.extensions['stats_response_cache'] = response_cache
    from prepared_pages import PreparedPages, PAGE_ENDPOINTS
    page_cache = PreparedPages(response_cache.directory)
    app.extensions['stats_page_cache'] = page_cache
    from shared_calculations import SharedCalculations
    app.extensions['stats_calculation_cache'] = SharedCalculations(
        response_cache.directory / 'calculations', app.secret_key, page_cache.code)
    app.extensions['stats_view_sources'] = (site_path, service.is_admin)
    signer = URLSafeSerializer(app.secret_key, salt='shared-stats-view-v1')

    def current_user():
        return session.get('username') if session.get('logged_in') else None

    def review_owners(endpoint, values):
        if endpoint == 'review_2026':
            from year_in_review import REVIEW_PLACES
            place = REVIEW_PLACES.get(values.get('place'))
            if place:
                return place.extra_owners
        return ()

    def prepared_stats(base_path, sources):
        # This runs only after identity, share permissions and selected sources
        # have been resolved. A cache hit can then skip the expensive snapshot.
        if request.method != 'GET':
            return None
        g.stats_includes_own_stats = _includes_own_stats(sources) and not getattr(g, 'stats_shared_read_only', False)
        databases = _selected_databases(site_path, base_path, sources)
        from stats_snapshot_cache import source_revision
        try:
            g.stats_source_databases = databases
            g.stats_data_revision = source_revision(databases)
            if request.endpoint in PAGE_ENDPOINTS:
                username = current_user()
                user = service.adminfx.get_site_user(username) if username else None
                if user:
                    # Presence changes do not change stats-page content or
                    # permissions. Keep every other identity field in the key.
                    user = {key: value for key, value in user.items()
                            if key not in {'last_seen_at', 'last_login_at'}}
                label = getattr(service.adminfx, 'site_user_display_name', lambda name: name)(username) if username else ''
                identity = [user, label]
                return page_cache.prepare(databases, identity)
            if request.endpoint not in RESPONSE_ENDPOINTS:
                return None
            ticket = response_cache.prepare(databases, current_user(), request.endpoint,
                                            list(request.args.items(multi=True)) + ([('local_snapshot', '1')] if request.headers.get('X-Stats-Local-Snapshot') == '1' else []) + ([('route', sorted(request.view_args.items()))] if request.view_args else []), active_doubles_division())
            g.stats_response_ticket = ticket
            body = response_cache.load(ticket)
        except (OSError, sqlite3.Error):
            return None
        if body is not None:
            g.stats_response_hit = True
            return app.response_class(body, mimetype='application/json')
        return None

    def snapshot_for(base_path, sources):
        from stats_snapshot_cache import prepared_snapshot
        databases = [(str(path), number) for path, number in _selected_databases(site_path, base_path, sources)]
        build = lambda: build_stats_view(site_path, base_path, sources)
        try:
            return prepared_snapshot(response_cache.directory, databases, build)
        except (OSError, sqlite3.Error):
            return build()

    def share_selection(username, sources):
        from private_accounts import account_for_user
        from content_safety import author_suspended
        if author_suspended(username or 'kyle'):
            return None
        own = account_for_user(site_path, username)
        # An admin's access to somebody's private stats is not permission to
        # publish them. Their owner must enable sharing first.
        selected = [source for source in sources if source['enabled'] and source.get('number') != 0]
        for source in selected:
            if source['account_id'] is not None:
                account = account_for_user(site_path, source['owner'])
                if not account or not account['share_stats']:
                    return None
        selection = dict(base=own['id'] if own else None,
                         sources=[s['account_id'] for s in selected if not s.get('review_only')])
        # These additions belong only to the two Florida recaps. Reusing a
        # copied link on another route must not expose the extra game histories.
        extras = [s['account_id'] for s in sources if s.get('review_only')]
        if extras:
            selection['review_sources'] = extras
        if not _includes_own_stats(sources) or any(s['number'] == 0 and s.get('review_only') for s in sources):
            selection['include_own'] = False
        return signer.dumps(selection)

    def read_selection(token):
        from content_safety import restricted_authors
        restricted = restricted_authors(current_user() or '')
        try:
            selection = signer.loads(token)
        except BadSignature:
            abort(404, description='This stats link is invalid or no longer available.')
        if not isinstance(selection, dict) or 'base' not in selection or not isinstance(selection.get('sources'), list):
            abort(404, description='This stats link is invalid or no longer available.')
        include_own = selection.get('include_own', True)
        if type(include_own) is not bool:
            abort(404, description='This stats link is invalid or no longer available.')
        owners = review_owners(request.endpoint, request.view_args)
        extras = selection.get('review_sources', []) if owners else []
        if selection['base'] is None and None in extras:
            include_own = True
            extras = [value for value in extras if value is not None]
        if include_own and selection['base'] is None and not selection['sources'] and not owners:
            # The public archive has no personal sources to authorize or label.
            # Avoid scanning every account and roster to resolve this common link.
            if 'kyle' in restricted:
                abort(404, description='This stats link is no longer available.')
            return dict(owner='kyle', title='KT Stats', account_id=None, number=1, enabled=True), []
        with sqlite3.connect(site_path) as conn:
            conn.row_factory = sqlite3.Row
            display_names = database_display_names(conn)
            accounts = {row['id']: dict(row) for row in conn.execute('''
                SELECT a.*, a.rowid AS source_number FROM private_accounts a
                JOIN site_users u ON u.username=a.username COLLATE NOCASE
                WHERE u.active=1''')}

        def resolve(account_id, base=False, *, optional=False):
            if account_id is None:
                if 'kyle' in restricted:
                    abort(404, description='This stats link is no longer available.')
                return dict(owner='kyle', title='KT Stats', account_id=None, number=1, enabled=True)
            account = accounts.get(account_id)
            if (not account or account['username'].casefold() in restricted
                    or (not base and not account['share_stats'])):
                if optional:
                    return None
                abort(404, description='This stats link is no longer available.')
            source = dict(owner=account['username'], title=display_names[account['username'].casefold()] + '’s stats',
                          account_id=account_id, number=account['source_number'] + 1, enabled=True)
            path = _database_path(site_path, source)
            if optional:
                return source if _has_saved_games(path) else None
            if not Path(path).is_file():
                abort(404, description='This stats link is no longer available.')
            return source

        base = (resolve(selection['base'], base=True) if include_own else
                dict(owner='kyle', title='KT Stats', account_id=None, number=0, enabled=False))
        sources = [resolve(value) for value in selection['sources']]
        for value in extras:
            source = resolve(value)
            if source['owner'].casefold() not in owners:
                abort(404, description='This stats link is no longer available.')
            sources.append(source)
        if owners:
            # Guests arrive with the ordinary public KT link, including when
            # following the main recap's navigation. Add eligible accounts here,
            # never to that reusable link or to other endpoints.
            included = {s['owner'].casefold() for s in [base, *sources] if s['enabled']}
            missing = set(owners) - included - restricted
            if 'kyle' in missing:
                missing.remove('kyle')
                if selection['base'] is None:
                    base = resolve(None, base=True)
                else:
                    sources.append(resolve(None))
            for account_id, account in accounts.items():
                if account['username'].casefold() in missing:
                    source = resolve(account_id, optional=True)
                    if source:
                        sources.append(source)
            # Restore sources_for_user order after splitting out recap-only
            # accounts. Keep the same copy (and location) across redirects.
            sources.sort(key=lambda s: (s['account_id'] is not None, s['owner'].casefold()))
        return base, sources

    @app.url_defaults
    def preserve_shared_stats(endpoint, values):
        if has_request_context() and endpoint in BROWSE_ENDPOINTS:
            token = getattr(g, 'stats_share_token', None)
            if token:
                # Entering a Florida recap from your own stats resolves its
                # additional sources. Visitors following a shared view keep it.
                if (g.get('stats_view_is_own') and review_owners(endpoint, values)
                        and not review_owners(request.endpoint, request.view_args)):
                    return
                values.setdefault('view', token)

    @app.context_processor
    def shared_stats_context():
        return dict(stats_share_token=getattr(g, 'stats_share_token', None),
                    stats_share_available=getattr(g, 'stats_share_available', False),
                    stats_shared_titles=getattr(g, 'stats_shared_titles', []),
                    stats_source_labels=getattr(g, 'stats_source_labels', {}),
                    stats_shared_read_only=getattr(g, 'stats_shared_read_only', False))

    def payload(username):
        from private_accounts import account_for_user
        from year_in_review import FLORIDA_OWNERS
        own = account_for_user(site_path, username)
        visible_sources = [{k: source[k] for k in ('owner', 'title', 'enabled')}
                           for source in sources_for_user(site_path, username, service.is_admin(username))]
        notice = None
        if own and username.casefold() in FLORIDA_OWNERS:
            notice = ('When sharing is on, your 2026 doubles games, including Coed, contribute to the '
                      'Gainesville and The Oasis recaps. Anyone can see player names, dates and scores '
                      'in those highlights and records.')
        return dict(sources=visible_sources,
                    share_stats=bool(own and own['share_stats']), is_private=bool(own),
                    recap_sharing_notice=notice,
                    can_select_only=username.casefold() == 'kyle')

    def save_choices(conn, username, choices, only=False):
        if only:
            # A previously selected account may be hidden until it saves a game.
            # It must not rejoin a view that Kyle switched to a single account.
            conn.execute('UPDATE account_stats_sources SET enabled=0 WHERE viewer=?', (username,))
            choices.setdefault('kyle', False)  # KT Stats defaults to on without a saved row.
        conn.executemany('''INSERT INTO account_stats_sources VALUES (?, ?, ?)
            ON CONFLICT(viewer,owner) DO UPDATE SET enabled=excluded.enabled''',
            [(username, owner, int(enabled)) for owner, enabled in choices.items()])

    @app.before_request
    def combine_selected_stats():
        from private_accounts import private_database
        token = request.args.get('view')
        if 'view' in request.args:
            # A share link is a read-only capability, never a login or a write
            # database selector. Reject malformed links instead of showing KT.
            if request.method != 'GET' or request.endpoint not in BROWSE_ENDPOINTS:
                return jsonify(error='Shared stats links are read-only.'), 403
            base, sources = read_selection(token)
            g.stats_share_token = token
            g.stats_share_available = True
            g.stats_shared_titles = ([base['title']] if base['enabled'] else []) + [source['title'] for source in sources]
            if review_owners(request.endpoint, request.view_args):
                g.stats_source_labels = {0: base['title']} if base['enabled'] else {}
                g.stats_source_labels.update({s['number']: s['title'] for s in sources})
            g.stats_view_is_own = base['owner'].casefold() == (current_user() or '').casefold()
            g.stats_shared_read_only = not base['enabled'] or not g.stats_view_is_own
            if base['enabled'] and base['account_id'] is None and not sources:
                # Public KT links must also override a signed-in recipient's
                # personal database, without copying the whole public archive.
                g.private_database = None
                return prepared_stats(site_path, [])
            if not base['enabled']:
                sources = [base, *sources]
            cached = prepared_stats(_database_path(site_path, base), sources)
            if cached is not None:
                return cached
            g.stats_view_database = snapshot_for(_database_path(site_path, base), sources)
            return
        # Foreign game IDs are view-only, including for admins.
        if request.method != 'GET' or request.endpoint in {'update', 'update_vollis_game', 'update_other_game', 'delete_game', 'delete_vollis_game', 'delete_other_game'}:
            if any(isinstance(v, int) and v >= SOURCE_ID_STRIDE for v in (request.view_args or {}).values()):
                return jsonify(error='This game belongs to another database and is read-only here.'), 403
            return
        if request.endpoint not in BROWSE_ENDPOINTS:
            if request.endpoint in {'add_game', 'add_vollis_game', 'add_other_game', 'get_players', 'get_vollis_players', 'get_other_players'}:
                from stats_snapshot_cache import source_revision
                # Entry reads use only the write owner's DB, even when browsing
                # includes other sources. Receipts/forms are always rendered fresh.
                databases = [(private_database() or site_path, 0)]
                g.stats_source_databases = databases
                g.stats_data_revision = source_revision(databases)
            return
        from content_safety import author_suspended
        # A suspended author keeps their own private view, but ordinary public
        # browsing must not reveal a suspended public archive owner.
        if not private_database() and author_suspended('kyle') and (current_user() or '').casefold() != 'kyle':
            abort(404, description='These shared stats are no longer available.')
        if request.path.startswith('/api/') and request.headers.get('X-Stats-Owned') == '1' and request.headers.get('X-Stats-Combined') != '1' and request.headers.get('X-Stats-Preview') != '1':
            return prepared_stats(private_database() or site_path, [])
        username = current_user()
        owners = review_owners(request.endpoint, request.view_args)
        sources = sources_for_user(site_path, username, service.is_admin(username), selected_only=True,
                                   review_owners=owners) if username else []
        if owners:
            g.stats_source_labels = {0: 'Your stats' if private_database() else 'KT Stats'}
            g.stats_source_labels.update({s['number']: s['title'] for s in sources if s['enabled']})
        if not request.path.startswith('/api/'):
            token = share_selection(username, sources)
            g.stats_share_available = bool(token)
            if token:
                # Make copying the address bar work too. Keep every active
                # filter (including repeated query arguments) on the URL.
                args = list(request.args.items(multi=True)) + [('view', token)]
                if request.endpoint in {'index', 'stats_default', 'stats_by_date'}:
                    # Resolve the landing destination together with its share
                    # selection, instead of redirecting through the alias first.
                    year = (request.view_args or {}).get('year', str(stats_today().year))
                    destination = url_for('stats', year=year)
                    parts = urlsplit(destination)
                    existing = {key for key, _ in args}
                    args.extend((key, value) for key, value in parse_qsl(parts.query) if key not in existing)
                    return redirect(parts.path + '?' + urlencode(args))
                return redirect(request.path + '?' + urlencode(args))
        cached = prepared_stats(private_database() or site_path, sources)
        if cached is not None:
            return cached
        if _needs_stats_snapshot(sources):
            g.stats_view_database = snapshot_for(private_database() or site_path, sources)

    @app.after_request
    def protect_share_link(response):
        try:
            page_cache.save(response)
        except (OSError, sqlite3.Error):
            pass  # Cache failures never stop ordinary page delivery.
        ticket = getattr(g, 'stats_response_ticket', None)
        if ticket:
            # The server cache is private; browsers/proxies must not reuse an
            # authenticated response outside its authorized source selection.
            response.headers['Cache-Control'] = 'no-store'
            response.vary.add('Authorization')
            if not getattr(g, 'stats_response_hit', False) and response.status_code == 200 and response.is_json:
                response_cache.save(ticket, response.get_data())
        if getattr(g, 'stats_share_token', None):
            response.headers['Referrer-Policy'] = 'same-origin'
            response.headers['Cache-Control'] = 'no-store'
        return response

    @app.teardown_request
    def remove_stats_view(error):
        snapshot = g.pop('stats_view_database', None)
        if snapshot:
            try:
                os.unlink(snapshot)
            except FileNotFoundError:
                pass

    @app.get('/api/account/stats-share')
    def account_stats_share():
        username = current_user()
        if request.args.get('preview') == '1':
            username = None
        sources = (sources_for_user(site_path, username, service.is_admin(username), selected_only=True)
                   if username and request.args.get('owned') != '1' else [])
        token = share_selection(username, sources)
        if not token:
            return jsonify(error='These stats include a source that cannot be shared.'), 403
        return jsonify(view=token)

    @app.route('/api/account/stats-sources', methods=['GET', 'PUT'])
    def account_stats_sources():
        username = current_user()
        if not username:
            return jsonify(error='Authentication required'), 401
        if request.method == 'PUT':
            body = request.get_json(silent=True)
            if not isinstance(body, dict) or not isinstance(body.get('owner'), str) or type(body.get('enabled')) is not bool:
                return jsonify(error='Choose a stats source and whether to include it.'), 400
            only = body.get('only', False)
            if type(only) is not bool or (only and not body['enabled']):
                return jsonify(error='Choose one stats source to include.'), 400
            choices = payload(username)
            if only and not choices['can_select_only']:
                return jsonify(error='Your own stats must stay included.'), 403
            available = {s['owner'].casefold(): s['owner'] for s in choices['sources']}
            owner = available.get(body['owner'].casefold())
            if owner is None:
                return jsonify(error='This database is not shared with you.'), 403
            with sqlite3.connect(site_path) as conn:
                save_choices(conn, username, {owner: body['enabled']}, only=only)
                if owner.casefold() == 'kyle':
                    conn.execute('UPDATE private_accounts SET show_starter_stats=? WHERE username=?', (int(body['enabled']), username))
        return jsonify(payload(username))

    @app.put('/api/account/stats-sharing')
    def account_stats_sharing():
        from private_accounts import private_database
        username = current_user()
        if not username or not private_database():
            return jsonify(error='A personal account is required.'), 403
        body = request.get_json(silent=True)
        if not isinstance(body, dict) or type(body.get('share_stats')) is not bool:
            return jsonify(error='Choose whether to share your stats.'), 400
        with sqlite3.connect(site_path) as conn:
            conn.execute('UPDATE private_accounts SET share_stats=? WHERE username=?', (int(body['share_stats']), username))
        return jsonify(payload(username))

    @app.route('/account/stats-sources/', methods=['GET', 'POST'])
    def stats_sources_page():
        username = current_user()
        if not username:
            return redirect(url_for('login'))
        if request.method == 'POST':
            token = session.get('stats_sources_csrf', '')
            if not token or not secrets.compare_digest(token, request.form.get('csrf', '')):
                return 'Please reload and try again.', 400
            choices = payload(username)
            available = choices['sources']
            only_owner = request.form.get('only_owner')
            if only_owner is not None and not choices['can_select_only']:
                return 'Your own stats must stay included.', 403
            chosen = {only_owner} if only_owner is not None else set(request.form.getlist('owner'))
            if chosen - {s['owner'] for s in available}:
                return 'This database is not shared with you.', 403
            with sqlite3.connect(site_path) as conn:
                save_choices(conn, username, {s['owner']: s['owner'] in chosen for s in available},
                             only=only_owner is not None)
                conn.execute('UPDATE private_accounts SET show_starter_stats=?, share_stats=? WHERE username=?',
                             (int('kyle' in chosen), int(request.form.get('share_stats') == 'on'), username))
            flash('Your choices were saved.', 'success')
            return redirect(url_for('stats_default'))
        session.setdefault('stats_sources_csrf', secrets.token_urlsafe(32))
        return render_template('stats_sources.html', **payload(username), csrf=session['stats_sources_csrf'])
