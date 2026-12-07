import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from migrations.correct_tyler_player_capitalization import NAME, correct_database, migrate


def setup_database(conn):
    conn.executescript('''
        CREATE TABLE games(id INTEGER PRIMARY KEY, game_date TEXT, winner1 TEXT, winner2 TEXT,
            loser1 TEXT, loser2 TEXT, winner_score INTEGER, loser_score INTEGER,
            entered_by TEXT, updated_at TEXT);
        INSERT INTO games VALUES (1,'2026-12-06','Mathias sengberg','Scott tollefson',
            'Tyler Weston','Someone McDonald',21,19,'Tyler','old');
        INSERT INTO games VALUES (2,'2026-12-07','Mathias sengberg','Scott tollefson',
            'Tyler Weston','Someone McDonald',21,17,'Kyle','old');
        CREATE TABLE vollis_games(id INTEGER PRIMARY KEY, winner TEXT, loser TEXT, entered_by TEXT);
        INSERT INTO vollis_games VALUES (1,'SCOTT TOLLEFSON','mathias sengberg','Tyler');
        CREATE TABLE other_games(id INTEGER PRIMARY KEY, winner15 TEXT, loser15 TEXT, entered_by TEXT);
        INSERT INTO other_games VALUES (1,' mathias sengberg ','Scott tollefson','Tyler');
        CREATE TABLE players(id INTEGER PRIMARY KEY, full_name TEXT, notes TEXT, photo_path TEXT);
        INSERT INTO players VALUES (1,'Mathias sengberg','Keep notes','keep.jpg');
        INSERT INTO players VALUES (2,'Scott tollefson','Keep notes too','keep2.jpg');
        CREATE TABLE doubles_player_last_played(player_name TEXT PRIMARY KEY, last_game_date TEXT);
        INSERT INTO doubles_player_last_played VALUES ('Mathias sengberg','2026-12-07');
    ''')


class TylerPlayerCapitalizationTests(unittest.TestCase):
    def database(self):
        conn = sqlite3.connect(':memory:')
        setup_database(conn)
        self.addCleanup(conn.close)
        return conn

    def assert_preserved(self, changes):
        for change in changes:
            before, after = change['before'], change['after']
            for key, value in before.items():
                if key in ('winner1', 'winner2', 'winner15', 'loser15', 'winner', 'loser', 'full_name', 'updated_at'):
                    continue
                self.assertEqual(after[key], value)

    def test_shared_correction_uses_entry_owner_not_participation(self):
        conn = self.database()
        changes = correct_database(conn, {'tyler'})
        self.assertEqual(len(changes), 3)
        self.assert_preserved(changes)
        self.assertEqual([tuple(row) for row in conn.execute('SELECT winner1,winner2 FROM games ORDER BY id')],
                         [('Mathias Sengberg', 'Scott Tollefson'), ('Mathias sengberg', 'Scott tollefson')])
        self.assertEqual(conn.execute('SELECT full_name FROM players WHERE id=1').fetchone()[0], 'Mathias sengberg')
        self.assertEqual(dict(conn.execute('SELECT player_name,last_game_date FROM doubles_player_last_played')),
                         {'Mathias Sengberg': '2026-12-06', 'Mathias sengberg': '2026-12-07',
                          'Scott Tollefson': '2026-12-06', 'Scott tollefson': '2026-12-07'})

    def test_personal_history_profiles_and_repeat_preserve_metadata(self):
        conn = self.database()
        changes = correct_database(conn, {'tyler'}, personal=True)
        self.assertEqual(len(changes), 6)
        self.assert_preserved(changes)
        self.assertEqual(tuple(conn.execute('SELECT * FROM players WHERE id=1').fetchone()),
                         (1, 'Mathias Sengberg', 'Keep notes', 'keep.jpg'))
        self.assertEqual(tuple(conn.execute('SELECT * FROM players WHERE id=2').fetchone()),
                         (2, 'Scott Tollefson', 'Keep notes too', 'keep2.jpg'))
        self.assertEqual(changes, correct_database(conn, {'tyler'}, personal=True))
        conn.execute("UPDATE games SET winner1='Later edit' WHERE id=1")
        conn.commit()
        correct_database(conn, {'tyler'}, personal=True)
        self.assertEqual(conn.execute('SELECT winner1 FROM games WHERE id=1').fetchone()[0], 'Later edit')
        audit = conn.execute('SELECT before_json FROM player_correction_audit WHERE game_key=?', ('games:1',)).fetchone()
        self.assertEqual(json.loads(audit[0])['winner1'], 'Mathias sengberg')

    def test_migration_selects_only_tylers_database_and_keeps_private_audit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            site = root / 'stats.db'
            with sqlite3.connect(site) as conn:
                setup_database(conn)
                conn.executescript('''CREATE TABLE site_users(username,player_name);
                    INSERT INTO site_users VALUES ('Tyler','Tyler Weston');
                    INSERT INTO site_users VALUES ('Other','Other Person');
                    CREATE TABLE private_accounts(id,username);
                    INSERT INTO private_accounts VALUES ('a','Tyler');
                    INSERT INTO private_accounts VALUES ('b','Other');''')
            personal = root / 'personal'
            personal.mkdir()
            for account in ('a', 'b'):
                with sqlite3.connect(personal / (account + '.db')) as conn:
                    setup_database(conn)
            with patch.dict(os.environ, {'STATS_PRIVATE_DATA_DIR': str(personal)}):
                report = migrate(site)
                self.assertEqual([db['owner'] for db in report['databases']], ['KT Stats', 'Tyler'])
                self.assertEqual([len(db['changes']) for db in report['databases']], [3, 6])
                self.assertIsNone(migrate(site))
            with sqlite3.connect(personal / 'b.db') as conn:
                self.assertEqual(conn.execute('SELECT winner1 FROM games WHERE id=1').fetchone()[0], 'Mathias sengberg')
            saved = root / 'backups' / NAME / 'report.json'
            self.assertEqual(json.loads(saved.read_text()), report)
            self.assertEqual(saved.stat().st_mode & 0o777, 0o600)


if __name__ == '__main__':
    unittest.main()
