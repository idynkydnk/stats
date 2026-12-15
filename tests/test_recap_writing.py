"""The writer can use these connections even if nobody left a game comment."""
import unittest
from datetime import date

from email_content import create_doubles_email_html, create_vollis_email_html, create_other_email_html
from recap_writing import game_context


def other_game(kind, winner, loser, *, tied=False):
    return dict(game_name=kind, game_date='10/12/2026',
                winners=[{'name': winner}], losers=[{'name': loser}], is_tie=tied)


class RecapFactsTests(unittest.TestCase):
    def test_partner_rotation_and_rematch_survive_team_order_changes(self):
        # Oldest first. Two partnerships are reversed in the saved rematch.
        games = [
            [1, '09/30/2026', 'Ty', 'Jo', 21, 'Sam', 'Evan', 14],
            [2, '09/30/2026', 'Jo', 'Evan', 21, 'Ty', 'Sam', 17],
            [3, '09/30/2026', 'Evan', 'Ty', 21, 'Jo', 'Sam', 16, '', 'Ty claims 34 aces so far.'],
            [4, '09/30/2026', 'Evan', 'Sam', 21, 'Jo', 'Ty', 19],
            [5, '09/30/2026', 'Evan', 'Jo', 21, 'Sam', 'Ty', 19],
        ]
        text = game_context('doubles', games[::-1], ['Evan'])
        self.assertIn('Evan & Sam lost game 1 to Jo & Ty and won the rematch in game 4.', text)
        self.assertIn('Evan won with different partners: Jo (game 2), Ty (game 3), Sam (game 4)', text)
        self.assertIn('Evan won 4 straight appearances through game 5', text)
        self.assertIn('Evan & Ty beat Jo & Sam (21–16)\n  Game comment: Ty claims 34 aces so far.', text)
        self.assertIn('Leader across the selected games: Evan', text)

    def test_vollis_counts_only_games_the_player_entered(self):
        games = [
            [1, '10/11/2026', 'Alex', 11, 'Pat', 4],
            [2, '10/11/2026', 'Pat', 11, 'Alex', 9],
            [3, '10/11/2026', 'Jo', 11, 'Sam', 7],
            [4, '10/12/2026', 'Pat', 11, 'Jo', 8],
            [5, '10/12/2026', 'Pat', 11, 'Sam', 5],
        ]
        text = game_context('vollis', games[::-1], [])
        self.assertIn('Game 4 [10/12/2026, Vollis (1v1)] Pat beat Jo', text)
        self.assertIn('Pat lost game 1 to Alex and won the rematch in game 2', text)
        self.assertIn('Pat won 3 straight appearances through game 5', text)
        self.assertNotIn('partners', text)
        self.assertNotIn('Leader', text)

    def test_mixed_sports_cannot_create_a_false_rematch_or_streak(self):
        games = [other_game('Chess', 'Alex', 'Sam'), other_game('Tennis', 'Sam', 'Alex'),
                 other_game('Darts', 'Sam', 'Alex'), other_game('Chess', 'Sam', 'Jo')]
        text = game_context('other', games, ['Sam'])
        self.assertIn('Chess', text)
        self.assertIn('Darts', text)
        self.assertNotIn('rematch', text)
        self.assertNotIn('straight', text)
        self.assertNotIn('None', text)

    def test_ties_have_no_winner_and_break_runs(self):
        win = other_game('Chess', 'Alex', 'Sam')
        tie = other_game('Chess', 'Alex', 'Sam', tied=True)
        text = game_context('other', [tie], ['Alex', 'Sam'])
        self.assertIn('Alex tied with Sam', text)
        self.assertNotIn('beat', text)
        self.assertNotIn('lead', text.lower())
        text = game_context('other', [win, tie, win, win], ['Alex'])
        self.assertNotIn('straight', text)

    def test_unknown_players_are_not_matched_across_games(self):
        games = [[2, '10/12/2026', 'Pat', '?', 21, 'Alex', 'Sam', 18],
                 [1, '10/12/2026', 'Alex', 'Sam', 21, '?', 'Pat', 19]]
        self.assertNotIn('rematch', game_context('doubles', games, []))

    def test_individual_scores_stay_with_the_correct_people(self):
        game = other_game('Gin', 'Alex', 'Sam')
        game.update(winner_score=235, loser_score=80)
        game['winners'][0]['score'] = 235
        game['losers'][0]['score'] = 80
        game['losers'].append({'name': 'Jo', 'score': 215})
        text = game_context('other', [game], ['Alex'])
        self.assertIn('Alex (235) beat Sam (80), Jo (215)', text)
        self.assertNotIn('235–80', text)


class RecapRenderingTests(unittest.TestCase):
    def test_plain_text_keeps_paragraphs_and_literal_special_characters(self):
        story = 'Alex & Jo won.\n\nSam insists the line moved <again>.'
        for render in (create_doubles_email_html, create_vollis_email_html, create_other_email_html):
            with self.subTest(render=render.__name__):
                html = render(story, [], [], date(2026, 10, 11))
                self.assertIn('Alex &amp; Jo won.<br><br>Sam insists the line moved &lt;again&gt;.', html)
