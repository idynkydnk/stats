"""Normalize each history once, keeping the original labels in that database."""
from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3

from game_locations import game_location, canonical_review_venue
from location_functions import TABLES

NAME = 'game-location-format-2026-12-24'
EIGHTH_STREET_RENAME = 'hermosa-eighth-street-2026-12-25'
EIGHTH_STREET = '8th Street, Hermosa Beach, California, USA'
SHORT_COURT_LABELS = 'short-court-labels-2026-12-26'
KELLY_AND_UVS = 'kelly-courts-university-village-south-v1'


def _complete(conn, name=NAME):
    return (conn.execute("SELECT 1 FROM sqlite_master WHERE name='location_migrations'").fetchone()
            and conn.execute('SELECT 1 FROM location_migrations WHERE name=?', (name,)).fetchone())


def format_history(conn):
    count = _initial_format(conn)
    count += _rename_venues(conn, EIGHTH_STREET_RENAME, '8th%',
                            lambda old: EIGHTH_STREET if game_location(old) == EIGHTH_STREET else old)
    count += _rename_venues(conn, SHORT_COURT_LABELS, '%courts%', canonical_review_venue)
    # Histories that ran the original shortening need a separate, idempotent pass.
    return count + _rename_venues(conn, KELLY_AND_UVS, '%', _kelly_and_uvs)


def _kelly_and_uvs(value):
    label = canonical_review_venue(value)
    if label.split(',', 1)[0] in ('Kelly Courts', 'University Village South'):
        return label
    return value


def _initial_format(conn):
    if _complete(conn):
        return 0
    with conn:
        conn.execute('BEGIN IMMEDIATE')
        if _complete(conn):
            return 0
        conn.execute('CREATE TABLE IF NOT EXISTS location_migrations (name TEXT PRIMARY KEY)')
        conn.execute('''CREATE TABLE IF NOT EXISTS game_location_originals (
            game_table TEXT, game_id INTEGER, location TEXT, updated_at TEXT,
            PRIMARY KEY(game_table, game_id))''')
        count = 0
        for table in TABLES.values():
            columns = {r[1] for r in conn.execute(f'PRAGMA table_info({table})')}
            if 'location' not in columns:
                continue
            timestamp = 'updated_at' if 'updated_at' in columns else 'NULL'
            touch = ", updated_at=datetime('now')" if 'updated_at' in columns else ''
            labels = conn.execute(f"SELECT DISTINCT location FROM {table} WHERE trim(coalesce(location,''))<>''").fetchall()
            for (old,) in labels:
                new = game_location(old)
                if old == new:
                    continue
                conn.execute(f'''INSERT INTO game_location_originals
                    SELECT ?, id, location, {timestamp} FROM {table} WHERE location=?''', (table, old))
                count += conn.execute(f'UPDATE {table} SET location=?{touch} WHERE location=?', (new, old)).rowcount
        conn.execute('INSERT INTO location_migrations VALUES (?)', (NAME,))
        return count


def _rename_venues(conn, migration, pattern, rename):
    """Update already-formatted histories and remembered venues, across all years."""
    if _complete(conn, migration):
        return 0
    with conn:
        conn.execute('BEGIN IMMEDIATE')
        if _complete(conn, migration):
            return 0
        conn.execute('''CREATE TABLE IF NOT EXISTS location_migration_audit (
            migration TEXT, game_key TEXT, before_json TEXT, new_location TEXT,
            PRIMARY KEY (migration, game_key))''')
        count = 0
        reviews = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='location_review_versions'").fetchone()
        for kind, table in (*TABLES.items(), (None, 'site_users')):
            field = 'last_location' if table == 'site_users' else 'location'
            columns = {r[1] for r in conn.execute(f'PRAGMA table_info({table})')}
            if field not in columns:
                continue
            touch = table != 'site_users' and 'updated_at' in columns
            timestamp = 'updated_at' if touch else 'NULL'
            rows = conn.execute(f"""SELECT rowid, {field}, {timestamp} FROM {table}
                WHERE trim({field}) LIKE ?""", (pattern,)).fetchall()
            for key, old, modified in rows:
                new = rename(old)
                if new == old:
                    continue
                before = {field: old}
                if touch:
                    before['updated_at'] = modified
                conn.execute('INSERT INTO location_migration_audit VALUES (?,?,?,?)',
                             (migration, f'{table}:{key}', json.dumps(before), new))
                extra = ", updated_at=datetime('now')" if touch else ''
                conn.execute(f'UPDATE {table} SET {field}=?{extra} WHERE rowid=?', (new, key))
                if reviews and kind:
                    # Only the matching applied value follows the rename. Keep the
                    # original for undo and never accept a concurrent location edit.
                    conn.execute("""UPDATE location_review_versions SET applied=?
                        WHERE kind=? AND game_id=? AND applied=?""", (new, kind, key, old))
                count += 1
        conn.execute('INSERT INTO location_migrations VALUES (?)', (migration,))
        return count


def migrate(site_database):
    site = Path(site_database).resolve()
    root = Path(os.environ.get('STATS_PRIVATE_DATA_DIR') or site.parent / 'private_data')
    with closing(sqlite3.connect(site.as_uri() + '?mode=rw', uri=True, timeout=30)) as conn:
        count = format_history(conn)
        accounts = []
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='private_accounts'").fetchone():
            accounts = [r[0] for r in conn.execute('SELECT id FROM private_accounts')]
    for account in accounts:
        if not re.fullmatch('[0-9a-f]{32}', account):
            continue
        path = root / (account + '.db')
        if path.is_file():
            with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=rw', uri=True, timeout=30)) as conn:
                count += format_history(conn)
    return count
