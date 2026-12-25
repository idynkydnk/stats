"""Correct the April 5 men's doubles session in the Florida recap histories."""
from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3

from game_locations import game_location

NAME = 'frenchys-2026-04-05'
DAY = '2026-04-05'
OASIS = game_location('The Oasis')
FRENCHYS = game_location("Frenchy's Rockaway Grill")


def _completed(conn):
    return (conn.execute("SELECT 1 FROM sqlite_master WHERE name='location_migrations'").fetchone()
            and conn.execute('SELECT 1 FROM location_migrations WHERE name=?', (NAME,)).fetchone())


def correct_database(conn):
    """Keep the original rows and never overwrite a later manual edit."""
    if _completed(conn):
        return 0
    with conn:
        conn.execute('BEGIN IMMEDIATE')
        if _completed(conn):
            return 0
        conn.execute('CREATE TABLE IF NOT EXISTS location_migrations (name TEXT PRIMARY KEY)')
        conn.execute('''CREATE TABLE IF NOT EXISTS location_migration_audit (
            migration TEXT, game_key TEXT, before_json TEXT, new_location TEXT,
            PRIMARY KEY (migration, game_key))''')
        columns = {r[1] for r in conn.execute('PRAGMA table_info(games)')}
        division = " AND coalesce(division, 'open')='open'" if 'division' in columns else ''
        cur = conn.cursor()
        cur.row_factory = sqlite3.Row
        rows = cur.execute('''SELECT * FROM games WHERE substr(game_date,1,10)=?
            AND trim(location) COLLATE NOCASE IN (?, ?)''' + division, (DAY, OASIS, 'The Oasis')).fetchall()
        for row in rows:
            conn.execute('INSERT INTO location_migration_audit VALUES (?,?,?,?)',
                         (NAME, f'games:{row["id"]}', json.dumps(dict(row)), FRENCHYS))
            conn.execute("UPDATE games SET location=?, updated_at=datetime('now') WHERE id=?",
                         (FRENCHYS, row['id']))
        conn.execute('INSERT INTO location_migrations VALUES (?)', (NAME,))
        return len(rows)


def migrate(site_database):
    """Check the two shared Florida sources first so the site marker covers all three."""
    site = Path(site_database).resolve()
    root = Path(os.environ.get('STATS_PRIVATE_DATA_DIR') or site.parent / 'private_data')
    with closing(sqlite3.connect(site.as_uri() + '?mode=rw', uri=True, timeout=30)) as conn:
        if _completed(conn):
            return 0
        changed = 0
        accounts = conn.execute("SELECT id FROM private_accounts WHERE lower(username) IN ('dan','tyler')")
        for (account_id,) in accounts.fetchall():
            if not re.fullmatch('[0-9a-f]{32}', account_id):
                continue
            path = root / (account_id + '.db')
            if path.is_file():
                with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=rw', uri=True, timeout=30)) as private:
                    changed += correct_database(private)
        return changed + correct_database(conn)
