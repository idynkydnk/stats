"""Personal recap pictures across the roster API and background worker."""
import ast
import base64
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

from flask import jsonify, request, url_for

import email_content
import ios_api
import player_functions
from private_accounts import ai_account_context, private_database
from tests import test_private_accounts as fixtures


class RecapPictureTests(unittest.TestCase):
    register = fixtures.PrivateAccountTests.register

    def setUp(self):
        fixtures.PrivateAccountTests.setUp(self)
        with sqlite3.connect(self.path) as db:
            for column in ('email', 'date_of_birth', 'height', 'notes', 'created_at', 'updated_at',
                           'photo_path', 'full_body_photo_path', 'nickname', 'full_body_photo_paths',
                           'ai_image_traits', 'face_photo_focus', 'full_body_photo_crops', 'ai_image_path'):
                db.execute(f'ALTER TABLE players ADD COLUMN {column} TEXT')
            db.execute("""UPDATE players SET full_name='Kyle Thomson', email='private@example.test',
                nickname='KT', date_of_birth='1980-01-01', ai_image_traits='["private trait"]',
                photo_path='player_photos/kyle.jpg', face_photo_focus='30,60,2',
                ai_image_path='player_photos/ai_kyle.png'""")
            db.execute("""INSERT INTO players (full_name, photo_path, face_photo_focus, ai_image_path)
                VALUES ('Kevin Ng', 'player_photos/kevin.jpg', '20,35,3', 'player_photos/gone.png')""")

        photos = Path(self.directory.name) / 'static/player_photos'
        photos.mkdir(parents=True)
        for filename in ('kyle.jpg', 'ai_kyle.png', 'kevin.jpg', 'own.jpg', 'own.png'):
            (photos / filename).write_bytes(filename.encode())
        for p in (patch.object(player_functions, '__file__', str(photos.parents[1] / 'players.py')),
                  patch.object(player_functions, 'player_photos_dir', return_value=str(photos)),
                  patch.object(ios_api, '_S', return_value=self.service)):
            p.start()
            self.addCleanup(p.stop)

        # Load the real roster handlers without starting the live application.
        self.app.view_functions.pop('api_ai_roster')
        self.names = ['kyle thomson', 'Kevin Ng', 'No Picture']
        self.service._roster_players_for_games = lambda ids, kind: self.names
        self.service.EMAIL_SITE_BASE_URL = 'https://example.test'
        ns = dict(app=self.app, url_for=url_for, request=request, jsonify=jsonify,
                  _S=ios_api._S, _abs=ios_api._abs, api_login_required=ios_api.api_login_required,
                  _cache_busted_static_url=lambda path: '/static/' + path if path else None)
        for filename, functions in [
                ('stats.py', {'_ensure_player_record', 'build_player_list_cards',
                              'build_ai_roster_cards', 'build_ai_recap_roster_cards'}),
                ('ios_api.py', {'api_ai_roster'})]:
            tree = ast.parse(Path(filename).read_text())
            nodes = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name in functions]
            exec(compile(ast.Module(body=nodes, type_ignores=[]), filename, 'exec'), ns)
        self.service.build_ai_roster_cards = ns['build_ai_roster_cards']
        self.service.build_ai_recap_roster_cards = ns['build_ai_recap_roster_cards']
        self.headers = self.register(self.a, 'dan')

    def roster(self, **data):
        response = self.a.post('/api/ai/roster', headers=self.headers, json=data or {'game_ids': [1]})
        self.assertEqual(response.status_code, 200)
        return response.json['players']

    def references(self):
        with ai_account_context(self.app, self.path, 'dan'):
            included = email_content.filter_illustratable_players(self.names, require_picture=True)
            parts, players = email_content._reference_parts_from_uploaded_photos(
                included, prefer_saved_characters=True)
            self.assertEqual(included, players)
            return [(part['image_name'], part['reference_kind'], base64.b64decode(part['inline_data']['data']))
                    for part in parts if 'inline_data' in part]

    def test_roster_and_worker_use_only_pictures_and_crop_from_kt(self):
        kyle, kevin, missing = self.roster()
        self.assertTrue(kyle['photoUrl'].endswith('/player_photos/kyle.jpg'))
        self.assertTrue(kyle['aiImageUrl'].endswith('/player_photos/ai_kyle.png'))
        self.assertEqual(kyle['faceFocus'], dict(x=30, y=60, z=2))
        self.assertEqual((kyle['email'], kyle['nickname'], kyle['dateOfBirth'], kyle['aiImageTraits']),
                         ('', '', '', []))
        self.assertTrue(kevin['photoUrl'].endswith('/player_photos/kevin.jpg'))
        self.assertIsNone(kevin['aiImageUrl'])
        self.assertIsNone(missing['photoUrl'])
        self.assertIsNone(missing['aiImageUrl'])
        with patch.object(player_functions, 'read_cropped_player_image',
                          wraps=player_functions.read_cropped_player_image) as cropped:
            self.assertEqual(self.references(), [('kyle thomson', 'ai_portrait', b'ai_kyle.png'),
                                                  ('Kevin Ng', 'face_photo', b'kevin.jpg')])
            self.assertEqual(cropped.call_args.args[:2], ('player_photos/kevin.jpg', dict(x=20, y=35, z=3)))
        # Name-only requests are flyer rosters. No pictures were saved into Dan's account.
        for card in self.roster(players=self.names):
            self.assertIsNone(card['photoUrl'])
            self.assertIsNone(card['aiImageUrl'])

    def test_personal_face_beats_shared_character_and_personal_character_beats_shared_face(self):
        with ai_account_context(self.app, self.path, 'dan'), sqlite3.connect(private_database()) as db:
            db.execute("""INSERT INTO players (full_name, photo_path, face_photo_focus)
                          VALUES ('kyle thomson', 'player_photos/own.jpg', '55,45,1')""")
            db.execute("""INSERT INTO players (full_name, ai_image_path)
                          VALUES ('Kevin Ng', 'player_photos/own.png')""")
        kyle, kevin, _ = self.roster()
        self.assertTrue(kyle['photoUrl'].endswith('/player_photos/own.jpg'))
        self.assertIsNone(kyle['aiImageUrl'])
        self.assertEqual(kyle['faceFocus'], dict(x=55, y=45, z=1))
        self.assertIsNone(kevin['photoUrl'])
        self.assertTrue(kevin['aiImageUrl'].endswith('/player_photos/own.png'))
        self.assertEqual(self.references(), [('kyle thomson', 'face_photo', b'own.jpg'),
                                              ('Kevin Ng', 'ai_portrait', b'own.png')])

    def test_new_and_remade_pictures_can_mix_personal_and_shared_players(self):
        with ai_account_context(self.app, self.path, 'dan'), sqlite3.connect(private_database()) as db:
            db.execute("""INSERT INTO players (full_name, ai_image_path)
                          VALUES ('Kevin Ng', 'player_photos/own.png')""")
            db.execute("""INSERT INTO players (full_name, photo_path)
                          VALUES ('kyle thomson', 'player_photos/missing.jpg')""")
        kyle, kevin, _ = self.roster()
        self.assertTrue(kyle['usesKTStatsPicture'])
        self.assertFalse(kevin.get('usesKTStatsPicture'))
        for prompt in (None, 'Play at the beach'):
            with (
                self.subTest(prompt=prompt),
                ai_account_context(self.app, self.path, 'dan'),
                patch('recap_visuals.extract_visual_checklist', return_value=[]),
                patch('recap_visuals.check_and_correct_picture', return_value=(b'result', 'image/png', '')),
                patch('email_content._generate_image_bytes', return_value=(b'result', 'image/png')) as generate,
                patch('email_content._normalize_image_bytes_to_aspect', return_value=(b'result', 'image/png')),
                patch('email_content._save_email_image', return_value=('url', 'path')),
            ):
                result = email_content._try_generate_email_hero_image(
                    'test', 'doubles', [], self.names, image_mode='image', custom_scene_prompt=prompt)
                self.assertIsNone(result[2])
                self.assertEqual(result[4]['illustrated_players'], self.names[:2])
                references = generate.call_args.kwargs['reference_parts']
                self.assertEqual([base64.b64decode(ref['inline_data']['data'])
                                  for ref in references if 'inline_data' in ref], [b'ai_kyle.png', b'own.png'])

    def test_disabled_or_restricted_kt_does_not_supply_pictures(self):
        self.assertTrue(self.roster()[0]['photoUrl'])
        with patch('content_safety.restricted_authors', return_value={'kyle'}):
            self.assertIsNone(self.roster()[0]['photoUrl'])
        result = self.a.put('/api/account/stats-sources', headers=self.headers,
                            json={'owner': 'kyle', 'enabled': False})
        self.assertEqual(result.status_code, 200)
        for card in self.roster():
            self.assertIsNone(card['photoUrl'])
            self.assertIsNone(card['aiImageUrl'])
        with ai_account_context(self.app, self.path, 'dan'):
            self.assertEqual(email_content.filter_illustratable_players(self.names, require_picture=True), [])
            with self.assertRaisesRegex(ValueError, 'No selected players'):
                email_content._reference_parts_from_uploaded_photos(self.names, prefer_saved_characters=True)
