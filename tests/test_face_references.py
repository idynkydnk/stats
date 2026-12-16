import base64
import io
import json
import runpy
import unittest
from unittest.mock import Mock, patch

from PIL import Image

import email_content as content
from player_functions import collect_illustration_reference_images
from recap_visuals import check_and_correct_picture


def picture(color):
    buf = io.BytesIO()
    Image.new('RGB', (100, 100), color).save(buf, 'PNG')
    return buf.getvalue()


def reference(raw, kind):
    return {'kind': kind, 'mime': 'image/png',
            'data_b64': base64.b64encode(raw).decode('ascii')}


class FaceReferenceTests(unittest.TestCase):
    def test_recap_reference_loader_never_reads_face_photos(self):
        character = picture('blue')
        for has_character in (True, False):
            with (
                self.subTest(character=has_character),
                patch('player_functions.collect_player_reference_images') as faces,
                patch('player_functions.get_player_ai_image_path', return_value='character.png'),
                patch('player_functions.read_player_image_file',
                      return_value=(character, 'image/png') if has_character else (None, None)),
            ):
                result = collect_illustration_reference_images('Alex', include_face_photos=False)
            faces.assert_not_called()
            self.assertEqual([ref['kind'] for ref in result['parts']],
                             ['ai_portrait'] if has_character else [])

    def test_recap_uses_face_and_signature_looks_when_character_is_unavailable(self):
        sources = [
            {'kind': 'ai_portrait', 'parts': [reference(picture('blue'), 'ai_portrait')]},
            {'kind': 'face_photo', 'parts': [reference(picture('red'), 'face_photo')]},
            {'kind': None, 'parts': []},
        ]
        with (
            patch('player_functions.collect_illustration_reference_images', side_effect=sources),
            patch('player_functions.collect_player_reference_images', side_effect=[
                [{'parts': [reference(picture('red'), 'face_photo')]}], [],
            ]) as faces,
            patch('player_functions.get_player_ai_image_traits', return_value=['green boots']) as traits,
        ):
            parts, included = content._reference_parts_from_uploaded_photos(
                ['Character', 'Face', 'Traits'], prefer_saved_characters=True,
            )
        self.assertEqual([call.args[0] for call in faces.call_args_list], [['Face'], ['Traits']])
        self.assertNotIn('Character', [call.args[0] for call in traits.call_args_list])
        self.assertEqual(included, ['Character', 'Face'])
        images = [p for p in parts if p.get('inline_data')]
        self.assertEqual([(p['image_name'], p['reference_kind']) for p in images],
                         [('Character', 'ai_portrait'), ('Face', 'face_photo')])
        self.assertIn('green boots', '\n'.join(p.get('text', '') for p in parts))
        with (
            patch('player_functions.collect_illustration_reference_images', return_value=sources[1]),
            patch('player_functions.collect_player_reference_images', return_value=[]),
            patch('player_functions.get_player_ai_image_traits', return_value=['green boots']),
            self.assertRaisesRegex(ValueError, 'AI characters or face photos'),
        ):
            content._reference_parts_from_uploaded_photos(['Face'], prefer_saved_characters=True)

    def test_six_players_reach_new_and_remade_recaps_with_exact_metadata(self):
        players = ['Ian', 'Sel', 'Aiden', 'Eddie', 'Scott', 'Tyler']
        characters = {'Sel', 'Eddie', 'Tyler'}
        roster = players + ['Missing file', 'Traits only']
        photo = picture('red')
        character = picture('blue')
        stats = [[name, 1, 0, 1.0, 1, 10 - i] for i, name in enumerate(players)]
        labels = {name: f'{name} 1-0 (+1)' for name in players}
        for custom in (None, 'Beach scene.\nSel 1-0 (+1)\nEddie 1-0 (+1)\nTyler 1-0 (+1)'):
            with (
                self.subTest(custom=custom),
                patch('player_functions.get_player_ai_image_path', side_effect=lambda name:
                      name if name in characters | {'Ian', 'Missing file'} else None),
                patch('player_functions.read_player_image_file', side_effect=lambda path:
                      (character, 'image/png') if path in characters else (None, None)),
                patch('player_functions.get_player_photo_path', side_effect=lambda name:
                      name if name in players else None),
                patch('player_functions.collect_player_reference_images', side_effect=lambda names, **kw:
                      [{'parts': [reference(photo, 'face_photo')]}] if names[0] in players else []) as faces,
                patch('player_functions.get_player_ai_image_traits', side_effect=lambda name:
                      [f'{name} signature hat'] if name != 'Scott' else []),
                patch('email_content._image_labels_for_players', return_value=labels),
                patch('email_content._recap_name_replacer', return_value=lambda text: text or ''),
                patch('recap_visuals.extract_visual_checklist', return_value=[]),
                patch('recap_visuals.check_character_likenesses', return_value={
                    'players': [{'image': i + 1, 'matches': True, 'evidence': 'Matches reference.'}
                                for i in range(6)],
                }) as review,
                patch('recap_visuals.check_visual_checklist', return_value=[
                    {'item': 1, 'present': True, 'evidence': 'Ian wears the crown.'},
                    {'item': 2, 'present': True, 'evidence': 'Other players have no new crown.'},
                ]),
                patch('email_content._generate_image_bytes', return_value=(photo, 'image/png')) as generate,
                patch('email_content._normalize_image_bytes_to_aspect', return_value=(photo, 'image/png')),
                patch('email_content._save_email_image', return_value=('url', 'path')),
            ):
                result = content._try_generate_email_hero_image(
                    'key', 'doubles', [], roster, image_mode='image', player_stats=stats,
                    custom_scene_prompt=custom, selected_players=['Tyler'],
                )
            self.assertIsNone(result[2])
            generate.assert_called_once()
            prompt = generate.call_args.args[0]
            parts = generate.call_args.kwargs['reference_parts']
            images = [part for part in parts if part.get('inline_data')]
            self.assertEqual([part['image_name'] for part in images], players)
            self.assertEqual([part['image_index'] for part in images], list(range(1, 7)))
            for part in images:
                saved = part['image_name'] in characters
                self.assertEqual(part['reference_kind'], 'ai_portrait' if saved else 'face_photo')
                self.assertEqual(base64.b64decode(part['inline_data']['data']), character if saved else photo)
            captions = '\n'.join(part.get('text', '') for part in parts)
            for name in players:
                self.assertIn(labels[name], captions)
            for name in ('Ian', 'Aiden'):
                self.assertIn(f'{name} signature hat', captions)
            for name in characters:
                self.assertNotIn(f'{name} signature hat', captions)
                self.assertNotIn([name], [call.args[0] for call in faces.call_args_list])
            self.assertIn(content.RECAP_FACE_RULE, prompt)
            self.assertIn('Winner: Ian.', prompt)
            self.assertEqual(review.call_args.args[2], parts)
            self.assertEqual(result[4]['illustrated_players'], players)
            self.assertEqual(result[4]['total_players'], 6)
            self.assertIn('(6 players)', result[4]['note'])

    def test_saved_character_does_not_replace_real_face_and_missing_sources_still_work(self):
        face, character = picture('red'), picture('blue')
        for has_face, has_character in ((True, True), (True, False), (False, True), (False, False)):
            with (
                self.subTest(face=has_face, character=has_character),
                patch('player_functions.collect_player_reference_images', return_value=[
                    {'parts': [reference(face, 'face_photo')]}
                ] if has_face else []),
                patch('player_functions.get_player_ai_image_path', return_value='character.png'),
                patch('player_functions.read_player_image_file',
                      return_value=(character, 'image/png') if has_character else (None, None)),
            ):
                result = collect_illustration_reference_images('Alex')
            expected = []
            if has_face:
                expected.append(('face_photo', face))
            if has_character:
                expected.append(('ai_portrait', character))
            self.assertEqual([(ref['kind'], base64.b64decode(ref['data_b64']))
                              for ref in result['parts']], expected)
            self.assertEqual(result['kind'], 'ai_portrait' if has_character else
                             'face_photo' if has_face else None)

    def test_eight_players_keep_their_own_face_and_character_within_upload_limit(self):
        players = [f'Player {i}' for i in range(8)]
        def sources(name):
            i = players.index(name)
            return {'kind': 'ai_portrait', 'parts': [
                reference(picture((20 + i, 0, 0)), 'face_photo'),
                reference(picture((0, 0, 20 + i)), 'ai_portrait'),
            ]}
        with (
            patch('player_functions.collect_player_ai_image_traits', return_value=[]),
            patch('player_functions.collect_illustration_reference_images', side_effect=sources),
        ):
            parts, included = content._reference_parts_from_uploaded_photos(
                players, labels_by_name={name: name for name in players},
            )
        self.assertEqual(included, players)
        images = [part for part in parts if part.get('inline_data')]
        self.assertEqual(len(images), 9)  # Overview + one complete pair per player.
        for i, part in enumerate(images[1:]):
            self.assertEqual(part['image_name'], players[i])
            self.assertEqual(part['image_index'], i + 2)
            img = Image.open(io.BytesIO(base64.b64decode(part['inline_data']['data'])))
            self.assertEqual(img.getpixel((400, 400)), (20 + i, 0, 0))
            self.assertEqual(img.getpixel((1200, 400)), (0, 0, 20 + i))
        text = '\n'.join(part.get('text', '') for part in parts)
        self.assertIn('LEFT panel (FACE IDENTITY)', text)
        self.assertIn('RIGHT panel (CHARACTER)', text)
        self.assertNotIn('full scene', text)
        self.assertIn('face photo wins', text)

    def test_large_roster_never_silently_loses_players_or_references(self):
        players = [f'Player {i}' for i in range(17)]
        with (
            patch('player_functions.collect_player_ai_image_traits', return_value=[]),
            patch('player_functions.collect_illustration_reference_images', return_value={
                'kind': 'face_photo', 'parts': [reference(picture('red'), 'face_photo')],
            }),
        ):
            parts, included = content._reference_parts_from_uploaded_photos(players)
        self.assertEqual(included, players)
        self.assertEqual([part['image_name'] for part in parts if part.get('inline_data')], players)

    def test_recap_sends_only_characters_while_flyer_keeps_face_character_pairs(self):
        sources = {'kind': 'ai_portrait', 'parts': [
            reference(picture('red'), 'face_photo'), reference(picture('blue'), 'ai_portrait'),
        ]}
        for flow in ('recap', 'flyer'):
            for custom in (None, 'Put Alex on a pirate ship.'):
                with (
                    self.subTest(flow=flow, custom=custom),
                    patch('email_content.filter_illustratable_players', return_value=['Alex']),
                    patch('email_content._image_labels_for_players', return_value={'Alex': 'Alex'}),
                    patch('email_content._recap_name_replacer', return_value=lambda s: s or ''),
                    patch('player_functions.collect_player_ai_image_traits', return_value=[]),
                    patch('player_functions.collect_illustration_reference_images', return_value=sources),
                    patch('email_content._clean_player_lines_block', return_value=('Alex', 1, ['Alex'])),
                    patch('email_content._flyer_stats_block', return_value=''),
                    patch('recap_visuals.extract_visual_checklist', return_value=[]),
                    patch('recap_visuals.check_character_likenesses', return_value={
                        'players': [{'image': 1, 'matches': True, 'evidence': 'Same saved character.'}],
                    }),
                    patch('email_content._generate_image_bytes', return_value=(b'result', 'image/png')) as generate,
                    patch('email_content._normalize_image_bytes_to_aspect', return_value=(b'result', 'image/png')),
                    patch('email_content._save_email_image', return_value=('url', 'path')),
                ):
                    if flow == 'recap':
                        content.generate_email_hero_image('key', 'doubles', [], ['Alex'],
                                                         custom_scene_prompt=custom)
                    else:
                        content.generate_flyer_image('key', ['Alex'], 'doubles', location='The Oasis',
                                                     custom_scene_prompt=custom)
                prompt = generate.call_args.args[0]
                parts = generate.call_args.kwargs['reference_parts']
                images = [p for p in parts if p.get('inline_data')]
                self.assertEqual(len(images), 1)
                self.assertEqual(images[0]['image_name'], 'Alex')
                if flow == 'recap':
                    self.assertNotIn('IDENTITY LOCK', prompt)
                    self.assertNotIn('FACE LIKENESS', prompt)
                    self.assertEqual(images[0]['reference_kind'], 'ai_portrait')
                    self.assertEqual(images[0]['inline_data']['data'], sources['parts'][1]['data_b64'])
                else:
                    self.assertIn('IDENTITY LOCK', prompt)
                    self.assertIn('FACE LIKENESS', prompt)
                    self.assertEqual(images[0]['reference_kind'], 'face_and_character')
                    self.assertIn('Discard the background', prompt)
                    self.assertNotIn('complete cast and scene', prompt)
                    self.assertIn("Tyler's house in Dunedin, Florida", prompt)
                    self.assertEqual(prompt.count('[FLYER LOCATION]'), 1)
                    if custom:
                        self.assertIn(custom, prompt)


class ImageTransportTests(unittest.TestCase):
    def test_text_and_responses_model_defaults_and_overrides(self):
        for overrides, text_model, responses_model in (
            ({}, 'gpt-6.3-astra', 'gpt-6.3-astra'),
            ({'OPENAI_TEXT_MODEL': 'custom-text'}, 'custom-text', 'custom-text'),
            ({'OPENAI_RESPONSES_MODEL': 'custom-director'}, 'gpt-6.3-astra', 'custom-director'),
        ):
            with self.subTest(overrides=overrides), patch.dict('os.environ', overrides, clear=True):
                # Read the import-time settings without changing the shared module.
                settings = runpy.run_path(content.__file__)
                self.assertEqual(settings['OPENAI_TEXT_MODEL'], text_model)
                self.assertEqual(settings['OPENAI_RESPONSES_MODEL'], responses_model)

    def test_api_error_fallback_keeps_model_and_all_references(self):
        failure = Mock(status_code=400)
        failure.json.return_value = {'error': {'message': 'Tool request rejected'}}
        success = Mock(status_code=200)
        success.json.return_value = {'data': [{'b64_json': 'cmVzdWx0'}]}
        refs = [{'inline_data': {'mime_type': 'image/png', 'data': value},
                 'image_index': i + 1, 'image_name': name}
                for i, (name, value) in enumerate([('Alex', 'YWxleA=='), ('Sam', 'c2Ft')])]
        with (
            patch('requests.post', side_effect=[failure, success]) as post,
            patch('email_content.OPENAI_RESPONSES_MODEL', 'selected-text-model'),
            patch('email_content.OPENAI_IMAGE_MODEL', 'selected-image-model'),
        ):
            result = content._generate_image_bytes_openai('Scene', 'key', reference_parts=refs)
        self.assertEqual(result, (b'result', 'image/png'))
        self.assertEqual(post.call_count, 2)
        first, fallback = post.call_args_list
        self.assertEqual(first.kwargs['json']['model'], 'selected-text-model')
        self.assertEqual(first.kwargs['json']['tools'][0]['model'], 'selected-image-model')
        self.assertTrue(fallback.args[0].endswith('/images/edits'))
        self.assertEqual(fallback.kwargs['data']['model'], 'selected-image-model')
        self.assertEqual([item[1][1].getvalue() for item in fallback.kwargs['files']], [b'alex', b'sam'])

    def test_fallback_refuses_to_drop_references_over_its_limit(self):
        refs = [{'inline_data': {'mime_type': 'image/png', 'data': 'cGl4ZWxz'}}] * 17
        with (
            patch('email_content._generate_image_bytes_openai_responses', side_effect=ValueError('unavailable')),
            patch('requests.post') as post,
            self.assertRaisesRegex(ValueError, 'all player references'),
        ):
            content._generate_image_bytes_openai('Scene', 'key', reference_parts=refs)
        post.assert_not_called()

    def test_likeness_review_transmits_labeled_reference_pixels_to_vision(self):
        response = Mock(status_code=200)
        response.json.return_value = {'choices': [{'message': {'content': 'review'}}]}
        refs = [{'text': 'Alex face'}, {'image_name': 'Alex', 'image_index': 1,
                'inline_data': {'mime_type': 'image/jpeg', 'data': 'ZmFjZQ=='}}]
        with patch('requests.post', return_value=response) as post:
            content._generate_ai_text_openai('Review', 'key', reference_parts=refs)
        self.assertEqual(post.call_args.kwargs['json']['model'], content.OPENAI_TEXT_MODEL)
        parts = post.call_args.kwargs['json']['messages'][0]['content']
        self.assertEqual(parts[-1]['image_url'], {'url': 'data:image/jpeg;base64,ZmFjZQ==', 'detail': 'high'})
        self.assertIn('reference for Alex', parts[-2]['text'])


class CorrectionLikenessTests(unittest.TestCase):
    def test_recap_keeps_original_when_correction_improves_scene_but_worsens_faces(self):
        refs = [{'text': 'IDENTITY LOCK — Image 1 is Alex.'},
                {'image_index': 1, 'image_name': 'Alex',
                 'inline_data': {'mime_type': 'image/png', 'data': 'ZmFjZQ=='}}]
        with (
            patch('email_content.filter_illustratable_players', return_value=['Alex']),
            patch('email_content._image_labels_for_players', return_value={'Alex': 'Alex'}),
            patch('email_content._recap_name_replacer', return_value=lambda s: s or ''),
            patch('email_content._reference_parts_from_uploaded_photos', return_value=(refs, ['Alex'])),
            patch('recap_visuals.extract_visual_checklist', return_value=['Add a ball']),
            patch('email_content.generate_ai_text', side_effect=[
                json.dumps({'players': [{'image': 1, 'matches': True, 'evidence': 'Original matches Alex.'}]}),
                json.dumps({'checks': [{'item': 1, 'present': False, 'evidence': 'Missing ball'}]}),
                json.dumps({'checks': [{'item': 1, 'present': True, 'evidence': 'Ball visible'}]}),
                json.dumps({'players': [{'image': 1, 'matches': False, 'evidence': 'Alex has a different face.'}]}),
            ]),
            patch('email_content._generate_image_bytes', side_effect=[
                (b'original', 'image/png'), (b'corrected', 'image/png')]) as generate,
            patch('email_content._normalize_image_bytes_to_aspect', side_effect=lambda raw, **kw: (raw, 'image/png')),
            patch('email_content._save_email_image', return_value=('url', 'path')) as save,
        ):
            result = content.generate_email_hero_image('key', 'doubles', [], ['Alex'])
        correction = generate.call_args_list[1]
        self.assertTrue(correction.kwargs['edit'])
        self.assertEqual(correction.kwargs['reference_parts'][:len(refs)], refs)
        self.assertIn('IDENTITY LOCK', correction.args[0])
        self.assertIn('"matches": false', result[2])
        save.assert_called_once_with(b'original', 'png')

    def test_correction_keeps_reference_indexes_and_rejects_face_regressions(self):
        refs = [{'text': 'Image 1 is Alex; Image 2 is Sam.'}]
        for i, name in enumerate(('Alex', 'Sam'), 1):
            refs.append({'image_name': name, 'image_index': i,
                         'inline_data': {'mime_type': 'image/jpeg', 'data': base64.b64encode(name.encode()).decode()}})
        for verdict in (True, False, 'true', None, 'provider_error'):
            with self.subTest(verdict=verdict):
                review = json.dumps({'identities_preserved': verdict, 'evidence': 'Compared faces.'})
                if verdict == 'provider_error':
                    review = ValueError('Vision unavailable')
                ai = Mock(side_effect=[
                    json.dumps({'checks': [{'item': 1, 'present': False, 'evidence': 'Missing ball'}]}),
                    json.dumps({'checks': [{'item': 1, 'present': True, 'evidence': 'Ball visible'}]}), review,
                ])
                edit = Mock(return_value=(b'corrected', 'image/png'))
                with patch('recap_visuals.logging.getLogger'):
                    raw, _, audit = check_and_correct_picture(
                        b'original', 'image/jpeg', ['Add a ball'], 'scene', ai, edit,
                        reference_parts=refs,
                    )
                self.assertEqual(raw, b'corrected' if verdict is True else b'original')
                sent = edit.call_args.args[1]
                self.assertEqual(sent[:len(refs)], refs)
                self.assertEqual(base64.b64decode(sent[-1]['inline_data']['data']), b'original')
                converted = content._openai_responses_content('', sent)
                self.assertIn('Image 3 attached', converted[-2]['text'])
                self.assertEqual(ai.call_args.kwargs['reference_parts'][:len(refs)], refs)
                self.assertIn('"selected_image": "corrected"' if verdict is True else
                              '"selected_image": "original"', audit)
                edit.assert_called_once()


if __name__ == '__main__':
    unittest.main()
