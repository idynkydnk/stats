"""Normalize each history once, keeping the original labels in that database."""
from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3

from game_locations import game_location
from location_functions import TABLES

NAME = 'game-location-format-2026-12-24'
EIGHTH_STREET_RENAME = 'hermosa-eighth-street-2026-12-25'
EIGHTH_STREET = '8th Street, Hermosa Beach, California, USA'


def _complete(conn, name=NAME):
    return (conn.execute("SELECT 1 FROM sqlite_master WHERE name='location_migrations'").fetchone()
            and conn.execute('SELECT 1 FROM location_migrations WHERE name=?', (name,)).fetchone())


def format_history(conn):
    return _initial_format(conn) + _rename_eighth_street(conn)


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


def _rename_eighth_street(conn):
    """Update already-formatted histories and remembered venues, across all years."""
    if _complete(conn, EIGHTH_STREET_RENAME):
        return 0
    with conn:
        conn.execute('BEGIN IMMEDIATE')
        if _complete(conn, EIGHTH_STREET_RENAME):
            return 0
        conn.execute('''CREATE TABLE IF NOT EXISTS location_migration_audit (
            migration TEXT, game_key TEXT, before_json TEXT, new_location TEXT,
            PRIMARY KEY (migration, game_key))''')
        count = 0
        for table in (*TABLES.values(), 'site_users'):
            field = 'last_location' if table == 'site_users' else 'location'
            columns = {r[1] for r in conn.execute(f'PRAGMA table_info({table})')}
            if field not in columns:
                continue
            touch = table != 'site_users' and 'updated_at' in columns
            timestamp = 'updated_at' if touch else 'NULL'
            rows = conn.execute(f"""SELECT rowid, {field}, {timestamp} FROM {table}
                WHERE trim({field}) LIKE '8th%' AND {field} != ?""", (EIGHTH_STREET,)).fetchall()
            for key, old, modified in rows:
                if game_location(old) != EIGHTH_STREET:
                    continue
                before = {field: old}
                if touch:
                    before['updated_at'] = modified
                conn.execute('INSERT INTO location_migration_audit VALUES (?,?,?,?)',
                             (EIGHTH_STREET_RENAME, f'{table}:{key}', json.dumps(before), EIGHTH_STREET))
                extra = ", updated_at=datetime('now')" if touch else ''
                conn.execute(f'UPDATE {table} SET {field}=?{extra} WHERE rowid=?', (EIGHTH_STREET, key))
                count += 1
        conn.execute('INSERT INTO location_migrations VALUES (?)', (EIGHTH_STREET_RENAME,))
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
