import base64
import json
import sqlite3
import time
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
import location_review_sync as sync


class LocationReview(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        for table in sync.TABLES.values():
            self.db.execute(f'''CREATE TABLE {table} (id INTEGER PRIMARY KEY, game_date TEXT, location TEXT,
                entered_by TEXT, updated_at TEXT, updated_by TEXT, score INTEGER DEFAULT 21)''')
            self.db.executemany(f'INSERT INTO {table} (id,game_date,location,entered_by) VALUES (?,?,?,?)', [
                (1,'2025-01-05 10:00:00',None,'Kyle'),(2,'2025-01-05','Park, Florida, USA','kyle'),
                (3,'2025-01-05','','other'),(4,'2025-01-05','',None),(5,'2025-01-06','','kyle'),
                (6,'2025-01-05','Elsewhere','kyle')])
        self.db.commit()
        self.obj = {'kind':'doubles','revision':1,'date':'2025-01-05',
                    'games':[{'id':i,'original':'Park, Florida, USA' if i==2 else '', 'state':'FL'}
                             for i in range(1,8)]}

    def test_scope(self):
        for kind, table in sync.TABLES.items():
            self.obj['kind'] = kind
            expected = ['applied','kept','applied','applied','changed','changed','changed']
            self.assertEqual(sync.apply(self.db, self.obj),expected)
            self.assertEqual(sync.apply(self.db, self.obj),expected)
            self.assertEqual(self.db.execute(f'SELECT location FROM {table} ORDER BY id').fetchall(),
                             [('Florida, USA',),('Park, Florida, USA',),('Florida, USA',),('Florida, USA',),('',),('Elsewhere',)])
            self.assertEqual(self.db.execute(f'SELECT sum(score) FROM {table}').fetchone()[0],126)

    def test_undo_and_conflicts(self):
        a = self.obj
        sync.apply(self.db,a)
        b = dict(a,revision=2,games=[dict(g,state='CA') for g in a['games']])
        self.assertEqual(sync.apply(self.db,b)[:2],['applied','applied'])
        self.assertEqual(sync.apply(self.db,a)[:2],['changed','changed'])
        c = dict(a,revision=3,games=[dict(g,state='keep') for g in a['games']])
        sync.apply(self.db,c)
        self.assertEqual(self.db.execute('SELECT location FROM games WHERE id<=2 ORDER BY id').fetchall(),
                         [(None,),('Park, Florida, USA',)])
        with self.db:
            self.db.execute("UPDATE games SET location='New court' WHERE id=2")
        self.assertEqual(sync.apply(self.db,dict(b,revision=4))[1],'changed')

    def test_bounds(self):
        for field,value in [('kind','bad'),('revision',0),('date','2026-01-01'),
                            ('games',[dict(self.obj['games'][0],state='town')])]:
            with self.assertRaises(ValueError):
                sync.apply(self.db,dict(self.obj,**{field:value}))

    def test_authorization(self):
        key = Ed25519PrivateKey.generate()
        public = base64.urlsafe_b64encode(key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)).decode().rstrip('=')
        with patch.object(sync,'PUBLIC_KEY',public):
            raw = json.dumps(dict(self.obj,at=int(time.time()),scope='stats/locations/v1')).encode()
            sig = base64.b64encode(key.sign(raw)).decode()
            self.assertIsNotNone(sync.verified_request(raw,sig))
            self.assertIsNone(sync.verified_request(raw+b' ',sig))
            with patch('time.time',return_value=time.time()+500):
                self.assertIsNone(sync.verified_request(raw,sig))

    def test_places_and_originals(self):
        a = dict(self.obj, games=[dict(g, state='place', place="Parque de Málaga, España")
                                 for g in self.obj['games']])
        self.assertEqual(sync.apply(self.db, a), ['applied','applied','applied','applied','changed','changed','changed'])
        self.assertIn('Parque de Málaga, España', sync.place_choices(self.db))
        self.assertIn('Park, Florida, USA', sync.place_choices(self.db))
        self.assertIn('Forest Park, Gainesville, Florida, USA', sync.place_choices(self.db))
        self.assertNotIn('', sync.place_choices(self.db))
        with self.db:
            self.db.execute("UPDATE games SET location='Someone else changed this' WHERE id=1")
        b = dict(self.obj,revision=2)
        self.assertEqual(sync.apply(self.db,b)[:2],['changed','kept'])
        self.assertEqual(self.db.execute('SELECT location FROM games WHERE id=2').fetchone()[0],'Park, Florida, USA')

    def test_reject_bad_places(self):
        for label in ['', '  ', None, 'a'*161, '<i>bad</i>', 'a\nb', 'a\x00b', 'a\u202eb', ' — ', {}, ' a', ',,']:
            g = dict(self.obj['games'][0],state='place',place=label)
            with self.assertRaises(ValueError):
                sync.apply(self.db,dict(self.obj,games=[g]))
        with self.assertRaises(ValueError):
            sync.apply(self.db,dict(self.obj,games=[dict(self.obj['games'][0],place='Unrequested')]))

    def test_owner_fills_blanks_without_changing_who_entered_scores(self):
        for kind, table in sync.TABLES.items():
            games = [dict(g, state='place', place='8th Street, Hermosa Beach, California, USA')
                     for g in self.obj['games'] if g['id'] in (3, 4)]
            request = dict(self.obj, kind=kind, games=games)
            self.assertEqual(sync.apply(self.db, request), ['applied', 'applied'])
            self.assertEqual(sync.apply(self.db, request), ['applied', 'applied'])
            self.assertEqual(self.db.execute(
                f'SELECT location,entered_by,score FROM {table} WHERE id IN (3,4) ORDER BY id'
            ).fetchall(), [(g['place'], who, 21) for g, who in zip(games, ['other', None])])
            with self.db:
                self.db.execute(f"UPDATE {table} SET location='Revised' WHERE id=3")
            undo = dict(request, revision=2, games=[dict(id=i, original='', state='keep') for i in (3, 4)])
            self.assertEqual(sync.apply(self.db, undo), ['changed', 'kept'])
            self.assertEqual(self.db.execute(
                f'SELECT location,entered_by FROM {table} WHERE id IN (3,4) ORDER BY id'
            ).fetchall(), [('Revised', 'other'), ('', None)])

    def test_legacy_table_without_scorekeeper(self):
        self.db.execute('ALTER TABLE vollis_games DROP COLUMN entered_by')
        request = dict(self.obj, kind='vollis', games=[self.obj['games'][2]])
        self.assertEqual(sync.apply(self.db, request), ['applied'])
        self.assertEqual(self.db.execute('SELECT location FROM vollis_games WHERE id=3').fetchone()[0],
                         'Florida, USA')
