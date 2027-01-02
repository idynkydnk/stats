from pathlib import Path
import sqlite3
import tempfile
import unittest
from flask import Flask, render_template
from location_review_sync import apply
from nearby_venues import register_nearby_venues
from game_locations import CATALOG
from public_courts import public_courts


class PublicCourts(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = str(Path(tmp.name) / 'test.db')
        self.db = sqlite3.connect(path)
        self.addCleanup(self.db.close)
        self.db.executescript("""CREATE TABLE games(id INTEGER PRIMARY KEY,game_date TEXT,location TEXT,updated_at TEXT,updated_by TEXT);
                                 INSERT INTO games VALUES(7,'2023-04-27','',NULL,NULL);""")
        self.path = lambda: path
        self.app = Flask(__name__,template_folder=str(Path('templates').resolve()))
        register_nearby_venues(self.app,lambda fn:fn,self.path)
        self.label = 'Test Volleyball Park, San Luis Obispo, California, USA'
        self.pin = dict(lat=35.29836,lon=-120.65835,public=True)
        self.obj = dict(kind='doubles',revision=1,date='2023-04-27',
                        games=[dict(id=7,original='',state='place',place=self.label)],pins={self.label:self.pin})

    def test_catalog(self):
        url = '/api/game-location/public-courts'
        client = self.app.test_client()
        catalog = client.get(url).get_json()['venues']
        self.assertTrue(any(v['place']=='Swanson Beach Volleyball Complex' for v in catalog))
        self.assertTrue(all('bounds' in v and 'lookupArea' not in v and 'neighborhood' not in v for v in catalog))
        self.assertEqual(public_courts(self.path),[])
        self.assertEqual(apply(self.db,self.obj),['applied'])
        self.assertEqual(apply(self.db,self.obj),['applied'])
        self.assertEqual(len(public_courts(self.path)),1)
        self.assertEqual(client.get(url).get_json()['venues'][-1]['bounds'],[35.29836,-120.65835]*2)
        with self.app.test_request_context('/'):
            html=render_template('partials/edit_game_location.html',game_location_catalog=CATALOG)
            self.assertIn('Test Volleyball Park',html)
        self.pin['lon']=-120.5
        with self.assertRaises(ValueError):
            apply(self.db,self.obj)
        self.assertEqual(public_courts(self.path)[0]['bounds'],[35.29836,-120.65835]*2)

    def test_no_orphans_or_private_or_invalid_pins(self):
        self.assertEqual(apply(self.db,dict(self.obj,date='2023-04-28')),['changed'])
        for extra in (dict(lat=91),dict(lon='10'),dict(public=False),dict(point='no')):
            with self.assertRaises(ValueError):
                apply(self.db,dict(self.obj,pins={self.label:{**self.pin,**extra}}))
        with self.assertRaises(ValueError):
            apply(self.db,dict(self.obj,pins={'Random':self.pin}))
        for place in ('My House','The Oasis','123 Example','Swanson Beach Volleyball Complex'):
            full=place+', San Luis Obispo, California, USA'
            with self.assertRaises(ValueError):
                apply(self.db,dict(self.obj,games=[dict(self.obj['games'][0],place=full)],pins={full:self.pin}))
        self.assertEqual(public_courts(self.path),[])
        self.assertEqual(self.db.execute('SELECT location FROM games').fetchone()[0],'')
