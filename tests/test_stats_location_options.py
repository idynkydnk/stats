"""The browse picker follows the stats, while add/edit retain the full catalog."""
import ast
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from flask import Flask, g, jsonify, render_template, request

from stats_location_options import picker_options


ROOT = Path(__file__).resolve().parents[1]
TK = 'TK, Hermosa Beach, California, USA'
COURT = '16th Street, Hermosa Beach, California, USA'
AIRBNB = '16th Street Airbnb, Hermosa Beach, California, USA'
HOUSE = 'Wecksteins’ House, Redondo Beach, California, USA'
CLUB = 'South Bay Table Tennis, Torrance, California, USA'


class StatsLocationOptionsTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = str(Path(folder.name) / 'stats.db')
        with sqlite3.connect(self.path) as db:
            db.executescript("""
                CREATE TABLE games(id INTEGER PRIMARY KEY, division TEXT, game_date TEXT, location TEXT,
                    winner1 TEXT, winner2 TEXT, loser1 TEXT, loser2 TEXT);
                CREATE TABLE other_games(id INTEGER PRIMARY KEY, game_type TEXT, game_name TEXT,
                    game_date TEXT, location TEXT, winner1 TEXT, loser1 TEXT, winner2 TEXT);
                CREATE TABLE vollis_games(id INTEGER PRIMARY KEY, game_date TEXT, location TEXT,
                    winner TEXT, loser TEXT);
                INSERT INTO vollis_games VALUES(1,'2026-04-02','Beach','A','B');
            """)
            db.executemany("INSERT INTO games VALUES(NULL,?,?,?,'A','B','C',?)", [
                ('open', '2026-11-13 08:00:00', COURT, 'D'),
                (None, '2026-11-16 08:00:00', TK, 'E'),
                ('women', '2026-11-15', 'Women only', 'F'),
                ('open', '2025-12-18', None, 'G'),
                ('open', '2025-12-19', 'Old park', 'G'),
            ])
            db.executemany("INSERT INTO other_games VALUES(NULL,?,?,'2026-11-19',?,'A',?,?)", [
                ('Board game', 'Catan', HOUSE, 'B', None),
                ('Board games', 'Sequence', AIRBNB, 'C', None),
                ('Sports', 'Ping pong', CLUB, 'Tom', None),
                ('Volleyball', 'Cut shots', 'Singles court', 'D', None),
                ('Volleyball', 'Cut shots', 'Team court', 'D', 'B'),
            ])
        self.app = Flask(__name__, template_folder=str(ROOT / 'templates'))
        self.app.secret_key = 'test'
        for endpoint, route in [
                ('games', '/games/<year>/'), ('stats', '/stats/<year>/'),
                ('player_stats', '/player/<year>/<name>/'), ('other_stats', '/other/<year>/'),
                ('other_games_by_name', '/other/<year>/<game_name>/'),
                ('player_game_stats', '/player_game/<year>/<game_name>/<player_name>/'),
                ('vollis_stats', '/vollis/<year>/'), ('volleyball_stats', '/volleyball/<year>/')]:
            self.app.add_url_rule(route, endpoint, lambda **kw: '')
        source = ROOT / 'ios_api.py'
        route = next(n for n in ast.walk(ast.parse(source.read_text()))
                     if isinstance(n, ast.FunctionDef) and n.name == 'api_years')
        exec(compile(ast.Module(body=[route], type_ignores=[]), str(source), 'exec'),
             dict(app=self.app, request=request, jsonify=jsonify,
                  _S=lambda: SimpleNamespace(_stats_db_path=lambda: self.path)))

    def options(self, url):
        with self.app.test_request_context(url):
            return picker_options(self.path)

    def labels(self, url):
        def flatten(nodes):
            for node in nodes:
                yield node['label']
                yield from flatten(node['children'])
        return set(flatten(self.options(url)['location_tree']))

    def test_doubles_excludes_board_games_and_ping_pong_even_with_active_filter(self):
        labels = {'California', 'Hermosa Beach', 'TK', '16th Street'}
        for path in ['/games/2026/?page=2&location=TK', '/stats/2026/?missing=1']:
            self.assertEqual(self.labels(path), labels)
        self.assertEqual(self.labels('/games/2026/?division=women'), {'Women only'})
        self.assertEqual(self.labels('/games/2026/?q=D'), {'California', 'Hermosa Beach', '16th Street'})
        self.assertEqual(self.labels('/player/2026/E/'), {'California', 'Hermosa Beach', 'TK'})
        self.assertEqual(self.labels('/stats/All%20years/?start_date=2026-11-13&end_date=2026-11-13'),
                         {'California', 'Hermosa Beach', '16th Street'})
        self.assertFalse(self.options('/stats/2026/')['has_missing_location'])
        self.assertTrue(self.options('/stats/2025/')['has_missing_location'])
        self.assertEqual(self.labels('/stats/2024/'), set())

    def test_name_category_player_and_combined_singles(self):
        self.assertEqual(self.labels('/other/2026/Ping%20pong/'), {'California', 'Torrance', 'South Bay Table Tennis'})
        self.assertEqual(self.labels('/other/2026/?category=Board+games&player=B'),
                         {'California', 'Redondo Beach', 'Wecksteins’ House'})
        self.assertEqual(self.labels('/player_game/2026/Sequence/B/'), set())
        self.assertEqual(self.labels('/vollis/2026/'), {'Singles court', 'Beach'})
        self.assertEqual(self.labels('/vollis/2026/?format=Cut+shots'), {'Singles court'})
        self.assertEqual(self.labels('/volleyball/2026/'), {'Team court', 'Singles court'})
        self.assertEqual(self.labels('/other/2026/?category=Volleyball'),
                         {'California', 'Hermosa Beach', 'TK', '16th Street', 'Women only', 'Team court', 'Singles court', 'Beach'})

    def test_picker_renders_only_matching_branches_and_missing_if_used(self):
        for year, visible in [('2026', '16th Street'), ('2025', 'No location yet')]:
            with self.app.test_request_context('/games/' + year + '/'):
                html = render_template('partials/location_picker.html',
                    stats_location_options=lambda y: picker_options(self.path, y),
                    stats_location_url=lambda **kw: '/change')
                self.assertIn(visible, html)
                self.assertIn('All locations', html)
                self.assertNotIn('Airbnb', html)
                self.assertNotIn('Wecksteins', html)
                self.assertEqual('No location yet' in html, year == '2025')

    def test_scoped_app_route_matches_web_and_rejects_invalid_options(self):
        client = self.app.test_client()
        for params, url in [
                (dict(location_section='doubles', division='women'), '/stats/2026/?division=women'),
                (dict(location_section='doubles', q='D'), '/games/2026/?q=D'),
                (dict(location_section='other', game_name='Ping pong'), '/other/2026/Ping%20pong/'),
                (dict(location_section='vollis', format='Cut shots'), '/vollis/2026/?format=Cut+shots')]:
            result = client.get('/api/years', query_string=dict(year='2026', location='Wrong', **params))
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.json, self.options(url))
        for args in ['location_section=invalid', 'location_section=doubles&start_date=oops']:
            self.assertEqual(client.get('/api/years?' + args).status_code, 400)

    def test_selected_stats_database_is_respected(self):
        with self.app.test_request_context('/stats/2026/'):
            g.stats_view_database = ':memory:'
            self.assertEqual(picker_options(self.path)['location_tree'], [])
