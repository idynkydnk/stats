from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from migrations.frenchys_april_2026 import correct_database, migrate


OASIS = 'The Oasis, Dunedin, Florida, USA'
BEACH = "Frenchy's Rockaway Grill, Clearwater, Florida, USA"
TK = 'TK, Hermosa Beach, California, USA'


class FrenchysAprilTests(unittest.TestCase):
    def history(self, path=':memory:'):
        db = sqlite3.connect(path)
        self.addCleanup(db.close)
        with db:
            db.execute('''CREATE TABLE games (id INTEGER PRIMARY KEY, game_date TEXT, location TEXT,
                division TEXT, updated_at TEXT, winner_score INTEGER, entered_by TEXT)''')
            db.executemany("INSERT INTO games VALUES (?, ?, ?, ?, 'old', 22, 'kyle')", [
                (1, '2026-04-05 11:09:03', OASIS, 'open'),
                (2, '2026-04-05 12:24:13', 'The Oasis', None),
                (3, '2026-04-05 07:01:52', TK, 'open'),
                (4, '2026-04-04 23:59:59', OASIS, 'open'),
                (5, '2026-04-06 00:00:00', OASIS, 'open'),
                (6, '2026-04-05', OASIS, 'women'),
                (7, '2026-04-05', None, 'open'),
                (8, '2026-04-05', BEACH, 'open'),
            ])
        return db

    def test_only_april_fifth_oasis_mens_games_change_once(self):
        db = self.history()
        before = db.execute('SELECT * FROM games ORDER BY id').fetchall()
        self.assertEqual(correct_database(db), 2)
        after = db.execute('SELECT * FROM games ORDER BY id').fetchall()
        self.assertEqual(after[2:], before[2:])
        for old, new in zip(before[:2], after[:2]):
            self.assertEqual(new[2], BEACH)
            self.assertNotEqual(new[4], old[4])
            self.assertEqual(new[:2] + new[3:4] + new[5:], old[:2] + old[3:4] + old[5:])
            audit = db.execute('SELECT before_json FROM location_migration_audit WHERE game_key=?',
                               (f'games:{old[0]}',)).fetchone()
            self.assertEqual(json.loads(audit[0])['location'], old[2])
        with db:
            db.execute('UPDATE games SET location=? WHERE id=1', (OASIS,))
        self.assertEqual(correct_database(db), 0)
        self.assertEqual(db.execute('SELECT location FROM games WHERE id=1').fetchone()[0], OASIS)

    def test_failure_rolls_back_and_can_retry(self):
        db = self.history()
        db.execute("""CREATE TRIGGER fail BEFORE UPDATE ON games WHEN old.id=2
                      BEGIN SELECT raise(ABORT, 'failed'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            correct_database(db)
        self.assertEqual(db.execute('SELECT location FROM games WHERE id=1').fetchone()[0], OASIS)
        db.execute('DROP TRIGGER fail')
        self.assertEqual(correct_database(db), 2)

    def test_only_florida_recap_histories_are_in_scope(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        site = Path(folder.name) / 'stats.db'
        db = self.history(site)
        with db:
            db.execute('CREATE TABLE private_accounts (id TEXT, username TEXT)')
            for char, user in [('a', 'Dan'), ('b', 'tyler'), ('c', 'unrelated')]:
                db.execute('INSERT INTO private_accounts VALUES (?,?)', (char * 32, user))
                self.history(site.parent / (char * 32 + '.db'))
        with patch.dict(os.environ, STATS_PRIVATE_DATA_DIR=folder.name):
            self.assertEqual(migrate(site), 6)
            self.assertEqual(migrate(site), 0)
        for char, expected in [('a', BEACH), ('b', BEACH), ('c', OASIS)]:
            with closing(sqlite3.connect(site.parent / (char * 32 + '.db'))) as account:
                self.assertEqual(account.execute('SELECT location FROM games WHERE id=1').fetchone()[0], expected)
