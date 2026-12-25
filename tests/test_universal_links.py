import fnmatch
import unittest
from urllib.parse import urlsplit

from flask import Flask

from universal_links import register_universal_links


class UniversalLinkTests(unittest.TestCase):
    def setUp(self):
        app = Flask(__name__)
        register_universal_links(app)
        self.client = app.test_client()
        self.response = self.client.get('/.well-known/apple-app-site-association')
        self.details, = self.response.json['applinks']['details']

    def test_public_json_without_redirect(self):
        self.assertEqual(self.response.status_code, 200)
        self.assertEqual(self.response.mimetype, 'application/json')
        self.assertNotIn('Set-Cookie', self.response.headers)
        self.assertLess(len(self.response.data), 128 * 1024)
        self.assertEqual(self.details['appIDs'], ['GN4AJ735VL.com.kt.stats'])
        self.assertEqual(self.client.get('/apple-app-site-association').json, self.response.json)
        self.assertEqual(self.client.post('/.well-known/apple-app-site-association').status_code, 405)

    def opens(self, url):
        path = urlsplit(url).path
        for rule in self.details['components']:
            if fnmatch.fnmatchcase(path, rule['/']):
                return not rule.get('exclude', False)
        return False

    def test_shareable_pages(self):
        for url in [
            '/2026-in-review/', '/2026-in-review?view=example', '/2026-in-review/mine/',
            '/2026-in-review/gainesville/', '/2026-in-review/california?view=signed',
            '/2026-in-review/the-oasis/',
            '/', '/stats', '/stats/', '/stats/2026/?division=women&view=example',
            '/stats/All%20years/2026-03-04/', '/games/All%20years/?page=2',
            '/player/2026/Alex%20T/', '/vollis_stats/2026/?format=Tennis',
            '/vollis_games/2026/', '/vollis_player/2026/Alex/', '/other_stats/',
            '/other_games/2026/Ping%20pong/', '/other_player/2026/Alex/',
            '/volleyball_stats/2026/', '/volleyball_player/2026/Alex',
            '/game_name_stats/Cards/2026/', '/single_game_stats/Chess/',
            '/player_game_stats/2026/Cards/Alex/', '/player_list/', '/tournaments/',
            '/recap/abc-123/?published=1', '/recap/abc-123', '/flyer/x_y/',
            '/ai-recaps/?page=3', '/flyers/', '/ai_summary/', '/seasons/',
            '/seasons/abc/', '/season/s/xyz/?group=doubles%3Aopen&player=Alex',
        ]:
            self.assertTrue(self.opens(url), url)

    def test_unrelated_pages_and_actions_stay_on_web(self):
        for url in [
            '/admin/', '/api/doubles/stats', '/login', '/logout', '/links', '/2026-in-review/mine/alice/',
            '/2026-in-review/florida/', '/2026-in-review/gainesville/edit/',
            '/opt_out_ai_emails?token=example', '/static/image.jpg', '/stats-time-frame/',
            '/recap/', '/recap/x/og.jpg', '/recap/x/instagram.zip', '/recap/x/remake-image/',
            '/flyer/y/download.jpg', '/season/s/z/image.png', '/seasons/new/',
            '/seasons/abc/edit/', '/seasons/abc/share/', '/ai_summary/job/43/',
            '/ai-recaps/delete', '/apple-app-site-association', '/games_admin/',
        ]:
            self.assertFalse(self.opens(url), url)
