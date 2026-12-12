"""Kyle's standalone link page; deliberately absent from Stats navigation."""
import json
from pathlib import Path

from flask import make_response, url_for


def register_personal_links(app):
    @app.get('/links', strict_slashes=False)
    def personal_links():
        profile = json.loads((Path(app.root_path) / 'data/personal_links.json').read_text())
        site_url = (app.config.get('SITE_BASE_URL') or 'https://idynkydnk.pythonanywhere.com').rstrip('/')
        # No shared stats template or database-backed navigation is needed here.
        response = make_response(app.jinja_env.get_template('personal_links.html').render(
            profile=profile,
            page_url=site_url + url_for('personal_links'),
            share_image_url=site_url + url_for('static', filename=profile['share_image']),
        ))
        response.headers['Cache-Control'] = 'no-cache'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        return response
