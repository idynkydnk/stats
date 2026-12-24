from pathlib import Path
from struct import unpack
import unittest

from bs4 import BeautifulSoup
from flask import jsonify, render_template
from jinja2 import FileSystemLoader

from private_accounts import connect_data
from tests import test_private_accounts as fixtures


class AppStatsSharingTests(unittest.TestCase):
    setUp = fixtures.PrivateAccountTests.setUp
    register = fixtures.PrivateAccountTests.register

    def test_apple_association_is_public_even_with_stale_credentials(self):
        from universal_links import register_universal_links
        register_universal_links(self.app)
        for headers in ({'Authorization': 'Bearer expired'}, {'X-Stats-Preview': '1'}):
            response = self.a.get('/.well-known/apple-app-site-association', headers=headers)
            self.assertEqual(response.status_code, 200)
            self.assertIn('applinks', response.json)

    def test_signed_in_reader_opens_shared_view_without_changing_its_own(self):
        self.add_stats_route()
        sender = self.register(self.a, 'alice')
        reader = self.register(self.b, 'bob')
        self.a.post('/api/games', headers=sender, json={'name': 'Alice game'})
        self.b.post('/api/games', headers=reader, json={'name': 'Bob game'})
        view = self.a.get('/api/account/stats-share?owned=1', headers=sender).json['view']
        response = self.b.get('/stats/2026/?view=' + view, headers=reader)
        self.assertEqual(response.json, ['Alice game'])
        own = self.b.get('/api/account/stats-share?owned=1', headers=reader).json['view']
        self.assertEqual(self.b.get('/stats/2026/?view=' + own, headers=reader).json, ['Bob game'])

    def test_native_player_and_followup_requests_use_only_shared_selection(self):
        from flask import request

        @self.app.get('/api/doubles/players/<name>')
        def api_doubles_player(name):
            with connect_data(self.path) as conn:
                return jsonify(name=name, games=[row[0] for row in conn.execute('SELECT winner1 FROM games')],
                               division=request.args['division'], offset=request.args['game_offset'])

        sender = self.register(self.a, 'alice')
        reader = self.register(self.b, 'bob')
        self.a.post('/api/games', headers=sender, json={'name': 'Alice game'})
        self.b.post('/api/games', headers=reader, json={'name': 'Bob game'})
        view = self.a.get('/api/account/stats-share?owned=1', headers=sender).json['view']
        preview = {'X-Stats-Account-Required': '1', 'X-Stats-Preview': '1'}
        for client, headers in ((self.b, reader), (self.app.test_client(), preview)):
            for name, offset in (('Ann', '0'), ('Ann', '30'), ('Lee', '0')):
                query = dict(view=view, division='women', game_offset=offset)
                response = client.get('/api/doubles/players/' + name, headers=headers, query_string=query)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json, dict(name=name, games=['Alice game'], division='women', offset=offset))
            for invalid in ('', 'invalid'):
                response = client.get('/api/doubles/players/Ann', headers=headers, query_string=dict(query, view=invalid))
                self.assertIn(response.status_code, (400, 403, 404))
        self.assertEqual(self.b.get('/api/games', headers=reader).json['rows'], [[2, 'Bob game']])

    def add_stats_route(self):
        def stats(year):
            with connect_data(self.path) as conn:
                return jsonify([row[0] for row in conn.execute('SELECT winner1 FROM games')])
        self.app.add_url_rule('/stats/<year>/', 'stats', stats)

    def test_shared_page_preview_uses_logo_unless_it_has_a_photo(self):
        root = Path(__file__).resolve().parents[1]
        self.app.config['SITE_BASE_URL'] = 'https://stats.example/'
        self.app.static_folder = str(root / 'static')
        self.app.jinja_loader = FileSystemLoader(root / 'templates')
        self.app.url_build_error_handlers.append(lambda *args: '/stub')
        self.app.jinja_env.globals.update(stats_location_url=lambda **kwargs: '/stub',
                                         doubles_division_url=lambda division: '/stub',
                                         other_navigation_groups=lambda: [])
        self.app.jinja_env.filters['standings_records'] = list

        @self.app.get('/stats/<year>/')
        def stats(year):
            return render_template('stats.html', base_template='base_guest.html', year=year,
                                   doubles_label="Men's Doubles", stats=[], rare_stats=[])

        @self.app.get('/player/<year>/')
        def player_stats(year):
            return render_template('base.html', og_image_url='https://stats.example/photo.jpg',
                                   og_image_alt='Player photo')

        page = self.a.get('/stats/2026/?division=open', follow_redirects=True)
        head = BeautifulSoup(page.data, 'html.parser').head
        image = 'https://stats.example/static/images/stats-turquoise.png'
        for key, value in {'type': 'website', 'title': "2026 Men's Doubles Stats",
                           'image': image, 'image:secure_url': image, 'image:type': 'image/png',
                           'image:width': '1024', 'image:height': '1024'}.items():
            self.assertEqual([m['content'] for m in head.select(f'meta[property="og:{key}"]')], [value])
        self.assertEqual(head.select_one('meta[name="twitter:image"]')['content'], image)
        with self.b.get('/static/images/stats-turquoise.png') as response:
            self.assertEqual(response.mimetype, 'image/png')
            self.assertEqual(unpack('>II', response.data[16:24]), (1024, 1024))

        player = self.a.get('/player/2026/', follow_redirects=True)
        head = BeautifulSoup(player.data, 'html.parser').head
        self.assertEqual([m['content'] for m in head.select('meta[property="og:image"]')],
                         ['https://stats.example/photo.jpg'])
        self.assertEqual(head.select_one('meta[property="og:image:width"]')['content'], '600')
        self.assertEqual(head.select_one('meta[property="og:type"]')['content'], 'profile')

    def test_personal_link_preserves_combined_sources_for_signed_out_recipient(self):
        self.add_stats_route()
        headers = self.register(self.a, 'alice')
        self.a.post('/api/games', headers=headers, json={'name': 'Alice tournament'})
        response = self.a.get('/api/account/stats-share', headers=headers)
        self.assertEqual(response.status_code, 200)
        shared = self.b.get('/stats/All%20years/?view=' + response.json['view'])
        self.assertEqual(set(shared.json), {'Shared player', 'Alice tournament'})
        owned = self.a.get('/api/account/stats-share?owned=1', headers=headers)
        self.assertEqual(self.b.get('/stats/All%20years/?view=' + owned.json['view']).json, ['Alice tournament'])

    def test_public_preview_and_invalid_auth(self):
        self.add_stats_route()
        response = self.a.get('/api/account/stats-share?preview=1', headers={'X-Stats-Preview': '1', 'X-Stats-Account-Required': '1'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.b.get('/stats/All%20years/?view=' + response.json['view']).json, ['Shared player'])
        response = self.a.get('/api/account/stats-share', headers={'Authorization': 'Bearer invalid'})
        self.assertEqual(response.status_code, 401)

    def test_personal_accounts_can_open_the_web_date_picker(self):
        self.app.add_url_rule('/stats-time-frame/', 'stats_time_frame', lambda: 'Choose days')
        headers = self.register(self.a, 'alice')
        response = self.a.get('/stats-time-frame/', headers=headers)
        self.assertEqual(response.status_code, 200)

    def test_unshareable_source_is_not_published(self):
        from unittest.mock import patch
        headers = self.register(self.a, 'alice')
        # A source permission can be revoked after it was selected.
        source = dict(enabled=True, account_id='missing', owner='removed-user')
        with patch('account_stats_views.sources_for_user', return_value=[source]):
            response = self.a.get('/api/account/stats-share', headers=headers)
        self.assertEqual(response.status_code, 403)
        self.assertNotIn('view', response.json)
