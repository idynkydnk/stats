"""Format game date/time for display, optionally with timezone abbreviation."""
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from flask import has_request_context, session


def stats_today():
    """Use the viewer's calendar day for games stored with local dates."""
    name = session.get('timezone') if has_request_context() else None
    if name:
        try:
            return datetime.now(ZoneInfo(name)).date()
        except (ZoneInfoNotFoundError, ValueError, TypeError):
            pass
    return datetime.now().date()


def format_game_time(datetime_str, timezone_name=None):
    """Format a stored game_date string for display.
    If timezone_name is set (e.g. 'America/Los_Angeles'), append abbreviation like (PST).
    Stored time is treated as local time in that zone for the abbreviation.
    """
    if not datetime_str:
        return ''
    s = datetime_str.strip()
    dt_naive = None
    try:
        dt_naive = datetime.strptime(s, "%Y-%m-%d %H:%M:%S.%f")
    except ValueError:
        try:
            dt_naive = datetime.strptime(s[:19], "%Y-%m-%d %H:%M:%S")
        except ValueError:
            try:
                dt_naive = datetime.strptime(s[:10], "%Y-%m-%d")
            except ValueError:
                return datetime_str
    has_time = len(s) > 10 and ' ' in s
    if timezone_name and has_time:
        try:
            from zoneinfo import ZoneInfo
            dt_aware = dt_naive.replace(tzinfo=ZoneInfo(timezone_name))
            return dt_aware.strftime("%m/%d/%Y %I:%M %p") + " (" + dt_aware.strftime("%Z") + ")"
        except Exception:
            pass
    if timezone_name and not has_time:
        try:
            from zoneinfo import ZoneInfo
            abbr = datetime.now(ZoneInfo(timezone_name)).strftime("%Z")
            return dt_naive.strftime("%m/%d/%y") + " (" + abbr + ")"
        except Exception:
            pass
    if has_time:
        return dt_naive.strftime("%m/%d/%Y %I:%M %p")
    return dt_naive.strftime("%m/%d/%y")


def game_write_time(timezone_name):
    """A backdated game still needs a current timestamp for incremental sync."""
    from zoneinfo import ZoneInfo
    try:
        zone = ZoneInfo(timezone_name) if timezone_name else None
    except (KeyError, ValueError, TypeError):
        zone = None
    return datetime.now(zone).strftime('%Y-%m-%d %H:%M:%S')


def api_game_time(value):
    """Keep the submitted wall clock, even for ISO dates with a UTC offset."""
    try:
        value = value.strip()
        if len(value) == 10:
            return datetime.strptime(value, '%Y-%m-%d').strftime('%Y-%m-%d 12:00:00')
        if len(value) < 16 or value[10] not in (' ', 'T'):
            raise ValueError
        parsed = datetime.fromisoformat(value)
        return parsed.replace(tzinfo=None).isoformat(sep=' ')
    except (ValueError, AttributeError, TypeError):
        raise ValueError('Choose a valid game date and time.') from None


def edited_game_time(form, original):
    """The editor shows minutes. Preserve the exact timestamp for score-only edits."""
    if 'game_date' not in form and 'game_time' not in form:
        return original
    day = form.get('game_date', '').strip()
    time = form.get('game_time', '').strip()
    try:
        selected = datetime.strptime(f'{day} {time}', '%Y-%m-%d %H:%M')
    except ValueError:
        return None
    if day == original[:10] and time == (original[11:16] or '12:00'):
        return original
    return selected.strftime('%Y-%m-%d %H:%M:%S')
