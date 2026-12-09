"""Shared game identities and conservative matching for combined browsing.

Explicit links identify copied history. Independent entries can also match
across accounts by their complete result and nearby times. Matching never
changes an account's saved history or combines two entries from one account.
"""
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from player_identity import player_name_identity_key

GAME_TABLES = ('games', 'vollis_games', 'other_games')
ENTRY_TIME_TOLERANCE = timedelta(minutes=5)


def _match_details(table, game):
    """Require a timed, scored result with every participant identified."""
    value = game.get('game_date')
    if not isinstance(value, str) or len(value.strip()) <= 10:
        return None
    try:
        played = datetime.fromisoformat(value.strip())
        if played.tzinfo is None and game.get('entered_timezone'):
            played = played.replace(tzinfo=ZoneInfo(game['entered_timezone']))
    except (ValueError, TypeError, ZoneInfoNotFoundError):
        return None
    aware = played.tzinfo is not None
    if aware:
        played = played.astimezone(timezone.utc).replace(tzinfo=None)

    if table == 'games':
        fields = [('winner1', 'winner2'), ('loser1', 'loser2')]
        category = (player_name_identity_key(game.get('division') or 'open'),)
    elif table == 'vollis_games':
        fields = [('winner',), ('loser',)]
        category = ()
    else:
        category = tuple(player_name_identity_key(game.get(key) or '')
                         for key in ('game_type', 'game_name'))
        if not all(category):
            return None
        fields = [tuple(f'{side}{i}' for i in range(1, 16)
                        if game.get(f'{side}{i}')) for side in ('winner', 'loser')]
    sides = []
    participants = []
    for side, columns in zip(('winner', 'loser'), fields):
        names = [player_name_identity_key(game.get(column) or '') for column in columns]
        score = game.get(side + '_score')
        if (not names or any(not name or '?' in name for name in names)
                or len(set(names)) != len(names) or score is None):
            return None
        participants.extend(names)
        # Individual scores belong to their player even if entry order differs.
        roster = tuple(sorted((name, game.get(column + '_score'))
                              for name, column in zip(names, columns)))
        sides.append((roster, score))
    if len(set(participants)) != len(participants):
        return None
    tied = game.get('is_tie') == 1
    if tied:
        sides.sort()
    return (aware, category, tied, tuple(sides)), played, player_name_identity_key(game.get('location') or '')


def independently_entered_duplicates(table, records):
    """Yield snapshot IDs to hide, keeping the earliest selected source's row.

    Each record is (source priority, game with a namespaced ID). Explicitly
    linked rows are excluded by the caller: their identities take precedence.
    Group chronologically so reversing the viewer does not change the matching.
    A group has at most one entry per account and spans at most five minutes;
    similar results cannot form a chain that swallows later rematches.
    """
    buckets = defaultdict(list)
    for source, game in records:
        details = _match_details(table, game)
        if details is not None:
            key, played, location = details
            buckets[key].append((played, source, game['id'], location))

    def duplicates(group):
        members = sorted(group['members'])
        return [game_id for _, game_id in members[1:]]

    for entries in buckets.values():
        groups = deque()
        for played, source, game_id, location in sorted(entries):
            while groups and played - groups[0]['start'] > ENTRY_TIME_TOLERANCE:
                yield from duplicates(groups.popleft())
            match = next((group for group in groups
                          if source not in group['sources']
                          and (not location or not group['location'] or location == group['location'])), None)
            if match is None:
                match = dict(start=played, location=location, sources=set(), members=[])
                groups.append(match)
            match['sources'].add(source)
            match['members'].append((source, game_id))
            match['location'] = match['location'] or location
        for group in groups:
            yield from duplicates(group)


def ensure_shared_game_links(conn, database='main'):
    if database not in {'main', 'source'}:
        raise ValueError('Unsupported database')
    conn.execute(f'''CREATE TABLE IF NOT EXISTS {database}.shared_game_links (
        kind TEXT NOT NULL,
        game_id INTEGER NOT NULL,
        shared_id TEXT NOT NULL CHECK(length(shared_id) > 0),
        PRIMARY KEY(kind, game_id),
        UNIQUE(kind, shared_id)
    )''')
    for table in GAME_TABLES:
        if conn.execute(f'SELECT 1 FROM {database}.sqlite_master WHERE name=?', (table,)).fetchone():
            # SQLite may reuse a deleted game's integer ID. A new game must not
            # inherit that old game's link, including when deleted via raw SQL.
            conn.execute(f'''CREATE TRIGGER IF NOT EXISTS {database}.shared_game_delete_{table}
                AFTER DELETE ON {table} BEGIN
                DELETE FROM shared_game_links WHERE kind='{table}' AND game_id=OLD.id;
                END''')


def shared_game_links(conn):
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='shared_game_links'").fetchone():
        return {}
    return {(kind, game_id): shared_id for kind, game_id, shared_id in
            conn.execute('SELECT kind, game_id, shared_id FROM shared_game_links')}
