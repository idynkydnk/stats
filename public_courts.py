"""Public playing fields the owner explicitly mapped. Never store player positions."""
from contextlib import closing
import math
import re
import sqlite3

from game_locations import CATALOG

PRIVATE = re.compile(r"\b(home|house|residence|private|apartment|airbnb|condo|backyard|villa)\b|^\d+\s", re.I)
RESERVED = {name.casefold() for v in CATALOG['venues'] for name in [v['place'], *v['aliases']]}


def register_pin(conn, label, pin):
    """Called inside the signed change transaction, after a successful game match."""
    parts = label.split(', ')
    if (not isinstance(pin, dict) or set(pin) != {'lat', 'lon', 'public'} or pin['public'] is not True
            or len(parts) not in (3, 4) or any(not p or ',' in p for p in parts)
            or PRIVATE.search(parts[0]) or parts[0].casefold() in RESERVED
            or (parts[-1] == 'USA' and (len(parts) != 4 or parts[2] not in CATALOG['states'].values()))):
        raise ValueError('Invalid public court')
    lat, lon = pin['lat'], pin['lon']
    if (any(type(n) not in (int,float) or not math.isfinite(n) for n in (lat, lon))
            or abs(lat) >= 90 or abs(lon) > 180 or (lat == lon == 0)):
        raise ValueError('Invalid court location')
    conn.execute('''CREATE TABLE IF NOT EXISTS public_game_courts
                    (label TEXT PRIMARY KEY COLLATE NOCASE, lat REAL NOT NULL, lon REAL NOT NULL)''')
    point = (round(lat, 6), round(lon, 6))
    conn.execute('INSERT OR IGNORE INTO public_game_courts VALUES(?,?,?)', (label, *point))
    if tuple(conn.execute('SELECT lat,lon FROM public_game_courts WHERE label=?', (label,)).fetchone()) != point:
        raise ValueError('A different pin already exists')


def public_courts(db_path):
    if not db_path:
        return []
    with closing(sqlite3.connect(db_path(), timeout=2)) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='public_game_courts'").fetchone():
            return []
        result = []
        for label, lat, lon in conn.execute('SELECT label,lat,lon FROM public_game_courts ORDER BY label'):
            parts = label.split(', ')
            if parts[0].casefold() not in RESERVED:
                result.append(dict(place=parts[0], town=parts[1], state=parts[2] if len(parts)==4 else '',
                                   country=parts[-1], aliases=[], bounds=[lat,lon,lat,lon]))
        return result
