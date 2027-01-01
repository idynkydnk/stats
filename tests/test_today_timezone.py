"""Selected-source today views and their caches follow the viewer's calendar."""
from datetime import date, datetime, timezone
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

from flask import Flask, get_flashed_messages, jsonify, redirect, render_template_string, session, url_for
from jinja2 import ChoiceLoader, DictLoader, FileSystemLoader

import one_on_one
import other_functions as other
import stat_functions as doubles
import vollis_functions as vollis
from private_accounts import account_for_user, connect_data, provision_database
from tests import test_private_accounts as fixtures
from time_display import stats_today


class Clock(datetime):
    instant = datetime(2026, 12, 8, 2, tzinfo=timezone.utc)

    @classmethod
    def now(cls, tz=None):
        return cls.instant.astimezone(tz) if tz else cls.instant.replace(tzinfo=None)


class LocalDayTests(unittest.TestCase):
    def test_zones_on_both_sides_of_utc_and_dst_midnight(self):
        app = Flask(__name__)
        app.secret_key = 'test'
        cases = [
            ('2026-12-08T02:00:00', 'America/New_York', '2026-12-07'),
            ('2026-12-08T02:00:00', 'America/Los_Angeles', '2026-12-07'),
            ('2026-12-07T22:00:00', 'Asia/Tokyo', '2026-12-08'),
            ('2026-03-08T04:59:00', 'America/New_York', '2026-03-07'),
            ('2026-03-08T05:00:00', 'America/New_York', '2026-03-08'),
            ('2026-11-01T03:59:00', 'America/New_York', '2026-10-31'),
            ('2026-11-01T04:00:00', 'America/New_York', '2026-11-01'),
            ('2027-01-01T02:00:00', 'America/New_York', '2026-12-31'),
        ]
        with patch('time_display.datetime', Clock):
            for instant, zone, expected in cases:
                Clock.instant = datetime.fromisoformat(instant).replace(tzinfo=timezone.utc)
                with self.subTest(instant=instant, zone=zone), app.test_request_context('/'):
                    session['timezone'] = zone
                    self.assertEqual(stats_today().isoformat(), expected)

    def test_missing_or_invalid_timezone_keeps_safe_server_fallback(self):
        app = Flask(__name__)
        app.secret_key = 'test'
        Clock.instant = datetime(2026, 12, 8, 2, tzinfo=timezone.utc)
        with patch('time_display.datetime', Clock):
            self.assertEqual(stats_today(), date(2026, 12, 8))
            for zone in (None, '', 'Invalid/Zone', '/etc/passwd', ['invalid']):
                with self.subTest(zone=zone), app.test_request_context('/'):
                    session['timezone'] = zone
                    self.assertEqual(stats_today(), date(2026, 12, 8))


class TodayTimezoneTests(unittest.TestCase):
    register = fixtures.PrivateAccountTests.register

    def setUp(self):
        fixtures.PrivateAccountTests.setUp(self)
        Clock.instant = datetime(2026, 12, 8, 2, tzinfo=timezone.utc)
        replacements = [patch('time_display.datetime', Clock)]
        replacements += [patch.object(module, 'create_connection', side_effect=lambda _: connect_data(self.path))
                         for module in (doubles, vollis, other)]
        for replacement in replacements:
            replacement.start()
            self.addCleanup(replacement.stop)
        with sqlite3.connect(self.path) as conn:
            conn.executescript('''
                DROP TABLE games;
                CREATE TABLE games (id INTEGER PRIMARY KEY, game_date TEXT,
                    winner1 TEXT, winner2 TEXT, winner_score INTEGER,
                    loser1 TEXT, loser2 TEXT, loser_score INTEGER, updated_at TEXT,
                    comments TEXT, entered_timezone TEXT, updated_by TEXT, location TEXT, division TEXT);
                CREATE TABLE vollis_games (id INTEGER PRIMARY KEY, game_date TEXT,
                    winner TEXT, winner_score INTEGER, loser TEXT, loser_score INTEGER,
                    updated_at TEXT, entered_timezone TEXT, location TEXT);
                CREATE TABLE other_games (id INTEGER PRIMARY KEY, game_date TEXT,
                    game_type TEXT, game_name TEXT, winner1 TEXT, loser1 TEXT,
                    winner_score INTEGER, loser_score INTEGER, location TEXT);
            ''')

        def payload():
            return dict(total=doubles.year_games_count('2026'),
                        today=[row[2] for row in doubles.todays_games()],
                        today_stats=doubles.todays_stats())

        def page(year):
            get_flashed_messages()
            return render_template_string(
                '{{ total }}|{{ today|join(",") }}|{{ today_stats|length }}', **payload())

        self.app.add_url_rule('/stats/', 'stats_default', lambda: redirect(url_for('stats', year='2026')))
        self.app.add_url_rule('/stats/<year>/', 'stats', page)
        self.app.add_url_rule('/api/doubles/stats', 'api_doubles_stats', lambda: jsonify(payload()))
        self.app.add_url_rule('/vollis_stats/2026/', 'vollis_stats', lambda: '')
        self.app.jinja_loader = ChoiceLoader([
            DictLoader({'base.html': '{% block content %}{% endblock %}'}),
            FileSystemLoader(str(Path(__file__).resolve().parents[1] / 'templates')),
        ])
        self.register(self.b, 'tyler')
        self.tyler_path = provision_database(self.path, account_for_user(self.path, 'tyler')['id'])
        days = ('2026-12-06 23:59:59', '2026-12-07 00:00:00',
                '2026-12-07 23:59:59', '2026-12-08 00:00:00')
        for path, player in ((self.path, 'Kyle'), (self.tyler_path, 'Tyler Weston')):
            with sqlite3.connect(path) as conn:
                for i, day in enumerate(days, 1):
                    conn.execute('INSERT INTO games VALUES (?, ?, ?, "Partner", 21, "Opponent", "Other", 10, NULL, "", "America/New_York", NULL, "Beach", "open")', (i, day, player))
                    conn.execute('INSERT INTO vollis_games VALUES (?, ?, ?, 21, "Opponent", 10, ?, "America/New_York", "Beach")', (i, day, player, day))
                    conn.execute('INSERT INTO other_games (id, game_date, game_type, game_name, winner1, loser1, winner_score, loser_score, location) VALUES (?, ?, "Volleyball", "Four corners", ?, "Opponent", 21, 10, "Beach")', (i, day, player))
        with self.a.session_transaction() as saved:
            saved.update(username='Kyle', logged_in=True, timezone='America/New_York')

    def set_zone(self, zone):
        with self.a.session_transaction() as saved:
            saved['timezone'] = zone

    def select_tyler(self):
        self.a.get('/account/stats-sources/')
        with self.a.session_transaction() as saved:
            csrf = saved['stats_sources_csrf']
        return self.a.post('/account/stats-sources/', data={
            'csrf': csrf, 'only_owner': 'tyler'}, follow_redirects=True)

    def test_selected_today_survives_utc_midnight_and_refreshes_after_edits(self):
        page = self.select_tyler()
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.text, '4|Tyler Weston,Tyler Weston|4')
        self.a.get('/stats/2026/')
        self.assertEqual(self.a.get('/stats/2026/').headers['X-Stats-Page-Cache'], 'hit')
        with sqlite3.connect(self.tyler_path) as conn:
            conn.execute("UPDATE games SET winner1='Updated Tyler' WHERE id=2")
        self.assertEqual(self.a.get('/stats/2026/').text, '4|Tyler Weston,Updated Tyler|5')

    def test_local_midnight_expires_pages_and_calculations_without_game_edits(self):
        self.select_tyler()
        self.a.get('/stats/2026/')
        self.assertEqual(self.a.get('/stats/2026/').headers['X-Stats-Page-Cache'], 'hit')
        Clock.instant = datetime(2026, 12, 8, 5, tzinfo=timezone.utc)
        after = self.a.get('/stats/2026/')
        self.assertEqual(after.headers['X-Stats-Page-Cache'], 'miss')
        self.assertEqual(after.text, '4|Tyler Weston|4')

    def test_api_cache_separates_local_days_and_rolls_at_local_midnight(self):
        self.select_tyler()
        self.assertEqual(len(self.a.get('/api/doubles/stats').json['today']), 2)
        self.set_zone('UTC')
        self.assertEqual(len(self.a.get('/api/doubles/stats').json['today']), 1)
        self.set_zone('America/New_York')
        self.assertEqual(len(self.a.get('/api/doubles/stats').json['today']), 2)
        Clock.instant = datetime(2026, 12, 8, 5, tzinfo=timezone.utc)
        self.assertEqual(len(self.a.get('/api/doubles/stats').json['today']), 1)

    def test_today_lists_follow_play_time_after_a_correction(self):
        # Move the last result back to the first game's time. Break ties by ID.
        with sqlite3.connect(self.path) as conn:
            for table in ('games', 'vollis_games'):
                conn.execute(f"UPDATE {table} SET game_date='2026-12-07 00:00:00' WHERE id=4")
        with self.app.test_request_context('/'):
            session['timezone'] = 'America/New_York'
            self.assertEqual([g['id'] for g in doubles.todays_doubles_dashboard_payload()['games']], [3, 4, 2])
            self.assertEqual([g[0] for g in vollis.todays_vollis_games()], [3, 4, 2])

    def test_every_game_type_uses_whole_local_days_and_respects_filters(self):
        for zone, expected in [('America/New_York', {2, 3}), ('UTC', {4})]:
            with self.subTest(zone=zone), self.app.test_request_context('/vollis_stats/2026/'):
                session['timezone'] = zone
                self.assertEqual({g[0] for g in doubles.todays_games()}, expected)
                self.assertEqual({g[0] for g in vollis.todays_vollis_games()}, expected)
                self.assertEqual({g['game_id'] for g in other.todays_other_games()}, expected)
                self.assertEqual({(g['source'], g['source_id']) for g in one_on_one.today_games()},
                                 {(source, i) for source in ('vollis', 'other') for i in expected})
                self.assertEqual({g['source_id'] for g in one_on_one.today_games('Four corners')}, expected)
        with self.app.test_request_context('/vollis_stats/2026/?location=Elsewhere'):
            session['timezone'] = 'America/New_York'
            self.assertEqual(vollis.todays_vollis_games(), [])
            self.assertEqual(other.todays_other_games(), [])
            self.assertEqual(one_on_one.today_games(), [])


if __name__ == '__main__':
    unittest.main()
