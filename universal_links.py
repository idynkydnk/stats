"""Public iPhone link association for the Stats sharing host."""
from flask import jsonify
from year_in_review import REVIEW_PLACES


def association():
    # These are page families, never an opt-in for every path on the domain.
    pages = ('stats', 'games', 'vollis_stats', 'vollis_games', 'other_stats',
             'other_games', 'volleyball_stats')
    details = ('player', 'vollis_player', 'other_player', 'volleyball_player',
               'game_name_stats', 'single_game_stats', 'player_game_stats')
    indexes = ('ai-recaps', 'flyers', 'seasons', 'ai_summary', 'player_list', 'tournaments',
               '2026-in-review', '2026-in-review/mine', *(f'2026-in-review/{slug}' for slug in REVIEW_PLACES))
    components = [{'/': '/'}]
    for name in (*pages, *indexes):
        components.append({'/': '/' + name})
        components.append({'/': '/' + name + ('/*' if name in pages else '/')})
    components.extend({'/': f'/{name}/?*'} for name in details)
    # The first matching component wins. A trailing slash is fine, but
    # downloads, preview images, creation and management routes stay on the web.
    components.extend([{'/': '/seasons/new', 'exclude': True},
                       {'/': '/seasons/new/', 'exclude': True}])
    for name in ('recap', 'flyer', 'season/s', 'seasons'):
        components.append({'/': f'/{name}/*/?*', 'exclude': True})
        components.append({'/': f'/{name}/?*'})
    return {'applinks': {'details': [{
        'appIDs': ['GN4AJ735VL.com.kt.stats'],
        'components': components,
    }]}}


def register_universal_links(app):
    @app.get('/.well-known/apple-app-site-association')
    @app.get('/apple-app-site-association')
    def apple_app_site_association():
        response = jsonify(association())
        response.cache_control.public = True
        response.cache_control.max_age = 3600
        return response
