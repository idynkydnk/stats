"""Normalize each history once, keeping the original labels in that database."""
from contextlib import closing
import os
from pathlib import Path
import re
import sqlite3

from game_locations import game_location
from location_functions import TABLES

NAME = 'game-location-format-2026-12-24'


def _complete(conn):
    return (conn.execute("SELECT 1 FROM sqlite_master WHERE name='location_migrations'").fetchone()
            and conn.execute('SELECT 1 FROM location_migrations WHERE name=?', (NAME,)).fetchone())


def format_history(conn):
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
