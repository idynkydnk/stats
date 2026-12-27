import sqlite3
import unittest
from unittest.mock import patch

import stat_functions as doubles


class GameSearchTests(unittest.TestCase):
    def setUp(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.execute('''CREATE TABLE games (id INTEGER PRIMARY KEY, game_date TEXT,
            winner1 TEXT, winner2 TEXT, winner_score INTEGER, loser1 TEXT,
            loser2 TEXT, loser_score INTEGER)''')
        db.executemany("INSERT INTO games VALUES (?, ?, ?, 'Sam', 21, 'Jo', 'Pat', 15)", [
            (1, '2026-04-05 00:00:00', 'Alex'),
            (2, '2026-04-05 23:59:59.999', 'Taylor'),
            (3, '2026-04-06 00:00:00', 'Alex'),
            (4, '2026-05-04 12:30:00', 'Alex'),
            (5, '2025-04-05', 'Alex'),
            (6, '2025-06-01 00:00:00', 'Alex'),
            (7, '2025-06-30 23:59:59.999', 'Taylor'),
            (8, '2025-07-06 06:00:00', 'Alex'),
            (9, '2026-06-15', 'Alex'),
            (10, '2025-09-01', 'Taylor'),
        ])
        cursor = patch.object(doubles, 'set_cur', side_effect=db.cursor)
        cursor.start()
        self.addCleanup(cursor.stop)

    def test_calendar_day_matches_counts_and_pages(self):
        for query in ('4/5/26', '04/05/26', '4/5/2026', '04/05/2026', '2026-04-05'):
            with self.subTest(query=query):
                self.assertEqual(doubles.year_games_search_count('All years', query), 2)
                rows = doubles.year_games_paginated_search('All years', query, limit=1, offset=1)
                self.assertEqual([row[0] for row in rows], [1])

    def test_dates_respect_year_and_player_filters(self):
        for year, query, expected in [
            ('2026', '4/5/26', [2, 1]),
            ('2025', '4/5/26', []),
            ('2026', '4/5/26, alex', [1]),
            ('2026', '4/5', [2, 1]),
            ('All years', '4/5', [2, 1, 5]),
            ('2026', '4/31/26', []),
            ('2025', 'june', [7, 6]),
            ('2025', 'JUN', [7, 6]),
            ('2025', 'Jun. Taylor', [7]),
            ('All years', 'June', [9, 7, 6]),
            ('All years', 'june 2025, alex', [6]),
            ('2026', 'May', [4]),
            ('2025', 'Sept.', [10]),
        ]:
            with self.subTest(year=year, query=query):
                self.assertEqual(doubles.year_games_search_count(year, query), len(expected))
                rows = doubles.year_games_paginated_search(year, query)
                self.assertEqual([row[0] for row in rows], expected)
