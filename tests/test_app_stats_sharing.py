import unittest
from flask import jsonify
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
