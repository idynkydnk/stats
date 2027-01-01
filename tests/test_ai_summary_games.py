import sqlite3
import unittest

from ai_summary_games import load_ai_summary_games, load_ai_summary_selection, latest_owned_game_ids
from game_entry_ownership import ensure_game_entry_owner
from create_games_database import create_game, database_update_game
from create_vollis_database import create_vollis_game
from create_other_database import BASE_INSERT_COLUMNS


class AISummaryGamesTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(':memory:')
        self.conn.row_factory = sqlite3.Row
        self.conn.execute('''CREATE TABLE games (id INTEGER PRIMARY KEY, game_date TEXT,
            winner1 TEXT, winner2 TEXT, winner_score INTEGER, loser1 TEXT, loser2 TEXT,
            loser_score INTEGER, updated_at TEXT, comments TEXT, entered_timezone TEXT,
            updated_by TEXT, location TEXT)''')
        self.conn.execute('''CREATE TABLE vollis_games (id INTEGER PRIMARY KEY, game_date TEXT,
            winner TEXT, winner_score INTEGER, loser TEXT, loser_score INTEGER,
            updated_at TEXT, entered_timezone TEXT, location TEXT)''')
        self.conn.execute('CREATE TABLE other_games (id INTEGER PRIMARY KEY, ' +
                          ', '.join(f'{col} TEXT' for col in BASE_INSERT_COLUMNS) + ')')
        for table in ('games', 'vollis_games'):
            ensure_game_entry_owner(self.conn, table)

    def tearDown(self):
        self.conn.close()

    def insert(self, kind, owner, day, count=1):
        table = {'doubles': 'games', 'vollis': 'vollis_games', 'other': 'other_games'}[kind]
        values = {'game_date': day + ' 12:00:00', 'entered_by': owner,
                  'updated_at': '2026-09-13 12:00:00', 'winner_score': 21, 'loser_score': 10}
        if kind == 'vollis':
            values.update(winner='Alex', loser='Sam')
        else:
            values.update(winner1='Alex', loser1='Sam')
        if kind == 'doubles':
            values.update(winner2='Pat', loser2='Jo')
        if kind == 'other':
            values.update(game_name='Gin rummy')
        ids = []
        for _ in range(count):
            cur = self.conn.execute(f"INSERT INTO {table} ({', '.join(values)}) VALUES ({','.join('?' for _ in values)})", list(values.values()))
            ids.append(cur.lastrowid)
        return ids

    def ids(self, kind, username='mila', **kwargs):
        rows = load_ai_summary_games(self.conn, kind, username, **kwargs)
        return [r['game_id'] if kind == 'other' else r[0] for r in rows]

    def test_mixed_selection_keeps_colliding_ids_labels_comments_and_owners(self):
        for kind in ('doubles', 'vollis', 'other'):
            self.insert(kind, 'mila', '2026-11-03')
            self.insert(kind, 'dan', '2026-11-03')
        self.conn.execute("UPDATE other_games SET game_name='No jump', comment='Warm-up'")
        self.conn.execute("UPDATE games SET comments='Long rally'")
        ids = ['doubles:1', 'other:1', 'vollis:1', 'doubles:1', 'other:2']
        selection = load_ai_summary_selection(self.conn, 'other', 'mila', ids)
        games = {game['game_id']: game for game in selection['games']}
        self.assertEqual(set(games), {'doubles:1', 'other:1', 'vollis:1'})
        self.assertEqual(games['other:1']['game_name'], 'No jump')
        self.assertEqual(games['other:1']['comment'], 'Warm-up')
        self.assertEqual(games['doubles:1']['comment'], 'Long rally')
        self.assertEqual(games['doubles:1']['game_name'], 'Doubles')
        self.assertEqual(len(games['doubles:1']['winners']), 2)
        alex = next(row for row in selection['stats'] if row[0] == 'Alex')
        self.assertEqual(alex[1:5], [3, 0, 1, 33])
        self.assertEqual(len(load_ai_summary_selection(self.conn, 'other', 'Kyle', ids)['games']), 4)
        with self.assertRaises(ValueError):
            load_ai_summary_selection(self.conn, 'other', 'mila', ['unknown:1'])

    def test_filters_owner_before_limit_and_keeps_entire_latest_day(self):
        for kind in ('doubles', 'vollis', 'other'):
            with self.subTest(kind=kind):
                self.insert(kind, 'kyle', '2026-09-13', 60)
                mine = self.insert(kind, 'Mila', '2026-09-12', 65)
                self.insert(kind, 'mila', '2026-09-11')
                self.insert(kind, None, '2026-09-14')
                self.assertEqual(self.ids(kind), list(reversed(mine)))
                self.assertEqual(self.ids(kind, 'nobody'), [])
                self.assertEqual(self.ids(kind, ''), [])

    def test_search_only_returns_my_entries_including_older_days(self):
        for kind in ('doubles', 'vollis', 'other'):
            with self.subTest(kind=kind):
                mine = self.insert(kind, 'mila', '2020-01-01')
                self.insert(kind, 'kyle', '2026-09-13')
                self.assertEqual(self.ids(kind, query='Alex Sam'), mine)
                self.assertEqual(self.ids(kind, query='2020'), mine)
                self.assertEqual(self.ids(kind, "mila' OR 1=1 --", query='Alex'), [])

    def test_prompt_review_uses_exact_visible_selection_for_every_game_type(self):
        for kind in ('doubles', 'vollis', 'other'):
            with self.subTest(kind=kind):
                selected = self.insert(kind, 'mila', '2020-01-01', 2)
                self.insert(kind, 'mila', '2026-10-29', 65)
                someone_elses = self.insert(kind, 'dan', '2020-01-01')
                details = load_ai_summary_selection(self.conn, kind, 'mila', selected[::-1] + someone_elses)
                ids = [g['game_id'] if kind == 'other' else g[0] for g in details['games']]
                self.assertEqual(ids, selected)
                alex = next(row for row in details['stats'] if row[0] == 'Alex')
                self.assertEqual(alex[1:5], [2, 0, 1, 22])
                kyle = load_ai_summary_selection(self.conn, kind, 'Kyle', selected + someone_elses)
                self.assertEqual(len(kyle['games']), 3)
                self.assertEqual(load_ai_summary_selection(self.conn, kind, 'mila', [])['games'], [])
                self.assertEqual(load_ai_summary_selection(self.conn, kind, '', selected)['games'], [])

    def test_prompt_review_has_no_browse_limit_and_ignores_duplicate_ids(self):
        selected = self.insert('doubles', 'mila', '2020-01-01', 65)
        details = load_ai_summary_selection(self.conn, 'doubles', 'mila', selected + selected)
        self.assertEqual(len(details['games']), 65)
        self.assertTrue(all(row[1] + row[2] == 65 for row in details['stats']))

    def test_prompt_review_keeps_tied_other_games_neutral(self):
        self.conn.execute('ALTER TABLE other_games ADD COLUMN is_tie INTEGER DEFAULT 0')
        selected = self.insert('other', 'mila', '2026-10-29')
        self.conn.execute('UPDATE other_games SET is_tie=1, winner_score=10, loser_score=10')
        details = load_ai_summary_selection(self.conn, 'other', 'mila', selected)
        self.assertTrue(details['games'][0]['is_tie'])
        self.assertTrue(all(row[1:] == [0, 0, 0, 0, 1] for row in details['stats']))

    def test_editing_doubles_does_not_transfer_entry_owner(self):
        date = '2026-09-12 12:00:00'
        game_id = create_game(self.conn, (date, 'Alex', 'Pat', 21, 'Sam', 'Jo', 10,
                                         date, '', None, 'mila', 'Beach'))
        database_update_game(self.conn, (game_id, date, 'Alex', 'Pat', 21, 'Sam', 'Jo', 12,
                                        date, 'Fixed score', 'kyle', game_id))
        self.assertEqual(self.ids('doubles'), [game_id])
        self.assertEqual(self.ids('doubles', 'kyle'), [game_id])

    def test_vollis_creation_records_owner(self):
        date = '2026-09-12 12:00:00'
        create_vollis_game(self.conn, (date, 'Alex', 21, 'Sam', 10, date, None, 'Beach', 'mila'))
        self.assertEqual(len(self.ids('vollis')), 1)
        self.assertEqual(len(self.ids('vollis', 'kyle')), 1)

    def test_kyle_sees_everyone_but_select_all_keeps_own_latest_day(self):
        for kind in ('doubles', 'vollis', 'other'):
            with self.subTest(kind=kind):
                own = self.insert(kind, 'Kyle', '2020-01-02', 65)
                self.insert(kind, 'kyle', '2020-01-01')
                same_day = self.insert(kind, 'dan', '2020-01-02')
                newer = self.insert(kind, 'dan', '2026-09-23', 60)
                legacy = self.insert(kind, None, '2026-09-24')
                visible = self.ids(kind, ' KYLE ')
                self.assertTrue(set(own + newer[-49:] + legacy).issubset(visible))
                self.assertEqual(set(latest_owned_game_ids(self.conn, kind, 'kyle')), set(map(str, own)))
                found = self.ids(kind, 'kyle', query='2020', limit=100)
                self.assertTrue(set(own + same_day).issubset(found))
                self.assertFalse(set(own).intersection(self.ids(kind, 'dan', query='2020')))
                self.assertEqual(latest_owned_game_ids(self.conn, kind, 'nobody'), [])

    def test_recent_api_returns_complete_owned_selection_for_app(self):
        import ast
        import tempfile
        from pathlib import Path
        from flask import Flask, jsonify, request, session

        own = self.insert('doubles', 'Kyle', '2020-01-02', 65)
        self.insert('doubles', 'dan', '2026-09-28', 60)
        self.conn.commit()
        source = ast.parse(Path('stats.py').read_text())
        functions = [node for node in source.body if isinstance(node, ast.FunctionDef)
                     and node.name in ('api_ai_summary_game_search', '_serialize_ai_summary_game')]
        for node in functions:
            node.decorator_list = []
        with tempfile.TemporaryDirectory() as directory:
            db_path = str(Path(directory) / 'games.db')
            with sqlite3.connect(db_path) as conn:
                self.conn.backup(conn)
            namespace = dict(sqlite3=sqlite3, jsonify=jsonify, request=request,
                             session=session, _stats_db_path=lambda: db_path)
            exec(compile(ast.Module(body=functions, type_ignores=[]), 'stats.py', 'exec'), namespace)
            app = Flask(__name__)
            app.secret_key = 'test'
            with app.test_request_context('/api/ai_summary_game_search/?game_type=doubles'):
                session['username'] = 'kyle'
                payload = namespace['api_ai_summary_game_search']().get_json()
            self.assertEqual(set(payload['select_all_ids']), set(map(str, own)))
            self.assertTrue(set(own).issubset({game['id'] for game in payload['games']}))

    def test_legacy_attribution_is_preserved_only_once(self):
        with sqlite3.connect(':memory:') as conn:
            conn.execute('CREATE TABLE games (updated_by TEXT)')
            conn.execute("INSERT INTO games VALUES ('mila')")
            ensure_game_entry_owner(conn, 'games')
            conn.execute("UPDATE games SET updated_by = 'kyle'")
            ensure_game_entry_owner(conn, 'games')
            self.assertEqual(conn.execute('SELECT entered_by FROM games').fetchone()[0], 'mila')


if __name__ == '__main__':
    unittest.main()
