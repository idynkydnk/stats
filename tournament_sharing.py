"""An opt-in link grants read access to one tournament, across account stores."""
from contextlib import closing
from pathlib import Path
import secrets
import sqlite3

from account_lifecycle import account_lock
from content_safety import restricted_authors
from private_accounts import private_database_path
from tournament_store import read_card


def init_sharing(site_path):
    with closing(sqlite3.connect(site_path)) as conn, conn:
        conn.execute('''CREATE TABLE IF NOT EXISTS tournament_shares (
            owner TEXT NOT NULL COLLATE NOCASE, event_id TEXT NOT NULL,
            token TEXT NOT NULL UNIQUE, PRIMARY KEY(owner, event_id))''')


def link_token(site_path, owner, ident, action=None):
    """Called only after the owner-scoped scorecard has been read successfully."""
    with closing(sqlite3.connect(site_path)) as conn, conn:
        if action == 'share':
            conn.execute('''INSERT INTO tournament_shares(owner,event_id,token)
                VALUES (?,?,?) ON CONFLICT(owner,event_id) DO NOTHING''',
                         (owner, ident, secrets.token_urlsafe(32)))
        elif action == 'unshare':
            conn.execute('DELETE FROM tournament_shares WHERE owner=? AND event_id=?', (owner, ident))
        row = conn.execute('SELECT token FROM tournament_shares WHERE owner=? AND event_id=?',
                           (owner, ident)).fetchone()
        return row[0] if row else None


def _spectator_view(card):
    # Keep comments, payments, game IDs and all management fields off the page.
    result = {key: card[key] for key in (
        'name', 'location', 'day', 'version', 'stage', 'complete', 'played', 'champions',
        'places', 'pools', 'order', 'ready', 'revised', 'playoffs', 'overall')}
    result['draft'] = [{k: team[k] for k in ('number', 'captain', 'partner')} for team in card['draft']]
    result['games'] = [{k: game[k] for k in ('key', 'round', 'net', 'title', 'left', 'right', 'a', 'b', 'winner')}
                       for game in card['games']]
    return result


def live_card(site_path, token, viewer, since):
    """Return None for unavailable links and an empty dict for unchanged polls."""
    with closing(sqlite3.connect(site_path)) as site:
        row = site.execute('SELECT owner FROM tournament_shares WHERE token=?', (token,)).fetchone()
        if not row:
            return None
        owner = row[0]
        with account_lock(site_path, owner):
            # Resolve the source from the grant, never from the viewer's session.
            grant = site.execute('''SELECT s.event_id, p.id FROM tournament_shares s
                JOIN site_users u ON u.username=s.owner COLLATE NOCASE AND u.active=1
                LEFT JOIN private_accounts p ON p.username=s.owner
                WHERE s.token=? AND s.owner=?''', (token, owner)).fetchone()
            if not grant or owner.casefold() in restricted_authors(viewer):
                return None
            ident, account = grant
            path = private_database_path(site_path, account) if account else Path(site_path)
            if not path.is_file():
                return None
            with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as conn:
                conn.execute('BEGIN')
                if since and conn.execute("SELECT 1 FROM sqlite_master WHERE name='draft_events'").fetchone():
                    if conn.execute('SELECT 1 FROM draft_events WHERE id=? AND owner=? AND version=?',
                                    (ident, owner, since)).fetchone():
                        return {}
                card = read_card(conn, owner, ident)
                return _spectator_view(card) if card else None
