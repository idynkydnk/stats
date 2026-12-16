import unittest
from unittest.mock import patch

from email_content import (
    CHARACTER_PRESERVATION_RULE,
    RECAP_IMAGE_PROMPT,
    _LEGACY_FLYER_CHARACTER_RULE,
    _append_recap_winner,
    _refresh_flyer_location,
    _reference_parts_from_uploaded_photos,
    build_flyer_scene_prompt,
    build_scene_image_prompt,
    generate_email_hero_image,
    session_stats_for_illustration,
)


class GroupCharacterPreservationTests(unittest.TestCase):
    def test_flyer_uses_venue_for_the_setting_and_keeps_the_short_printed_name(self):
        for venue in ('The Oasis', 'Oasis'):
            with self.subTest(venue=venue):
                prompt = build_flyer_scene_prompt([], 'vollis', location=venue)
                self.assertIn(f'Where: {venue}\n', prompt)
                self.assertIn('Dunedin, Florida', prompt)
                self.assertIn('black volleyball net', prompt)
                self.assertIn('court lights', prompt)
                self.assertIn('advertising on nets or courts', prompt)
                self.assertNotIn('Carry EVERYTHING', prompt)
                self.assertNotIn('entire scene', prompt)

        moved = _refresh_flyer_location(prompt, 'Hermosa Beach')
        self.assertIn('Where: Hermosa Beach\n', moved)
        self.assertNotIn('Dunedin', moved)
        self.assertNotIn('Oasis', moved)
        self.assertEqual(moved.count('[FLYER LOCATION]'), 1)

    def test_remake_replaces_legacy_scene_copying_without_losing_custom_edits(self):
        old = ('Keep identities accurate: exactly 2 roster players, plus everyone in their '
               'character pictures. Each cell includes their companions and scene details. '
               + _LEGACY_FLYER_CHARACTER_RULE + '\r\n\r\nWhere: Hermosa Beach\r\n\r\n'
               'Give both players pirate hats.')
        prompt = _refresh_flyer_location(old, 'The Oasis')
        self.assertEqual(prompt, _refresh_flyer_location(prompt, 'The Oasis'))
        self.assertIn('Give both players pirate hats.', prompt)
        self.assertIn('Where: The Oasis\n', prompt)
        self.assertIn(CHARACTER_PRESERVATION_RULE, prompt)
        self.assertNotIn('Hermosa Beach', prompt)
        self.assertNotIn('scene details', prompt)
        self.assertNotIn('everyone in their character pictures', prompt)
        self.assertNotIn('Carry EVERYTHING', prompt)

    def test_group_and_flyer_prompts_only_use_traits_without_a_character(self):
        players = ['Saved Player', 'Photo Player', 'Traits Player']
        with (
            patch('email_content.filter_illustratable_players', return_value=players),
            patch('email_content._phrases_by_player_name', return_value={
                'Saved Player': ['obsolete red hat'],
                'Photo Player': ['green boots'],
                'Traits Player': ['purple cape'],
            }),
            patch('player_functions.get_player_ai_image_path',
                  side_effect=lambda name: 'character.png' if name == players[0] else None),
        ):
            for builder in (build_flyer_scene_prompt,):
                with self.subTest(builder=builder.__name__):
                    prompt = builder(
                        **{'players': players, 'game_type': 'vollis',
                           'labels_by_name': {name: name for name in players}}
                    )
                    self.assertNotIn('obsolete red hat', prompt)
                    self.assertIn('green boots', prompt)
                    self.assertIn('purple cape', prompt)
                    self.assertIn(CHARACTER_PRESERVATION_RULE, prompt)

    def test_preview_crowns_rating_leader_instead_of_win_percentage_leader(self):
        players = ['Rating Leader', 'Win Leader']
        stats = [[players[0], 7, 1, .875, 23, 20.4],
                 [players[1], 1, 0, 1.0, 2, 1.95]]
        with patch('email_content.filter_illustratable_players', return_value=players):
            prompt = build_scene_image_prompt(
                'doubles', players, player_stats=stats,
                labels_by_name={name: name for name in players},
            )
        self.assertIn('Winner: Rating Leader.', prompt)
        self.assertNotIn('Winner: Win Leader.', prompt)
        self.assertIn('Give only the winner a king’s crown.', prompt)
        self.assertIn(RECAP_IMAGE_PROMPT, prompt)
        for removed in ('robe', 'lying flat', 'lowest', 'defeated'):
            self.assertNotIn(removed, prompt)

    def test_winner_context_refreshes_without_crowning_another_player(self):
        stats = [['Alex', 3, 0, 1.0, 12, 8.0], ['Sam', 0, 3, 0.0, -12, 1.0]]
        prompt = _append_recap_winner('Scene\n\nWinner: Sam.', ['Alex', 'Sam'], stats, 'doubles')
        self.assertEqual(prompt.count('Winner:'), 1)
        self.assertIn('Winner: Alex.', prompt)
        prompt = _append_recap_winner(prompt, ['Sam'], stats, 'doubles')
        self.assertNotIn('Winner:', prompt)
        self.assertIn('omit the crown', prompt)
        tied = [['Alex', 1, 1, .5, 0, 5.0], ['Sam', 1, 1, .5, 0, 5.0]]
        self.assertIn('Winners (tied): Alex, Sam.', _append_recap_winner('Scene', ['Alex', 'Sam'], tied, 'doubles'))

    def test_other_recap_sweep_uses_standings_and_replaces_saved_tie(self):
        players = ['Kyle Thomson', 'Alex Amylon']
        scores = [(15, 13), (11, 6), (11, 9), (11, 4), (11, 5),
                  (11, 7), (11, 6), (11, 9), (11, 7), (11, 3)]
        games = [dict(winner1=players[0], loser1=players[1], winner_score=w, loser_score=l)
                 for w, l in scores]
        stats = session_stats_for_illustration('other', games)
        self.assertEqual(stats, [[players[0], 10, 0, 1.0, 45, 0],
                                 [players[1], 0, 10, 0.0, -45, 0]])
        with patch('email_content.filter_illustratable_players', return_value=players):
            prompt = build_scene_image_prompt('other', players, player_stats=stats,
                                             labels_by_name={name: name for name in players})
        self.assertEqual(prompt.splitlines()[-1], 'Winner: Kyle Thomson.')
        saved = 'Windy court.\n\nWinners (tied): KT, Alex.'
        self.assertEqual(_append_recap_winner(saved, players, stats, 'other'),
                         'Windy court.\n\nWinner: Kyle Thomson.')
        self.assertIn('omit the crown', _append_recap_winner(saved, players[1:], stats, 'other'))

    def test_other_recap_counts_draws_and_only_shares_crown_on_equal_standings(self):
        def game(winner, loser, w, l, draw=False):
            return dict(winners=[{'name': winner}], losers=[{'name': loser}],
                        winner_score=w, loser_score=l, is_tie=draw)

        games = [game('Alex', 'KT', 11, 9), game('KT', 'Alex', 11, 9),
                 game('Alex', 'KT', 8, 8, draw=True)]
        stats = session_stats_for_illustration('other', games)
        self.assertEqual(stats, [['Alex', 1, 1, 1 / 3, 0, 1], ['KT', 1, 1, 1 / 3, 0, 1]])
        self.assertEqual(_append_recap_winner('', ['Alex', 'KT'], stats, 'other'),
                         'Winners (tied): Alex, KT.')
        games[1] = game('KT', 'Alex', 11, 7)
        stats = session_stats_for_illustration('other', games)
        self.assertEqual(_append_recap_winner('', ['Alex', 'KT'], stats, 'other'), 'Winner: KT.')

    def test_reference_bundle_ignores_traits_only_for_attached_characters(self):
        players = ['Saved Player', 'Fallback Player']
        with (
            patch('player_functions.collect_player_ai_image_traits', return_value=[
                {'name': players[0], 'phrases': ['obsolete red hat']},
                {'name': players[1], 'phrases': ['green boots']},
            ]),
            patch('player_functions.collect_illustration_reference_images', side_effect=[
                {'kind': 'ai_portrait', 'parts': [
                    {'mime': 'image/png', 'data_b64': 'aW1hZ2U='},
                ]},
                {'kind': None, 'parts': []},
            ]),
            patch('email_content._build_labeled_identity_sheet', return_value=(None, [])),
        ):
            parts, included = _reference_parts_from_uploaded_photos(players)
        text = '\n'.join(part.get('text', '') for part in parts)
        self.assertEqual(included, players)
        self.assertNotIn('obsolete red hat', text)
        self.assertIn('green boots', text)
        self.assertIn(CHARACTER_PRESERVATION_RULE, text)
        self.assertIn('personal props', text)
        self.assertNotIn('scene details, and text', text)
        self.assertNotIn('complete cast and scene', text)
        self.assertTrue(any('inline_data' in part for part in parts))

    def test_complete_character_references_and_stats_reach_default_and_custom_generation(self):
        players = ['Kevin Cleary', 'Jordan']
        stats = [[players[0], 3, 0, 1.0, 12, 8.0], [players[1], 0, 3, 0.0, -12, 1.0]]
        references = {
            players[0]: {'kind': 'ai_portrait', 'parts': [
                {'mime': 'image/png', 'data_b64': 'a2V2aW4td2l0aC13aWZl'},
            ]},
            players[1]: {'kind': 'ai_portrait', 'parts': [
                {'mime': 'image/png', 'data_b64': 'am9yZGFuLXdpdGgtZnJpZW5k'},
            ]},
        }
        custom_scene = 'Put them on a pirate ship. No extra people. No text.'
        other_stats = [[players[0], 3, 0, 1.0, 12, 0], [players[1], 0, 3, 0.0, -12, 0]]
        for game_type, rows, custom in (
            ('doubles', stats, None), ('doubles', stats, custom_scene),
            ('other', other_stats, custom_scene + '\n\nWinners (tied): Kevin, Jordan.'),
        ):
            with (
                self.subTest(custom=custom),
                patch('email_content.filter_illustratable_players', return_value=players),
                patch('player_functions.player_display_names_map', return_value={
                    players[0]: 'Kevin', players[1]: 'Jordan',
                }),
                patch('player_functions.get_player_nickname', return_value=''),
                patch('player_functions.collect_player_ai_image_traits', return_value=[]),
                patch('player_functions.get_player_ai_image_path', return_value='saved.png'),
                patch('player_functions.collect_illustration_reference_images',
                      side_effect=lambda name, **kwargs: references[name]),
                patch('email_content._build_labeled_identity_sheet',
                      return_value=(b'full contact sheet', ['Kevin', 'Jordan'])),
                patch('recap_visuals.extract_visual_checklist', return_value=[]) as extract,
                patch('recap_visuals.check_character_likenesses', return_value={
                    'players': [{'image': 1, 'matches': True, 'evidence': 'Same saved character.'}],
                }),
                patch('recap_visuals.check_visual_checklist', return_value=[
                    {'item': 1, 'present': True, 'evidence': 'Winner wears the crown.'},
                    {'item': 2, 'present': True, 'evidence': 'Other player has no crown.'},
                ]),
                patch('email_content._generate_image_bytes',
                      return_value=(b'result', 'image/png')) as generate,
                patch('email_content._normalize_image_bytes_to_aspect',
                      return_value=(b'result', 'image/png')),
                patch('email_content._save_email_image', return_value=('url', 'path')),
            ):
                generate_email_hero_image(
                    'test-key', game_type, [], players, player_stats=rows,
                    custom_scene_prompt=custom,
                )
            prompt = generate.call_args.args[0]
            parts = generate.call_args.kwargs['reference_parts']
            text = '\n'.join(part.get('text', '') for part in parts)
            images = [part['inline_data']['data'] for part in parts if 'inline_data' in part]
            self.assertEqual(images, [references[name]['parts'][0]['data_b64'] for name in players])
            self.assertFalse(any(part.get('is_identity_sheet') for part in parts))
            self.assertIn('Kevin 3-0 (+12)', text)
            self.assertIn('Jordan 0-3 (-12)', text)
            self.assertFalse(generate.call_args.kwargs['add_body_side_convention'])
            self.assertTrue(generate.call_args.kwargs['reference_edit'])
            for removed in ('BODY-SIDE', 'Wilson', 'IDENTITY LOCK', 'FACE LIKENESS',
                            'robe', 'lying flat', 'lowest', 'defeated'):
                self.assertNotIn(removed, prompt + text)
            self.assertLess(len((prompt + text).split()), 190)
            if custom:
                self.assertTrue(prompt.startswith(custom_scene))
                self.assertEqual(extract.call_args.args[0], custom_scene)
            else:
                self.assertEqual(prompt.count(RECAP_IMAGE_PROMPT), 1)
            self.assertNotIn('Winners (tied)', prompt)
            self.assertNotIn('Kevin Cleary', prompt + text)
            self.assertEqual(prompt.count('Winner: Kevin.'), 1)


if __name__ == '__main__':
    unittest.main()
