"""Read-only player pictures for personal AI recaps."""
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from flask import current_app, g, session

from account_stats_views import recap_authors_for_viewer
from player_identity import is_unknown_player, player_name_identity_key
from private_accounts import private_database


def _available_path(path):
    from player_functions import _normalize_player_photo_rel_path, player_photos_dir
    path = _normalize_player_photo_rel_path(path)
    if path and os.path.isfile(os.path.join(player_photos_dir(), os.path.basename(path))):
        return path
    return None


def _pictures(path, keys):
    from player_functions import _parse_face_photo_focus
    pictures = {}
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True)) as db:
        for name, photo, character, focus in db.execute('''
                SELECT full_name, photo_path, ai_image_path, face_photo_focus FROM players
                WHERE photo_path IS NOT NULL OR ai_image_path IS NOT NULL'''):
            key = player_name_identity_key(name)
            if key not in keys:
                continue
            photo, character = _available_path(photo), _available_path(character)
            if photo or character:
                x, y, z = _parse_face_photo_focus(focus)
                pictures[key] = dict(photo=photo, character=character, focus=dict(x=x, y=y, z=z))
    return pictures


def recap_picture_fallbacks(names):
    """Borrow only KT pictures for players with no usable personal picture."""
    own_path = private_database()
    if not own_path or not session.get('logged_in') or not names:
        return {}
    settings = current_app.extensions.get('stats_view_sources')
    if not settings or not g.get('private_account'):
        return {}
    # Roster, prompt and references can all ask for the same players. Never
    # carry a selection or a picture across requests or background jobs.
    keys = {name: player_name_identity_key(name) for name in names if name and not is_unknown_player(name)}
    roster = frozenset(keys.values())
    cache = g.setdefault('recap_picture_fallbacks', {})
    if roster not in cache:
        site_path, _ = settings
        shared = {}
        if 'kyle' in (recap_authors_for_viewer(site_path) or ()):
            missing = roster.difference(_pictures(own_path, roster))
            if missing:
                shared = _pictures(site_path, missing)
        cache[roster] = shared
    pictures = cache[roster]
    return {name: pictures[key] for name, key in keys.items() if key in pictures}
