"""Add current season standings to a recap without saving them in its public files."""
import json

from bs4 import BeautifulSoup
from flask import current_app

from account_names import is_tyler_account
from admin_functions import get_site_user
from ai_summary_games import recap_game_keys
from season_visuals import season_date


def _matching_seasons(recap, *, public_only):
    access = current_app.extensions.get('season_access')
    owner = (recap.get('username') or '').strip()
    if not access or not owner:
        return []
    try:
        ids = json.loads(recap.get('game_ids_json') or '[]')
        if not isinstance(ids, list) or not ids:
            return []
        keys = recap_game_keys(recap.get('game_type') or 'doubles', ids)
    except (TypeError, ValueError):
        return []
    if not is_tyler_account(owner, get_site_user(owner)):
        return []
    return access['recap_results'](owner, keys, public_only=public_only)


def _plain_standings(seasons):
    lines = []
    for season in seasons:
        dates = f"{season_date(season['start_date'])} – {season_date(season['end_date'])}"
        lines.extend(['', f"SEASON STATS · {season['name']}", dates])
        for group in season['groups']:
            count = group['game_count']
            lines.append(f"{group['title']} · {count} game{'s' if count != 1 else ''}")
            for rank, player in enumerate(group['stats'] + group['rare_stats'], 1):
                label = f"{rank}. " if player['qualified'] else ''
                record = f"{player['wins']}–{player['losses']}"
                if player['ties']:
                    record += f"–{player['ties']} (W–L–T)"
                line = f"{label}{player['name']} · {record} · {player['win_pct']:.0%}"
                if player['rating'] is not None:
                    line += f" · Rating {player['rating']:.2f}"
                if player['games_needed']:
                    line += f" · {player['games_needed']} more to qualify"
                lines.append(line)
    return '\n'.join(lines)


def recap_with_season_stats(recap, *, email=False):
    """Recheck access when opening a share link or sending a delayed email."""
    try:
        seasons = _matching_seasons(recap, public_only=email)
        if not seasons:
            return recap

        from email_content import SITE_BASE_URL, plain_text_fallback_from_html
        base = (current_app.config.get('SITE_BASE_URL') or SITE_BASE_URL).rstrip('/') if email else ''
        template = current_app.jinja_env.get_template('partials/recap_seasons.html')
        cards = BeautifulSoup(template.render(seasons=seasons, email=email, base=base), 'html.parser')
        html = recap.get('html_body') or ''
        soup = BeautifulSoup(html, 'html.parser')
        if email and soup.head:
            soup.head.append(cards.style.extract())
        footer = soup.select_one('.container .footer')
        if footer:
            footer.insert_before(cards)
        else:
            (soup.select_one('.container') or soup.body or soup).append(cards)
        result = dict(recap, html_body=str(soup))
        if email:
            text = recap.get('plain_text_body') or plain_text_fallback_from_html(html)
            result['plain_text_body'] = text.rstrip() + '\n' + _plain_standings(seasons)
        return result
    except Exception:
        # Missing historical data or an unavailable season must leave the recap usable.
        current_app.logger.exception('Could not add season standings to recap %s', recap.get('share_id'))
        return recap
