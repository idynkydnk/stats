"""Authenticated pet creation, worker storage and downstream picture requests."""
import base64
import json
from functools import wraps
from io import BytesIO
import sqlite3
import unittest
from unittest.mock import patch

from flask import Flask, jsonify, session
from PIL import Image

import ai_auto_send_jobs as jobs
import content_safety
import email_content
from pet_characters import add_pet_references, mentioned_pets, register_pet_characters, run_pet_job
from private_accounts import ai_account_context, private_database
from tests import test_private_accounts as fixtures


def picture(color):
    data = BytesIO()
    Image.new('RGB', (60, 80), color).save(data, 'PNG')
    return data.getvalue()


class PetCharacterTests(unittest.TestCase):
    register = fixtures.PrivateAccountTests.register

    def setUp(self):
        fixtures.PrivateAccountTests.setUp(self)
        with sqlite3.connect(self.path) as conn:
            for column in ('photo_path', 'ai_image_path', 'face_photo_focus'):
                conn.execute(f'ALTER TABLE players ADD COLUMN {column} TEXT')

        def authenticated(view):
            @wraps(view)
            def check(*args, **kwargs):
                if not session.get('logged_in'):
                    return jsonify(error='Sign in'), 401
                return view(*args, **kwargs)
            return check

        self.service.api_login_required = authenticated
        jobs.init_ai_auto_send_jobs_db()
        register_pet_characters(self.app, self.service)
        content_safety.register_content_safety(self.app, self.service)
        self.alice = self.register(self.a, 'alice')
        self.bob = self.register(self.b, 'bob')
        self.worker = self.enterContext(patch.object(jobs, 'daemon_is_alive', return_value=False))
        self.enterContext(patch.object(email_content, 'require_ai_api_key', return_value='test'))
        self.enterContext(patch.object(email_content, 'active_ai_provider', return_value='openai'))
        self.provider = self.enterContext(patch.object(email_content, '_generate_image_bytes_openai',
                                                        return_value=(picture('blue'), 'image/png')))

    def create(self, name='Milo', **fields):
        return self.a.post('/api/pets', headers=self.alice, data={
            'name': name, 'photo': (BytesIO(picture('red')), 'milo.png'), **fields})

    def roster(self, username, *names):
        with ai_account_context(self.app, self.path, username), sqlite3.connect(private_database()) as conn:
            conn.executemany('INSERT INTO players (id, full_name) VALUES (?, ?)', enumerate(names, 1))

    def test_upgrade_keeps_existing_pet_available_for_linking_without_regeneration(self):
        self.roster('alice', 'Alex')
        pet, = self.create().json['pets']
        path = '/api/pets/' + pet['id']
        original = self.a.get(path + '/picture', headers=self.alice).data
        # Reproduce an installation with a saved character from before player links.
        with sqlite3.connect(self.path) as conn:
            conn.execute('ALTER TABLE pet_characters DROP COLUMN player_id')
        register_pet_characters(Flask(__name__), self.service)
        self.assertEqual(self.a.get('/api/pets', headers=self.alice).json['pets'], [pet])
        reply = self.a.put(path + '/player', headers=self.alice, json={'player_name': 'Alex'})
        self.assertEqual(reply.json['pets'], [dict(pet, player_name='Alex')])
        # Starting another web worker must leave the new link intact.
        register_pet_characters(Flask(__name__), self.service)
        self.assertEqual(self.a.get('/api/pets', headers=self.alice).json, reply.json)
        self.assertEqual(self.a.get(path + '/picture', headers=self.alice).data, original)
        self.provider.assert_called_once()

    def test_existing_pet_can_follow_a_player_through_rename_and_be_unlinked(self):
        self.roster('alice', 'Alex Jones', 'Taylor')
        self.roster('bob', 'Alex Jones')
        pet, = self.create().json['pets']
        self.assertIsNone(pet['player_name'])
        route = '/api/pets/' + pet['id'] + '/player'
        self.assertEqual(self.b.put(route, headers=self.bob, json={'player_name': 'Alex Jones'}).status_code, 404)
        self.assertEqual(self.a.put(route, headers=self.alice, json={}).status_code, 400)
        self.assertEqual(self.create('Rex', player_name='Shared player').status_code, 404)
        def link(name):
            response = self.a.put(route, headers=self.alice, json={'player_name': name})
            self.assertEqual(response.status_code, 200)
            return response.json['pets'][0]['player_name']
        self.assertEqual(link('alex jones'), 'Alex Jones')
        with ai_account_context(self.app, self.path, 'alice'), sqlite3.connect(private_database()) as conn:
            conn.execute("UPDATE players SET full_name='Alex Smith' WHERE id=1")
        self.assertEqual(self.a.get('/api/pets', headers=self.alice).json['pets'][0]['player_name'], 'Alex Smith')
        self.assertEqual(link('Taylor'), 'Taylor')
        self.assertIsNone(link(None))
        with ai_account_context(self.app, self.path, 'alice'):
            self.assertEqual(add_pet_references([], '', players={'taylor': ('Taylor', 1)}), [])
            self.assertEqual(len(mentioned_pets('Milo')), 1)
        self.provider.assert_called_once()

    def test_only_ready_pets_of_the_creator_are_automatic(self):
        self.roster('alice', 'Alex')
        self.roster('bob', 'Alex')
        self.worker.return_value = True
        pet, = self.create(player_name='Alex').json['pets']
        self.assertEqual(pet['player_name'], 'Alex')
        def references(username):
            with ai_account_context(self.app, self.path, username):
                return add_pet_references([], '', players={'alex': ('Alex', 1)})
        self.assertFalse(references('alice'))
        job = jobs.claim_next_pending_job()
        run_pet_job(self.app, job['username'], pet['id'], job['id'])
        self.assertTrue(references('alice'))
        self.assertFalse(references('bob'))
        self.assertFalse(references('Kyle'))
        self.a.delete('/api/pets/' + pet['id'], headers=self.alice)
        self.assertFalse(references('alice'))

    def test_automatic_pets_use_actual_player_images_and_do_not_duplicate_manual_requests(self):
        self.roster('alice', 'Alex Jones', 'Jo Green', 'Sam')
        for name, player in [('Milo', 'Alex Jones'), ('Rex', 'Jo Green'), ('Kit', 'Jo Green'), ('Spot', 'Sam')]:
            self.assertEqual(self.create(name, player_name=player).status_code, 200)
        labels = {'Alex Jones': 'Ace', 'Jo Green': 'Jo', 'Sam': 'Sam'}
        reference = {'parts': [{'mime': 'image/png', 'data_b64': base64.b64encode(picture('green')).decode()}]}
        with (
            ai_account_context(self.app, self.path, 'alice'),
            patch.object(email_content, 'filter_illustratable_players', return_value=list(labels)),
            patch('player_functions.player_display_names_map', return_value=labels),
            patch('player_functions.player_display_name', side_effect=labels.get),
            patch('player_functions.get_player_ai_image_traits', return_value=[]),
            patch('player_functions.collect_illustration_reference_images',
                  side_effect=lambda name, **kwargs: dict(reference, kind='ai_portrait') if name == 'Alex Jones' else None),
            patch('player_functions.collect_player_reference_images',
                  side_effect=lambda names, **kwargs: [reference] if names == ['Jo Green'] else []),
            patch('recap_visuals.extract_visual_checklist', return_value=[]),
            patch('email_content.generate_ai_text', return_value=json.dumps({'players': [
                dict(image=i, matches=True, evidence='matches') for i in range(1, 6)]})) as review,
            patch('email_content._save_email_image', return_value=('url', 'path')),
        ):
            for kwargs in ({}, {'custom_scene_prompt': 'Milo by the net.'}, {'visual_source': 'Milo!'}):
                with self.subTest(kwargs=kwargs):
                    meta = {}
                    result = email_content.generate_email_hero_image(
                        'test', 'vollis', [], list(labels), illustration_meta=meta, **kwargs)
                    refs = [r for r in self.provider.call_args.kwargs['reference_parts'] if 'inline_data' in r]
                    self.assertEqual([r['image_name'] for r in refs[:2]], ['Ace', 'Jo'])
                    self.assertEqual([r['image_index'] for r in refs], list(range(1, 6)))
                    self.assertEqual({r['image_name']: r['player_image_index'] for r in refs[2:]},
                                     {'Milo': 1, 'Rex': 2, 'Kit': 2})
                    self.assertEqual(meta['illustrated_players'], ['Alex Jones', 'Jo Green'])
                    prompt = self.provider.call_args.args[0]
                    self.assertIn('beside Ace (Image 1)', prompt)
                    self.assertIn('beside Jo (Image 2)', prompt)
                    self.assertNotIn('Alex Jones', prompt)
                    self.assertNotIn('Spot', prompt)
                    self.assertIn('Pet image numbers', review.call_args.args[0])
                    if not kwargs:
                        self.assertNotIn('Milo', result[-1])

    def test_photo_becomes_private_character_without_adding_player(self):
        response = self.create()
        self.assertEqual(response.status_code, 200)
        pet, = response.json['pets']
        self.assertTrue(pet['ready'])
        self.assertEqual(pet['status'], 'completed')
        self.assertIn('Milo', self.provider.call_args.args[0])
        source = self.provider.call_args.kwargs['reference_parts'][1]['inline_data']['data']
        self.assertGreater(Image.open(BytesIO(base64.b64decode(source))).getpixel((0, 0))[0], 240)
        path = '/api/pets/' + pet['id']
        result = self.a.get(path + '/picture', headers=self.alice)
        self.assertIn('no-store', result.headers['Cache-Control'])
        self.assertGreater(Image.open(BytesIO(result.data)).getpixel((0, 0))[2], 240)
        self.assertEqual(self.a.post('/api/ai/roster', headers=self.alice).json['players'], [])
        self.assertEqual(self.app.test_client().get('/api/pets').status_code, 401)
        self.assertEqual(self.b.get('/api/pets', headers=self.bob).json['pets'], [])
        self.assertEqual(self.b.get(path + '/picture', headers=self.bob).status_code, 404)
        self.assertEqual(self.b.post(path + '/generate', headers=self.bob).status_code, 404)
        self.assertEqual(self.b.delete(path, headers=self.bob).status_code, 404)
        with ai_account_context(self.app, self.path, 'bob'):
            self.assertEqual(mentioned_pets('Milo'), [])
        self.assertEqual(self.a.delete(path, headers=self.alice).status_code, 200)
        self.assertEqual(self.a.get(path + '/picture', headers=self.alice).status_code, 404)

    def test_validates_names_photos_duplicates_and_consent(self):
        self.assertEqual(self.create('   ').status_code, 400)
        self.assertEqual(self.a.post('/api/pets', headers=self.alice, data={'name': 'Milo'}).status_code, 400)
        self.assertEqual(self.a.post('/api/pets', headers=self.alice, data={
            'name': 'Milo', 'photo': (BytesIO(b'bad'), 'pet.png')}).status_code, 400)
        self.create()
        self.assertEqual(self.create(' MILO  ').status_code, 409)
        self.a.put('/api/privacy/ai-consent', headers=self.alice,
                   json={'granted': False, 'version': content_safety.CONSENT_VERSION})
        self.assertEqual(self.create('Rex').status_code, 403)
        self.provider.assert_called_once()

    def test_background_job_and_failed_remake_keep_working_picture(self):
        self.worker.return_value = True
        pet, = self.create().json['pets']
        self.assertFalse(pet['ready'])
        self.assertEqual(pet['status'], 'pending')
        job = jobs.claim_next_pending_job()
        self.assertEqual(job['job_type'], 'pet_ai_image')
        self.assertEqual(job['payload'], {'pet_id': pet['id']})
        run_pet_job(self.app, job['username'], pet['id'], job['id'])
        with ai_account_context(self.app, self.path, 'alice'):
            self.assertEqual(len(mentioned_pets('Milo')), 1)
        path = '/api/pets/' + pet['id'] + '/generate'
        self.assertEqual(self.a.post(path, headers=self.alice).status_code, 200)
        self.assertEqual(self.a.post(path, headers=self.alice).status_code, 409)
        job = jobs.claim_next_pending_job()
        self.a.put('/api/privacy/ai-consent', headers=self.alice,
                   json={'granted': False, 'version': content_safety.CONSENT_VERSION})
        with self.assertLogs(self.app.logger, 'ERROR'):
            run_pet_job(self.app, 'alice', pet['id'], job['id'])
        pet, = self.a.get('/api/pets', headers=self.alice).json['pets']
        self.assertTrue(pet['ready'])
        self.assertEqual(pet['status'], 'failed')
        self.provider.assert_called_once()

    def test_recap_flyer_and_remake_use_only_mentioned_companions(self):
        self.create('Milo')
        self.create('Milo Jr')
        self.create('Rex')
        with (
            ai_account_context(self.app, self.path, 'alice'),
            patch.object(email_content, 'filter_illustratable_players', return_value=['Alex']),
            patch('player_functions.player_display_names_map', return_value={'Alex': 'Alex'}),
            patch('player_functions.get_player_nickname', return_value=''),
            patch('player_functions.collect_player_ai_image_traits', return_value=[]),
            patch('player_functions.get_player_ai_image_path', return_value='saved.png'),
            patch('player_functions.collect_illustration_reference_images', return_value={
                'kind': 'ai_portrait', 'parts': [{'mime': 'image/png',
                    'data_b64': base64.b64encode(picture('green')).decode()}]}),
            patch('email_content._build_labeled_identity_sheet', return_value=(None, [])),
            patch('recap_visuals.extract_visual_checklist', return_value=[]),
            patch('email_content.generate_ai_text', return_value=(
                '{"players": [{"image": 1, "matches": true, "evidence": "Alex"},'
                '{"image": 2, "matches": true, "evidence": "Milo"}]}')),
            patch('email_content._save_email_image', return_value=('url', 'path')),
        ):
            self.assertEqual(mentioned_pets('Milos and T-Rexes'), [])
            self.assertEqual([name for name, _ in mentioned_pets("MILO JR, Rex’s friend. rex!")],
                             ['Milo Jr', 'Rex'])
            for generate in (
                lambda: email_content.generate_flyer_image('test', ['Alex'], 'vollis', image_details='milo!'),
                lambda: email_content.generate_email_hero_image('test', 'vollis', [], ['Alex'],
                                                               visual_source='Milo by the net'),
                lambda: email_content.generate_email_hero_image('test', 'vollis', [], ['Alex'],
                                                               custom_scene_prompt='Milo', image_details='Rex'),
            ):
                result = generate()
                self.assertIn('milo', result[-1].lower())
                refs = self.provider.call_args.kwargs['reference_parts']
                self.assertEqual([r['image_name'] for r in refs if 'inline_data' in r], ['Alex', 'Milo'])
                self.assertIn('Image 2 is the pet "Milo"', self.provider.call_args.args[0])
                self.assertEqual(refs[-1]['reference_kind'], 'pet_character')
            email_content.generate_flyer_image('test', ['Alex'], 'vollis', image_details='No pets requested')
            self.assertFalse(any(r.get('reference_kind') == 'pet_character'
                                 for r in self.provider.call_args.kwargs['reference_parts']))

    def test_account_deletion_removes_source_and_character(self):
        self.create()
        self.assertEqual(self.a.delete('/api/account', headers=self.alice).status_code, 200)
        with sqlite3.connect(self.path) as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM pet_characters').fetchone()[0], 0)
