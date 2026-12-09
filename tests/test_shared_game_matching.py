"""Independent entries of a shared match count once only in combined views."""
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from account_stats_views import build_stats_view, SOURCE_ID_STRIDE
from mobile_game_sync import ensure_receipts
from shared_game_copies import ensure_shared_game_links


class SharedGameMatchingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.site = root / 'stats.db'
        self.tyler = root / ('a' * 32 + '.db')
        self.third = root / ('b' * 32 + '.db')
        env = patch.dict(os.environ, STATS_PRIVATE_DATA_DIR=str(root))
        env.start()
        self.addCleanup(env.stop)
        self.sources = [dict(enabled=True, number=2, account_id='a' * 32),
                        dict(enabled=True, number=3, account_id='b' * 32)]
        self.game = dict(game_date='2026-12-09 17:27:23',
                         winner1='Christian Vincent', winner2='Tyler Weston', winner_score=21,
                         loser1='Kyle Thomson', loser2='Eddie Molina', loser_score=16,
                         entered_timezone='America/New_York', division='open',
                         location='Clearwater Beach, Florida', comments='My notes')
        for path in (self.site, self.tyler, self.third):
            with sqlite3.connect(path) as conn:
                conn.executescript('''
                    CREATE TABLE games (id INTEGER PRIMARY KEY, game_date TEXT,
                        winner1 TEXT, winner2 TEXT, winner_score INTEGER,
                        loser1 TEXT, loser2 TEXT, loser_score INTEGER,
                        entered_timezone TEXT, division TEXT, location TEXT, comments TEXT);
                    CREATE TABLE vollis_games (id INTEGER PRIMARY KEY, game_date TEXT,
                        winner TEXT, winner_score INTEGER, loser TEXT, loser_score INTEGER,
                        entered_timezone TEXT, location TEXT);
                    CREATE TABLE other_games (id INTEGER PRIMARY KEY, game_date TEXT,
                        game_type TEXT, game_name TEXT, winner1 TEXT, winner2 TEXT,
                        loser1 TEXT, loser2 TEXT, winner_score INTEGER, loser_score INTEGER,
                        winner1_score INTEGER, winner2_score INTEGER,
                        loser1_score INTEGER, loser2_score INTEGER,
                        entered_timezone TEXT, location TEXT, is_tie INTEGER DEFAULT 0);
                ''')

    def insert(self, path, game_id=1, table='games', **changes):
        fields = dict(self.game, id=game_id, **changes)
        with sqlite3.connect(path) as conn:
            columns = {row[1] for row in conn.execute(f'PRAGMA table_info({table})')}
            fields = {key: value for key, value in fields.items() if key in columns}
            conn.execute(f'INSERT INTO {table} ({",".join(fields)}) VALUES ({",".join("?" for _ in fields)})',
                         list(fields.values()))

    def view(self, own=None, sources=None, table='games'):
        snapshot = build_stats_view(str(self.site), str(own or self.site),
                                    self.sources if sources is None else sources)
        self.addCleanup(lambda: os.unlink(snapshot))
        with sqlite3.connect(snapshot) as conn:
            conn.row_factory = sqlite3.Row
            return [dict(row) for row in conn.execute(f'SELECT * FROM {table} ORDER BY id')]

    def test_reported_game_counts_once_with_correct_stats_and_owned_copy(self):
        self.insert(self.site)
        self.insert(self.tyler, game_date='2026-12-09 17:27:07', location='The Oasis',
                    winner1=' tyler weston ', winner2='CHRISTIAN VINCENT',
                    loser1='Eddie Molina', loser2='Kyle Thomson', comments='Tyler notes')
        rows = self.view()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['id'], 1)
        self.assertEqual(rows[0]['comments'], 'My notes')
        self.assertEqual(rows[0]['location'], 'Clearwater Beach, Florida')
        from stat_functions import calculate_stats_from_games
        columns = ('id', 'game_date', 'winner1', 'winner2', 'winner_score',
                   'loser1', 'loser2', 'loser_score')
        stats = {row[0]: row for row in calculate_stats_from_games(
            [tuple(game[column] for column in columns) for game in rows])}
        self.assertEqual(stats['Kyle Thomson'][1:5], [0, 1, 0.0, -5])
        self.assertEqual(stats['Christian Vincent'][1:5], [1, 0, 1.0, 5])
        self.assertEqual(stats['Christian Vincent'][5], 63.78)
        reverse = self.view(self.tyler, [dict(enabled=True, number=1, account_id=None)])
        self.assertEqual(len(reverse), 1)
        self.assertEqual(reverse[0]['comments'], 'Tyler notes')
        self.assertEqual(reverse[0]['location'], 'The Oasis')
        for path in (self.site, self.tyler):
            self.assertEqual(len(self.view(path, [])), 1)
            with sqlite3.connect(path) as conn:
                self.assertEqual(conn.execute('SELECT count(*) FROM games').fetchone()[0], 1)

    def test_rematches_are_paired_one_to_one_even_at_identical_times(self):
        for path, count in ((self.site, 2), (self.tyler, 3), (self.third, 2)):
            for game_id in range(1, count + 1):
                self.insert(path, game_id)
        self.assertEqual(len(self.view()), 3)
        self.assertEqual(len(self.view(self.tyler, [dict(enabled=True, number=1, account_id=None), self.sources[1]])), 3)

    def test_chronological_matching_is_independent_of_selected_source_order(self):
        for path, times in ((self.site, ['09:20:00', '10:25:00']),
                            (self.tyler, ['19:24:00', '23:29:00'])):
            for game_id, time in enumerate(times, 1):
                self.insert(path, game_id, game_date='2026-12-09 ' + time)
        self.assertEqual(len(self.view()), 2)
        self.assertEqual(len(self.view(self.tyler, [dict(enabled=True, number=1, account_id=None)])), 2)

    def test_different_results_formats_or_calendar_days_stay_separate(self):
        self.insert(self.site)
        variants = [dict(loser_score=15), dict(winner2='Another player'),
                    dict(division='womens'),
                    dict(game_date='2026-12-10 17:27:23'),
                    dict(game_date='invalid')]
        for game_id, changes in enumerate(variants, 1):
            self.insert(self.tyler, game_id, **changes)
        self.assertEqual(len(self.view()), 1 + len(variants))

    def test_unknown_players_do_not_supply_enough_evidence_to_merge(self):
        for path in (self.site, self.tyler):
            self.insert(path, winner2='?')
        self.assertEqual(len(self.view()), 2)

    def test_timezone_equivalence_and_missing_location(self):
        self.insert(self.site)
        self.insert(self.tyler, game_date='2026-12-09 14:28:00',
                    entered_timezone='America/Los_Angeles', location='')
        self.assertEqual(len(self.view()), 1)

    def test_live_session_keeps_unmatched_game_and_collapses_three_shared_results(self):
        for game_id, time, score in ((1, '17:27:23', 16), (2, '18:06:46', 15), (3, '18:30:17', 19)):
            self.insert(self.site, game_id, game_date='2026-12-09 ' + time, loser_score=score)
        for game_id, time, score in ((1, '17:27:07', 16), (2, '17:48:44', 11),
                                     (3, '18:07:48', 15), (4, '18:30:43', 19)):
            self.insert(self.tyler, game_id, game_date='2026-12-09 ' + time,
                        loser_score=score, location='The Oasis')
        self.assertEqual(len(self.view()), 4)
        self.assertEqual(len(self.view(self.tyler, [dict(enabled=True, number=1, account_id=None)])), 4)
        self.assertEqual(len(self.view(self.site, [])), 3)
        self.assertEqual(len(self.view(self.tyler, [])), 4)

    def test_same_day_entries_count_once_across_three_accounts(self):
        for path, time in ((self.site, '00:00:00'), (self.tyler, '12:24:00'),
                           (self.third, '23:59:59')):
            self.insert(path, game_date='2026-12-09 ' + time)
        self.assertEqual(len(self.view()), 1)

    def test_midnight_starts_a_new_day_even_when_entries_are_one_second_apart(self):
        self.insert(self.site, game_date='2026-12-09 23:59:59')
        self.insert(self.tyler, game_date='2026-12-10 00:00:00')
        self.assertEqual(len(self.view()), 2)

    def test_date_only_entries_and_timezone_metadata_use_the_saved_calendar_day(self):
        self.insert(self.site, game_date='2026-12-09 00:01:00')
        self.insert(self.tyler, game_date='2026-12-09', entered_timezone=None)
        self.insert(self.third, game_date='2026-12-09 23:59:59', entered_timezone='Invalid/Zone')
        self.assertEqual(len(self.view()), 1)

    def test_timezone_offsets_do_not_shift_the_saved_game_to_another_day(self):
        self.insert(self.site, game_date='2026-12-09T00:00:00+14:00')
        self.insert(self.tyler, game_date='2026-12-09T23:59:59-05:00')
        self.assertEqual(len(self.view()), 1)

    def test_incomplete_timestamps_and_invalid_rosters_stay_separate(self):
        self.insert(self.site)
        for game_id, changes in enumerate([
                dict(game_date=None), dict(game_date='2026-02-30'),
                dict(winner1='Tyler Weston'), dict(winner2=''),
                dict(winner_score=None)], 1):
            self.insert(self.tyler, game_id, **changes)
        self.assertEqual(len(self.view()), 6)

    def test_disabled_owned_history_and_third_party_viewers(self):
        self.insert(self.site)
        self.insert(self.tyler)
        only_sources = [dict(number=0, enabled=False), *self.sources]
        rows = self.view(sources=only_sources)
        self.assertEqual(len(rows), 1)
        self.assertGreater(rows[0]['id'], SOURCE_ID_STRIDE)
        self.assertEqual(len(self.view(self.third, [dict(enabled=True, number=1, account_id=None), self.sources[0]])), 1)

    def test_explicit_links_remain_authoritative_even_with_different_scores(self):
        self.insert(self.site)
        self.insert(self.tyler, loser_score=15)
        for path in (self.site, self.tyler):
            with sqlite3.connect(path) as conn:
                ensure_shared_game_links(conn)
                conn.execute("INSERT INTO shared_game_links VALUES ('games', 1, 'confirmed-copy')")
        self.assertEqual(len(self.view()), 1)

    def test_distinct_explicit_identities_are_never_inferred_to_match(self):
        for path, shared_id in ((self.site, 'first-match'), (self.tyler, 'second-match')):
            self.insert(path)
            with sqlite3.connect(path) as conn:
                ensure_shared_game_links(conn)
                conn.execute("INSERT INTO shared_game_links VALUES ('games', 1, ?)", (shared_id,))
        self.assertEqual(len(self.view()), 2)

    def test_owned_mobile_receipts_survive_matching(self):
        self.insert(self.site, game_date='2026-12-09 17:28:00')
        self.insert(self.tyler)
        with sqlite3.connect(self.site) as conn:
            ensure_receipts(conn)
            conn.execute("INSERT INTO mobile_game_receipts VALUES ('kyle', 'local-id', 'doubles', 'hash', 1)")
        snapshot = build_stats_view(str(self.site), str(self.site), self.sources)
        self.addCleanup(lambda: os.unlink(snapshot))
        with sqlite3.connect(snapshot) as conn:
            self.assertEqual(conn.execute('SELECT id FROM games').fetchall(), [(1,)])
            self.assertEqual(conn.execute('SELECT client_id FROM mobile_game_receipts').fetchall(), [('local-id',)])

    def test_vollis_and_other_games_match_with_full_player_scores(self):
        for path, time in ((self.site, '00:01:00'), (self.tyler, '23:59:59')):
            self.insert(path, table='vollis_games', winner='Kyle', loser='Tyler',
                        game_date='2026-12-09 ' + time)
            self.insert(path, table='other_games', game_type='Board game', game_name='Sequence',
                        winner1_score=10, winner2_score=11, game_date='2026-12-09 ' + time)
        self.assertEqual(len(self.view(table='vollis_games')), 1)
        self.assertEqual(len(self.view(table='other_games')), 1)
        self.insert(self.tyler, 2, table='other_games', game_type='Board game', game_name='Sequence',
                    winner1_score=11, winner2_score=10)
        self.assertEqual(len(self.view(table='other_games')), 2)

    def test_tied_teams_can_be_entered_in_either_order(self):
        self.insert(self.site, table='other_games', game_type='Board game', game_name='Sequence',
                    is_tie=1, winner_score=10, loser_score=10)
        self.insert(self.tyler, table='other_games', game_type='Board game', game_name='Sequence',
                    is_tie=1, winner_score=10, loser_score=10,
                    winner1='Kyle Thomson', winner2='Eddie Molina',
                    loser1='Christian Vincent', loser2='Tyler Weston')
        self.assertEqual(len(self.view(table='other_games')), 1)


class SharedGameMatchingAPITests(unittest.TestCase):
    from tests.test_today_timezone import TodayTimezoneTests as _fixtures
    register = _fixtures.register

    def setUp(self):
        self._fixtures.setUp(self)
        for path in (self.path, self.tyler_path):
            with sqlite3.connect(path) as conn:
                conn.execute('DELETE FROM games')
        self.insert(self.path, 1, '17:27:23')
        response = self.b.put('/api/account/stats-sharing', json={'share_stats': True})
        self.assertEqual(response.status_code, 200)
        self.a.put('/api/account/stats-sources', json={'owner': 'tyler', 'enabled': True})

    def insert(self, path, game_id, time):
        with sqlite3.connect(path) as conn:
            conn.execute('''INSERT INTO games (id, game_date, winner1, winner2, winner_score,
                loser1, loser2, loser_score, entered_timezone, division, location)
                VALUES (?, ?, 'Christian Vincent', 'Tyler Weston', 21,
                'Kyle Thomson', 'Eddie Molina', 16, 'America/New_York', 'open', ?)''',
                         (game_id, '2026-12-07 ' + time,
                          'The Oasis' if path == self.tyler_path else 'Clearwater Beach, Florida'))

    def test_second_import_refreshes_cached_stats_pages_and_shared_links(self):
        def counts():
            response = self.a.get('/api/doubles/stats')
            self.assertEqual(response.status_code, 200)
            return response.json['total'], len(response.json['today'])

        self.assertEqual(counts(), (1, 1))
        self.assertEqual(counts(), (1, 1))
        self.a.get('/stats/2026/', follow_redirects=True)
        self.a.get('/stats/2026/', follow_redirects=True)
        self.insert(self.tyler_path, 1, '23:59:59')
        self.assertEqual(counts(), (1, 1))
        rows = self.a.get('/api/games').json['rows']
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], 1)
        self.assertEqual(self.a.get('/stats/2026/', follow_redirects=True).text, '1|Christian Vincent|4')
        token = self.a.get('/api/account/stats-share').json['view']
        guest = self.app.test_client()
        self.assertEqual(guest.get('/api/doubles/stats?view=' + token).json['total'], 1)
        self.insert(self.tyler_path, 2, '17:29:00')
        self.assertEqual(counts(), (2, 2))
        self.insert(self.path, 2, '17:29:30')
        self.assertEqual(counts(), (2, 2))


if __name__ == '__main__':
    unittest.main()
