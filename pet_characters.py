"""Private pet references. A pet never becomes a player or a game participant."""
import base64
from contextlib import closing
import io
import re
import sqlite3
import unicodedata
import uuid

from flask import current_app, g, has_request_context, jsonify, request, session
from PIL import Image, ImageOps

import ai_auto_send_jobs as jobs


def _jpeg(data):
    """Normalize orientation, strip metadata, and bound stored reference sizes."""
    from content_safety import validate_content
    validate_content(image_bytes=data)
    try:
        with Image.open(io.BytesIO(data)) as source:
            image = ImageOps.exif_transpose(source)
            image.thumbnail((1536, 1536), Image.Resampling.LANCZOS)
            output = io.BytesIO()
            image.convert('RGB').save(output, 'JPEG', quality=90, optimize=True)
            return output.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError):
        raise ValueError('Choose a readable still photo of your pet.') from None


def _normalized(text):
    return ' '.join(unicodedata.normalize('NFC', text).split()).replace('’', "'")


def register_pet_characters(app, service):
    path = service._stats_db_path()
    app.config['PET_DATABASE'] = path
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute('''CREATE TABLE IF NOT EXISTS pet_characters (
            id TEXT PRIMARY KEY, username TEXT NOT NULL COLLATE NOCASE,
            name TEXT NOT NULL, name_key TEXT NOT NULL, photo BLOB NOT NULL,
            character BLOB, job_id INTEGER, UNIQUE(username, name_key))''')

    def library():
        with closing(sqlite3.connect(path)) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute('''SELECT p.id, p.name, p.character IS NOT NULL AS ready,
                    p.job_id, j.status, j.error
                FROM pet_characters p LEFT JOIN ai_auto_send_jobs j ON j.id=p.job_id
                WHERE p.username=? ORDER BY p.name_key''', (session['username'],))
            pets = [dict(row, ready=bool(row['ready'])) for row in rows]
        response = jsonify(pets=pets)
        response.headers['Cache-Control'] = 'private, no-store'
        return response

    @app.get('/api/pets')
    @service.api_login_required
    def api_pets():
        return library()

    @app.get('/api/pets/<pet_id>/picture')
    @service.api_login_required
    def api_pet_picture(pet_id):
        with closing(sqlite3.connect(path)) as conn:
            row = conn.execute('''SELECT COALESCE(character,photo) FROM pet_characters
                                  WHERE id=? AND username=?''', (pet_id, session['username'])).fetchone()
        if not row:
            return jsonify(error='Pet not found.'), 404
        return app.response_class(row[0], mimetype='image/jpeg',
                                  headers={'Cache-Control': 'private, no-store'})

    @app.delete('/api/pets/<pet_id>')
    @service.api_login_required
    def api_delete_pet(pet_id):
        with closing(sqlite3.connect(path)) as conn, conn:
            if not conn.execute('DELETE FROM pet_characters WHERE id=? AND username=?',
                                (pet_id, session['username'])).rowcount:
                return jsonify(error='Pet not found.'), 404
        return jsonify(success=True)

    @app.post('/api/pets')
    @app.post('/api/pets/<pet_id>/generate')
    @service.api_login_required
    def api_generate_pet(pet_id=None):
        username = session['username']
        upload = request.files.get('photo')
        name = _normalized(request.form.get('name', ''))
        if pet_id is None:
            if not re.fullmatch(r"[\w .'\-]{1,60}", name) or not any(c.isalnum() for c in name):
                return jsonify(error='Enter a pet name up to 60 characters long.'), 400
            if not upload:
                return jsonify(error='Choose a photo of your pet.'), 400
        try:
            photo = _jpeg(upload.read()) if upload else None
        except ValueError as error:
            return jsonify(error=str(error)), 400

        background = jobs.daemon_is_alive()
        with closing(sqlite3.connect(path, timeout=30)) as conn, conn:
            conn.execute('BEGIN IMMEDIATE')
            if pet_id is None:
                pet_id = uuid.uuid4().hex
                try:
                    conn.execute('''INSERT INTO pet_characters (id,username,name,name_key,photo)
                                    VALUES (?,?,?,?,?)''', (pet_id, username, name, name.casefold(), photo))
                except sqlite3.IntegrityError:
                    return jsonify(error='You already have a pet with this name. Choose another name or remake it.'), 409
            else:
                existing = conn.execute('''SELECT j.status FROM pet_characters p
                    LEFT JOIN ai_auto_send_jobs j ON j.id=p.job_id
                    WHERE p.id=? AND p.username=?''', (pet_id, username)).fetchone()
                if not existing:
                    return jsonify(error='Pet not found.'), 404
                if existing[0] in ('pending', 'running'):
                    return jsonify(error='This pet is already being created.'), 409
            # Publish the source and the job together. A remake keeps the previous
            # character available until its replacement succeeds.
            job_id = jobs.enqueue_pet_job(conn, username, pet_id, background)
            conn.execute('''UPDATE pet_characters SET job_id=?, photo=COALESCE(?,photo)
                            WHERE id=? AND username=?''', (job_id, photo, pet_id, username))
        if not background:
            run_pet_job(app, username, pet_id, job_id)
        return library()


def run_pet_job(app, username, pet_id, job_id):
    """Use the same account lock and provider safeguards as player creation."""
    from private_accounts import ai_account_context
    from email_content import generate_pet_character, require_ai_api_key
    path = app.config['PET_DATABASE']
    try:
        with ai_account_context(app, path, username):
            with closing(sqlite3.connect(path)) as conn:
                row = conn.execute('''SELECT name, photo FROM pet_characters
                    WHERE id=? AND username=? AND job_id=?''', (pet_id, username, job_id)).fetchone()
            if not row:
                raise ValueError('Pet was removed.')
            character = _jpeg(generate_pet_character(require_ai_api_key(), *row))
            with closing(sqlite3.connect(path)) as conn, conn:
                # A delete during generation must never restore an old pet.
                if not conn.execute('''UPDATE pet_characters SET character=?
                        WHERE id=? AND username=? AND job_id=?''',
                        (character, pet_id, username, job_id)).rowcount:
                    raise ValueError('Pet was removed.')
        jobs.complete_job(job_id, True, result_summary='Saved pet character')
    except Exception as error:
        app.logger.exception('Pet character generation failed')
        jobs.complete_job(job_id, False, error=str(error)[:300] if isinstance(error, ValueError)
                          else 'Could not create this pet character. Please try again.')


def mentioned_pets(text):
    """Match whole names in the creator's instructions, longest first, once each."""
    if not text or not has_request_context() or not current_app.config.get('PET_DATABASE'):
        return []
    owner = g.get('content_owner') or session.get('username')
    if not owner:
        return []
    with closing(sqlite3.connect(current_app.config['PET_DATABASE'])) as conn:
        names = dict(conn.execute('''SELECT name_key,name FROM pet_characters
            WHERE username=? AND character IS NOT NULL''', (owner,)))
        if not names:
            return []
        alternatives = '|'.join(re.escape(key) for key in sorted(names, key=len, reverse=True))
        matches = re.findall(r"(?<!\w)(?:" + alternatives + r")(?!\w)", _normalized(text).casefold())
        pets = []
        for key in dict.fromkeys(matches):
            row = conn.execute('''SELECT character FROM pet_characters
                WHERE username=? AND name_key=?''', (owner, key)).fetchone()
            if row and row[0]:
                pets.append((names[key], row[0]))
        return pets


def add_pet_references(parts, text):
    """Append after player images so every existing Image N stays accurate."""
    pets = mentioned_pets(text)
    if not pets:
        return parts
    refs = list(parts)
    index = sum(1 for part in refs if part.get('inline_data') or part.get('inlineData'))
    instructions = []
    for name, data in pets:
        index += 1
        line = (f'Image {index} is the pet "{name}". Include this animal once as a companion. '
                'Match its species, face, markings, colors, proportions and accessories. '
                'Keep it separate from the players. Give it no player stats, ranking or roster label.')
        instructions.append(line)
        refs.extend([{'text': line}, {
            'inline_data': {'mime_type': 'image/jpeg', 'data': base64.b64encode(data).decode('ascii')},
            'image_index': index, 'image_name': name, 'reference_kind': 'pet_character',
        }])
    for i, part in enumerate(refs):
        if part.get('text', '').startswith('IDENTITY LOCK'):
            refs[i] = dict(part, text=part['text'] + '\n' + '\n'.join(instructions))
            break
    else:
        # Recaps with saved characters have captions but no group identity map.
        refs.insert(0, {'text': 'IDENTITY LOCK — pet companions\n' + '\n'.join(instructions)})
    return refs
