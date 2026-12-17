"""Season access, game membership and rendering against real account databases."""
from datetime import date
import json
import sqlite3
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup
from flask import session

from email_content import create_doubles_email_html, recap_html_for_page
from private_accounts import account_for_user, provision_database
from recap_seasons import recap_with_season_stats
from tests import test_seasons as fixtures


class RecapSeasonTests(unittest.TestCase):
    register = fixtures.SeasonTests.register
    create = fixtures.SeasonTests.create
    game = fixtures.SeasonTests.game

    def setUp(self):
        fixtures.SeasonTests.setUp(self)
        self.a = self.app.test_client()
        self.headers = self.register(self.a, 'tyler')
        self.own_path = provision_database(self.path, account_for_user(self.path, 'tyler')['id'])
        self.app.config['SITE_BASE_URL'] = 'https://stats.example'
        self.game(1, '2025-12-31 00:00:00', owner=' Tyler ', winner='Alex')
        self.game(2, '2026-01-02 23:59:59', owner='tyler', winner='Pat', loser='Alex')
        self.game(3, '2026-01-03', owner='tyler', winner='Too late')
        self.game(4, owner='bob', winner='Another account')
        self.game(5, owner='tyler', division='women', winner='Another division')
        self.game(6, owner='tyler', path=self.path, winner='Wrong database')
        html = create_doubles_email_html(
            'An exciting finish!', [['Alex', 1, 0, 1.0, 6]],
            [[1, '12/31/2025', 'Alex', 'B', 21, 'C', 'D', 15]], date(2025, 12, 31),
            hero_image_url='https://stats.example/hero.png')
        self.recap = dict(username='TYLER', game_type='doubles', game_ids_json='["1"]',
                          html_body=html, plain_text_body='Original recap')

    def page(self, viewer='', **changes):
        with self.app.test_request_context('/recap/test/?published=1'):
            if viewer:
                session.update(logged_in=True, username=viewer)
            row = recap_with_season_stats(dict(self.recap, **changes))
            return BeautifulSoup(recap_html_for_page(row['html_body']), 'html.parser')

    def share(self, season, enabled=True):
        response = self.a.open('/api/seasons/' + season['id'] + '/share', headers=self.headers,
                               method='POST' if enabled else 'DELETE')
        self.assertEqual(response.status_code, 200)

    def test_private_standings_only_for_creator_and_never_in_email(self):
        season = self.create(name='Under the Lights', minimum_mode='fixed', minimum_games=2)['season']
        for viewer in ('', 'bob', 'Kyle'):
            self.assertIsNone(self.page(viewer).select_one('.recap-season'))
        page = self.page('tyler')
        card = page.select_one('.recap-season')
        self.assertIn('Only you', card.select_one('.rs-private').text)
        self.assertIn('#f3cd87', card['style'])
        self.assertIsNotNone(card.select_one('svg.rs-court'))
        self.assertIn('1 more to qualify', card.text)
        self.assertTrue(card.select('td.season-unranked'))
        self.assertIn('/seasons/' + season['id'] + '/', card.select_one('.rs-link')['href'])
        with self.app.test_request_context():
            session.update(logged_in=True, username='tyler')
            self.assertIs(recap_with_season_stats(self.recap, email=True), self.recap)
        self.assertNotIn('Under the Lights', self.recap['html_body'])

    def test_shared_card_preserves_recap_and_uses_full_matching_standings(self):
        result = self.create(name='<Summer> & Friends')
        self.share(result['season'])
        page = self.page()
        self.assertEqual(page.select_one('.summary-text').get_text(strip=True), 'An exciting finish!')
        self.assertIn('100%', page.select_one('.stats-table').text)
        self.assertIn('21', page.select_one('.games-table').text)
        self.assertEqual(page.select_one('.hero-image-card img')['src'], 'https://stats.example/hero.png')
        self.assertIsNotNone(page.select_one('.recap-season + .footer'))
        card = page.select_one('.recap-season')
        self.assertEqual(page.select_one('.recap-jumps a[href="#season-stats"]').text, 'Season stats')
        self.assertEqual(card['id'], 'season-stats')
        self.assertEqual(card.select_one('.rs-name').text, '<Summer> & Friends')
        self.assertNotIn('<summer>', str(card))
        self.assertIn('Dec 31, 2025 – Jan 2, 2026', card.text)
        self.assertIn('2 games', card.h3.text)
        self.assertIn('Champion', card.text)
        self.assertIn('Most improved', card.text)
        self.assertEqual(len(card.select('table')), 1)
        detail = self.app.test_client().get(card.select_one('.rs-link')['href'])
        self.assertEqual(detail.status_code, 200)
        full = BeautifulSoup(detail.data, 'html.parser')
        self.assertEqual(full.select_one('.season-title').text, card.select_one('.season-title').text)
        self.assertEqual(full.select_one('.season-dates').text, card.select_one('.season-dates').text)
        selected = full.select_one('[data-season-group="doubles:open"]')
        self.assertEqual([a['href'] for a in selected.select('.season-winner')],
                         [a['href'] for a in card.select('.season-winner')])
        self.assertEqual([meter['style'] for meter in selected.select('.season-meter span')],
                         [meter['style'] for meter in card.select('.season-meter span')])
        group = next(g for g in result['groups'] if g['id'] == 'doubles:open')
        alex = next(row for row in group['stats'] if row['name'] == 'Alex')
        row = card.find('a', string='Alex').find_parent('tr')
        self.assertEqual([td.get_text(strip=True) for td in row.select('td')][1:],
                         ['1–1', '50%', f"{alex['rating']:.2f}"])
        self.assertEqual(parse_qs(urlsplit(row.a['href']).query), {'group': ['doubles:open'], 'player': ['Alex']})
        for excluded in ('Another account', 'Wrong database', 'Too late', 'Another division'):
            self.assertNotIn(excluded, card.text)
        with self.app.app_context():
            email = recap_with_season_stats(self.recap, email=True)
        self.assertIn('Original recap', email['plain_text_body'])
        self.assertIn('Alex · 1–1 · 50%', email['plain_text_body'])
        mail = BeautifulSoup(email['html_body'], 'html.parser')
        self.assertFalse(mail.select('.recap-season svg'))
        self.assertIn('Most improved', mail.select_one('.recap-season').text)
        self.assertIn('.rs-meter', str(mail.head))
        link = mail.select_one('.rs-link')['href']
        self.assertTrue(link.startswith('https://stats.example/season/s/'))
        self.assertEqual(self.app.test_client().get(urlsplit(link).path).status_code, 200)
        self.share(result['season'], False)
        self.assertIsNone(self.page().select_one('.recap-season'))
        with self.app.app_context():
            self.assertIs(recap_with_season_stats(self.recap, email=True), self.recap)

    def test_dual_award_keeps_both_metrics_and_shared_titles_keep_both_players(self):
        template = self.app.jinja_env.get_template('partials/season_presentation.html')
        award = template.module.awards
        first = dict(name='Alex & Pat', rating=26.5, rating_gain=2.25)
        second = dict(name='Lee', rating=26.5, rating_gain=1.5)
        group = dict(champions=[first], most_improved=[first], award_metric='rating')
        url = '/seasons/example/?group=doubles%3Aopen'
        card = BeautifulSoup(award(group, False, url), 'html.parser')
        self.assertEqual(len(card.select('a.season-winner')), 1)
        self.assertIn('Season leader', card.text)
        self.assertIn('Most improved', card.text)
        self.assertIn('26.50 rating', card.text)
        self.assertIn('+2.25 rating gain', card.text)
        self.assertEqual(parse_qs(urlsplit(card.a['href']).query),
                         {'group': ['doubles:open'], 'player': ['Alex & Pat']})
        group['champions'].append(second)
        card = BeautifulSoup(award(group, True, url), 'html.parser')
        self.assertEqual(len(card.select('.season-award')), 2)
        self.assertIn('Champions', card.text)
        self.assertEqual([a.strong.text for a in card.select('.season-winner')], ['Alex & Pat', 'Lee', 'Alex & Pat'])

    def test_all_selected_keys_must_belong_to_the_same_visible_season(self):
        self.create(name='Whole season')
        self.create(name='First day', end_date='2025-12-31')
        self.assertEqual(len(self.page('tyler').select('.recap-season')), 2)
        page = self.page('tyler', game_ids_json='[1, "2", 1]')
        self.assertEqual([el.text for el in page.select('.rs-name')], ['Whole season'])
        for ids in ('[]', 'bad json', '{}', '[1,3]', '[4]', '[6]', '[999]', '["other:1"]'):
            with self.subTest(ids=ids):
                self.assertIsNone(self.page('tyler', game_ids_json=ids).select_one('.recap-season'))
        with patch('content_safety.restricted_authors', return_value={'tyler'}):
            self.assertIsNone(self.page('tyler').select_one('.recap-season'))

    def test_other_creators_unchanged_even_when_tyler_plays_or_views(self):
        self.share(self.create()['season'])
        bob_path = provision_database(self.path, account_for_user(self.path, 'bob')['id'])
        self.game(1, owner='bob', winner='Tyler Weston', path=bob_path)
        season = self.b.post('/api/seasons', headers=self.other_headers, json=self.defaults).json['season']
        self.b.post('/api/seasons/' + season['id'] + '/share', headers=self.other_headers)
        with self.app.test_request_context():
            session.update(logged_in=True, username='tyler')
            recap = dict(self.recap, username='bob')
            self.assertIs(recap_with_season_stats(recap), recap)
        with sqlite3.connect(self.path) as conn:
            conn.execute('ALTER TABLE site_users ADD COLUMN player_name TEXT')
            conn.execute("UPDATE site_users SET player_name='Tyler Weston' WHERE username='bob'")
        self.assertIn('Tyler Weston', self.page(username='bob').select_one('.recap-season').text)

    def test_mixed_ids_with_same_number_stay_separate_and_ties_are_visible(self):
        with sqlite3.connect(self.own_path) as conn:
            conn.execute("INSERT INTO vollis_games VALUES (1,'2026-01-01','Solo',21,'Rival',15,'tyler')")
            conn.execute("INSERT INTO other_games VALUES (1,'2026-01-01','Chess','Board games','Solo','Rival',1,1,'tyler',1)")
        self.share(self.create()['season'])
        for kind, ids, titles in (
            ('vollis', [1], ['Vollis']),
            ('other', [1], ['Chess']),
            ('other', ['doubles:5', 'vollis:1', 'other:1'], ['Women’s Doubles', 'Chess', 'Vollis']),
            ('other', ['doubles:1', 'vollis:2'], []),
        ):
            with self.subTest(kind=kind, ids=ids):
                page = self.page(game_type=kind, game_ids_json=json.dumps(ids))
                tables = page.select('.recap-season table')
                self.assertEqual([t['aria-label'] for t in tables],
                                 [f'Winter league · {title} standings' for title in titles])
                if 'Chess' in titles:
                    table = tables[titles.index('Chess')]
                    self.assertIn('W–L–T', table.text)
                    self.assertIn('0–0–1', table.text)
                    self.assertNotIn('Rating', table.text)


if __name__ == '__main__':
    unittest.main()
