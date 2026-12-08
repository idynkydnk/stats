"""Copy a verified day from Tyler to KT Stats with explicit duplicate protection.

Run on the hosting server. The default is a read-only count; --apply requires
the expected number of games. Databases and backups stay on that server.
"""
import argparse
from contextlib import closing
from datetime import date, timedelta
import json
import os
from pathlib import Path
import sqlite3
import sys
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from shared_game_copies import GAME_TABLES, ensure_shared_game_links


def copy_day(path, day, *, apply=False, expected_count=None):
    path = Path(path).resolve()
    start = date.fromisoformat(day)
    bounds = (start.isoformat(), (start + timedelta(days=1)).isoformat())
    key = 'tyler-to-kyle-' + day
    root = Path(os.environ.get('STATS_PRIVATE_DATA_DIR') or path.parent / 'private_data').resolve()
    with closing(sqlite3.connect(path.as_uri() + '?mode=rw', uri=True, timeout=60)) as conn, conn:
        conn.row_factory = sqlite3.Row
        accounts = conn.execute("SELECT id FROM private_accounts WHERE lower(username)='tyler'").fetchall()
        if len(accounts) != 1:
            raise ValueError('Expected one Tyler account')
        source_path = root / (accounts[0]['id'] + '.db')
        if not source_path.is_file():
            raise ValueError('Tyler database unavailable')
        conn.execute('ATTACH DATABASE ? AS source', (str(source_path),))
        if apply:
            for database in ('main', 'source'):
                if conn.execute(f'PRAGMA {database}.journal_mode').fetchone()[0].lower() == 'wal':
                    raise ValueError('Rollback journals required for an atomic copy')
            conn.execute('BEGIN IMMEDIATE')
        else:
            conn.execute('BEGIN')
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='shared_game_imports'").fetchone():
            prior = conn.execute('SELECT counts_json FROM shared_game_imports WHERE import_key=?', (key,)).fetchone()
            if prior:
                return dict(day=day, counts=json.loads(prior[0]), already_applied=True)
        rows_by_table = {}
        for table in GAME_TABLES:
            columns = {row[1] for row in conn.execute(f'PRAGMA source.table_info({table})')}
            if not columns:
                rows_by_table[table] = []
                continue
            if not {'entered_by', 'game_date'} <= columns:
                raise ValueError('Missing game ownership or date in ' + table)
            rows_by_table[table] = conn.execute(f'''SELECT * FROM source.{table}
                WHERE game_date >= ? AND game_date < ? AND lower(trim(entered_by))='tyler'
                ORDER BY game_date, id''', bounds).fetchall()
        counts = {table: len(rows) for table, rows in rows_by_table.items()}
        result = dict(day=day, counts=counts, already_applied=False)
        if not apply:
            return result
        if not sum(counts.values()) or expected_count != sum(counts.values()):
            raise ValueError('Game count does not match the verified session')

        # Both databases are reserved against writers before taking backups.
        # Separate read connections see exactly the still-unmodified records.
        backup = path.parent / 'backups' / (key + '-' + uuid.uuid4().hex)
        backup.mkdir(mode=0o700, parents=True)
        for label, original in [('stats', path), ('tyler', source_path)]:
            destination = backup / (label + '.db')
            with closing(sqlite3.connect(original.as_uri() + '?mode=ro', uri=True)) as src, \
                    closing(sqlite3.connect(destination)) as target:
                src.backup(target)
                if target.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                    raise RuntimeError('Backup integrity check failed')
            destination.chmod(0o600)
        for database in ('main', 'source'):
            ensure_shared_game_links(conn, database)
        for table, rows in rows_by_table.items():
            destination_columns = {row[1] for row in conn.execute(f'PRAGMA main.table_info({table})')}
            for row in rows:
                record = dict(row)
                source_id = record.pop('id')
                if set(record) - destination_columns:
                    raise ValueError('Destination cannot preserve all game fields in ' + table)
                link = conn.execute('SELECT shared_id FROM source.shared_game_links WHERE kind=? AND game_id=?',
                                    (table, source_id)).fetchone()
                shared_id = link[0] if link else uuid.uuid4().hex
                if conn.execute('SELECT 1 FROM main.shared_game_links WHERE kind=? AND shared_id=?',
                                (table, shared_id)).fetchone():
                    continue
                columns = ','.join('"' + name + '"' for name in record)
                placeholders = ','.join('?' for _ in record)
                copied_id = conn.execute(f'INSERT INTO main.{table} ({columns}) VALUES ({placeholders})',
                                         list(record.values())).lastrowid
                conn.execute('INSERT OR IGNORE INTO source.shared_game_links VALUES (?,?,?)',
                             (table, source_id, shared_id))
                conn.execute('INSERT INTO main.shared_game_links VALUES (?,?,?)', (table, copied_id, shared_id))
        # New game rows invalidate response caches; clear derived owner rankings.
        for table in ('trueskill_rankings', 'doubles_player_last_played', 'sessions'):
            if conn.execute('SELECT 1 FROM sqlite_master WHERE name=?', (table,)).fetchone():
                conn.execute('DELETE FROM ' + table)
        conn.execute('''CREATE TABLE IF NOT EXISTS shared_game_imports (
            import_key TEXT PRIMARY KEY, counts_json TEXT NOT NULL,
            completed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)''')
        conn.execute('INSERT INTO shared_game_imports(import_key,counts_json) VALUES (?,?)', (key, json.dumps(counts)))
        conn.commit()
        (backup / 'report.json').write_text(json.dumps(result, indent=2))
        return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', required=True)
    parser.add_argument('--date', required=True)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--expected-count', type=int)
    args = parser.parse_args()
    print(json.dumps(copy_day(args.database, args.date, apply=args.apply, expected_count=args.expected_count)))
