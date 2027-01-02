"""Signed location edits for historical games in the site owner's stats database."""
import base64
import json
import time
from datetime import date

from game_locations import CATALOG, canonical_review_venue
import unicodedata
from public_courts import register_pin

# Public verifier only. The signing key stays in the owner's private Worker.
PUBLIC_KEY = 'eid09fbSQv52H8h_Trsi9tjzP2IErrS-4HSCi3YtmX4'
TABLES = {'doubles': 'games', 'other': 'other_games', 'vollis': 'vollis_games'}
STATES = CATALOG['states']


def verified_request(raw, signature):
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    verifier = Ed25519PublicKey.from_public_bytes(base64.urlsafe_b64decode(PUBLIC_KEY + '='))
    try:
        verifier.verify(base64.b64decode(signature, validate=True), raw)
    except (InvalidSignature, ValueError, TypeError):
        return None
    obj = json.loads(raw)
    if (obj.get('scope') != 'stats/locations/v1' or type(obj.get('at')) is not int
            or abs(time.time() - obj['at']) > 120):
        return None
    return obj


def allowed_place(label):
    return (isinstance(label, str) and 0 < len(label) <= 160
            and label == ' '.join(label.split()) and label.strip(' ,—-')
            and not any(c in '<>' or unicodedata.category(c) in ('Cc', 'Cs')
                        or unicodedata.bidirectional(c) in ('RLO', 'LRO', 'RLE', 'LRE', 'PDF', 'RLI', 'LRI', 'FSI', 'PDI')
                        for c in label))


def place_choices(conn):
    """Return labels only, from the shared stats tables and the KT venue list."""
    places = set()
    for table in TABLES.values():
        if 'location' not in {r[1] for r in conn.execute(f'PRAGMA table_info({table})')}:
            continue
        for (raw,) in conn.execute(f"SELECT DISTINCT location FROM {table} WHERE location IS NOT NULL"):
            label = ' '.join(str(raw).split())
            if allowed_place(label):
                places.add(canonical_review_venue(label))
    for venue in CATALOG['venues']:
        label = ', '.join([venue['place'], venue['town'], venue['state'], 'USA'])
        if allowed_place(label):
            places.add(canonical_review_venue(label))
    return sorted(places, key=str.casefold)


def validate(obj):
    kind, rev, games = obj['kind'], obj['revision'], obj['games']
    day = date.fromisoformat(obj['date'])
    if (kind not in TABLES or day.isoformat() != obj['date'] or day > date(2025, 12, 29)
            or type(rev) is not int or not 0 < rev < 2**53 or not 1 <= len(games) <= 32):
        raise ValueError
    pins = obj.get('pins', {})
    if not isinstance(pins, dict) or not set(pins).issubset(
            g['place'] for g in games if g.get('state') == 'place' and isinstance(g.get('place'), str)):
        raise ValueError
    ids = set()
    for g in games:
        if (type(g['id']) is not int or not 0 < g['id'] < 2**32 or g['id'] in ids
                or not isinstance(g['original'], str) or len(g['original']) > 256
                or not isinstance(g['state'], str)):
            raise ValueError
        if g['state'] == 'place':
            if not allowed_place(g.get('place')):
                raise ValueError
        elif 'place' in g or g['state'] != 'keep' and g['state'] not in STATES:
            raise ValueError
        ids.add(g['id'])


def destination(original, code):
    # A state confirmation must never replace a matching venue with a generic label.
    if code == 'keep':
        return original
    parts = [part.strip().casefold() for part in (original or '').split(',')]
    if parts[-1] in ('usa', 'us', 'united states'):
        parts.pop()
    if parts and parts[-1] in (code.casefold(), STATES[code].casefold()):
        return original
    return STATES[code] + ', USA'


def apply(conn, obj):
    """Lock before checking. Persist the last result for safe retries and undo."""
    validate(obj)
    kind, rev, day = obj['kind'], obj['revision'], obj['date']
    table = TABLES[kind]
    results = []
    with conn:
        conn.execute('BEGIN IMMEDIATE')
        # The signed owner request authorizes this location edit. Historical
        # scorekeeper attribution is optional and must remain unchanged.
        conn.execute('''CREATE TABLE IF NOT EXISTS location_review_versions (
            kind TEXT NOT NULL, game_id INTEGER NOT NULL, day TEXT NOT NULL,
            original TEXT, applied TEXT, revision INTEGER NOT NULL,
            PRIMARY KEY (kind, game_id))''')
        for g in obj['games']:
            gid = g['id']
            row = conn.execute(f'SELECT game_date, location FROM {table} WHERE id=?',
                               (gid,)).fetchone()
            if row is None or str(row[0])[:10] != day:
                results.append('changed')
                continue
            previous = conn.execute('''SELECT day,original,applied,revision
                FROM location_review_versions WHERE kind=? AND game_id=?''', (kind, gid)).fetchone()
            original = previous[1] if previous else row[1]
            if (canonical_review_venue(original or '') != canonical_review_venue(g['original']) or
                    previous and (day != previous[0] or row[1] != previous[2] or rev < previous[3])):
                results.append('changed')
                continue
            target = g['place'] if g['state'] == 'place' else destination(original, g['state'])
            target = canonical_review_venue(target)
            if previous and rev == previous[3] and target != previous[2]:
                results.append('changed')
                continue
            if g['state'] == 'place' and target in obj.get('pins', {}):
                register_pin(conn, target, obj['pins'][target])
            if target != row[1]:
                extra = ", updated_by='kyle'" if kind == 'doubles' else ''
                conn.execute(f"UPDATE {table} SET location=?, updated_at=datetime('now'){extra} WHERE id=?",
                             (target, gid))
                if conn.execute(f'SELECT location FROM {table} WHERE id=?', (gid,)).fetchone()[0] != target:
                    raise RuntimeError('State verification failed')
            conn.execute('''INSERT INTO location_review_versions
                (kind,game_id,day,original,applied,revision) VALUES(?,?,?,?,?,?)
                ON CONFLICT(kind,game_id) DO UPDATE SET applied=excluded.applied, revision=excluded.revision''',
                         (kind, gid, day, original, target, rev))
            results.append('kept' if target == canonical_review_venue(original) else 'applied')
    return results
