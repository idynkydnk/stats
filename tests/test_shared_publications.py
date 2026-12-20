"""Exercise native shared reads without production storage or external requests."""
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from flask import Flask

import content_safety
import ios_api


class SharedPublicationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        app = Flask(__name__)
        app.config.update(TESTING=True, SECRET_KEY='test')
        service = SimpleNamespace(_stats_db_path=lambda: str(Path(temp.name) / 'site.db'))
        content_safety.register_content_safety(app, service)
        with patch('ios_api._ensure_deleted_table'):
            ios_api.register_ios_api(app)
        self.client = app.test_client()
        self.row = dict(username='alice', share_id='abc', scene_prompt='secret', custom_prompt='secret',
                        solo_images=['secret'], game_ids_json='secret', image_details='secret')

    def test_native_recap_uses_public_text_results_and_player_links(self):
        self.row.update(subject='Final point', hero_image_url='https://example.org/hero.png',
                        html_body="""<div class="summary-text">First<br>Second</div>
                            <table class="stats-table"><thead><tr><th>#</th><th>Player</th></tr></thead>
                            <tbody><tr><td>1</td><td><a href="/player/2026/Jos%C3%A9/">José</a></td></tr></tbody></table>
                            <table class="games-table"><tbody><tr><td>10 AM</td><td>A</td><td>21</td></tr></tbody></table>""")
        with patch('content_safety._load_content', return_value=self.row):
            response = self.client.get('/api/shared/recap/abc')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json['body'], 'First\nSecond')
        self.assertEqual(response.json['tables'][0]['rows'][0],
                         dict(cells=['1', 'José'], player_url='/player/2026/Jos%C3%A9/'))
        self.assertEqual(response.json['tables'][1]['rows'][0]['cells'], ['10 AM', 'A', '21'])
        self.assertNotIn(b'secret', response.data)
        self.assertIn('no-store', response.headers['Cache-Control'])

    def test_native_flyer_and_visibility_controls(self):
        self.row.update(title='Finals', flyer_image_url='https://example.org/flyer.jpg',
                        location='Park', event_time='10 AM')
        with patch('content_safety._load_content', return_value=self.row):
            response = self.client.get('/api/shared/flyer/abc')
            self.assertEqual(response.json['body'], '10 AM\nPark')
            self.assertEqual(response.json['image_url'], self.row['flyer_image_url'])
            self.assertNotIn(b'secret', response.data)
            with patch('content_safety.visibility_state', return_value=dict(hidden=set(), blocked={'alice'}, suspended=set())):
                for kind in ('flyer', 'recap'):
                    denied = self.client.get('/api/shared/' + kind + '/abc')
                    self.assertEqual(denied.status_code, 404)
                    self.assertNotIn(b'Park', denied.data)
        self.assertEqual(self.client.get('/api/shared/admin/abc').status_code, 400)
        self.assertEqual(self.client.post('/api/shared/flyer/abc').status_code, 405)
