"""Location choices come from the current results, before location and pagination."""
from contextlib import closing
import sqlite3

from flask import abort, request

from doubles_division import STATS_ENDPOINTS as DOUBLES_ENDPOINTS, entry_division
from game_browse_page import browse_search
from game_locations import location_tree
from other_game_categories import canonical_other_category
from private_accounts import connect_data
from request_cache import request_cached
from stats_date_filter import validate_date_range


def picker_options(path, display_year=None):
    """Translate the current web page or the app's explicit selection to the same query."""
    endpoint = request.endpoint
    args = request.args
    route = request.view_args or {}
    mobile = endpoint == 'api_years'
    if mobile:
        section = args.get('location_section')
        if section not in {'doubles', 'other', 'vollis', 'volleyball'}:
            abort(400, 'Unknown stats section')
        year = args.get('year', 'All years')
        game = args.get('game_name', '')
        player = args.get('player', '')
    else:
        if endpoint in DOUBLES_ENDPOINTS:
            section = 'doubles'
        elif endpoint.startswith('vollis_'):
            section = 'vollis'
        elif endpoint.startswith('volleyball_'):
            section = 'volleyball'
        else:
            section = 'other'
        year = display_year or route.get('year', 'All years')
        game = route.get('game_name', '')
        player = route.get('name') or route.get('player_name', '')
    if section == 'vollis':
        game = args.get('format', game)
    category = args.get('category', '') if endpoint == 'other_stats' or (mobile and section == 'other') else ''
    if category:
        player = args.get('player', '')
    try:
        days = validate_date_range(args.get('start_date', ''), args.get('end_date', ''))
    except ValueError as error:
        abort(400, str(error))
    return _options(path, section, year, days, entry_division() if section == 'doubles' else '',
                    game, player.strip(), canonical_other_category(category.strip()).casefold(),
                    args.get('q', '') if mobile or endpoint == 'games' else '', mobile)


@request_cached
def _options(path, section, year, days, division, game, player, category, query, mobile):
    # Use the same authorized database as the standings, but a fresh connection:
    # the stats connection's temporary views may already hide alternative venues.
    tables = {
        'doubles': ('games',),
        'vollis': ('vollis_games', 'other_games'),
        'other': ('other_games',),
        'volleyball': ('other_games',),
    }[section]
    if category == 'volleyball':
        tables = ('games', 'vollis_games', 'other_games')
    locations = set()
    with closing(connect_data(path)) as conn:
        conn.row_factory = sqlite3.Row
        for table in tables:
            columns = {c[1] for c in conn.execute(f'PRAGMA table_info({table})')}
            if 'location' not in columns:
                continue
            where, params = [], []
            if days:
                where.append('substr(game_date,1,10) BETWEEN ? AND ?')
                params.extend(days)
            elif year and year != 'All years':
                where.append('substr(game_date,1,4)=?')
                params.append(str(year))
            if division:
                if 'division' in columns:
                    where.append("COALESCE(division, 'open')=?")
                    params.append(division)
                elif division != 'open':
                    continue
            if table == 'other_games':
                if game and section == 'other':
                    where.append('game_name=?')
                    params.append(game)
                if category or section in {'volleyball', 'vollis'}:
                    conn.create_function('stats_category', 1,
                        lambda name: canonical_other_category((name or '').strip()).casefold())
                    where.append('stats_category(game_type)=?')
                    params.append(category or 'volleyball')
            if player:
                players = [side + suffix for side in ('winner', 'loser')
                           for suffix in ['', *map(str, range(1, 16))] if side + suffix in columns]
                if not players:
                    continue
                where.append('? IN (' + ','.join(f'TRIM({col})' for col in players) + ')')
                params.append(player)
            if query and section != 'vollis':
                if mobile:
                    clauses, values = browse_search(conn, columns, query)
                    where.extend(clauses)
                    params.extend(values)
                else:
                    from stat_functions import _multi_token_search_clause, _search_query_tokens
                    clause, values = _multi_token_search_clause(_search_query_tokens(query),
                                                               ['winner1', 'winner2', 'loser1', 'loser2'])
                    if clause:
                        where.append(clause)
                        params.extend(values)
            suffix = ' WHERE ' + ' AND '.join(where) if where else ''
            if section == 'vollis':
                rows = conn.execute(f'SELECT * FROM {table}' + suffix, params)
                locations.update(_singles_locations(rows, table, game, query))
            else:
                rows = conn.execute(f'SELECT DISTINCT location FROM {table}' + suffix, params)
                locations.update((row[0] or '').strip() for row in rows)
    return dict(location_tree=location_tree(locations), has_missing_location='' in locations)


def _singles_locations(rows, table, game, query):
    from one_on_one import normalize_other
    for row in rows:
        if table == 'other_games':
            match = normalize_other(row)
            if not match:
                continue
        else:
            match = dict(row, game_name='Vollis')
            winner, loser = ((match.get(key) or '').strip() for key in ('winner', 'loser'))
            if not winner or not loser or winner == loser:
                continue
        if game and match['game_name'].casefold() != game.casefold():
            continue
        if query:
            text = ' '.join(str(match[k] or '') for k in ('game_date', 'game_name', 'winner', 'loser')).casefold()
            if not all(token in text for token in query.casefold().split()):
                continue
        yield (match.get('location') or '').strip()
