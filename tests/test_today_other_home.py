"""The home screen can show today's Other games without changing doubles totals."""
import ast
from datetime import date
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from bs4 import BeautifulSoup
from flask import Flask, render_template, request
from jinja2 import ChoiceLoader, DictLoader

import ios_api
import other_functions
import stat_functions


ROOT = Path(__file__).resolve().parents[1]


class HomeTodayTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        database = str(Path(directory.name) / 'stats.db')
        with sqlite3.connect(database) as conn:
            conn.execute('''CREATE TABLE other_games (id INTEGER PRIMARY KEY, game_date,
                game_name, winner1, loser1, winner_score, loser_score, location, is_tie)''')
            conn.executemany('INSERT INTO other_games VALUES (NULL, ?, ?, ?, ?, ?, ?, ?, ?)', [
                ('2026-12-21 10:00', 'Ping pong', 'Ada', 'Ben', 11, 9, 'Garage', 0),
                ('2026-12-21 11:00', 'Ping pong', 'Ben', 'Ada', 11, 0, 'Garage', 0),
                ('2026-12-20 23:59', 'Ping pong', 'Yesterday', 'Ben', 11, 1, 'Garage', 0),
                ('2026-12-21 11:00', 'Sequence', 'Carla', 'Don', 1, 1, 'House', 1),
                ('2026-12-21 12:00', 'Italian short court', 'Ada', 'Ben', 11, 7, 'Beach', 0),
            ])
        for mock in (patch.object(other_functions, 'create_connection', side_effect=lambda _: sqlite3.connect(database)),
                     patch.object(other_functions, 'stats_today', return_value=date(2026, 12, 21))):
            mock.start()
            self.addCleanup(mock.stop)
        self.app = Flask(__name__, template_folder=str(ROOT / 'templates'))
        self.app.testing = True
        self.app.secret_key = 'test'
        self.app.jinja_loader = ChoiceLoader([DictLoader({
            'base': '{% block content %}{% endblock %}',
            'partials/page_header_actions.html': '', 'partials/section_tabs.html': '',
        }), self.app.jinja_loader])
        self.app.jinja_env.filters['standings_records'] = list
        self.app.context_processor(lambda: dict(base_template='base', player_stats_url=lambda year, name: '/' + name))
        self.app.add_url_rule('/game_name_stats/<game_name>/<year>/', 'game_name_stats_with_year', lambda: '')
        self.app.add_url_rule('/player_game_stats/<year>/<game_name>/<player_name>/', 'player_game_stats', lambda: '')
        self.doubles_today = []
        doubles = dict(year_games_count=lambda year: 1, grab_all_years=lambda: ['2026'],
                       stats_per_year=lambda *args: [['Beach player', 1, 0, 1, 50]],
                       rare_stats_per_year=lambda *args: [], todays_stats=lambda: self.doubles_today,
                       todays_games=lambda: self.doubles_today)
        mock = patch.multiple(stat_functions, **doubles)
        mock.start()
        self.addCleanup(mock.stop)
        with patch('ios_api._ensure_deleted_table'):
            ios_api.register_ios_api(self.app)
        source = ast.parse((ROOT / 'stats.py').read_text())
        route = next(node for node in source.body if isinstance(node, ast.FunctionDef) and node.name == 'stats')
        namespace = dict(doubles, app=self.app, request=request, render_template=render_template,
                         todays_other_stats_for_home=other_functions.todays_other_stats_for_home)
        exec(compile(ast.Module(body=[route], type_ignores=[]), 'stats.py', 'exec'), namespace)
        self.client = self.app.test_client()

    def test_website_daily_cards_link_to_full_stats_above_doubles(self):
        page = BeautifulSoup(self.client.get('/stats/2026/').data, 'html.parser')
        titles = [h.get_text(strip=True) for h in page.select('.sr-standings-header .sr-card-title:not(.sr-search-title)')]
        self.assertEqual(titles, ["Today's Ping pong", "Today's Sequence", 'Doubles standings'])
        card = page.select_one('.sr-game-card-section')
        self.assertIn('2 games', card.get_text())
        self.assertEqual(card.select_one('h2 a')['href'], '/game_name_stats/Ping%20pong/All%20years/')
        self.assertIsNone(card.select_one('[data-sort=ties]'))
        self.assertIsNotNone(page.select('.sr-game-card-section')[1].select_one('[data-sort=ties]'))
        self.assertIn('Beach player', page.select_one('#sr-table').get_text())
        self.assertNotIn('Yesterday', page.get_text())
        self.doubles_today.append(['Beach player', 1, 0, 1, 6, 70])
        html = self.client.get('/stats/2026/').get_data(as_text=True)
        self.assertIn("Today's Doubles", html)
        self.assertIn("Today's Ping pong", html)

    def test_app_location_filter_and_point_difference(self):
        path = '/api/doubles/stats?year=2026&include_other_today=1'
        data = self.client.get(path + '&location=Garage').json
        self.assertEqual(data['today_game_count'], 0)
        self.assertEqual(data['today_stats'], [])
        ping, = data['today_stats_by_game']
        self.assertEqual((ping['game_name'], ping['game_count']), ('Ping pong', 2))
        self.assertEqual([(r['name'], r['wins'], r['losses'], r['plus_minus']) for r in ping['stats']],
                         [('Ben', 1, 1, 9), ('Ada', 1, 1, -9)])
        for suffix in ('&location=Park', '&start_date=2026-12-01&end_date=2026-12-20', '&shared_link=1'):
            self.assertEqual(self.client.get(path + suffix).json['today_stats_by_game'], [])
        self.assertEqual(self.client.get('/api/doubles/stats?year=2026').json['today_stats_by_game'], [])

    def test_empty_day_and_shared_doubles_stay_focused_on_doubles(self):
        for query in ('?location=Park', '?view=shared'):
            html = self.client.get('/stats/2026/' + query).get_data(as_text=True)
            self.assertNotIn('Ping pong', html)
            self.assertIn('Beach player', html)
