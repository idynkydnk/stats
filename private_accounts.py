"""Personal iPhone accounts and request-local game storage.

Identity and tokens remain in the site database. Only an authenticated account
can select a private database; neither a URL nor a client-supplied ID can do so.
"""
import os
from contextlib import contextmanager
import hashlib
import time
from pathlib import Path
import re
import secrets
import sqlite3
import uuid

from flask import g, has_request_context, jsonify, request, session
from werkzeug.security import generate_password_hash
from account_names import account_label, clean_display_name, ensure_display_name_column
from account_lifecycle import AccountBusy, account_lock, username_digest


DATA_TABLES = {
    'games', 'vollis_games', 'other_games', 'one_on_one_formats', 'players',
    'doubles_player_last_played', 'deleted_records', 'sessions', 'trueskill_rankings',
}
GOOGLE_IOS_CLIENT_ID = '195048170299-63t84plh4cae8a7r5nk70d8l8hkr3t8p.apps.googleusercontent.com'
PRIVATE_ENDPOINTS = {
    'tournaments', 'add_tournament', 'api_tournaments_list', 'api_tournaments_create',
    'tournament_new', 'tournament_detail', 'tournament_add_game', 'api_tournament_events', 'api_tournament_card',
    'tournament_public',
    'my_review_2026',
    'seasons_list', 'season_create', 'season_detail', 'season_edit', 'season_delete',
    'season_share', 'season_public', 'season_preview_image', 'api_seasons', 'api_season', 'api_season_share',
    'api_shared_season', 'api_shared_publication',
    'image_preview', 'performance_sample', 'performance_report',
    'api_me', 'api_logout', 'api_years', 'api_mobile_sync', 'api_nearby_venue', 'api_recent_game_locations',
    'api_doubles_stats', 'api_doubles_player', 'api_doubles_list',
    'api_doubles_get', 'api_doubles_create', 'api_doubles_update', 'api_doubles_delete',
    'api_vollis_stats', 'api_vollis_player', 'api_vollis_list',
    'api_vollis_get', 'api_vollis_create', 'api_vollis_update', 'api_vollis_delete',
    'api_other_stats', 'api_other_player', 'api_other_list', 'api_other_game_types',
    'api_other_get', 'api_other_create', 'api_other_update', 'api_other_delete',
    'api_volleyball_stats', 'api_players', 'api_player_profile',
    'api_doubles_players', 'api_vollis_players', 'api_todays_doubles_dashboard',
    'get_other_game_players', 'get_other_game_info', 'get_other_game_common_scores',
    'get_other_game_type', 'api_search_all_players', 'api_add_player',
    'api_update_player_info', 'api_rename_player', 'set_timezone',
    'private_delete_account', 'private_starter_stats', 'private_display_name',
    'api_upload_player_photo', 'api_save_player_ai_image_traits',
    'api_pets', 'api_pet_picture', 'api_delete_pet', 'api_generate_pet', 'api_pet_player',
    'api_generate_player_ai_image', 'api_ai_summary_game_search',
    'api_ai_roster', 'api_ai_summary_json', 'api_ai_job', 'api_my_recaps',
    'api_my_flyers', 'api_create_flyer', 'api_delete_flyer', 'download_flyer',
    'my_ai_flyers', 'my_ai_flyers_delete', 'create_flyer', 'create_flyer_roster',
    'create_flyer_generate', 'api_flyer_prompts', 'flyer_job_status',
    'ai_summary', 'select_ai_prompt', 'select_ai_style',
    'preview_ai_summary_with_prompt', 'api_generate_and_send_ai_summary',
    'ai_summary_job_status', 'api_ai_summary_job_status',
    'my_ai_recaps', 'view_ai_recap', 'recap_og_image',
    'recap_instagram_slide', 'recap_instagram_zip',
    'subscribe_ai_recaps', 'api_subscribe_ai_recaps', 'my_ai_recaps_delete',
    'pin_ai_library_item', 'api_pin_ai_library_item', 'api_edit_ai_library_item',
    'view_flyer', 'remake_flyer_image',
    'remake_ai_recap_summary', 'remake_ai_recap_image',
    'upload_ai_recap_image', 'rebuild_ai_recap_instagram',
    'api_ai_consent', 'api_content_report', 'api_content_blocks',
    'ai_privacy_settings', 'report_content',
    'privacy_policy', 'support_page', 'community_guidelines', 'privacy_settings',
    'report_content_page',
}
PREVIEW_ENDPOINTS = {
    'account_stats_share',
    'api_years', 'api_doubles_stats', 'api_doubles_player',
    'api_doubles_list', 'api_doubles_get', 'api_vollis_stats', 'api_vollis_player',
    'api_vollis_list', 'api_vollis_get', 'api_other_stats', 'api_other_player',
    'api_other_list', 'api_other_get', 'api_other_game_types', 'api_volleyball_stats',
    'privacy_policy', 'support_page', 'community_guidelines', 'privacy_settings',
    'report_content_page', 'api_content_report',
}
AUTH_ENDPOINTS = {'api_login', 'private_register', 'private_google', 'private_auth_config',
                  'private_apple', 'private_apple_challenge', 'login', 'api_email_login',
                  'passkey_register_options', 'passkey_register_verify',
                  'passkey_login_options', 'passkey_login_verify', 'passkey_remove'}


def private_database():
    return getattr(g, 'private_database', None) if has_request_context() else None


def data_path(default):
    return (getattr(g, 'stats_view_database', None) if has_request_context() else None) or private_database() or default


def connect_data(path, *args, **kwargs):
    return sqlite3.connect(data_path(path), *args, **kwargs)


def init_accounts(path):
    with sqlite3.connect(path) as conn:
        ensure_display_name_column(conn)
        conn.execute('''CREATE TABLE IF NOT EXISTS private_accounts (
            id TEXT PRIMARY KEY, username TEXT NOT NULL COLLATE NOCASE UNIQUE,
            google_subject TEXT UNIQUE, apple_subject TEXT UNIQUE,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )''')
        columns = {r[1] for r in conn.execute('PRAGMA table_info(private_accounts)')}
        if 'show_starter_stats' not in columns:
            conn.execute('ALTER TABLE private_accounts ADD COLUMN show_starter_stats INTEGER NOT NULL DEFAULT 1')
        if 'apple_subject' not in columns:
            conn.execute('ALTER TABLE private_accounts ADD COLUMN apple_subject TEXT')
            conn.execute('CREATE UNIQUE INDEX private_apple_subject ON private_accounts(apple_subject)')
        conn.execute('''CREATE TABLE IF NOT EXISTS private_auth_challenges (
            nonce_hash TEXT PRIMARY KEY, expires_at INTEGER NOT NULL
        )''')
        conn.execute('''CREATE TABLE IF NOT EXISTS private_deleted_accounts (
            username_hash TEXT PRIMARY KEY
        )''')
        conn.execute('''CREATE TABLE IF NOT EXISTS apple_account_tokens (
            username TEXT PRIMARY KEY COLLATE NOCASE,
            encrypted_refresh_token TEXT NOT NULL
        )''')
        conn.execute('''CREATE TABLE IF NOT EXISTS account_deletion_work (
            username TEXT PRIMARY KEY COLLATE NOCASE, cleanup_json TEXT NOT NULL
        )''')


def account_for_user(path, username):
    with sqlite3.connect(path) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute('SELECT * FROM private_accounts WHERE username = ?',
                           (username or '',)).fetchone()
        return dict(row) if row else None


def private_database_path(site_path, account_id):
    if not re.fullmatch(r'[0-9a-f]{32}', account_id):
        raise ValueError('Invalid account ID')
    root = Path(os.environ.get('STATS_PRIVATE_DATA_DIR') or
                str(Path(site_path).resolve().parent / 'private_data'))
    return root / (account_id + '.db')


def provision_database(site_path, account_id):
    # Schema only: never copy rows, credentials, photos, or shared game history.
    destination = private_database_path(site_path, account_id)
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Existing databases need no schema write lock on ordinary requests.
    if destination.exists():
        return str(destination)
    with sqlite3.connect(site_path) as source, sqlite3.connect(destination) as target:
        target.execute('BEGIN IMMEDIATE')
        for name, ddl in source.execute("SELECT name, sql FROM sqlite_master WHERE type='table'"):
            if name in DATA_TABLES and ddl:
                exists = target.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()
                if not exists:
                    target.execute(ddl)
        from other_game_outcomes import ensure_other_game_outcome_column
        ensure_other_game_outcome_column(target)
    os.chmod(destination, 0o600)
    return str(destination)


def create_account(path, username, password=None, google_subject=None, apple_subject=None):
    account_id = uuid.uuid4().hex
    with sqlite3.connect(path) as conn:
        # Serialize the case-insensitive name check, including legacy usernames.
        conn.execute('BEGIN IMMEDIATE')
        if conn.execute('SELECT 1 FROM private_deleted_accounts WHERE username_hash=?',
                        (username_digest(username),)).fetchone():
            raise ValueError('That username is no longer available.')
        if conn.execute('SELECT 1 FROM site_users WHERE lower(username)=lower(?)', (username,)).fetchone():
            raise ValueError('That username is already taken.')
        # Older deletions kept social identities attached to inactive accounts;
        # admin deletions can leave the link with no site_users row at all.
        # Release that link in the same transaction as creating the replacement;
        # never reactivate the old username, database, or authentication tokens.
        for column, subject in [('google_subject', google_subject), ('apple_subject', apple_subject)]:
            if subject is not None:
                conn.execute(f'''UPDATE private_accounts SET {column}=NULL
                    WHERE {column}=? AND (
                        EXISTS (SELECT 1 FROM site_users u
                            WHERE u.username=private_accounts.username COLLATE NOCASE AND u.active=0)
                        OR NOT EXISTS (SELECT 1 FROM site_users u
                            WHERE u.username=private_accounts.username COLLATE NOCASE)
                    )''', (subject,))
        conn.execute('INSERT INTO site_users (username, password_hash, is_admin) VALUES (?, ?, 0)',
                     (username, generate_password_hash(password or secrets.token_urlsafe(48))))
        conn.execute('INSERT INTO private_accounts (id, username, google_subject, apple_subject) VALUES (?, ?, ?, ?)',
                     (account_id, username, google_subject, apple_subject))
        # A reused username must not inherit migration defaults or browsing preferences.
        conn.execute('DELETE FROM stats_source_group WHERE username=?', (username,))
        conn.execute('DELETE FROM account_stats_sources WHERE viewer=?', (username,))
    return username


def register_private_accounts(app, service):
    site_path = service._stats_db_path()
    init_accounts(site_path)
    from account_stats_views import init_stats_views, register_stats_views, PERSONAL_WEB_ENDPOINTS
    init_stats_views(site_path)

    def hold_account(username, exclusive=False):
        lock = account_lock(site_path, username, exclusive=exclusive)
        lock.__enter__()
        g.account_lifecycle_lock = lock

    @app.teardown_request
    def release_account_lock(error):
        lock = g.pop('account_lifecycle_lock', None)
        if lock is not None:
            lock.__exit__(None, None, None)

    @app.before_request
    def scope_personal_account():
        # Static files are already public; asset downloads need no account
        # lookup, personal database provisioning, or session-cookie refresh.
        if request.endpoint in {'static', 'image_preview', 'privacy_policy',
                                'support_page', 'community_guidelines', 'personal_links',
                                'apple_app_site_association'}:
            return None
        if (Path(site_path).resolve().parent / '.personal-migration-maintenance').exists() and request.endpoint != 'static':
            return jsonify(error='Stats are being updated. Please try again in a few minutes.'), 503
        preview = request.headers.get('X-Stats-Preview') == '1'
        public_report = request.endpoint in {'api_content_report', 'report_content_page'} and request.method == 'POST'
        if preview and not public_report and (request.method != 'GET' or request.endpoint not in PREVIEW_ENDPOINTS):
            return jsonify(error="KT Stats is read-only."), 403
        if request.endpoint in AUTH_ENDPOINTS:
            return None
        authorization = request.headers.get('Authorization', '')
        username = None
        if authorization:
            if not authorization.startswith('Bearer '):
                return jsonify(error='Authentication required'), 401
            username = service.validate_auth_token(authorization[7:].strip())
            if not username:
                return jsonify(error='Please sign in again.'), 401
        elif request.headers.get('X-Stats-Account-Required') == '1' and not preview:
            return jsonify(error='Authentication required'), 401
        elif session.get('logged_in'):
            username = session.get('username')
        elif request.cookies.get('remember_token'):
            username = service.validate_auth_token(request.cookies['remember_token'])
        if preview and not username:
            # Signed-out previews show Kyle only; signed-in views respect choices.
            return None
        if not username:
            return None
        try:
            hold_account(username, exclusive=request.endpoint == 'private_delete_account')
        except AccountBusy as exc:
            return jsonify(error=str(exc), code='account_busy'), 409
        user = service.adminfx.get_site_user(username)
        if not user or not user.get('active', 1):
            session.clear()
            return jsonify(error='This account is inactive.'), 401
        account = account_for_user(site_path, username)
        if account:
            if request.endpoint not in PRIVATE_ENDPOINTS | PERSONAL_WEB_ENDPOINTS | {'account_stats_sources', 'account_stats_sharing', 'account_stats_share', 'stats_time_frame', 'stats_sources_page', 'passkey_settings'}:
                return jsonify(error='This feature is not available for personal accounts.'), 403
            g.private_account = account
            g.private_database = provision_database(site_path, account['id'])
        if authorization or not session.get('logged_in'):
            service.establish_user_session(username)

    register_stats_views(app, service, site_path)

    @app.after_request
    def private_response(response):
        if private_database() or getattr(g, 'stats_view_database', None) or request.headers.get('X-Stats-Account-Required') == '1':
            response.headers['Cache-Control'] = 'no-store'
            response.vary.add('Authorization')
        return response

    def issue_session(username):
        user = service.adminfx.get_site_user(username)
        if not user or not user.get('active', 1):
            return jsonify(error='This account is inactive.'), 401
        session.clear()
        service.establish_user_session(username, login=True)
        return jsonify(token=service.create_auth_token(username), username=username,
                       display_name=account_label(username, user.get('display_name')),
                       is_admin=False, logged_in=True, is_private=True)

    @app.put('/api/account/starter-stats')
    def private_starter_stats():
        account = getattr(g, 'private_account', None)
        if not account:
            return jsonify(error='A personal account is required.'), 403
        body = request.get_json(silent=True)
        if not isinstance(body, dict) or type(body.get('show_starter_stats')) is not bool:
            return jsonify(error='Choose whether to show starter stats.'), 400
        visible = body['show_starter_stats']
        with sqlite3.connect(site_path) as conn:
            conn.execute('UPDATE private_accounts SET show_starter_stats=? WHERE id=?',
                         (int(visible), account['id']))
            conn.execute('INSERT INTO account_stats_sources VALUES (?, ?, ?) ON CONFLICT(viewer,owner) DO UPDATE SET enabled=excluded.enabled',
                         (account['username'], 'kyle', int(visible)))
        return jsonify(show_starter_stats=visible)

    @app.put('/api/account/display-name')
    def private_display_name():
        account = getattr(g, 'private_account', None)
        if not account:
            return jsonify(error='A personal account is required.'), 403
        body = request.get_json(silent=True)
        name = clean_display_name(body.get('display_name')) if isinstance(body, dict) else None
        if not name:
            return jsonify(error='Enter a name of up to 200 characters without special formatting.'), 400
        with sqlite3.connect(site_path) as conn:
            conn.execute('UPDATE site_users SET display_name=? WHERE username=? AND active=1',
                         (name, account['username']))
        return jsonify(display_name=name)

    def limited():
        return service.login_rate_limited(service._client_ip())

    def social_session(provider, subject, full_name=None, complete=issue_session, verified_email=None):
        column = {'google': 'google_subject', 'apple': 'apple_subject'}[provider]
        with sqlite3.connect(site_path) as conn:
            row = conn.execute(f'''SELECT a.username FROM private_accounts a
                JOIN site_users u ON u.username=a.username
                WHERE a.{column}=? AND u.active=1''', (subject,)).fetchone()
        if row:
            username = row[0]
        else:
            username = provider + '_' + uuid.uuid4().hex
            try:
                create_account(site_path, username, **{column: subject})
            except sqlite3.IntegrityError:
                with sqlite3.connect(site_path) as conn:
                    username = conn.execute(f'SELECT username FROM private_accounts WHERE {column}=?', (subject,)).fetchone()[0]
        try:
            hold_account(username)
        except AccountBusy as exc:
            return jsonify(error=str(exc), code='account_busy'), 409
        user = service.adminfx.get_site_user(username)
        if not user or not user.get('active', 1):
            return jsonify(error='Please sign in again.'), 401
        display_name = clean_display_name(full_name)
        if display_name:
            with sqlite3.connect(site_path) as conn:
                # Apple supplies the name separately from its token, usually only
                # on the first authorization. Never erase it on later sign-ins.
                # A cached Apple name must not replace a name edited in the app.
                missing_name = " AND TRIM(COALESCE(display_name, ''))=''" if provider == 'apple' else ''
                conn.execute('UPDATE site_users SET display_name=? WHERE username=? AND active=1' + missing_name,
                             (display_name, username))
        if verified_email:
            from web_sign_in import normalize_email
            try:
                email = normalize_email(verified_email)
            except ValueError:
                email = None
            if email:
                with sqlite3.connect(site_path) as conn:
                    conn.execute("UPDATE site_users SET login_email=? WHERE username=? AND login_email IS NULL AND active=1",
                                 (email, username))
        service.clear_login_failures(service._client_ip())
        return complete(username)

    from web_sign_in import register_web_sign_in
    register_web_sign_in(app, service, site_path)

    @app.post('/api/auth/register')
    def private_register():
        if limited():
            return jsonify(error='Too many attempts. Try again in a few minutes.'), 429
        service.record_login_failure(service._client_ip())
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify(error='Enter a username and password.'), 400
        username, password = body.get('username'), body.get('password')
        if not isinstance(username, str) or not re.fullmatch(r'[A-Za-z0-9_.-]{3,40}', username):
            return jsonify(error='Use 3-40 letters, numbers, periods, underscores, or hyphens for your username.'), 400
        if not isinstance(password, str) or not 12 <= len(password) <= 256:
            return jsonify(error='Use a password with 12-256 characters.'), 400
        try:
            create_account(site_path, username, password=password)
        except (ValueError, sqlite3.IntegrityError):
            return jsonify(error='That username is already taken.'), 409
        return issue_session(username), 201

    @app.get('/api/auth/config')
    def private_auth_config():
        return jsonify(google_ios_client_id=os.environ.get('GOOGLE_IOS_CLIENT_ID', GOOGLE_IOS_CLIENT_ID))

    @app.post('/api/auth/google')
    def private_google():
        if limited():
            return jsonify(error='Too many attempts. Try again in a few minutes.'), 429
        service.record_login_failure(service._client_ip())
        client_id = os.environ.get('GOOGLE_IOS_CLIENT_ID', GOOGLE_IOS_CLIENT_ID)
        if not client_id:
            return jsonify(error='Google sign-in has not been configured yet. Please create an account or sign in with your password.'), 503
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict) or not isinstance(body.get('id_token'), str):
            return jsonify(error='Google sign-in could not be verified.'), 400
        try:
            from google.auth.transport.requests import Request
            from google.oauth2.id_token import verify_oauth2_token
            # The app exchanges a newly issued token immediately. Allow a small
            # difference between Google's clock and this server's clock.
            claims = verify_oauth2_token(body['id_token'], Request(), client_id,
                                        clock_skew_in_seconds=30)
            subject = claims.get('sub')
            if not subject or claims.get('email_verified') is not True:
                raise ValueError('Unverified account')
        except (ValueError, TypeError):
            return jsonify(error='Google sign-in could not be verified. Please try again.'), 401
        except Exception:
            app.logger.exception('Google verification unavailable')
            return jsonify(error='Google sign-in is temporarily unavailable.'), 503
        full_name = clean_display_name(claims.get('name')) or ' '.join(
            part for part in (clean_display_name(claims.get('given_name')),
                              clean_display_name(claims.get('family_name'))) if part)
        return social_session('google', subject, full_name, verified_email=claims.get('email'))

    @app.post('/api/auth/apple/challenge')
    def private_apple_challenge():
        if limited():
            return jsonify(error='Too many attempts. Try again in a few minutes.'), 429
        service.record_login_failure(service._client_ip())
        nonce = secrets.token_urlsafe(32)
        with sqlite3.connect(site_path) as conn:
            conn.execute('DELETE FROM private_auth_challenges WHERE expires_at < ?', (int(time.time()),))
            conn.execute('INSERT INTO private_auth_challenges VALUES (?, ?)',
                         (hashlib.sha256(nonce.encode()).hexdigest(), int(time.time()) + 600))
        return jsonify(nonce=nonce)

    @app.post('/api/auth/apple')
    def private_apple():
        import jwt
        if limited():
            return jsonify(error='Too many attempts. Try again in a few minutes.'), 429
        service.record_login_failure(service._client_ip())
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict) or not isinstance(body.get('id_token'), str) or not isinstance(body.get('nonce'), str):
            return jsonify(error='Apple sign-in could not be verified.'), 400
        nonce_hash = hashlib.sha256(body['nonce'].encode()).hexdigest()
        try:
            keys = jwt.PyJWKClient('https://appleid.apple.com/auth/keys', timeout=10)
            key = keys.get_signing_key_from_jwt(body['id_token'])
            claims = jwt.decode(body['id_token'], key.key, algorithms=['RS256'],
                                audience=os.environ.get('APPLE_IOS_CLIENT_ID', 'com.kt.stats'),
                                issuer='https://appleid.apple.com',
                                options={'require': ['exp', 'iat', 'sub', 'aud', 'iss', 'nonce']})
            if not secrets.compare_digest(str(claims['nonce']), nonce_hash):
                raise ValueError('Wrong nonce')
            with sqlite3.connect(site_path) as conn:
                consumed = conn.execute('DELETE FROM private_auth_challenges WHERE nonce_hash=? AND expires_at>=?',
                                        (nonce_hash, int(time.time()))).rowcount
            if consumed != 1:
                raise ValueError('Expired or reused challenge')
        except (jwt.InvalidTokenError, ValueError):
            return jsonify(error='Apple sign-in could not be verified. Please try again.'), 401
        except Exception:
            app.logger.exception('Apple verification unavailable')
            return jsonify(error='Apple sign-in is temporarily unavailable.'), 503
        from apple_account_tokens import AppleAccountError, exchange_code, save_token
        try:
            encrypted_token = exchange_code(body.get('authorization_code'), claims['sub'], nonce_hash)
        except AppleAccountError as exc:
            return jsonify(error=str(exc)), 503
        def complete_apple(username):
            save_token(site_path, username, encrypted_token)
            return issue_session(username)
        return social_session('apple', claims['sub'], body.get('full_name'),
                              complete=complete_apple,
                              verified_email=claims.get('email') if claims.get('email_verified') in (True, 'true') else None)

    @app.delete('/api/account')
    def private_delete_account():
        account = getattr(g, 'private_account', None)
        if not account:
            return jsonify(error='A personal account is required.'), 403
        from apple_account_tokens import AppleAccountError, revoke_account_token
        from account_lifecycle import delete_owned_media, delete_identity_and_data
        manual_apple_revocation = False
        try:
            if account.get('apple_subject'):
                manual_apple_revocation = not revoke_account_token(site_path, account['username'])
            recap_ids = delete_owned_media(site_path, account['username'], account['id'])
            delete_identity_and_data(site_path, account, private_database(), recap_ids)
        except AppleAccountError as exc:
            return jsonify(error=str(exc)), 503
        except AccountBusy as exc:
            return jsonify(error=str(exc), code='account_busy'), 409
        except (OSError, sqlite3.Error, ValueError):
            app.logger.error('Account deletion cleanup failed; retry required')
            return jsonify(error='Account deletion could not finish. Please try again.'), 503
        session.clear()
        result = dict(ok=True, apple_manual_revocation_required=manual_apple_revocation)
        if manual_apple_revocation:
            result['apple_manual_revocation_url'] = 'https://support.apple.com/en-us/102571'
        response = jsonify(result)
        response.delete_cookie('remember_token')
        return response


@contextmanager
def ai_account_context(app, site_path, username):
    """Resolve worker storage from trusted account identity, never job-supplied paths."""
    # Isolate g as well as session when called inside an existing web request.
    with account_lock(site_path, username), app.app_context(), app.test_request_context():
        with sqlite3.connect(site_path) as conn:
            user = conn.execute('SELECT active FROM site_users WHERE username=? COLLATE NOCASE', (username,)).fetchone()
        if not user or not user[0]:
            raise PermissionError('This account is no longer active.')
        account = account_for_user(site_path, username)
        if account:
            g.private_account = account
            g.private_database = provision_database(site_path, account['id'])
        session['username'] = username
        session['logged_in'] = True
        yield
