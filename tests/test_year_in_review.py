from datetime import date
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

from bs4 import BeautifulSoup
from flask import render_template
from jinja2 import ChoiceLoader, DictLoader, FileSystemLoader

from private_accounts import account_for_user, provision_database
from tests import test_private_accounts as fixtures
from year_in_review import Game, featured, year_in_review


def doubles(day, winners, losers, high=21, low=19, location='Largo, Florida, USA'):
    return Game(day, 'games', 'Doubles', 'Volleyball', tuple(winners), tuple(losers),
                high, low, location, False)


def review_for(games):
    with patch('year_in_review.read_games', return_value=sorted(games, key=lambda g: g.day)):
        return year_in_review('unused')


def by_number(review):
    return {card['number']: card for chapter in review['chapters'] for card in chapter['cards']}


class HighlightsTests(unittest.TestCase):
    def test_holiday_dates_are_inclusive(self):
        for day, expected in [('2026-12-24', False), ('2026-12-25', True),
                              ('2027-01-01', True), ('2027-01-10', True), ('2027-01-11', False)]:
            self.assertEqual(featured(date.fromisoformat(day)), expected)

    def test_full_edition_and_stable_numbers(self):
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
        review = review_for(games)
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
        result = review_for(games)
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

        @self.app.get('/2026-in-review/')
        def review_2026():
            return render_template('year_in_review.html', base_template='frame.html',
                                   review=year_in_review(self.path))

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
