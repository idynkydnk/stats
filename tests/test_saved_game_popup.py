"""A receipt must describe this save, appear once, and never announce rejected input."""
import ast
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from flask import Flask, flash, get_flashed_messages, jsonify, redirect, render_template, request, session, url_for

ROOT = Path(__file__).resolve().parents[1]


class SavedGamePopupTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__, template_folder=str(ROOT / 'templates'))
        self.app.secret_key = 'test'
        self.app.testing = True
        self.render = Mock(side_effect=lambda template, **values: render_template(
            'partials/saved_game_popup.html', saved_game=values.get('saved_game')))
        self.write = Mock()
        namespace = dict(app=self.app, date=date, request=request, session=session,
                         flash=flash, redirect=redirect, url_for=url_for,
                         get_flashed_messages=get_flashed_messages, jsonify=jsonify,
                         render_template=self.render, login_required=lambda fn: fn,
                         parse_client_datetime_for_game=lambda *args: '2026-10-02 10:00:00',
                         time=SimpleNamespace(time=Mock(return_value=10000)), clear_stats_cache=Mock(),
                         log_user_action=Mock(), log_activity=Mock(), update_kobs=Mock(),
                         adminfx=SimpleNamespace(snapshot_last_row=lambda _: None, get_site_user=lambda _: {},
                                                 get_user_last_location=lambda _: None, remember_user_location=Mock()),
                         saved_game_locations=lambda: [],
                         entry_player_names=Mock(return_value=['Shared player']),
                         _stats_db_path=lambda: 'test.db', is_admin=lambda *args: False,
                         entry_division=lambda *args: 'open',
                         add_game_stats=self.write, add_vollis_stats=self.write,
                         add_other_stats=self.write)
        for name in ('all_players_ordered_for_doubles', 'todays_games', 'todays_stats',
                     'vollis_year_games', 'all_vollis_players', 'todays_vollis_games',
                     'todays_vollis_stats', 'other_year_games', 'other_game_names',
                     'other_game_types', 'todays_other_games', 'todays_other_stats'):
            namespace[name] = Mock(return_value=[])
        self.namespace = namespace
        tree = ast.parse((ROOT / 'stats.py').read_text())
        for name in ('_new_game_location', '_remember_game_location', '_game_location_form_context',
                     '_add_doubles_game_view', 'add_game',
                     'add_vollis_game', 'add_other_game'):
            node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
            exec(compile(ast.Module(body=[node], type_ignores=[]), 'stats.py', 'exec'), namespace)
        self.client = self.app.test_client()
        self.patches = [
            patch('player_functions.get_player_by_name', return_value=True),
            patch('player_functions.merge_roster_into_player_names', return_value=[]),
            patch('other_functions.all_combined_players', return_value=[]),
            patch('other_functions.game_name_requires_scores', return_value=False),
            patch('other_functions.other_game_entry_defaults', return_value={}),
            patch('other_functions.other_game_entry_catalog', return_value=dict(
                names=[], types=[], defaults={}, requiring_scores=[])),
        ]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)
        self.fields = dict(winner1='Alice', winner2='Bob', loser1='Chris', loser2='Dan',
                           winner='Alice', loser='Chris', winner_score='21', loser_score='15',
                           game_type='Cards', game_name='Sequence', score_type='team',
                           comments='<script>comment</script>', comment='<script>comment</script>',
                           location='Beach')

    def test_recent_location_follows_successful_new_games_for_two_hours(self):
        def recent(path, username='sam'):
            with self.client.session_transaction() as state:
                state['username'] = username
            self.assertEqual(self.client.get(path).status_code, 200)
            return self.render.call_args.kwargs.get('recent_game_location')

        clock = self.namespace['time'].time
        doubles, vollis, other = '/add_game/', '/add_vollis_game/', '/add_other_game/'
        self.assertIsNone(recent(doubles))
        self.client.post(doubles, data=self.fields, headers={'Accept': 'application/json'})
        clock.return_value += 3600
        self.assertEqual(recent(vollis), dict(location='Beach', age=3600))
        self.assertIsNone(recent(other, 'another'))
        self.assertEqual(recent(other), dict(location='Beach', age=3600))
        self.client.post(vollis, data=dict(self.fields, location='Club'))
        clock.return_value += 7199
        self.assertEqual(recent(doubles), dict(location='Club', age=7199))
        self.client.post(other, data=dict(self.fields, game_name='', location='Wrong'))
        self.assertEqual(recent(other), dict(location='Club', age=7199))
        clock.return_value += 1
        self.assertIsNone(recent(doubles))
        self.client.post(other, data=dict(self.fields, location=''))
        self.assertEqual(recent(vollis), dict(location='', age=0))

    def test_every_add_page_uses_complete_roster_for_each_account(self):
        for username in ('john', 'alice', 'bob', 'Kyle'):
            with self.client.session_transaction() as state:
                state['username'] = username
            for path in ('add_game', 'add_vollis_game', 'add_other_game'):
                with self.subTest(username=username, path=path):
                    response = self.client.get('/' + path + '/')
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(self.render.call_args.kwargs['players'], ['Shared player'])
                    self.assertEqual(self.namespace['entry_player_names'].call_args.args[2], username)

    def test_tyler_can_clear_or_choose_a_formatted_location(self):
        with self.client.session_transaction() as state:
            state['username'] = 'Tyler'
        for path in ('add_game', 'add_vollis_game', 'add_other_game'):
            for supplied, expected in [('', ''), ('Mission Beach', 'Mission Beach'),
                                       ('Clearwater, Florida', "Frenchy's Rockaway Grill, Clearwater, Florida, USA")]:
                with self.subTest(path=path, supplied=supplied):
                    response = self.client.post('/' + path + '/', data=dict(self.fields, location=supplied))
                    self.client.get(response.location)
                    self.assertEqual(self.render.call_args.kwargs['saved_game']['location'], expected)
                    args = self.write.call_args
                    self.assertEqual(args.kwargs['location'] if path == 'add_other_game' else args.args[0][-1], expected)
        with self.client.session_transaction() as state:
            state['username'] = 'Kyle'
        response = self.client.post('/add_game/', data=dict(self.fields, location=''))
        self.client.get(response.location)
        self.assertEqual(self.render.call_args.kwargs['saved_game']['location'], '')

    def test_all_add_forms_respect_local_time_and_separate_write_time(self):
        tree = ast.parse((ROOT / 'stats.py').read_text())
        parser = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
                      and n.name == 'parse_client_datetime_for_game')
        self.namespace['datetime'] = datetime
        exec(compile(ast.Module(body=[parser], type_ignores=[]), 'stats.py', 'exec'), self.namespace)
        for path, updated_index in [('add_game', 7), ('add_vollis_game', 5), ('add_other_game', 8)]:
            url = '/' + path + '/'
            for minute, suffix in [('23:59', ':00'), ('23:59:54', '')]:
                response = self.client.post(url, data=dict(self.fields, client_date='2001-12-31',
                                            client_time=minute, entered_timezone='America/New_York'))
                self.assertEqual(response.status_code, 302)
                args = self.write.call_args.args
                values = args if path == 'add_other_game' else args[0]
                self.assertEqual(values[0], '2001-12-31 ' + minute + suffix)
                self.assertGreater(values[updated_index], values[0])
                self.assertIn('America/New_York', values)
            self.write.reset_mock()
            response = self.client.post(url, data=dict(self.fields, client_date='2026-02-30', client_time='06:30'))
            self.assertEqual(response.status_code, 400)
            self.write.assert_not_called()

    def test_each_form_shows_exact_result_once_after_save(self):
        for path in ('add_game', 'add_vollis_game', 'add_other_game'):
            with self.subTest(path=path):
                response = self.client.post('/' + path + '/', data=self.fields)
                self.assertEqual(response.status_code, 302)
                html = self.client.get(response.location).get_data(as_text=True)
                self.assertIn('Game added', html)
                for text in ('Alice', 'Chris', '21', '15', 'Beach', 'Add another game', 'Done'):
                    self.assertIn(text, html)
                self.assertNotIn('<script>comment</script>', html)
                self.assertNotIn('saved-game-popup', self.client.get(response.location).get_data(as_text=True))
        self.assertEqual(self.write.call_count, 3)

    def test_rejected_input_never_shows_success(self):
        for path in ('add_game', 'add_vollis_game', 'add_other_game'):
            with self.subTest(path=path):
                response = self.client.post('/' + path + '/', data=dict(self.fields, winner1='', winner='', game_name=''))
                self.assertNotIn('saved-game-popup', self.client.get(response.location).get_data(as_text=True))
        self.write.assert_not_called()

    def test_individual_scores_and_no_scores(self):
        for scoring in ('individual', 'none'):
            response = self.client.post('/add_other_game/', data=dict(self.fields,
                score_type=scoring, winner1_score='8', loser1_score='3',
                winner2='', loser2=''))
            self.client.get(response.location)
            receipt = self.render.call_args.kwargs['saved_game']
            self.assertEqual(receipt['winners'], 'Alice (8)' if scoring == 'individual' else 'Alice')
            self.assertEqual(receipt['losers'], 'Chris (3)' if scoring == 'individual' else 'Chris')
            self.assertIsNone(receipt['winner_score'])

    def test_doubles_receipt_does_not_wait_for_page_stats(self):
        response = self.client.post('/add_game/', data=self.fields,
                                    headers={'Accept': 'application/json'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json['saved_game']['winners'], 'Alice & Bob')
        self.assertEqual(response.json['saved_game']['comment'], '<script>comment</script>')
        self.write.assert_called_once()
        self.render.assert_not_called()
        for name in ('all_players_ordered_for_doubles', 'todays_games', 'todays_stats'):
            self.namespace[name].assert_not_called()
        with self.client.session_transaction() as saved_session:
            self.assertNotIn('saved_game_add_game', saved_session)

    def test_doubles_json_validation_preserves_failure(self):
        response = self.client.post('/add_game/', data=dict(self.fields, winner1=''),
                                    headers={'Accept': 'application/json'})
        self.assertEqual(response.status_code, 400)
        self.assertIn('required', response.json['error'])
        self.assertNotIn('saved_game', response.json)
        self.write.assert_not_called()

    def test_empty_doubles_popup_is_ready_but_not_open(self):
        with self.app.app_context():
            html = render_template('partials/saved_game_popup.html',
                                   saved_game=None, immediate_saved_game_popup=True)
        self.assertIn('<dialog id="saved-game-popup"', html)
        self.assertIn('window.showSavedGamePopup', html)
        self.assertEqual(html.count('popup.showModal();'), 1)
        self.assertIn('if (!popup.open) popup.showModal();', html)


if __name__ == '__main__':
    unittest.main()
