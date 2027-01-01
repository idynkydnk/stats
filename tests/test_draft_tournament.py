from collections import Counter
from datetime import date
import json
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

from bs4 import BeautifulSoup
from jinja2 import FileSystemLoader

from draft_tournament import BEACH_LINEUP, new_event
from game_locations import CATALOG, game_location
from email_content import build_doubles_email_payload, recap_html_for_page, _recap_winner_names
from private_accounts import account_for_user, ai_account_context, provision_database
from stat_functions import calculate_stats_from_games, todays_doubles_dashboard_payload
from tests import test_private_accounts as fixtures
from tournament_routes import register_tournaments
from tournament_store import read_card, change_event, recap_card, rename_player

BASE = '/api/tournaments/draft'


class DraftTournamentTests(unittest.TestCase):
    register = fixtures.PrivateAccountTests.register

    def setUp(self):
        fixtures.PrivateAccountTests.setUp(self)
        with sqlite3.connect(self.path) as conn:
            conn.executescript('''
                DROP TABLE games;
                CREATE TABLE games (id INTEGER PRIMARY KEY, game_date TEXT, winner1 TEXT, winner2 TEXT,
                    winner_score INTEGER, loser1 TEXT, loser2 TEXT, loser_score INTEGER, updated_at TEXT,
                    comments TEXT, entered_timezone TEXT, updated_by TEXT, location TEXT, entered_by TEXT,
                    division TEXT DEFAULT 'open');
                DROP TABLE players;
                CREATE TABLE players(id INTEGER PRIMARY KEY, full_name TEXT, email TEXT, notes TEXT,
                    created_at TEXT, updated_at TEXT, date_of_birth TEXT, height TEXT,
                    photo_path TEXT, full_body_photo_path TEXT, nickname TEXT);''')
        for name in ('log_activity', 'clear_stats_cache', 'update_kobs', '_remember_game_location'):
            setattr(self.service, name, Mock())
        from time_display import stats_today
        self.service.stats_today = stats_today
        self.service.entry_player_names = lambda *a: BEACH_LINEUP
        self.service.all_players_ordered_for_doubles = lambda **kw: []
        self.service._game_location_form_context = lambda: {'locations': []}
        register_tournaments(self.app, self.service)
        self.app.add_url_rule('/api/todays_doubles_dashboard', 'api_todays_doubles_dashboard',
                              todays_doubles_dashboard_payload)
        self.app.jinja_loader = FileSystemLoader(str(Path(__file__).resolve().parents[1] / 'templates'))
        self.app.context_processor(lambda: dict(base_template='base.html', stats_location_url=lambda **kw: '/'))
        for endpoint in ('index', 'tournaments', 'seasons_list', 'login', 'logout', 'stats_default', 'player_list', 'games', 'stats',
                         'my_review_2026', 'review_2026', 'select_ai_prompt', 'my_ai_recaps', 'my_ai_flyers', 'add_game'):
            if endpoint not in self.app.view_functions:
                self.app.add_url_rule('/stub/' + endpoint, endpoint, lambda: '')
        self.app.add_url_rule('/api/doubles/games/<int:game_id>', 'api_doubles_delete',
                              lambda game_id: 'deleted', methods=['DELETE'])
        self.headers = self.register(self.a, 'alice')
        self.account = provision_database(self.path, account_for_user(self.path, 'alice')['id'])
        self.data = dict(name='Winter <Tour>', players=BEACH_LINEUP, day='2026-12-29',
                         timezone='America/New_York', location='The Oasis', division='women', buy_in=20)

    def start(self):
        r = self.a.post(BASE, headers=self.headers, json=self.data)
        self.assertEqual(r.status_code, 201, r.text)
        self.card = r.json
        self.path_api = BASE + '/' + self.card['id']
        self.web = '/tournaments/' + self.card['id'] + '/'

    def change(self, status=200, **values):
        body = dict(version=self.card['version'], **values)
        response = self.a.post(self.path_api, headers=self.headers, json=body)
        self.assertEqual(response.status_code, status, response.text)
        if status == 200:
            self.card = response.json

    def score(self, key, a=21, b=17, status=200):
        self.change(status, action='score', key=key, a=a, b=b, comment='Keep this comment')

    def pools(self):
        for game in self.card['games'][:6]:
            self.score(game['key'])

    def draft(self):
        for i in range(1, 4):
            pick = self.card['draft'][-1]
            self.change(action='pick', number=i, partner=pick['choices'][-1])

    def finish(self):
        self.start()
        self.pools()
        self.draft()
        self.score('semi1', 19, 21)
        self.score('semi2', 23, 21)
        self.score('title', 21, 18)
        self.score('third', 19, 21)

    def test_exact_rotation_and_all_ten_regular_games(self):
        self.finish()
        c = self.card
        games = c['games']
        self.assertEqual([','.join(n.split()[0] for n in g['left'] + g['right']) for g in games[:6]], [
            'Brett,Lee,Dom,Joey', 'Brad,Kyle,John,Troy', 'Brett,Joey,Dom,Lee',
            'Brad,John,Kyle,Troy', 'Brett,Dom,Joey,Lee', 'Brad,Troy,John,Kyle'])
        self.assertTrue(all(('Joey Cash' in g['left'] + g['right']) == (g['net'] == 1) for g in games))
        self.assertEqual(Counter(n for g in games for n in g['left'] + g['right']), Counter(dict.fromkeys(BEACH_LINEUP, 5)))
        self.assertEqual([p['number'] for p in c['places']], [4, 2, 3, 1])
        self.assertEqual(c['places'][0]['team'], c['champions'])
        self.assertEqual((c['pot'], c['prize']), (160, 80))
        self.assertEqual([r['wins'] + r['losses'] for r in c['playoffs']], [2] * 8)
        self.assertEqual([r['wins'] + r['losses'] for r in c['order']], [3] * 8)
        self.assertEqual(self.service.update_kobs.call_count, 10)
        with sqlite3.connect(self.account) as conn:
            saved = conn.execute('SELECT * FROM games').fetchall()
            self.assertEqual(len(saved), 10)
            self.assertTrue(all(r[1].startswith('2026-12-29 ') and r[10] == 'America/New_York'
                                and r[12].startswith('The Oasis') and r[13:] == ('alice', 'women') for r in saved))
            self.assertEqual({r[0]: (r[1], r[2], r[4]) for r in calculate_stats_from_games(saved)},
                             {r['name']: (r['wins'], r['losses'], r['diff']) for r in c['overall']})
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM players').fetchone()[0], 8)
        with sqlite3.connect(self.path) as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM games').fetchone()[0], 0)

    def test_order_gates_ties_and_corrections(self):
        self.start()
        self.score('B1', 15, 11, 400)
        self.score('B1', 21, 21, 400)
        self.score('B1', 21, -1, 400)
        self.score('semi1', status=400)
        self.change(400, action='pick', number=1, partner='Joey Cash')
        self.pools()
        first = self.card['order']
        self.assertTrue(all(p['drawn'] for p in first))
        self.assertEqual(self.a.get(self.path_api, headers=self.headers).json['order'], first)
        self.assertEqual(self.card['draft'][0]['captain'], first[0]['name'])
        self.change(400, action='pick', number=1, partner=first[0]['name'])
        self.draft()
        self.assertEqual(len(self.card['draft']), 4)
        self.change(action='pick', number=1, partner=first[1]['name'])
        self.assertEqual(len(self.card['draft']), 2)
        self.score('B1', 10, 21)
        self.assertEqual(len(self.card['draft']), 1)
        self.assertIsNone(self.card['draft'][0]['partner'])
        self.assertFalse(self.card['locked'])
        self.draft()
        self.score('semi1', 15, 10, 400)
        self.score('semi1')
        self.change(400, action='pick', number=1, partner=first[1]['name'])
        self.score('title', status=400)
        self.score('semi2')
        self.score('third')
        self.score('semi1', 17, 21, 400)
        self.score('title')
        before = self.card['champions']
        self.score('title', 20, 22)
        self.assertNotEqual(before, self.card['champions'])
        self.score('B1', 21, 10)
        self.assertTrue(self.card['revised'])
        self.assertEqual(self.card['played'], 10)
        self.change(400, action='clear', key='semi1')
        with patch('ios_api.record_deletion'), patch('stat_functions.recompute_players_after_delete'):
            for key in ('title', 'third', 'semi1', 'semi2'):
                self.change(action='clear', key=key)
        self.assertFalse(self.card['revised'])
        self.assertIsNone(self.card['draft'][0]['partner'])
        self.assertEqual(self.card['draft'][0]['captain'], self.card['order'][0]['name'])

    def test_duplicate_retry_rollback_and_clear(self):
        self.start()
        request = dict(action='score', version=1, key='B1', a=21, b=0)
        with sqlite3.connect(self.account) as conn:
            conn.execute("""CREATE TRIGGER fail_link BEFORE INSERT ON draft_matches
                            BEGIN SELECT RAISE(ABORT, 'broken link'); END""")
            with self.assertRaises(sqlite3.IntegrityError), conn:
                change_event(conn, 'alice', self.card['id'], request)
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM games').fetchone()[0], 0)
            conn.execute('DROP TRIGGER fail_link')
        self.score('B1', 21, 0)
        self.assertEqual(self.a.post(self.path_api, headers=self.headers, json=request).status_code, 409)
        game_id = self.card['games'][0]['game_id']
        self.assertEqual(self.a.delete(f'/api/doubles/games/{game_id}', headers=self.headers).status_code, 409)
        self.score('B1', 19, 21)
        self.assertEqual(self.card['games'][0]['game_id'], game_id)
        with patch('ios_api.record_deletion'), patch('stat_functions.recompute_players_after_delete'):
            self.change(action='clear', key='B1')
        self.assertEqual(self.card['played'], 0)
        self.score('A1')
        self.assertIsNone(self.card['games'][0]['game_id'])
        with sqlite3.connect(self.account) as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM games').fetchone()[0], 1)

    def test_web_and_app_share_one_private_card(self):
        self.start()
        self.assertEqual(self.app.test_client().get(BASE).status_code, 401)
        bob = self.register(self.b, 'bob')
        self.assertEqual(self.b.get(self.path_api, headers=bob).status_code, 404)
        directory = self.b.get(BASE, headers=bob).json
        self.assertEqual(directory['events'], [])
        self.assertEqual(directory['preset'], [])
        self.assertEqual(self.b.post(self.path_api, headers=bob, json=dict(action='score', version=1)).status_code, 404)
        self.assertEqual(self.a.post(self.web, data={'action': 'score'}).status_code, 400)
        page = BeautifulSoup(self.a.get(self.web).text, 'html.parser')
        self.assertFalse(page.select('form[data-change]'))
        add = self.web + 'add/'
        self.assertTrue(page.find('a', href=add))
        self.assertEqual(self.b.get(add, headers=bob).status_code, 404)
        entry_page = BeautifulSoup(self.a.get(add).text, 'html.parser')
        self.assertTrue(entry_page.select_one('#add-game-todays-stats-card'))
        self.assertIn('/api/todays_doubles_dashboard?division=women', str(entry_page))
        form = entry_page.select_one('#add-game-form')
        self.assertEqual(form['action'], add)
        self.assertEqual([el['value'] for el in form.select('[name=pool]')], ['', 'A', 'B'])
        self.assertEqual(len(form.select('#players option')), 8)
        first = self.card['games'][0]
        body = dict(version=1, pool='A', winner1=first['right'][1], winner2=first['right'][0],
                    loser1=first['left'][0], loser2=first['left'][1], winner_score=21, loser_score=18,
                    comments='On net one', csrf_token=form.select_one('[name=csrf_token]')['value'])
        headers = {'Accept': 'application/json'}
        wrong = self.a.post(add, data=body, headers=headers)
        self.assertEqual(wrong.status_code, 400)
        self.assertIn('pool', wrong.json['error'])
        body['pool'] = 'B'
        response = self.a.post(add, data=body, headers=headers)
        self.assertEqual(response.json['version'], 2)
        self.assertEqual(response.json['saved_game']['title'], 'Pool B · Round 1 · Net 1')
        self.assertEqual(len(response.json['remaining']), 5)
        self.assertEqual(self.a.post(add, data=body, headers=headers).status_code, 409)
        self.assertIn('Edit score', self.a.get(self.web).text)
        self.assertEqual(self.a.get(self.path_api, headers=self.headers).json['played'], 1)
        self.assertEqual(self.a.get(BASE, headers=self.headers).json['events'][0]['played'], 1)
        self.assertIn('Create scorecard', self.a.get('/tournaments/new/').text)
        repeat = self.a.get('/tournaments/new/', query_string={'repeat': self.card['id']})
        setup = BeautifulSoup(repeat.text, 'html.parser')
        self.assertEqual([n['value'] for n in setup.select('[name=players]')], BEACH_LINEUP)
        self.assertEqual(self.b.get('/tournaments/new/', headers=bob, query_string={'repeat': self.card['id']}).status_code, 404)
        self.assertNotIn('Joey Cash', self.b.get(BASE, headers=bob).text)

    def test_one_live_link_follows_the_tournament_and_can_be_revoked(self):
        self.start()
        guest = self.app.test_client()
        bob = self.register(self.b, 'bob')
        self.assertIsNone(self.a.get(self.path_api, headers=self.headers).json['share_url'])
        self.assertEqual(self.a.post(self.web, data={'action': 'share'}).status_code, 400)
        self.assertEqual(guest.post(self.path_api, json={'action': 'share'}).status_code, 401)
        self.assertEqual(self.b.post(self.path_api, json={'action': 'share'}, headers=bob).status_code, 404)
        self.app.config['SITE_BASE_URL'] = 'https://stats.example/'
        page = BeautifulSoup(self.a.get(self.web).text, 'html.parser')
        csrf = page.select_one('[data-link] [name=csrf_token]')['value']
        fragment = self.a.post(self.web, data=dict(csrf_token=csrf, action='share'),
                               headers={'X-Scorecard': '1'})
        url = BeautifulSoup(fragment.text, 'html.parser').select_one('#tour-url')['value']
        self.assertTrue(url.startswith('https://stats.example/tournament/live/'))
        path = urlsplit(url).path
        self.assertNotIn(self.card['id'], path)
        self.assertNotIn('alice', path)
        self.change(action='share')
        self.assertEqual(self.card['share_url'], url)
        self.assertEqual(self.card['version'], 1)
        self.assertEqual(guest.post(path, json=dict(action='score')).status_code, 405)
        self.assertEqual(guest.get('/tournament/live/' + self.card['id']).status_code, 404)
        self.assertEqual(self.b.get(path, headers=bob).status_code, 200)
        self.assertEqual(self.b.post(self.path_api, json={'action': 'unshare'}, headers=bob).status_code, 404)
        initial = guest.get(path)
        self.assertEqual(initial.status_code, 200)
        self.assertIn('no-store', initial.headers['Cache-Control'])
        self.assertIn('noindex', initial.headers['X-Robots-Tag'])
        self.assertEqual(initial.headers['Referrer-Policy'], 'no-referrer')
        self.assertIn('Winter &lt;Tour&gt;', initial.text)
        self.assertIn('The Oasis', initial.text)
        self.assertIn('tournament-public.js', initial.text)
        self.assertEqual(guest.get(path + '?since=1').status_code, 204)
        self.score('B1', 21, 7)
        changed = guest.get(path + '?since=1')
        self.assertEqual(changed.status_code, 200)
        self.assertIn('1/10 games', changed.text)
        self.assertIn('<b>7</b>', changed.text)
        self.score('B1', 21, 9)
        self.assertIn('<b>9</b>', guest.get(path + '?since=2').text)
        with patch('ios_api.record_deletion'), patch('stat_functions.recompute_players_after_delete'):
            self.change(action='clear', key='B1')
        self.assertIn('0/10 games', guest.get(path).text)
        self.pools()
        self.assertIn('Picking next', guest.get(path).text)
        self.draft()
        self.assertEqual(self.card['stage'], 'Semis')
        for response in (guest.get(path), self.a.get(self.web)):
            semis = BeautifulSoup(response.text, 'html.parser')
            self.assertIn('Teams 1 vs 4', semis.text)
            self.assertIn('Semis', semis.select_one('#playoffs').text)
            self.assertEqual(semis.select_one('main h2[id]')['id'], 'playoffs')
            self.assertEqual(len(semis.select('.tour-bracket .tour-duel')), 2)
        self.score('semi1')
        self.score('semi2')
        self.assertEqual(self.card['stage'], 'Finals')
        self.assertIn('Championship', guest.get(path).text)
        self.score('title')
        self.assertEqual(self.card['stage'], 'Bronze Medal Match')
        self.score('third')
        self.assertEqual(self.card['share_url'], url)
        final = guest.get(path).text
        public = BeautifulSoup(final, 'html.parser')
        self.assertIn('10/10 games', public.text)
        self.assertIn(' & '.join(self.card['champions']), public.select_one('.tour-banner').text)
        self.assertEqual(len(public.select('.tour-places .tour-line')), 4)
        for view in (public, BeautifulSoup(self.a.get(self.web).text, 'html.parser')):
            self.assertEqual(view.select_one('main h2[id]')['id'], 'playoffs')
            self.assertIn('tour-title', view.select_one('.tour-duel')['class'])
            self.assertEqual(len(view.select('.tour-duel .victory')), 4)
            self.assertEqual(view.select_one('.tour-title .victory strong').text, ' & '.join(self.card['champions']))
            self.assertIn('Finals', view.select_one('#playoffs').text)
            self.assertIn('Bronze Medal Match', view.select_one('.tour-third').text)
            self.assertNotRegex(view.text, r'Round [45]\b')
        self.assertEqual(len(public.select('table')), 5)
        self.assertFalse(public.select('form, input, textarea, select, button, [data-pairing]'))
        for private in ('alice', self.card['id'], 'Keep this comment', 'buy-in', '$160', 'csrf_token',
                        'Create AI recap', 'Edit score', 'game_id'):
            self.assertNotIn(private, final)
        version = self.card['version']
        self.change(action='unshare')
        self.assertIsNone(self.card['share_url'])
        self.assertEqual(self.card['version'], version)
        self.assertEqual(guest.get(path + '?since=' + str(version)).status_code, 404)
        self.change(action='share')
        self.assertNotEqual(self.card['share_url'], url)
        self.assertEqual(guest.get(path).status_code, 404)
        self.assertEqual(guest.get(self.card['share_url']).status_code, 200)
        self.assertEqual(self.a.delete('/api/account', headers=self.headers).status_code, 200)
        self.assertEqual(guest.get(self.card['share_url']).status_code, 404)
        with sqlite3.connect(self.path) as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM tournament_shares').fetchone()[0], 0)

    def test_live_shared_database_uses_owner_not_viewer_and_respects_visibility(self):
        kyle = {'Authorization': 'Bearer shared-token'}
        created = self.b.post(BASE, headers=kyle, json=dict(self.data, name='Shared beach')).json
        api = BASE + '/' + created['id']
        path = self.b.post(api, headers=kyle, json={'action': 'share'}).json['share_url']
        self.start()
        self.assertIn('Shared beach', self.a.get(path, headers=self.headers).text)
        self.assertNotIn('Winter', self.a.get(path, headers=self.headers).text)
        with patch('tournament_sharing.restricted_authors', return_value={'kyle'}):
            self.assertEqual(self.a.get(path, headers=self.headers).status_code, 404)
        with sqlite3.connect(self.path) as conn:
            conn.execute("UPDATE site_users SET active=0 WHERE username='Kyle'")
        self.assertEqual(self.app.test_client().get(path + '?since=1').status_code, 404)

    def test_one_at_a_time_sorts_out_of_order_without_duplicate_games(self):
        self.start()
        def entry(game):
            return dict(action='add', winner1=game['right'][1].upper(), winner2=game['right'][0],
                        loser1=game['left'][1], loser2=game['left'][0], winner_score=23, loser_score=21,
                        comments=game['key'], location='Ignore this', division='open', game_date='1990-01-01')

        first = entry(self.card['games'][-1])
        self.change(400, **dict(first, winner_score=18))
        self.change(400, **dict(first, loser1=self.card['games'][0]['left'][0]))
        for game in reversed(self.card['games']):
            self.change(**entry(game))
            saved = next(g for g in self.card['games'] if g['game_id'] == self.card['added_game_id'])
            self.assertEqual(saved['key'], game['key'])
            self.assertEqual((saved['a'], saved['b']), (21, 23))
            self.change(400, **entry(game))
        self.assertTrue(self.card['ready'])
        self.assertIn('#draft', self.a.get(self.web + 'add/').location)
        self.draft()
        self.assertNotIn('name="pool"', self.a.get(self.web + 'add/').text)
        for start in (6, 8):
            for game in reversed(self.card['games'][start:]):
                self.change(**entry(game))
        self.assertTrue(self.card['complete'])
        self.assertIn('#totals', self.a.get(self.web + 'add/').location)
        self.assertEqual(len(self.card['places']), 4)
        self.assertTrue(all(p['wins'] + p['losses'] == 5 for p in self.card['overall']))
        with sqlite3.connect(self.account) as conn:
            rows = conn.execute('SELECT location, division, date(game_date), comments FROM games').fetchall()
            self.assertEqual(len(rows), 10)
            self.assertEqual({r[:3] for r in rows}, {(game_location('The Oasis'), 'women', self.data['day'])})
            self.assertEqual({r[3] for r in rows}, {g['key'] for g in self.card['games']})

    def test_playoff_receipts_and_schedule_use_match_names(self):
        self.start()
        for stage in ('Semis', 'Finals', 'Bronze Medal Match'):
            self.assertIn(stage, self.card['schedule'])
        self.assertNotRegex(self.card['schedule'], r'Round [45]\b')
        self.pools()
        self.draft()
        add = self.web + 'add/'
        page = BeautifulSoup(self.a.get(add).text, 'html.parser')
        csrf = page.select_one('[name=csrf_token]')['value']
        for key, label in [('semi1', 'Semis'), ('semi2', 'Semis'),
                           ('third', 'Bronze Medal Match'), ('title', 'Finals')]:
            game = next(g for g in self.card['games'] if g['key'] == key)
            body = dict(csrf_token=csrf, version=self.card['version'], winner1=game['left'][0],
                        winner2=game['left'][1], loser1=game['right'][0], loser2=game['right'][1],
                        winner_score=21, loser_score=17)
            receipt = self.a.post(add, data=body, headers={'Accept': 'application/json'}).json
            title = receipt['saved_game']['title']
            self.assertTrue(title.startswith(label + ' · '), title)
            self.assertNotIn('Round', title)
            self.card = self.a.get(self.path_api, headers=self.headers).json
            self.assertIn(title, self.card['schedule'])
            if key == 'third':
                self.assertEqual(self.card['stage'], 'Finals')
        self.assertIn('Round 3', self.card['schedule'])
        self.assertNotRegex(self.card['schedule'], r'Round [45]\b')

    def test_every_round_flows_into_daily_card_in_the_right_division(self):
        def dashboard(division='women', day=self.data['day']):
            with patch('stat_functions.stats_today', return_value=date.fromisoformat(day)):
                return self.a.get('/api/todays_doubles_dashboard?division=' + division, headers=self.headers).json

        self.start()
        for index, key in enumerate(['B1', 'A1', 'B2', 'A2', 'B3', 'A3', 'semi1', 'semi2', 'third', 'title'], 1):
            if key == 'semi1':
                self.draft()
            self.score(key)
            data = dashboard()
            self.assertEqual(len(data['games']), index)
            self.assertEqual(sum(row[1] + row[2] for row in data['stats']), index * 4)
        self.assertEqual(len(data['stats']), 8)
        self.assertTrue(all(row[1] + row[2] == 5 for row in data['stats']))
        self.assertFalse(dashboard('open')['games'])
        self.assertFalse(dashboard(day='2026-12-30')['games'])
        self.score('title', 21, 19)
        self.assertEqual(len(dashboard()['games']), 10)
        with patch('ios_api.record_deletion'), patch('stat_functions.recompute_players_after_delete'):
            self.change(action='clear', key='title')
        self.assertEqual(len(dashboard()['games']), 9)

    def test_searchable_locations_include_all_history_and_catalog_on_web_and_iphone(self):
        saved = [f'Saved court {i}' for i in range(35)]
        self.service._game_location_form_context = lambda: dict(
            locations=saved + ['BAYHEAD', 'Bayhead Action Park', '', 'saved COURT 2'])
        with sqlite3.connect(self.account) as conn:
            conn.execute('CREATE TABLE IF NOT EXISTS tournaments (location TEXT)')
            conn.execute("INSERT INTO tournaments (location) VALUES ('Old club')")
        self.data['location'] = "Club & Pier"
        self.start()
        locations = self.a.get(BASE, headers=self.headers).json['locations']
        expected = [game_location(v['place']) for v in CATALOG['venues']] + saved + ['Old club', 'Club & Pier']
        self.assertEqual(locations, sorted(expected, key=str.casefold))
        for query in ({}, {'repeat': self.card['id']}):
            page = BeautifulSoup(self.a.get('/tournaments/new/', query_string=query).text, 'html.parser')
            self.assertEqual(json.loads(page.select_one('#location-wrap')['data-locations']), locations)
            self.assertEqual(page.select_one('[name=location]')['value'], 'Club & Pier' if query else '')
        bob = self.register(self.b, 'bob')
        theirs = self.b.get(BASE, headers=bob).json['locations']
        self.assertNotIn('Old club', theirs)
        self.assertNotIn('Club & Pier', theirs)

    def test_private_balance_and_names(self):
        for invalid in (dict(players=['One']*8), dict(players=BEACH_LINEUP[:7] + ['  brad  bozeman ']),
                        dict(players=['?']+BEACH_LINEUP[1:]), dict(buy_in=-1), dict(day='2026-02-31')):
            r = self.a.post(BASE, headers=self.headers, json=dict(self.data, **invalid))
            self.assertEqual(r.status_code, 400)
        event = new_event(dict(self.data, balanced=True, players=list('12345678')), 'alice', [])
        self.assertEqual(sum(map(int, event['players'][:4])), 18)
        self.assertNotIn('balanced', event)
        self.finish()
        with sqlite3.connect(self.account) as conn:
            for field in ['winner1', 'winner2', 'loser1', 'loser2']:
                conn.execute(f"UPDATE games SET {field}='New Name' WHERE {field}='Joey Cash'")
            rename_player(conn, 'Joey Cash', 'New Name')
            self.assertIn('New Name', [r['name'] for r in read_card(conn, 'alice', self.card['id'])['overall']])

    def test_recap_only_uses_the_exact_event_and_awards_the_final(self):
        self.finish()
        ids = [g['game_id'] for g in self.card['games']]
        with sqlite3.connect(self.account) as conn:
            conn.execute("INSERT INTO games (id, game_date, winner1) VALUES (111, '2026-12-29', 'Unrelated')")
            self.assertIsNone(recap_card(conn, 'alice', ids[:-1] + [111]))
            self.assertIsNone(recap_card(conn, 'bob', ids))
        page = BeautifulSoup(self.a.get(self.web).text, 'html.parser')
        self.assertEqual([int(el['value']) for el in page.select('[name=game_ids]')], ids)
        with ai_account_context(self.app, self.path, 'alice'), \
             patch('email_content.require_ai_api_key', return_value='test'), \
             patch('email_content.generate_ai_text', return_value='HEADLINE: The picks\nSUMMARY:\nA close finish.'), \
             patch('email_content._phrases_by_player_name', return_value={}), \
             patch('email_content._try_generate_email_hero_image', return_value=(None, None, None, '', {})) as picture:
            payload = build_doubles_email_payload(ids)
            self.assertEqual([game[0] for game in payload['games']], ids)
            self.assertEqual(_recap_winner_names(picture.call_args.kwargs['player_stats'], 'doubles'), self.card['champions'])
            for label in ['Pool B', 'Pool A', 'Partner draft', 'Semis', 'Finals', 'Bronze Medal Match', 'Champions']:
                self.assertIn(label, payload['context'])
            self.assertIn('Keep this comment', payload['context'])
            self.assertNotIn('Joey Cash', payload['ai_prompt'])
            self.assertNotIn('Unrelated', payload['context'])
            published = BeautifulSoup(recap_html_for_page(payload['html_body'], payload['subject']), 'html.parser')
            self.assertEqual(len(published.select('#tournament-results')), 1)
            self.assertTrue(published.select_one('[href="#tournament-results"]'))
            self.assertIn('Winter <Tour>', published.select_one('#tournament-results').text)
            self.assertIn('Bronze Medal Match', published.select_one('#tournament-results').text)
            self.assertNotIn('draft_order', payload['html_body'])
            self.assertEqual(len(published.select('.games-table tbody tr')), 10)
            self.assertIn('Pool A', published.select_one('.games-table').text)
            for label in ['Semis', 'Finals', 'Bronze Medal Match']:
                self.assertIn(label, published.select_one('.games-table').text)
            for content in (published.text, payload['context']):
                self.assertNotRegex(content, r'\bR(?:ound )?[45]\b')
