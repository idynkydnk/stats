import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from flask import Flask, render_template

from game_locations import CATALOG, game_location, recent_game_locations
from location_functions import location_games
from migrations.format_game_locations import NAME, EIGHTH_STREET_RENAME, format_history, migrate
from stats_location_filter import active_location_filter, filter_stats_connection


PARK = 'Forest Park, Gainesville, Florida, USA'
BEACH = "Frenchy's Rockaway Grill, Clearwater, Florida, USA"
EIGHTH = '8th Street, Hermosa Beach, California, USA'
OLD_EIGHTH = '8th Street Courts, Hermosa Beach, California, USA'


class LocationFormatTests(unittest.TestCase):
    def test_recent_location_route_uses_session_and_private_database(self):
        import ios_api
        from flask import g
        from private_accounts import PRIVATE_ENDPOINTS
        self.assertIn('api_recent_game_locations', PRIVATE_ENDPOINTS)
        app = Flask(__name__)
        app.secret_key = 'test'
        with tempfile.TemporaryDirectory() as tmp:
            shared = Path(tmp) / 'shared.db'
            personal = Path(tmp) / 'personal.db'
            for db_path, place in [(shared, 'TK'), (personal, 'Forest Park')]:
                with sqlite3.connect(db_path) as db:
                    db.execute('CREATE TABLE games (entered_by TEXT, location TEXT, game_date TEXT)')
                    db.execute("INSERT INTO games VALUES ('sam', ?, '2026-10-02')", (place,))
                    db.execute("INSERT INTO games VALUES ('other', 'Bayhead', '2026-10-03')")
                db.close()
            server = SimpleNamespace(_stats_db_path=lambda: shared, note_user_presence=lambda _: None)
            with patch('ios_api._ensure_deleted_table'), patch('ios_api._S', return_value=server):
                ios_api.register_ios_api(app)
                @app.before_request
                def private_account():
                    g.private_database = str(personal)
                client = app.test_client()
                url = '/api/game-location/recent?username=other'
                self.assertEqual(client.get(url).status_code, 401)
                with client.session_transaction() as state:
                    state.update(logged_in=True, username='sam')
                result = client.get(url)
                self.assertEqual(result.json, {'locations': [PARK]})
                self.assertIn('no-store', result.headers['Cache-Control'])

    def test_recent_places_are_the_current_entrants_own_choices(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'test.db'
            with sqlite3.connect(path) as db:
                for table in ('games', 'other_games', 'vollis_games'):
                    db.execute(f'CREATE TABLE {table}(entered_by TEXT, game_date TEXT, location TEXT)')
                db.executemany('INSERT INTO games VALUES (?,?,?)', [
                    ('Sam', '2026-09-03', 'Gainesville, Florida, USA'),
                    ('Dan', '2026-09-04', 'Private club, Gainesville, Florida, USA'),
                    ('sam', '2026-09-01', 'Forest Park'),
                    ('sam', '2026-09-05', ''),
                    (None, '2026-09-05', 'TK')])
                db.execute("INSERT INTO other_games VALUES ('Sam', '2026-09-02', 'UVS')")
                db.execute("INSERT INTO vollis_games VALUES ('Sam', '2026-09-06', 'Abby Wambach Park')")
            db.close()
            self.assertEqual(recent_game_locations(path, 'sam'), [
                PARK, 'Gainesville, Florida, USA',
                'University Village South, Gainesville, Florida, USA'])
            self.assertEqual(recent_game_locations(path, 'someone else'), [])
            self.assertEqual(recent_game_locations(path, None), [])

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
            '8th Street': EIGHTH, '8th Street Courts': EIGHTH, OLD_EIGHTH: EIGHTH,
            '8th Street Courts, Manhattan Beach, CA': '8th Street Courts, Manhattan Beach, California, USA',
            'Kelly Courts — Basketball Courts': 'Kelly Courts, Hermosa Beach, California, USA',
            'Kelly Courts, Hermosa Beach, CA': 'Kelly Courts, Hermosa Beach, California, USA',
            '1st Street, Manhattan Beach, CA': '1st Street, Manhattan Beach, California, USA',
            'Marine Avenue Courts': 'Marine Ave, Manhattan Beach, California, USA',
            'Marine Ave, Manhattan Beach': 'Marine Ave, Manhattan Beach, California, USA',
            "Wecksteins' House": 'Wecksteins’ House, Redondo Beach, California, USA',
            'Wecksteins House, Redondo Beach, CA': 'Wecksteins’ House, Redondo Beach, California, USA',
            'Redondo Beach, CA': 'Redondo Beach, California, USA',
            'Manhattan Beach, California, USA': 'Manhattan Beach, California, USA',
            'Gainesville, Florida': 'Gainesville, Florida, USA',
            'Crest Lake': 'Crest Lake Park, Clearwater, Florida, USA',
            "Chris' Beachside Bar, St. Pete Beach, FL": 'Chris’ Beachside Bar, St. Pete Beach, Florida, USA',
            'Club, West, London, England, United Kingdom': 'Club / West, London, England, United Kingdom',
            'Court  1, Montréal, QC, Canada': 'Court 1, Montréal, QC, Canada',
        }
        for value, label in cases.items():
            with self.subTest(value=value):
                self.assertEqual(game_location(value), label)
                self.assertEqual(game_location(label), label)

    def test_short_names_across_formatted_histories_with_saved_reviews(self):
        from location_review_sync import apply, place_choices
        conn = sqlite3.connect(':memory:')
        self.addCleanup(conn.close)
        conn.executescript("""
            CREATE TABLE location_migrations (name TEXT PRIMARY KEY);
            CREATE TABLE site_users (last_location TEXT);
            CREATE TABLE location_review_versions (kind TEXT, game_id INTEGER, day TEXT, original TEXT,
                applied TEXT, revision INTEGER, PRIMARY KEY(kind, game_id));
        """)
        conn.executemany('INSERT INTO location_migrations VALUES (?)', [(NAME,), (EIGHTH_STREET_RENAME,)])
        names = ['Hermosa Beach Pier', 'Manhattan Beach Pier', 'Kelly Courts', 'University Village South']
        previous = ['Hermosa Beach Pier Courts', 'Manhattan Beach Pier Courts', 'Kelly',
                    'University Village South Sand Volleyball']
        labels = [game_location(name) for name in names]
        old = [label.replace(name, prev, 1) for label, name, prev in zip(labels, names, previous)]
        conn.execute('INSERT INTO site_users VALUES (?)', (old[1],))
        for table in ('games', 'other_games', 'vollis_games'):
            conn.execute(f"""CREATE TABLE {table} (id INTEGER PRIMARY KEY, location TEXT, updated_at TEXT,
                game_date TEXT DEFAULT '2025-01-02', score INTEGER DEFAULT 21, updated_by TEXT)""")
            conn.executemany(f"INSERT INTO {table} (id,location,updated_at) VALUES (?,?,'old')",
                             enumerate(old + ['Kelly Courts, Miami, Florida, USA', 'Custom place'], 1))
        conn.execute("INSERT INTO location_review_versions VALUES ('doubles',1,'2025-01-02','',?,4)", (old[0],))
        conn.commit()
        self.assertEqual(format_history(conn), 13)
        self.assertEqual(format_history(conn), 0)
        self.assertEqual(conn.execute('SELECT last_location FROM site_users').fetchone()[0], labels[1])
        for table in ('games', 'other_games', 'vollis_games'):
            rows = conn.execute(f'SELECT location,score,updated_at FROM {table} ORDER BY id').fetchall()
            self.assertEqual([r[0] for r in rows[:4]], labels)
            self.assertTrue(all(r[1] == 21 for r in rows))
            self.assertEqual(rows[4:], [('Kelly Courts, Miami, Florida, USA', 21, 'old'), ('Custom place', 21, 'old')])
        for before, after in zip(old, labels):
            self.assertEqual(game_location(before), after)
            self.assertNotIn(before, place_choices(conn))
            self.assertIn(after, place_choices(conn))
        request = dict(kind='doubles', date='2025-01-02', revision=4,
                       games=[dict(id=1, state='place', original='', place=old[0])])
        self.assertEqual(apply(conn, request), ['applied'])
        self.assertEqual(conn.execute('SELECT location FROM games WHERE id=1').fetchone()[0], labels[0])
        self.assertEqual(apply(conn, dict(request, revision=5, games=[dict(id=1, state='keep', original='')])), ['kept'])
        self.assertEqual(conn.execute('SELECT location FROM games WHERE id=1').fetchone()[0], '')

    def test_previously_shortened_labels_and_review_history(self):
        from migrations.format_game_locations import SHORT_COURT_LABELS
        from location_review_sync import apply
        conn = sqlite3.connect(':memory:')
        self.addCleanup(conn.close)
        conn.executescript("""
            CREATE TABLE location_migrations (name TEXT PRIMARY KEY);
            CREATE TABLE games (id INTEGER PRIMARY KEY, location TEXT, game_date TEXT DEFAULT '2025-01-02');
            CREATE TABLE site_users (last_location TEXT);
            CREATE TABLE location_review_versions (kind TEXT, game_id INTEGER, day TEXT, original TEXT,
                applied TEXT, revision INTEGER, PRIMARY KEY(kind, game_id));
        """)
        conn.executemany('INSERT INTO location_migrations VALUES (?)',
                         [(NAME,), (EIGHTH_STREET_RENAME,), (SHORT_COURT_LABELS,)])
        kelly = 'Kelly, Hermosa Beach, California, USA'
        uvs = 'University Village South Sand Volleyball, Gainesville, Florida, USA'
        pier = 'Manhattan Beach Pier, Manhattan Beach, California, USA'
        conn.executemany('INSERT INTO games (location) VALUES (?)',
                         [(kelly,), (uvs,), (pier,), ('Kelly, Miami, Florida, USA',)])
        conn.execute('INSERT INTO site_users VALUES (?)', (uvs,))
        conn.execute("INSERT INTO location_review_versions VALUES ('doubles',1,'2025-01-02','',?,4)", (kelly,))
        conn.commit()
        self.assertEqual(format_history(conn), 3)
        self.assertEqual(format_history(conn), 0)
        self.assertEqual([v[0] for v in conn.execute('SELECT location FROM games ORDER BY id')], [
            'Kelly Courts, Hermosa Beach, California, USA', 'University Village South, Gainesville, Florida, USA',
            pier, 'Kelly, Miami, Florida, USA'])
        self.assertEqual(conn.execute('SELECT last_location FROM site_users').fetchone()[0],
                         'University Village South, Gainesville, Florida, USA')
        self.assertEqual(game_location('University Village South Sand Volleyball Courts'),
                         'University Village South, Gainesville, Florida, USA')
        retry = dict(kind='doubles', date='2025-01-02', revision=4,
                     games=[dict(id=1, state='place', original='', place=kelly)])
        self.assertEqual(apply(conn, retry), ['applied'])

    def test_eighth_street_in_previously_formatted_histories(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, STATS_PRIVATE_DATA_DIR=directory):
            site = Path(directory) / 'stats.db'
            private = site.with_name('a' * 32 + '.db')
            tables = ('games', 'other_games', 'vollis_games')
            other_city = '8th Street Courts, Manhattan Beach, California, USA'
            for path in (site, private):
                with sqlite3.connect(path) as db:
                    db.execute('CREATE TABLE location_migrations (name TEXT PRIMARY KEY)')
                    db.execute('INSERT INTO location_migrations VALUES (?)', (NAME,))
                    if path == site:
                        db.execute('CREATE TABLE private_accounts (id TEXT)')
                        db.execute('INSERT INTO private_accounts VALUES (?)', (private.stem,))
                        db.execute('CREATE TABLE site_users (id INTEGER PRIMARY KEY, last_location TEXT)')
                        db.execute('INSERT INTO site_users VALUES (1, ?)', (OLD_EIGHTH,))
                    for table in tables:
                        db.execute(f'''CREATE TABLE {table} (id INTEGER PRIMARY KEY, location TEXT,
                            game_date TEXT, updated_at TEXT, winner_score INTEGER, entered_by TEXT)''')
                        db.executemany(f"INSERT INTO {table} VALUES (?, ?, ?, 'old', 21, 'sam')", [
                            (1, OLD_EIGHTH, '2026-03-14'), (2, '8th street courts', '2018-06-01'),
                            (3, EIGHTH, '2026-02-01'), (4, other_city, '2026-01-01'),
                            (5, '16th Street', '2026-02-01'), (6, None, '2020-02-01')])
                db.close()
            self.assertEqual(migrate(site), 13)
            self.assertEqual(migrate(site), 0)
            app = Flask(__name__)
            app.add_url_rule('/stats', endpoint='stats', view_func=lambda: '')
            for path in (site, private):
                with sqlite3.connect(path) as db:
                    if path == site:
                        self.assertEqual(db.execute('SELECT last_location FROM site_users').fetchone()[0], EIGHTH)
                    for table in tables:
                        rows = db.execute(f'SELECT location, updated_at, winner_score, entered_by FROM {table} ORDER BY id').fetchall()
                        self.assertEqual([r[0] for r in rows], [EIGHTH]*3 + [other_city, '16th Street', None])
                        self.assertEqual([r[1] != 'old' for r in rows], [True, True] + [False]*4)
                        self.assertTrue(all(r[2:] == (21, 'sam') for r in rows))
                        audit = db.execute('SELECT before_json FROM location_migration_audit WHERE migration=? AND game_key=?',
                                           (EIGHTH_STREET_RENAME, f'{table}:1')).fetchone()
                        self.assertEqual(json.loads(audit[0]), {'location': OLD_EIGHTH, 'updated_at': 'old'})
                        for label in ('8th Street', '8th Street Courts', OLD_EIGHTH, EIGHTH):
                            with app.test_request_context('/stats', query_string={'location': label}):
                                filter_stats_connection(db, table)
                                self.assertEqual(db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0], 3)
                                db.execute(f'DROP VIEW temp.{table}')
                db.close()

    def test_eighth_street_failure_preserves_games_and_allows_retry(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.execute('CREATE TABLE location_migrations(name TEXT PRIMARY KEY)')
        db.execute('INSERT INTO location_migrations VALUES (?)', (NAME,))
        db.execute('CREATE TABLE games(id INTEGER PRIMARY KEY, location TEXT)')
        db.executemany('INSERT INTO games VALUES (?, ?)', [(1, OLD_EIGHTH), (2, OLD_EIGHTH)])
        db.execute("""CREATE TRIGGER stop BEFORE UPDATE ON games WHEN old.id=2
                      BEGIN SELECT raise(ABORT, 'test failure'); END""")
        db.commit()
        with self.assertRaises(sqlite3.IntegrityError):
            format_history(db)
        self.assertEqual(db.execute('SELECT location FROM games').fetchall(), [(OLD_EIGHTH,)] * 2)
        db.execute('DROP TRIGGER stop')
        self.assertEqual(format_history(db), 2)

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
                self.assertEqual('class="venue-review"' in html, new)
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
