"""Other-game browsing keeps chronological results and makes their times visible."""
import ast
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from bs4 import BeautifulSoup
from flask import Flask, redirect, render_template, url_for
from jinja2 import ChoiceLoader, DictLoader

import other_functions

ROOT = Path(__file__).resolve().parents[1]


class OtherGameBrowsingTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.database = str(Path(directory.name) / 'games.db')
        with sqlite3.connect(self.database) as conn:
            conn.execute('''CREATE TABLE other_games (
                id INTEGER PRIMARY KEY, game_date TEXT, game_name TEXT,
                winner1 TEXT, loser1 TEXT, winner_score INTEGER, loser_score INTEGER,
                entered_timezone TEXT
            )''')
            # Deliberately mix entry order, dates and winners. Equal timestamps
            # retain the same newest-entry tie-breaker as the app's game list.
            conn.executemany('INSERT INTO other_games VALUES (?, ?, ?, ?, ?, 11, ?, ?)', [
                (1, '2026-11-19 17:05:00', 'Ping pong', 'Tom Zhang', 'Kyle Thomson', 8, 'America/Los_Angeles'),
                (2, '2026-11-19 16:56:00', 'Ping pong', 'Kyle Thomson', 'Tom Zhang', 5, 'America/Los_Angeles'),
                (3, '2026-11-19 17:00:00', 'Ping pong', 'Tom Zhang', 'Kyle Thomson', 6, 'America/Los_Angeles'),
                (4, '2025-11-14', 'Ping pong', 'Kyle Thomson', 'Tom Zhang', 4, None),
                (5, '2026-11-19 17:05:00', 'Ping pong', 'Kyle Thomson', 'Tom Zhang', 7, 'America/Los_Angeles'),
                (6, '2026-11-20 12:00:00', 'Sequence', 'Tom Zhang', 'Kyle Thomson', 1, None),
            ])
        self.app = Flask(__name__, template_folder=str(ROOT / 'templates'))
        self.app.config.update(TESTING=True, SECRET_KEY='test')
        self.app.jinja_loader = ChoiceLoader([DictLoader({
            'test_base.html': '{% block content %}{% endblock %}{% block extra_js %}{% endblock %}',
            'partials/page_header_actions.html': '',
            'partials/section_tabs.html': '',
        }), self.app.jinja_loader])
        self.app.context_processor(lambda: {'base_template': 'test_base.html'})
        self.app.add_url_rule('/game_name_stats/<game_name>/', 'game_name_stats', lambda game_name: '')
        self.app.add_url_rule('/other_player/<year>/<name>/', 'other_player_stats', lambda year, name: '')
        namespace = dict(app=self.app, render_template=render_template, redirect=redirect,
                         url_for=url_for, all_other_years=lambda: ['2026', '2025', 'All years'],
                         other_year_games=other_functions.other_year_games,
                         other_year_games_raw=other_functions.other_year_games_raw,
                         convert_other_ampm=other_functions.convert_other_ampm,
                         _editable_game_ids=lambda table, ids: set())
        tree = ast.parse((ROOT / 'stats.py').read_text())
        routes = [node for node in tree.body if isinstance(node, ast.FunctionDef)
                  and node.name in {'other_games', 'other_games_by_name'}]
        exec(compile(ast.Module(body=routes, type_ignores=[]), 'stats.py', 'exec'), namespace)
        cursor = patch.object(other_functions, 'set_cur', side_effect=self.cursor)
        cursor.start()
        self.addCleanup(cursor.stop)
        self.client = self.app.test_client()

    def cursor(self):
        conn = sqlite3.connect(self.database)
        conn.row_factory = sqlite3.Row
        return conn.cursor()

    def page(self, path):
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200)
        return BeautifulSoup(response.data, 'html.parser')

    def test_game_name_filter_keeps_mixed_results_newest_first_and_shows_times(self):
        page = self.page('/other_games/2026/Ping%20pong/')
        cards = page.select('#games-grid .sr-game-card')
        self.assertEqual([card.select_one('.losers .sr-team-score').text.strip() for card in cards],
                         ['7', '8', '6', '5'])
        self.assertEqual([card.select_one('.sr-game-date').get_text(' ', strip=True) for card in cards], [
            '11/19/2026 05:05 PM (PST)', '11/19/2026 05:05 PM (PST)',
            '11/19/2026 05:00 PM (PST)', '11/19/2026 04:56 PM (PST)',
        ])
        self.assertIn('05:00 PM (PST)', cards[2]['data-search'])
        self.assertEqual(page.select_one('#games-count').text, '4 games')

    def test_all_games_show_times_without_inventing_a_time_for_date_only_records(self):
        page = self.page('/other_games/All%20years/')
        cards = page.select('#games-grid .sr-game-card')
        self.assertEqual(len(cards), 6)
        self.assertEqual(cards[0].select_one('.sr-game-date').get_text(' ', strip=True),
                         '11/20/2026 12:00 PM')
        self.assertEqual(cards[-1].select_one('.sr-game-date').get_text(' ', strip=True), '11/14/25')
        self.assertIsNone(cards[-1].select_one('.sr-game-date br'))


if __name__ == '__main__':
    unittest.main()
