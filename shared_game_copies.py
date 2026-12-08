"""Explicit identities for games copied between account histories.

Equal scores, players or timestamps never imply that two games are the same.
Only an operator-created link allows a combined view to count copies once.
"""

GAME_TABLES = ('games', 'vollis_games', 'other_games')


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
