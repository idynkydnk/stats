import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from account_stats_views import build_stats_view, SOURCE_ID_STRIDE
from migrations.copy_tyler_session import copy_day
from shared_game_copies import GAME_TABLES, ensure_shared_game_links
from stats_response_cache import database_revisions


class SharedGameCopiesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.site = self.root / 'stats.db'
        self.private = self.root / 'private_data'
        self.private.mkdir()
        self.source = self.private / ('a' * 32 + '.db')
        env = patch.dict(os.environ, {'STATS_PRIVATE_DATA_DIR': str(self.private)})
        env.start()
        self.addCleanup(env.stop)
        for path in (self.site, self.source):
            with sqlite3.connect(path) as conn:
                for table in GAME_TABLES:
                    conn.execute(f'''CREATE TABLE {table} (
                        id INTEGER PRIMARY KEY, game_date TEXT, winner1 TEXT,
                        winner_score INTEGER, loser1 TEXT, loser_score INTEGER,
                        entered_by TEXT, comments TEXT, entered_timezone TEXT)''')
        with sqlite3.connect(self.site) as conn:
            conn.execute('CREATE TABLE private_accounts (id TEXT, username TEXT)')
            conn.execute('INSERT INTO private_accounts VALUES (?,?)', ('a' * 32, 'tyler'))
        self.game = ('2026-12-07 20:15:00', 'Kyle', 21, 'Tyler', 19,
                     'tyler', 'Keep this comment', 'America/New_York')
        with sqlite3.connect(self.source) as conn:
            for table in GAME_TABLES:
                conn.execute(f'INSERT INTO {table} VALUES (1,?,?,?,?,?,?,?,?)', self.game)
            # Two real games with identical scores, people, and saved time.
            conn.execute('INSERT INTO games VALUES (2,?,?,?,?,?,?,?,?)', self.game)
            conn.execute('INSERT INTO games VALUES (3,?,?,?,?,?,?,?,?)', ('2026-12-06 23:59:59', *self.game[1:]))
            conn.execute('INSERT INTO games VALUES (4,?,?,?,?,?,?,?,?)', ('2026-12-08 00:00:00', *self.game[1:]))
            conn.execute('INSERT INTO games VALUES (5,?,?,?,?,?,?,?,?)', (*self.game[:5], 'dan', *self.game[6:]))
        with sqlite3.connect(self.site) as conn:
            # A matching but unlinked game must remain separate, even with ID 1.
            conn.execute('INSERT INTO games VALUES (1,?,?,?,?,?,?,?,?)', self.game)
        self.tyler = dict(owner='tyler', enabled=True, number=2, account_id='a' * 32)

    def rows(self, path, table='games'):
        with sqlite3.connect(path) as conn:
            return conn.execute(f'SELECT * FROM {table} ORDER BY id').fetchall()

    def snapshot_rows(self, own, sources, table='games'):
        snapshot = build_stats_view(str(self.site), str(own), sources)
        try:
            return self.rows(snapshot, table)
        finally:
            os.unlink(snapshot)

    def apply(self):
        return copy_day(self.site, '2026-12-07', apply=True, expected_count=4)

    def test_read_only_then_backed_up_copy_preserves_every_field(self):
        before = self.rows(self.source)
        report = copy_day(self.site, '2026-12-07')
        self.assertEqual(report['counts'], dict(games=2, vollis_games=1, other_games=1))
        self.assertEqual(len(self.rows(self.site)), 1)
        self.assertFalse((self.root / 'backups').exists())
        self.apply()
        self.assertEqual(self.rows(self.source), before)
        for table in GAME_TABLES:
            copied = self.rows(self.site, table)
            self.assertTrue(all(row[1:] == self.game for row in copied))
        backup = next((self.root / 'backups').iterdir())
        self.assertEqual(len(self.rows(backup / 'stats.db')), 1)
        self.assertEqual(self.rows(backup / 'tyler.db'), before)

    def test_either_account_or_both_count_only_explicitly_linked_copies_once(self):
        self.apply()
        for table, own_count, source_count, combined_count in (
                ('games', 3, 5, 6), ('vollis_games', 1, 1, 1), ('other_games', 1, 1, 1)):
            with self.subTest(table=table):
                self.assertEqual(len(self.snapshot_rows(self.site, [], table)), own_count)
                only_tyler = [dict(number=0, enabled=False), self.tyler]
                self.assertEqual(len(self.snapshot_rows(self.site, only_tyler, table)), source_count)
                combined = self.snapshot_rows(self.site, [self.tyler], table)
                self.assertEqual(len(combined), combined_count)
                self.assertEqual(sum(row[0] < SOURCE_ID_STRIDE for row in combined), own_count)
                # Reverse the viewing account; Tyler retains his owned IDs.
                kt = dict(owner='kyle', enabled=True, number=1, account_id=None)
                reversed_rows = self.snapshot_rows(self.source, [kt], table)
                self.assertEqual(len(reversed_rows), combined_count)
                self.assertEqual(sum(row[0] < SOURCE_ID_STRIDE for row in reversed_rows), source_count)

    def test_owned_copy_wins_after_edit_and_no_unselected_source_is_needed(self):
        self.apply()
        with sqlite3.connect(self.site) as conn:
            conn.execute("UPDATE games SET comments='Kyle edit' WHERE id=2")
        combined = self.snapshot_rows(self.site, [self.tyler])
        self.assertEqual(next(row for row in combined if row[0] == 2)[7], 'Kyle edit')
        self.source.rename(self.source.with_suffix('.unavailable'))
        self.assertEqual(len(self.snapshot_rows(self.site, [self.tyler])), 3)

    def test_repeat_does_not_recopy_deleted_games_and_reused_ids_are_unlinked(self):
        self.apply()
        with sqlite3.connect(self.site) as conn:
            conn.execute('DELETE FROM games WHERE id=3')
            self.assertFalse(conn.execute("SELECT 1 FROM shared_game_links WHERE kind='games' AND game_id=3").fetchone())
            conn.execute('INSERT INTO games VALUES (3,?,?,?,?,?,?,?,?)', self.game)
        self.assertTrue(self.apply()['already_applied'])
        # The new ID 3 is a separate game, alongside Tyler's surviving original.
        self.assertEqual(len(self.snapshot_rows(self.site, [self.tyler])), 7)
        with sqlite3.connect(self.source) as conn:
            conn.execute('DELETE FROM games WHERE id=1')
            self.assertFalse(conn.execute("SELECT 1 FROM shared_game_links WHERE kind='games' AND game_id=1").fetchone())

    def test_wrong_count_refuses_changes(self):
        with self.assertRaisesRegex(ValueError, 'count'):
            copy_day(self.site, '2026-12-07', apply=True, expected_count=3)
        self.assertEqual(len(self.rows(self.site)), 1)
        self.assertFalse((self.root / 'backups').exists())

    def test_failure_rolls_back_copies_and_links_in_both_databases(self):
        with sqlite3.connect(self.source) as conn:
            conn.execute('ALTER TABLE vollis_games ADD COLUMN extra_details TEXT')
        with self.assertRaisesRegex(ValueError, 'preserve all game fields'):
            self.apply()
        self.assertEqual(len(self.rows(self.site)), 1)
        for path in (self.site, self.source):
            with sqlite3.connect(path) as conn:
                self.assertFalse(conn.execute("SELECT 1 FROM sqlite_master WHERE name='shared_game_links'").fetchone())

    def test_link_changes_invalidate_warm_cache_even_for_game_specific_reads(self):
        with sqlite3.connect(self.site) as conn:
            ensure_shared_game_links(conn)
        before = database_revisions([self.site], tables={'games'})
        with sqlite3.connect(self.site) as conn:
            conn.execute("INSERT INTO shared_game_links VALUES ('games',1,'linked')")
        after = database_revisions([self.site], tables={'games'})
        self.assertNotEqual(before, after)


if __name__ == '__main__':
    unittest.main()
