from functools import wraps
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from flask import Flask, session

from game_locations import CATALOG, game_location
from nearby_venues import cell_id, make_index, register_nearby_venues
from private_accounts import PRIVATE_ENDPOINTS
from scripts import sync_private_venues


class NearbyVenueTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / 'venue_cells.json'
        env = patch('nearby_venues.VENUE_FILE', self.path)
        env.start()
        self.addCleanup(env.stop)
        self.app = Flask(__name__)
        self.app.secret_key = 'tests'
        self.client = self.app.test_client()

        def login_required(view):
            @wraps(view)
            def wrapped():
                if not session.get('username'):
                    return 'Sign in', 401
                return view()
            return wrapped

        register_nearby_venues(self.app, login_required)
        self.url = '/api/game-location/nearby'
        # Synthetic samples shared with JavaScript and Swift tests.
        self.name = 'Dan’s House'
        self.sample = (29.65, -82.34)
        self.cell = cell_id(*self.sample)
        self.index = make_index({self.name: self.sample})
        self.path.write_text(json.dumps(self.index))

    def sign_in(self):
        with self.client.session_transaction() as state:
            state['username'] = 'test'

    def test_signed_in_lookup_and_no_coordinate_response(self):
        self.assertIn('api_nearby_venue', PRIVATE_ENDPOINTS)
        self.assertEqual(self.cell, 'ad8aa1bf40807272de94d3d5e9ddd08ebb7d51f8e32a8bc88436dacca3467b1e')
        self.assertEqual(self.client.post(self.url, json={'cell': self.cell}).status_code, 401)
        self.sign_in()
        self.assertEqual(self.client.get(self.url).status_code, 405)
        for lat, lon, expected in [(29.65, -82.34, self.name), (29.6502, -82.34, self.name),
                                   (29.651, -82.34, None), (28.01, -82.77, None)]:
            response = self.client.post(self.url, json={'cell': cell_id(lat, lon)})
            self.assertEqual(response.json, {'place': expected})
            self.assertIn('no-store', response.headers['Cache-Control'])
        self.assertEqual(game_location("Dan's House, Gainesville"), 'Dan’s House, Gainesville, Florida, USA')
        self.assertEqual(game_location('Gainesville, Florida, USA'), 'Gainesville, Florida, USA')

    def test_bad_request_missing_data_and_throttling(self):
        self.sign_in()
        for value in [{'cell': [self.cell]}, {'cell': self.cell, 'latitude': 0}, {'cell': 'invalid'}, {}]:
            self.assertEqual(self.client.post(self.url, json=value).status_code, 400)
        with patch('nearby_venues.time.monotonic', return_value=10):
            for raw in ('garbage', json.dumps({self.cell: 'Unregistered address'}), None):
                if raw is None:
                    self.path.unlink()
                else:
                    self.path.write_text(raw)
                self.assertEqual(self.client.post(self.url, json={'cell': self.cell}).json, {'place': None})
            for _ in range(88):
                last = self.client.post(self.url, json={'cell': self.cell})
            self.assertEqual(last.status_code, 429)

    def test_one_matching_method_per_venue(self):
        for venue in CATALOG['venues']:
            self.assertEqual(len({'lookupArea', 'bounds', 'neighborhood'} & venue.keys()), 1)
            if 'lookupArea' in venue:
                s, w, n, e = venue['lookupArea']
                self.assertGreater(min(n-s, e-w), 0.1)
            elif 'neighborhood' in venue:
                s, w, n, e = venue['neighborhood']
                self.assertAlmostEqual(n-s, 0.01)
                self.assertAlmostEqual(e-w, 0.01)
                for edge in (s, w, n, e):
                    self.assertEqual(edge, round(edge, 2))
            else:
                self.assertEqual(len(venue['bounds']), 4)
        with self.assertRaises(ValueError):
            make_index({self.name: (0, 0)})

    def test_oasis_is_neighborhood_only(self):
        oasis = next(v for v in CATALOG['venues'] if v['place'] == 'The Oasis')
        self.assertEqual(set(oasis), {'place', 'town', 'state', 'aliases', 'neighborhood'})
        self.assertEqual(oasis['aliases'], [])
        with self.assertRaises(ValueError):
            sync_private_venues.validate(json.dumps({self.cell: 'The Oasis'}))
        self.path.write_text(json.dumps({self.cell: 'The Oasis'}))
        self.sign_in()
        self.assertEqual(self.client.post(self.url, json={'cell': self.cell}).json, {'place': None})

    def test_private_config_upload_verified_and_repeats_do_not_write(self):
        raw = self.path.read_bytes()
        with self.assertRaises(ValueError):
            sync_private_venues.validate(json.dumps({'street address': self.name}))
        with self.assertRaises(ValueError):
            sync_private_venues.validate(json.dumps({self.cell: 'Unregistered'}))
        with patch.dict(os.environ, STATS_VENUE_CELLS=raw.decode(),
                        PA_USERNAME='Idynkydnk', PA_API_TOKEN='test-only'), \
                patch.object(sync_private_venues, 'urlopen') as api:
            api.return_value.__enter__.return_value.read.side_effect = [b'{}', b'', raw, raw]
            sync_private_venues.main()
            sync_private_venues.main()
            requests = [call.args[0] for call in api.call_args_list]
            self.assertEqual([r.get_method() for r in requests], ['GET', 'POST', 'GET', 'GET'])
            self.assertIn(raw, requests[1].data)
            self.assertTrue(all(r.full_url.endswith('/stats/private_data/venue_cells.json') for r in requests))
