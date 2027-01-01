# Load local overrides before email_content reads the OpenAI models at import time.
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass  # PythonAnywhere can supply the environment through WSGI.

from mobile_game_sync import idempotent_game, local_game_snapshot
from flask import Flask, render_template, request, url_for, flash, get_flashed_messages, redirect, session, jsonify, make_response, send_from_directory, abort
from werkzeug.security import check_password_hash
# Flask-Caching is optional - the custom caching in stat_functions.py will still work
try:
    from flask_caching import Cache
    FLASK_CACHING_AVAILABLE = True
except ImportError:
    FLASK_CACHING_AVAILABLE = False
from flask_mail import Mail, Message
from database_functions import *
from stat_functions import *
from stat_functions import clear_stats_cache
from datetime import datetime, date, timedelta
from zoneinfo import ZoneInfo
from time_display import stats_today
from year_in_review import REVIEW_PLACES, featured as review_featured, year_in_review
from personal_review import personal_year_in_review
from vollis_functions import *
from other_functions import *
from game_ratings import attach_other_ratings, vollis_ratings
from kob_functions import update_kobs
from player_identity import unique_player_names
from player_suggestions import entry_player_names
from email_content import (
    active_ai_provider,
    ai_api_key_error_message,
    build_doubles_email_payload,
    build_vollis_email_payload,
    build_other_email_payload,
    write_game_recap,
    email_html_for_inline_preview,
    recap_html_for_page,
    replace_recap_hero_image,
    personalize_ai_email_content,
    plain_text_fallback_from_html,
    image_mode_label,
    _normalize_image_mode,
    _try_generate_email_hero_image,
    EMAIL_PLACEHOLDER,
    SITE_BASE_URL as EMAIL_SITE_BASE_URL,
)
from doubles_division import active_doubles_division, entry_division, DIVISIONS, STATS_ENDPOINTS as DOUBLES_STATS_ENDPOINTS
from stats_location_filter import STATS_ENDPOINTS, active_location_filter
import admin_functions as adminfx
import ai_auto_send_jobs as ai_jobs
import recap_subscriptions
import recap_email_queue
import os
import subprocess
import sqlite3
import secrets
import urllib.parse
import hashlib
import json
import re
import threading
import time
import random

from game_locations import CATALOG as GAME_LOCATION_CATALOG

app = Flask(__name__)
app.jinja_env.globals['game_location_catalog'] = GAME_LOCATION_CATALOG
from stats_date_filter import register_stats_date_filter
register_stats_date_filter(app)
from asset_delivery import register_asset_delivery
register_asset_delivery(app)
from image_previews import register_image_previews
register_image_previews(app)
from performance_metrics import register_performance
register_performance(app, lambda: bool(session.get('logged_in') and is_admin()))
# SECRET_KEY comes from the environment (.env locally, WSGI file on PythonAnywhere).
# Fallback is a random key per process: the app still runs, but session cookies reset
# on each restart until SECRET_KEY is set. Remember-me tokens live in the DB and survive.
app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY') or secrets.token_hex(32)
# Stay logged in across browser closes (session cookie lives 90 days when permanent)
app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(days=90)

# Cache configuration - cache expensive calculations for 5 minutes
# Flask-Caching is optional - stat_functions.py has its own caching that works without it
if FLASK_CACHING_AVAILABLE:
    app.config['CACHE_TYPE'] = 'SimpleCache'
    app.config['CACHE_DEFAULT_TIMEOUT'] = 300  # 5 minutes
    cache = Cache(app)

# Email configuration
app.config['MAIL_SERVER'] = os.environ.get('MAIL_SERVER', 'smtp.gmail.com')
app.config['MAIL_PORT'] = int(os.environ.get('MAIL_PORT', 587))
app.config['MAIL_USE_TLS'] = os.environ.get('MAIL_USE_TLS', 'True') == 'True'
app.config['MAIL_USERNAME'] = os.environ.get('MAIL_USERNAME', '')
app.config['MAIL_PASSWORD'] = os.environ.get('MAIL_PASSWORD', '')
app.config['MAIL_DEFAULT_SENDER'] = os.environ.get('MAIL_DEFAULT_SENDER', 'noreply@stats.com')
app.config['AI_EMAIL_COPY_TO'] = os.environ.get('AI_EMAIL_COPY_TO', 'idynkydnk@gmail.com')
app.config['AI_EMAIL_REPLY_TO'] = (
    os.environ.get('AI_EMAIL_REPLY_TO', '').strip()
    or os.environ.get('AI_EMAIL_COPY_TO', 'idynkydnk@gmail.com').split(',')[0].strip()
)
app.config['SITE_BASE_URL'] = os.environ.get('SITE_BASE_URL', EMAIL_SITE_BASE_URL)

mail = Mail(app)


class InlineImageMessage(Message):
    """Flask-Mail Message that uses multipart/related for inline images.

    Flask-Mail nests inline CID images as siblings of multipart/alternative
    inside multipart/mixed. Mobile clients (Gmail iOS, Apple Mail iOS) often
    fail to resolve cid: references in that layout; desktop clients are more
    forgiving. Restructuring to multipart/related fixes mobile rendering.
    """

    def _message(self):
        msg = super()._message()
        return _restructure_inline_image_mime(msg)


def _restructure_inline_image_mime(msg):
    """Move inline image parts under multipart/related with the HTML body."""
    from email.mime.multipart import MIMEMultipart

    if not hasattr(msg, 'get_payload'):
        return msg

    parts = msg.get_payload()
    if not isinstance(parts, list) or len(parts) < 2:
        return msg

    alternative_parts = []
    inline_parts = []
    attachment_parts = []

    for part in parts:
        disposition = (part.get('Content-Disposition') or '').lower()
        if part.get_content_type() == 'multipart/alternative':
            alternative_parts.append(part)
        elif disposition.startswith('inline'):
            inline_parts.append(part)
        else:
            attachment_parts.append(part)

    if not inline_parts:
        return msg

    if attachment_parts:
        outer = MIMEMultipart('mixed')
        related = MIMEMultipart('related')
        for part in alternative_parts + inline_parts:
            related.attach(part)
        outer.attach(related)
        for part in attachment_parts:
            outer.attach(part)
        new_root = outer
    else:
        related = MIMEMultipart('related')
        for part in alternative_parts + inline_parts:
            related.attach(part)
        new_root = related

    for key, value in msg.items():
        if key not in new_root:
            new_root[key] = value
    return new_root


def _ai_email_copy_addresses():
    addrs = set()
    for raw in (app.config.get('AI_EMAIL_COPY_TO') or '').replace(',', ' ').replace(';', ' ').split():
        addr = raw.strip()
        if addr and '@' in addr:
            addrs.add(addr)
    return addrs


def _filter_ai_email_opt_outs(recipients):
    """Skip players who unsubscribed; always keep configured copy addresses."""
    copy_addrs = _ai_email_copy_addresses()
    cur = set_cur()
    out = []
    for addr in recipients:
        if addr in copy_addrs:
            out.append(addr)
            continue
        cur.execute("SELECT notes FROM players WHERE email = ? COLLATE NOCASE", (addr,))
        row = cur.fetchone()
        if row and 'AI_EMAILS_OPT_OUT' in (row[0] or ''):
            continue
        out.append(addr)
    return out


def _hero_image_path_from_url(hero_image_url, hero_image_path=None):
    if hero_image_path and os.path.isfile(hero_image_path):
        return hero_image_path
    if not hero_image_url:
        return None
    marker = '/static/email_images/'
    if marker not in hero_image_url:
        return None
    filename = hero_image_url.split(marker, 1)[1].split('?', 1)[0]
    base = os.path.dirname(os.path.abspath(__file__))
    path = os.path.join(base, 'static', 'email_images', filename)
    return path if os.path.isfile(path) else None


def _hero_mime_type(path):
    ext = os.path.splitext(path)[1].lower()
    return {
        '.jpg': 'image/jpeg',
        '.jpeg': 'image/jpeg',
        '.png': 'image/png',
        '.gif': 'image/gif',
    }.get(ext, 'image/png')


def build_ai_summary_message(subject, html_body, plain_text_body, to_addr,
                             hero_image_url=None, hero_image_path=None):
    from email_content import HERO_IMAGE_CID
    from urllib.parse import quote

    hero_path = _hero_image_path_from_url(hero_image_url, hero_image_path)
    html, body = personalize_ai_email_content(
        html_body,
        plain_text_body,
        to_addr,
        hero_image_url=hero_image_url,
        embed_hero=bool(hero_path),
    )
    if not (body or '').strip():
        body = plain_text_fallback_from_html(html) or 'Your game recap is in the HTML version of this email.'

    msg = InlineImageMessage(subject=subject, recipients=[to_addr])
    msg.html = html if html.strip() else '<p>No content.</p>'
    msg.body = body

    reply_to = (app.config.get('AI_EMAIL_REPLY_TO') or '').strip()
    if reply_to:
        msg.reply_to = reply_to

    email_param = quote(to_addr.strip(), safe='')
    site_base = app.config.get('SITE_BASE_URL') or EMAIL_SITE_BASE_URL
    unsub_url = f'{site_base}/opt_out_ai_emails?email={email_param}'
    msg.extra_headers = {
        'List-Unsubscribe': f'<{unsub_url}>',
        'List-Unsubscribe-Post': 'List-Unsubscribe=One-Click',
    }

    if hero_path:
        ext = os.path.splitext(hero_path)[1] or '.png'
        with open(hero_path, 'rb') as fp:
            data = fp.read()
        msg.attach(
            f'hero{ext}',
            _hero_mime_type(hero_path),
            data,
            'inline',
            headers={'Content-ID': f'<{HERO_IMAGE_CID}>'},
        )
    return msg


def _ai_email_public_recipients(recipients):
    """Recipients shown in send counts.

    Called before copy addresses are appended. A configured copy address
    already in recipients is a player in the game and should be counted;
    copy-only adds happen later via extend_ai_email_recipients.
    """
    return list(recipients)


def _ai_email_public_sent_count(public_recipients, errors):
    """Successful sends among public recipients only."""
    failed = set()
    for err in errors:
        for addr in public_recipients:
            if err.startswith(f'{addr}:'):
                failed.add(addr)
                break
    return len(public_recipients) - len(failed)


def send_ai_summary_messages(subject, html_body, plain_text_body, recipients,
                             hero_image_url=None, hero_image_path=None):
    recipients = _filter_ai_email_opt_outs(recipients)
    public_recipients = _ai_email_public_recipients(recipients)
    all_recipients = extend_ai_email_recipients(recipients)
    if not all_recipients:
        return 0, ['No recipients after filtering opt-outs.']
    messages = [
        build_ai_summary_message(
            subject,
            html_body,
            plain_text_body,
            to_addr,
            hero_image_url=hero_image_url,
            hero_image_path=hero_image_path,
        )
        for to_addr in all_recipients
    ]
    _, errors = send_messages_with_retry(messages)
    return _ai_email_public_sent_count(public_recipients, errors), errors


def extend_ai_email_recipients(recipients):
    """Append configured copy address(es) to every AI summary send."""
    out = list(recipients)
    for raw in (app.config.get('AI_EMAIL_COPY_TO') or '').replace(',', ' ').replace(';', ' ').split():
        addr = raw.strip()
        if addr and '@' in addr and addr not in out:
            out.append(addr)
    return out


def send_messages_with_retry(messages, max_attempts=3):
    """Send email messages over a single SMTP connection, retrying transient failures.

    PythonAnywhere's outbound network intermittently fails with errors like
    '[Errno 101] Network is unreachable' or timeouts; a retry a moment later
    almost always succeeds. Opening one connection for the whole batch (instead
    of one per recipient) also avoids repeated connects, which is where that
    error is raised. Permanent failures (refused recipients) are not retried.

    Returns (sent_count, errors) where errors is a list of 'recipient: error'
    strings for messages that could not be sent.
    """
    import smtplib
    import socket
    import time as _time
    from contextlib import contextmanager

    @contextmanager
    def prefer_ipv4():
        """Sort IPv4 results first in DNS lookups while connecting.

        '[Errno 101] Network is unreachable' usually means the resolver returned
        an IPv6 address first and the server has no IPv6 route. IPv6 results are
        kept as a fallback, just tried last.
        """
        original = socket.getaddrinfo

        def ipv4_first(*args, **kwargs):
            results = original(*args, **kwargs)
            return sorted(results, key=lambda r: 0 if r[0] == socket.AF_INET else 1)

        socket.getaddrinfo = ipv4_first
        try:
            yield
        finally:
            socket.getaddrinfo = original

    pending = list(messages)
    last_error = {}  # id(msg) -> (msg, error string)
    sent = 0

    for attempt in range(1, max_attempts + 1):
        if not pending:
            break
        if attempt > 1:
            _time.sleep(2 * (attempt - 1))
        try:
            with prefer_ipv4(), mail.connect() as conn:
                remaining = []
                for msg in pending:
                    try:
                        conn.send(msg)
                        sent += 1
                        last_error.pop(id(msg), None)
                    except smtplib.SMTPRecipientsRefused as e:
                        # Permanent: bad recipient, don't retry
                        last_error[id(msg)] = (msg, str(e))
                    except Exception as e:
                        # Transient (broken connection etc.): retry next attempt
                        last_error[id(msg)] = (msg, str(e))
                        remaining.append(msg)
                pending = remaining
        except Exception as e:
            # Could not even connect; keep the whole batch for the next attempt
            for msg in pending:
                last_error[id(msg)] = (msg, str(e))

    errors = []
    for msg, err in last_error.values():
        to = ', '.join(msg.recipients or ['(unknown)'])
        errors.append(f'{to}: {err}')
    return sent, errors


def _ai_image_log_note(payload):
    """Short illustration note for activity log entries."""
    mode = _normalize_image_mode(payload.get('image_mode'))
    if mode == 'none':
        return ' (text only)'
    if payload.get('hero_image_url'):
        return f' ({image_mode_label(mode)})'
    if payload.get('hero_image_error'):
        return f' (image failed: {payload["hero_image_error"][:120]})'
    return ''


def _ai_summary_header_label(game_type):
    type_labels = {'doubles': 'Doubles', 'vollis': 'Vollis', 'other': 'Other'}
    return type_labels.get(game_type, 'Doubles')


def _render_ai_summary_preview_page(
    game_type,
    subject,
    email_html,
    plain_text_body,
    players,
    players_without_email,
    selected_game_ids,
    hero_image_url='',
    hero_image_path='',
    hero_image_error='',
    image_mode='none',
    illustration_note='',
    solo_images=None,
    checked_emails=None,
    additional_emails_value='',
):
    """Render the AI summary preview page (used after generation and after send failures)."""
    selected_game_ids = [str(gid) for gid in (selected_game_ids or [])]
    can_send = len(players) > 0 or bool(additional_emails_value.strip())
    template_ctx = {
        'game_type': game_type,
        'header_title': f"{_ai_summary_header_label(game_type)} AI Summary Preview",
        'subject': subject or '',
        'email_html': email_html or '',
        'plain_text_body': plain_text_body or '',
        'email_preview_html': email_html_for_inline_preview(email_html or ''),
        'hero_image_url': hero_image_url or '',
        'hero_image_path': hero_image_path or '',
        'hero_image_error': hero_image_error or '',
        'image_mode': _normalize_image_mode(image_mode),
        'illustration_note': illustration_note or '',
        'solo_images': solo_images or [],
        'players': players or [],
        'players_without_email': players_without_email or [],
        'selected_game_ids_json': json.dumps(selected_game_ids),
        'selected_game_ids': selected_game_ids,
        'send_url': url_for('generate_and_email_today'),
        'back_url': url_for('ai_summary'),
        'can_send': can_send,
        'additional_emails_value': additional_emails_value or '',
    }
    if checked_emails is not None:
        template_ctx['checked_emails'] = set(checked_emails)
    return render_template('preview_ai_summary.html', **template_ctx)


def _parse_solo_images_json(raw):
    try:
        data = json.loads(raw or '[]')
        return data if isinstance(data, list) else []
    except (json.JSONDecodeError, TypeError):
        return []


def _ai_summary_preview_from_form(form):
    """Rebuild preview page context from the send-email form (preserves generated content)."""
    players = []
    players_without_email = []
    try:
        players = json.loads(form.get('players_json') or '[]')
    except (json.JSONDecodeError, TypeError):
        pass
    try:
        players_without_email = json.loads(form.get('players_without_email_json') or '[]')
    except (json.JSONDecodeError, TypeError):
        pass
    return {
        'game_type': form.get('game_type') or 'doubles',
        'subject': form.get('subject') or 'Vball Summary',
        'email_html': form.get('email_html') or '',
        'plain_text_body': form.get('plain_text_body') or '',
        'players': players,
        'players_without_email': players_without_email,
        'selected_game_ids': form.getlist('selected_game_ids'),
        'hero_image_url': form.get('hero_image_url') or '',
        'hero_image_path': form.get('hero_image_path') or '',
        'hero_image_error': form.get('hero_image_error') or '',
        'image_mode': form.get('image_mode') or 'none',
        'illustration_note': form.get('illustration_note') or '',
        'solo_images': _parse_solo_images_json(form.get('solo_images_json')),
        'checked_emails': form.getlist('recipient_emails'),
        'additional_emails_value': form.get('additional_emails') or '',
    }


def _build_ai_summary_payload(
    game_type, selected_game_ids, prompt_style, custom_prompt, image_mode='none',
    image_details='', illustration_players=None,
):
    """Build AI email payload for doubles, vollis, or other games."""
    kwargs = {
        'prompt_style': prompt_style,
        'custom_prompt': custom_prompt,
        'image_mode': image_mode,
        'image_details': image_details,
        'illustration_players': illustration_players,
    }
    if game_type == 'vollis':
        return build_vollis_email_payload(selected_game_ids, **kwargs)
    if game_type == 'other':
        return build_other_email_payload(selected_game_ids, **kwargs)
    return build_doubles_email_payload(selected_game_ids, **kwargs)


def _refresh_instagram_slides(share_id, html_body='', plain_text_body='', subject='',
                              hero_image_url='', force=True):
    """Build (or rebuild) the 4 Instagram carousel JPEGs for a published recap."""
    from email_content import ensure_instagram_slides

    try:
        return ensure_instagram_slides(
            share_id,
            html_body or '',
            plain_text_body=plain_text_body or '',
            subject=subject or '',
            hero_image_url=hero_image_url or '',
            force=force,
        )
    except Exception:
        app.logger.exception('Instagram slide generation failed for /recap/%s/', share_id)
        return []


def _email_published_recap(share_id, payload, username):
    """Email the latest saved recap after its waiting period."""
    from html import escape
    from recap_seasons import recap_with_season_stats
    import re

    try:
        recipients = recap_subscriptions.recipients([])
        if not recipients:
            return True
        share_url = _absolute_site_url(f'/recap/{share_id}/')
        subject = payload.get('subject') or 'New AI recap'
        if not (payload.get('html_body') or '').strip():
            escaped_text = escape((payload.get('plain_text_body') or '').strip()).replace('\n', '<br>')
            payload = dict(payload, html_body=f'<h1>{escape(subject)}</h1><p>{escaped_text}</p>')
        payload = recap_with_season_stats(payload, email=True)
        html_body = payload['html_body']
        plain_text_body = (payload.get('plain_text_body') or '').strip() or plain_text_fallback_from_html(html_body)
        footer = (
            f'<p><a href="{escape(share_url, quote=True)}">View the recap online</a>.</p>'
            '<p>You received this because you subscribed to AI recaps. '
            f'<a href="{escape(_absolute_site_url("/opt_out_ai_emails"), quote=True)}?email={EMAIL_PLACEHOLDER}">Unsubscribe</a>.</p>'
        )
        # Generated recaps are full HTML documents; keep the footer inside the body.
        closing_body = re.search(r'</body\s*>', html_body, re.IGNORECASE)
        if closing_body:
            html_body = html_body[:closing_body.start()] + footer + html_body[closing_body.start():]
        else:
            html_body += footer
        plain_text_body += (
            f'\n\nView the recap online: {share_url}\n\n'
            'You received this because you subscribed to AI recaps.\n'
            f'Unsubscribe: {_absolute_site_url("/opt_out_ai_emails")}?email={EMAIL_PLACEHOLDER}'
        )
        messages = [build_ai_summary_message(
                        subject, html_body, plain_text_body, address,
                        hero_image_url=payload.get('hero_image_url'),
                        hero_image_path=payload.get('hero_image_path'))
                    for address in recipients]
        sent, errors = send_messages_with_retry(messages)
        log_activity(
            'AI recap subscriber email failed' if errors else 'Sent AI recap to subscribers',
            target=share_id,
            summary=f'Sent to {sent} subscriber(s); {len(errors)} failed.'
                    + (f' {"; ".join(errors)[:200]}' if errors else ''),
            username=username,
        )
        return not errors
    except Exception:
        app.logger.exception('Subscriber email failed for published recap %s', share_id)
        log_activity('AI recap subscriber email failed', target=share_id,
                     summary='The recap was published, but subscriber email could not be sent.',
                     username=username)
        return False


def send_due_recap_email():
    """Send one due subscriber email, loading current content at send time."""
    share_id = recap_email_queue.claim_due()
    if not share_id:
        return False
    try:
        with app.app_context():
            payload = adminfx.get_ai_recap_page(share_id)
            if not payload:
                recap_email_queue.finish(share_id, 'cancelled')
                return True
            success = _email_published_recap(
                share_id, payload, payload.get('username') or 'unknown')
            recap_email_queue.finish(share_id, 'sent' if success else 'failed')
    except Exception:
        recap_email_queue.finish(share_id, 'failed')
        app.logger.exception('Delayed subscriber email failed for recap %s', share_id)
    return True


def _publish_ai_recap(payload, prompt_style, custom_prompt, game_ids, username=None):
    """Save a generated AI recap as a public shareable page."""
    from ai_library import library_lock
    with library_lock():
        illustration_meta = payload.get('illustration_meta') or {}
        solo_images = illustration_meta.get('solo_images') or []
        scene_prompt = (illustration_meta.get('scene_prompt') or '').strip()
        illustrated_players = illustration_meta.get('illustrated_players') or []
        style_instructions = (payload.get('style_instructions') or '').strip()
        # Prefer the resolved style for later remakes; fall back to the typed custom prompt.
        saved_custom = style_instructions or (custom_prompt or '').strip()
        share_id = secrets.token_urlsafe(9)
        while adminfx.get_ai_recap_page(share_id):
            share_id = secrets.token_urlsafe(9)
        html_body = payload.get('html_body') or ''
        plain_text_body = payload.get('plain_text_body') or ''
        subject = payload.get('subject') or ''
        hero_image_url = payload.get('hero_image_url') or ''
        adminfx.insert_ai_recap_page(
            share_id=share_id,
            username=username or session.get('username') or 'unknown',
            game_type=payload.get('game_type') or 'doubles',
            subject=subject,
            html_body=html_body,
            plain_text_body=plain_text_body,
            hero_image_url=hero_image_url,
            hero_image_error=payload.get('hero_image_error') or '',
            game_ids_json=json.dumps(list(game_ids), default=str) if game_ids else '[]',
            prompt_style=prompt_style or '',
            custom_prompt=saved_custom,
            style_instructions=style_instructions,
            solo_images_json=json.dumps(solo_images) if solo_images else '',
            image_details=payload.get('image_details') or '',
            image_mode=payload.get('image_mode') or 'none',
            scene_prompt=scene_prompt,
            illustrated_players_json=json.dumps(illustrated_players) if illustrated_players else '',
        )
        _refresh_instagram_slides(
            share_id,
            html_body=html_body,
            plain_text_body=plain_text_body,
            subject=subject,
            hero_image_url=hero_image_url,
            force=True,
        )
        recap_email_queue.schedule(
            share_id, username or session.get('username') or 'unknown',
            payload.get('game_type') or 'doubles', game_ids)
        from ai_library import after_publish
        after_publish('recap', share_id)
        return share_id


def _load_games_and_players_for_recap(game_type, game_ids, include_weather=False):
    """Load selected games, players, game name, and location for a recap image."""
    from email_content import _summary_location_from_rows
    if game_type == 'other' and any(':' in str(value) for value in game_ids):
        from ai_summary_games import load_mixed_recap_rows
        from other_functions import readable_games_data, all_other_players
        from database_functions import create_connection
        conn = create_connection('/home/Idynkydnk/stats/stats.db') or create_connection('stats.db')
        try:
            rows = load_mixed_recap_rows(conn, game_ids, session.get('username', ''))
        finally:
            conn.close()
        games = readable_games_data(rows)
        names = ', '.join(sorted({g['game_name'] for g in games if g.get('game_name')}))
        result = (games, set(all_other_players(games)), names, _summary_location_from_rows(rows))
        return result + (rows,) if include_weather else result
    ids = [int(gid) for gid in game_ids]
    if not ids:
        raise ValueError('No games saved for this recap.')
    placeholders = ','.join('?' * len(ids))

    if game_type == 'vollis':
        from vollis_functions import convert_vollis_ampm
        from database_functions import create_connection
        conn = create_connection('/home/Idynkydnk/stats/stats.db') or create_connection('stats.db')
        cur = conn.cursor()
        cur.execute(
            f'SELECT * FROM vollis_games WHERE id IN ({placeholders}) ORDER BY game_date DESC',
            ids,
        )
        column_names = [column[0] for column in (cur.description or [])]
        raw_games = cur.fetchall()
        location = _summary_location_from_rows(raw_games, column_names)
        games = convert_vollis_ampm(raw_games)
        conn.close()
        players = set()
        for game in games:
            for name in (game[2], game[4]):
                if name and str(name).strip():
                    players.add(name)
        result = (games, players, None, location)
        return result + ([dict(zip(column_names, row)) for row in raw_games],) if include_weather else result

    if game_type == 'other':
        from other_functions import readable_games_data, _is_valid_player_name
        from database_functions import create_connection
        import sqlite3 as _sqlite3
        conn = create_connection('/home/Idynkydnk/stats/stats.db') or create_connection('stats.db')
        conn.row_factory = _sqlite3.Row
        cur = conn.cursor()
        cur.execute(
            f'SELECT * FROM other_games WHERE id IN ({placeholders}) ORDER BY game_date DESC',
            ids,
        )
        raw_games = cur.fetchall()
        location = _summary_location_from_rows(raw_games)
        games = readable_games_data(raw_games)
        conn.close()
        players = set()
        game_names = set()
        for game in games:
            if game.get('game_name'):
                game_names.add(game['game_name'])
            for side in ('winners', 'losers'):
                for person in game.get(side, []):
                    name = person.get('name', '')
                    if name and _is_valid_player_name(name):
                        players.add(name)
        game_name = ', '.join(sorted(game_names)) if game_names else 'Other'
        result = (games, players, game_name, location)
        return result + ([dict(row) for row in raw_games],) if include_weather else result

    from stat_functions import convert_ampm
    cur = set_cur()
    cur.execute(
        f'SELECT * FROM games WHERE id IN ({placeholders}) ORDER BY game_date DESC',
        ids,
    )
    column_names = [column[0] for column in (cur.description or [])]
    raw_games = cur.fetchall()
    location = _summary_location_from_rows(raw_games, column_names)
    games = convert_ampm(raw_games)
    players = set()
    for game in games:
        for name in (game[2], game[3], game[5], game[6]):
            if name and str(name).strip():
                players.add(name)
    result = (games, players, None, location)
    return result + ([dict(zip(column_names, row)) for row in raw_games],) if include_weather else result


def _send_ai_summary_payload(payload, username='unknown'):
    """Email an AI summary payload to all players with addresses plus copy-to."""
    if not app.config.get('MAIL_USERNAME') or not app.config.get('MAIL_PASSWORD'):
        raise ValueError('Email not configured.')

    subject = payload.get('subject') or 'Vball Summary'
    email_html = payload.get('html_body') or ''
    plain_text_body = payload.get('plain_text_body') or ''
    hero_image_url = payload.get('hero_image_url')
    hero_image_path = payload.get('hero_image_path')
    recipients = [
        p['email'].strip()
        for p in payload.get('players', [])
        if p.get('email') and str(p['email']).strip()
    ]
    if not recipients:
        raise ValueError('No recipients with email addresses for the selected games.')

    emails_sent, errors = send_ai_summary_messages(
        subject,
        email_html,
        plain_text_body,
        recipients,
        hero_image_url=hero_image_url,
        hero_image_path=hero_image_path,
    )
    if errors:
        log_activity(
            'Email send failed',
            summary=f'AI auto-send "{subject}": sent to {emails_sent}, {len(errors)} failed: {"; ".join(errors)[:200]}',
            username=username,
        )
    else:
        log_activity(
            'Sent email',
            summary=f'AI auto-send "{subject}" to {emails_sent} recipient(s)',
            username=username,
        )
    return emails_sent, errors


def _absolute_site_url(path, **query):
    """Build an absolute site URL without needing a Flask request context.

    Background daemons only have an app context, so url_for(..., _external=True)
    fails unless SERVER_NAME is configured. Prefer SITE_BASE_URL instead.
    """
    base = (app.config.get('SITE_BASE_URL') or EMAIL_SITE_BASE_URL).rstrip('/')
    if not path.startswith('/'):
        path = '/' + path
    if query:
        return f'{base}{path}?{urllib.parse.urlencode(query)}'
    return f'{base}{path}'


def run_ai_auto_send_job(
    username, game_ids, game_type, prompt_style, custom_prompt,
    image_mode='none', image_details='', illustration_players=None,
):
    """Generate AI summary and publish a shareable recap page."""
    from private_accounts import ai_account_context
    with ai_account_context(app, _stats_db_path(), username):
        try:
            payload = _build_ai_summary_payload(
                game_type, game_ids, prompt_style, custom_prompt,
                image_mode=image_mode, image_details=image_details,
                illustration_players=illustration_players,
            )
            _save_ai_prompt_log(payload, prompt_style, custom_prompt, game_ids, username=username)
            img_note = _ai_image_log_note(payload)
            share_id = _publish_ai_recap(
                payload, prompt_style, custom_prompt, game_ids, username=username,
            )
            subject = payload.get('subject') or 'Vball Summary'
            hero_for_share = adminfx.absolutize_hero_image_url(
                payload.get('hero_image_url') or '',
                app.config.get('SITE_BASE_URL') or EMAIL_SITE_BASE_URL,
            )
            share_url = _absolute_site_url(
                f'/recap/{share_id}/',
                **adminfx.recap_share_query_args(hero_for_share),
            )
            log_activity(
                'Published AI recap',
                target=share_id,
                summary=(
                    f'{game_type} recap for {len(game_ids)} game(s), style "{prompt_style}"'
                    + img_note
                    + f' — {share_url}'
                ),
                username=username,
            )
            return {
                'success': True,
                'share_id': share_id,
                'share_url': share_url,
                'subject': subject,
            }
        except Exception as e:
            app.logger.exception('AI recap publish failed')
            log_activity(
                'AI summary failed',
                summary=f'{game_type} recap for {len(game_ids)} game(s): {str(e)[:200]}',
                username=username,
            )
            return {'success': False, 'error': str(e)[:300]}


def _flyer_sport_label(game_type, game_name=''):
    if game_type == 'vollis':
        return 'Vollis'
    if game_type == 'other':
        return (game_name or '').strip() or 'Other'
    return 'Doubles'


def serialize_flyer_list_entry(entry, site_base=''):
    """Absolute image/download URLs plus display fields for a flyer list row."""
    share_id = (entry.get('share_id') or '').strip()
    image = adminfx.absolutize_hero_image_url(entry.get('flyer_image_url') or '', site_base)
    title = entry.get('title') or _flyer_sport_label(entry.get('game_type'), entry.get('game_name')) + ' Flyer'
    out = dict(entry)
    out['can_manage'] = bool(session.get('logged_in') and _is_owner_or_admin(entry.get('username')))
    if not out['can_manage']:
        for field in ('image_details', 'scene_prompt', 'flyer_image_error', 'solo_images'):
            out.pop(field, None)
    out['flyer_image_url'] = image
    out['thumbnail_url'] = app.extensions['image_preview_url'](image)
    out['title'] = title
    out['created_at_fmt'] = _format_utc_str(entry.get('created_at'))
    if share_id:
        out['view_url'] = url_for('view_flyer', share_id=share_id, _external=True)
        out['download_url'] = url_for('download_flyer', share_id=share_id, _external=True)
    else:
        out['view_url'] = ''
        out['download_url'] = ''
    return out


def serialize_recap_list_entry(entry, site_base=''):
    """Absolute share/hero URLs plus display fields for a recap list row."""
    share_id = (entry.get('share_id') or '').strip()
    hero = adminfx.absolutize_hero_image_url(entry.get('hero_image_url') or '', site_base)
    subject = (
        (entry.get('subject') or entry.get('headline') or entry.get('title') or 'Game Recap')
        .strip()
        or 'Game Recap'
    )
    out = dict(entry)
    out['hero_image_url'] = hero
    out['thumbnail_url'] = app.extensions['image_preview_url'](hero)
    out['subject'] = subject
    out['headline'] = subject
    out['created_at_fmt'] = _format_utc_str(entry.get('created_at'))
    if share_id:
        try:
            out['share_url'] = url_for(
                'view_ai_recap',
                share_id=share_id,
                _external=True,
                **adminfx.recap_share_query_args(hero),
            )
        except RuntimeError:
            out['share_url'] = _absolute_site_url(
                f'/recap/{share_id}/',
                **adminfx.recap_share_query_args(hero),
            )
    else:
        out['share_url'] = ''
    return out


def _publish_flyer_page(username, payload, flyer_url='', flyer_error='', solo_images=None,
                        scene_prompt=''):
    """Create a shareable flyer page from form payload + generation results."""
    from ai_library import library_lock
    with library_lock():
        import flyer_functions as flyerfx

        share_id = secrets.token_urlsafe(9)
        while flyerfx.get_flyer_page(share_id):
            share_id = secrets.token_urlsafe(9)
        flyerfx.insert_flyer_page(
            share_id=share_id,
            username=username or 'unknown',
            players=payload.get('players') or [],
            game_type=payload.get('game_type') or 'doubles',
            game_name=payload.get('game_name') or '',
            event_date=payload.get('event_date') or '',
            event_time=payload.get('event_time') or '',
            location=payload.get('location') or '',
            image_details=payload.get('image_details') or '',
            flyer_image_url=flyer_url or '',
            flyer_image_error=flyer_error or '',
            solo_images=solo_images or [],
            scene_prompt=scene_prompt or '',
            season_id=payload.get('season_id') or '',
        )
        from ai_library import after_publish
        after_publish('flyer', share_id)
        return share_id


def run_flyer_job(username, payload):
    """Background worker: generate flyer image and publish the share page."""
    from private_accounts import ai_account_context
    with ai_account_context(app, _stats_db_path(), username):
        try:
            share_id = _generate_and_publish_flyer(username, payload or {})
            share_url = _absolute_site_url(f'/flyer/{share_id}/')
            log_activity(
                'Published flyer',
                target=share_id,
                summary=(
                    f'{_flyer_sport_label(payload.get("game_type"), payload.get("game_name"))} '
                    f'flyer for {len(payload.get("players") or [])} player(s) — {share_url}'
                ),
                username=username,
            )
            return {'success': True, 'share_id': share_id, 'share_url': share_url}
        except Exception as e:
            app.logger.exception('Flyer generation failed')
            log_activity(
                'Flyer failed',
                summary=str(e)[:200],
                username=username,
            )
            return {'success': False, 'error': str(e)[:300]}


def run_player_ai_image_job(username, player_name):
    """Generate a reusable AI character sheet and save it on the player."""
    from private_accounts import ai_account_context
    with ai_account_context(app, _stats_db_path(), username):
        try:
            from email_content import (
                ImageGenerationError,
                generate_player_character_sheet,
                require_ai_api_key,
            )

            name = (player_name or '').strip()
            if not name:
                raise ValueError('Player name is required.')
            api_key = require_ai_api_key()
            result = generate_player_character_sheet(api_key, name)
            rel_path = result.get('rel_path') or ''
            image_url = _cache_busted_static_url(rel_path) if rel_path else None
            clear_stats_cache()
            log_activity(
                'Saved AI character',
                summary=f'Generated AI character sheet for {name}',
                username=username,
            )
            return {
                'success': True,
                'ai_image_url': image_url,
                'rel_path': rel_path,
            }
        except ImageGenerationError as e:
            return {'success': False, 'error': str(e)[:300]}
        except Exception as e:
            app.logger.exception('Player AI character generation failed')
            log_activity(
                'AI character failed',
                summary=f'{player_name}: {str(e)[:200]}',
                username=username,
            )
            return {'success': False, 'error': str(e)[:300]}


def _parse_flyer_form():
    """Parse Create Flyer form fields into a normalized payload dict."""
    players = [(name or '').strip() for name in request.form.getlist('players')]
    players = [name for name in players if name]
    # Preserve order, drop dupes case-insensitively
    seen = set()
    ordered = []
    for name in players:
        key = name.lower()
        if key in seen:
            continue
        seen.add(key)
        ordered.append(name)
    game_type = (request.form.get('game_type') or 'doubles').strip().lower()
    if game_type not in ('doubles', 'vollis', 'other'):
        game_type = 'doubles'
    custom_solo_prompts = {}
    for name in ordered:
        key = f'solo_prompt__{name}'
        # Form keys can't reliably use names with spaces — also accept indexed fields.
        prompt = (request.form.get(key) or '').strip()
        if prompt:
            custom_solo_prompts[name] = prompt
    # Indexed solo prompts: solo_prompt_0 + players[0]
    for index, name in enumerate(ordered):
        prompt = (request.form.get(f'solo_prompt_{index}') or '').strip()
        if prompt:
            custom_solo_prompts[name] = prompt

    return {
        'players': ordered,
        'game_type': game_type,
        'game_name': (request.form.get('game_name') or '').strip(),
        'event_date': (request.form.get('event_date') or '').strip(),
        'event_time': (request.form.get('event_time') or '').strip(),
        'location': (request.form.get('location') or '').strip(),
        'image_details': (request.form.get('image_details') or '').strip(),
        'scene_prompt': (request.form.get('scene_prompt') or '').strip(),
        'season_id': (request.form.get('season_id') or '').strip(),
        'custom_solo_prompts': custom_solo_prompts,
    }


def _generate_and_publish_flyer(username, payload):
    """Generate flyer from uploaded player photos, then save the page. Returns share_id."""
    from email_content import ImageGenerationError, generate_flyer_image, require_ai_api_key

    api_key = require_ai_api_key()

    players = payload.get('players') or []
    if not players:
        raise ValueError('Select at least one player.')
    if not payload.get('event_date') or not payload.get('event_time') or not payload.get('location'):
        raise ValueError('Date, time, and location are required.')

    try:
        url, _path, _prompt, _solo_images, scene_prompt = generate_flyer_image(
            api_key,
            players,
            payload.get('game_type') or 'doubles',
            event_date=payload.get('event_date') or '',
            event_time=payload.get('event_time') or '',
            location=payload.get('location') or '',
            game_name=payload.get('game_name') or None,
            image_details=payload.get('image_details') or '',
            custom_scene_prompt=payload.get('scene_prompt') or None,
            season_id=payload.get('season_id') or '',
        )
        return _publish_flyer_page(
            username,
            payload,
            flyer_url=url,
            solo_images=[],
            scene_prompt=scene_prompt,
        )
    except ImageGenerationError as e:
        # Publish anyway so the creator can remake with an edited prompt.
        return _publish_flyer_page(
            username,
            payload,
            flyer_error=str(e),
            solo_images=[],
            scene_prompt=payload.get('scene_prompt') or '',
        )


# Legacy seed users - only used to populate the site_users DB table on first run.
# After that, users live in the database and are managed from the /admin page.
# Passwords are werkzeug pbkdf2 hashes, never plaintext.
USERS = {
    'kyle': 'pbkdf2:sha256:260000$x1zU6VqW1aTl88DR$e007afc1b4d32fee014d14c1f8376a535b0dc9f62a285bde81374ea4330f2e47',
    'aaron': 'pbkdf2:sha256:260000$9TvOpo8SprF7XljN$67b49134c7baec674e8464475fc8b92605068d9c24005ae4c438ad3708dd4105',
    'dan': 'pbkdf2:sha256:260000$6KBD6pvcm2iolqSA$51e8af1de015b689917d6ceb29cf6dd2b61a9aeeefa6c15a31889708f297e167',
    'ryan': 'pbkdf2:sha256:260000$ieJam4WevIp0HbDv$6f10272595d186052d1392e83c7a5332b46e7277fef1aaddb4b07b15b6bd5710',
    'arbel': 'pbkdf2:sha256:260000$uyEex6wjretzvU9R$ada59f54c3ea7a9cd03e5f6bdb52e619d7e9727ae7fbd88b43e1473a0ed24881',
    'mark': 'pbkdf2:sha256:260000$nMljS3zc86cNQpVa$c7a86794395d1eb70274cc2fd7e429201d92e77ffa55506ce787968d01fdcd16',
    'troy': 'pbkdf2:sha256:260000$KPm2XJKdTb41DX87$636369a4264b2c7d9643551501b62718fc0a07e8db19ff5379c74608392d15bf',
    'jason': 'pbkdf2:sha256:260000$f9ODxWNNQ392rwMq$38681d54120fde7624cebea606413e1800f0fcc17a357e8a551e2de2623ad4ea',
    'iosapp': 'pbkdf2:sha256:260000$BzqYrJSydBHGcaFa$04ac62a42b1af2dadd05d2deaece7dcd8b6ee73abd817e94c729f6ad3b934a80',
}


def verify_password(username, password):
    """Check a username/password pair against the site_users table.
    Inactive (deactivated) users are rejected."""
    if not password:
        return False
    user = adminfx.get_site_user(username)
    if user:
        if not user.get('active'):
            return False
        return check_password_hash(user['password_hash'], password)
    return False


# --- Simple in-memory rate limiting for login endpoints (no extra dependency) ---
_login_failures = {}  # ip -> list of failure timestamps
_login_failures_lock = threading.Lock()
LOGIN_MAX_FAILURES = 10       # allowed failures per window
LOGIN_WINDOW_SECONDS = 300    # 5 minutes


def _client_ip():
    """Client IP, preferring the proxy header PythonAnywhere sets."""
    return request.headers.get('X-Real-IP') or request.remote_addr or 'unknown'


def login_rate_limited(ip):
    """True if this IP has too many recent failed logins."""
    now = time.time()
    with _login_failures_lock:
        recent = [t for t in _login_failures.get(ip, []) if now - t < LOGIN_WINDOW_SECONDS]
        _login_failures[ip] = recent
        return len(recent) >= LOGIN_MAX_FAILURES


def record_login_failure(ip):
    now = time.time()
    with _login_failures_lock:
        _login_failures.setdefault(ip, []).append(now)


def clear_login_failures(ip):
    with _login_failures_lock:
        _login_failures.pop(ip, None)

# Users with access to admin-only pages (dashboard, benchmarks, admin base template)
ADMIN_USERS = {'kyle'}


def is_admin(username=None):
    """True if the given username (or the current session user) is an admin.
    Admin flag lives in the site_users table; ADMIN_USERS is an always-admin fallback."""
    if username is None:
        username = session.get('username', '')
    if not username:
        return False
    if (username or '').lower() in ADMIN_USERS:
        return True
    try:
        user = adminfx.get_site_user(username)
        if user:
            return bool(user.get('is_admin')) and bool(user.get('active'))
    except Exception:
        pass
    return False


def _is_owner_or_admin(owner_username):
    """True if the current user created the item, or is an admin."""
    current = (session.get('username') or '').strip()
    owner = (owner_username or '').strip()
    if current and owner and current.casefold() == owner.casefold():
        return True
    return is_admin()


def _editable_game_ids(table, game_ids):
    if not session.get('logged_in'):
        return set()
    from game_entry_ownership import editable_game_ids
    from private_accounts import connect_data
    with connect_data(_stats_db_path()) as conn:
        result = editable_game_ids(conn, table, game_ids,
                                   session.get('username'), admin=is_admin())
    conn.close()
    return result


def _browse_username_filter():
    """None = list everyone's recaps/flyers (admins). Otherwise the current user."""
    if is_admin():
        return None
    return (session.get('username') or '').strip() or None


def _can_access_job(job):
    if not job:
        return False
    return _is_owner_or_admin(job.get('username'))


def _stats_db_path():
    """Single path for stats DB (games + auth_tokens). Use this everywhere so API and login share the same DB."""
    path = '/home/Idynkydnk/stats/stats.db'
    if os.path.exists(path):
        return path
    return 'stats.db'



def browse_game_year(game_name=None, kind='other'):
    """Choose a destination's own season instead of inheriting another game's."""
    from other_functions import game_name_years
    if kind == 'doubles':
        return str(date.today().year)
    elif kind == 'vollis':
        from one_on_one import years as singles_years
        years = singles_years()
    else:
        years = game_name_years(game_name)
    recorded = {str(year) for year in years if year and str(year) != 'All years'}
    return next(iter(recorded)) if len(recorded) == 1 else 'All years'


def other_navigation_groups():
    """Keep game choices discoverable even in seasons with no games."""
    from other_functions import other_navigation_catalog
    from one_on_one import canonical_format
    return [(category, [name for name in names if category != 'Volleyball' or not canonical_format(name)])
            for category, names in other_navigation_catalog()]


@app.context_processor
def inject_base_template():
    """Inject base template and admin flag for shared navigation."""
    from werkzeug.local import LocalProxy
    from game_locations import game_location, location_tree
    from stats_location_options import picker_options
    from time_display import stats_today
    today = stats_today() if request.endpoint in {'stats', 'vollis_stats', 'other_stats'} else None
    return {
        'base_template': 'base.html',
        'review_featured': today is not None and review_featured(today),
        'stats_today_date': today.isoformat() if today else None,
        'other_navigation_groups': other_navigation_groups,
        'browse_game_year': browse_game_year,
        'one_on_one_formats': LocalProxy(lambda: __import__('one_on_one').formats_by_total_games()),
        'doubles_division': active_doubles_division() or entry_division(),
        'doubles_division_url': doubles_division_url,
        'doubles_label': DIVISIONS[active_doubles_division() or entry_division()],
        'navigation_locations': LocalProxy(lambda: saved_game_locations()),
        'stats_location_options': lambda year: (picker_options(_stats_db_path(), year)
            if request.endpoint in STATS_ENDPOINTS else
            dict(location_tree=location_tree(saved_game_locations()), has_missing_location=True)),
        'stats_location': game_location(active_location_filter()[0], historical=False),
        'stats_missing_location': active_location_filter()[1],
        'stats_location_url': stats_location_url,
        'is_admin_user': is_admin() if session.get('logged_in') else False,
        'account_display_name': adminfx.site_user_display_name(session.get('username')) if session.get('logged_in') else '',
    }


@app.url_defaults
def preserve_stats_location(endpoint, values):
    if endpoint in DOUBLES_STATS_ENDPOINTS or endpoint in {'add_game'}:
        division = active_doubles_division()
        if division:
            values.setdefault('division', division)
    if endpoint in STATS_ENDPOINTS:
        location, missing = active_location_filter()
        if location:
            values.setdefault('location', location)
        if missing:
            values.setdefault('missing', '1')


def doubles_division_url(division):
    """Switch doubles category while preserving the page, season and location."""
    endpoint = request.endpoint if request.endpoint in DOUBLES_STATS_ENDPOINTS else 'stats_default'
    values = dict(request.view_args or {}) if endpoint == request.endpoint else {}
    values.update({key: value for key, value in request.args.items() if key != 'page'})
    values['division'] = division
    return url_for(endpoint, **values)


def stats_location_url(location='', missing=False):
    """Change location on the current stats page while retaining its year."""
    endpoint = request.endpoint if request.endpoint in STATS_ENDPOINTS else 'stats'
    values = dict(request.view_args or {}) if endpoint == request.endpoint else {'year': (request.view_args or {}).get('year', 'All years')}
    values.update({key: value for key, value in request.args.items() if key not in ('page', 'location', 'missing')})
    # Explicit None overrides url_defaults when clearing either filter.
    values.update(location=location or None, missing='1' if missing else None)
    return url_for(endpoint, **values)


@app.template_filter('game_year')
def game_year_filter(date_str):
    """Extract a 4-digit year from a display date like 07/15/2026 or 07/15/26."""
    import re
    s = str(date_str or '')
    match = re.search(r'(\d{1,2})/(\d{1,2})/(\d{2,4})', s)
    if match:
        year = match.group(3)
        if len(year) == 2:
            year = ('19' if int(year) >= 70 else '20') + year
        return year
    match = re.match(r'(\d{4})', s)
    if match:
        return match.group(1)
    return str(date.today().year)


@app.template_filter('game_day')
def game_day_filter(date_str):
    """Calendar day key from a display datetime (text before the first space)."""
    s = str(date_str or '').strip()
    return s.split(' ', 1)[0] if s else ''


def init_auth_tokens_db():
    """Initialize the auth_tokens table for remember me functionality"""
    conn = sqlite3.connect(_stats_db_path())
    cur = conn.cursor()
    cur.execute('''
        CREATE TABLE IF NOT EXISTS auth_tokens (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL,
            token_hash TEXT NOT NULL,
            expires_at DATETIME NOT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    conn.commit()
    conn.close()

def generate_auth_token():
    """Generate a secure random token"""
    return secrets.token_urlsafe(32)

def hash_token(token):
    """Hash a token for secure storage"""
    return hashlib.sha256(token.encode()).hexdigest()

def create_auth_token(username):
    """Create a new authentication token for a user"""
    token = generate_auth_token()
    token_hash = hash_token(token)
    expires_at = datetime.now() + timedelta(days=90)  # Token expires in 90 days
    stored_username = adminfx.canonical_username(username) or username

    conn = sqlite3.connect(_stats_db_path())
    cur = conn.cursor()
    cur.execute('''
        INSERT INTO auth_tokens (username, token_hash, expires_at)
        VALUES (?, ?, ?)
    ''', (stored_username, token_hash, expires_at))
    conn.commit()
    conn.close()
    
    return token

def validate_auth_token(token):
    """Validate an authentication token and return username if valid"""
    if not token:
        return None
    
    token_hash = hash_token(token)
    conn = sqlite3.connect(_stats_db_path())
    cur = conn.cursor()
    cur.execute('''
        SELECT username FROM auth_tokens 
        WHERE token_hash = ? AND expires_at > ?
    ''', (token_hash, datetime.now()))
    
    result = cur.fetchone()
    conn.close()
    if not result:
        return None
    user = adminfx.get_site_user(result[0])
    return user['username'] if user and user.get('active') else None

def revoke_auth_token(token):
    """Revoke a specific authentication token"""
    if not token:
        return
    
    token_hash = hash_token(token)
    conn = sqlite3.connect(_stats_db_path())
    cur = conn.cursor()
    cur.execute('DELETE FROM auth_tokens WHERE token_hash = ?', (token_hash,))
    conn.commit()
    conn.close()

def revoke_all_user_tokens(username):
    """Revoke all authentication tokens for a user"""
    conn = sqlite3.connect(_stats_db_path())
    cur = conn.cursor()
    cur.execute('DELETE FROM auth_tokens WHERE lower(username) = lower(?)', (username,))
    conn.commit()
    conn.close()

def cleanup_expired_tokens():
    """Remove expired authentication tokens"""
    conn = sqlite3.connect(_stats_db_path())
    cur = conn.cursor()
    cur.execute('DELETE FROM auth_tokens WHERE expires_at <= ?', (datetime.now(),))
    conn.commit()
    conn.close()

def log_user_action(user, action, details=None):
    """Deprecated: activity belongs on the admin dashboard via log_activity."""
    return

def get_user_now():
    """Get the current datetime in the user's timezone (from session).
    Falls back to server local time if no timezone is set."""
    user_tz = session.get('timezone')
    if user_tz:
        try:
            tz = ZoneInfo(user_tz)
            return datetime.now(tz).replace(tzinfo=None)  # Return naive datetime for DB storage
        except Exception:
            pass
    return datetime.now()


def get_user_now_only():
    """Return current time in the user's timezone (from session) for adding games.
    Never uses server time. Returns None if session timezone is not set."""
    user_tz = session.get('timezone')
    if not user_tz:
        return None
    try:
        tz = ZoneInfo(user_tz)
        return datetime.now(tz).replace(tzinfo=None)
    except Exception:
        return None

def parse_client_datetime_for_game(client_date, client_time):
    """Parse browser local date/time. Returns 'YYYY-MM-DD HH:MM:SS' or None.
    Accepts client_time as HH:MM or HH:MM:SS so older clients still work."""
    if not client_date or not client_time:
        return None
    try:
        ct = client_time.strip()
        cd = client_date.strip()
        if len(ct) == 8:
            dt = datetime.strptime(f"{cd} {ct}", '%Y-%m-%d %H:%M:%S')
        else:
            dt = datetime.strptime(f"{cd} {ct}", '%Y-%m-%d %H:%M')
        return dt.strftime('%Y-%m-%d %H:%M:%S')
    except (ValueError, TypeError):
        return None

# Initialize database tables
init_auth_tokens_db()
adminfx.init_activity_log_db()
adminfx.init_ai_prompt_log_db()
adminfx.init_ai_recap_pages_db()
ai_jobs.init_ai_auto_send_jobs_db()
adminfx.init_users_db(seed_users=USERS, seed_admins=ADMIN_USERS)
from migrations.create_jen_user import migrate as provision_jen_user
with sqlite3.connect(_stats_db_path()) as user_setup_conn:
    provision_jen_user(user_setup_conn)
    from migrations.add_jen_player import migrate as provision_jen_player
    provision_jen_player(user_setup_conn)
user_setup_conn.close()
adminfx.init_site_update_sends_db()
init_game_location_columns()
from game_entry_ownership import ensure_game_entry_owner
with sqlite3.connect(_stats_db_path()) as ownership_conn:
    for game_table in ('games', 'vollis_games'):
        ensure_game_entry_owner(ownership_conn, game_table)
ownership_conn.close()
from location_functions import backfill_2011, location_games, assign_locations, location_players
with sqlite3.connect(adminfx.stats_db_path(), timeout=30) as location_conn:
    backfill_2011(location_conn)
    from migrations.tyler_locations_20260916 import backfill_tyler_locations
    backfill_tyler_locations(location_conn)
location_conn.close()
# This correction must operate on cloud records, including personal histories.
if _stats_db_path() == '/home/Idynkydnk/stats/stats.db':
    from migrations.normalize_tyler_entered_locations import migrate as correct_cloud_locations
    correct_cloud_locations(_stats_db_path())
    from migrations.correct_john_russian_max import migrate as correct_john_max
    correct_john_max(_stats_db_path())
    from migrations.correct_john_trent import migrate as correct_john_trent
    correct_john_trent(_stats_db_path())
    from migrations.restore_dan_tyler_ownership import migrate as restore_game_owners
    restore_game_owners(_stats_db_path())
    from migrations.restore_aaron_ownership import migrate as restore_aaron_games
    restore_aaron_games(_stats_db_path())
    from migrations.clearwater_may_2019 import migrate as correct_clearwater_may_2019
    correct_clearwater_may_2019(_stats_db_path())
    from migrations.correct_tyler_player_capitalization import migrate as correct_tyler_names
    correct_tyler_names(_stats_db_path())
    from migrations.frenchys_april_2026 import migrate as correct_frenchys_april
    correct_frenchys_april(_stats_db_path())
from migrations.format_game_locations import migrate as format_game_locations
format_game_locations(_stats_db_path())
from migrations.normalize_other_game_categories import normalize_other_game_categories
with sqlite3.connect(_stats_db_path(), timeout=30) as category_conn:
    normalize_other_game_categories(category_conn)
category_conn.close()
from player_functions import init_players_photo_column
init_players_photo_column()


def _game_location_form_context():
    """Keep older venues as suggestions. Only a recent save in this session can prefill."""
    from account_names import is_tyler_account
    from game_locations import game_location
    username = session.get('username')
    user = adminfx.get_site_user(username) if username else None
    previous = 'The Oasis' if is_tyler_account(username, user) else adminfx.get_user_last_location(username)
    locations = [game_location(item) for item in saved_game_locations()]
    if previous:
        first = game_location(previous)
        locations = [first] + [item for item in locations if item.casefold() != first.casefold()]
    context = {'locations': locations}
    recent = session.get('recent_game_location')
    if recent and recent['username'] == username:
        age = time.time() - recent['saved_at']
        if 0 <= age < 2 * 60 * 60:
            context['recent_game_location'] = {'location': recent['location'], 'age': age}
        else:
            session.pop('recent_game_location')
    return context


def _remember_game_location(location, *, new_web_game=False):
    from game_locations import game_location
    username = session.get('username')
    if location:
        adminfx.remember_user_location(username, game_location(location))
    if new_web_game and username:
        session['recent_game_location'] = dict(username=username, location=location, saved_at=time.time())


def _new_game_location(location):
    """Keep the legacy default for clients that omit location. Honor an explicit clear."""
    from account_names import is_tyler_account
    from game_locations import game_location
    if location is None:
        username = session.get('username') or ''
        user = adminfx.get_site_user(username) if username else None
        if is_tyler_account(username, user):
            location = 'The Oasis'
    return game_location(location)


def player_photo_url_for(name):
    """Static URL for a player's uploaded photo, or None."""
    from player_functions import get_player_photo_path
    path = get_player_photo_path(name)
    if path:
        return url_for('static', filename=path)
    return None


def _cache_busted_static_url(rel_path):
    """Static path with a file-mtime query so remakes refresh in the browser."""
    if not rel_path:
        return None
    rel = str(rel_path).replace('\\', '/').lstrip('/')
    try:
        url = url_for('static', filename=rel)
    except Exception:
        url = f'/static/{rel}'
    abs_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static', rel)
    try:
        return f'{url}?v={int(os.path.getmtime(abs_path))}'
    except OSError:
        return url


def player_ai_image_url_for(name):
    """Static URL for a player's saved AI character sheet, or None."""
    from player_functions import get_player_ai_image_path
    return _cache_busted_static_url(get_player_ai_image_path(name))


def _player_ai_image_api_payload(name):
    """JSON for the current AI character, plus version history for admins."""
    from player_functions import get_player_by_name, list_player_ai_image_versions

    payload = {
        'success': True,
        'ai_image_url': player_ai_image_url_for(name),
        'can_delete': bool(is_admin()),
    }
    if not is_admin():
        return payload
    player = get_player_by_name(name)
    versions = []
    if player and player[0]:
        for item in list_player_ai_image_versions(player[0]):
            versions.append({
                'path': item['path'],
                'url': _cache_busted_static_url(item['path']),
                'current': bool(item.get('current')),
                'mtime': item.get('mtime') or 0,
            })
    payload['versions'] = versions
    return payload


# Square face crop size for link previews (og:image); iMessage/WhatsApp
# want at least ~200px, and this stays well under WhatsApp's 600KB cap.
OG_FACE_IMAGE_SIZE = 600


def player_og_image_url_for(name):
    """Absolute https URL of the player's face photo for link previews, or None."""
    from player_functions import get_player_photo_path
    if not get_player_photo_path(name):
        return None
    path = url_for('player_face_thumb', name=name, size=OG_FACE_IMAGE_SIZE)
    return EMAIL_SITE_BASE_URL.rstrip('/') + path


@app.route('/player_face_thumb/<path:name>')
def player_face_thumb(name):
    """Serve a small server-cropped face avatar for public player pages."""
    from flask import Response, abort
    from player_functions import read_face_avatar_image

    name = name.strip()
    if not name:
        abort(404)
    try:
        size = int(request.args.get('size', 128))
    except (TypeError, ValueError):
        size = 128
    size = max(64, min(size, OG_FACE_IMAGE_SIZE))
    data, mime = read_face_avatar_image(name, max_pixels=size)
    if not data:
        abort(404)
    return Response(
        data,
        mimetype=mime or 'image/jpeg',
        headers={'Cache-Control': 'public, max-age=3600'},
    )


def player_ai_image_traits_for(name):
    from player_functions import get_player_ai_image_traits
    return get_player_ai_image_traits(name)


def player_face_photo_focus_for(name):
    from player_functions import get_player_face_photo_focus
    x, y, z = get_player_face_photo_focus(name)
    return {'x': x, 'y': y, 'z': z}


def player_profile_fields_for(name):
    """Email, birthday, height, and nickname for player profile editing."""
    from account_stats_views import may_read_private_profile_fields
    # A shared name can come from a URL. Reading it must never add a
    # missing player to a recipient's roster.
    if 'view' in request.args or request.args.get('shared_link') == '1':
        from player_functions import get_player_by_name
        row = get_player_by_name(name)
    else:
        row = _ensure_player_record(name)
    private_fields = may_read_private_profile_fields()
    return {
        'email': (row[2] or '') if row and private_fields else '',
        'date_of_birth': (row[3] or '') if row and private_fields else '',
        'height': (row[4] or '') if row else '',
        'nickname': (row[10] or '') if row and len(row) > 10 else '',
    }


def player_avatar_context(name):
    """Template kwargs shared by player_avatar on stats pages."""
    from player_functions import get_player_avatar_fields
    fields = player_profile_fields_for(name)
    photo, ai_image, traits, (x, y, z) = get_player_avatar_fields(name)
    return {
        'player_photo_url': url_for('static', filename=photo) if photo else None,
        'player_ai_image_url': _cache_busted_static_url(ai_image),
        'player_ai_image_traits': traits,
        'player_face_photo_focus': {'x': x, 'y': y, 'z': z},
        'player_email': fields['email'],
        'player_date_of_birth': fields['date_of_birth'],
        'player_height': fields['height'],
        'player_nickname': fields['nickname'],
        'og_image_url': (EMAIL_SITE_BASE_URL.rstrip('/') + url_for('player_face_thumb', name=name, size=OG_FACE_IMAGE_SIZE)) if photo else None,
        'og_image_alt': name,
        'og_page_url': EMAIL_SITE_BASE_URL.rstrip('/') + urllib.parse.quote(request.path),
    }


def player_list_card_data(player_row):
    """One player row for the list page (clickable avatar + profile JSON)."""
    return build_player_list_cards([player_row])[0]


def build_player_list_cards(players):
    """Build list-page card payloads for many players with batched DB lookups."""
    from account_stats_views import may_read_private_profile_fields
    from player_functions import get_players_list_extras

    if not players:
        return []

    names = [player_row[1] for player_row in players]
    extras = get_players_list_extras(names)
    default_focus = {'x': 50.0, 'y': 50.0, 'z': 1.0}
    cards = []
    private_fields = may_read_private_profile_fields()

    for player_row in players:
        name = player_row[1]
        meta = extras.get(name) or extras.get((name or '').lower(), {})
        photo_path = player_row[8] if len(player_row) > 8 and player_row[8] else None
        face_focus = meta.get('face_focus', default_focus)

        cards.append({
            'id': player_row[0] if player_row[0] is not None else None,
            'name': name,
            'nickname': player_row[10] if len(player_row) > 10 and player_row[10] else '',
            'email': (player_row[2] or '') if private_fields else '',
            'dateOfBirth': (player_row[3] or '') if private_fields else '',
            'height': player_row[4] or '',
            'games': int(player_row[12]) if len(player_row) > 12 and player_row[12] is not None else 0,
            'firstGame': player_row[11] if len(player_row) > 11 and player_row[11] else '',
            'photoUrl': url_for('static', filename=photo_path) if photo_path else None,
            'aiImageUrl': _cache_busted_static_url(meta.get('ai_image_path')),
            'aiImageTraits': meta.get('traits', []),
            'faceFocus': face_focus,
        })

    return cards


def _ensure_player_record(name):
    """Return players row for name, creating a minimal record if needed."""
    from player_functions import get_player_by_name, add_new_player
    player = get_player_by_name(name)
    if player:
        return player
    add_new_player(name)
    return get_player_by_name(name)


def log_activity(action, target=None, target_id=None, summary=None, before=None, after=None, username=None):
    """Record an entry in the admin activity log. Never raises - logging must
    not break the action being logged."""
    from private_accounts import private_database
    if private_database():
        return
    try:
        user = username or session.get('username') or 'unknown'
        stored = adminfx.canonical_username(user)
        adminfx.insert_activity(stored or user, action, target, target_id, summary, before, after)
    except Exception:
        app.logger.exception('Failed to write activity log')


def establish_user_session(username, login=False):
    """Bind the Flask session to a site user and record last login/activity."""
    name = adminfx.canonical_username(username) or (username or '').strip()
    if not name:
        return None
    session['logged_in'] = True
    session['username'] = name
    try:
        adminfx.touch_site_user(name, login=login)
    except Exception:
        app.logger.exception('Failed to record user presence')
    return name


def note_user_presence(username, login=False):
    """Best-effort last-seen update for an already-authenticated request."""
    try:
        adminfx.touch_site_user(username, login=login)
    except Exception:
        app.logger.exception('Failed to record user presence')


def _save_ai_prompt_log(payload, prompt_style, custom_prompt, game_ids, username=None):
    """Persist a generated AI summary prompt for admin review."""
    illustration_meta = payload.get('illustration_meta') or {}
    solo_images = illustration_meta.get('solo_images') or []
    try:
        adminfx.insert_ai_prompt_log(
            username=username or session.get('username') or 'unknown',
            game_type=payload.get('game_type') or 'doubles',
            prompt_style=prompt_style,
            custom_prompt=custom_prompt,
            game_ids=game_ids,
            prompt_text=payload.get('ai_prompt') or '',
            summary_text=payload.get('summary') or '',
            subject=payload.get('subject'),
            hero_image_url=payload.get('hero_image_url'),
            hero_image_error=payload.get('hero_image_error'),
            image_prompt_text=payload.get('image_prompt') or '',
            solo_images_json=json.dumps(solo_images) if solo_images else '',
        )
    except Exception:
        app.logger.exception('Failed to save AI prompt log')


@app.before_request
def reject_removed_user_session():
    """Expire existing browser sessions for removed or deactivated accounts."""
    if request.endpoint in {'static', 'image_preview', 'personal_links', 'apple_app_site_association'}:
        return
    if session.get('logged_in'):
        username = session.get('username')
        if username == 'api_key':
            return
        user = adminfx.get_site_user(username)
        if not user or not user.get('active'):
            session.clear()


def admin_required(f):
    """Require a logged-in admin user. Non-admins get redirected home."""
    from functools import wraps
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not session.get('logged_in'):
            return redirect(url_for('login', next=request.url))
        if not is_admin():
            flash('Admin access required.', 'error')
            return redirect(url_for('index'))
        return f(*args, **kwargs)
    return decorated_function


def login_required(f):
    from functools import wraps
    @wraps(f)
    def decorated_function(*args, **kwargs):
        # Check if user is logged in via session
        if session.get('logged_in'):
            note_user_presence(session.get('username'))
            return f(*args, **kwargs)
        
        # Check if user is logged in via remember me cookie
        auth_token = request.cookies.get('remember_token')
        if auth_token:
            username = validate_auth_token(auth_token)
            if username:
                establish_user_session(username)
                flash(f'Welcome back, {username}!', 'success')
                return f(*args, **kwargs)
            else:
                # Invalid or expired token, clear the cookie
                response = make_response(redirect(url_for('login', next=request.url)))
                response.set_cookie('remember_token', '', expires=0)
                return response
        
        return redirect(url_for('login', next=request.url))
    return decorated_function

def api_login_required(f):
    """Require auth for API: X-API-Key (STATS_API_TOKEN), Authorization Bearer <token>, or session/cookie. Returns 401 JSON if not authenticated."""
    from functools import wraps
    @wraps(f)
    def decorated_function(*args, **kwargs):
        username = None
        api_key = request.headers.get('X-API-Key')
        if api_key and os.environ.get('STATS_API_TOKEN') and secrets.compare_digest(api_key, os.environ.get('STATS_API_TOKEN', '')):
            username = establish_user_session('api_key')
        if not username:
            auth_header = request.headers.get('Authorization')
            if auth_header and auth_header.startswith('Bearer '):
                token = auth_header[7:].strip()
                if token:
                    username = validate_auth_token(token)
                    if username:
                        username = establish_user_session(username)
        if not username and session.get('logged_in'):
            username = session.get('username')
            note_user_presence(username)
        if not username:
            auth_token = request.cookies.get('remember_token')
            if auth_token:
                username = validate_auth_token(auth_token)
                if username:
                    username = establish_user_session(username)
        if not username:
            return jsonify({'error': 'Authentication required'}), 401
        return f(*args, **kwargs)
    return decorated_function

def _api_get_db():
    """Return DB path for API (same as rest of app)."""
    from private_accounts import data_path
    return data_path(_stats_db_path())

def _api_game_row_to_dict(row):
    """Convert a games row (tuple or Row) to JSON-serializable dict."""
    from flask import g
    if hasattr(row, 'keys'):
        d = dict(row)
    else:
        cols = ['id', 'game_date', 'winner1', 'winner2', 'winner_score', 'loser1', 'loser2', 'loser_score', 'updated_at', 'comments', 'entered_timezone', 'updated_by', 'location']
        d = {}
        for i, k in enumerate(cols):
            if i < len(row):
                d[k] = row[i]
            else:
                d[k] = None
    for key in ('game_date', 'updated_at'):
        if key in d and d[key] is not None and hasattr(d[key], 'isoformat'):
            d[key] = d[key].isoformat()
    # Keep ownership keys intact; resolve the visible name from the identity DB.
    # A games response can contain many rows from the same account.
    username = (d.get('updated_by') or '').strip()
    names = g.setdefault('_game_author_names', {})
    if username and username.casefold() not in names:
        names[username.casefold()] = adminfx.site_user_display_name(username)
    d['updated_by_display_name'] = names.get(username.casefold(), '')
    return d

@app.route('/')
def index():
    """Redirect to the main stats page."""
    return redirect(url_for('stats', year=str(stats_today().year)))

@app.route('/stats/<year>/<date>/')
def stats_by_date(year, date):
    """Redirect to stats page for the year."""
    return redirect(url_for('stats', year=year))


# ============================================
# STATS PAGE (Steam Charts-inspired)
# ============================================

@app.route('/stats/')
def stats_default():
    return redirect(url_for('stats', year=str(stats_today().year)))


@app.get('/2026-in-review/')
@app.get('/2026-in-review/<any(gainesville,california,"the-oasis"):place>/')
def review_2026(place=None):
    location = REVIEW_PLACES.get(place)
    review = year_in_review(_stats_db_path(), location)
    description = (f'{location.name} {review["scope"]} in 2026 · Explore scores, player records and partnerships.'
                   if location else 'Explore 2026 in doubles, from winning streaks to the closest rivalries.')
    return render_template('year_in_review.html', review=review, og_description=description)


@app.get('/2026-in-review/mine/')
@login_required
def my_review_2026():
    username = session['username']
    review = personal_year_in_review(_stats_db_path(), username, adminfx.site_user_display_name(username))
    response = make_response(render_template('year_in_review.html', review=review))
    response.headers['Cache-Control'] = 'no-store'
    response.vary.add('Authorization')
    return response


@app.route('/stats/<year>/')
def stats(year):
    """Doubles stats page."""
    showing_previous_year = False
    display_year = year
    
    game_count = year_games_count(year)
    minimum_games = max(1, game_count // 30)

    all_years = grab_all_years()
    stats = stats_per_year(year, minimum_games)
    
    # Keep the selected year even before its first game; older years remain
    # available in the year picker instead of replacing the current standings.
    rare_stats = rare_stats_per_year(display_year, minimum_games)
    
    # Get today's stats
    today_stats = todays_stats()
    today_games = todays_games()
    
    return render_template('stats.html', 
        all_years=all_years, 
        stats=stats, 
        rare_stats=rare_stats, 
        minimum_games=minimum_games, 
        year=year,
        display_year=display_year,
        showing_previous_year=showing_previous_year,
        today_stats=today_stats,
        today_games=today_games,
        today_stats_by_game=[] if request.args.get('view') else todays_other_stats_for_home())


@app.route('/api/location-review/v1', methods=['POST'])
def sync_location_review():
    """Only authenticated, scoped location decisions can reach the owner database."""
    from contextlib import closing
    from location_review_sync import apply, place_choices, verified_request

    if (request.content_length is None or request.content_length > 65536
            or request.mimetype != 'application/json'):
        return jsonify(error='Invalid request'), 400
    try:
        packet = verified_request(request.get_data(), request.headers.get('X-Review-Signature', ''))
        if not packet or not (adminfx.get_site_user('kyle') or {}).get('active'):
            return jsonify(error='Unauthorized'), 403
        if packet.get('probe') is True:
            return jsonify(ready=True)
        with closing(sqlite3.connect(_stats_db_path(), timeout=4)) as conn:
            if packet.get("list_places") is True:
                return jsonify(places=place_choices(conn))
            results = apply(conn, packet)
    except (TypeError, KeyError, ValueError):
        return jsonify(error='Invalid request'), 400
    clear_stats_cache()
    return jsonify(results=results, revision=packet['revision'])



@app.route('/locations/', methods=['GET', 'POST'])
def locations_page():
    from itsdangerous import URLSafeTimedSerializer, BadSignature
    signer = URLSafeTimedSerializer(app.secret_key, salt='location-selection')
    admin_editor = request.endpoint == 'admin_game_locations'
    endpoint = request.endpoint
    filters = {name: request.args.get(name, '').strip() for name in ('player', 'kind', 'start', 'end')}
    year = request.args.get('year', 'All years')
    from game_locations import game_location
    selected_location = game_location(request.args.get('location'))
    missing = request.args.get('missing') == '1'
    if request.method == 'POST':
        if not session.get('logged_in'):
            return redirect(url_for('login'))
        location = request.form.get('location', '').strip()
        try:
            with sqlite3.connect(adminfx.stats_db_path()) as conn:
                keys = request.form.getlist('games')
                if request.form.get('selection_scope') == 'all':
                    try:
                        keys = signer.loads(request.form.get('selection_token', ''), max_age=3600)
                    except BadSignature:
                        raise ValueError('Your selection expired. Reload the games and select them again.')
                count = assign_locations(conn, keys, location, session.get('username'))
            conn.close()
        except ValueError as exc:
            flash(str(exc), 'error')
        else:
            clear_stats_cache()
            log_activity('Updated game locations', summary=f'{count} games: {location or "Location cleared"}')
            flash(f'Updated locations for {count} games.', 'success')
        return redirect(url_for(endpoint, year=year, location=selected_location, missing='1' if missing else None, **filters))
    with sqlite3.connect(adminfx.stats_db_path()) as conn:
        rows = location_games(conn, year, selected_location, missing, **filters)
        players = location_players(conn)
        years = sorted({str(r[0]) for table in ('games', 'vollis_games', 'other_games') for r in conn.execute(f"SELECT DISTINCT strftime('%Y', game_date) FROM {table}") if r[0]}, reverse=True)
    conn.close()
    page = max(1, request.args.get('page', 1, type=int))
    total_pages = max(1, (len(rows) + 99) // 100)
    page = min(page, total_pages)
    return render_template('locations.html', games=rows[(page-1)*100:page*100], total_games=len(rows),
                           year=year, all_years=['All years'] + years, selected_location=selected_location,
                           missing=missing, page=page, total_pages=total_pages, players=players,
                           filters=filters, endpoint=endpoint, admin_editor=admin_editor,
                           selection_token=signer.dumps([row['key'] for row in rows]))


@app.route('/admin/game-locations/', methods=['GET', 'POST'])
@admin_required
def admin_game_locations():
    return locations_page()


@app.route('/admin/game-locations/by-day/', methods=['GET', 'POST'])
@admin_required
def admin_location_days():
    from contextlib import closing
    from itsdangerous import URLSafeTimedSerializer, BadSignature
    from location_functions import location_review_days, assign_missing_day_locations
    signer = URLSafeTimedSerializer(app.secret_key, salt='location-day-review')
    year = request.args.get('year', 'All years')
    status = request.args.get('status', 'suggested')
    if status not in ('all', 'suggested', 'mixed', 'unknown'):
        status = 'suggested'
    page = max(1, request.args.get('page', 1, type=int))
    if request.method == 'POST':
        try:
            try:
                reviewed = signer.loads(request.form.get('selection_token', ''), max_age=3600)
            except BadSignature:
                raise ValueError('Your review expired. Review the day again.')
            keys = request.form.getlist('games')
            if not set(keys).issubset(reviewed['keys']):
                raise ValueError('Select games from the reviewed day.')
            location = request.form.get('location', '').strip()
            with closing(sqlite3.connect(adminfx.stats_db_path())) as conn:
                count = assign_missing_day_locations(conn, keys, location, session.get('username'), reviewed['day'])
        except ValueError as exc:
            flash(str(exc), 'error')
        else:
            clear_stats_cache()
            log_activity('Updated game locations', summary=f'{count} games: {location}')
            flash(f'Updated locations for {count} games.', 'success')
        return redirect(url_for('admin_location_days', year=year, status=status, page=page))
    with closing(sqlite3.connect(adminfx.stats_db_path())) as conn:
        days = location_review_days(conn, year)
        years = [r[0] for r in conn.execute("SELECT DISTINCT strftime('%Y', game_date) FROM games ORDER BY 1 DESC") if r[0]]
    counts = {value: sum(d['status'] == value for d in days) for value in ('suggested', 'mixed', 'unknown')}
    filtered = [d for d in days if status == 'all' or d['status'] == status]
    total_days = len(filtered)
    total_pages = max(1, (total_days + 9) // 10)
    page = min(page, total_pages)
    shown = filtered[(page-1)*10:page*10]
    for day in shown:
        day['token'] = signer.dumps(dict(day=day['day'], keys=[g['key'] for g in day['missing']]))
    return render_template('location_days.html', days=shown, year=year, years=years,
                           status=status, counts=counts, total_days=total_days, page=page, total_pages=total_pages)


@app.route('/games/')
def games_default():
    return redirect(url_for('games', year=str(date.today().year)))


@app.route('/games/<year>/')
def games(year):
    """Doubles games page. 50 games per page. Optional ?q= for server-side search."""
    all_years = grab_all_years()
    per_page = 50
    page = max(1, request.args.get('page', 1, type=int))
    search_query = request.args.get('q', '').strip()
    if search_query:
        total = year_games_search_count(year, search_query)
    else:
        total = year_games_count(year)
    total_pages = max(1, (total + per_page - 1) // per_page)
    page = min(page, total_pages)
    offset = (page - 1) * per_page
    if search_query:
        games_list = year_games_paginated_search(year, search_query, limit=per_page, offset=offset)
    else:
        games_list = year_games_paginated(year, limit=per_page, offset=offset)
    page_end = min(page * per_page, total)

    # Group games by day for sticky day headers (games are date DESC, so days are contiguous)
    day_groups = []
    for game in games_list:
        day_raw = str(game[1])[:10].strip()
        label = day_raw
        for fmt in ('%m/%d/%Y', '%m/%d/%y'):
            try:
                label = datetime.strptime(day_raw, fmt).strftime('%A, %b %-d')
                break
            except ValueError:
                continue
        if day_groups and day_groups[-1]['day'] == day_raw:
            day_groups[-1]['games'].append(game)
        else:
            day_groups.append({'day': day_raw, 'label': label, 'games': [game]})

    return render_template('games.html',
        editable_game_ids=_editable_game_ids('games', [g[0] for g in games_list]), games=games_list, year=year, all_years=all_years,
                           page=page, total_pages=total_pages, total_games=total, per_page=per_page, page_end=page_end,
                           search_query=search_query, day_groups=day_groups)


# ============================================
# VOLLIS ROUTES
# ============================================

@app.route('/vollis_stats/')
def vollis_stats_default():
    return redirect(url_for('vollis_stats', year='All years'))

@app.route('/vollis_stats/<year>/')
def vollis_stats(year):
    import one_on_one as singles
    return render_template('vollis_stats.html', **singles.standings(year, singles.selected_format()))

@app.route('/vollis_games/')
def vollis_games_default():
    return redirect(url_for('vollis_games', year='All years'))

@app.route('/vollis_games/<year>/')
def vollis_games(year):
    import one_on_one as singles
    format_name = singles.selected_format()
    rows = singles.games(year, format_name)
    editable = set()
    for source, table in [('vollis', 'vollis_games'), ('other', 'other_games')]:
        ids = _editable_game_ids(table, [g['source_id'] for g in rows if g['source'] == source])
        editable.update(g['id'] for g in rows if g['source'] == source and g['source_id'] in ids)
    return render_template('vollis_games.html', games=singles.tuples(rows, display=True),
        editable_game_ids=editable, all_years=singles.years(format_name), year=year,
        format_name=format_name, one_on_one_formats=singles.formats_by_total_games())


# ============================================
# REDESIGNED OTHER ROUTES
# ============================================

@app.route('/other_stats/')
def other_stats_default():
    return redirect(url_for('other_stats', year='All years'))

@app.route('/other_stats/<year>/')
def other_stats(year):
    """Other stats page."""
    if request.args.get('category'):
        from category_stats import category_results
        result = category_results(_stats_db_path(), request.args['category'], year,
                                  request.args.get('player', ''))
        from time_display import format_game_time
        for table, endpoint in [('games', 'update'), ('vollis_games', 'update_vollis_game'), ('other_games', 'update_other_game')]:
            rows = [g for g in result['games'] if g['source'] == table]
            editable = _editable_game_ids(table, [g['id'] for g in rows]) if rows else set()
            for game in rows:
                game['display_date'] = format_game_time(game.get('game_date'), game.get('entered_timezone'))
                game['editable'] = game['id'] in editable
                game['edit_endpoint'] = endpoint
        return render_template('category_stats.html', **result)
    current_year = str(date.today().year)
    showing_previous_year = False
    display_year = year
    
    all_years = all_other_years()
    games = other_year_games(year)
    if games:
        if len(games) < 30:
            minimum_games = 1
        else:
            minimum_games = len(games) // 30
    else:
        minimum_games = 1
    stats = other_stats_per_year(year, minimum_games)
    
    # If no stats for current year, fall back to previous year
    if not stats and year == current_year and all_years and not any(active_location_filter()):
        previous_year = str(int(current_year) - 1)
        if previous_year in all_years:
            games = other_year_games(previous_year)
            if games:
                minimum_games = max(1, len(games) // 30)
            stats = other_stats_per_year(previous_year, minimum_games)
            display_year = previous_year
            showing_previous_year = True
    
    rare_stats = rare_other_stats_per_year(display_year, minimum_games)
    game_cards = build_other_game_cards(display_year)
    
    # Get today's stats grouped by game name
    today_stats_by_game = todays_other_stats_by_game()
    today_other_games = todays_other_games()

    return render_template('other_stats.html', stats=stats, rare_stats=rare_stats,
        all_years=all_years, minimum_games=minimum_games, year=year,
        display_year=display_year, showing_previous_year=showing_previous_year, game_cards=game_cards,
        today_stats_by_game=today_stats_by_game, today_other_games=today_other_games)

@app.route('/other_games/')
def other_games_default():
    return redirect(url_for('other_games', year='All years'))

@app.route('/other_games/<year>/')
def other_games(year):
    """Other games page."""
    all_years = all_other_years()
    games = convert_other_ampm(other_year_games_raw(year))
    return render_template('other_games.html',
        editable_game_ids=_editable_game_ids('other_games', [g['game_id'] for g in games]), games=games, all_years=all_years, year=year)


@app.route('/other_games/<year>/<game_name>/')
def other_games_by_name(year, game_name):
    """Other games page filtered by game name."""
    from one_on_one import canonical_format
    if canonical_format(game_name):
        return redirect(url_for('vollis_games', year=year, format=canonical_format(game_name)))
    from other_functions import total_game_name_stats
    all_years = all_other_years()
    all_games = convert_other_ampm(other_year_games_raw(year))
    # Filter games by game_name
    games = [g for g in all_games if g.get('game_name') == game_name]
    stats = total_game_name_stats(games)
    return render_template('other_games.html',
        editable_game_ids=_editable_game_ids('other_games', [g['game_id'] for g in games]), games=games, all_years=all_years, year=year, game_name=game_name, stats=stats)


# ============================================
# EDIT ROUTES
# ============================================

@app.route('/edit_stats/')
@login_required
def edit_stats():
    """Hub page linking to all edit game pages"""
    return render_template('edit_stats.html')

@app.route('/edit_games/')
@login_required
def edit_games_default():
    return redirect(url_for('edit_games', year=str(date.today().year)))

@app.route('/edit_games/<year>/')
@login_required
def edit_games(year):
    """Edit doubles games page. 50 games per page. Optional ?q= for server-side search."""
    all_years = grab_all_years()
    per_page = 50
    page = max(1, request.args.get('page', 1, type=int))
    search_query = request.args.get('q', '').strip()
    if search_query:
        total = year_games_search_count(year, search_query)
    else:
        total = year_games_count(year)
    total_pages = max(1, (total + per_page - 1) // per_page)
    page = min(page, total_pages)
    offset = (page - 1) * per_page
    if search_query:
        games = year_games_paginated_search(year, search_query, limit=per_page, offset=offset)
    else:
        games = year_games_paginated(year, limit=per_page, offset=offset)
    page_end = min(page * per_page, total)
    saved = request.args.get('saved')
    deleted = request.args.get('deleted')
    return render_template('edit_games.html',
        editable_game_ids=_editable_game_ids('games', [g[0] for g in games]), games=games, year=year, all_years=all_years,
                           page=page, total_pages=total_pages, total_games=total, per_page=per_page, page_end=page_end,
                           search_query=search_query, saved=saved, deleted=deleted)

@app.route('/edit_vollis_games/')
@login_required
def edit_vollis_games_default():
    return redirect(url_for('edit_vollis_games', year=str(date.today().year)))

@app.route('/edit_vollis_games/<year>/')
@login_required
def edit_vollis_games(year):
    """Edit vollis games page."""
    all_years = all_vollis_years()
    games = vollis_year_games(year)
    return render_template('edit_vollis_games.html',
        editable_game_ids=_editable_game_ids('vollis_games', [g[0] for g in games]), games=games, year=year, all_years=all_years)

@app.route('/edit_other_games/')
@login_required
def edit_other_games_default():
    return redirect(url_for('edit_other_games', year=str(date.today().year)))

@app.route('/edit_other_games/<year>/')
@login_required
def edit_other_games(year):
    """Edit other games page."""
    all_years = all_other_years()
    games = other_year_games(year)
    return render_template('edit_other_games.html',
        editable_game_ids=_editable_game_ids('other_games', [g['game_id'] for g in games]), games=games, year=year, all_years=all_years)


# ============================================
# REDESIGNED ADD GAME ROUTES
# ============================================

@app.route('/ai_summary/')
@login_required
def ai_summary():
    """AI summary page for selecting games to summarize."""
    from private_accounts import data_path
    from ai_summary_games import load_ai_summary_games, latest_owned_game_ids
    with sqlite3.connect(data_path(_stats_db_path())) as conn:
        conn.row_factory = sqlite3.Row
        games = {kind: load_ai_summary_games(conn, kind, session.get('username', ''))
                 for kind in ('doubles', 'vollis', 'other')}
        select_all_ids = {kind: latest_owned_game_ids(conn, kind, session.get('username', ''))
                          for kind in ('doubles', 'vollis', 'other')}
    conn.close()
    doubles_games, vollis_games, other_games = (games[kind] for kind in ('doubles', 'vollis', 'other'))
    return render_template('ai_summary.html',
                           doubles_games=doubles_games,
                           vollis_games=vollis_games,
                           other_games=other_games, select_all_ids=select_all_ids,
                           showing_all=(session.get('username') or '').strip().casefold() == 'kyle')


@app.route('/ai-recaps/')
def my_ai_recaps():
    """Public directory of published AI recap pages."""
    from account_stats_views import recap_authors_for_viewer
    authors = None if is_admin() else recap_authors_for_viewer(_stats_db_path())
    page = max(request.args.get('page', 1, type=int) or 1, 1)
    per_page = 25
    entries, total_entries = adminfx.list_ai_recap_pages(
        page=page, per_page=per_page, usernames=authors,
    )
    total_pages = max((total_entries + per_page - 1) // per_page, 1)
    site_base = (app.config.get('SITE_BASE_URL') or EMAIL_SITE_BASE_URL).rstrip('/')
    entries = [serialize_recap_list_entry(entry, site_base) for entry in entries]
    for entry in entries:
        entry['can_manage'] = bool(session.get('logged_in') and _is_owner_or_admin(entry.get('username')))
    return render_template(
        'ai_recaps.html',
        entries=entries,
        page=page,
        total_pages=total_pages,
        total_entries=total_entries,
        showing_all=authors is None,
    )


@app.context_processor
def inject_recap_subscription_token():
    def recap_subscription_token():
        if 'recap_subscription_token' not in session:
            session['recap_subscription_token'] = secrets.token_urlsafe(32)
        return session['recap_subscription_token']
    return {'recap_subscription_token': recap_subscription_token}


@app.route('/ai-recaps/subscribe', methods=['POST'])
def subscribe_ai_recaps():
    token = request.form.get('subscription_token', '')
    if not token or not secrets.compare_digest(token.encode(), session.get('recap_subscription_token', '').encode()):
        abort(400)
    try:
        recap_subscriptions.subscribe(request.form.get('email'))
    except ValueError as exc:
        flash(str(exc), 'error')
    else:
        flash("You're subscribed to future AI recap emails. You can unsubscribe from any recap email.", 'success')
    return redirect(url_for('my_ai_recaps'))


@app.context_processor
def inject_ai_library_limits():
    from ai_library import limits
    return {'ai_library_limits': limits()}


@app.route('/ai-library/<kind>/<share_id>/pin', methods=['POST'])
@login_required
def pin_ai_library_item(kind, share_id):
    from ai_library import set_pin
    token = request.form.get('subscription_token', '')
    if not token or not secrets.compare_digest(token.encode(), session.get('recap_subscription_token', '').encode()):
        abort(400)
    if kind not in ('recap', 'flyer') or request.form.get('pinned') not in ('0', '1'):
        abort(400)
    try:
        set_pin(kind, share_id, request.form['pinned'] == '1', _is_owner_or_admin)
    except KeyError:
        abort(404)
    except PermissionError:
        abort(403)
    flash('Favorite protected.' if request.form['pinned'] == '1' else 'Favorite unpinned. It can be removed after a future creation.', 'success')
    return redirect(url_for('my_ai_recaps' if kind == 'recap' else 'my_ai_flyers',
                            page=max(request.form.get('page', 1, type=int) or 1, 1)))


@app.route('/ai-recaps/delete', methods=['POST'])
@login_required
def my_ai_recaps_delete():
    """Delete one of the current user's published AI recap pages."""
    share_id = (request.form.get('share_id') or '').strip()
    page = max(request.form.get('page', 1, type=int) or 1, 1)
    if not share_id:
        flash('No recap selected.', 'error')
        return redirect(url_for('my_ai_recaps', page=page))

    row = adminfx.get_ai_recap_page(share_id)
    if not row:
        flash('Recap not found.', 'error')
        return redirect(url_for('my_ai_recaps', page=page))

    if not _is_owner_or_admin(row.get('username')):
        flash('You can only delete AI recaps you created.', 'error')
        return redirect(url_for('my_ai_recaps', page=page))

    if adminfx.delete_ai_recap_page(share_id):
        subject = (row.get('subject') or 'Game Recap').strip()
        log_activity(
            'Deleted AI recap',
            target=share_id,
            summary=subject,
        )
        flash(f'Deleted recap "{subject}".', 'success')
    else:
        flash('Recap not found.', 'error')
    return redirect(url_for('my_ai_recaps', page=page))


@app.route('/flyers/')
def my_ai_flyers():
    """Public directory of published flyer pictures, with owner controls."""
    import flyer_functions as flyerfx

    page = max(request.args.get('page', 1, type=int) or 1, 1)
    per_page = 25
    entries, total_entries = flyerfx.list_flyer_pages(
        page=page, per_page=per_page,
    )
    total_pages = max((total_entries + per_page - 1) // per_page, 1)
    site_base = (app.config.get('SITE_BASE_URL') or EMAIL_SITE_BASE_URL).rstrip('/')
    entries = [serialize_flyer_list_entry(entry, site_base) for entry in entries]
    return render_template(
        'ai_flyers.html',
        entries=entries,
        page=page,
        total_pages=total_pages,
        total_entries=total_entries,
        showing_all=True,
    )


@app.route('/flyers/delete', methods=['POST'])
@login_required
def my_ai_flyers_delete():
    """Delete one of the current user's flyer pages."""
    import flyer_functions as flyerfx

    share_id = (request.form.get('share_id') or '').strip()
    page = max(int(request.form.get('page', 1) or 1), 1)
    if not share_id:
        flash('No flyer selected.', 'error')
        return redirect(url_for('my_ai_flyers', page=page))

    row = flyerfx.get_flyer_page(share_id)
    if not row:
        flash('Flyer not found.', 'error')
        return redirect(url_for('my_ai_flyers', page=page))

    if not _is_owner_or_admin(row.get('username')):
        flash('You can only delete flyers you created.', 'error')
        return redirect(url_for('my_ai_flyers', page=page))

    if flyerfx.delete_flyer_page(share_id):
        label = _flyer_sport_label(row.get('game_type'), row.get('game_name'))
        log_activity(
            'Deleted flyer',
            target=share_id,
            summary=label,
        )
        flash(f'Deleted {label} flyer.', 'success')
    else:
        flash('Flyer not found.', 'error')
    return redirect(url_for('my_ai_flyers', page=page))


def _serialize_ai_summary_game(game_type, game):
    """Normalize a game row for the AI summary search API."""
    if game_type == 'doubles':
        return {
            'id': game[0],
            'date': game[1],
            'winner_names': [n for n in (game[2], game[3]) if n],
            'winners': f'{game[2]} & {game[3]}',
            'winner_score': game[4],
            'loser_names': [n for n in (game[5], game[6]) if n],
            'losers': f'{game[5]} & {game[6]}',
            'loser_score': game[7],
        }
    if game_type == 'vollis':
        return {
            'id': game[0],
            'date': game[1],
            'winner_names': [game[2]] if game[2] else [],
            'winners': game[2],
            'winner_score': game[3],
            'loser_names': [game[4]] if game[4] else [],
            'losers': game[4],
            'loser_score': game[5],
        }
    return {
        'id': game['game_id'],
        'date': game['game_date'],
        'game_name': game.get('game_name') or '',
        'is_tie': game.get('is_tie', False),
        'winners': game.get('winners') or [],
        'losers': game.get('losers') or [],
        'winner_score': game.get('winner_score'),
        'loser_score': game.get('loser_score'),
    }


@app.route('/api/ai_summary_game_search/')
@api_login_required
def api_ai_summary_game_search():
    """Search recap entries with Kyle’s wider visibility and normal owner filtering."""
    from private_accounts import data_path
    from ai_summary_games import load_ai_summary_games, latest_owned_game_ids

    q = (request.args.get('q') or '').strip()
    game_type = (request.args.get('game_type') or 'doubles').strip().lower()
    limit = min(max(request.args.get('limit', 50, type=int), 1), 100)

    if game_type not in ('doubles', 'vollis', 'other'):
        game_type = 'doubles'
    with sqlite3.connect(data_path(_stats_db_path())) as conn:
        conn.row_factory = sqlite3.Row
        games = load_ai_summary_games(conn, game_type, session.get('username', ''), q, limit)
        select_all_ids = latest_owned_game_ids(conn, game_type, session.get('username', ''))
    conn.close()

    return jsonify({
        'success': True,
        'query': q,
        'select_all_ids': select_all_ids,
        'game_type': game_type,
        'games': [_serialize_ai_summary_game(game_type, game) for game in games],
    })

def _roster_players_for_games(game_ids, game_type):
    """Alphabetical unique player names for the selected games."""
    from email_content import _ordered_email_image_players
    try:
        _games, players, _game_name, _location = _load_games_and_players_for_recap(game_type, game_ids)
    except Exception:
        return []
    return _ordered_email_image_players(players)


def build_ai_roster_cards(player_names):
    """Build editable player cards in the creator's own account."""
    if not player_names:
        return []
    rows = []
    for name in player_names:
        row = _ensure_player_record(name)
        if row:
            rows.append(row)
    return build_player_list_cards(rows)


def build_ai_recap_roster_cards(player_names):
    """Show the same pictures on the recap roster that the illustration will use."""
    from recap_pictures import recap_picture_fallbacks

    cards = build_ai_roster_cards(player_names)
    fallbacks = recap_picture_fallbacks([card['name'] for card in cards])
    for card in cards:
        picture = fallbacks.get(card['name'])
        if picture:
            card.update(
                photoUrl=url_for('static', filename=picture['photo']) if picture['photo'] else None,
                faceFocus=picture['focus'],
                aiImageUrl=_cache_busted_static_url(picture['character']),
                usesKTStatsPicture=True,
            )
    return cards


@app.route('/select_ai_prompt/', methods=['POST'])
@login_required
def select_ai_prompt():
    """Review each player's face photo and signature look before style selection."""
    selected_game_ids = request.form.getlist('game_ids')
    game_type = request.form.get('game_type', 'doubles')
    if not selected_game_ids:
        flash('Please select at least one game.', 'error')
        return redirect(url_for('ai_summary'))
    roster_names = _roster_players_for_games(selected_game_ids, game_type)
    return render_template(
        'ai_summary_roster.html',
        game_ids=selected_game_ids,
        game_type=game_type,
        player_cards=build_ai_recap_roster_cards(roster_names),
    )


@app.route('/select_ai_style/', methods=['POST'])
@login_required
def select_ai_style():
    """Show the combined recap prompt and illustration options after roster review."""
    selected_game_ids = request.form.getlist('game_ids')
    game_type = request.form.get('game_type', 'doubles')
    if not selected_game_ids:
        flash('Please select at least one game.', 'error')
        return redirect(url_for('ai_summary'))
    return _render_select_ai_prompt(selected_game_ids, game_type)


def _render_select_ai_prompt(
    game_ids, game_type, prompt_style='', custom_prompt='', image_details='',
    illustration_players=None, error=None, image_mode='none',
):
    """Re-show the recap prompt with prior input after a recoverable error."""
    from contextlib import closing
    from ai_summary_games import load_ai_summary_selection
    from private_accounts import data_path
    selection = None
    try:
        with closing(sqlite3.connect(data_path(_stats_db_path()))) as conn:
            conn.row_factory = sqlite3.Row
            selection = load_ai_summary_selection(conn, game_type, session.get('username', ''), game_ids)
    except Exception:
        # A stale selection or unavailable database must not erase the draft.
        app.logger.exception('Could not load recap selection for prompt review')
    return render_template(
        'select_prompt.html',
        game_ids=game_ids,
        game_type=game_type,
        custom_prompt_value=custom_prompt or '',
        image_details_value=image_details or '',
        image_mode_value=_normalize_image_mode(image_mode),
        prompt_error=str(error) if error else '',
        selection=selection,
        worker_alive=ai_jobs.daemon_is_alive(),
    )


@app.route('/preview_ai_summary_with_prompt/', methods=['POST'])
@login_required
def preview_ai_summary_with_prompt():
    """Generate AI summary with selected prompt style.

    When the background worker is running, queue the job so the user can browse
    other pages via the menu. Otherwise generate synchronously in this request.
    """
    selected_game_ids = request.form.getlist('game_ids')
    prompt_style = request.form.get('prompt_style', 'default')
    custom_prompt = request.form.get('custom_prompt', '')
    game_type = request.form.get('game_type', 'doubles')
    image_mode = _normalize_image_mode(request.form.get('image_mode'))
    illustration_details = (request.form.get('image_details') or '').strip()
    image_details = illustration_details
    illustration_players = []
    
    if not selected_game_ids:
        flash('Please select at least one game.', 'error')
        return redirect(url_for('ai_summary'))

    def stay_on_prompt(error):
        return _render_select_ai_prompt(
            selected_game_ids,
            game_type,
            prompt_style=prompt_style,
            custom_prompt=custom_prompt,
            image_details=illustration_details,
            image_mode=image_mode,
            error=error,
        )

    # Prefer background generation so Menu navigation doesn't cancel the work.
    if ai_jobs.daemon_is_alive():
        username = session.get('username') or 'unknown'
        job_id = ai_jobs.enqueue_job(
            username,
            selected_game_ids,
            game_type,
            prompt_style,
            custom_prompt,
            image_mode=image_mode,
            image_details=image_details,
            illustration_players=illustration_players,
        )
        log_activity(
            'Queued AI recap publish',
            summary=(
                f'job #{job_id}: {game_type} for {len(selected_game_ids)} game(s), '
                f'style "{prompt_style}"'
            ),
        )
        session['ai_summary_job_id'] = job_id
        return redirect(url_for('index'))

    try:
        if game_type == 'vollis':
            payload = build_vollis_email_payload(
                selected_game_ids, prompt_style=prompt_style, custom_prompt=custom_prompt,
                image_mode=image_mode, image_details=image_details,
                illustration_players=illustration_players,
            )
        elif game_type == 'other':
            payload = build_other_email_payload(
                selected_game_ids, prompt_style=prompt_style, custom_prompt=custom_prompt,
                image_mode=image_mode, image_details=image_details,
                illustration_players=illustration_players,
            )
        else:
            payload = build_doubles_email_payload(
                selected_game_ids, prompt_style=prompt_style, custom_prompt=custom_prompt,
                image_mode=image_mode, image_details=image_details,
                illustration_players=illustration_players,
            )
    except ValueError as ve:
        log_activity('AI summary failed', summary=f'{game_type} summary for {len(selected_game_ids)} game(s): {str(ve)[:200]}')
        return stay_on_prompt(ve)
    except Exception as e:
        app.logger.exception('AI summary payload failed')
        log_activity('AI summary failed', summary=f'{game_type} summary for {len(selected_game_ids)} game(s): {str(e)[:200]}')
        return stay_on_prompt(f'Failed to prepare summary preview: {str(e)}')

    _save_ai_prompt_log(payload, prompt_style, custom_prompt, selected_game_ids)

    img_note = _ai_image_log_note(payload)
    log_activity('Generated AI summary', summary=(
        f'{game_type} summary for {len(selected_game_ids)} game(s), style "{prompt_style}"'
        + img_note
    ))

    try:
        share_id = _publish_ai_recap(
            payload, prompt_style, custom_prompt, selected_game_ids,
        )
        log_activity(
            'Published AI recap',
            target=share_id,
            summary=f'{game_type} recap published at /recap/{share_id}',
        )
        flash('Your recap is ready. Open Recaps to read it.', 'success')
        return redirect(url_for('index'))
    except Exception as e:
        app.logger.exception('AI recap publish failed')
        return stay_on_prompt(f'Failed to publish recap: {str(e)}')


@app.route('/ai_summary/job/<int:job_id>/')
@login_required
def ai_summary_job_status(job_id):
    """Waiting page while a background AI recap job runs — menu stays available."""
    job = ai_jobs.get_job(job_id)
    if not job:
        abort(404)
    if not _can_access_job(job):
        abort(403)
    if job.get('status') == 'completed' and job.get('share_id'):
        return redirect(url_for('view_ai_recap', share_id=job['share_id'], published=1))
    edit_url = _ai_recap_edit_url(job)
    if edit_url:
        return redirect(edit_url)
    return render_template('ai_summary_job.html', job=job, job_id=job_id)


def _ai_recap_edit_url(job):
    """Only the creator can retry a failed recap using their selected games."""
    if (job.get('status') == 'failed' and (job.get('job_type') or 'recap') == 'recap'
            and (job.get('username') or '').casefold() == (session.get('username') or '').casefold()):
        return url_for('edit_ai_summary_job', job_id=job['id'])
    return ''


@app.route('/ai_summary/job/<int:job_id>/edit/')
@login_required
def edit_ai_summary_job(job_id):
    """Recover the original draft from a failed job; a GET never retries it."""
    job = ai_jobs.get_job(job_id)
    if not job:
        abort(404)
    if (job.get('username') or '').casefold() != (session.get('username') or '').casefold():
        abort(403)
    if not _ai_recap_edit_url(job):
        return redirect(url_for('ai_summary_job_status', job_id=job_id))
    if session.get('ai_summary_job_id') == job_id:
        session.pop('ai_summary_job_id', None)
    game_ids = json.loads(job.get('game_ids_json') or '[]')
    return _render_select_ai_prompt(
        game_ids, job.get('game_type') or 'doubles',
        custom_prompt=job.get('custom_prompt') or '',
        image_details=job.get('image_details') or '',
        image_mode=job.get('image_mode') or 'none',
        error=job.get('error') or 'Recap generation failed. Please try again.',
    )


@app.context_processor
def inject_ai_summary_progress():
    job_id = session.get('ai_summary_job_id')
    if not job_id or not session.get('logged_in'):
        return {}
    job = ai_jobs.get_job(job_id)
    if not job or not _can_access_job(job):
        session.pop('ai_summary_job_id', None)
        return {}
    edit_url = _ai_recap_edit_url(job)
    # Keep a failed draft reachable across navigation until its creator opens it.
    if job.get('status') == 'completed' or (job.get('status') == 'failed' and not edit_url):
        session.pop('ai_summary_job_id', None)
    progress = {key: job.get(key) for key in ('id', 'status', 'error', 'share_id')}
    progress['edit_url'] = edit_url
    return {'ai_summary_progress_job': progress}


@app.route('/api/ai_summary_job/<int:job_id>/')
@api_login_required
def api_ai_summary_job_status(job_id):
    """JSON status for background AI recap jobs."""
    job = ai_jobs.get_job(job_id)
    if not job:
        return jsonify({'success': False, 'error': 'Job not found.'}), 404
    if not _can_access_job(job):
        return jsonify({'success': False, 'error': 'Not allowed.'}), 403
    share_id = job.get('share_id') or ''
    summary = (job.get('result_summary') or '').strip()
    ai_image_url = ''
    if (job.get('job_type') or '') == 'player_ai_image' and (job.get('status') or '') == 'completed':
        if summary.startswith('/') or summary.startswith('http'):
            ai_image_url = summary
    return jsonify({
        'success': True,
        'job_id': job_id,
        'status': job.get('status') or 'pending',
        'error': job.get('error') or '',
        'share_id': share_id,
        'result_summary': summary,
        'ai_image_url': ai_image_url,
        'edit_url': _ai_recap_edit_url(job),
        'recap_url': (
            url_for('view_ai_recap', share_id=share_id, published=1)
            if share_id else ''
        ),
    })


@app.route('/api/flyer_prompts/', methods=['POST'])
@api_login_required
def api_flyer_prompts():
    """Return the default flyer prompt for the current selection."""
    from email_content import build_flyer_scene_prompt

    data = request.get_json(silent=True) or {}
    players = data.get('players') or []
    if isinstance(players, str):
        players = [players]
    cleaned = []
    seen = set()
    for name in players:
        name = (name or '').strip()
        if not name:
            continue
        key = name.lower()
        if key in seen:
            continue
        seen.add(key)
        cleaned.append(name)

    game_type = (data.get('game_type') or 'doubles').strip().lower()
    if game_type not in ('doubles', 'vollis', 'other'):
        game_type = 'doubles'

    try:
        scene_prompt = build_flyer_scene_prompt(
            cleaned,
            game_type,
            event_date=(data.get('event_date') or '').strip(),
            event_time=(data.get('event_time') or '').strip(),
            location=(data.get('location') or '').strip(),
            game_name=(data.get('game_name') or '').strip() or None,
            image_details=(data.get('image_details') or '').strip(),
            season_id=data.get('season_id') or '',
        )
    except ValueError as error:
        return jsonify(error=str(error)), 400
    # solos kept empty for older create_flyer.js that still reads the key.
    return jsonify({'solos': [], 'scene_prompt': scene_prompt})


def _flyer_form_template_kwargs(all_players, payload):
    """Template kwargs to re-show the create-flyer form with prior values."""
    from seasons import available_seasons

    return {
        'players': all_players,
        'selected_players': payload.get('players') or [],
        'game_type': payload.get('game_type') or 'doubles',
        'game_name': payload.get('game_name') or '',
        'event_date': payload.get('event_date') or '',
        'event_time': payload.get('event_time') or '',
        'location': payload.get('location') or '',
        'image_details': payload.get('image_details') or '',
        'solo_prompts': payload.get('custom_solo_prompts') or {},
        'scene_prompt': payload.get('scene_prompt') or '',
        'season_id': payload.get('season_id') or '',
        'seasons': available_seasons(),
    }


def _flyer_player_names(player_rows):
    """Return one canonical search suggestion per visible player name."""
    return unique_player_names(
        row[1] for row in (player_rows or []) if row and len(row) > 1
    )


def _validate_flyer_payload(payload):
    """Return an error message if the flyer form payload is incomplete."""
    if not payload.get('players'):
        return 'Select at least one player.'
    if payload.get('game_type') == 'other' and not payload.get('game_name'):
        return 'Enter a game name for Other.'
    if not payload.get('event_date') or not payload.get('event_time') or not payload.get('location'):
        return 'Date, time, and location are required.'
    if payload.get('season_id'):
        from seasons import read_available_season
        try:
            with read_available_season(payload['season_id']):
                pass
        except ValueError as error:
            return str(error)
    return None


@app.route('/create_flyer/', methods=['GET', 'POST'])
@login_required
def create_flyer():
    """Form to pick players and event details for an Instagram flyer."""
    from player_functions import get_all_players

    # Keep get_all_players() order (games played desc) for search suggestions.
    all_players = _flyer_player_names(get_all_players())

    if request.method == 'GET':
        return render_template(
            'create_flyer.html',
            **_flyer_form_template_kwargs(all_players, {'event_date': date.today().isoformat()}),
        )

    # POST re-shows the form (e.g. Back from roster review).
    payload = _parse_flyer_form()
    return render_template(
        'create_flyer.html',
        **_flyer_form_template_kwargs(all_players, payload),
    )


@app.route('/create_flyer/roster/', methods=['POST'])
@login_required
def create_flyer_roster():
    """Review each player's face photo and signature look before generating."""
    from player_functions import get_all_players

    all_players = _flyer_player_names(get_all_players())
    payload = _parse_flyer_form()
    form_kwargs = _flyer_form_template_kwargs(all_players, payload)
    error = _validate_flyer_payload(payload)
    if error:
        flash(error, 'error')
        return render_template('create_flyer.html', **form_kwargs)

    return render_template(
        'create_flyer_roster.html',
        player_cards=build_ai_roster_cards(payload['players']),
        flyer=payload,
        season_name=next((season['name'] for season in form_kwargs['seasons']
                          if season['id'] == payload.get('season_id')), ''),
        worker_alive=ai_jobs.daemon_is_alive(),
    )


@app.route('/create_flyer/generate/', methods=['POST'])
@login_required
def create_flyer_generate():
    """Generate Instagram flyer after roster review."""
    from player_functions import get_all_players
    import flyer_functions as flyerfx

    all_players = _flyer_player_names(get_all_players())
    payload = _parse_flyer_form()
    form_kwargs = _flyer_form_template_kwargs(all_players, payload)
    error = _validate_flyer_payload(payload)
    if error:
        flash(error, 'error')
        return render_template('create_flyer.html', **form_kwargs)

    username = session.get('username') or 'unknown'

    if ai_jobs.daemon_is_alive():
        job_id = ai_jobs.enqueue_flyer_job(username, payload)
        log_activity(
            'Queued flyer',
            summary=(
                f'job #{job_id}: {_flyer_sport_label(payload["game_type"], payload["game_name"])} '
                f'for {len(payload["players"])} player(s)'
            ),
            username=username,
        )
        return redirect(url_for('flyer_job_status', job_id=job_id))

    try:
        share_id = _generate_and_publish_flyer(username, payload)
    except Exception as e:
        app.logger.exception('Flyer generation failed')
        flash(f'Failed to create flyer: {e}', 'error')
        return render_template('create_flyer.html', **form_kwargs)

    row = flyerfx.get_flyer_page(share_id) or {}
    if row.get('flyer_image_error') and not row.get('flyer_image_url'):
        flash(row.get('flyer_image_error'), 'error')
    else:
        log_activity(
            'Published flyer',
            target=share_id,
            summary=(
                f'{_flyer_sport_label(payload["game_type"], payload["game_name"])} '
                f'flyer for {len(payload["players"])} player(s)'
            ),
            username=username,
        )
        flash('Flyer created.', 'success')
    return redirect(url_for('view_flyer', share_id=share_id))


@app.route('/create_flyer/job/<int:job_id>/')
@login_required
def flyer_job_status(job_id):
    """Waiting page while a background flyer job runs."""
    job = ai_jobs.get_job(job_id)
    if not job:
        abort(404)
    if not _can_access_job(job):
        abort(403)
    if job.get('status') == 'completed' and job.get('share_id'):
        return redirect(url_for('view_flyer', share_id=job['share_id']))
    return render_template('flyer_job.html', job=job, job_id=job_id)


@app.route('/flyer/<share_id>/')
def view_flyer(share_id):
    """Flyer page for the creator to save or download the picture and remake it."""
    import flyer_functions as flyerfx
    from email_content import (
        build_flyer_scene_prompt,
        cleanup_expired_solo_images,
        delete_solo_image_files,
        filter_existing_solo_images,
    )

    row = flyerfx.get_flyer_page(share_id)
    if not row:
        abort(404)

    cleanup_expired_solo_images()
    # Legacy flyers may still have intermediate caricatures on disk; drop them.
    if row.get('solo_images'):
        legacy_solos = filter_existing_solo_images(row.get('solo_images') or [])
        delete_solo_image_files(legacy_solos)
        flyerfx.update_flyer_page(share_id, solo_images=[])

    show_creator_view = bool(
        session.get('logged_in')
        and _is_owner_or_admin(row.get('username'))
    )
    can_remake = show_creator_view

    players = row.get('players') or []
    game_type = row.get('game_type') or 'doubles'
    game_name = row.get('game_name') or ''
    scene_prompt = (row.get('scene_prompt') or '').strip()
    if can_remake and not scene_prompt and players:
        scene_prompt = build_flyer_scene_prompt(
            players,
            game_type,
            event_date=row.get('event_date') or '',
            event_time=row.get('event_time') or '',
            location=row.get('location') or '',
            game_name=game_name or None,
            image_details=row.get('image_details') or '',
        )

    share_url = url_for('view_flyer', share_id=share_id, _external=True)
    flyer_title = row.get('title') or _flyer_sport_label(game_type, game_name) + ' Flyer'

    return render_template(
        'flyer.html',
        share_id=share_id,
        share_url=share_url,
        flyer_title=flyer_title,
        sport_label=_flyer_sport_label(game_type, game_name),
        players=players,
        game_type=game_type,
        event_date=row.get('event_date') or '',
        event_time=row.get('event_time') or '',
        location=row.get('location') or '',
        flyer_image_url=row.get('flyer_image_url') or '',
        flyer_image_error=row.get('flyer_image_error') or '' if show_creator_view else '',
        solo_images=[],
        scene_prompt=scene_prompt if can_remake else '',
        show_creator_view=show_creator_view,
        can_remake=can_remake,
    )


@app.route('/flyer/<share_id>/download.jpg')
def download_flyer(share_id):
    """Force-download the 4:5 flyer JPEG."""
    import flyer_functions as flyerfx
    from flask import send_file
    from email_content import _email_image_path_from_url

    row = flyerfx.get_flyer_page(share_id)
    if not row:
        abort(404)
    url = row.get('flyer_image_url') or ''
    path = _email_image_path_from_url(url)
    if not path or not os.path.isfile(path):
        abort(404)
    return send_file(
        path,
        mimetype='image/jpeg',
        as_attachment=True,
        download_name=f'{share_id}-flyer.jpg',
        max_age=0,
    )


@app.route('/flyer/<share_id>/remake-image/', methods=['POST'])
@login_required
def remake_flyer_image(share_id):
    """Regenerate the group flyer using uploaded player face photos."""
    from ai_library_edit import remake_response
    def respond(message, success=False, status=400):
        return remake_response(message, 'view_flyer', share_id, success=success, status=status)
    data = request.get_json(silent=True) if request.is_json else request.form
    if not isinstance(data, dict) and request.is_json:
        return respond('Enter valid remake instructions.')
    for field in ('scene_prompt', 'custom_prompt'):
        if field in data and not isinstance(data[field], str):
            return respond('Enter valid remake instructions.')
    import flyer_functions as flyerfx
    from email_content import (
        ImageGenerationError,
        ai_api_key_error_message,
        delete_solo_image_files,
        generate_flyer_image,
        require_ai_api_key,
    )

    row = flyerfx.get_flyer_page(share_id)
    if not row:
        abort(404)
    if not _is_owner_or_admin(row.get('username')):
        return respond('Only the creator or an admin can remake this flyer.', status=403)

    try:
        api_key = require_ai_api_key()
    except ValueError:
        return respond(ai_api_key_error_message())

    players = row.get('players') or []
    if not players:
        return respond('This flyer has no players to remake.')

    scene_prompt = (data.get('scene_prompt') or '').strip()
    old_url = row.get('flyer_image_url') or ''
    old_solos = row.get('solo_images') or []

    try:
        from private_accounts import ai_account_context
        with ai_account_context(app, _stats_db_path(), row.get('username') or ''):
            new_url, _path, _prompt, _solo_images, used_scene = generate_flyer_image(
                api_key,
                players,
                row.get('game_type') or 'doubles',
                event_date=row.get('event_date') or '',
                event_time=row.get('event_time') or '',
                location=row.get('location') or '',
                game_name=row.get('game_name') or None,
                image_details=row.get('image_details') or '',
                custom_scene_prompt=scene_prompt or None,
                season_id=row.get('season_id') or '',
            )
    except ImageGenerationError as e:
        flyerfx.update_flyer_page(
            share_id,
            flyer_image_error=str(e),
            scene_prompt=scene_prompt,
            solo_images=[],
        )
        delete_solo_image_files(old_solos)
        return respond(f'Failed to remake flyer: {e}')
    except Exception as e:
        app.logger.exception('Flyer remake failed')
        return respond(f'Failed to remake flyer: {e}')

    delete_solo_image_files(old_solos)

    flyerfx.update_flyer_page(
        share_id,
        flyer_image_url=new_url,
        flyer_image_error='',
        scene_prompt=used_scene or scene_prompt,
        solo_images=[],
    )

    if old_url and old_url != new_url:
        old_path = _hero_image_path_from_url(old_url)
        if old_path:
            try:
                os.remove(old_path)
            except OSError:
                pass

    log_activity('Remade flyer', summary=f'Regenerated flyer /flyer/{share_id}')
    return respond('Flyer remade.', success=True)


@app.route('/flyer/<share_id>/remake-solo/', methods=['POST'])
@login_required
def remake_flyer_solo(share_id):
    """Regenerate one flyer solo caricature."""
    import flyer_functions as flyerfx
    from email_content import (
        ImageGenerationError,
        ai_api_key_error_message,
        delete_solo_image_files,
        filter_existing_solo_images,
        generate_flyer_solo_caricature,
        require_ai_api_key,
    )

    row = flyerfx.get_flyer_page(share_id)
    if not row:
        abort(404)
    if not _is_owner_or_admin(row.get('username')):
        flash('Only the creator can remake this caricature.', 'error')
        return redirect(url_for('view_flyer', share_id=share_id))

    player_name = (request.form.get('player_name') or '').strip()
    if not player_name:
        flash('Which player caricature should be remade?', 'error')
        return redirect(url_for('view_flyer', share_id=share_id))

    custom_prompt = (request.form.get('solo_prompt') or '').strip()
    try:
        api_key = require_ai_api_key()
    except ValueError:
        flash(ai_api_key_error_message(), 'error')
        return redirect(url_for('view_flyer', share_id=share_id))

    solo_images = filter_existing_solo_images(row.get('solo_images') or [])
    match_idx = None
    for index, item in enumerate(solo_images):
        if (item.get('name') or '').strip().lower() == player_name.lower():
            match_idx = index
            player_name = item.get('name') or player_name
            break
    if match_idx is None:
        flash(f'No caricature found for {player_name}.', 'error')
        return redirect(url_for('view_flyer', share_id=share_id))

    old_item = solo_images[match_idx]
    try:
        new_item = generate_flyer_solo_caricature(
            api_key, player_name, custom_prompt=custom_prompt or None,
        )
    except ImageGenerationError as e:
        flash(f'Failed to remake caricature for {player_name}: {e}', 'error')
        return redirect(url_for('view_flyer', share_id=share_id))
    except Exception as e:
        app.logger.exception('Flyer remake solo failed')
        flash(f'Failed to remake caricature for {player_name}: {e}', 'error')
        return redirect(url_for('view_flyer', share_id=share_id))

    solo_images[match_idx] = new_item
    delete_solo_image_files([old_item])
    flyerfx.update_flyer_page(share_id, solo_images=solo_images)
    log_activity(
        'Remade flyer solo',
        summary=f'Regenerated {player_name} portrait for /flyer/{share_id}',
    )
    flash(
        f'Remade caricature for {player_name}. Remake the flyer to use it in the final image.',
        'success',
    )
    return redirect(url_for('view_flyer', share_id=share_id))


@app.route('/flyer/<share_id>/upload-solo/', methods=['POST'])
@login_required
def upload_flyer_solo(share_id):
    """Replace one flyer solo with an uploaded image."""
    import flyer_functions as flyerfx
    from email_content import filter_existing_solo_images, save_uploaded_email_image

    row = flyerfx.get_flyer_page(share_id)
    if not row:
        abort(404)
    if not _is_owner_or_admin(row.get('username')):
        flash('Only the creator can change this flyer.', 'error')
        return redirect(url_for('view_flyer', share_id=share_id))

    player_name = (request.form.get('player_name') or '').strip()
    if not player_name:
        flash('Which player picture should be replaced?', 'error')
        return redirect(url_for('view_flyer', share_id=share_id))

    solo_images = filter_existing_solo_images(row.get('solo_images') or [])
    match_idx = None
    for index, item in enumerate(solo_images):
        if (item.get('name') or '').strip().lower() == player_name.lower():
            match_idx = index
            player_name = item.get('name') or player_name
            break
    if match_idx is None:
        flash(f'No caricature found for {player_name}.', 'error')
        return redirect(url_for('view_flyer', share_id=share_id))

    try:
        from email_content import SOLO_IMAGE_PREFIX
        new_url, new_path = save_uploaded_email_image(
            request.files.get('image'), prefix=SOLO_IMAGE_PREFIX,
        )
    except ValueError as e:
        flash(str(e), 'error')
        return redirect(url_for('view_flyer', share_id=share_id))
    except Exception as e:
        app.logger.exception('Flyer solo upload failed')
        flash(f'Failed to upload picture: {e}', 'error')
        return redirect(url_for('view_flyer', share_id=share_id))

    from email_content import delete_solo_image_files

    old_item = solo_images[match_idx]
    solo_images[match_idx] = {
        'name': player_name,
        'url': new_url,
        'path': new_path,
        'prompt': old_item.get('prompt') or '',
    }
    delete_solo_image_files([old_item])
    flyerfx.update_flyer_page(share_id, solo_images=solo_images)
    flash(
        f'Uploaded picture for {player_name}. Remake the flyer to use it in the final image.',
        'success',
    )
    return redirect(url_for('view_flyer', share_id=share_id))


@app.route('/recap/<share_id>/')
def view_ai_recap(share_id):
    """Public shareable AI recap page."""
    from recap_seasons import recap_with_season_stats
    from email_content import (
        cleanup_expired_solo_images,
        delete_solo_image_files,
        filter_existing_solo_images,
    )

    row = adminfx.get_ai_recap_page(share_id)
    if not row:
        abort(404)

    cleanup_expired_solo_images()
    # Legacy recaps may still have intermediate caricatures on disk; drop them.
    try:
        legacy_solos = json.loads(row.get('solo_images_json') or '[]')
    except (json.JSONDecodeError, TypeError):
        legacy_solos = []
    if legacy_solos:
        delete_solo_image_files(filter_existing_solo_images(legacy_solos))
        adminfx.update_ai_recap_page(share_id, solo_images_json='[]')

    can_manage = bool(session.get('logged_in') and _is_owner_or_admin(row.get('username')))
    show_creator_view = request.args.get('published') == '1'

    created_at = row.get('created_at') or ''
    if isinstance(created_at, str) and len(created_at) >= 16:
        created_at_fmt = created_at[:16].replace('T', ' ')
    else:
        created_at_fmt = str(created_at)

    can_remake = show_creator_view and can_manage

    remake_summary_prompt = ''
    remake_scene_prompt = ''
    game_type = row.get('game_type') or 'doubles'
    if can_remake:
        from email_content import recap_writer_notes
        remake_summary_prompt = recap_writer_notes(
            (row.get('style_instructions') or '').strip()
            or (row.get('custom_prompt') or '').strip()
        )

    # Rebuild the group-scene prompt for the Remake picture panel when needed.
    if can_remake:
        from email_content import build_scene_image_prompt, session_stats_for_illustration
        remake_scene_prompt = (row.get('scene_prompt') or '').strip()
        try:
            game_ids = json.loads(row.get('game_ids_json') or '[]')
        except (json.JSONDecodeError, TypeError):
            game_ids = []
        if game_ids and not remake_scene_prompt:
            try:
                from private_accounts import ai_account_context
                with ai_account_context(app, _stats_db_path(), row.get('username') or ''):
                    games_for_prompt, players, game_name, recap_location = _load_games_and_players_for_recap(
                        game_type, game_ids,
                    )
                    if players:
                        remake_scene_prompt = build_scene_image_prompt(
                            game_type, players, game_name=game_name,
                            image_details=(row.get('image_details') or '').strip(),
                            player_stats=session_stats_for_illustration(game_type, games_for_prompt),
                            location=recap_location,
                        )
            except Exception:
                app.logger.warning('Could not rebuild recap picture prompt', exc_info=True)

    from email_content import ensure_recap_og_image

    site_base = (app.config.get('SITE_BASE_URL') or EMAIL_SITE_BASE_URL).rstrip('/')
    hero_image_url = adminfx.absolutize_hero_image_url(
        adminfx.ensure_recap_hero_image_url(share_id, row),
        site_base,
    )
    # Warm the on-disk OG JPEG cache when possible (WhatsApp requires <600KB).
    og_preview = ensure_recap_og_image(hero_image_url) if hero_image_url else {}
    og_image_width = og_preview.get('width') or ''
    og_image_height = og_preview.get('height') or ''

    # Share link includes image token + t= version so WhatsApp re-scrapes after OG fixes.
    share_query = adminfx.recap_share_query_args(hero_image_url)
    share_url = url_for(
        'view_ai_recap',
        share_id=share_id,
        _external=True,
        **share_query,
    )
    # WhatsApp wants an undecorated canonical og:url (no cache-bust query params).
    og_url = url_for('view_ai_recap', share_id=share_id, _external=True)
    # Always point crawlers at our compressed JPEG endpoint, not the full PNG.
    og_image_url = (
        url_for(
            'recap_og_image',
            share_id=share_id,
            v=f"{share_query['m']}-{share_query['t']}",
            _external=True,
        )
        if hero_image_url
        else ''
    )

    og_description = (row.get('plain_text_body') or '').strip()
    if og_description:
        # One short line for link previews (WhatsApp/iMessage/etc.).
        og_description = ' '.join(og_description.split())
        # WhatsApp shows roughly 1-2 short description lines.
        if len(og_description) > 120:
            og_description = og_description[:117].rstrip() + '…'
    else:
        og_description = 'Game recap'

    # Instagram carousel slides (creator view): generate on demand if missing/outdated.
    instagram_slides = []
    ig_slide_data = {}
    ig_cache_bust = ''
    if show_creator_view:
        from email_content import (
            IG_SLIDE_FILES,
            IG_SLIDE_VERSION,
            list_instagram_slide_paths,
            parse_recap_for_instagram,
        )

        ig_slide_data = parse_recap_for_instagram(
            row.get('html_body') or '',
            plain_text_body=row.get('plain_text_body') or '',
            subject=row.get('subject') or '',
            hero_image_url=hero_image_url or '',
        )
        slide_paths = list_instagram_slide_paths(share_id)
        if not slide_paths or request.args.get('rebuild_ig') == '1':
            slide_paths = _refresh_instagram_slides(
                share_id,
                html_body=row.get('html_body') or '',
                plain_text_body=row.get('plain_text_body') or '',
                subject=row.get('subject') or '',
                hero_image_url=hero_image_url or '',
                force=True,
            )
        ig_cache_bust = f'v{IG_SLIDE_VERSION}'
        if slide_paths:
            try:
                ig_cache_bust = f'v{IG_SLIDE_VERSION}-{int(os.path.getmtime(slide_paths[0]))}'
            except OSError:
                pass
            labels = {
                'photo': 'Photo',
                'summary': 'Summary',
                'stats': 'Stats',
                'games': 'Games',
            }
            for filename, kind in IG_SLIDE_FILES:
                instagram_slides.append({
                    'kind': kind,
                    'label': labels.get(kind, kind.title()),
                    'filename': filename,
                    'url': url_for(
                        'recap_instagram_slide',
                        share_id=share_id,
                        filename=filename,
                        v=ig_cache_bust,
                    ),
                })

    return render_template(
        'recap.html',
        subject=row.get('subject') or 'Game Recap',
        recap_html=recap_html_for_page(
            recap_with_season_stats(row).get('html_body') or '', headline=row.get('subject') or '',
        ),
        share_url=share_url,
        og_url=og_url,
        share_id=share_id,
        show_creator_view=show_creator_view,
        can_manage=can_manage,
        can_remake=can_remake,
        hero_image_url=hero_image_url,
        og_image_url=og_image_url,
        og_image_type='image/jpeg' if og_image_url else '',
        og_image_width=og_image_width,
        og_image_height=og_image_height,
        hero_image_error=(row.get('hero_image_error') or '') if can_manage else '',
        created_at_fmt=created_at_fmt if show_creator_view else '',
        game_type=game_type,
        remake_summary_prompt=remake_summary_prompt,
        remake_scene_prompt=remake_scene_prompt,
        og_description=og_description,
        instagram_slides=instagram_slides,
        ig_slide_data=ig_slide_data,
        ig_cache_bust=ig_cache_bust,
    )


@app.route('/recap/<share_id>/og.jpg')
def recap_og_image(share_id):
    """Public WhatsApp/Open Graph thumbnail (JPEG under 600KB)."""
    import io
    from flask import send_file
    from email_content import build_recap_og_jpeg

    row = adminfx.get_ai_recap_page(share_id)
    if not row:
        abort(404)

    site_base = (app.config.get('SITE_BASE_URL') or EMAIL_SITE_BASE_URL).rstrip('/')
    hero_image_url = adminfx.absolutize_hero_image_url(
        adminfx.ensure_recap_hero_image_url(share_id, row),
        site_base,
    )
    if not hero_image_url:
        abort(404)

    try:
        data, _width, _height, cache_path = build_recap_og_jpeg(hero_image_url)
    except Exception:
        app.logger.exception('Failed to build OG image for /recap/%s/', share_id)
        abort(404)

    if cache_path and os.path.isfile(cache_path):
        return send_file(
            cache_path,
            mimetype='image/jpeg',
            conditional=True,
            max_age=86400,
            download_name=f'{share_id}-og.jpg',
        )
    return send_file(
        io.BytesIO(data),
        mimetype='image/jpeg',
        max_age=86400,
        download_name=f'{share_id}-og.jpg',
    )


@app.route('/recap/<share_id>/instagram/<filename>')
def recap_instagram_slide(share_id, filename):
    """Serve one Instagram carousel slide JPEG (creator download / preview)."""
    from flask import send_file
    from email_content import IG_SLIDE_FILES, instagram_slides_dir

    row = adminfx.get_ai_recap_page(share_id)
    if not row:
        abort(404)

    allowed = {name for name, _kind in IG_SLIDE_FILES}
    if filename not in allowed:
        abort(404)

    path = os.path.join(instagram_slides_dir(share_id), filename)
    if not os.path.isfile(path):
        # Rebuild once if missing (older recaps, or first request after remake race).
        site_base = (app.config.get('SITE_BASE_URL') or EMAIL_SITE_BASE_URL).rstrip('/')
        hero_image_url = adminfx.absolutize_hero_image_url(
            adminfx.ensure_recap_hero_image_url(share_id, row),
            site_base,
        )
        _refresh_instagram_slides(
            share_id,
            html_body=row.get('html_body') or '',
            plain_text_body=row.get('plain_text_body') or '',
            subject=row.get('subject') or '',
            hero_image_url=hero_image_url or '',
            force=True,
        )
    if not os.path.isfile(path):
        abort(404)

    response = send_file(
        path,
        mimetype='image/jpeg',
        conditional=True,
        max_age=0,
        download_name=f'{share_id}-{filename}',
        as_attachment=bool(request.args.get('download')),
    )
    response.headers['Cache-Control'] = 'no-store, max-age=0'
    return response


@app.route('/recap/<share_id>/instagram.zip')
@login_required
def recap_instagram_zip(share_id):
    """Download all 4 Instagram slides as a zip (creator only)."""
    import io
    from flask import send_file
    from email_content import build_instagram_slides_zip_bytes, list_instagram_slide_paths

    row, early = _require_recap_creator(share_id)
    if early:
        return early

    if not list_instagram_slide_paths(share_id):
        site_base = (app.config.get('SITE_BASE_URL') or EMAIL_SITE_BASE_URL).rstrip('/')
        hero_image_url = adminfx.absolutize_hero_image_url(
            adminfx.ensure_recap_hero_image_url(share_id, row),
            site_base,
        )
        _refresh_instagram_slides(
            share_id,
            html_body=row.get('html_body') or '',
            plain_text_body=row.get('plain_text_body') or '',
            subject=row.get('subject') or '',
            hero_image_url=hero_image_url or '',
            force=True,
        )

    data = build_instagram_slides_zip_bytes(share_id)
    if not data:
        flash('Could not build Instagram slides for this recap.', 'error')
        return redirect(url_for('view_ai_recap', share_id=share_id, published=1))

    return send_file(
        io.BytesIO(data),
        mimetype='application/zip',
        as_attachment=True,
        download_name=f'{share_id}-instagram.zip',
    )


@app.route('/recap/<share_id>/instagram/rebuild/', methods=['POST'])
@login_required
def rebuild_ai_recap_instagram(share_id):
    """Force-regenerate Instagram carousel JPEGs (creator only)."""
    from email_content import delete_instagram_slides

    row, early = _require_recap_creator(share_id)
    if early:
        return early

    delete_instagram_slides(share_id)
    site_base = (app.config.get('SITE_BASE_URL') or EMAIL_SITE_BASE_URL).rstrip('/')
    hero_image_url = adminfx.absolutize_hero_image_url(
        adminfx.ensure_recap_hero_image_url(share_id, row),
        site_base,
    )
    paths = _refresh_instagram_slides(
        share_id,
        html_body=row.get('html_body') or '',
        plain_text_body=row.get('plain_text_body') or '',
        subject=row.get('subject') or '',
        hero_image_url=hero_image_url or '',
        force=True,
    )
    if paths:
        flash('Instagram slides rebuilt.', 'success')
    else:
        flash('Could not rebuild Instagram slides.', 'error')
    return redirect(url_for('view_ai_recap', share_id=share_id, published=1, ig=1))


@app.route('/recap/<share_id>/remake-image/', methods=['POST'])
@login_required
def remake_ai_recap_image(share_id):
    """Regenerate the hero illustration for a published AI recap page."""
    from ai_library_edit import remake_response
    def respond(message, success=False, status=400):
        return remake_response(message, 'view_ai_recap', share_id, success=success, status=status)
    data = request.get_json(silent=True) if request.is_json else request.form
    if not isinstance(data, dict) and request.is_json:
        return respond('Enter valid remake instructions.')
    for field in ('scene_prompt', 'custom_prompt'):
        if field in data and not isinstance(data[field], str):
            return respond('Enter valid remake instructions.')
    row = adminfx.get_ai_recap_page(share_id)
    if not row:
        abort(404)

    if not _is_owner_or_admin(row.get('username')):
        return respond('Only the creator or an admin can remake this picture.', status=403)

    from email_content import (
        ai_api_key_error_message,
        delete_solo_image_files,
        filter_existing_solo_images,
        require_ai_api_key,
    )

    try:
        api_key = require_ai_api_key()
    except ValueError:
        return respond(ai_api_key_error_message())

    try:
        game_ids = json.loads(row.get('game_ids_json') or '[]')
    except (json.JSONDecodeError, TypeError):
        game_ids = []
    if not game_ids:
        return respond('This recap has no saved games to remake the picture from.')

    game_type = row.get('game_type') or 'doubles'
    # Prefer the edited full scene prompt; fall back to the saved prompt/details.
    scene_prompt = (data.get('scene_prompt') or '').strip()
    image_details = (row.get('image_details') or '').strip()
    image_mode = 'image'

    try:
        old_solos = json.loads(row.get('solo_images_json') or '[]')
    except (json.JSONDecodeError, TypeError):
        old_solos = []
    legacy_solos = filter_existing_solo_images(old_solos)

    try:
        from private_accounts import ai_account_context
        with ai_account_context(app, _stats_db_path(), row.get('username') or ''):
            games, players, game_name, recap_location, weather_games = _load_games_and_players_for_recap(
                game_type, game_ids, include_weather=True,
            )
            if not games:
                raise ValueError('None of the saved games were found.')
            if not players:
                raise ValueError('No players found for the saved games.')

            illustration_players = list(players)

            from email_content import (
                build_scene_image_prompt,
                _image_labels_for_players,
                session_stats_for_illustration,
            )
            player_stats = session_stats_for_illustration(game_type, games)

            if not scene_prompt:
                labels = _image_labels_for_players(
                    illustration_players, player_stats=player_stats,
                )
                scene_prompt = build_scene_image_prompt(
                    game_type, illustration_players, game_name=game_name,
                    image_details=image_details, labels_by_name=labels,
                    player_stats=player_stats,
                    location=recap_location,
                )

            new_url, _new_path, hero_err, _image_prompt, illustration_meta = (
                _try_generate_email_hero_image(
                    api_key,
                    game_type,
                    games,
                    players,
                    game_name=game_name,
                    image_mode=image_mode,
                    image_details=image_details,
                    custom_scene_prompt=scene_prompt,
                    selected_players=illustration_players,
                    player_stats=player_stats,
                    location=recap_location,
                    weather_games=weather_games,
                )
            )
    except Exception as e:
        app.logger.exception('AI recap remake image failed')
        return respond(f'Failed to remake picture: {str(e)}')

    if not new_url:
        adminfx.update_ai_recap_page(
            share_id,
            hero_image_error=hero_err or 'Failed to remake picture.',
            scene_prompt=scene_prompt,
        )
        return respond(hero_err or 'Failed to remake picture.')

    old_url = row.get('hero_image_url') or ''
    updated_html = replace_recap_hero_image(row.get('html_body') or '', new_url)
    illustrated_players = (
        (illustration_meta or {}).get('illustrated_players') or illustration_players
    )

    # Legacy two-pass caricatures are no longer used — drop any leftovers.
    delete_solo_image_files(legacy_solos)

    from email_content import delete_recap_og_image_for_hero, ensure_recap_og_image

    adminfx.update_ai_recap_page(
        share_id,
        html_body=updated_html,
        hero_image_url=new_url,
        hero_image_error='',
        image_mode=image_mode,
        scene_prompt=scene_prompt,
        solo_images_json='[]',
        illustrated_players_json=(
            json.dumps(illustrated_players) if illustrated_players else '[]'
        ),
    )
    ensure_recap_og_image(new_url)
    _refresh_instagram_slides(
        share_id,
        html_body=updated_html,
        plain_text_body=row.get('plain_text_body') or '',
        subject=row.get('subject') or '',
        hero_image_url=new_url,
        force=True,
    )

    if old_url and old_url != new_url:
        delete_recap_og_image_for_hero(old_url)
        old_path = _hero_image_path_from_url(old_url)
        if old_path:
            try:
                os.remove(old_path)
            except OSError:
                pass

    log_activity(
        'Remade AI recap picture',
        summary=f'Regenerated illustration for /recap/{share_id}',
    )
    return respond('Picture remade.', success=True)


def _require_recap_creator(share_id):
    """Load a recap row or abort; ensure the current user is the creator."""
    row = adminfx.get_ai_recap_page(share_id)
    if not row:
        abort(404)
    if not _is_owner_or_admin(row.get('username')):
        flash('Only the creator can change this recap.', 'error')
        return None, redirect(url_for('view_ai_recap', share_id=share_id, published=1))
    return row, None


@app.route('/recap/<share_id>/upload-image/', methods=['POST'])
@login_required
def upload_ai_recap_image(share_id):
    """Replace the group hero illustration with a user-uploaded image."""
    from email_content import save_uploaded_email_image

    row, early = _require_recap_creator(share_id)
    if early:
        return early

    try:
        new_url, _new_path = save_uploaded_email_image(request.files.get('image'))
    except ValueError as e:
        flash(str(e), 'error')
        return redirect(url_for('view_ai_recap', share_id=share_id, published=1))
    except Exception as e:
        app.logger.exception('AI recap group image upload failed')
        flash(f'Failed to upload picture: {e}', 'error')
        return redirect(url_for('view_ai_recap', share_id=share_id, published=1))

    from email_content import delete_recap_og_image_for_hero, ensure_recap_og_image

    old_url = row.get('hero_image_url') or ''
    updated_html = replace_recap_hero_image(row.get('html_body') or '', new_url)
    adminfx.update_ai_recap_page(
        share_id,
        html_body=updated_html,
        hero_image_url=new_url,
        hero_image_error='',
        image_mode='image',
    )
    ensure_recap_og_image(new_url)
    _refresh_instagram_slides(
        share_id,
        html_body=updated_html,
        plain_text_body=row.get('plain_text_body') or '',
        subject=row.get('subject') or '',
        hero_image_url=new_url,
        force=True,
    )
    if old_url and old_url != new_url:
        delete_recap_og_image_for_hero(old_url)
        old_path = _hero_image_path_from_url(old_url)
        if old_path:
            try:
                os.remove(old_path)
            except OSError:
                pass

    log_activity(
        'Uploaded AI recap picture',
        summary=f'Replaced group illustration for /recap/{share_id}',
    )
    flash(
        'Group picture uploaded. Copy the share link again so WhatsApp shows the new thumbnail.',
        'success',
    )
    return redirect(url_for('view_ai_recap', share_id=share_id, published=1))


@app.route('/recap/<share_id>/remake-summary/', methods=['POST'])
@login_required
def remake_ai_recap_summary(share_id):
    """Regenerate the written summary for a published AI recap page (keeps existing picture)."""
    from ai_library_edit import remake_response
    def respond(message, success=False, status=400):
        return remake_response(message, 'view_ai_recap', share_id, success=success, status=status)
    data = request.get_json(silent=True) if request.is_json else request.form
    if not isinstance(data, dict) and request.is_json:
        return respond('Enter valid remake instructions.')
    for field in ('scene_prompt', 'custom_prompt'):
        if field in data and not isinstance(data[field], str):
            return respond('Enter valid remake instructions.')
    row = adminfx.get_ai_recap_page(share_id)
    if not row:
        abort(404)

    if not _is_owner_or_admin(row.get('username')):
        return respond('Only the creator or an admin can remake this summary.', status=403)

    try:
        game_ids = json.loads(row.get('game_ids_json') or '[]')
    except (json.JSONDecodeError, TypeError):
        game_ids = []
    if not game_ids:
        return respond('This recap has no saved games to remake the summary from.')

    game_type = row.get('game_type') or 'doubles'
    if 'custom_prompt' in data:
        custom_prompt = (data.get('custom_prompt') or '').strip()
    else:
        custom_prompt = (
            (row.get('style_instructions') or '').strip()
            or (row.get('custom_prompt') or '').strip()
        )

    if custom_prompt:
        prompt_style = 'custom'
    else:
        # Empty prompt → standard funny recap from comments and player traits.
        prompt_style = 'default'

    try:
        from private_accounts import ai_account_context
        with ai_account_context(app, _stats_db_path(), row.get('username') or ''):
            payload = _build_ai_summary_payload(
                game_type,
                game_ids,
                prompt_style,
                custom_prompt,
                image_mode='none',
                image_details=row.get('image_details') or '',
            )
    except Exception as e:
        app.logger.exception('AI recap remake summary failed')
        return respond(f'Failed to remake summary: {str(e)}')

    html_body = payload.get('html_body') or ''
    old_hero = (row.get('hero_image_url') or '').strip()
    if old_hero:
        html_body = replace_recap_hero_image(html_body, old_hero)

    style_instructions = (payload.get('style_instructions') or '').strip()
    saved_custom = style_instructions or custom_prompt

    new_subject = payload.get('subject') or row.get('subject') or ''
    new_plain = payload.get('plain_text_body') or ''
    adminfx.update_ai_recap_page(
        share_id,
        html_body=html_body,
        plain_text_body=new_plain,
        subject=new_subject,
        prompt_style=prompt_style,
        custom_prompt=saved_custom,
        style_instructions=style_instructions,
        hero_image_url=old_hero,
        hero_image_error=row.get('hero_image_error') or '',
    )
    _refresh_instagram_slides(
        share_id,
        html_body=html_body,
        plain_text_body=new_plain,
        subject=new_subject,
        hero_image_url=old_hero,
        force=True,
    )

    log_activity(
        'Remade AI recap summary',
        summary=f'Regenerated summary for /recap/{share_id} (style "{prompt_style}")',
    )
    return respond('Summary remade.', success=True)


@app.route('/api/generate_and_send_ai_summary/', methods=['POST'])
@api_login_required
def api_generate_and_send_ai_summary():
    """Queue AI summary generation; an Always-on daemon publishes a share link in the background."""
    game_type = request.form.get('game_type', 'doubles')
    prompt_style = request.form.get('prompt_style', 'default')
    custom_prompt = request.form.get('custom_prompt', '')
    game_ids = request.form.getlist('game_ids')
    if not game_ids:
        return jsonify({'success': False, 'error': 'No games selected.'}), 400

    username = session.get('username', 'unknown')
    image_mode = _normalize_image_mode(request.form.get('image_mode'))
    image_details = (request.form.get('image_details') or '').strip()
    job_id = ai_jobs.enqueue_job(
        username, game_ids, game_type, prompt_style, custom_prompt,
        image_mode=image_mode, image_details=image_details,
        illustration_players=[],
    )
    worker_alive = ai_jobs.daemon_is_alive()
    log_activity(
        'Queued AI recap publish',
        summary=f'job #{job_id}: {game_type} for {len(game_ids)} game(s), style "{prompt_style}"',
        username=username,
    )

    if worker_alive:
        message = (
            f'Queued (job #{job_id}). Generating your recap page in the background — '
            'you can close this page. Check /admin/ activity for the share link in a few minutes.'
        )
    else:
        message = (
            f'Queued (job #{job_id}), but the background worker is not running. '
            'Enable the Always-on task on PythonAnywhere (see wsgi_config.py), '
            'or generate from the style page and wait for the recap link.'
        )
    return jsonify({
        'success': True,
        'job_id': job_id,
        'worker_alive': worker_alive,
        'message': message,
    })


def _add_doubles_game_view(redirect_to):
    """Render and save doubles games."""
    year = str(date.today().year)
    if request.method == 'POST':
        wants_receipt = request.accept_mimetypes.best == 'application/json'
        winner1 = request.form['winner1'].strip()
        winner2 = request.form['winner2'].strip()
        loser1 = request.form['loser1'].strip()
        loser2 = request.form['loser2'].strip()
        winner_score = request.form['winner_score']
        loser_score = request.form['loser_score']
        comments = request.form.get('comments', '').strip()
        location = _new_game_location(request.form.get('location'))

        if not winner1 or not winner2 or not loser1 or not loser2 or not winner_score or not loser_score:
            flash('All fields required!')
        elif int(winner_score) <= int(loser_score):
            flash("Winner's score must be higher than loser's score!")
        elif winner1 == winner2 or winner1 == loser1 or winner1 == loser2 or winner2 == loser1 or winner2 == loser2 or loser1 == loser2:
            flash('Two names are the same!')
        elif any(len(n) > 80 for n in (winner1, winner2, loser1, loser2)):
            flash('Each player name must be a single name (max 80 characters). Please use the dropdown to pick one player per field.')
        else:
            from player_functions import get_player_by_name, add_new_player
            for player_name in [winner1, winner2, loser1, loser2]:
                if player_name and not get_player_by_name(player_name):
                    add_new_player(player_name)
            # Use browser's local date/time when provided so games are stored in the timezone they were added (e.g. 7am PST)
            client_date = request.form.get('client_date', '').strip()
            client_time = request.form.get('client_time', '').strip()
            from time_display import game_write_time
            game_dt = parse_client_datetime_for_game(client_date, client_time)
            if game_dt is None and (client_date or client_time):
                return jsonify(error='Choose a valid game date and time.'), 400
            if game_dt is None:
                now = get_user_now_only()
                if now is None:
                    flash('Could not determine your timezone. Please refresh the page and try again.')
                    return redirect(url_for(redirect_to))
                game_dt = now.strftime('%Y-%m-%d %H:%M:%S')
            tz = request.form.get('entered_timezone', '').strip() or session.get('timezone') or None
            add_game_stats([game_dt, winner1.strip(), winner2.strip(), loser1.strip(), loser2.strip(),
                winner_score, loser_score, game_write_time(tz), comments, tz, location], updated_by=session.get('username'))
            _remember_game_location(location, new_web_game=True)
            clear_stats_cache()
            user = session.get('username', 'unknown')
            details = f"Winners: {winner1} & {winner2}; Losers: {loser1} & {loser2}; Score: {winner_score}-{loser_score}"
            log_user_action(user, 'Added doubles game', details)
            new_row = adminfx.snapshot_last_row('doubles_game')
            log_activity('Added doubles game', target='doubles_game',
                         target_id=new_row['id'] if new_row else None,
                         summary=details, after=new_row)
            update_kobs()
            receipt = {
                'title': 'Doubles', 'winners': f'{winner1} & {winner2}',
                'losers': f'{loser1} & {loser2}',
                'winner_score': winner_score, 'loser_score': loser_score,
                'location': location, 'comment': comments,
            }
            if wants_receipt:
                return jsonify(saved_game=receipt)
            session['saved_game_' + redirect_to] = receipt
        if wants_receipt:
            return jsonify(error=' '.join(get_flashed_messages())), 400
        return redirect(url_for(redirect_to))
    
    current_user = session.get('username')
    players = entry_player_names(_stats_db_path(), all_players_ordered_for_doubles(current_username=current_user),
        current_user, is_admin(current_user), women_only=entry_division(current_user) == 'women')
    games = todays_games()
    todays_stats_data = todays_stats()
    l_scores = list(range(0, 21))
    added = request.args.get('added')
    saved = request.args.get('saved')
    deleted = request.args.get('deleted')
    return render_template('add_game.html', players=players, games=games, year=year,
        l_scores=l_scores, todays_stats=todays_stats_data, form_action=url_for(redirect_to),
        added=added, saved=saved, deleted=deleted,
        saved_game=session.pop('saved_game_' + redirect_to, None),
        **_game_location_form_context())


@app.route('/add_game/', methods=['GET', 'POST'])
@login_required
def add_game():
    """Add doubles game page."""
    return _add_doubles_game_view('add_game')


@app.route('/add_vollis_game/', methods=['GET', 'POST'])
@login_required
def add_vollis_game():
    """Add vollis game page."""
    year = str(date.today().year)
    if request.method == 'POST':
        winner = request.form['winner'].strip()
        loser = request.form['loser'].strip()
        winner_score = request.form['winner_score']
        loser_score = request.form['loser_score']
        location = _new_game_location(request.form.get('location'))

        if not winner or not loser or not winner_score or not loser_score:
            flash('All fields required!')
        else:
            client_date = request.form.get('client_date', '').strip()
            client_time = request.form.get('client_time', '').strip()
            from time_display import game_write_time
            game_dt = parse_client_datetime_for_game(client_date, client_time)
            if game_dt is None and (client_date or client_time):
                return jsonify(error='Choose a valid game date and time.'), 400
            if game_dt is None:
                now = get_user_now_only()
                if now is None:
                    flash('Could not determine your timezone. Please refresh the page and try again.')
                    return redirect(url_for('add_vollis_game'))
                game_dt = now.strftime('%Y-%m-%d %H:%M:%S')
            tz = request.form.get('entered_timezone', '').strip() or session.get('timezone') or None
            add_vollis_stats([game_dt, winner, loser, winner_score, loser_score, game_write_time(tz), tz, location], entered_by=session.get('username', ''))
            _remember_game_location(location, new_web_game=True)
            user = session.get('username', 'unknown')
            details = f"Winner: {winner}; Loser: {loser}; Score: {winner_score}-{loser_score}"
            log_user_action(user, 'Added vollis game', details)
            new_row = adminfx.snapshot_last_row('vollis_game')
            log_activity('Added vollis game', target='vollis_game',
                         target_id=new_row['id'] if new_row else None,
                         summary=details, after=new_row)
            session['saved_game_add_vollis_game'] = {'title': 'Vollis', 'winners': winner, 'losers': loser,
                'winner_score': winner_score, 'loser_score': loser_score, 'location': location}
        return redirect(url_for('add_vollis_game'))
    
    all_games = vollis_year_games('All years')
    from player_functions import merge_roster_into_player_names
    players = merge_roster_into_player_names(all_vollis_players(all_games))
    players = entry_player_names(_stats_db_path(), players, session.get('username'), is_admin())
    games = todays_vollis_games()
    todays_stats_data = todays_vollis_stats()
    winning_scores = list(range(11, 27))
    losing_scores = list(range(0, 26))
    return render_template('add_vollis_game.html', players=players, games=games, year=year,
        winning_scores=winning_scores, losing_scores=losing_scores, todays_stats=todays_stats_data,
        saved_game=session.pop('saved_game_add_vollis_game', None),
        **_game_location_form_context())

@app.route('/add_other_game/', methods=['GET', 'POST'])
@login_required
def add_other_game():
    """Add other game page."""
    from other_functions import all_combined_players
    from one_on_one import canonical_format
    from other_game_outcomes import parse_is_tie, validate_tie_scores, validate_tie_game_type
    year = str(date.today().year)
    
    if request.method == 'POST':
        game_type = request.form.get('game_type', '')
        game_name = request.form.get('game_name', '').strip()
        if request.args.get('one_on_one') == '1':
            game_name = canonical_format(game_name) or game_name
        score_type = request.form.get('score_type', 'individual') or 'individual'
        winners = []
        winner_scores = []
        losers = []
        loser_scores = []
        team_winner_score = None
        team_loser_score = None

        for i in range(1, 16):
            winner_name = request.form.get(f'winner{i}', '').strip()
            if winner_name:
                winners.append(winner_name)
                if score_type == 'individual':
                    winner_scores.append(request.form.get(f'winner{i}_score', '').strip())
                else:
                    winner_scores.append('')

        for i in range(1, 16):
            loser_name = request.form.get(f'loser{i}', '').strip()
            if loser_name:
                losers.append(loser_name)
                if score_type == 'individual':
                    loser_scores.append(request.form.get(f'loser{i}_score', '').strip())
                else:
                    loser_scores.append('')

        if score_type == 'team':
            team_winner_score = request.form.get('winner_score', '').strip()
            team_loser_score = request.form.get('loser_score', '').strip()
        elif score_type == 'none':
            team_winner_score = None
            team_loser_score = None

        comment = request.form.get('comment', '')
        location = _new_game_location(request.form.get('location'))
        try:
            is_tie = parse_is_tie(request.form.get('is_tie', False))
            validate_tie_game_type(is_tie, game_type)
            validate_tie_scores(is_tie, score_type, winner_scores, loser_scores,
                                team_winner_score, team_loser_score)
        except ValueError as error:
            flash(str(error))
            return redirect(url_for('add_other_game', **({'one_on_one': '1', 'format': game_name} if request.args.get('one_on_one') == '1' else {})))

        # Games that have had scores before (by game_name) must have scores on this entry too (unless user chose "No Scores")
        from other_functions import game_name_requires_scores
        requires_scores = game_name_requires_scores(game_name)
        if score_type == 'none':
            has_scores = True  # no scores option: never require scores
        elif requires_scores:
            if score_type == 'team':
                has_scores = bool(team_winner_score and team_loser_score)
            else:
                has_scores = bool(
                    any(s for s in winner_scores if s not in ('', None)) and
                    any(s for s in loser_scores if s not in ('', None))
                )
        else:
            has_scores = True  # not required, so pass

        if not game_type or not game_name or not winners or not losers:
            flash('Some fields missing!')
        elif request.args.get('one_on_one') == '1' and (
                game_type != 'Volleyball'
                or len(winners) != 1 or len(losers) != 1 or winners == losers):
            flash('Choose a 1v1 volleyball format and one different player on each side.')
        elif requires_scores and not has_scores:
            if score_type == 'team':
                flash('This game type uses team scores. Please enter both Winner and Loser team scores.')
            else:
                flash('This game type uses scores. Please enter at least one score for winners and one for losers.')
        else:
            client_date = request.form.get('client_date', '').strip()
            client_time = request.form.get('client_time', '').strip()
            from time_display import game_write_time
            game_dt = parse_client_datetime_for_game(client_date, client_time)
            if game_dt is None and (client_date or client_time):
                return jsonify(error='Choose a valid game date and time.'), 400
            if game_dt is None:
                now = get_user_now_only()
                if now is None:
                    flash('Could not determine your timezone. Please refresh the page and try again.')
                    return redirect(url_for('add_other_game', **({'one_on_one': '1', 'format': game_name} if request.args.get('one_on_one') == '1' else {})))
                game_dt = now.strftime('%Y-%m-%d %H:%M:%S')
            tz = request.form.get('entered_timezone', '').strip() or session.get('timezone') or None
            try:
                add_other_stats(
                    game_dt, game_type, game_name, winners, winner_scores,
                    losers, loser_scores, comment, game_write_time(tz),
                    team_winner_score, team_loser_score, tz,
                    entered_by=session.get('username', ''), location=location,
                    one_on_one=request.args.get('one_on_one') == '1',
                    is_tie=is_tie,
                )
            except ValueError as error:
                flash(str(error))
                return redirect(url_for('add_other_game', **({'one_on_one': '1', 'format': game_name} if request.args.get('one_on_one') == '1' else {})))
            _remember_game_location(location, new_web_game=True)
            user = session.get('username', 'unknown')
            result_labels = ('Tied side 1', 'Tied side 2') if is_tie else ('Winners', 'Losers')
            details = f"Game: {game_type} - {game_name}; {result_labels[0]}: {', '.join(winners)}; {result_labels[1]}: {', '.join(losers)}"
            log_user_action(user, 'Added other game', details)
            new_row = adminfx.snapshot_last_row('other_game')
            log_activity('Added other game', target='other_game',
                         target_id=new_row['id'] if new_row else None,
                         summary=details, after=new_row)
            session['saved_game_add_other_game'] = {'title': game_name,
                'winners': ', '.join(f'{n} ({v})' if score_type == 'individual' and v != '' else n for n, v in zip(winners, winner_scores)),
                'losers': ', '.join(f'{n} ({v})' if score_type == 'individual' and v != '' else n for n, v in zip(losers, loser_scores)),
                'winner_score': team_winner_score, 'loser_score': team_loser_score,
                'location': location, 'comment': comment, 'is_tie': is_tie}
        return redirect(url_for('add_other_game', **({'one_on_one': '1', 'format': game_name} if request.args.get('one_on_one') == '1' else {})))
    
    from other_functions import other_game_entry_catalog
    catalog = other_game_entry_catalog()
    players = all_combined_players()
    players = entry_player_names(_stats_db_path(), players, session.get('username'), is_admin())
    game_defaults = catalog['defaults']
    game_names = [name for name in catalog['names'] if not canonical_format(name)]
    game_types = catalog['types']
    games = todays_other_games()
    todays_stats_data = todays_other_stats()
    game_names_requiring_scores = catalog['requiring_scores']
    return render_template('add_other_game.html', players=players, games=games, year=year,
        game_names=game_names, game_types=game_types, game_defaults=game_defaults, todays_stats=todays_stats_data,
        game_names_requiring_scores=game_names_requiring_scores,
        saved_game=session.pop('saved_game_add_other_game', None),
        **_game_location_form_context())


# ============================================
# PLAYER LIST ROUTE
# ============================================

@app.route('/player_list/')
@login_required
def player_list():
    """Player list page."""
    from player_functions import get_all_players
    players = get_all_players()
    all_unique_players = sorted(player_row[1] for player_row in players)
    player_cards = build_player_list_cards(players)
    return render_template(
        'player_list.html',
        players=players,
        player_cards=player_cards,
        all_unique_players=all_unique_players,
    )


# ============================================
# PLAYER STATS ROUTES
# ============================================

@app.route('/player/<year>/<name>/')
def player_stats(year, name):
    """Doubles player stats page."""
    games = games_from_player_by_year(year, name, raw=True)
    all_years = all_years_player(name)
    stats = total_stats(games, name)
    # Same min-games bar for partners and opponents. Preview is always top 10.
    n_games = len(games) if games else 0
    partner_winpct_min_games = player_matchup_min_games(n_games)
    opponent_winpct_min_games = partner_winpct_min_games
    partner_stats = partner_stats_by_year(name, games, partner_winpct_min_games)
    opponent_stats = opponent_stats_by_year(name, games, opponent_winpct_min_games)

    # TrueSkill rating + rank for this year
    player_rating = None
    player_rank = None
    total_ranked = 0
    try:
        rankings = calculate_trueskill_rankings(year)
        total_ranked = len(rankings)
        for i, entry in enumerate(rankings):
            if entry['player'] == name:
                player_rating = entry['rating']
                player_rank = i + 1
                break
    except Exception:
        pass

    # Current streak and recent form (games list is chronological ascending)
    current_streak = None
    if games:
        streak_type, streak_len = None, 0
        for game in reversed(games):
            result = 'W' if name in (game[2], game[3]) else 'L'
            if streak_type is None:
                streak_type, streak_len = result, 1
            elif result == streak_type:
                streak_len += 1
            else:
                break
        current_streak = {'type': streak_type, 'length': streak_len}
    recent_form = ['W' if name in (g[2], g[3]) else 'L' for g in games[-10:]]

    # Format/render only the visible page; aggregates above use the full history.
    history_pages = max(1, (n_games + 29) // 30)
    history_page = min(history_pages, max(1, request.args.get('history_page', 1, type=int)))
    end = n_games - (history_page - 1) * 30
    history_games = convert_ampm(games[max(0, end - 30):end])
    def history_url(page):
        values = dict(request.args)
        values.update(year=year, name=name, history_page=page, _anchor='player-games')
        return url_for('player_stats', **values)

    return render_template('player.html', opponent_stats=opponent_stats,
        partner_stats=partner_stats, year=year, player=name,
        all_years=all_years, stats=stats, games=games,
        history_games=history_games, history_page=history_page, history_pages=history_pages,
        history_previous=history_url(history_page - 1) if history_page > 1 else None,
        history_next=history_url(history_page + 1) if history_page < history_pages else None,
        player_rating=player_rating, player_rank=player_rank, total_ranked=total_ranked,
        current_streak=current_streak, recent_form=recent_form,
        partner_winpct_min_games=partner_winpct_min_games,
        opponent_winpct_min_games=opponent_winpct_min_games,
        **player_avatar_context(name))

@app.route('/vollis_player/<year>/<name>/')
def vollis_player_stats(year, name):
    import one_on_one as singles
    context = singles.player_data(year, name.strip(), singles.selected_format())
    context['games'] = singles.tuples(context['games'], display=True)
    return render_template('vollis_player.html', year=year, player=name,
        **context, **player_avatar_context(name))

@app.route('/other_player/<year>/<name>/')
def other_player_stats(year, name):
    """Other player stats page."""
    all_years = all_years_other_player(name)
    games = games_from_other_player_by_year(year, name)
    stats = total_other_stats(name, games)
    # Other is 1v1 — one opponent per game.
    winpct_min_games = player_matchup_min_games(len(games) if games else 0)
    opponent_stats = other_opponent_stats_by_year(name, games, winpct_min_games)
    return render_template('other_player.html', opponent_stats=opponent_stats,
        year=year, player=name, all_years=all_years, stats=stats, games=games,
        winpct_min_games=winpct_min_games,
        **player_avatar_context(name))


def calculate_tile_stats(year, stats, games):
    """Calculate stats for the tile cards."""
    tiles = {
        'games': len(games) if games else 0,
        'players': len(stats) if stats else 0,
        'top_rating': 0,
        'top_rating_player': '—',
        'most_games_count': 0,
        'most_games_player': '—',
        'avg_win_pct': 0,
        'highest_win_pct_value': '—',
        'highest_win_pct_player': '—'
    }
    
    if stats:
        # Top rating (stats is sorted by rating, index 4 is rating)
        tiles['top_rating'] = stats[0][4] if stats[0][4] else 0
        tiles['top_rating_player'] = stats[0][0]
        
        # Most games played
        most_games = max(stats, key=lambda x: x[1] + x[2])
        tiles['most_games_count'] = most_games[1] + most_games[2]
        tiles['most_games_player'] = most_games[0]
        
        # Average win percentage
        total_win_pct = sum(s[3] for s in stats)
        tiles['avg_win_pct'] = total_win_pct / len(stats) if stats else 0
        
        # Highest win percentage (minimum 5 games)
        qualified = [s for s in stats if (s[1] + s[2]) >= 5]
        if qualified:
            best = max(qualified, key=lambda x: x[3])
            tiles['highest_win_pct_value'] = f"{best[3]*100:.0f}%"
            tiles['highest_win_pct_player'] = best[0]
    
    return tiles


@app.route('/edit/<int:id>/',methods = ['GET','POST'])
@login_required
def update(id):
    game_id = id
    x = find_game(id, named=True)
    if not x:
        flash('Game not found.')
        return redirect(url_for('edit_games', year=str(date.today().year)))
    if id not in _editable_game_ids('games', [id]):
        abort(403)
    games_year = request.form.get('games_year') or request.args.get('games_year')
    return_url = url_for('games', year=games_year) if games_year else None
    raw_game = x[0]
    existing_comment = ''
    if len(raw_game) > 9 and raw_game[9]:
        existing_comment = raw_game[9]
    game = [
        raw_game[0],  # id
        raw_game[1],  # game_date
        raw_game[2],  # winner1
        raw_game[3],  # winner2
        raw_game[4],  # winner_score
        raw_game[5],  # loser1
        raw_game[6],  # loser2
        raw_game[7],  # loser_score
        raw_game[8],  # updated_at
        existing_comment
    ]
    game_location = (raw_game['location'] or '') if hasattr(raw_game, 'keys') and 'location' in raw_game.keys() else ''
    w_scores = winners_scores()
    l_scores = losers_scores()
    games = year_games(str(date.today().year))
    players = all_players(games)
    if request.method == 'POST':
        from time_display import edited_game_time
        combined_datetime = edited_game_time(request.form, game[1])
        if not combined_datetime:
            return 'Choose a valid game date and time.', 400
        winner1 = request.form['winner1']
        winner2 = request.form['winner2']
        loser1 = request.form['loser1']
        loser2 = request.form['loser2']
        winner_score = request.form['winner_score']
        loser_score = request.form['loser_score']
        comment = request.form.get('comment', '').strip()
        game[9] = comment

        if not winner1 or not winner2 or not loser1 or not loser2 or not winner_score or not loser_score:
            flash('All fields required!')
        else:
            before_row = adminfx.snapshot_row('doubles_game', game_id)
            update_game(game_id, combined_datetime, winner1, winner2, winner_score, loser1, loser2, loser_score, get_user_now(), comment, game_id, updated_by=session.get('username'), location=request.form.get('location'))
            
            # Clear stats cache after editing a game
            clear_stats_cache()
            
            # Log the action for the activity feed
            user = session.get('username', 'unknown')
            details = f"Game ID {game_id}: {winner1}/{winner2} vs {loser1}/{loser2} ({winner_score}-{loser_score})"
            log_user_action(user, 'Edited doubles game', details)
            log_activity('Edited doubles game', target='doubles_game', target_id=game_id,
                         summary=details, before=before_row,
                         after=adminfx.snapshot_row('doubles_game', game_id))
            
            # Update KOBs after editing game
            update_kobs()
            flash('Game updated in database.', 'success')
            
            # Check if user came from add game page
            from_add_game = request.form.get('from_add_game')
            if from_add_game == 'true':
                return redirect(url_for('add_game'))
            else:
                return redirect(return_url or url_for('edit_games', year=str(date.today().year)))
 
    return render_template('edit_game.html', return_url=return_url, games_year=games_year, locations=saved_game_locations(), game_location=game_location, game=game, players=players,
        w_scores=w_scores, l_scores=l_scores, year=str(date.today().year),
        from_add_game=request.args.get('from_add_game'))

@app.route('/delete/<int:id>/',methods = ['GET','POST'])
@login_required
def delete_game(id):
    game_id = id
    game = find_game(id)
    if not game:
        abort(404)
    if id not in _editable_game_ids('games', [id]):
        abort(403)
    games_year = request.form.get('games_year') or request.args.get('games_year')
    return_url = url_for('games', year=games_year) if games_year else None
    cancel_url = url_for('update', id=id, games_year=games_year,
                         from_add_game=request.args.get('from_add_game')) if request.args.get('from_edit') == 'true' else None
    from_add_game = request.args.get('from_add_game', 'false')
    from_redesign = request.args.get('from_redesign', 'false')
    if request.method == 'POST':
        # Log the action for the activity feed before deleting
        details = f"Game ID {game_id}"
        if game and len(game) > 0 and len(game[0]) >= 8:
            user = session.get('username', 'unknown')
            game_data = game[0]  # Get the first (and only) row
            details = f"Game ID {game_id}: {game_data[2]}/{game_data[3]} vs {game_data[5]}/{game_data[6]} ({game_data[4]}-{game_data[7]})"
            log_user_action(user, 'Deleted doubles game', details)
        before_row = adminfx.snapshot_row('doubles_game', game_id)
        remove_game(game_id)
        log_activity('Deleted doubles game', target='doubles_game', target_id=game_id,
                     summary=details, before=before_row)
        
        # Clear stats cache after deleting a game
        clear_stats_cache()
        
        # Update KOBs after deleting game
        update_kobs()
        flash('Game deleted from database.', 'success')
        
        # Redirect back to appropriate page
        if return_url:
            return redirect(return_url)
        if request.form.get('from_redesign') == 'true':
            return redirect(url_for('add_game'))
        if request.form.get('from_add_game') == 'true':
            return redirect(url_for('add_game'))
        return redirect(url_for('edit_games', year=str(date.today().year)))
 
    year = str(date.today().year)
    return render_template('delete_game.html', return_url=return_url, cancel_url=cancel_url, games_year=games_year, game=game, from_add_game=from_add_game, from_redesign=from_redesign, year=year)

## VOLLIS ROUTES


@app.route('/edit_vollis_game/<int:id>/',methods = ['GET','POST'])
@login_required
def update_vollis_game(id):
    game_id = id
    x = find_vollis_game(game_id, named=True)
    if not x:
        abort(404)
    if id not in _editable_game_ids('vollis_games', [id]):
        abort(403)
    games_year = request.form.get('games_year') or request.args.get('games_year')
    return_url = url_for('vollis_games', year=games_year) if games_year else None
    game = [x[0][0], x[0][1], x[0][2], x[0][3], x[0][4], x[0][5], x[0][6]]
    game_location = (x[0]['location'] or '') if hasattr(x[0], 'keys') and 'location' in x[0].keys() else ''
    games = vollis_year_games(str(date.today().year))
    players = all_vollis_players(games)
    if request.method == 'POST':
        winner = request.form['winner']
        loser = request.form['loser']
        winner_score = request.form['winner_score']
        loser_score = request.form['loser_score']

        if not winner or not loser or not winner_score or not loser_score:
            flash('All fields required!')
        else:
            from time_display import edited_game_time
            game_time = edited_game_time(request.form, game[1])
            if not game_time:
                return 'Choose a valid game date and time.', 400
            before_row = adminfx.snapshot_row('vollis_game', game_id)
            edit_vollis_game(game_id, game_time, winner, winner_score, loser, loser_score, get_user_now(), game_id, location=request.form.get('location'))
            clear_stats_cache()
            
            # Log the action for the activity feed
            user = session.get('username', 'unknown')
            details = f"Game ID {game_id}: {winner} vs {loser} ({winner_score}-{loser_score})"
            log_user_action(user, 'Edited vollis game', details)
            log_activity('Edited vollis game', target='vollis_game', target_id=game_id,
                         summary=details, before=before_row,
                         after=adminfx.snapshot_row('vollis_game', game_id))
            
            return redirect(return_url or url_for('edit_vollis_games', year=str(date.today().year)))
 
    return render_template('edit_vollis_game.html', return_url=return_url, games_year=games_year, locations=saved_game_locations(), game_location=game_location, game=game, players=players, year=str(date.today().year))


@app.route('/delete_vollis_game/<int:id>/',methods = ['GET','POST'])
@login_required
def delete_vollis_game(id):
    game_id = id
    game = find_vollis_game(id)
    if not game:
        abort(404)
    if id not in _editable_game_ids('vollis_games', [id]):
        abort(403)
    games_year = request.form.get('games_year') or request.args.get('games_year')
    return_url = url_for('vollis_games', year=games_year) if games_year else None
    cancel_url = url_for('update_vollis_game', id=id, games_year=games_year,
                         from_add_game=request.args.get('from_add_game')) if request.args.get('from_edit') == 'true' else None
    from_add_game = request.args.get('from_add_game', 'false')
    from_redesign = request.args.get('from_redesign', 'false')
    if request.method == 'POST':
        # Log the action for the activity feed before deleting
        user = session.get('username', 'unknown')
        details = f"Game ID {game_id}: {game[0][2]} vs {game[0][3]} ({game[0][4]}-{game[0][5]})"
        log_user_action(user, 'Deleted vollis game', details)
        before_row = adminfx.snapshot_row('vollis_game', game_id)
        remove_vollis_game(game_id)
        log_activity('Deleted vollis game', target='vollis_game', target_id=game_id,
                     summary=details, before=before_row)
        
        # Redirect back to appropriate page
        if return_url:
            return redirect(return_url)
        if request.form.get('from_redesign') == 'true':
            return redirect(url_for('add_vollis_game'))
        if request.form.get('from_add_game') == 'true':
            return redirect(url_for('add_vollis_game'))
        return redirect(url_for('edit_vollis_games', year=str(date.today().year)))
 
    return render_template('delete_vollis_game.html', return_url=return_url, cancel_url=cancel_url, games_year=games_year, game=game, from_add_game=from_add_game, from_redesign=from_redesign)

@app.route('/single_game_stats/<game_name>/')
def single_game_stats(game_name):
    return redirect(url_for('index'))

@app.route('/single_game_stats/<game_name>/<year>/')
def single_game_stats_with_year(game_name, year):
    return redirect(url_for('index'))






## OTHER ROUTES




def build_other_game_cards(year, exclude_volleyball=True, minimum_games=1):
    """Build per-game cards for other games.
    
    If exclude_volleyball is True, consolidates all Volleyball games into a single summary card.
    minimum_games is used to filter players in the consolidated volleyball card.
    """
    from other_functions import other_year_games, other_game_names, total_game_name_stats, other_game_type_for_name
    
    games = other_year_games(year)
    game_cards = []
    volleyball_games = []
    
    if games:
        game_names = other_game_names(games)
        for game_name in game_names:
            game_specific = [game for game in games if game.get('game_name') == game_name]
            if not game_specific:
                continue
            
            # Check if this is a volleyball game
            game_type = other_game_type_for_name(games, game_name)
            if exclude_volleyball and game_type == 'Volleyball':
                volleyball_games.extend(game_specific)
                continue
            
            stats_for_game = total_game_name_stats(game_specific)
            if not stats_for_game:
                continue
            
            # Calculate minimum games for this game type using same formula as doubles
            num_games = len(game_specific)
            if num_games < 30:
                card_minimum_games = 1
            else:
                card_minimum_games = num_games // 30
            
            # Split stats into qualified and rare
            qualified_stats = [s for s in stats_for_game if s[4] >= card_minimum_games]
            rare_stats = [s for s in stats_for_game if s[4] < card_minimum_games]
            
            game_cards.append(attach_other_ratings({
                'game_name': game_name,
                'stats': qualified_stats,
                'rare_stats': rare_stats,
                'minimum_games': card_minimum_games,
                'total_games': len(game_specific)  # Count actual games, not player participations
            }, year))
        
        # Add consolidated volleyball card if we have volleyball games
        if exclude_volleyball and volleyball_games:
            volleyball_stats = total_game_name_stats(volleyball_games)
            if volleyball_stats:
                total_vb_games = len(volleyball_games)  # Count actual games, not player participations
                # Count unique volleyball game types
                vb_game_names = set(g.get('game_name') for g in volleyball_games)
                
                # Calculate minimum games for volleyball based on total volleyball games
                if len(volleyball_games) < 30:
                    vb_minimum_games = 1
                else:
                    vb_minimum_games = len(volleyball_games) // 30
                
                # Split stats by minimum games requirement
                qualified_stats = [s for s in volleyball_stats if s[4] >= vb_minimum_games]
                rare_stats = [s for s in volleyball_stats if s[4] < vb_minimum_games]
                
                game_cards.append({
                    'game_name': 'Volleyball',
                    'game_type': 'Volleyball',
                    'is_consolidated': True,
                    'num_game_types': len(vb_game_names),
                    'stats': qualified_stats,
                    'rare_stats': rare_stats,
                    'total_games': total_vb_games,
                    'minimum_games': vb_minimum_games
                })
    
    # Sort all cards by total games descending
    game_cards.sort(key=lambda x: x['total_games'], reverse=True)
    
    return game_cards


def build_volleyball_game_cards(year):
    """Build per-game cards for volleyball games only."""
    from other_functions import other_year_games, other_game_names, total_game_name_stats, other_game_type_for_name
    
    games = other_year_games(year)
    game_cards = []
    
    if games:
        game_names = other_game_names(games)
        for game_name in game_names:
            game_specific = [game for game in games if game.get('game_name') == game_name]
            if not game_specific:
                continue
            
            # Only include volleyball games
            game_type = other_game_type_for_name(games, game_name)
            if game_type != 'Volleyball':
                continue
            
            stats_for_game = total_game_name_stats(game_specific)
            if not stats_for_game:
                continue
            game_cards.append(attach_other_ratings({
                'game_name': game_name,
                'stats': stats_for_game,  # Pass all stats, template handles display limit
                'total_games': len(game_specific)  # Count actual games, not player participations
            }, year))
        
        # Sort by total games descending
        game_cards.sort(key=lambda x: x['total_games'], reverse=True)
    
    return game_cards


def _other_game_card_for_year(year, game_name):
    """Build stats card data for one other game type in a given year."""
    from other_functions import other_year_games, total_game_name_stats

    all_games = other_year_games(year)
    game_specific = [g for g in all_games if g.get('game_name') == game_name]
    if not game_specific:
        return None

    stats_for_game = total_game_name_stats(game_specific)
    num_games = len(game_specific)
    minimum_games = 1 if num_games < 30 else num_games // 30
    qualified_stats = [s for s in stats_for_game if (s[1] + s[2]) >= minimum_games]
    rare_stats = [s for s in stats_for_game if (s[1] + s[2]) < minimum_games]
    return attach_other_ratings({
        'game_name': game_name,
        'stats': qualified_stats,
        'rare_stats': rare_stats,
        'minimum_games': minimum_games,
        'total_games': num_games,
    }, year)


@app.route('/volleyball_stats/')
def volleyball_stats_default():
    return redirect(url_for('volleyball_stats', year='All years'))

@app.route('/volleyball_stats/<year>/')
def volleyball_stats(year):
    """Volleyball stats page: one card per volleyball game type (Beach, Indoor, etc.)."""
    all_years = all_other_years()
    game_cards = build_volleyball_game_cards_styled(year)
    return render_template('volleyball_stats.html', game_cards=game_cards, year=year, all_years=all_years)


def build_volleyball_game_cards_styled(year):
    """Build per-game cards for volleyball games (from other games)."""
    from other_functions import other_year_games, other_game_names, total_game_name_stats
    
    games = other_year_games(year)
    game_cards = []
    
    if games:
        volleyball_games = [g for g in games if g.get('game_type') == 'Volleyball']
        game_names = other_game_names(volleyball_games)
        for game_name in game_names:
            from one_on_one import canonical_format
            if canonical_format(game_name) and (not request.path.startswith('/api/') or request.args.get('one_on_one') == '1'):
                continue
            game_specific = [g for g in volleyball_games if g.get('game_name') == game_name]
            stats_for_game = total_game_name_stats(game_specific)
            if not stats_for_game:
                continue
            num_games = len(game_specific)
            card_minimum_games = 1 if num_games < 30 else num_games // 30
            qualified_stats = [s for s in stats_for_game if s[4] >= card_minimum_games]
            rare_stats = [s for s in stats_for_game if s[4] < card_minimum_games]
            game_cards.append(attach_other_ratings({
                'game_name': game_name,
                'stats': qualified_stats,
                'rare_stats': rare_stats,
                'total_games': num_games,
                'minimum_games': card_minimum_games,
                'is_consolidated': False
            }, year))
        game_cards.sort(key=lambda x: x['total_games'], reverse=True)
    
    return game_cards


@app.route('/volleyball_player/<year>/<name>')
def volleyball_player_stats(year, name):
    """Volleyball stats page for a specific player."""
    from other_functions import other_year_games, total_game_name_stats, other_game_names, _is_valid_player_name
    
    all_years = all_other_years()
    games = other_year_games(year)
    
    # Filter to only volleyball games where this player participated
    player_volleyball_games = []
    for game in games:
        if game.get('game_type') != 'Volleyball':
            continue
        for i in range(1, 16):
            winner = game.get(f'winner{i}')
            loser = game.get(f'loser{i}')
            if (winner and _is_valid_player_name(winner) and winner == name) or \
               (loser and _is_valid_player_name(loser) and loser == name):
                player_volleyball_games.append(game)
                break
    
    # Calculate overall stats for this player
    wins, losses = 0, 0
    for game in player_volleyball_games:
        for i in range(1, 16):
            winner = game.get(f'winner{i}')
            loser = game.get(f'loser{i}')
            if winner and _is_valid_player_name(winner) and winner == name:
                wins += 1
                break
            if loser and _is_valid_player_name(loser) and loser == name:
                losses += 1
                break
    
    total_games = wins + losses
    win_percentage = wins / total_games if total_games > 0 else 0
    overall_stats = [[name, wins, losses, win_percentage, total_games]]
    
    # Build game cards for each volleyball game type this player has played
    game_cards = []
    game_names = other_game_names(player_volleyball_games)
    for game_name in game_names:
        game_specific = [g for g in player_volleyball_games if g.get('game_name') == game_name]
        if not game_specific:
            continue
        
        type_wins, type_losses = 0, 0
        for game in game_specific:
            for i in range(1, 16):
                winner = game.get(f'winner{i}')
                loser = game.get(f'loser{i}')
                if winner and _is_valid_player_name(winner) and winner == name:
                    type_wins += 1
                    break
                if loser and _is_valid_player_name(loser) and loser == name:
                    type_losses += 1
                    break
        
        type_total = type_wins + type_losses
        type_win_pct = type_wins / type_total if type_total > 0 else 0
        
        game_cards.append({
            'game_name': game_name,
            'wins': type_wins,
            'losses': type_losses,
            'win_percentage': type_win_pct,
            'total_games': type_total
        })
    
    game_cards.sort(key=lambda x: x['total_games'], reverse=True)
    
    return render_template('volleyball_player.html',
        player=name,
        year=year,
        all_years=all_years,
        stats=overall_stats,
        game_cards=game_cards,
        total_games=total_games,
        **player_avatar_context(name))


@app.route('/edit_other_game/<int:id>/',methods = ['GET','POST'])
@login_required
def update_other_game(id):
    from other_game_outcomes import parse_is_tie, validate_tie_scores, validate_tie_game_type
    game_id = id
    x = find_other_game(game_id)
    if not x:
        flash('Game not found!')
        return redirect(url_for('edit_other_games', year=str(date.today().year)))
    
    if id not in _editable_game_ids('other_games', [id]):
        abort(403)
    games_year = request.form.get('games_year') or request.args.get('games_year')
    return_url = url_for('other_games', year=games_year) if games_year else None
    # Get the full game data (all 20 fields); Row needs zip(keys, row) for column-name keys
    game_row = x[0]
    game_data_dict = dict(zip(game_row.keys(), game_row)) if hasattr(game_row, 'keys') else dict(game_row)
    games = other_year_games(str(date.today().year))
    games_all = other_year_games('All years')
    players = all_other_players(games)
    game_names = other_game_names(games_all)
    game_types = other_game_types(games_all)
    winner_count = next((i for i in range(15, 0, -1) if game_data_dict.get(f'winner{i}')), 1)
    loser_count = next((i for i in range(15, 0, -1) if game_data_dict.get(f'loser{i}')), 1)
    
    if request.method == 'POST':
        from time_display import edited_game_time
        game_datetime = edited_game_time(request.form, game_data_dict.get('game_date') or '')
        invalid_datetime = not game_datetime

        game_type = request.form.get('game_type', '')
        game_name = request.form.get('game_name', '')
        score_type = request.form.get('score_type', 'individual')
        winners = []
        winner_scores = []
        losers = []
        loser_scores = []

        for i in range(1, 16):
            winner_name = request.form.get(f'winner{i}', '').strip()
            winner_score_value = request.form.get(f'winner{i}_score', '').strip()
            if winner_name:
                winners.append(winner_name)
                winner_scores.append(winner_score_value if score_type == 'individual' else '')

        for i in range(1, 16):
            loser_name = request.form.get(f'loser{i}', '').strip()
            loser_score_value = request.form.get(f'loser{i}_score', '').strip()
            if loser_name:
                losers.append(loser_name)
                loser_scores.append(loser_score_value if score_type == 'individual' else '')

        comment = request.form.get('comment', '')
        
        # Get team scores (for team scoring mode)
        team_winner_score = request.form.get('winner_score', '').strip()
        team_loser_score = request.form.get('loser_score', '').strip()
        result_error = None
        try:
            is_tie = parse_is_tie(request.form.get('is_tie', game_data_dict.get('is_tie', False)))
            validate_tie_game_type(is_tie, game_type)
            validate_tie_scores(is_tie, score_type, winner_scores, loser_scores,
                                team_winner_score, team_loser_score)
        except ValueError as error:
            result_error = str(error)

        # Games that have had scores before (by game_name) must have scores on this entry too (unless "No Scores")
        from other_functions import game_name_requires_scores
        requires_scores = game_name_requires_scores(game_name)
        if score_type == 'none':
            has_scores = True
        elif requires_scores:
            if score_type == 'team':
                has_scores = bool(team_winner_score and team_loser_score)
            else:
                has_scores = bool(
                    any(s for s in winner_scores if s not in ('', None)) and
                    any(s for s in loser_scores if s not in ('', None))
                )
        else:
            has_scores = True

        if invalid_datetime:
            flash('Please enter a valid game date and time.')
        elif result_error:
            flash(result_error)
        elif not game_type or not game_name or not winners or not losers:
            flash('Required fields missing!')
        elif requires_scores and not has_scores:
            if score_type == 'team':
                flash('This game type uses team scores. Please enter both Winner and Loser team scores.')
            else:
                flash('This game type uses scores. Please enter at least one score for winners and one for losers.')
        else:
            # Update the game using the database function
            from other_functions import database_update_other_game
            from database_functions import create_connection
            
            database = '/home/Idynkydnk/stats/stats.db'
            conn = create_connection(database)
            if conn is None:
                database = r'stats.db'
                conn = create_connection(database)
            
            # Determine aggregate scores based on score type
            if score_type == 'team':
                aggregate_winner_score = int(team_winner_score) if team_winner_score else None
                aggregate_loser_score = int(team_loser_score) if team_loser_score else None
            elif score_type == 'none':
                aggregate_winner_score = None
                aggregate_loser_score = None
            else:
                aggregate_winner_score = next((int(score) for score in winner_scores if score not in ("", None)), None)
                aggregate_loser_score = next((int(score) for score in loser_scores if score not in ("", None)), None)
            
            before_row = adminfx.snapshot_row('other_game', game_id)
            with conn:
                game_data = tuple(
                    [game_datetime, game_type, game_name]
                    + (winners + [""] * 15)[:15]
                    + [(int(score) if score not in ("", None) else None) for score in (winner_scores + [None] * 15)[:15]]
                    + [aggregate_winner_score]
                    + (losers + [""] * 15)[:15]
                    + [(int(score) if score not in ("", None) else None) for score in (loser_scores + [None] * 15)[:15]]
                    + [aggregate_loser_score, comment, get_user_now(), game_id]
                )
                database_update_other_game(conn, game_data, is_tie=is_tie, location=request.form.get('location'))
            
            # Log the action for the activity feed
            user = session.get('username', 'unknown')
            result_labels = ('Tied side 1', 'Tied side 2') if is_tie else ('Winners', 'Losers')
            details = f"Game ID {game_id}: {game_type} - {game_name}; {result_labels[0]}: {', '.join(winners)}; {result_labels[1]}: {', '.join(losers)}"
            log_user_action(user, 'Edited other game', details)
            log_activity('Edited other game', target='other_game', target_id=game_id,
                         summary=details, before=before_row,
                         after=adminfx.snapshot_row('other_game', game_id))
            
            return redirect(return_url or url_for('edit_other_games', year=str(date.today().year)))
 
    return render_template('edit_other_game.html', return_url=return_url, games_year=games_year, locations=saved_game_locations(), game=game_data_dict, players=players, year=str(date.today().year),
        game_names=game_names, game_types=game_types, winner_count=winner_count, loser_count=loser_count)


@app.route('/delete_other_game/<int:id>/',methods = ['GET','POST'])
@login_required
def delete_other_game(id):
    game_id = id
    game = find_other_game(id)
    if not game:
        abort(404)
    if id not in _editable_game_ids('other_games', [id]):
        abort(403)
    games_year = request.form.get('games_year') or request.args.get('games_year')
    return_url = url_for('other_games', year=games_year) if games_year else None
    cancel_url = url_for('update_other_game', id=id, games_year=games_year,
                         from_add_game=request.args.get('from_add_game')) if request.args.get('from_edit') == 'true' else None
    from_add_game = request.args.get('from_add_game', 'false')
    from_redesign = request.args.get('from_redesign', 'false')
    
    if request.method == 'POST':
        # Log the action for the activity feed before deleting
        user = session.get('username', 'unknown')
        # Raw database structure: [id, game_date, game_type, game_name, winner1, winner2, ..., winner_score, loser1, ..., loser_score, comment, updated_at]
        details = f"Game ID {game_id}: {game[0][2]} - {game[0][3]} ({game[0][4]} vs {game[0][11]})"
        log_user_action(user, 'Deleted other game', details)
        before_row = adminfx.snapshot_row('other_game', game_id)
        remove_other_game(game_id)
        log_activity('Deleted other game', target='other_game', target_id=game_id,
                     summary=details, before=before_row)
        
        # Redirect back to appropriate page
        if return_url:
            return redirect(return_url)
        if request.form.get('from_redesign') == 'true':
            return redirect(url_for('add_other_game'))
        if request.form.get('from_add_game') == 'true':
            return redirect(url_for('add_other_game'))
        return redirect(url_for('edit_other_games', year=str(date.today().year)))
 
    return render_template('delete_other_game.html', return_url=return_url, cancel_url=cancel_url, games_year=games_year, game=game[0], from_add_game=from_add_game, from_redesign=from_redesign)

@app.route('/game_name_stats/<path:game_name>/')
def game_name_stats(game_name):
    return redirect(url_for('game_name_stats_with_year', game_name=game_name, year=browse_game_year(game_name)))

@app.route('/game_name_stats/<path:game_name>/<year>/')
def game_name_stats_with_year(game_name, year):
    """Stats page for a single other game type."""
    from other_functions import game_name_years
    from one_on_one import canonical_format
    if canonical_format(game_name):
        return redirect(url_for('vollis_stats', year=year, format=canonical_format(game_name)))

    all_years = game_name_years(game_name)
    if str(year) not in {str(value) for value in all_years}:
        all_years = [year, *all_years]
    card = _other_game_card_for_year(year, game_name)
    return render_template(
        'other_game_stats.html',
        game_name=game_name,
        year=year,
        all_years=all_years,
        card=card,
    )

@app.route('/player_game_stats/<year>/<game_name>/<player_name>/')
def player_game_stats(year, game_name, player_name):
    """Player game stats page for specific game types."""
    from other_functions import player_game_name_games, player_game_name_stats, game_name_years
    
    all_years = game_name_years(game_name)
    games = player_game_name_games(year, game_name, player_name)
    stats = player_game_name_stats(games, player_name)
    
    return render_template('player_game_stats.html',
        player_name=player_name,
        game_name=game_name,
        year=year,
        all_years=all_years,
        stats=stats,
        games=games,
        **player_avatar_context(player_name))


# Authentication routes
@app.route('/login', methods=['GET', 'POST'])
def login():
    return app.extensions['email_login']()

@app.route('/logout')
def logout():
    # Get the current user before clearing session
    username = session.get('username')
    
    # Clear session
    session.pop('logged_in', None)
    session.pop('username', None)
    
    # Clear remember me cookie
    auth_token = request.cookies.get('remember_token')
    if auth_token:
        revoke_auth_token(auth_token)
    
    # Revoke all tokens for this user (optional - for security)
    if username:
        revoke_all_user_tokens(username)
    
    response = make_response(redirect(url_for('index')))
    response.set_cookie('remember_token', '', expires=0)
    
    flash('You have been logged out.', 'info')
    return response

# --- API for iPhone app: auth + doubles CRUD and sync ---

@app.route('/api/auth/login', methods=['POST'])
def api_login():
    """API login: POST JSON {username, password}. Returns {token, username} for use in Authorization: Bearer <token>."""
    data = request.get_json(force=True, silent=True) or {}
    username = (data.get('username') or '').strip()
    password = data.get('password') or ''
    ip = _client_ip()
    if login_rate_limited(ip):
        return jsonify({'error': 'Too many failed login attempts. Try again in a few minutes.'}), 429
    if not verify_password(username, password):
        record_login_failure(ip)
        return jsonify({'error': 'Invalid username or password'}), 401
    clear_login_failures(ip)
    username = establish_user_session(username, login=True)
    token = create_auth_token(username)
    log_activity('Logged in', summary=f'iPhone app login from {ip}', username=username)
    return jsonify({'token': token, 'username': username})

@app.route('/api/doubles/games', methods=['GET'])
@local_game_snapshot
def api_doubles_list():
    """List doubles games. Query: year=YYYY (optional), since=ISO8601 (optional, for sync - games with updated_at >= since). Public read."""
    from ios_api import set_game_edit_permissions
    database = _api_get_db()
    conn = sqlite3.connect(database)
    conn.row_factory = sqlite3.Row
    from stats_location_filter import filter_stats_connection
    filter_stats_connection(conn, 'games')
    if 'limit' in request.args and not request.args.get('since'):
        from game_browse_page import game_page
        try:
            rows, page = game_page(conn, 'games')
            games = [_api_game_row_to_dict(r) for r in rows]
            set_game_edit_permissions('games', games)
            return jsonify(games=games, **page)
        finally:
            conn.close()
    cur = conn.cursor()
    year = request.args.get('year', '').strip()
    since = request.args.get('since', '').strip()
    if since:
        try:
            # Parse ISO8601 and compare; SQLite stores as text
            dt = datetime.fromisoformat(since.replace('Z', '+00:00'))
            since_str = dt.strftime('%Y-%m-%d %H:%M:%S')
        except (ValueError, TypeError):
            since_str = None
    else:
        since_str = None
    if since_str:
        cur.execute("SELECT * FROM games WHERE updated_at >= ? ORDER BY game_date DESC", (since_str,))
    elif year and year != 'All years':
        cur.execute("SELECT * FROM games WHERE strftime('%Y', game_date) = ? ORDER BY game_date DESC", (year,))
    else:
        cur.execute("SELECT * FROM games ORDER BY game_date DESC")
    rows = cur.fetchall()
    conn.close()
    games = [_api_game_row_to_dict(r) for r in rows]
    set_game_edit_permissions('games', games)
    since_str_for_deletes = since_str
    try:
        from ios_api import deleted_ids_since
        deleted_ids = deleted_ids_since('doubles_game', since_str_for_deletes)
    except Exception:
        deleted_ids = []
    return jsonify({'games': games, 'deleted_ids': deleted_ids})

@app.route('/api/doubles/games/<int:game_id>', methods=['GET'])
def api_doubles_get(game_id):
    """Get one doubles game by id."""
    x = find_game(game_id)
    if not x or not x[0]:
        return jsonify({'error': 'Game not found'}), 404
    return jsonify(_api_game_row_to_dict(x[0]))

@app.route('/api/doubles/games', methods=['POST'])
@api_login_required
@idempotent_game('doubles')
def api_doubles_create():
    """Create a doubles game, including an optional location."""
    data = request.get_json(force=True, silent=True) or {}
    from time_display import api_game_time, game_write_time
    try:
        game_date = api_game_time(data.get('game_date'))
    except ValueError as error:
        return jsonify(error=str(error)), 400
    winner1 = (data.get('winner1') or '').strip()
    winner2 = (data.get('winner2') or '').strip()
    loser1 = (data.get('loser1') or '').strip()
    loser2 = (data.get('loser2') or '').strip()
    try:
        winner_score = int(data.get('winner_score', 0))
        loser_score = int(data.get('loser_score', 0))
    except (TypeError, ValueError):
        return jsonify({'error': 'winner_score and loser_score must be integers'}), 400
    comments = (data.get('comments') or '').strip()
    entered_timezone = (data.get('entered_timezone') or '').strip() or None
    location = _new_game_location(data.get('location'))
    if not all([game_date, winner1, winner2, loser1, loser2]):
        return jsonify({'error': 'game_date, winner1, winner2, loser1, loser2 required'}), 400
    if winner_score <= loser_score:
        return jsonify({'error': "winner_score must be greater than loser_score"}), 400
    if winner1 == winner2 or winner1 == loser1 or winner1 == loser2 or winner2 == loser1 or winner2 == loser2 or loser1 == loser2:
        return jsonify({'error': 'All four player names must be unique'}), 400
    from player_functions import get_player_by_name, add_new_player
    for name in (winner1, winner2, loser1, loser2):
        if name and not get_player_by_name(name):
            add_new_player(name)
    updated_by = session.get('username', 'unknown')
    add_game_stats([game_date, winner1, winner2, loser1, loser2, winner_score, loser_score, game_write_time(entered_timezone), comments, entered_timezone, location], updated_by=updated_by)
    _remember_game_location(location)
    clear_stats_cache()
    update_kobs()
    # Return the created game (we don't have id easily; fetch last inserted or by unique key)
    conn = sqlite3.connect(_api_get_db())
    conn.row_factory = sqlite3.Row
    cur = conn.execute("SELECT * FROM games ORDER BY id DESC LIMIT 1")
    row = cur.fetchone()
    conn.close()
    new_row = adminfx.snapshot_last_row('doubles_game')
    log_activity('Added doubles game (iPhone)', target='doubles_game',
                 target_id=new_row['id'] if new_row else None,
                 summary=f"{winner1} & {winner2} beat {loser1} & {loser2} {winner_score}-{loser_score}",
                 after=new_row)
    if row:
        game = _api_game_row_to_dict(row)
        return jsonify(game), 201
    return jsonify({'message': 'Game created'}), 201

@app.route('/api/doubles/games/<int:game_id>', methods=['PUT'])
@api_login_required
def api_doubles_update(game_id):
    """Update a doubles game, including its optional location."""
    x = find_game(game_id)
    if not x or not x[0]:
        return jsonify({'error': 'Game not found'}), 404
    if game_id not in _editable_game_ids('games', [game_id]):
        return jsonify({'error': 'You can only edit games you entered.'}), 403
    row = x[0]
    # row is tuple: id, game_date, winner1, winner2, winner_score, loser1, loser2, loser_score, updated_at, comments, entered_timezone?, updated_by?
    def get(i, default=''):
        return (row[i] if i < len(row) else default) or default
    data = request.get_json(force=True, silent=True) or {}
    from time_display import api_game_time
    try:
        game_date = api_game_time(data['game_date']) if 'game_date' in data else get(1)
    except ValueError as error:
        return jsonify(error=str(error)), 400
    winner1 = (data.get('winner1') or get(2)).strip()
    winner2 = (data.get('winner2') or get(3)).strip()
    loser1 = (data.get('loser1') or get(5)).strip()
    loser2 = (data.get('loser2') or get(6)).strip()
    winner_score = int(data.get('winner_score', get(4)))
    loser_score = int(data.get('loser_score', get(7)))
    comments = (data.get('comments') or get(9)).strip() if data.get('comments') is not None else str(get(9)).strip()
    location = data.get('location')
    if winner_score <= loser_score:
        return jsonify({'error': "winner_score must be greater than loser_score"}), 400
    if winner1 == winner2 or winner1 == loser1 or winner1 == loser2 or winner2 == loser1 or winner2 == loser2 or loser1 == loser2:
        return jsonify({'error': 'All four player names must be unique'}), 400
    updated_at = get_user_now()
    updated_by = session.get('username', 'unknown')
    before_row = adminfx.snapshot_row('doubles_game', game_id)
    update_game(game_id, game_date, winner1, winner2, winner_score, loser1, loser2, loser_score,
                updated_at, comments, game_id, updated_by=updated_by, location=location)
    _remember_game_location(location)
    clear_stats_cache()
    update_kobs()
    log_activity('Edited doubles game (iPhone)', target='doubles_game', target_id=game_id,
                 summary=f"Game ID {game_id}: {winner1}/{winner2} vs {loser1}/{loser2} ({winner_score}-{loser_score})",
                 before=before_row, after=adminfx.snapshot_row('doubles_game', game_id))
    x = find_game(game_id)
    if x and x[0]:
        return jsonify(_api_game_row_to_dict(x[0]))
    return jsonify({'id': game_id, 'message': 'Updated'})

@app.route('/api/doubles/games/<int:game_id>', methods=['DELETE'])
@api_login_required
def api_doubles_delete(game_id):
    """Delete a doubles game."""
    x = find_game(game_id)
    if not x or not x[0]:
        return jsonify({'error': 'Game not found'}), 404
    before_row = adminfx.snapshot_row('doubles_game', game_id)
    remove_game(game_id)
    try:
        from ios_api import record_deletion
        record_deletion('doubles_game', game_id)
    except Exception:
        pass
    clear_stats_cache()
    update_kobs()
    log_activity('Deleted doubles game (iPhone)', target='doubles_game', target_id=game_id,
                 summary=f"Game ID {game_id}", before=before_row)
    return jsonify({'message': 'Deleted', 'id': game_id}), 200

@app.route('/notifications')
@admin_required
def notifications():
    """Notifications were removed; activity lives on the admin dashboard."""
    return redirect(url_for('admin_dashboard'))

@app.route('/mark_notifications_read', methods=['POST'])
@admin_required
def mark_notifications_read_route():
    """Notifications were removed; activity lives on the admin dashboard."""
    return redirect(url_for('admin_dashboard'))

@app.route('/api/notifications/count')
@api_login_required
def get_notification_count():
    """Legacy endpoint; notifications badge is retired."""
    return jsonify({'count': 0})

@app.route('/deploy', methods=['POST'])
def deploy():
    """Webhook endpoint for automated deployment. Requires X-Deploy-Token header
    matching the DEPLOY_TOKEN env var (set in the WSGI file on PythonAnywhere)."""
    expected_token = os.environ.get('DEPLOY_TOKEN', '')
    if not expected_token:
        return 'Deployment disabled: DEPLOY_TOKEN is not configured on the server', 503
    provided_token = request.headers.get('X-Deploy-Token', '')
    if not secrets.compare_digest(provided_token, expected_token):
        return 'Unauthorized', 403
    try:
        # Change to the stats directory
        os.chdir('/home/Idynkydnk/stats')
        
        # Pull latest changes
        subprocess.run(['git', 'fetch', 'origin'], check=True)
        subprocess.run(['git', 'reset', '--hard', 'origin/main'], check=True)
        
        # Reload the web app
        subprocess.run(['touch', '/var/www/idynkydnk_pythonanywhere_com_wsgi.py'], check=True)
        
        log_activity('Deployed site', summary='Auto-deploy from GitHub push', username='github')
        return 'Deployment successful', 200
    except Exception as e:
        return f'Deployment failed: {str(e)}', 500

@app.route('/api/set_timezone', methods=['POST'])
def set_timezone():
    """Store the user's timezone in the session (detected from browser)"""
    data = request.get_json()
    if data and 'timezone' in data:
        session['timezone'] = data['timezone']
        return jsonify({'status': 'ok', 'timezone': data['timezone']})
    return jsonify({'status': 'error', 'message': 'No timezone provided'}), 400

@app.route('/api/other_game_type/<game_name>')
def get_other_game_type(game_name):
    """API endpoint to get game type for a given game name"""
    games = other_year_games('All years')
    game_type = other_game_type_for_name(games, game_name)
    return {'game_type': game_type} if game_type else {'game_type': None}

@app.route('/api/other_game_common_scores/<game_name>')
def get_other_game_common_scores(game_name):
    """API endpoint to get most common winner/loser scores for a game name (for Coed score dropdowns)."""
    from other_functions import get_common_scores_for_game, get_one_on_one_common_scores
    data = (get_one_on_one_common_scores(game_name) if request.args.get('one_on_one') == '1'
            else get_common_scores_for_game(game_name))
    return jsonify(data)


@app.route('/api/doubles_players')
@api_login_required
def api_doubles_players():
    """Fresh doubles player list for add-game autocomplete after AJAX submit (no full reload)."""
    current_user = session.get('username')
    players = entry_player_names(_stats_db_path(), all_players_ordered_for_doubles(current_username=current_user),
        current_user, is_admin(current_user), women_only=entry_division(current_user) == 'women')
    return jsonify(players)


@app.route('/api/todays_doubles_dashboard')
@api_login_required
@local_game_snapshot
def api_todays_doubles_dashboard():
    """Today's stats + games for add doubles page (updates after AJAX submit)."""
    from ios_api import set_game_edit_permissions
    payload = todays_doubles_dashboard_payload()
    set_game_edit_permissions('games', payload['games'])
    return jsonify(payload)


@app.route('/api/other_game_players', defaults={'game_name': ''})
@app.route('/api/other_game_players/<game_name>')
@api_login_required
def get_other_game_players(game_name):
    """API endpoint to get players ordered for a game: by current user's last-entered first."""
    from other_functions import get_players_ordered_for_game
    current_username = session.get('username') or None
    players = get_players_ordered_for_game(game_name, current_username=current_username)
    players = entry_player_names(_stats_db_path(), players, current_username, is_admin(current_username))
    return jsonify(players)


@app.route('/api/other_game_info/<game_name>')
def get_other_game_info(game_name):
    """API endpoint to get game type, score type, and player counts for a given game name"""
    from other_functions import get_other_game_entry_info
    return get_other_game_entry_info(game_name)

@app.route('/api/search_all_players')
def api_search_all_players():
    """Search for players across all years and game types"""
    query = request.args.get('q', '').strip()
    if len(query) < 2:
        return jsonify([])
    
    try:
        all_players = get_all_unique_players()
        query_lower = query.lower()
        
        # Substring match so "ryan" also hits Bryan. Prefer names where a
        # word starts with the query so Ryan McCoy is not buried under Bryans.
        matching_players = [p for p in all_players if query_lower in (p or '').lower()]

        def _name_search_key(name):
            n = (name or '').lower()
            words = n.replace('-', ' ').split()
            word_hit = n.startswith(query_lower) or any(
                w.startswith(query_lower) for w in words
            )
            return (0 if word_hit else 1, n)

        matching_players.sort(key=_name_search_key)
        matching_players = matching_players[:50]
        
        # For each matching player, get their years and game counts
        results = []
        for player_name in matching_players:
            try:
                years_doubles = all_years_player(player_name) or []
            except:
                years_doubles = []
            
            try:
                years_vollis = [y for y in __import__('one_on_one').years(player=player_name) if y != 'All years']
            except:
                years_vollis = []
            
            try:
                years_other = all_years_other_player(player_name) or []
            except:
                years_other = []
            
            # Get most recent year they played (excluding 'All years')
            all_years_list = []
            for y in years_doubles:
                if y != 'All years' and y not in all_years_list:
                    all_years_list.append(y)
            for y in years_vollis:
                if y != 'All years' and y not in all_years_list:
                    all_years_list.append(y)
            for y in years_other:
                if y != 'All years' and y not in all_years_list:
                    all_years_list.append(y)
            
            most_recent_year = max(all_years_list) if all_years_list else None
            
            results.append({
                'name': player_name,
                'years': sorted(all_years_list, reverse=True),
                'most_recent_year': most_recent_year,
                'has_doubles': len(years_doubles) > 0,
                'has_vollis': len(years_vollis) > 0,
                'has_other': len(years_other) > 0
            })
        
        return jsonify(results)
    except Exception as e:
        # Log error and return empty results
        print(f"Error in search_all_players: {e}")
        return jsonify([])

@app.route('/api/search_email_recipients')
@api_login_required
def api_search_email_recipients():
    """Search known players/emails for AI summary recipient autocomplete."""
    query = request.args.get('q', '').strip()
    if len(query) < 2:
        return jsonify([])

    try:
        from player_functions import search_email_recipients
        return jsonify(search_email_recipients(query))
    except Exception as e:
        app.logger.exception('Error in search_email_recipients')
        return jsonify([])

@app.route('/api/clear_stats_cache', methods=['POST'])
@api_login_required
def api_clear_stats_cache():
    """Clear in-memory stats cache (e.g. after running DB migrations)."""
    clear_stats_cache()
    return jsonify({'status': 'ok', 'message': 'Stats cache cleared'})


@app.route('/api/delete_games', methods=['POST'])
@api_login_required
def api_delete_games():
    """API endpoint to delete multiple games at once"""
    data = request.get_json()
    game_ids = data.get('game_ids', [])
    game_type = data.get('game_type', 'doubles')  # doubles, vollis, or other
    
    if not game_ids:
        return {'success': False, 'error': 'No game IDs provided'}, 400
    
    deleted = 0
    user = session.get('username', 'unknown')
    
    for game_id in game_ids:
        try:
            if game_type == 'doubles':
                game = find_game(game_id)
                if game and len(game) > 0:
                    game_data = game[0]
                    details = f"Game ID {game_id}: {game_data[2]}/{game_data[3]} vs {game_data[5]}/{game_data[6]}"
                    log_user_action(user, 'Deleted doubles game (bulk)', details)
                    before_row = adminfx.snapshot_row('doubles_game', game_id)
                    remove_game(game_id)
                    log_activity('Deleted doubles game (bulk)', target='doubles_game',
                                 target_id=game_id, summary=details, before=before_row)
                    deleted += 1
            elif game_type == 'vollis':
                game = find_vollis_game(game_id)
                if game and len(game) > 0:
                    details = f"Game ID {game_id}: {game[0][2]} vs {game[0][3]}"
                    log_user_action(user, 'Deleted vollis game (bulk)', details)
                    before_row = adminfx.snapshot_row('vollis_game', game_id)
                    remove_vollis_game(game_id)
                    log_activity('Deleted vollis game (bulk)', target='vollis_game',
                                 target_id=game_id, summary=details, before=before_row)
                    deleted += 1
            elif game_type == 'other':
                game = find_other_game(game_id)
                if game:
                    details = f"Game ID {game_id}"
                    log_user_action(user, 'Deleted other game (bulk)', details)
                    before_row = adminfx.snapshot_row('other_game', game_id)
                    remove_other_game(game_id)
                    log_activity('Deleted other game (bulk)', target='other_game',
                                 target_id=game_id, summary=details, before=before_row)
                    deleted += 1
        except Exception as e:
            print(f"Error deleting game {game_id}: {e}")
    
    # Clear caches and update KOBs
    if deleted > 0:
        clear_stats_cache()
        if game_type == 'doubles':
            update_kobs()
    
    return {'success': True, 'deleted': deleted}

def _ensure_tournaments_table(conn):
    """Create tournaments table if it doesn't exist."""
    conn.execute('''
        CREATE TABLE IF NOT EXISTS tournaments (
            id integer PRIMARY KEY AUTOINCREMENT,
            tournament_date DATE NOT NULL,
            place text NOT NULL,
            team text NOT NULL,
            location text NOT NULL,
            tournament_name text NOT NULL
        )
    ''')
    conn.commit()

@app.route('/tournaments/')
@login_required
def tournaments():
    from tournament_store import event_list
    conn = sqlite3.connect(_api_get_db())
    cur = conn.cursor()
    try:
        events = event_list(conn, session['username'])
        _ensure_tournaments_table(conn)
        cur.execute('''
            SELECT id, tournament_date, place, team, location, tournament_name
            FROM tournaments
            ORDER BY tournament_date DESC
        ''')
        rows = cur.fetchall()
    except sqlite3.OperationalError:
        rows = []
    finally:
        conn.close()
    return make_response(render_template('tournaments.html', tournaments=rows, events=events),
                         {'Cache-Control': 'private, no-store'})

@app.route('/add_tournament/', methods=('GET', 'POST'))
@login_required
def add_tournament():
    """Add a tournament - form POST or show form."""
    if request.method == 'POST':
        tournament_date = request.form.get('tournament_date', '').strip()
        place = request.form.get('place', '').strip()
        team = request.form.get('team', '').strip()
        location = request.form.get('location', '').strip()
        tournament_name = request.form.get('tournament_name', '').strip()
        if tournament_date and place and team and location and tournament_name:
            conn = sqlite3.connect(_api_get_db())
            cur = conn.cursor()
            try:
                _ensure_tournaments_table(conn)
                cur.execute('''
                    INSERT INTO tournaments (tournament_date, place, team, location, tournament_name)
                    VALUES (?, ?, ?, ?, ?)
                ''', (tournament_date, place, team, location, tournament_name))
                conn.commit()
                log_activity('Added tournament', summary=f'{tournament_name} ({tournament_date}) - {place} place')
                flash('Tournament added.', 'success')
            except Exception as e:
                flash(f'Error saving: {e}', 'error')
            finally:
                conn.close()
            return redirect(url_for('tournaments'))
        flash('All fields are required.', 'error')
    return render_template('add_tournament.html')

@app.route('/edit_player/<int:player_id>/', methods=['GET', 'POST'])
@login_required
def edit_player(player_id):
    """Edit player information page"""
    from player_functions import (
        get_player_by_id, update_player_info,
        save_player_photo_upload, remove_player_photo,
    )

    player = get_player_by_id(player_id)

    if not player:
        flash('Player not found')
        return redirect(url_for('player_list'))

    if request.method == 'POST':
        full_name = request.form['full_name']
        nickname = (request.form.get('nickname') or '').strip() or None
        email = request.form['email'] if request.form['email'] else None
        date_of_birth = request.form['date_of_birth'] if request.form['date_of_birth'] else None
        height = request.form['height'] if request.form['height'] else None
        notes = request.form['notes'] if request.form['notes'] else None

        if not full_name:
            flash('Full name is required!')
        else:
            old_name = player[1]
            update_player_info(
                player_id, full_name, email, date_of_birth, height, notes,
                nickname=nickname,
            )

            photo_msg = ''
            try:
                if request.form.get('remove_photo') == '1':
                    remove_player_photo(player_id)
                    photo_msg = ' Photo removed.'
                elif request.files.get('photo') and request.files['photo'].filename:
                    save_player_photo_upload(player_id, request.files['photo'])
                    photo_msg = ' Photo updated.'
            except ValueError as e:
                flash(str(e), 'error')
                return render_template(
                    'edit_player.html',
                    player=get_player_by_id(player_id),
                    **player_avatar_context(full_name),
                )

            user = session.get('username', 'unknown')
            if old_name != full_name:
                log_user_action(user, 'Edited player', f'Renamed "{old_name}" to "{full_name}"')
                log_activity('Edited player', summary=f'Renamed "{old_name}" to "{full_name}"{photo_msg}')
                flash(f'Player updated successfully! Name changed from "{old_name}" to "{full_name}" across all games.{photo_msg}')
            else:
                log_user_action(user, 'Edited player', f'Updated info for "{full_name}"')
                log_activity('Edited player', summary=f'Updated info for "{full_name}"{photo_msg}')
                flash(f'Player updated successfully!{photo_msg}')
            return redirect(url_for('player_list'))

    return render_template(
        'edit_player.html',
        player=player,
        **player_avatar_context(player[1]),
    )


@app.route('/api/player_photo/<path:name>/', methods=['POST'])
@api_login_required
def api_upload_player_photo(name):
    """Upload or remove a player photo from a player stats page."""
    from player_functions import (
        save_player_photo_upload,
        remove_player_photo,
        set_player_face_photo_focus,
        get_player_face_photo_focus,
    )

    name = name.strip()
    if not name:
        return jsonify({'success': False, 'error': 'Player name is required.'}), 400

    player = _ensure_player_record(name)
    if not player or not player[0]:
        return jsonify({'success': False, 'error': 'Could not find or create player record.'}), 400

    player_id = player[0]

    try:
        if request.form.get('focus_x') is not None and request.form.get('focus_y') is not None:
            z = request.form.get('focus_z')
            x, y, z = set_player_face_photo_focus(
                player_id,
                request.form.get('focus_x', 50),
                request.form.get('focus_y', 50),
                z if z is not None else None,
            )
            log_activity('Updated player photo', summary=f'Adjusted face crop for {name}')
            clear_stats_cache()
            return jsonify({'success': True, 'focus': {'x': x, 'y': y, 'z': z}})

        if request.form.get('remove') == '1':
            remove_player_photo(player_id)
            log_activity('Updated player photo', summary=f'Removed photo for {name}')
            clear_stats_cache()
            return jsonify({'success': True, 'photo_url': None, 'focus': {'x': 50, 'y': 50, 'z': 1}})

        file_storage = request.files.get('photo')
        if not file_storage or not file_storage.filename:
            return jsonify({'success': False, 'error': 'No photo file provided.'}), 400

        rel_path = save_player_photo_upload(player_id, file_storage)
        photo_url = url_for('static', filename=rel_path)
        fx, fy, fz = get_player_face_photo_focus(name)
        user = session.get('username', 'unknown')
        log_user_action(user, 'Uploaded player photo', name)
        log_activity('Updated player photo', summary=f'Uploaded photo for {name}')
        clear_stats_cache()
        return jsonify({
            'success': True,
            'photo_url': photo_url,
            'focus': {'x': fx, 'y': fy, 'z': fz},
        })
    except ValueError as e:
        return jsonify({'success': False, 'error': str(e)}), 400
    except Exception as e:
        app.logger.exception('Player photo upload failed')
        return jsonify({'success': False, 'error': f'Upload failed: {e}'}), 500


@app.route('/api/player_ai_image_traits/<path:name>/', methods=['POST'])
@api_login_required
def api_save_player_ai_image_traits(name):
    """Save a player's signature-look phrase list for AI email images."""
    from player_functions import set_player_ai_image_traits

    name = name.strip()
    if not name:
        return jsonify({'success': False, 'error': 'Player name is required.'}), 400

    player = _ensure_player_record(name)
    if not player or not player[0]:
        return jsonify({'success': False, 'error': 'Could not find or create player record.'}), 400

    data = request.get_json(silent=True) or {}
    if isinstance(data, dict) and 'phrases' in data:
        traits = data.get('phrases')
        if not isinstance(traits, list):
            return jsonify({'success': False, 'error': 'Phrases must be a list.'}), 400
    elif request.form.get('phrases') is not None:
        try:
            traits = json.loads(request.form.get('phrases', '[]'))
        except json.JSONDecodeError:
            return jsonify({'success': False, 'error': 'Invalid phrase list.'}), 400
    elif request.form.get('traits') is not None:
        traits = request.form.get('traits', '')
    else:
        traits = data.get('traits', '') if isinstance(data, dict) else ''

    try:
        phrases = set_player_ai_image_traits(player[0], traits)
        log_activity('Updated signature look', summary=f'Updated AI image traits for {name}')
        clear_stats_cache()
        return jsonify({
            'success': True,
            'phrases': phrases,
            'traits': '; '.join(phrases),
        })
    except ValueError as e:
        return jsonify({'success': False, 'error': str(e)}), 400
    except Exception as e:
        app.logger.exception('Player AI image traits save failed')
        return jsonify({'success': False, 'error': f'Save failed: {e}'}), 500


@app.route('/api/player_ai_image/<path:name>/', methods=['GET', 'POST'])
@api_login_required
def api_generate_player_ai_image(name):
    """Upload, restore, remove, or generate the saved AI character sheet for a player."""
    from email_content import ImageGenerationError, ai_api_key_error_message
    from player_functions import (
        activate_player_ai_image,
        clear_player_ai_image,
        delete_player_ai_image_version,
        get_player_ai_image_traits,
        get_player_photo_path,
        save_player_ai_image_upload,
    )

    name = name.strip()
    if not name:
        return jsonify({'success': False, 'error': 'Player name is required.'}), 400

    if request.method == 'GET':
        return jsonify(_player_ai_image_api_payload(name))

    player = _ensure_player_record(name)
    if not player or not player[0]:
        return jsonify({'success': False, 'error': 'Could not find or create player record.'}), 400

    player_id = player[0]
    username = session.get('username', 'unknown')

    data = request.get_json(silent=True) or {}

    def _flag(key):
        form_val = request.form.get(key)
        if form_val in ('1', 'true', 'True', 'on'):
            return True
        val = data.get(key) if isinstance(data, dict) else None
        return val in (1, '1', True, 'true', 'True')

    def _text(key):
        form_val = (request.form.get(key) or '').strip()
        if form_val:
            return form_val
        val = data.get(key) if isinstance(data, dict) else None
        return str(val).strip() if val else ''

    try:
        restore_path = _text('restore_path')
        delete_path = _text('delete_path')
        if restore_path or delete_path or _flag('remove'):
            if not is_admin():
                return jsonify({
                    'success': False,
                    'error': (
                        'Only Kyle can delete or restore AI character pictures. '
                        'You can upload a new one; the previous picture is kept.'
                    ),
                }), 403
            if restore_path:
                activate_player_ai_image(player_id, restore_path)
                log_activity(
                    'Restored AI character',
                    summary=f'Restored a previous AI character for {name}',
                    username=username,
                )
            elif delete_path:
                delete_player_ai_image_version(player_id, delete_path)
                log_activity(
                    'Deleted AI character',
                    summary=f'Deleted an AI character picture for {name}',
                    username=username,
                )
            else:
                clear_player_ai_image(player_id)
                log_activity(
                    'Updated AI character',
                    summary=f'Removed AI character for {name} (files kept)',
                    username=username,
                )
            clear_stats_cache()
            return jsonify(_player_ai_image_api_payload(name))

        file_storage = request.files.get('photo')
        if file_storage and file_storage.filename:
            save_player_ai_image_upload(player_id, file_storage)
            log_user_action(username, 'Uploaded AI character', name)
            log_activity('Updated AI character', summary=f'Uploaded AI character for {name}', username=username)
            clear_stats_cache()
            return jsonify(_player_ai_image_api_payload(name))
    except ValueError as e:
        return jsonify({'success': False, 'error': str(e)}), 400
    except Exception as e:
        app.logger.exception('Player AI character upload failed')
        return jsonify({'success': False, 'error': f'Upload failed: {e}'}), 500

    if not get_player_photo_path(name) and not get_player_ai_image_traits(name):
        return jsonify({
            'success': False,
            'error': 'Add a face photo or signature look before creating an AI character.',
        }), 400

    worker_alive = ai_jobs.daemon_is_alive()
    if worker_alive:
        job_id = ai_jobs.enqueue_player_ai_image_job(username, name)
        log_activity(
            'Queued AI character',
            summary=f'job #{job_id}: AI character for {name}',
            username=username,
        )
        return jsonify({
            'success': True,
            'job_id': job_id,
            'worker_alive': True,
            'can_delete': bool(is_admin()),
        })

    try:
        result = run_player_ai_image_job(username, name)
    except ImageGenerationError as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    except Exception as e:
        app.logger.exception('Player AI character generation failed')
        return jsonify({'success': False, 'error': str(e)[:300]}), 500

    if not result.get('success'):
        err = result.get('error') or ai_api_key_error_message()
        return jsonify({'success': False, 'error': err}), 500
    payload = _player_ai_image_api_payload(name)
    payload['worker_alive'] = False
    if result.get('ai_image_url'):
        payload['ai_image_url'] = result.get('ai_image_url')
    return jsonify(payload)


@app.route('/benchmarks')
def benchmarks():
    """Performance benchmarks page - admin only"""
    if not is_admin():
        flash('Access denied. This page is only available to administrators.', 'error')
        return redirect(url_for('index'))
    
    # Load all benchmark files from benchmarks folder
    benchmarks_dir = os.path.join(os.path.dirname(__file__), 'benchmarks')
    benchmark_list = []
    
    if os.path.exists(benchmarks_dir):
        for filename in sorted(os.listdir(benchmarks_dir), reverse=True):
            if filename.endswith('.json'):
                filepath = os.path.join(benchmarks_dir, filename)
                try:
                    with open(filepath, 'r') as f:
                        data = json.load(f)
                        data['filename'] = filename
                        benchmark_list.append(data)
                except Exception as e:
                    print(f"Error loading benchmark {filename}: {e}")
    
    return render_template('benchmarks.html', benchmarks=benchmark_list)

@app.route('/run_benchmark', methods=['POST'])
def run_benchmark():
    """Run a new benchmark - admin only"""
    if not is_admin():
        return jsonify({'success': False, 'error': 'Access denied'})
    
    import time
    from statistics import mean, stdev
    
    # Routes to benchmark
    routes = [
        ('/', 'Homepage'),
        ('/stats/2025/', 'Stats 2025'),
        ('/stats/2026/', 'Stats 2026'),
        ('/player_list/', 'Player List'),
        ('/games/', 'Games List'),
        ('/vollis_games/', '1v1 Games'),
        ('/other_games/', 'Other Games'),
        ('/vollis_stats/', '1v1 Stats'),
        ('/other_stats/', 'Other Stats'),
        ('/volleyball_stats/', 'Volleyball Stats'),
        ('/tournaments/', 'Tournaments'),
    ]
    
    results = []
    runs = 3
    
    with app.test_client() as client:
        # Login first to access protected pages
        client.post('/login', data={'username': 'kyle', 'password': 'stats2025'})
        
        for route, name in routes:
            times = []
            errors = []
            
            for _ in range(runs):
                try:
                    start = time.perf_counter()
                    response = client.get(route)
                    elapsed = time.perf_counter() - start
                    
                    if response.status_code == 200:
                        times.append(elapsed)
                    else:
                        errors.append(f"HTTP {response.status_code}")
                except Exception as e:
                    errors.append(str(e))
            
            results.append({
                'route': route,
                'name': name,
                'times': times,
                'avg': mean(times) if times else None,
                'min': min(times) if times else None,
                'max': max(times) if times else None,
                'stdev': stdev(times) if len(times) > 1 else 0,
                'errors': errors,
                'runs': runs,
                'successful_runs': len(times),
            })
    
    # Save results
    benchmarks_dir = os.path.join(os.path.dirname(__file__), 'benchmarks')
    os.makedirs(benchmarks_dir, exist_ok=True)
    
    timestamp = datetime.now().isoformat()
    filename = f"benchmark_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    filepath = os.path.join(benchmarks_dir, filename)
    
    data = {
        'timestamp': timestamp,
        'results': results,
    }
    
    with open(filepath, 'w') as f:
        json.dump(data, f, indent=2)
    
    return jsonify({'success': True, 'filename': filename})

@app.route('/delete_benchmark/<filename>', methods=['POST'])
def delete_benchmark(filename):
    """Delete a benchmark file - admin only"""
    if not is_admin():
        flash('Access denied.', 'error')
        return redirect(url_for('index'))
    
    # Sanitize filename to prevent directory traversal
    if '..' in filename or '/' in filename:
        flash('Invalid filename.', 'error')
        return redirect(url_for('benchmarks'))
    
    benchmarks_dir = os.path.join(os.path.dirname(__file__), 'benchmarks')
    filepath = os.path.join(benchmarks_dir, filename)
    
    if os.path.exists(filepath):
        os.remove(filepath)
        flash('Benchmark deleted.', 'success')
    else:
        flash('Benchmark not found.', 'error')
    
    return redirect(url_for('benchmarks'))

@app.route('/testing_lab')
def testing_lab():
    """Testing lab for email and AI features"""
    if 'username' not in session:
        flash('Please login to access the testing lab', 'error')
        return redirect(url_for('login'))
    
    # Show active AI provider + optional Gemini model list for debugging
    provider = active_ai_provider() or 'none'
    available_models = f'Active provider: {provider}'
    try:
        import google.generativeai as genai
        api_key = os.environ.get('GEMINI_API_KEY')
        if api_key:
            genai.configure(api_key=api_key)
            models = genai.list_models()
            gemini_models = [
                model.name for model in models
                if 'generateContent' in model.supported_generation_methods
            ]
            available_models = f'{available_models}; Gemini models: {gemini_models}'
    except Exception as e:
        available_models = f'{available_models}; Gemini list error: {e}'

    return render_template('testing_lab.html', available_models=available_models)

@app.route('/generate_ai_summary', methods=['POST'])
def generate_ai_summary():
    """Generate AI summary for a specific date"""
    if 'username' not in session:
        return jsonify({'success': False, 'error': 'Not logged in'}), 401

    if not active_ai_provider():
        return jsonify({
            'success': False,
            'error': ai_api_key_error_message(),
        }), 400
    
    # Get the date from the request
    target_date = request.form.get('date', None)
    if not target_date:
        yesterday = datetime.now().date() - timedelta(days=1)
        target_date = yesterday.strftime('%Y-%m-%d')
    
    try:
        # Get stats for the date
        stats, games = specific_date_stats(target_date)
        
        if not games:
            return jsonify({
                'success': False,
                'error': f'No games found for {target_date}'
            }), 404
        
        recap, _ = write_game_recap('doubles', games, stats, target_date)
        return jsonify({
            'success': True,
            'summary': recap['summary'],
            'date': target_date,
            'games_count': len(games)
        })
        
    except Exception as e:
        return jsonify({
            'success': False,
            'error': f'Failed to generate summary: {str(e)}'
        }), 500

@app.route('/api/add_player', methods=['POST'])
@api_login_required
def api_add_player():
    """Add a new player via AJAX and ensure they appear in future dropdowns."""
    data = request.get_json() or {}
    full_name = (data.get('full_name') or '').strip()
    email = (data.get('email') or '').strip() or None
    date_of_birth = (data.get('date_of_birth') or '').strip() or None
    height = (data.get('height') or '').strip() or None
    notes = (data.get('notes') or '').strip() or None

    if not full_name:
        return jsonify({'success': False, 'error': 'Full name is required.'}), 400

    if email and not re.match(r'^[^@\s]+@[^@\s]+\.[^@\s]+$', email):
        return jsonify({'success': False, 'error': 'Invalid email address.'}), 400

    from player_functions import get_player_by_name, add_new_player

    existing = get_player_by_name(full_name)
    if existing:
        return jsonify({'success': False, 'error': 'Player already exists.'}), 400

    player_id = add_new_player(full_name, email=email, date_of_birth=date_of_birth, height=height, notes=notes)

    user = session.get('username', 'unknown')
    log_user_action(user, 'Added new player', f'{full_name} ({email or "no email"})')
    log_activity('Added new player', summary=f'{full_name} ({email or "no email"})')
    clear_stats_cache()

    return jsonify({'success': True, 'player_id': player_id})


@app.route('/api/rename_player', methods=['POST'])
@api_login_required
def api_rename_player():
    """Rename a player across all game types via AJAX."""
    data = request.get_json() or {}
    old_name = (data.get('old_name') or '').strip()
    new_name = (data.get('new_name') or '').strip()

    if not old_name or not new_name:
        return jsonify({'success': False, 'error': 'Both old name and new name are required.'}), 400

    if old_name == new_name:
        return jsonify({'success': False, 'error': 'New name must be different from the old name.'}), 400

    try:
        updates_made = update_player_name(old_name, new_name)
        user = session.get('username', 'unknown')
        log_user_action(user, 'Renamed player', f'"{old_name}" to "{new_name}" ({updates_made} records)')
        log_activity('Renamed player', summary=f'"{old_name}" to "{new_name}" ({updates_made} records)')
        
        # Clear caches so stats reflect the new name
        clear_stats_cache()
        
        return jsonify({'success': True, 'updates_made': updates_made, 'message': f'Successfully renamed "{old_name}" to "{new_name}" in {updates_made} records.'})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/delete_player', methods=['POST'])
@api_login_required
def api_delete_player():
    """Delete a roster player. Admin only (e.g. kyle)."""
    if not is_admin():
        return jsonify({'success': False, 'error': 'Admin access required.'}), 403

    data = request.get_json() or {}
    try:
        player_id = int(data.get('player_id'))
    except (TypeError, ValueError):
        return jsonify({'success': False, 'error': 'Valid player_id is required.'}), 400

    from player_functions import get_player_by_id, remove_player, count_player_games

    player = get_player_by_id(player_id)
    if not player:
        return jsonify({'success': False, 'error': 'Player not found.'}), 404

    full_name = player[1]
    game_count = count_player_games(full_name)

    if game_count > 0:
        return jsonify({
            'success': False,
            'error': (
                f'Cannot delete "{full_name}" — they appear in {game_count} game'
                f'{"s" if game_count != 1 else ""}. Rename them or remove those games first.'
            ),
        }), 400

    try:
        remove_player(player_id)
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

    user = session.get('username', 'unknown')
    log_user_action(user, 'Deleted player', f'{full_name} (id {player_id})')
    log_activity('Deleted player', target='player', target_id=player_id, summary=full_name)
    clear_stats_cache()

    return jsonify({'success': True, 'message': f'Deleted "{full_name}".'})


@app.route('/add_player_email', methods=['POST'])
@login_required
def add_player_email():
    """Add or update a player's email address from the AI summary preview."""
    data = request.get_json() or {}
    player_name = (data.get('player_name') or '').strip()
    email = (data.get('email') or '').strip()

    if not player_name or not email:
        return jsonify({'success': False, 'error': 'Player name and email are required.'}), 400

    if not re.match(r'^[^@\s]+@[^@\s]+\.[^@\s]+$', email):
        return jsonify({'success': False, 'error': 'Invalid email address.'}), 400

    from player_functions import get_player_by_name, add_new_player, update_player_info

    player_record = get_player_by_name(player_name)
    if player_record:
        player_id = player_record[0]
        # Preserve existing metadata when updating
        existing_full_name = player_record[1]
        date_of_birth = player_record[3]
        height = player_record[4]
        notes = player_record[5]
        update_player_info(player_id, existing_full_name, email=email,
                           date_of_birth=date_of_birth, height=height, notes=notes)
    else:
        add_new_player(player_name, email=email)

    user = session.get('username', 'unknown')
    log_user_action(user, 'Updated player email', f'{player_name} -> {email}')
    log_activity('Updated player email', summary=f'{player_name} -> {email}')
    clear_stats_cache()

    return jsonify({'success': True, 'email': email})


@app.route('/api/update_player_info', methods=['POST'])
@api_login_required
def api_update_player_info():
    """Update player info (nickname, email, birthday, height) from profile modal."""
    data = request.get_json() or {}
    player_name = (data.get('player_name') or '').strip()
    nickname = (data.get('nickname') or '').strip() or None
    email = (data.get('email') or '').strip() or None
    birthday = (data.get('birthday') or '').strip() or None
    height = (data.get('height') or '').strip() or None

    if not player_name:
        return jsonify({'success': False, 'error': 'Player name is required.'}), 400

    if email and not re.match(r'^[^@\s]+@[^@\s]+\.[^@\s]+$', email):
        return jsonify({'success': False, 'error': 'Invalid email address.'}), 400

    from player_functions import get_player_by_name, add_new_player, update_player_info

    try:
        player_record = get_player_by_name(player_name)
        if player_record:
            player_id = player_record[0]
            stored_name = player_record[1]
            # Keep photo/looks on this row even if only capitalization changed.
            name_to_save = player_name if player_name else stored_name
            # Use new values if provided, otherwise keep existing
            new_email = email if email else player_record[2]
            new_birthday = birthday if birthday else player_record[3]
            new_height = height if height else player_record[4]
            notes = player_record[5]
            # Nickname is always taken from the form so clearing it works.
            update_player_info(
                player_id, name_to_save, email=new_email,
                date_of_birth=new_birthday, height=new_height, notes=notes,
                nickname=nickname,
            )
        else:
            add_new_player(player_name, email=email, nickname=nickname)
            # If we just created the player, update with birthday/height if provided
            if birthday or height:
                player_record = get_player_by_name(player_name)
                if player_record:
                    update_player_info(
                        player_record[0], player_record[1],
                        email=email, date_of_birth=birthday, height=height, notes=None,
                        nickname=nickname,
                    )
    except Exception as e:
        app.logger.exception('Failed to update player info for %s', player_name)
        return jsonify({'success': False, 'error': str(e)}), 500

    # Confirm what is actually stored.
    saved = get_player_by_name(player_name)
    saved_nickname = ''
    if saved and len(saved) > 10 and saved[10]:
        saved_nickname = str(saved[10]).strip()

    user = session.get('username', 'unknown')
    updates = []
    if nickname: updates.append(f'nickname={nickname}')
    if email: updates.append(f'email={email}')
    if birthday: updates.append(f'birthday={birthday}')
    if height: updates.append(f'height={height}')
    log_user_action(user, 'Updated player info', f'{player_name}: {", ".join(updates) or "cleared fields"}')
    log_activity('Updated player info', summary=f'{player_name}: {", ".join(updates) or "cleared fields"}')
    clear_stats_cache()

    return jsonify({'success': True, 'nickname': saved_nickname})


@app.route('/opt_in_ai_emails')
def opt_in_ai_emails():
    """Handle opt-in link from AI summary emails"""
    email = request.args.get('email', '').strip()
    
    # Handle case where user clicked link in preview (placeholder not replaced)
    if not email or email == EMAIL_PLACEHOLDER or 'EMAIL_PLACEHOLDER' in email:
        return render_template('opt_in_error.html', error='This link only works from the actual email. When you receive the AI summary email, the link will be personalized for you.')
    
    if not re.match(r'^[^@\s]+@[^@\s]+\.[^@\s]+$', email):
        return render_template('opt_in_error.html', error='Invalid email address.')
    
    # Store opt-in preference - add note to player with this email
    from player_functions import get_player_by_name, update_player_info
    from database_functions import set_cur
    
    cur = set_cur()
    
    # Check if there's a player with this email
    cur.execute("SELECT id, full_name, email, notes FROM players WHERE email = ?", (email,))
    player = cur.fetchone()
    
    if player:
        # Update player's notes to include opt-in flag
        player_id = player[0]
        full_name = player[1]
        existing_email = player[2]
        existing_notes = player[3] or ""
        
        # Add opt-in flag if not already present
        if "AI_EMAILS_OPT_IN" not in existing_notes:
            new_notes = existing_notes + ("\n" if existing_notes else "") + "AI_EMAILS_OPT_IN"
            update_player_info(player_id, full_name, email=existing_email, notes=new_notes)
            success = True
        else:
            success = True  # Already opted in
    else:
        # No player found with this email - still show success
        success = True
    
    return render_template('opt_in_success.html', email=email, success=success)


def _apply_ai_email_opt_out(email):
    recap_subscriptions.unsubscribe(email)
    from player_functions import update_player_info

    cur = set_cur()
    cur.execute("SELECT id, full_name, email, notes FROM players WHERE email = ? COLLATE NOCASE", (email,))
    player = cur.fetchone()
    if not player:
        return True

    player_id, full_name, existing_email, existing_notes = player
    notes = existing_notes or ''
    if 'AI_EMAILS_OPT_IN' in notes:
        notes = notes.replace('AI_EMAILS_OPT_IN', '').strip()
    if 'AI_EMAILS_OPT_OUT' not in notes:
        notes = notes + ("\n" if notes else "") + "AI_EMAILS_OPT_OUT"
    update_player_info(player_id, full_name, email=existing_email, notes=notes.strip())
    return True


@app.route('/opt_out_ai_emails', methods=['GET', 'POST'])
def opt_out_ai_emails():
    """One-click unsubscribe from AI summary emails (List-Unsubscribe)."""
    email = (request.args.get('email') or request.form.get('email') or '').strip()

    if not email or email == EMAIL_PLACEHOLDER or 'EMAIL_PLACEHOLDER' in email:
        if request.method == 'POST':
            return 'Invalid unsubscribe link.', 400
        return render_template('opt_in_error.html', error='This unsubscribe link only works from the actual email.')

    if not re.match(r'^[^@\s]+@[^@\s]+\.[^@\s]+$', email):
        if request.method == 'POST':
            return 'Invalid email address.', 400
        return render_template('opt_in_error.html', error='Invalid email address.')

    _apply_ai_email_opt_out(email)

    if request.method == 'POST':
        return 'You have been unsubscribed from AI summary emails.', 200

    return render_template('opt_out_success.html', email=email)


@app.route('/cleanup_tokens')
def cleanup_tokens():
    """Clean up expired authentication tokens (can be called periodically)"""
    from email_content import cleanup_expired_solo_images

    cleanup_expired_tokens()
    solos_removed = cleanup_expired_solo_images()
    return f'Expired tokens cleaned up successfully; removed {solos_removed} expired solo image(s)', 200

def get_players_who_played_on_date(target_date):
    """Get all players who played on a specific date with their email addresses"""
    from player_functions import get_player_by_name
    
    # Get database connection
    cur = set_cur()
    
    # Get all games from that date across all game types
    players_set = set()
    
    # Doubles games
    cur.execute("SELECT winner1, winner2, loser1, loser2 FROM games WHERE date(game_date) = ?", (target_date,))
    doubles_games = cur.fetchall()
    for game in doubles_games:
        for player in game:
            if player and player.strip():
                players_set.add(player)
    
    # Vollis games
    cur.execute("SELECT winner, loser FROM vollis_games WHERE date(game_date) = ?", (target_date,))
    vollis_games = cur.fetchall()
    for game in vollis_games:
        for player in game:
            if player and player.strip():
                players_set.add(player)
    
    # Other games - get all player columns
    cur.execute("""SELECT winner1, winner2, winner3, winner4, winner5, winner6, 
                   loser1, loser2, loser3, loser4, loser5, loser6 
                   FROM other_games WHERE date(game_date) = ?""", (target_date,))
    other_games = cur.fetchall()
    for game in other_games:
        for player in game:
            if player and player.strip():
                players_set.add(player)
    
    # Get player emails
    players_with_emails = []
    for player_name in players_set:
        player_info = get_player_by_name(player_name)
        if player_info:
            # player_info format: (id, full_name, email, date_of_birth, height, notes, created_at, updated_at)
            email = player_info[2] if len(player_info) > 2 else None
            if email and email.strip():
                players_with_emails.append({
                    'name': player_name,
                    'email': email
                })
    
    return players_with_emails

@app.route('/test_email', methods=['POST'])
def test_email():
    """Send a test email to verify email configuration"""
    if 'username' not in session:
        return jsonify({'success': False, 'error': 'Not logged in'}), 401
    
    # Check if email is configured
    if not app.config['MAIL_USERNAME'] or not app.config['MAIL_PASSWORD']:
        return jsonify({
            'success': False, 
            'error': 'Email not configured. Please set MAIL_USERNAME and MAIL_PASSWORD environment variables.'
        }), 400
    
    try:
        # Create test email
        msg = Message(
            subject="Test Email from Stats Site",
            recipients=["acwodzinski@gmail.com"]
        )
        
        msg.body = "I love you"
        
        # Send the email (with retry for flaky outbound network)
        sent, errors = send_messages_with_retry([msg])
        if errors:
            raise Exception(errors[0])
        
        log_activity('Sent email', summary='Test email to acwodzinski@gmail.com')
        flash('Test email sent successfully to acwodzinski@gmail.com!', 'success')
        return jsonify({
            'success': True,
            'message': 'Test email sent to acwodzinski@gmail.com'
        })
        
    except Exception as e:
        error_msg = f"Failed to send test email: {str(e)}"
        flash(error_msg, 'error')
        return jsonify({
            'success': False,
            'error': error_msg
        }), 500

@app.route('/generate_and_email_today', methods=['POST'])
@login_required
def generate_and_email_today():
    """Send the AI summary email to selected recipients (from preview page)."""
    if not app.config.get('MAIL_USERNAME') or not app.config.get('MAIL_PASSWORD'):
        return jsonify({'success': False, 'error': 'Email not configured.'}), 400
    data = request.get_json() or {}
    selected_emails = data.get('selected_emails') or []
    additional_emails = data.get('additional_emails') or []
    email_html = data.get('email_html') or ''
    plain_text_body = data.get('plain_text_body') or ''
    hero_image_url = data.get('hero_image_url') or ''
    hero_image_path = data.get('hero_image_path') or ''
    subject = data.get('subject') or 'Vball Summary'
    recipients = [e.strip() for e in selected_emails if e and str(e).strip()]
    for raw in additional_emails:
        for e in str(raw).replace(',', ' ').replace(';', ' ').split():
            e = e.strip()
            if e and '@' in e and e not in recipients:
                recipients.append(e)
    if not recipients:
        return jsonify({'success': False, 'error': 'No recipients selected.'}), 400
    emails_sent, errors = send_ai_summary_messages(
        subject,
        email_html,
        plain_text_body,
        recipients,
        hero_image_url=hero_image_url or None,
        hero_image_path=hero_image_path or None,
    )
    if errors:
        log_activity('Email send failed', summary=f'AI summary "{subject}": sent to {emails_sent}, {len(errors)} failed: {"; ".join(errors)[:200]}')
    else:
        log_activity('Sent email', summary=f'AI summary "{subject}" to {emails_sent} recipient(s)')
    return jsonify({
        'success': True,
        'emails_sent': emails_sent,
        'errors': errors
    })


@app.route('/send_ai_email_form', methods=['POST'])
@login_required
def send_ai_email_form():
    """Send the AI summary email via plain HTML form (no JS needed)."""
    preview_ctx = _ai_summary_preview_from_form(request.form)

    if not app.config.get('MAIL_USERNAME') or not app.config.get('MAIL_PASSWORD'):
        flash('Email not configured.', 'error')
        return _render_ai_summary_preview_page(**preview_ctx)

    email_html = preview_ctx['email_html']
    plain_text_body = preview_ctx['plain_text_body']
    hero_image_url = preview_ctx['hero_image_url']
    hero_image_path = preview_ctx['hero_image_path']
    subject = preview_ctx['subject']
    additional_raw = preview_ctx['additional_emails_value']

    recipients = [e.strip() for e in preview_ctx['checked_emails'] if e and e.strip()]
    for e in additional_raw.replace(',', ' ').replace(';', ' ').replace('\n', ' ').split():
        e = e.strip()
        if e and '@' in e and e not in recipients:
            recipients.append(e)

    if not recipients:
        flash('No recipients selected.', 'error')
        return _render_ai_summary_preview_page(**preview_ctx)

    emails_sent, errors = send_ai_summary_messages(
        subject,
        email_html,
        plain_text_body,
        recipients,
        hero_image_url=hero_image_url or None,
        hero_image_path=hero_image_path or None,
    )

    if errors:
        log_activity('Email send failed', summary=f'AI summary "{subject}": sent to {emails_sent}, {len(errors)} failed: {"; ".join(errors)[:200]}')
        flash(f'Sent to {emails_sent} recipient(s), but {len(errors)} failed: {"; ".join(errors)}', 'error')
        return _render_ai_summary_preview_page(**preview_ctx)
    else:
        log_activity('Sent email', summary=f'AI summary "{subject}" to {emails_sent} recipient(s)')
        flash(f'Email sent to {emails_sent} recipient(s)!', 'success')
        return redirect(url_for('ai_summary'))


@app.route('/send_daily_emails', methods=['POST'])
def send_daily_emails():
    """Send emails to all players who played on a specific date"""
    if 'username' not in session:
        return jsonify({'success': False, 'error': 'Not logged in'}), 401
    
    # Get the date to send emails for (default to yesterday)
    target_date = request.form.get('date', None)
    if not target_date:
        yesterday = datetime.now().date() - timedelta(days=1)
        target_date = yesterday.strftime('%Y-%m-%d')
    
    # Check if email is configured
    if not app.config['MAIL_USERNAME'] or not app.config['MAIL_PASSWORD']:
        flash('Email not configured. Please set MAIL_USERNAME and MAIL_PASSWORD environment variables.', 'error')
        return jsonify({
            'success': False, 
            'error': 'Email not configured. Please contact administrator.'
        }), 400
    
    # Get players who played on that date
    players = get_players_who_played_on_date(target_date)
    
    if not players:
        flash(f'No players with email addresses found for {target_date}', 'warning')
        return jsonify({
            'success': False, 
            'error': f'No players with email addresses found for {target_date}'
        }), 404
    
    # Get stats for that date
    stats, games = specific_date_stats(target_date)
    
    # Build one message per player, then send them over a single connection with retries
    messages = []
    for player in players:
        # Find player's stats for that day
        player_stats = None
        for stat in stats:
            if stat[0] == player['name']:
                player_stats = stat
                break
        
        msg = Message(
            subject=f"Your Stats for {target_date}",
            recipients=[player['email']]
        )
        
        email_body = f"Hi {player['name']},\n\n"
        email_body += f"Here are your stats for {target_date}:\n\n"
        
        if player_stats:
            wins = player_stats[1]
            losses = player_stats[2]
            win_pct = player_stats[3] * 100
            differential = player_stats[4]
            
            email_body += f"Record: {wins}-{losses} ({win_pct:.1f}%)\n"
            email_body += f"Point Differential: {differential:+d}\n\n"
        else:
            email_body += "You played on this date!\n\n"
        
        email_body += f"Total games played on {target_date}: {len(games)}\n\n"
        email_body += "Thanks for playing!\n\n"
        email_body += "— Your Stats Team"
        
        msg.body = email_body
        messages.append(msg)
    
    emails_sent, errors = send_messages_with_retry(messages)
    
    # Flash success/error messages
    if emails_sent > 0:
        flash(f'Successfully sent {emails_sent} email(s) for {target_date}!', 'success')
        log_activity('Sent email', summary=f'Daily emails for {target_date} to {emails_sent} player(s)')
    
    if errors:
        for error in errors:
            flash(error, 'error')
    
    return jsonify({
        'success': True,
        'emails_sent': emails_sent,
        'errors': errors
    })


# ============================================
# ADMIN DASHBOARD
# ============================================

def _admin_share_previews(recap_limit=8, flyer_limit=8, job_limit=12):
    """Latest recaps, flyers, and AI jobs for the admin dashboard/API."""
    import flyer_functions as flyerfx

    site_base = (app.config.get('SITE_BASE_URL') or EMAIL_SITE_BASE_URL).rstrip('/')
    recap_entries, recap_total = adminfx.list_ai_recap_pages(page=1, per_page=recap_limit)
    flyer_entries, flyer_total = flyerfx.list_flyer_pages(page=1, per_page=flyer_limit)
    job_entries, job_total = ai_jobs.list_jobs(page=1, per_page=job_limit)
    recaps = [serialize_recap_list_entry(entry, site_base) for entry in recap_entries]
    flyers = [serialize_flyer_list_entry(entry, site_base) for entry in flyer_entries]
    for job in job_entries:
        job['created_at_fmt'] = _format_utc_str(job.get('completed_at') or job.get('created_at'))
        share_id = job.get('share_id') or ''
        job_type = job.get('job_type') or 'recap'
        try:
            if share_id and job_type == 'flyer':
                job['item_url'] = url_for('view_flyer', share_id=share_id, _external=True)
            elif share_id:
                job['item_url'] = url_for(
                    'view_ai_recap', share_id=share_id, published=1, _external=True,
                )
            elif job_type == 'flyer':
                job['item_url'] = url_for('flyer_job_status', job_id=job['id'], _external=True)
            elif job_type == 'player_ai_image':
                job['item_url'] = ''
            else:
                job['item_url'] = url_for(
                    'ai_summary_job_status', job_id=job['id'], _external=True,
                )
        except RuntimeError:
            job['item_url'] = ''
    return {
        'recent_recaps': recaps,
        'recap_total': recap_total,
        'recent_flyers': flyers,
        'flyer_total': flyer_total,
        'recent_jobs': job_entries,
        'job_total': job_total,
    }


@app.route('/admin/')
@admin_required
def admin_dashboard():
    """Admin dashboard: overview cards, activity feed, user management, quick actions."""
    today = date.today()
    counts = adminfx.games_counts(today.strftime('%Y-%m-%d'), (today - timedelta(days=6)).strftime('%Y-%m-%d'))
    recent_game = adminfx.most_recent_game()
    shares = _admin_share_previews()

    page = max(int(request.args.get('page', 1) or 1), 1)
    filter_username = (request.args.get('username') or '').strip()
    per_page = 25
    entries, total_entries = adminfx.get_activity_page(
        page=page, per_page=per_page, username=filter_username or None)
    total_activity_entries = adminfx.get_activity_page(per_page=0)[1] if filter_username else total_entries
    total_pages = max((total_entries + per_page - 1) // per_page, 1)
    entries = _format_activity_times(entries)

    users = adminfx.list_site_users()
    users = [dict(u, last_seen_fmt=_format_utc_str(u.get('last_seen')),
                  last_login_fmt=_format_utc_str(u.get('last_login'))) for u in users]

    try:
        db_size_mb = round(os.path.getsize(adminfx.stats_db_path()) / (1024 * 1024), 1)
    except OSError:
        db_size_mb = None

    return render_template('admin.html',
        counts=counts, recent_game=recent_game,
        entries=entries, page=page, total_pages=total_pages, total_entries=total_entries,
        filter_username=filter_username,
        total_activity_entries=total_activity_entries,
        users=users, db_size_mb=db_size_mb,
        email_configured=bool(app.config.get('MAIL_USERNAME') and app.config.get('MAIL_PASSWORD')),
        recent_recaps=shares['recent_recaps'], recap_total=shares['recap_total'],
        recent_flyers=shares['recent_flyers'], flyer_total=shares['flyer_total'],
        recent_jobs=shares['recent_jobs'], job_total=shares['job_total'])


@app.route('/admin/activity/')
@admin_required
def admin_activity():
    """Full site activity log with optional search and user filter."""
    page = max(int(request.args.get('page', 1) or 1), 1)
    search_q = (request.args.get('q') or '').strip()
    filter_username = (request.args.get('username') or '').strip()
    per_page = 50
    entries, total_entries = adminfx.get_activity_page(
        page=page, per_page=per_page, username=filter_username or None, q=search_q or None,
    )
    total_pages = max((total_entries + per_page - 1) // per_page, 1)
    entries = _format_activity_times(entries)

    user_meta = None
    if filter_username:
        users = [u for u in adminfx.list_site_users() if u['username'].lower() == filter_username.lower()]
        if users:
            u = users[0]
            user_meta = dict(
                u,
                last_seen_fmt=_format_utc_str(u.get('last_seen')),
                last_login_fmt=_format_utc_str(u.get('last_login')),
            )
            filter_username = u['username']

    return render_template(
        'admin_activity.html',
        entries=entries,
        page=page,
        total_pages=total_pages,
        total_entries=total_entries,
        search_q=search_q,
        filter_username=filter_username,
        user_meta=user_meta,
    )


@app.route('/admin/users/<username>/')
@admin_required
def admin_user_activity(username):
    """Everything one site user has done."""
    page = max(int(request.args.get('page', 1) or 1), 1)
    search_q = (request.args.get('q') or '').strip()
    per_page = 50
    entries, total_entries = adminfx.get_activity_page(
        page=page, per_page=per_page, username=username, q=search_q or None,
    )
    total_pages = max((total_entries + per_page - 1) // per_page, 1)
    entries = _format_activity_times(entries)

    users = [u for u in adminfx.list_site_users() if u['username'].lower() == username.lower()]
    user_meta = None
    if users:
        u = users[0]
        user_meta = dict(
            u,
            last_seen_fmt=_format_utc_str(u.get('last_seen')),
            last_login_fmt=_format_utc_str(u.get('last_login')),
        )
        username = u['username']

    return render_template(
        'admin_activity.html',
        entries=entries,
        page=page,
        total_pages=total_pages,
        total_entries=total_entries,
        search_q=search_q,
        filter_username=username,
        user_meta=user_meta,
    )


def _format_utc_str(ts):
    """Format a UTC timestamp string from SQLite into the session user's timezone."""
    if not ts:
        return None
    try:
        clean = str(ts).split('.')[0]
        dt_utc = datetime.strptime(clean, '%Y-%m-%d %H:%M:%S').replace(tzinfo=ZoneInfo('UTC'))
        tz = ZoneInfo(session.get('timezone')) if session.get('timezone') else ZoneInfo('UTC')
        return dt_utc.astimezone(tz).strftime('%b %d, %Y at %I:%M %p')
    except Exception:
        return str(ts)


def _format_activity_times(entries):
    for e in entries:
        e['created_at_fmt'] = _format_utc_str(e.get('created_at'))
        path = adminfx.activity_item_path(e)
        target = (e.get('target') or '').strip()
        if path.startswith('/recap/') and target:
            e['item_url'] = url_for('view_ai_recap', share_id=target, published=1)
        elif path.startswith('/flyer/') and target:
            e['item_url'] = url_for('view_flyer', share_id=target)
        else:
            e['item_url'] = ''
    return entries


@app.route('/admin/undo/<int:log_id>', methods=['POST'])
@admin_required
def admin_undo(log_id):
    """Reverse a logged game change (edit -> restore old values, delete -> re-insert, add -> remove)."""
    ok, message, target = adminfx.undo_entry(log_id)
    if ok:
        clear_stats_cache()
        if target == 'doubles_game':
            update_kobs()
        entry = adminfx.get_activity_entry(log_id)
        log_activity('Undid change', target=target, target_id=entry['target_id'] if entry else None,
                     summary=f"Undid log entry #{log_id}: {entry['summary'] if entry else ''}")
        flash(message, 'success')
    else:
        flash(message, 'error')
    return redirect(url_for('admin_dashboard'))


@app.route('/admin/ai-prompts/')
@admin_required
def admin_ai_prompts():
    """Browse saved AI summary prompts and generated text."""
    page = max(int(request.args.get('page', 1) or 1), 1)
    per_page = 25
    entries, total_entries = adminfx.get_ai_prompt_log_page(page=page, per_page=per_page)
    total_pages = max((total_entries + per_page - 1) // per_page, 1)
    for entry in entries:
        entry['created_at_fmt'] = _format_utc_str(entry.get('created_at'))
        try:
            game_ids = json.loads(entry.get('game_ids_json') or '[]')
        except json.JSONDecodeError:
            game_ids = []
        entry['game_count'] = len(game_ids)
        summary = (entry.get('summary_text') or '').strip()
        entry['summary_preview'] = (
            summary[:180] + '...' if len(summary) > 180 else summary
        )
        try:
            entry['solo_images'] = json.loads(entry.get('solo_images_json') or '[]')
        except json.JSONDecodeError:
            entry['solo_images'] = []
    return render_template(
        'admin_ai_prompts.html',
        entries=entries,
        page=page,
        total_pages=total_pages,
        total_entries=total_entries,
    )


@app.route('/admin/ai-recaps/')
@admin_required
def admin_ai_recaps():
    """Browse all published shareable AI recap pages."""
    page = max(int(request.args.get('page', 1) or 1), 1)
    per_page = 25
    entries, total_entries = adminfx.list_ai_recap_pages(page=page, per_page=per_page)
    total_pages = max((total_entries + per_page - 1) // per_page, 1)
    site_base = (app.config.get('SITE_BASE_URL') or EMAIL_SITE_BASE_URL).rstrip('/')
    entries = [serialize_recap_list_entry(entry, site_base) for entry in entries]
    return render_template(
        'admin_ai_recaps.html',
        entries=entries,
        page=page,
        total_pages=total_pages,
        total_entries=total_entries,
    )


@app.route('/admin/ai-recaps/delete', methods=['POST'])
@admin_required
def admin_ai_recaps_delete():
    """Delete a published AI recap page."""
    share_id = (request.form.get('share_id') or '').strip()
    page = max(int(request.form.get('page', 1) or 1), 1)
    if not share_id:
        flash('No recap selected.', 'error')
        return redirect(url_for('admin_ai_recaps', page=page))

    row = adminfx.get_ai_recap_page(share_id)
    if adminfx.delete_ai_recap_page(share_id):
        subject = ((row or {}).get('subject') or 'Game Recap').strip()
        username = ((row or {}).get('username') or 'unknown').strip()
        log_activity(
            'Deleted AI recap',
            target=share_id,
            summary=f'{subject} by {username}',
        )
        flash(f'Deleted recap "{subject}".', 'success')
    else:
        flash('Recap not found.', 'error')
    return redirect(url_for('admin_ai_recaps', page=page))


@app.route('/admin/ai-flyers/')
@admin_required
def admin_ai_flyers():
    """Browse all published shareable AI flyer pages with images and prompts."""
    import flyer_functions as flyerfx
    from email_content import filter_existing_solo_images

    page = max(int(request.args.get('page', 1) or 1), 1)
    per_page = 25
    entries, total_entries = flyerfx.list_flyer_pages(page=page, per_page=per_page)
    total_pages = max((total_entries + per_page - 1) // per_page, 1)
    site_base = (app.config.get('SITE_BASE_URL') or EMAIL_SITE_BASE_URL).rstrip('/')
    for entry in entries:
        entry['created_at_fmt'] = _format_utc_str(entry.get('created_at'))
        entry['flyer_image_url'] = adminfx.absolutize_hero_image_url(
            entry.get('flyer_image_url') or '', site_base,
        )
        # Keep expired solo entries so their prompts stay visible; just flag them.
        solo_images = list(entry.get('solo_images') or [])
        existing = {
            (img.get('url') or '')
            for img in filter_existing_solo_images(solo_images)
        }
        for img in solo_images:
            img['missing'] = (img.get('url') or '') not in existing
            img['url'] = adminfx.absolutize_hero_image_url(img.get('url') or '', site_base)
        entry['solo_images'] = solo_images
        entry['share_url'] = url_for('view_flyer', share_id=entry['share_id'], _external=True)
    return render_template(
        'admin_ai_flyers.html',
        entries=entries,
        page=page,
        total_pages=total_pages,
        total_entries=total_entries,
    )


@app.route('/admin/ai-flyers/delete', methods=['POST'])
@admin_required
def admin_ai_flyers_delete():
    """Delete a published AI flyer page."""
    import flyer_functions as flyerfx

    share_id = (request.form.get('share_id') or '').strip()
    page = max(int(request.form.get('page', 1) or 1), 1)
    if not share_id:
        flash('No flyer selected.', 'error')
        return redirect(url_for('admin_ai_flyers', page=page))

    row = flyerfx.get_flyer_page(share_id)
    if flyerfx.delete_flyer_page(share_id):
        game_name = ((row or {}).get('game_name') or 'Game Night').strip()
        username = ((row or {}).get('username') or 'unknown').strip()
        log_activity(
            'Deleted AI flyer',
            target=share_id,
            summary=f'{game_name} by {username}',
        )
        flash(f'Deleted flyer "{game_name}".', 'success')
    else:
        flash('Flyer not found.', 'error')
    return redirect(url_for('admin_ai_flyers', page=page))


@app.route('/admin/ai-images/')
@admin_required
def admin_ai_images():
    """Browse and delete AI illustration files taking up disk space."""
    image_stats = adminfx.list_ai_email_images()
    return render_template('admin_ai_images.html', image_stats=image_stats)


@app.route('/admin/ai-images/delete', methods=['POST'])
@admin_required
def admin_ai_images_delete():
    """Delete selected AI illustration files from disk."""
    action = (request.form.get('action') or 'delete_selected').strip()
    if action == 'delete_unused':
        image_stats = adminfx.list_ai_email_images()
        filenames = [img['filename'] for img in image_stats['images'] if not img['in_use']]
        deleted, missing, blocked = adminfx.delete_ai_email_images(filenames, allow_in_use=False)
    else:
        filenames = request.form.getlist('filenames')
        deleted, missing, blocked = adminfx.delete_ai_email_images(filenames, allow_in_use=True)

    if deleted:
        log_activity(
            'Deleted AI images',
            summary=f'Removed {len(deleted)} illustration file(s) from static/email_images/',
        )
        flash(f'Deleted {len(deleted)} image(s).', 'success')
    if blocked:
        flash(f'Skipped {len(blocked)} in-use image(s).', 'error')
    if missing and not deleted:
        flash('No matching image files found to delete.', 'error')
    if not deleted and not blocked and not missing:
        flash('No images selected.', 'error')
    return redirect(url_for('admin_ai_images'))


@app.route('/admin/users/add', methods=['POST'])
@admin_required
def admin_add_user():
    from werkzeug.security import generate_password_hash
    username = (request.form.get('username') or '').strip().lower()
    password = request.form.get('password') or ''
    make_admin = request.form.get('is_admin') == 'on'
    if not username or not password:
        flash('Username and password are required.', 'error')
    elif len(password) < 8:
        flash('Password must be at least 8 characters.', 'error')
    elif adminfx.get_site_user(username):
        flash(f'User "{username}" already exists.', 'error')
    else:
        adminfx.create_site_user(username, generate_password_hash(password, method='pbkdf2:sha256'), is_admin=make_admin)
        log_activity('Added site user', summary=f'{username}{" (admin)" if make_admin else ""}')
        flash(f'User "{username}" created.', 'success')
    return redirect(url_for('admin_dashboard'))


@app.route('/admin/users/reset_password', methods=['POST'])
@admin_required
def admin_reset_password():
    from werkzeug.security import generate_password_hash
    username = (request.form.get('username') or '').strip()
    password = request.form.get('password') or ''
    if not username or not password:
        flash('Username and new password are required.', 'error')
    elif len(password) < 8:
        flash('Password must be at least 8 characters.', 'error')
    elif adminfx.update_site_user(username, password_hash=generate_password_hash(password, method='pbkdf2:sha256')):
        log_activity('Reset user password', summary=username)
        flash(f'Password updated for "{username}".', 'success')
    else:
        flash(f'User "{username}" not found.', 'error')
    return redirect(url_for('admin_dashboard'))


@app.route('/admin/users/toggle_active', methods=['POST'])
@admin_required
def admin_toggle_active():
    username = (request.form.get('username') or '').strip()
    activate = request.form.get('activate') == '1'
    if username.lower() == (session.get('username') or '').lower():
        flash('You cannot deactivate your own account.', 'error')
    elif adminfx.update_site_user(username, active=activate):
        # Kick a deactivated user off any device immediately
        if not activate:
            revoke_all_user_tokens(username)
        log_activity('Reactivated site user' if activate else 'Deactivated site user', summary=username)
        flash(f'User "{username}" {"reactivated" if activate else "deactivated"}.', 'success')
    else:
        flash(f'User "{username}" not found.', 'error')
    return redirect(url_for('admin_dashboard'))


@app.route('/admin/users/delete', methods=['POST'])
@admin_required
def admin_delete_user():
    username = (request.form.get('username') or '').strip()
    if username.lower() == (session.get('username') or '').lower():
        flash('You cannot remove your own account.', 'error')
    elif adminfx.delete_site_user(username):
        log_activity('Removed site user', summary=username)
        flash(f'User "{username}" permanently removed.', 'success')
    else:
        flash(f'User "{username}" not found.', 'error')
    return redirect(url_for('admin_dashboard'))


@app.route('/admin/backup', methods=['POST'])
@admin_required
def admin_backup():
    """Copy stats.db into backups/ with a timestamp."""
    import shutil
    src = adminfx.stats_db_path()
    backup_dir = os.path.join(os.path.dirname(os.path.abspath(src)) or '.', 'backups')
    os.makedirs(backup_dir, exist_ok=True)
    dest = os.path.join(backup_dir, f"stats_backup_{datetime.now().strftime('%Y%m%d_%H%M%S')}.db")
    try:
        shutil.copy2(src, dest)
        log_activity('Backed up database', summary=os.path.basename(dest))
        flash(f'Database backed up to {os.path.basename(dest)}.', 'success')
    except Exception as e:
        flash(f'Backup failed: {e}', 'error')
    return redirect(url_for('admin_dashboard'))


def send_site_update_email(subject, bullets, usernames, shas=None, sent_by=None, player_names=None):
    """Email selected site users about chosen website changes.

    Returns (sent_count, errors, chosen_recipients).
    """
    subject = (subject or "What's new on the stats site and iPhone app").strip() or "What's new on the stats site and iPhone app"
    lines = [str(item).strip() for item in (bullets or []) if str(item).strip()]
    if not lines:
        return 0, ['Pick at least one change, or write a note to send.'], []
    if not (app.config.get('MAIL_USERNAME') and app.config.get('MAIL_PASSWORD')):
        return 0, ['Email is not configured on the server.'], []
    for username, player_name in (player_names or {}).items():
        adminfx.set_site_user_player(username, player_name)
    chosen = adminfx.resolve_site_update_recipients(usernames, player_names)
    wanted = [(name or '').strip() for name in (usernames or []) if (name or '').strip()]
    chosen_keys = {person['username'].lower() for person in chosen}
    missing = [name for name in wanted if name.lower() not in chosen_keys]
    if missing:
        return 0, [f'Pick a player with an email for: {", ".join(missing)}'], []
    if not chosen:
        return 0, ['Pick at least one user who has an email on their player profile.'], []
    site_url = (app.config.get('SITE_BASE_URL') or EMAIL_SITE_BASE_URL).rstrip('/')
    html_body = adminfx.site_update_html_body(lines, site_url=site_url)
    plain_body = adminfx.site_update_plain_body(lines)
    messages = []
    for person in chosen:
        msg = Message(subject=subject, recipients=[person['email']])
        msg.body = plain_body
        msg.html = html_body
        messages.append(msg)
    sent, errors = send_messages_with_retry(messages)
    if sent:
        adminfx.record_site_update_send(
            sent_by or session.get('username') or 'kyle',
            subject,
            shas or [],
            chosen,
            '\n'.join(lines),
        )
    names = ', '.join(person['username'] for person in chosen)
    if errors:
        log_activity(
            'Site update email failed',
            summary=f'Sent {sent} of {len(chosen)} ({names}): {"; ".join(errors)[:200]}',
            username=sent_by,
        )
    else:
        log_activity(
            'Sent site update',
            summary=f'{subject} to {sent} user(s): {names}',
            username=sent_by,
        )
    return sent, errors, chosen


def _site_update_payload(selected_shas=None, extra_notes='', usernames=None, subject=None, body=None):
    changes, git_error = adminfx.list_recent_site_changes()
    by_sha = {item['sha']: item for item in changes}
    selected = [by_sha[sha] for sha in (selected_shas or []) if sha in by_sha]
    bullets = adminfx.site_update_bullets(selected, extra_notes)
    default_body = '\n'.join(bullets)
    return {
        'changes': changes,
        'git_error': git_error,
        'selected_shas': [item['sha'] for item in selected],
        'extra_notes': extra_notes or '',
        'recipients': adminfx.list_site_update_recipients(),
        'players': adminfx.list_players_for_site_updates(),
        'selected_usernames': usernames or [],
        'subject': (subject or "What's new on the stats site and iPhone app").strip(),
        'body': body if body is not None else default_body,
        'email_configured': bool(app.config.get('MAIL_USERNAME') and app.config.get('MAIL_PASSWORD')),
    }


@app.route('/admin/site-updates', methods=['GET', 'POST'])
@admin_required
def admin_site_updates():
    """Kyle picks site changes, then chooses which users to email."""
    step = 'changes'
    form_error = None
    ctx = _site_update_payload()

    if request.method == 'POST':
        selected_shas = request.form.getlist('sha')
        extra_notes = (request.form.get('extra_notes') or '').strip()
        subject = (request.form.get('subject') or "What's new on the stats site and iPhone app").strip()
        body = request.form.get('body')
        usernames = request.form.getlist('username')
        action = (request.form.get('action') or '').strip()
        player_names = {}
        prefix = 'player_for__'
        for key in request.form:
            if key.startswith(prefix):
                player_names[key[len(prefix):]] = (request.form.get(key) or '').strip()
        ctx = _site_update_payload(
            selected_shas=selected_shas,
            extra_notes=extra_notes,
            usernames=usernames,
            subject=subject,
            body=body,
        )
        bullets = [line.strip() for line in (ctx['body'] or '').splitlines() if line.strip()]
        if action == 'send':
            sent, errors, chosen = send_site_update_email(
                subject, bullets, usernames, shas=ctx['selected_shas'],
                player_names=player_names,
            )
            if not chosen:
                form_error = errors[0] if errors else 'Could not send that update.'
                step = 'users'
            else:
                names = ', '.join(person['username'] for person in chosen)
                if errors:
                    flash(
                        f'Sent {sent} update email(s), but {len(errors)} failed: {"; ".join(errors)[:200]}',
                        'error',
                    )
                else:
                    flash(f'Sent site update to {sent} user(s): {names}.', 'success')
                return redirect(url_for('admin_site_updates'))
        elif action == 'changes':
            step = 'changes'
        else:
            if not ctx['selected_shas']:
                form_error = 'Select at least one change.'
                step = 'changes'
            else:
                step = 'users'

    return render_template(
        'admin_site_updates.html',
        step=step,
        form_error=form_error,
        **ctx,
    )


@app.route('/admin/clear_cache', methods=['POST'])
@admin_required
def admin_clear_cache():
    clear_stats_cache()
    log_activity('Cleared stats cache')
    flash('Stats cache cleared.', 'success')
    return redirect(url_for('admin_dashboard'))


@app.route('/admin/test_email', methods=['POST'])
@admin_required
def admin_test_email():
    """Send a test email and redirect back to the dashboard (form-friendly)."""
    if not app.config.get('MAIL_USERNAME') or not app.config.get('MAIL_PASSWORD'):
        flash('Email not configured.', 'error')
        return redirect(url_for('admin_dashboard'))
    to_addr = app.config.get('MAIL_USERNAME')
    try:
        msg = Message(subject='Test email from Stats admin dashboard', recipients=[to_addr])
        msg.body = 'Email sending works. Sent from the admin dashboard.'
        mail.send(msg)
        log_activity('Sent email', summary=f'Test email to {to_addr}')
        flash(f'Test email sent to {to_addr}.', 'success')
    except Exception as e:
        flash(f'Test email failed: {e}', 'error')
    return redirect(url_for('admin_dashboard'))


# ============================================
# ERROR PAGES
# ============================================

_ERROR_PAGE_COPY = {
    400: {
        'title': 'Bad Set',
        'call': 'Fault',
        'icon': 'fa-exclamation-triangle',
        'message': "That request didn't land cleanly. Check the URL or try the play again.",
    },
    403: {
        'title': 'Not on the Roster',
        'call': 'Blocked',
        'icon': 'fa-lock',
        'message': "You don't have access to this court. Sign in if you've got the password.",
    },
    404: {
        'title': 'Out of Bounds',
        'call': 'Whiff',
        'icon': 'fa-search',
        'message': "This page shanked into the bushes. It doesn't exist — or it already left the gym.",
    },
    405: {
        'title': 'Wrong Approach',
        'call': 'Illegal',
        'icon': 'fa-ban',
        'message': "That method isn't allowed here. Try a different angle of attack.",
    },
    500: {
        'title': 'Taking a quick timeout',
        'call': 'Timeout',
        'icon': 'fa-bolt',
        'message': "Stats couldn't load this page. Give it a moment, then try again. If you were saving a game, check your games before adding it again.",
    },
    502: {
        'title': 'Net Violation',
        'call': 'Replay',
        'icon': 'fa-unlink',
        'message': "An upstream server dropped the ball. Give it another swing shortly.",
    },
    503: {
        'title': 'Court Closed',
        'call': 'Delay',
        'icon': 'fa-tools',
        'message': "Stats is temporarily unavailable. Warm up a bit and try again soon.",
    },
}


def _wants_json_error_response():
    """Prefer JSON errors for API-ish clients."""
    if request.path.startswith('/api'):
        return True
    best = request.accept_mimetypes.best_match(['application/json', 'text/html'])
    return best == 'application/json' and (
        request.accept_mimetypes['application/json']
        > request.accept_mimetypes['text/html']
    )


def _render_error_page(error, code):
    copy = _ERROR_PAGE_COPY.get(code) or {
        'title': 'Side Out',
        'call': 'Error',
        'icon': 'fa-exclamation-circle',
        'message': "Something unexpected happened. Head back to the stats board and try again.",
    }
    if _wants_json_error_response():
        return jsonify({
            'success': False,
            'error': copy['title'],
            'message': copy['message'],
            'code': code,
        }), code
    # Avoid shared context processors: navigation and progress read the database,
    # which may be the very thing that failed. This template is self-contained.
    return app.jinja_env.get_template('error.html').render(
        error_code=code,
        error_title=copy['title'],
        error_call=copy['call'],
        error_icon=copy['icon'],
        error_message=copy['message'],
    ), code


@app.errorhandler(400)
@app.errorhandler(403)
@app.errorhandler(404)
@app.errorhandler(405)
@app.errorhandler(500)
@app.errorhandler(502)
@app.errorhandler(503)
def handle_http_error(error):
    code = getattr(error, 'code', None) or 500
    return _render_error_page(error, code)


@app.errorhandler(Exception)
def handle_unexpected_error(error):
    """Catch-all so unexpected crashes still get the branded page (non-debug)."""
    if app.debug:
        raise error
    app.logger.exception('Unhandled exception')
    return _render_error_page(error, 500)


import ios_api
ios_api.register_ios_api(app)
from pet_characters import register_pet_characters
register_pet_characters(app, __import__(__name__))
from private_accounts import register_private_accounts
register_private_accounts(app, __import__(__name__))
from content_safety import register_content_safety
register_content_safety(app, __import__(__name__))
from tournament_routes import register_tournaments
register_tournaments(app, __import__(__name__))
from seasons import register_seasons
register_seasons(app, __import__(__name__))
from policy_pages import register_policy_pages
register_policy_pages(app, __import__(__name__))
from personal_links import register_personal_links
register_personal_links(app)
from universal_links import register_universal_links
register_universal_links(app)
from template_delivery import register_template_delivery
register_template_delivery(app)


if __name__ == '__main__':
    # host='127.0.0.1' = local only (avoids HTTPS probes from browser/network)
    app.run(debug=True, host='127.0.0.1', port=5000)
