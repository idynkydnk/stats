import ast
from datetime import date
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

from bs4 import BeautifulSoup
from flask import make_response, redirect, render_template, request, session, url_for
from jinja2 import ChoiceLoader, DictLoader, FileSystemLoader

import admin_functions as adminfx
from personal_review import personal_year_in_review
from private_accounts import account_for_user, provision_database
from shared_game_copies import ensure_shared_game_links
from tests import test_private_accounts as fixtures
from year_in_review import Game, REVIEW_PLACES, featured, review_for_games, year_in_review


def doubles(day, winners, losers, high=21, low=19, location='Largo, Florida, USA'):
    return Game(day, 'games', 'Doubles', 'Volleyball', tuple(winners), tuple(losers),
                high, low, location, False)


def review_for(games, *, personal=False):
    return review_for_games(sorted(games, key=lambda g: g.day), personal=personal)


def by_number(review):
    return {card['number']: card for chapter in review['chapters'] for card in chapter['cards']}


class HighlightsTests(unittest.TestCase):
    def test_holiday_dates_are_inclusive(self):
        for day, expected in [('2026-12-24', False), ('2026-12-25', True),
                              ('2027-01-01', True), ('2027-01-10', True), ('2027-01-11', False)]:
            self.assertEqual(featured(date.fromisoformat(day)), expected)

    def full_history(self):
        games = []
        for month in (1, 7):
            for day in range(1, 11):
                d = date(2026, month, day)
                for a, b, c, e in ('ABCD', 'EFGH', 'IJKL'):
                    games.extend([doubles(d, a+b, c+e), doubles(d, c+e, a+b, 22, 20),
                                  doubles(d, a+c, b+e, 21, 10)])
                    if month == 1:
                        games.append(doubles(d, a+e, b+c))
                    else:
                        games.append(doubles(d, b+c, a+e))
        d = date(2026, 1, 1)
        games.append(doubles(date(2026, 12, 31), 'AB', 'CD', 33, 31, 'Hermosa Beach, California, USA'))
        games.append(Game(d, 'vollis_games', 'Vollis', 'Volleyball', ('A',), ('B',), 15, 9, '', False))
        for name, category in [('Chess', 'Board games'), ('Coed', 'Volleyball'), ('No jump', 'Volleyball')]:
            games += [Game(d, 'other_games', name, category, ('A', 'D'), ('B', 'C'),
                          None, None, '', False)] * 6
        for a, b in ['BA', 'BA', 'AB', 'AB', 'AB']:
            games.append(Game(d, 'other_games', 'Cards', 'Card games', (a,), (b,), None, None, '', False))
        return games

    def test_main_edition_has_fifty_doubles_highlights(self):
        day = date(2026, 2, 1)
        games = self.full_history() + [doubles(day, pair, other) for pair, other in
                                       [('AB', 'CD'), ('AC', 'BD'), ('AD', 'BC')]]
        review = review_for(games)
        doubles_only = [g for g in games if g.kind == 'games']
        self.assertEqual(review, review_for(doubles_only))
        self.assertTrue(all(c['scope'] == 'Doubles' for c in review['chapters']))
        cards = by_number(review)
        self.assertEqual(list(cards), list(range(1, 51)))
        self.assertEqual(len({c['label'] for c in cards.values()}), 50)
        self.assertEqual(sum(bar['value'] for bar in cards[1]['chart']), len(doubles_only))
        self.assertEqual(cards[8]['value'], '18 teams')
        self.assertEqual(cards[41]['value'], '18 teams')
        self.assertEqual(sum(bar['value'] for bar in cards[41]['chart']), 18)
        self.assertEqual(cards[42]['value'], '3 partners')
        self.assertEqual(cards[43]['value'], '2 locations')
        # A wins twice per January day and on Feb 1, then splits each July day.
        self.assertEqual(cards[47]['value'], '76.2%')
        self.assertIn('A went 32–10', cards[47]['detail'])
        self.assertEqual(cards[48]['value'], '100.0%')
        self.assertEqual(cards[49]['value'], '100.0%')

    def test_team_highlights_follow_each_pair_in_order(self):
        day = date(2026, 1, 1)
        later = date(2026, 3, 2)
        cards = by_number(review_for([
            doubles(day, 'AB', 'CD'), doubles(day, 'AE', 'CF'),
            doubles(day, 'AB', 'CD', 22, 20), doubles(day, 'CD', 'AB'),
            doubles(later, 'CD', 'AB', 22, 20),
            doubles(later, 'AB', 'CD', 0, 0),  # An unscored result disqualifies this series.
            doubles(later, 'EF', 'GH'), doubles(later, 'GH', 'EF', 22, 20),
            doubles(later, 'GH', 'EF'), doubles(later, 'EF', 'GH', 22, 20),
            doubles(later, 'AB', 'C', 21, 16),  # Incomplete roster.
        ]))
        self.assertEqual(cards[41]['value'], '6 teams')
        self.assertEqual([bar['value'] for bar in cards[41]['chart']], [2, 2, 2, 0])
        self.assertNotIn(43, cards)
        self.assertEqual(cards[44]['value'], '60 days')
        self.assertEqual(cards[45]['value'], '2 wins')
        self.assertEqual(cards[46]['value'], '4 games')
        self.assertNotIn(47, cards)
        self.assertEqual(cards[48]['value'], '66.7%')
        self.assertIn('4 of 6', cards[48]['detail'])
        self.assertNotIn(49, cards)
        self.assertEqual(cards[50]['value'], '82–82')
        self.assertIn('E & F went 2–2 against G & H', cards[50]['detail'])

    def test_full_personal_edition_and_stable_numbers(self):
        games = self.full_history()
        review = review_for(games, personal=True)
        cards = by_number(review)
        self.assertEqual(list(cards), list(range(1, 51)))
        self.assertEqual(len({c['label'] for c in cards.values()}), 50)
        self.assertEqual(sum(bar['value'] for bar in cards[1]['chart']), len(games))
        self.assertEqual(cards[4]['value'], '10 days')
        self.assertEqual(cards[6]['value'], '240 games')
        self.assertIn('Largo, Florida', cards[6]['detail'])
        self.assertEqual(cards[9]['value'], '4 players')
        self.assertEqual(cards[12]['value'], '33–31')
        self.assertEqual(cards[20]['value'], '75.0%')
        self.assertIn('Largo, Florida', cards[20]['detail'])
        self.assertEqual(cards[36]['value'], '4 points')
        self.assertEqual(cards[38]['value'], '20 days')
        self.assertEqual(cards[45]['value'], '3–2')
        self.assertIn('trailed B by 2 games', cards[45]['detail'])
        self.assertEqual(cards[50]['value'], '1 day')

    def test_sparse_history_ties_and_missing_scores(self):
        self.assertFalse(review_for([])['chapters'])
        day = date(2026, 12, 31)
        games = [doubles(day, 'AB', 'CD', 0, 0),
                 Game(day, 'other_games', 'Chess', 'Board games', ('A',), ('B',), 5, 5, '', True)]
        result = review_for(games, personal=True)
        self.assertEqual(result['games'], 2)
        cards = by_number(result)
        for number in (11, 12, 13, 21, 22, 25, 31, 44, 50):
            self.assertNotIn(number, cards)
        self.assertEqual(cards[41]['value'], '1 format')

    def test_streaks_cross_days_but_rematches_do_not(self):
        first = date(2026, 2, 1)
        second = date(2026, 2, 2)
        cards = by_number(review_for([
            doubles(first, 'AB', 'CD', 21, 10), doubles(second, 'AB', 'CD', 21, 18),
            doubles(second, 'CD', 'AB', 21, 19), doubles(date(2026, 2, 3), 'AB', 'CD', 21, 5)]))
        self.assertEqual(cards[23]['value'], '2 wins')
        self.assertIn('Feb 1 to Feb 2', cards[23]['detail'])
        self.assertEqual(cards[36]['value'], '5 points')
        self.assertEqual(cards[14]['value'], '25.0%')
        self.assertEqual(cards[13]['value'], '136')


class ReviewSourceTests(unittest.TestCase):
    register = fixtures.PrivateAccountTests.register

    def setUp(self):
        fixtures.PrivateAccountTests.setUp(self)
        with sqlite3.connect(self.path) as db:
            db.executescript('''
                DROP TABLE games;
                CREATE TABLE games (id INTEGER PRIMARY KEY, game_date TEXT, winner1 TEXT,
                    winner2 TEXT, winner_score INTEGER, loser1 TEXT, loser2 TEXT, loser_score INTEGER,
                    location TEXT, division TEXT);
                CREATE TABLE vollis_games (id INTEGER PRIMARY KEY, game_date TEXT, winner TEXT, loser TEXT);
                CREATE TABLE other_games (id INTEGER PRIMARY KEY, game_date TEXT, game_type TEXT, game_name TEXT);
                INSERT INTO games VALUES (1, '2025-12-31', 'Old', 'B', 50, 'C', 'D', 48, NULL, 'open');
                INSERT INTO games VALUES (2, '2026-12-31 23:59:59', 'Public', 'B', 22, 'C', 'D', 20, NULL, 'women');
                INSERT INTO games VALUES (3, '2027-01-01', 'Next', 'B', 51, 'C', 'D', 49, NULL, 'open');
            ''')
        self.app.jinja_loader = ChoiceLoader([
            DictLoader({'frame.html': '{% block content %}{% endblock %}',
                        'partials/page_header_actions.html': ''}),
            FileSystemLoader(str(Path(__file__).resolve().parents[1] / 'templates'))])
        self.app.add_url_rule('/stats/<year>/', 'stats', lambda year: '')
        self.app.add_url_rule('/login/', 'login', lambda: '')
        self.app.context_processor(lambda: dict(base_template='frame.html'))
        source = Path(__file__).resolve().parents[1] / 'stats.py'
        routes = [node for node in ast.parse(source.read_text()).body
                  if isinstance(node, ast.FunctionDef)
                  and node.name in {'login_required', 'review_2026', 'my_review_2026'}]
        exec(compile(ast.Module(body=routes, type_ignores=[]), str(source), 'exec'),
             dict(globals(), app=self.app, _stats_db_path=lambda: self.path,
                  note_user_presence=lambda username: None))

    def test_public_private_combined_and_shared(self):
        path = '/2026-in-review/'
        public = self.b.get(path, follow_redirects=True)
        self.assertEqual(public.status_code, 200)
        self.assertIn('22–20', public.text)
        self.assertNotIn('50–48', public.text)
        self.assertNotIn('51–49', public.text)
        headers = self.register(self.a, 'alice')
        database = provision_database(self.path, account_for_user(self.path, 'alice')['id'])
        with sqlite3.connect(database) as db:
            db.executescript('''
                INSERT INTO games VALUES (1, '2026-01-01', '<Alice>', 'B', 30, 'C', 'D', 28, NULL, 'open');
                INSERT INTO games VALUES (2, '2026-01-02', ' <alice> ', '?', 21, 'B', 'C', 11, NULL, 'open');
            ''')
        combined = self.a.get(path, headers=headers, follow_redirects=True)
        self.assertEqual(combined.status_code, 200)
        self.assertIn('&lt;Alice&gt;', combined.text)
        self.assertNotIn('<Alice>', combined.text)
        soup = BeautifulSoup(combined.data, 'html.parser')
        self.assertEqual([tag.text for tag in soup.select('.yr-totals dd')], ['3', '5', '3'])
        self.assertNotIn('Alice', self.b.get(path, follow_redirects=True).text)
        self.a.put('/api/account/stats-sources', headers=headers, json={'owner': 'kyle', 'enabled': False})
        private = self.a.get(path, headers=headers, follow_redirects=True)
        self.assertNotIn('Public', private.text)
        self.assertEqual(private.headers['Cache-Control'], 'no-store')
        shared = self.a.get(public.request.full_path, headers=headers)
        self.assertIn('Public', shared.text)
        self.assertNotIn('Alice', shared.text)
        self.assertNotEqual(self.a.get(path + '?view=invalid', headers=headers).status_code, 200)

    mine = '/2026-in-review/mine/'

    def test_main_doubles_filter_applies_before_calendar_totals_and_locations(self):
        path = '/2026-in-review/'
        with sqlite3.connect(self.path) as db:
            db.executescript('''
                ALTER TABLE other_games ADD COLUMN location TEXT;
                INSERT INTO vollis_games VALUES (1,'2026-05-15','Solo','Z');
                INSERT INTO other_games VALUES (1,'2026-01-01','Volleyball','Coed','The Oasis');
                INSERT INTO other_games VALUES (2,'2026-01-02','Volleyball','Doubles','The Oasis');
                INSERT INTO other_games VALUES (3,'2026-01-03','Board games','Chess','The Oasis');
                UPDATE games SET game_date='2026-03-31', location='TK' WHERE id=2;
                INSERT INTO games VALUES (4,'2026-03-01','A','B',21,'C','D',18,'TK','open');
            ''')
        doc = BeautifulSoup(self.b.get(path, follow_redirects=True).data, 'html.parser')
        self.assertEqual([t.text for t in doc.select('.yr-totals dd')], ['2', '5', '2'])
        self.assertEqual([t.text for t in doc.select('.yr-months span')], ['0','0','2'] + ['0'] * 9)
        self.assertIn('through Mar 31', doc.select_one('.yr-intro').text)
        self.assertIn('Doubles only', doc.select_one('.yr-intro').text)
        self.assertIn('TK, Hermosa Beach', doc.select_one('#stat-6').text)
        self.assertEqual(doc.select_one('#stat-13 .yr-value').text, '81')
        for word in ['Beyond doubles', 'Solo', 'Vollis', 'Coed', 'Chess']:
            self.assertNotIn(word, doc.text)
        with sqlite3.connect(self.path) as db:
            db.execute('DELETE FROM games')
        empty = self.b.get(path, follow_redirects=True)
        self.assertIn('No 2026 doubles games', empty.text)
        self.assertNotIn('yr-stat', empty.text)

    def test_location_editions_match_whole_places_and_only_the_doubles_table(self):
        with sqlite3.connect(self.path) as db:
            db.executescript('''
                UPDATE games SET location='TK';
                ALTER TABLE vollis_games ADD COLUMN location TEXT;
                ALTER TABLE other_games ADD COLUMN location TEXT;
                INSERT INTO vollis_games VALUES (1,'2026-01-01','Singles','Z','TK');
                INSERT INTO other_games (game_date, game_type, game_name, location)
                    VALUES ('2026-01-01','Volleyball','Coed','The Oasis');
            ''')
            db.executemany("""INSERT INTO games (game_date,winner1,winner2,winner_score,loser1,loser2,loser_score,location)
                VALUES ('2026-01-01',?,'B',21,'C','D',19,?)""", [
                ('City', 'Gainesville, Florida, USA'), ('Park', 'Abby Wambach Park'),
                ('Campus', 'UVS'), ('Other town', 'East Gainesville, Florida, USA'),
                ('Other state', 'Gainesville, GA'), ('Other country', 'California, Canada'),
                ('Beach', 'Manhattan Beach, CA'), ('State', 'California'),
                ('Venue', 'The Oasis'), ('Legacy', 'Dunedin, FL'),
                ('City only', 'Dunedin, Florida, USA'), ('Next door', 'Other court, Dunedin, FL'),
                ('Misleading', 'Not The Oasis, Dunedin, Florida, USA'), ('Unset', None)])
        for key, expected in [('gainesville', {'City', 'Park', 'Campus'}),
                              ('california', {'Beach', 'State', 'Public'}),
                              ('the-oasis', {'Venue', 'Legacy'})]:
            with self.subTest(key=key):
                path = f'/2026-in-review/{key}/'
                response = self.b.get(path + '?division=women&location=Largo&start_date=2026-05-01',
                                      follow_redirects=True)
                self.assertEqual(response.status_code, 200)
                doc = BeautifulSoup(response.data, 'html.parser')
                self.assertIn(REVIEW_PLACES[key].name, doc.h1.text)
                self.assertIn('Doubles only', doc.select_one('.yr-intro').text)
                self.assertNotIn('Beyond doubles', doc.text)
                self.assertNotIn('All locations', doc.text)
                self.assertEqual(doc.select_one('.yr-totals dd').text, str(len(expected)))
                self.assertEqual(sum(int(t.text) for t in doc.select('.yr-months span')), len(expected))
                self.assertEqual({t.text for t in doc.select('.yr-standings tbody th')}, expected | {'B','C','D'})
                self.assertEqual(doc.select_one('.yr-switch [aria-current]')['href'].split('?')[0], path)
                self.assertTrue(all('view=' in a['href'] for a in doc.select('.yr-switch a')))
                self.assertEqual(len(doc.select('.yr-places a')), 3)
        self.assertEqual(self.b.get('/2026-in-review/florida/').status_code, 404)
        self.assertEqual(self.b.get('/2026-in-review/the-oasis/?view=invalid').status_code, 404)

    def test_location_sharing_uses_authorized_sources_and_merges_before_location_filter(self):
        path = '/2026-in-review/gainesville/'
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE games SET location='UVS' WHERE id=2")
        headers = self.register(self.a, 'alice')
        database = provision_database(self.path, account_for_user(self.path, 'alice')['id'])
        with sqlite3.connect(database) as db:
            db.executescript('''
                INSERT INTO games VALUES (2,'2026-12-31','B','Public',22,'D','C',20,'The Oasis','women');
                INSERT INTO games VALUES (3,'2026-12-01','Own','B',21,'C','D',12,'Forest Park','open');
            ''')
        response = self.a.get(path, headers={**headers, 'Accept': 'text/html'}, follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        doc = BeautifulSoup(response.data, 'html.parser')
        self.assertEqual(doc.select_one('.yr-totals dd').text, '1')
        self.assertIn('Own', doc.text)
        self.assertNotIn('Public', doc.text)
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        self.assertEqual(doc.select_one('.yr-switch a')['href'], self.mine)
        links = {a.text: a['href'] for a in doc.select('.yr-places a')}
        oasis = self.a.get(links['The Oasis'])
        self.assertIn('22–20', oasis.text)
        self.assertNotIn('Own', oasis.text)
        self.assertIn('No 2026 doubles games', self.a.get(links['California']).text)
        public = self.b.get(path, follow_redirects=True)
        self.assertNotIn('Own', public.text)
        self.assertIn('Public', public.text)
        shared = self.a.get(public.request.full_path, headers=headers)
        self.assertNotIn('Own', shared.text)
        self.assertIn('Public', shared.text)

    def test_local_player_standings_and_leaders_use_only_complete_rosters(self):
        with sqlite3.connect(self.path) as db:
            db.executescript('''
                INSERT INTO games VALUES (4,'2026-03-01','A','B',21,'C','D',19,'The Oasis','open');
                INSERT INTO games VALUES (5,'2026-03-01','C','A',22,'B','D',20,'The Oasis','open');
                INSERT INTO games VALUES (6,'2026-06-02','D','B',21,'C','A',11,'The Oasis','women');
                INSERT INTO games VALUES (7,'2026-06-03','A','?',21,'C','D',17,'The Oasis','open');
            ''')
        review = year_in_review(self.path, REVIEW_PLACES['the-oasis'])
        self.assertEqual(review['games'], 4)
        self.assertEqual(review['standings'][0], dict(name='A', played=3, wins=2, losses=1,
                                                     rate='66.7%', days=2))
        self.assertEqual(sum(r['wins'] for r in review['standings']), 6)
        cards = by_number(review)
        self.assertEqual(cards[41]['value'], '3 games')
        self.assertEqual(cards[46]['value'], '2 wins')
        self.assertEqual(cards[50]['value'], '4 pairs')
        self.assertNotIn(21, cards)
        self.assertNotIn(31, cards)

    def test_signed_in_iphone_reader_does_not_prompt_for_a_web_email(self):
        headers = self.register(self.a, 'alice')
        html = {'Accept': 'text/html'}
        for path in (self.mine, '/2026-in-review/'):
            response = self.a.get(path, headers={**html, 'Authorization': headers['Authorization']},
                                  follow_redirects=True)
            self.assertEqual(response.status_code, 200)
            self.assertIn('yr-switch', response.text)
            self.assertEqual(self.a.get(path, headers={**html, 'Authorization': 'Bearer expired'}).status_code, 401)
        self.assertEqual(self.a.get(self.mine, headers=html).location, '/login/')

    def setup_player(self):
        with sqlite3.connect(self.path) as db:
            db.executescript('''
                ALTER TABLE site_users ADD COLUMN player_name TEXT;
                ALTER TABLE players ADD COLUMN nickname TEXT;
                ALTER TABLE players ADD COLUMN email TEXT;
                ALTER TABLE games ADD COLUMN entered_by TEXT;
                ALTER TABLE vollis_games ADD COLUMN winner_score INTEGER;
                ALTER TABLE vollis_games ADD COLUMN loser_score INTEGER;
                ALTER TABLE other_games ADD COLUMN winner1 TEXT;
                ALTER TABLE other_games ADD COLUMN loser15 TEXT;
                ALTER TABLE other_games ADD COLUMN winner_score INTEGER;
                ALTER TABLE other_games ADD COLUMN loser_score INTEGER;
                ALTER TABLE other_games ADD COLUMN is_tie INTEGER DEFAULT 0;
                INSERT INTO players(full_name) VALUES ('Alice Lake'), ('Alice Hill');
            ''')
        headers = self.register(self.a, 'alice')
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE site_users SET player_name='Alice Lake', display_name='Alice Hill' WHERE username='alice'")
        return headers, provision_database(self.path, account_for_user(self.path, 'alice')['id'])

    def test_personal_history_sources_matching_and_rematches(self):
        headers, database = self.setup_player()
        with sqlite3.connect(database) as db:
            db.executescript('''
                INSERT INTO games VALUES (1,'2026-06-02 20:00','Alice Lake','B',21,'C','D',19,'Own beach','open','alice');
                INSERT INTO games VALUES (2,'2026-06-02','Others','B',21,'C','D',14,NULL,'open','alice');
                INSERT INTO games VALUES (3,'2025-12-31','Old','B',21,'C','D',18,NULL,'open','alice');
                INSERT INTO vollis_games VALUES (1,'2026-06-01','C','Alice Lake',15,10);
                INSERT INTO other_games (id,game_date,game_type,game_name,winner1,loser15,winner_score,loser_score,is_tie)
                    VALUES (1,'2026-08-01','Board games','Chess','C','Alice Lake',1,1,1);
            ''')
        with sqlite3.connect(self.path) as db:
            db.executescript('''
                INSERT INTO games VALUES (4,'2026-06-02 10:00','b',' ALICE   lake ',21,'D','C',19,'Duplicate venue','open','Kyle');
                INSERT INTO games VALUES (5,'2026-06-02 11:00','B','Alice Lake',21,'C','D',19,'Rematch','open','Kyle');
                INSERT INTO games VALUES (6,'2026-06-02 12:00','C','D',21,'B','Alice Lake',18,NULL,'women',' kYle ');
                INSERT INTO games VALUES (7,'2026-06-03','Another owner','B',21,'C','Alice Lake',12,NULL,'open','dave');
                INSERT INTO games VALUES (8,'2026-06-04','Alice Hill','B',21,'C','D',14,NULL,'open','Kyle');
                INSERT INTO games VALUES (9,'2027-01-01','Next','B',21,'C','Alice Lake',20,NULL,'open','Kyle');
                INSERT INTO vollis_games VALUES (1,'2026-06-01','C','Alice Lake',15,10);
                INSERT INTO vollis_games VALUES (2,'2026-07-01','Alice Lake','Other side',15,12);
                INSERT INTO other_games (id,game_date,game_type,game_name,winner1,loser15,winner_score,loser_score,is_tie)
                    VALUES (1,'2026-08-01','Board games','Chess','Alice Lake','C',1,1,1),
                           (2,'2026-08-03','Board games','Checkers','D','Alice Lake',2,1,0);
            ''')
        self.a.put('/api/account/stats-sources', headers=headers, json={'owner': 'kyle', 'enabled': False})
        response = self.a.get(self.mine + '?location=Elsewhere&division=open&start_date=2026-12-01', headers=headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        page = BeautifulSoup(response.data, 'html.parser')
        self.assertEqual(page.select_one('.yr-name').text, 'Alice Lake')
        self.assertEqual(page.select_one('.yr-totals dd').text, '8')
        self.assertEqual(len(page.select('.yr-log li')), 8)
        self.assertEqual(sum(int(tag.text) for tag in page.select('.yr-months span')), 8)
        self.assertIn('4 from your account · 4 added from KT Stats · 3 matches counted once', page.get_text())
        self.assertEqual([dd.contents[0] for dd in page.select('.yr-highlights dd')], ['3–3–1', 'B', 'C'])
        self.assertIn('2–1 in doubles', page.get_text())
        for expected in ['Others', 'Own beach', 'Rematch', 'Other side', 'Chess', 'Checkers']:
            self.assertIn(expected, page.get_text())
        for omitted in ['Public', 'Duplicate venue', 'Alice Hill', 'Another owner', 'Next', 'Old']:
            self.assertNotIn(omitted, page.get_text())
        self.assertEqual(self.a.get(self.mine).data, self.a.get(self.mine, headers=headers).data)
        with sqlite3.connect(database) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM games').fetchone()[0], 3)

    def test_personal_linked_copy_wins_even_when_edited(self):
        headers, database = self.setup_player()
        for path, identifier, score in [(self.path, 20, 30), (database, 1, 25)]:
            with sqlite3.connect(path) as db:
                ensure_shared_game_links(db)
                db.execute("""INSERT INTO games VALUES (?, '2026-12-12', 'Alice Lake', 'B', ?, 'C', 'D',
                           23, NULL, 'open', 'Kyle')""", (identifier, score))
                db.execute("INSERT INTO shared_game_links VALUES ('games', ?, 'copied')", (identifier,))
        page = self.a.get(self.mine, headers=headers)
        self.assertIn('25–23', page.text)
        self.assertNotIn('30–23', page.text)
        self.assertIn('1 match counted once', page.text)
        with sqlite3.connect(database) as db:
            db.execute('DELETE FROM games')
        page = self.a.get(self.mine)
        self.assertIn('30–23', page.text)
        self.assertIn('0 from your account · 1 added from KT Stats', page.text)

    def test_personal_access_ignores_other_sources_and_rejects_share_links(self):
        headers, database = self.setup_player()
        with sqlite3.connect(database) as db:
            db.execute("INSERT INTO vollis_games VALUES (1, '2026-03-01', 'Only Alice', 'B', 15, 4)")
        self.a.put('/api/account/stats-sharing', headers=headers, json={'share_stats': True})
        token = self.a.get('/api/account/stats-share', headers=headers).json['view']
        self.assertEqual(self.b.get(self.mine).status_code, 302)
        self.assertEqual(self.b.get(self.mine + '?view=' + token).status_code, 403)
        self.assertEqual(self.a.get(self.mine + '?view=' + token, headers=headers).status_code, 403)
        self.assertEqual(self.b.get(self.mine, headers={'Authorization': 'Bearer invalid'}).status_code, 401)
        bob = self.register(self.b, 'bob')
        self.assertEqual(self.b.put('/api/account/stats-sources', headers=bob,
                                    json={'owner': 'alice', 'enabled': True}).status_code, 200)
        page = self.b.get(self.mine + '?username=alice&player=Alice+Lake', headers=bob)
        self.assertIn('No 2026 games yet', page.text)
        self.assertNotIn('Only Alice', page.text)
        group = self.b.get('/2026-in-review/', headers=bob, follow_redirects=True)
        self.assertNotIn('Only Alice', group.text)
        self.assertIn('href="/2026-in-review/mine/"', group.text)
        self.assertIn('Only Alice', self.a.get(self.mine, headers=headers).text)
        self.assertNotIn(self.mine, self.app.test_client().get('/2026-in-review/', follow_redirects=True).text)
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE site_users SET active=0 WHERE username='alice'")
        self.assertEqual(self.a.get(self.mine, headers=headers).status_code, 401)

    def test_personal_name_fallback_restrictions_and_kyle(self):
        headers, database = self.setup_player()
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE site_users SET player_name=NULL WHERE username='alice'")
            db.execute("INSERT INTO vollis_games VALUES (1,'2026-03-01','Alice Hill','D',15,4)")
        self.assertIn('15–4', self.a.get(self.mine, headers=headers).text)
        with patch('personal_review.restricted_authors', return_value={'kyle'}):
            self.assertIn('No 2026 games yet', self.a.get(self.mine, headers=headers).text)
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE site_users SET display_name=NULL WHERE username='alice'")
        self.assertIn('No 2026 games yet', self.a.get(self.mine, headers=headers).text)
        with sqlite3.connect(self.path) as db:
            db.execute("DELETE FROM players WHERE full_name='Alice Lake'")
        self.assertIn('15–4', self.a.get(self.mine, headers=headers).text)
        kyle = {'Authorization': 'Bearer shared-token'}
        self.b.put('/api/account/stats-sources', headers=kyle, json={'owner': 'kyle', 'enabled': False})
        page = self.b.get(self.mine, headers=kyle)
        self.assertEqual(page.headers['Cache-Control'], 'no-store')
        self.assertIn('2 from your account', page.text)
        self.assertNotIn('added from KT Stats', page.text)

    def test_legacy_entrants_are_separate_from_kyle_even_in_one_database(self):
        self.setup_player()
        with sqlite3.connect(self.path) as db:
            db.executescript('''
                INSERT INTO site_users (username, player_name) VALUES ('legacy', 'Alice Lake');
                INSERT INTO games VALUES (10, '2026-02-01', 'Scorekeeper', 'B', 30, 'C', 'D', 27, NULL, 'open', 'Legacy');
                INSERT INTO games VALUES (11, '2026-02-02', 'Alice Lake', 'B', 25, 'C', 'D', 23, NULL, 'open', 'Kyle');
            ''')
        self.tokens['old-login'] = 'legacy'
        legacy = self.b.get(self.mine, headers={'Authorization': 'Bearer old-login'})
        self.assertIn('1 from your account · 1 added from KT Stats', legacy.text)
        self.assertIn('Scorekeeper', legacy.text)
        self.assertNotIn('Public', legacy.text)
        kyle = self.b.get(self.mine, headers={'Authorization': 'Bearer shared-token'})
        self.assertNotIn('Scorekeeper', kyle.text)
        self.assertIn('Public', kyle.text)
