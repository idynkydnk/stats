"""Capitalize the two player names reported on Tyler's standings."""
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile

NAME = 'tyler-player-capitalization-2026-12-07'
NAMES = {name.casefold(): name for name in ('Mathias Sengberg', 'Scott Tollefson')}
TABLES = ('games', 'vollis_games', 'other_games', 'players')


def correct_database(conn, usernames, personal=False):
    """Keep original rows and change only names, plus game sync timestamps."""
    conn.row_factory = sqlite3.Row
    conn.execute('BEGIN IMMEDIATE')
    try:
        conn.execute('CREATE TABLE IF NOT EXISTS player_corrections (name TEXT PRIMARY KEY)')
        conn.execute('''CREATE TABLE IF NOT EXISTS player_correction_audit (
            correction TEXT, game_key TEXT, before_json TEXT,
            PRIMARY KEY(correction, game_key))''')
        completed = conn.execute('SELECT 1 FROM player_corrections WHERE name=?', (NAME,)).fetchone()
        if not completed:
            for table in TABLES:
                columns = {r['name'] for r in conn.execute(f'PRAGMA table_info({table})')}
                slots = (['full_name'] if table == 'players' and 'full_name' in columns else
                         sorted(c for c in columns if re.fullmatch(r'(winner|loser)\d*', c)))
                if not slots:
                    continue
                # Shared profiles belong to everyone; correct Tyler's own roster.
                if table == 'players' and not personal:
                    continue
                for row in conn.execute(f'SELECT * FROM {table}').fetchall():
                    owner = (row['entered_by'] or '').strip().casefold() if 'entered_by' in columns else ''
                    if not personal and owner not in usernames:
                        continue
                    replacements = {c: NAMES[row[c].strip().casefold()] for c in slots
                                    if isinstance(row[c], str) and row[c].strip().casefold() in NAMES
                                    and row[c] != NAMES[row[c].strip().casefold()]}
                    if not replacements:
                        continue
                    conn.execute('INSERT INTO player_correction_audit VALUES (?,?,?)',
                                 (NAME, f'{table}:{row["id"]}', json.dumps(dict(row))))
                    assignments = ', '.join(f'{c}=?' for c in replacements)
                    if 'updated_at' in columns:
                        assignments += ", updated_at=datetime('now')"
                    conn.execute(f'UPDATE {table} SET {assignments} WHERE id=?',
                                 [*replacements.values(), row['id']])
            # Rebuild suggestions from actual history, preserving names in other owners' games.
            if conn.execute("SELECT 1 FROM sqlite_master WHERE name='doubles_player_last_played'").fetchone():
                for key in NAMES:
                    conn.execute('DELETE FROM doubles_player_last_played WHERE lower(trim(player_name))=?', (key,))
                    conn.execute('''INSERT INTO doubles_player_last_played(player_name,last_game_date)
                        SELECT name,max(game_date) FROM (
                            SELECT winner1 AS name,game_date FROM games UNION ALL
                            SELECT winner2,game_date FROM games UNION ALL
                            SELECT loser1,game_date FROM games UNION ALL
                            SELECT loser2,game_date FROM games
                        ) WHERE lower(trim(name))=? GROUP BY name''', (key,))
            conn.execute('INSERT INTO player_corrections VALUES (?)', (NAME,))
        changes = []
        for key, before in conn.execute('SELECT game_key,before_json FROM player_correction_audit WHERE correction=?', (NAME,)):
            table, row_id = key.split(':')
            after = conn.execute(f'SELECT * FROM {table} WHERE id=?', (row_id,)).fetchone()
            changes.append(dict(key=key, before=json.loads(before), after=dict(after) if after else None))
        conn.commit()
        return changes
    except Exception:
        conn.rollback()
        raise


def migrate(site_database):
    site_database = Path(site_database).resolve()
    destination = site_database.parent / 'backups' / NAME / 'report.json'
    if destination.exists():
        return
    with sqlite3.connect(site_database) as conn:
        usernames = {row[0].strip().casefold() for row in conn.execute('''SELECT username FROM site_users
            WHERE lower(trim(username))='tyler' OR lower(trim(player_name))='tyler weston' ''')}
        if not usernames:
            raise ValueError('Tyler account not found')
        accounts = [(row[0], row[1]) for row in conn.execute('SELECT id,username FROM private_accounts')
                    if row[1].strip().casefold() in usernames]
    private_root = Path(os.environ.get('STATS_PRIVATE_DATA_DIR') or site_database.parent / 'private_data')
    databases = [(site_database, 'KT Stats', False)] + [
        (private_root / (account_id + '.db'), username, True) for account_id, username in accounts]
    for path, _, _ in databases:
        if not path.is_file():
            raise FileNotFoundError(path)
    results = []
    for path, owner, personal in databases:
        with sqlite3.connect('file:' + str(path) + '?mode=rw', uri=True, timeout=30) as conn:
            changes = correct_database(conn, usernames, personal)
            results.append(dict(owner=owner, changes=changes))
    report = dict(correction=NAME, databases=results)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w', dir=destination.parent, delete=False) as output:
        json.dump(report, output, indent=2)
        temporary = output.name
    os.replace(temporary, destination)
    return report
