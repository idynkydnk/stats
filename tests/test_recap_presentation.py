"""Presentation of saved recap emails on the web."""
from datetime import date
from pathlib import Path
import unittest

from bs4 import BeautifulSoup
from flask import Flask

from email_content import (
    create_doubles_email_html,
    create_other_email_html,
    create_vollis_email_html,
    recap_html_for_page,
)


class RecapPresentationTests(unittest.TestCase):
    day = date(2026, 12, 16)
    players = [['Alex & Co', 2, 1, 2/3, 4], ['Lee', 1, 2, 1/3, -4]]

    def setUp(self):
        self.app = Flask(__name__, template_folder=str(Path(__file__).resolve().parents[1] / 'templates'))
        self.app.jinja_env.globals.update(url_for=lambda endpoint, **kw: '/' + endpoint,
                                           recap_subscription_token=lambda: 'token')
        context = self.app.test_request_context()
        context.push()
        self.addCleanup(context.pop)

    def test_saved_headline_art_story_and_stats_on_the_public_page(self):
        headline = 'Alex & Lee <final>'
        email = create_doubles_email_html(
            'Two points.\n\nA <big> finish!', self.players,
            [[1, '12/16/2026 07:30 AM', 'Alex & Co', 'Pat', 21, 'Lee', 'Kim', 19]],
            self.day, hero_image_url='/replay.gif')
        html = self.app.jinja_env.get_template('recap.html').render(
            subject=headline, session={}, recap_html=recap_html_for_page(email, headline),
            share_url='/recap/example/')
        page = BeautifulSoup(html, 'html.parser')
        self.assertEqual([h.text for h in page.select('h1')], [headline])
        self.assertEqual(page.select_one('.recap-dateline time')['datetime'], '2026-12-16')
        self.assertEqual(page.select_one('.hero-image-card img')['src'], '/replay.gif')
        self.assertEqual(page.select_one('.summary-text').get_text(' ', strip=True), 'Two points. A <big> finish!')
        self.assertEqual(len(page.select('.summary-text br')), 2)
        self.assertEqual(page.select_one('.stats-player a').text, 'Alex & Co')
        self.assertIn('--win-rate:67%', str(page.select_one('.stats-table')))
        self.assertEqual([a.text for a in page.select('.recap-jumps a')], ['2 players', '1 game'])
        for link in page.select('.recap-jumps a'):
            self.assertIsNotNone(page.select_one(link['href']))
        self.assertEqual(len(page.select('.games-table a')), 4)
        self.assertEqual(page.select_one('.score-winner').text, '21')
        self.assertEqual(page.select_one('.score-loser').text, '19')
        self.assertIn('2026', page.select_one('.footer a').text)
        self.assertEqual(page.select_one('#recap-share-url')['value'], '/recap/example/')
        self.assertIsNotNone(page.select_one('#recap-subscription-email'))
        self.assertFalse(page.select('.opt-in-section, .recap-creator-tools, .recap-remake-panel'))
        for text in ('Report content or block author', 'Privacy', 'Support'):
            self.assertNotIn(text, page.get_text())
        self.assertIn('opt-in-section', email)
        self.assertNotIn('recap-headline', email)

    def test_vollis_without_an_image_and_other_games_with_ties(self):
        vollis = create_vollis_email_html('A strong start.', self.players,
                                          [[1, '12/16/2026', 'Lee', 11, 'Pat', 0]], self.day)
        page = BeautifulSoup(recap_html_for_page(vollis, 'A shutout'), 'html.parser')
        self.assertIsNotNone(page.select_one('.recap-lead-text'))
        self.assertIsNone(page.select_one('.hero-image-card'))
        self.assertEqual(page.select_one('.recap-dateline span').text, 'Vollis')
        self.assertEqual(page.select_one('.score-loser').text, '0')

        other = create_other_email_html('Dead even.', self.players, [
            dict(is_tie=True, winners=[{'name': 'Lee'}], losers=[{'name': 'Pat'}],
                 winner_score=120, loser_score=120, game_date='12/16/2026 3 PM')
        ], self.day, 'Ping pong')
        page = BeautifulSoup(recap_html_for_page(other, 'Level again'), 'html.parser')
        self.assertEqual(page.select_one('.recap-dateline span').text, 'Ping pong')
        self.assertIn('Tie', page.select_one('.time-cell').text)
        self.assertIn('T', [h.text for h in page.select('.stats-table th')])
        self.assertFalse(page.select('.winner-team, .score-winner'))

    def test_custom_recap_keeps_its_contents(self):
        old = '<div class="container"><h1>Original title</h1><p>Original results</p></div>'
        page = BeautifulSoup(recap_html_for_page(old, 'Subject'), 'html.parser')
        self.assertEqual(page.h1.text, 'Original title')
        self.assertEqual(page.p.text, 'Original results')
