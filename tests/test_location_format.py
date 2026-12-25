import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from flask import Flask, render_template

from game_locations import CATALOG, game_location
from location_functions import location_games
from migrations.format_game_locations import format_history, migrate
from stats_location_filter import active_location_filter, filter_stats_connection


PARK = 'Forest Park, Gainesville, Florida, USA'
BEACH = "Frenchy's Rockaway Grill, Clearwater, Florida, USA"


class LocationFormatTests(unittest.TestCase):
    def test_aliases_and_partial_history_are_stable(self):
        cases = {
            None: '', '  ': '', ', , ,': '',
            'forest park': PARK, 'Abby Wambach Park, Gainesville, FL, US': PARK,
            'Forest Park, Portland, OR, USA': 'Forest Park, Portland, Oregon, USA',
            '  bayhead ,Largo , Florida ': 'Bayhead, Largo, Florida, USA',
            'The Oasis': 'The Oasis, Dunedin, Florida, USA',
            'Dunedin, FL': 'The Oasis, Dunedin, Florida, USA',
            'Clearwater Beach': BEACH, 'Clearwater Beach, Florida': BEACH, 'Clearwater, Florida': BEACH,
            '—, Clearwater, FL, US': 'Clearwater, Florida, USA',
            'New Jersey': 'New Jersey, USA',
            'St. Pete, Florida': 'St. Petersburg, Florida, USA',
            'Hermosa Beach, ca': 'Hermosa Beach, California, USA',
            'tk': 'TK, Hermosa Beach, California, USA',
            '1st Street, Hermosa Beach, CA': 'TK, Hermosa Beach, California, USA',
            '1st Street, Manhattan Beach, CA': '1st Street, Manhattan Beach, California, USA',
            'Marine Avenue Courts': 'Marine Ave, Manhattan Beach, California, USA',
            'Marine Ave, Manhattan Beach': 'Marine Ave, Manhattan Beach, California, USA',
            "Wecksteins' House": 'Wecksteins’ House, Redondo Beach, California, USA',
            'Wecksteins House, Redondo Beach, CA': 'Wecksteins’ House, Redondo Beach, California, USA',
            'Redondo Beach, CA': 'Redondo Beach, California, USA',
            'Manhattan Beach, California, USA': 'Manhattan Beach, California, USA',
            'Gainesville, Florida': 'Gainesville, Florida, USA',
            'Club, West, London, England, United Kingdom': 'Club / West, London, England, United Kingdom',
            'Court  1, Montréal, QC, Canada': 'Court 1, Montréal, QC, Canada',
        }
        for value, label in cases.items():
            with self.subTest(value=value):
                self.assertEqual(game_location(value), label)
                self.assertEqual(game_location(label), label)

    def test_database_audit_and_filters_across_game_types(self):
        conn = sqlite3.connect(':memory:')
        self.addCleanup(conn.close)
        for table in ('games', 'vollis_games', 'other_games'):
            conn.execute(f'CREATE TABLE {table} (id INTEGER PRIMARY KEY, location TEXT, game_date TEXT, updated_at TEXT, winner_score INTEGER)')
            conn.executemany(f"INSERT INTO {table} VALUES (?, ?, '2020-11-01', 'original', 21)",
                             enumerate(['Forest park', 'Clearwater Beach', 'Clearwater Beach, Florida', '', None, PARK], 1))
        conn.commit()
        self.assertEqual(format_history(conn), 9)
        self.assertEqual(conn.execute('SELECT count(*) FROM game_location_originals').fetchone()[0], 9)
        self.assertEqual(conn.execute("SELECT location,updated_at FROM game_location_originals WHERE game_table='games' AND game_id=1").fetchone(),
                         ('Forest park', 'original'))
        self.assertEqual(len(location_games(conn, 'All years', 'Abby Wambach Park')), 6)
        self.assertEqual(len(location_games(conn, 'All years', missing=True)), 6)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM games WHERE updated_at='original'").fetchone()[0], 3)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM games WHERE winner_score=21 AND game_date='2020-11-01'").fetchone()[0], 6)
        conn.execute("UPDATE games SET location='manual' WHERE id=1")
        conn.commit()
        self.assertEqual(format_history(conn), 0)
        self.assertEqual(conn.execute('SELECT location FROM games WHERE id=1').fetchone()[0], 'manual')
        app = Flask(__name__)
        app.add_url_rule('/stats', endpoint='stats', view_func=lambda: '')
        with app.test_request_context('/stats?location=Clearwater+Beach'):
            self.assertEqual(active_location_filter(), ('Clearwater Beach', False))
            for table in ('games', 'vollis_games', 'other_games'):
                filter_stats_connection(conn, table)
                self.assertEqual([r[0] for r in conn.execute(f'SELECT id FROM {table} ORDER BY id')], [2, 3])

    def test_fault_rolls_back_the_original_labels_and_marker(self):
        conn = sqlite3.connect(':memory:')
        self.addCleanup(conn.close)
        conn.executescript("""
            CREATE TABLE games (id INTEGER PRIMARY KEY, location TEXT);
            INSERT INTO games VALUES (1, 'Forest Park'), (2, 'The Oasis');
            CREATE TRIGGER fail_update BEFORE UPDATE ON games WHEN old.id=2
            BEGIN SELECT raise(ABORT, 'failed'); END;
        """)
        with self.assertRaises(sqlite3.IntegrityError):
            format_history(conn)
        self.assertEqual(conn.execute('SELECT location FROM games WHERE id=1').fetchone()[0], 'Forest Park')
        conn.execute('DROP TRIGGER fail_update')
        self.assertEqual(format_history(conn), 2)

    def test_separate_private_and_shared_histories(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, STATS_PRIVATE_DATA_DIR=directory):
            site = Path(directory) / 'stats.db'
            account = 'a' * 32
            private = Path(directory) / (account + '.db')
            with sqlite3.connect(site) as conn:
                conn.execute('CREATE TABLE private_accounts (id TEXT)')
                conn.executemany('INSERT INTO private_accounts VALUES (?)', [(account,), ('b' * 32,)])
                conn.execute('CREATE TABLE games (id INTEGER PRIMARY KEY, location TEXT)')
                conn.execute("INSERT INTO games VALUES (1, 'Forest Park')")
            with sqlite3.connect(private) as conn:
                conn.execute('CREATE TABLE other_games (id INTEGER PRIMARY KEY, location TEXT)')
                conn.execute("INSERT INTO other_games VALUES (1, 'Clearwater Beach')")
            self.assertEqual(migrate(site), 2)
            self.assertEqual(migrate(site), 0)
            with sqlite3.connect(site) as conn:
                self.assertEqual(conn.execute('SELECT location FROM games').fetchone()[0], PARK)
            with sqlite3.connect(private) as conn:
                self.assertEqual(conn.execute('SELECT location FROM other_games').fetchone()[0], BEACH)
            self.assertFalse((Path(directory) / ('b' * 32 + '.db')).exists())

    def test_new_game_offers_auto_fill_edit_requires_an_explicit_action(self):
        app = Flask(__name__, template_folder=str(Path(__file__).resolve().parents[1] / 'templates'))
        with app.test_request_context('/'):
            for new in (False, True):
                html = render_template('partials/edit_game_location.html', new_game=new,
                                       game_location_catalog=CATALOG, locations=[PARK],
                                       location_value='' if new else PARK)
                self.assertEqual('id="location-auto"' in html, new)
                self.assertIn('id="location-find"', html)
                self.assertIn('Abby Wambach Park', html)
                self.assertEqual('value="' + PARK + '"' in html, not new)
                self.assertNotIn('name="latitude"', html)
                self.assertNotIn('name="longitude"', html)

    def test_hierarchy_filters_include_partial_children_and_keep_exact_venue(self):
        from game_locations import location_tree
        raw = ['Hermosa Beach, California', 'Clearwater Beach', 'New Jersey', 'Manhattan Beach, California',
               'Gainesville, Florida', 'The Oasis', 'Clearwater Beach, Florida', 'Forest park',
               'Dunedin, Florida', 'Bayhead, Largo, Florida', 'St. Pete, Florida', '']
        self.assertEqual(len(set(filter(None, map(game_location, raw)))), 9)
        self.assertEqual(game_location('Clearwater Beach, Clearwater, Florida, United States'), BEACH)
        self.assertEqual(game_location('—, —, New Jersey, United States'), 'New Jersey, USA')
        self.assertEqual(game_location('Other Park, Dunedin, FL, US'), 'Other Park, Dunedin, Florida, USA')
        self.assertEqual(game_location('The Oasis'), game_location('Dunedin, Florida'))
        tree = location_tree(raw)
        self.assertEqual([n['label'] for n in tree], ['California', 'Florida', 'New Jersey'])
        self.assertFalse(tree[-1]['children'])
        self.assertEqual([n['label'] for n in tree[1]['children']],
                         ['Clearwater', 'Dunedin', 'Gainesville', 'Largo', 'St. Petersburg'])
        self.assertEqual(tree[1]['children'][0]['children'], [
            dict(label="Frenchy's Rockaway Grill", value=BEACH, children=[])])
        self.assertEqual(tree[1]['children'][2]['children'][0]['value'], PARK)
        app = Flask(__name__, template_folder=str(Path(__file__).resolve().parents[1] / 'templates'))
        app.add_url_rule('/stats', endpoint='stats', view_func=lambda: '')
        with app.test_request_context('/stats'):
            from bs4 import BeautifulSoup
            html = render_template('partials/location_picker.html', navigation_location_tree=tree,
                                   stats_location=PARK, stats_location_url=lambda **values: values.get('location', '/'))
            page = BeautifulSoup(html, 'html.parser')
            self.assertEqual(page.select_one('a[aria-current]').text, 'Forest Park')
            self.assertEqual(page.find('a', string="Frenchy's Rockaway Grill")['href'], BEACH)
            self.assertIsNone(page.find('a', string='New Jersey').parent.find('button'))
        with sqlite3.connect(':memory:') as conn:
            conn.execute('CREATE TABLE games (id INTEGER PRIMARY KEY, location TEXT, game_date TEXT)')
            conn.executemany("INSERT INTO games VALUES (?, ?, '2026-01-01')", enumerate(raw, 1))
            conn.commit()
            format_history(conn)
            for label, ids in [('Florida, USA', [2, 5, 6, 7, 8, 9, 10, 11]),
                               ('Clearwater, Florida, USA', [2, 7]), (BEACH, [2, 7]),
                               ('Gainesville, Florida, USA', [5, 8]), (PARK, [8]),
                               ('New Jersey, USA', [3]), ('California', [1, 4]),
                               ('ville, Florida, USA', []), ('%, Florida, USA', [])]:
                with self.subTest(label=label), app.test_request_context('/stats', query_string={'location': label}):
                    filter_stats_connection(conn, 'games')
                    self.assertEqual([r[0] for r in conn.execute('SELECT id FROM games ORDER BY id')], ids)
                    conn.execute('DROP VIEW temp.games')
