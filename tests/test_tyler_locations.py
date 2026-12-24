import ast
import sqlite3
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import Mock
from migrations.tyler_locations_20260916 import backfill_tyler_locations
from migrations.tyler_locations_20260916 import NAME


class TylerLocationTests(unittest.TestCase):
    def test_completed_migration_starts_while_another_connection_is_writing(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / 'stats.db')
            with sqlite3.connect(path) as setup:
                setup.execute('CREATE TABLE location_migrations (name TEXT PRIMARY KEY)')
                setup.execute('INSERT INTO location_migrations VALUES (?)', (NAME,))
            writer = sqlite3.connect(path)
            startup = sqlite3.connect(path, timeout=0)
            try:
                writer.execute('BEGIN IMMEDIATE')
                writer.execute("INSERT INTO location_migrations VALUES ('another-migration')")
                self.assertEqual(backfill_tyler_locations(startup), 0)
                self.assertFalse(startup.in_transaction)
            finally:
                writer.rollback()
                writer.close()
                startup.close()

    def setUp(self):
        self.conn = sqlite3.connect(':memory:')
        self.addCleanup(self.conn.close)
        for table in ('games', 'vollis_games', 'other_games'):
            self.conn.execute(f'''CREATE TABLE {table} (id INTEGER PRIMARY KEY,
                game_date TEXT, winner1 TEXT, loser1 TEXT, location TEXT,
                winner_score INTEGER DEFAULT 21, updated_at TEXT DEFAULT 'original')''')

    def add(self, ident, day, opponent, location=None, player='Tyler Weston', table='games'):
        self.conn.execute(f'INSERT INTO {table} (id,game_date,winner1,loser1,location) VALUES (?,?,?,?,?)',
                          (ident, day, player, opponent, location))
        self.conn.commit()

    def test_live_rows_day_propagation_and_undo(self):
        self.add(9001, '2026-09-14', 'Christian Vincent', 'Clearwater, Florida')
        self.add(9002, '2026-09-14', 'Shared Player')
        self.add(9003, '2026-09-12', 'Ryan McCoy', table='other_games')
        self.add(9004, '2026-09-14', 'Christian Vincent', player='Another Player')
        self.assertEqual(backfill_tyler_locations(self.conn), 3)
        self.assertEqual([tuple(r) for r in self.conn.execute('SELECT location,winner_score FROM games ORDER BY id')],
                         [('The Oasis',21), ('The Oasis',21), (None,21)])
        self.assertEqual(self.conn.execute('SELECT location FROM other_games').fetchone()[0], 'Clearwater Beach')
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM location_migration_audit').fetchone()[0],3)
        # A subsequent manual edit or newly entered game must survive restarts.
        self.conn.execute("UPDATE games SET location='Manual correction' WHERE id=9001")
        self.conn.commit()
        self.add(9005, '2026-09-14', 'Eddie Molina')
        self.assertEqual(backfill_tyler_locations(self.conn), 0)
        self.assertEqual(self.conn.execute('SELECT location FROM games WHERE id=9001').fetchone()[0], 'Manual correction')
        self.assertIsNone(self.conn.execute('SELECT location FROM games WHERE id=9005').fetchone()[0])

    def test_conflicts_unknown_specific_locations_and_future_are_preserved(self):
        self.add(1,'2026-09-01','Christian Vincent')
        self.add(2,'2026-09-01','Ryan McCoy')
        self.add(3,'2026-09-02','Shared Player')
        self.add(4,'2026-09-03','Ian Hall','Different venue')
        self.add(5,'2026-09-17','Eddie Molina')
        before=[tuple(r) for r in self.conn.execute('SELECT * FROM games')]
        self.assertEqual(backfill_tyler_locations(self.conn),0)
        self.assertEqual([tuple(r) for r in self.conn.execute('SELECT * FROM games')],before)

    def test_previous_location_is_a_suggestion_for_tyler_and_other_users(self):
        tree=ast.parse(Path('stats.py').read_text())
        node=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='_game_location_form_context')
        admin=types.SimpleNamespace(get_site_user=Mock(return_value={}),get_user_last_location=Mock(return_value='Beach'))
        namespace=dict(session={'username':'Tyler'},adminfx=admin,saved_game_locations=lambda:['Beach','The Oasis'])
        exec(compile(ast.Module(body=[node],type_ignores=[]),'stats.py','exec'),namespace)
        self.assertEqual(namespace['_game_location_form_context'](),{'locations': [
            'The Oasis, Dunedin, Florida, USA', 'Beach']})
        namespace['session']['username']='someone'
        self.assertEqual(namespace['_game_location_form_context']()['locations'][0], 'Beach')
        admin.get_site_user.return_value={'player_name':'Tyler Weston'}
        self.assertEqual(namespace['_game_location_form_context']()['locations'][0], 'The Oasis, Dunedin, Florida, USA')


if __name__ == '__main__':
    unittest.main()
