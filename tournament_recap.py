"""Tournament facts for the recap writer, public results and picture remakes."""
from contextlib import closing

from flask import has_request_context, session

from private_accounts import connect_data
from tournament_store import recap_card


class TournamentStats(list):
    """Keep individual ratings intact while awarding the title to the final winners."""

    def __init__(self, rows, card):
        super().__init__(rows)
        self.champions = card['champions']


def selected_tournament(games, conn=None):
    if len(games) != 10 or not has_request_context() or not session.get('username'):
        return None
    ids = [game[0] for game in games]
    if conn is not None:
        return recap_card(conn, session['username'], ids)
    from admin_functions import stats_db_path
    with closing(connect_data(stats_db_path())) as db:
        return recap_card(db, session['username'], ids)


def tournament_facts(card):
    lines = [f"{card['name']} · 8 players · 5 rounds · 2 nets · Games to 21"]
    if card['pot']:
        lines.append(f"${card['buy_in']} each · ${card['pot']} pot · ${card['prize']} per champion")
    for pool in card['pools']:
        lines.append(f"Pool {pool['name']} · Net {pool['net']}")
        for r in pool['stats']:
            lines.append(f"{r['name']} · {r['wins']}–{r['losses']} · {r['diff']:+d}")
    lines.append('Pool standings by wins, then point differential, then random draw')
    for i, row in enumerate(card['order'], 1):
        lines.append(f"{i}. {row['name']}" + (' (draw)' if row['drawn'] else ''))
    if card['revised']:
        lines.append('Standings corrected after the draft. Partners stayed as drafted.')
    lines.append('Partner draft · Highest remaining player picks from either pool')
    for t in card['draft']:
        verb = 'picked' if t['number'] < 4 else 'paired automatically with'
        lines.append(f"Team {t['number']} · {t['captain']} {verb} {t['partner']}")
    for g in card['games']:
        title = ('Semifinal · ' if g['round'] == 4 else '') + g['title']
        lines.append(f"Round {g['round']} · Net {g['net']} · {title} · "
                     f"{' & '.join(g['winner'])} beat {' & '.join(g['loser'])} "
                     f"{max(g['a'], g['b'])}–{min(g['a'], g['b'])}")
    for label, place in zip(('Champions', 'Runners-up', 'Third', 'Fourth'), card['places']):
        lines.append(f"{label} · Team {place['number']} · {' & '.join(place['team'])}")
    return '\n'.join(lines)
