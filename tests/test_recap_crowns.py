"""Recap awards must belong to the selected-game winner's actual character."""
import base64
import json
import unittest
from unittest.mock import patch

from email_content import (
    _append_recap_winner, _recap_crown_checklist, generate_email_hero_image,
    session_stats_for_illustration,
)


PLAYERS = ['Kyle Thomson', 'Tyler Stock']
STATS = [[PLAYERS[0], 7, 1, .875, 23, 80.0],
         [PLAYERS[1], 1, 0, 1.0, 2, 60.0]]


class RecapCrownTests(unittest.TestCase):
    def test_december_7_tyler_recap_never_transfers_kyles_crown_to_either_tyler(self):
        # Published recap i00e72w6UrNG: Kyle went 6-0, but the picture has
        # five players and crowns the Tyler labeled 1-4 (-4).
        names = {'K': 'Kyle Thomson', 'V': 'Kevin Ellis', 'A': 'Aiden Banister',
                 'E': 'Eddie Molina', 'N': 'Tyler Netotian', 'W': 'Tyler Weston'}
        results = [('WK', 'EA', 23, 21), ('KN', 'WE', 21, 9),
                   ('KV', 'NA', 21, 16), ('EV', 'AW', 21, 8),
                   ('KE', 'WN', 22, 20), ('KA', 'NV', 21, 18),
                   ('AV', 'WE', 21, 12), ('VK', 'NE', 21, 15)]
        games = [
            (i, f'2026-12-07 17:{i:02d}:00', names[w[0]], names[w[1]], ws,
             names[l[0]], names[l[1]], ls)
            for i, (w, l, ws, ls) in enumerate(results)
        ]
        stats = session_stats_for_illustration('doubles', games)
        self.assertEqual(stats[0][:5], ['Kyle Thomson', 6, 0, 1.0, 30])
        by_name = {row[0]: row for row in stats}
        self.assertEqual(by_name['Tyler Netotian'][1:5], [1, 4, .2, -4])
        self.assertEqual(by_name['Tyler Weston'][1:5], [1, 4, .2, -34])
        players = [row[0] for row in stats]
        checks = _recap_crown_checklist(players, stats, 'doubles')
        self.assertIn('Kyle Thomson wears the session winner’s crown', checks[0])
        self.assertIn('Tyler Netotian', checks[1])
        self.assertIn('Tyler Weston', checks[1])
        pictured = [name for name in players if name != 'Kyle Thomson']
        prompt = _append_recap_winner('Scene\n\nWinner: Tyler.', pictured, stats, 'doubles')
        self.assertIn('No pictured winner identified; omit the crown.', prompt)
        self.assertNotIn('Winner:', prompt)
        checks = _recap_crown_checklist(pictured, stats, 'doubles')
        self.assertEqual(len(checks), 1)
        self.assertTrue(checks[0].startswith('No new session winner’s crown'))
        self.assertIn('Tyler Netotian', checks[0])
        self.assertIn('Tyler Weston', checks[0])

    def test_rating_winner_gets_crown_even_when_other_player_has_higher_win_percentage(self):
        checks = _recap_crown_checklist(PLAYERS[::-1], STATS, 'doubles')
        self.assertIn('Kyle Thomson wears', checks[0])
        self.assertIn('their named player reference', checks[0])
        self.assertIn('No new session winner’s crown or royal award is given to Tyler Stock.', checks[1])

    def test_tied_winners_each_need_a_crown_and_hidden_winner_is_not_reassigned(self):
        tied = [STATS[0], STATS[1][:-1] + [80.0]]
        checks = _recap_crown_checklist(PLAYERS, tied, 'doubles')
        self.assertEqual(len(checks), 2)
        self.assertTrue(all('wears the session winner’s crown' in item for item in checks))
        checks = _recap_crown_checklist([PLAYERS[1]], STATS, 'doubles')
        self.assertEqual(len(checks), 1)
        self.assertIn('No new session winner’s crown', checks[0])
        self.assertIn('Tyler Stock', checks[0])

    def test_other_standings_do_not_mistake_draw_count_for_rating(self):
        rows = [[PLAYERS[0], 5, 0, 1.0, 10, 0],
                [PLAYERS[1], 0, 5, 0.0, -10, 2]]
        self.assertIn('Kyle Thomson wears', _recap_crown_checklist(PLAYERS, rows, 'other')[0])
        self.assertEqual(_recap_crown_checklist(PLAYERS, [], 'doubles'), [])
        self.assertEqual(_recap_crown_checklist(PLAYERS, [r[:5] for r in STATS], 'doubles'), [])
        self.assertEqual(_recap_crown_checklist(PLAYERS, STATS, 'vollis'), [])

    def test_wrong_crown_is_corrected_even_when_likenesses_pass_and_no_details_requested(self):
        # No real AI calls: return a visually reported crown mismatch, then a
        # successful correction, while both players' likenesses stay correct.
        for custom, extraction_fails in ((None, False), ('Beach.\n\nWinner: Tyler.', False), (None, True)):
            with self.subTest(custom=custom, extraction_fails=extraction_fails):
                reviews = []

                def review(prompt, **kwargs):
                    parts = kwargs['reference_parts']
                    self.assertEqual([p['image_name'] for p in parts if p.get('image_index')],
                                     ['KT', 'Tyler'])
                    picture = base64.b64decode(parts[-1]['inline_data']['data'])
                    if 'Reference roster:' in prompt:
                        return json.dumps({'players': [
                            {'image': i, 'matches': True, 'evidence': 'Same saved character.'}
                            for i in (1, 2)
                        ]})
                    self.assertIn('KT wears the session winner’s crown', prompt)
                    self.assertIn('No new session winner’s crown or royal award is given to Tyler.', prompt)
                    self.assertIn('A name label alone does not establish identity', prompt)
                    self.assertNotIn('Kyle Thomson', prompt)
                    reviews.append(picture)
                    return json.dumps({'checks': [
                        {'item': i, 'present': picture == b'corrected',
                         'evidence': 'KT has the crown.' if picture == b'corrected' else 'Tyler has the crown.'}
                        for i in (1, 2)
                    ]})

                with (
                    patch('email_content.filter_illustratable_players', return_value=PLAYERS[::-1]),
                    patch('player_functions.player_display_name',
                          side_effect=lambda name: {'Kyle Thomson': 'KT', 'Tyler Stock': 'Tyler'}[name]),
                    patch('player_functions.player_display_names_map',
                          return_value={'Kyle Thomson': 'KT', 'Tyler Stock': 'Tyler'}),
                    patch('player_functions.collect_illustration_reference_images',
                          side_effect=lambda name, **kw: {'kind': 'ai_portrait', 'parts': [
                              {'mime': 'image/png', 'data_b64': base64.b64encode(name.encode()).decode()},
                          ]}),
                    patch('recap_visuals.extract_visual_checklist', return_value=[],
                          side_effect=ValueError('Unavailable') if extraction_fails else None),
                    patch('email_content.generate_ai_text', side_effect=review),
                    patch('email_content._generate_image_bytes', side_effect=[
                        (b'wrong crown', 'image/png'), (b'corrected', 'image/png'),
                    ]) as generate,
                    patch('email_content._normalize_image_bytes_to_aspect',
                          side_effect=lambda raw, **kw: (raw, 'image/png')),
                    patch('email_content._save_email_image', return_value=('url', 'path')) as save,
                    patch('email_content.logging.getLogger'),
                ):
                    result = generate_email_hero_image(
                        'test-key', 'doubles', [], PLAYERS[::-1], player_stats=STATS,
                        custom_scene_prompt=custom,
                    )
                self.assertEqual(reviews, [b'wrong crown', b'corrected'])
                self.assertEqual(generate.call_count, 2)
                first = generate.call_args_list[0]
                captions = [p['text'] for p in first.kwargs['reference_parts'] if 'text' in p]
                self.assertIn('Reference for KT 7-1 (+23). Session winner:', captions[0])
                self.assertIn('Reference for Tyler 1-0 (+2). Not the session winner:', captions[1])
                self.assertIn('Winner: KT.', first.args[0])
                self.assertNotIn('Winner: Tyler.', first.args[0])
                self.assertIn('Tyler has the crown.', generate.call_args.args[0])
                self.assertTrue(generate.call_args.kwargs['edit'])
                save.assert_called_once_with(b'corrected', 'png')
                self.assertIn('"selected_image": "corrected"', result[2])


if __name__ == '__main__':
    unittest.main()
