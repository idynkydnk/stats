"""Match one foreground reading without serving a directory of private pins."""
import hashlib
import json
import math
from pathlib import Path
import re
import threading
import time

from flask import jsonify, request, session

from game_locations import CATALOG


# Same deployment path as scripts/sync_private_venues.py. This index is
# independent of the owner's account database.
VENUE_FILE = Path(__file__).resolve().parent / 'private_data' / 'venue_cells.json'


def cell_id(latitude, longitude):
    # Same signed grid as the two clients. Floor matters west of Greenwich.
    key = f'stats-venue-v1/{math.floor(latitude * 5000)}/{math.floor(longitude * 5000)}'
    return hashlib.sha256(key.encode('ascii')).hexdigest()


def make_index(points):
    """Build the private index offline. Never ship it in either client."""
    areas = {v['place']: v['lookupArea'] for v in CATALOG['venues'] if 'lookupArea' in v}
    nearest = {}
    for place, (lat, lon) in points.items():
        south, west, north, east = areas[place]
        if not (south <= lat <= north and west <= lon <= east):
            raise ValueError('Point outside the registered town')
        # Each cell is about 22 by 19 m in Florida. Keep only cells with
        # centres within 45 m, resolving overlaps by distance.
        for i in range(-4, 5):
            for j in range(-4, 5):
                y = (math.floor(lat * 5000) + i + 0.5) / 5000
                x = (math.floor(lon * 5000) + j + 0.5) / 5000
                distance = 111320 * math.hypot(y - lat, (x - lon) * math.cos(math.radians(lat)))
                key = cell_id(y, x)
                if distance <= 45 and (key not in nearest or distance < nearest[key][0]):
                    nearest[key] = (distance, place)
    return {key: entry[1] for key, entry in nearest.items()}


def match(cell):
    # A cell code is sensitive even without coordinates. Keep the small
    # allowlist outside git and restrict answers to registered names.
    try:
        entries = json.loads(VENUE_FILE.read_text(encoding='utf8'))
    except (OSError, ValueError):
        return None
    if isinstance(entries, dict):
        return next((v['place'] for v in CATALOG['venues']
                     if 'lookupArea' in v and v['place'] == entries.get(cell)), None)


def register_nearby_venues(app, require_login, db_path=None):
    from public_courts import public_courts

    def additions():
        return public_courts(db_path)

    app.jinja_env.globals['added_public_courts'] = additions

    @app.get('/api/game-location/public-courts')
    def public_court_catalog():
        # Never include homes, private matching areas, or a user's game history.
        courts = [v for v in CATALOG['venues'] if 'bounds' in v] + additions()
        return jsonify(venues=courts, states=CATALOG['states'], mapCredit=CATALOG['mapCredit']), 200, {
            'Cache-Control': 'public, max-age=120'}


    # Limit probes per account and IP without recording the requested cells.
    counts = {}
    lock = threading.Lock()

    @app.post('/api/game-location/nearby')
    @require_login
    def api_nearby_venue():
        def reply(place=None, status=200):
            return jsonify(place=place), status, {'Cache-Control': 'private, no-store'}

        if not request.is_json or not 0 < (request.content_length or 0) <= 256:
            return reply(status=400)
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or set(data) != {'cell'}:
            return reply(status=400)
        cell = data['cell']
        if not isinstance(cell, str) or not re.fullmatch('[0-9a-f]{64}', cell):
            return reply(status=400)
        user = session.get('username')
        if not user:
            return reply(status=401)
        window = int(time.monotonic() // 3600)
        ip = request.headers.get('X-Real-IP') or request.remote_addr
        with lock:
            if counts.get('window') != window:
                counts.clear()
                counts['window'] = window
            for key, cap in [(('user', user.casefold()), 90), (('ip', ip), 300)]:
                counts[key] = counts.get(key, 0) + 1
                if counts[key] > cap:
                    return reply(status=429)
        return reply(match(cell))
