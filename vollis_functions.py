from request_cache import request_cached
from stats_location_filter import active_location_filter, filter_stats_connection
from create_vollis_database import *
from datetime import datetime, date
from time_display import stats_today

def get_vollis_dashboard_data(year):
    """Get dashboard data for vollis games"""
    games = vollis_year_games(year)
    players = all_vollis_players(games)
    
    # Calculate stats for each player
    player_stats = []
    for player in players:
        wins, losses = 0, 0
        for game in games:
            if player == game[2]:  # winner
                wins += 1
            elif player == game[4]:  # loser
                losses += 1
        
        if wins + losses > 0:
            win_percentage = wins / (wins + losses)
            player_stats.append([player, wins, losses, win_percentage, wins - losses])
    
    # Sort by win percentage
    player_stats.sort(key=lambda x: x[3], reverse=True)
    
    # Get top players by win percentage and games played
    top_win_percentage = player_stats[:20]
    top_games_played = sorted(player_stats, key=lambda x: x[1] + x[2], reverse=True)[:20]
    
    # Get recent games
    recent_games = games[-10:] if games else []
    
    return {
        'top_win_percentage': top_win_percentage,
        'top_games_played': top_games_played,
        'recent_games': recent_games,
        'total_players': len(players),
        'total_games': len(games)
    }

def vollis_stats_per_year(year, minimum_games):
    counts = {}
    for game in vollis_year_games(year):
        winner, loser = game[2], game[4]
        counts.setdefault(winner, [0, 0])[0] += 1
        if loser != winner:
            counts.setdefault(loser, [0, 0])[1] += 1
    stats = [[player, wins, losses, wins / (wins + losses)]
             for player, (wins, losses) in counts.items()
             if wins + losses >= minimum_games]
    stats.sort(key=lambda row: row[3], reverse=True)
    return stats


def all_vollis_players(games):
    return list(dict.fromkeys(player for game in games for player in (game[2], game[4])))


@request_cached
def vollis_year_games(year):
    cur = set_cur()
    if year == 'All years':
        cur.execute("SELECT * FROM vollis_games")
    else:
        cur.execute("SELECT * FROM vollis_games WHERE strftime('%Y',game_date)=?", (year,))
    try:
        row = cur.fetchall()
    finally:
        cur.connection.close()
    row.sort(reverse=True)
    row = convert_vollis_ampm(row)
    return row

def set_cur():
    database = '/home/Idynkydnk/stats/stats.db'
    conn = create_connection(database)
    if conn is None:
        database = r'stats.db'
        conn = create_connection(database)
    filter_stats_connection(conn, 'vollis_games')
    cur = conn.cursor()
    return cur  

def add_vollis_stats(game, entered_by=None):
    tz = game[6] if len(game) > 6 else None
    location = game[7] if len(game) > 7 else ''
    new_vollis_game(game[0], game[1], game[3], game[2], game[4], game[5], tz, location, entered_by)

def enter_data_into_database(games_data):
    for x in games_data:
        new_vollis_game(x[4], x[2], 0, x[3], 0, x[4])

def new_vollis_game(game_date, winner, winner_score, loser, loser_score, updated_at, entered_timezone=None, location='', entered_by=None):
    database = '/home/Idynkydnk/stats/stats.db'
    conn = create_connection(database)
    if conn is None:
        database = r'stats.db'
        conn = create_connection(database)
    with conn:
        game = (
            game_date, winner, winner_score, loser, loser_score, updated_at,
            entered_timezone, (location or '').strip(), entered_by,
        )
        create_vollis_game(conn, game)

def find_vollis_game(game_id, named=False):
    cur = set_cur()
    if named:
        from sqlite3 import Row
        cur.row_factory = Row
    cur.execute("SELECT * FROM vollis_games WHERE id=?", (game_id,))
    row = cur.fetchall()
    return row

def edit_vollis_game(game_id, game_date, winner, winner_score, loser, loser_score, updated_at, game_id2, location=None):
    database = '/home/Idynkydnk/stats/stats.db'
    conn = create_connection(database)
    if conn is None:
        database = r'stats.db'
        conn = create_connection(database)
    with conn: 
        game = (game_id, game_date, winner, winner_score, loser, loser_score, updated_at, game_id2);
        database_update_vollis_game(conn, game, location=location)

def remove_vollis_game(game_id):
    database = '/home/Idynkydnk/stats/stats.db'
    conn = create_connection(database)
    if conn is None:
        database = r'stats.db'
        conn = create_connection(database)
    with conn: 
        database_delete_vollis_game(conn, game_id)

@request_cached
def all_vollis_years():
    cur = set_cur()
    try:
        cur.execute("SELECT DISTINCT strftime('%Y', game_date) FROM main.vollis_games ORDER BY game_date DESC")
        return [row[0] for row in cur.fetchall()] + ['All years']
    finally:
        cur.connection.close()


def all_years_vollis_player(name):
    years = []
    games = all_vollis_games_by_player(name)
    for game in games:
        if game[1][0:4] not in years:
            years.append(game[1][0:4])
    if len(years) > 1:
        years.append('All years')
    return years

def all_vollis_games_by_player(name):
    cur = set_cur()
    name = (name or '').strip()
    cur.execute("SELECT * FROM vollis_games WHERE (TRIM(winner)=? OR TRIM(loser)=?)", (name, name))
    row = cur.fetchall()
    return row

def all_vollis_games():
    cur = set_cur()
    cur.execute("SELECT * FROM vollis_games")
    row = cur.fetchall()
    return row

def games_from_vollis_player_by_year(year, name):
    cur = set_cur()
    name = (name or '').strip()
    if year == 'All years':
        cur.execute("SELECT * FROM vollis_games WHERE TRIM(winner)=? OR TRIM(loser)=?", (name, name))
    else:
        cur.execute("SELECT * FROM vollis_games WHERE strftime('%Y',game_date)=? AND (TRIM(winner)=? OR TRIM(loser)=?)", (year, name, name))
    row = cur.fetchall()
    return row

def all_vollis_opponents(player, games):
    players = []
    for game in games:
        if game[2] not in players:
            players.append(game[2])
        if game[4] not in players:
            players.append(game[4])
    players.remove(player)
    return players


def vollis_opponent_stats_by_year(name, games, min_games=None):
    opponents = all_vollis_opponents(name, games)
    stats = []
    for opponent in opponents:
        wins, losses = 0, 0
        for game in games:
            if game[2] == opponent:
                losses += 1
            if game[4] == opponent:
                wins += 1
        win_percent = wins / (wins + losses)
        total_games = wins + losses
        stats.append({'opponent':opponent, 'wins':wins, 'losses':losses, 'win_percentage':win_percent, 'total_games':total_games})
    from stat_functions import player_matchup_min_games, sort_by_winpct_with_minimum
    if min_games is None:
        min_games = player_matchup_min_games(len(games))
    return sort_by_winpct_with_minimum(stats, min_games)

def total_vollis_stats(name, games):
    stats = []
    wins, losses = 0, 0
    for game in games:
        if game[2] == name:
            wins += 1
        if game[4] == name:
            losses += 1
    win_percent = wins / (wins + losses)
    total_games = wins + losses
    stats.append([name, wins, losses, win_percent, total_games])
    return stats


def todays_vollis_stats():
    games = todays_vollis_games()
    players = all_vollis_players(games)
    stats = []
    for player in players:
        wins, losses, differential = 0, 0, 0
        for game in games:
            if player == game[2]:
                wins += 1
                differential += (game[3] - game[5])
            elif player == game[4]:
                losses += 1
                differential -= (game[3] - game[5])
        win_percentage = wins / (wins + losses)
        stats.append([player, wins, losses, win_percentage, differential])
    stats.sort(key=lambda x: (x[3], x[4]), reverse=True)
    return stats

def all_vollis_players(games):
    players = []
    for game in games:
        if game[2] not in players:
            players.append(game[2])
        if game[4] not in players:
            players.append(game[4])
    return players

def todays_vollis_games():
    cur = set_cur()
    try:
        cur.execute("SELECT * FROM vollis_games WHERE date(game_date) = ? ORDER BY game_date DESC, id DESC",
                    (stats_today().isoformat(),))
        games = cur.fetchall()
    finally:
        cur.connection.close()
    return convert_vollis_ampm(games)

def recent_vollis_games(limit=10):
    """Get the most recent vollis games across all dates"""
    cur = set_cur()
    cur.execute("SELECT * FROM vollis_games ORDER BY game_date DESC LIMIT ?", (limit,))
    games = cur.fetchall()
    row = convert_vollis_ampm(games)
    return row


def search_vollis_games(q, limit=50, offset=0):
    """Search all vollis games by player name or date."""
    from stat_functions import _search_query_tokens, _multi_token_search_clause

    cur = set_cur()
    tokens = _search_query_tokens(q)
    if not tokens:
        return recent_vollis_games(limit)
    clause, params = _multi_token_search_clause(tokens, ['winner', 'loser'])
    cur.execute(
        f"""SELECT * FROM vollis_games
           WHERE {clause}
           ORDER BY game_date DESC LIMIT ? OFFSET ?""",
        params + [limit, offset],
    )
    return convert_vollis_ampm(cur.fetchall())

def vollis_winning_scores():
    scores = [21,15,11]
    return scores

def convert_vollis_ampm(games):
    from datetime import datetime
    from time_display import format_game_time
    converted_games = []
    for game in games:
        tz = game[7] if len(game) > 7 else None
        game_date = format_game_time(game[1], tz)
        if len(game[6]) > 19:
            updated_datetime = datetime.strptime(game[6], "%Y-%m-%d %H:%M:%S.%f")
            updated_date = updated_datetime.strftime("%m/%d/%y %I:%M %p")
        else:
            updated_datetime = datetime.strptime(game[6], "%Y-%m-%d %H:%M:%S")
            updated_date = updated_datetime.strftime("%m/%d/%y")
        converted_games.append([game[0], game_date, game[2], game[3], game[4], game[5], updated_date])
    return converted_games

def vollis_losing_scores():
    scores = [19,9,13]
    return scores





