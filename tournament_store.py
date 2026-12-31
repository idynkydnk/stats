"""Owner-scoped scorecards in the same database and transaction as doubles."""
from datetime import datetime
import json
import secrets
from zoneinfo import ZoneInfo

from draft_tournament import match_entry, new_event, scorecard, validate_score


class CardChanged(ValueError):
    pass


def ensure_tables(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS draft_events (
        id TEXT PRIMARY KEY, owner TEXT NOT NULL COLLATE NOCASE,
        data TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1)''')
    conn.execute('CREATE INDEX IF NOT EXISTS draft_owner ON draft_events(owner)')
    conn.execute('''CREATE TABLE IF NOT EXISTS draft_matches (
        event_id TEXT NOT NULL, slot TEXT NOT NULL, game_id INTEGER NOT NULL UNIQUE,
        PRIMARY KEY(event_id, slot))''')
    # A deleted game ID can be reused by SQLite. Never attach a future game
    # to the old match, even if deletion was performed outside the scorecard.
    conn.execute('''CREATE TRIGGER IF NOT EXISTS draft_unlink AFTER DELETE ON games
        BEGIN
            UPDATE draft_events SET version=version+1 WHERE id IN
                (SELECT event_id FROM draft_matches WHERE game_id=OLD.id);
            DELETE FROM draft_matches WHERE game_id=OLD.id;
        END''')


def linked_game_ids(conn):
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='draft_matches'").fetchone():
        return set()
    return {row[0] for row in conn.execute('SELECT game_id FROM draft_matches')}


def linked_event(conn, game_id):
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='draft_matches'").fetchone():
        return None
    row = conn.execute('SELECT event_id FROM draft_matches WHERE game_id=?', (game_id,)).fetchone()
    return row[0] if row else None


def rename_player(conn, old, new):
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='draft_events'").fetchone():
        return
    for ident, raw in conn.execute('SELECT id, data FROM draft_events').fetchall():
        event = json.loads(raw)
        if old in event['players']:
            for key in ('players', 'picks', 'draw', 'draft_order'):
                if key in event:
                    event[key] = [new if name == old else name for name in event[key]]
            conn.execute('UPDATE draft_events SET data=?, version=version+1 WHERE id=?',
                         (json.dumps(event), ident))


def event_list(conn, owner):
    ensure_tables(conn)
    events = []
    for ident, raw, count in conn.execute('''SELECT e.id, e.data, COUNT(m.slot)
            FROM draft_events e LEFT JOIN draft_matches m ON m.event_id=e.id
            WHERE e.owner=? GROUP BY e.id ORDER BY e.rowid DESC''', (owner,)):
        data = json.loads(raw)
        events.append(dict(id=ident, name=data['name'], day=data['day'], location=data['location'],
                           played=count))
    return sorted(events, key=lambda e: e['day'], reverse=True)


def create_event(conn, owner, body):
    ensure_tables(conn)
    event = new_event(body, owner, (r[0] for r in conn.execute('SELECT full_name FROM players')))
    ident = secrets.token_hex(16)
    conn.execute('INSERT INTO draft_events (id,owner,data) VALUES (?,?,?)',
                 (ident, owner, json.dumps(event)))
    return scorecard(dict(event, id=ident, version=1), {})


def _load(conn, owner, ident):
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='draft_events'").fetchone():
        return None
    row = conn.execute('SELECT data, version FROM draft_events WHERE id=? AND owner=?',
                       (ident, owner)).fetchone()
    if not row:
        return None
    event = dict(json.loads(row[0]), id=ident, version=row[1])
    cur = conn.execute('''SELECT m.slot, g.* FROM draft_matches m JOIN games g ON g.id=m.game_id
                          WHERE m.event_id=? AND g.entered_by=? COLLATE NOCASE''', (ident, owner))
    columns = [c[0] for c in cur.description]
    saved = {r[0]: dict(zip(columns, r)) for r in cur}
    return event, saved


def read_card(conn, owner, ident):
    loaded = _load(conn, owner, ident)
    return scorecard(*loaded) if loaded else None


def _pick(event, card, body):
    if not card['ready'] or card['locked']:
        raise ValueError('Draft partners after pool play and before scoring the semifinals.')
    pick = next((p for p in card['draft'] if str(p['number']) == str(body.get('number'))), None)
    partner = body.get('partner')
    if not pick or partner not in pick['choices']:
        raise ValueError('Choose an available partner.')
    event['draft_order'] = [r['name'] for r in card['order']]
    event['picks'] = event['picks'][:pick['number'] - 1] + [partner]


def _save_game(conn, owner, event, match, body):
    from create_games_database import create_game

    a, b = validate_score(body.get('a'), body.get('b'))
    comment = body.get('comment', match['comment'])
    if not isinstance(comment, str) or len(comment) > 2000:
        raise ValueError('Keep the game comment under 2,000 characters.')
    winner, loser = (match['left'], match['right']) if a > b else (match['right'], match['left'])
    now = datetime.now(ZoneInfo(event['timezone']))
    stamp = now.strftime('%Y-%m-%d %H:%M:%S')
    values = (*winner, max(a, b), *loser, min(a, b), stamp, comment.strip())
    if match['game_id']:
        conn.execute('''UPDATE games SET winner1=?, winner2=?, winner_score=?, loser1=?, loser2=?,
                        loser_score=?, updated_at=?, comments=?, updated_by=?
                        WHERE id=? AND entered_by=? COLLATE NOCASE''',
                     (*values, owner, match['game_id'], owner))
        return match['game_id']
    for player in winner + loser:
        conn.execute('''INSERT INTO players (full_name, created_at, updated_at)
                        SELECT ?, ?, ? WHERE NOT EXISTS
                        (SELECT 1 FROM players WHERE full_name=? COLLATE NOCASE)''',
                     (player, stamp, stamp, player))
    played = event['day'] + now.strftime(' %H:%M:%S')
    game_id = create_game(conn, (played, *values, event['timezone'], owner, event['location']),
                          division=event['division'], commit=False)
    conn.execute('INSERT INTO draft_matches VALUES (?,?,?)', (event['id'], match['key'], game_id))
    return game_id


def change_event(conn, owner, ident, body):
    """Serialize concurrent phones and browsers. The caller commits on success."""
    conn.execute('BEGIN IMMEDIATE')
    loaded = _load(conn, owner, ident)
    if not loaded:
        return None, None
    event, saved = loaded
    if str(event['version']) != str(body.get('version')):
        raise CardChanged('This scorecard changed. Refresh it before saving again.')
    card = scorecard(event, saved)
    action = body.get('action')
    if action == 'add':
        body = match_entry(card, body)
        action = 'score'
    change = None
    if action == 'pick':
        _pick(event, card, body)
    elif action in ('score', 'clear'):
        match = next((g for g in card['games'] if g['key'] == body.get('key')), None)
        if not match:
            raise ValueError('Finish the earlier rounds first.')
        later = any(g['game_id'] and g['round'] > max(3, match['round']) for g in card['games'])
        if action == 'clear':
            if not match['game_id'] or later:
                raise ValueError('Clear the later playoff games first.')
            conn.execute('DELETE FROM games WHERE id=? AND entered_by=? COLLATE NOCASE',
                         (match['game_id'], owner))
            change = ('Deleted', match['game_id'], match['left'] + match['right'])
        else:
            if match['round'] == 4 and later:
                a, b = validate_score(body.get('a'), body.get('b'))
                if (a > b) != (match['a'] > match['b']):
                    raise ValueError('Clear both placement scores before reversing a semifinal.')
            game_id = _save_game(conn, owner, event, match, body)
            change = ('Edited' if match['game_id'] else 'Added', game_id, [])
        # A changed pool order only invalidates picks while the draft is
        # unlocked. Clearing the last semifinal also unlocks the draft.
        if event['picks'] and (match['round'] <= 3 or action == 'clear'):
            revised = read_card(conn, owner, ident)
            if not revised['locked'] and (not revised['ready'] or revised['revised']):
                event['picks'] = []
                event.pop('draft_order', None)
    else:
        raise ValueError('Choose a score or draft pick.')
    event.pop('id')
    event.pop('version')
    conn.execute('UPDATE draft_events SET data=?, version=version+1 WHERE id=? AND owner=?',
                 (json.dumps(event), ident, owner))
    return read_card(conn, owner, ident), change


def recap_card(conn, owner, game_ids):
    """Only enrich an exact ten-game selection from the signed-in creator."""
    if not owner or len(game_ids) != 10:
        return None
    ident = linked_event(conn, game_ids[0])
    if ident:
        card = read_card(conn, owner, ident)
        if card and card['complete'] and {g['game_id'] for g in card['games']} == set(game_ids):
            return card
    return None
