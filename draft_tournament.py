"""Two rotating doubles pools, partner draft and placement games.

The eight slots are court positions. No pre-tournament rankings are stored.
Only the linked doubles rows contain scores.
"""
from collections import Counter
from datetime import date
import random
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from doubles_division import DIVISIONS, default_division
from game_locations import game_location
from player_identity import player_name_identity_key, is_unknown_player


BEACH_LINEUP = ['Brett Hornung', 'Dom Arcona', 'Joey Cash', 'Lee Manalang',
                'Brad Bozeman', 'John Arcona', 'Kyle Thomson', 'Troy Nowak']
# Within each group of four, every pair partners exactly once.
ROTATION = (
    ((0, 3, 1, 2), (4, 6, 5, 7)),
    ((0, 2, 1, 3), (4, 5, 6, 7)),
    ((0, 1, 2, 3), (4, 7, 5, 6)),
)


def _text(value, limit, label, required=False):
    if (not isinstance(value, str) or len(value.strip()) > limit
            or (required and not value.strip()) or any(ord(c) < 32 for c in value.strip())):
        raise ValueError(f'Enter {label} using up to {limit} characters.')
    return value.strip()


def _number(value, digits, label):
    if not re.fullmatch(r'[0-9]{1,' + str(digits) + '}', str(value)):
        raise ValueError(f'Enter {label} as a whole number from 0 to {10**digits - 1}.')
    return int(value)


def new_event(body, owner, existing_names):
    name = _text(body.get('name'), 80, 'a tournament name', True)
    location = game_location(_text(body.get('location', ''), 200, 'a location'), historical=False)
    day = body.get('day')
    try:
        if date.fromisoformat(day).isoformat() != day:
            raise ValueError
        timezone = ZoneInfo(body.get('timezone') or 'America/Los_Angeles').key
    except (TypeError, ValueError, ZoneInfoNotFoundError):
        raise ValueError('Choose a valid date and time zone.') from None
    buy_in = _number(body.get('buy_in', 20), 4, 'the buy-in')
    division = body.get('division', default_division(owner))
    if not isinstance(division, str) or division not in DIVISIONS:
        raise ValueError('Choose a doubles division.')
    names = body.get('players')
    if not isinstance(names, list) or len(names) != 8:
        raise ValueError('Choose eight players.')
    names = [_text(n, 80, 'each player’s name', True) for n in names]
    keys = [player_name_identity_key(n) for n in names]
    if len(set(keys)) != 8 or any(is_unknown_player(n) for n in names):
        raise ValueError('Choose eight different players.')
    known = {player_name_identity_key(n): n.strip() for n in existing_names if n}
    players = [known.get(key, name) for key, name in zip(keys, names)]
    rng = random.SystemRandom()
    if body.get('balanced') in (True, 'on'):
        # Each pool totals 18. Shuffle positions so the published schedule
        # cannot be read back as a seed list.
        nets = [[players[i] for i in group] for group in ((1, 2, 4, 7), (0, 3, 5, 6))]
        for group in nets:
            rng.shuffle(group)
        players = nets[0] + nets[1]
    draw = players.copy()
    rng.shuffle(draw)
    return dict(name=name, day=day, timezone=timezone, location=location, division=division,
                buy_in=buy_in, players=players, draw=draw, picks=[])


def validate_score(a, b):
    a, b = _number(a, 2, 'each score'), _number(b, 2, 'each score')
    if max(a, b) < 21 or a == b:
        raise ValueError('One side must reach at least 21 and finish ahead.')
    return a, b


def match_entry(card, body):
    """Map the Add Game fields to an unplayed match, in either team order."""
    def pair(names):
        return {player_name_identity_key(name) for name in names}

    names = [_text(body.get(field), 80, 'a player name', True)
             for field in ('winner1', 'winner2', 'loser1', 'loser2')]
    if len(pair(names)) != 4:
        raise ValueError('Choose four different players.')
    winners, losers = pair(names[:2]), pair(names[2:])
    win, loss = validate_score(body.get('winner_score'), body.get('loser_score'))
    if win <= loss:
        raise ValueError('The winning score must be higher.')
    pool = body.get('pool', '')
    if pool not in ('', 'A', 'B') or (pool and card['ready']):
        raise ValueError('Check the selected pool.')
    played = False
    for game in card['games']:
        if pool and game['title'] != 'Pool ' + pool:
            continue
        left, right = pair(game['left']), pair(game['right'])
        if (winners, losers) not in ((left, right), (right, left)):
            continue
        if game['game_id']:
            played = True
            continue
        a, b = (win, loss) if winners == left else (loss, win)
        return dict(key=game['key'], a=a, b=b, comment=body.get('comments', ''))
    if played:
        raise ValueError('That game was already entered. Use Edit score on the scorecard to correct it.')
    raise ValueError('These teams do not match an open game. Check the pool and partners on the scorecard.')


def _standings(names, games, draw):
    rows = {name: dict(name=name, wins=0, losses=0, plus=0, against=0, diff=0)
            for name in names}
    for game in games:
        if not game['game_id']:
            continue
        for team, points, against in ((game['left'], game['a'], game['b']),
                                     (game['right'], game['b'], game['a'])):
            for name in team:
                row = rows[name]
                row['wins' if points > against else 'losses'] += 1
                row['plus'] += points
                row['against'] += against
                row['diff'] += points - against
    # Use lots only for the draft, not to break ties in final player totals.
    return sorted(rows.values(), key=lambda r: (-r['wins'], -r['diff'],
                  draw.index(r['name']) if draw else r['name'].casefold()))


def _match(key, rnd, net, title, left, right, saved):
    if rnd <= 3:
        label = f'{title} · Round {rnd}'
    elif rnd == 4:
        label = f'Semis · {title}'
    else:
        label = 'Finals' if key == 'title' else title
    game = dict(key=key, round=rnd, net=net, title=title, left=left, right=right,
                heading=f'{label} · Net {net}', a=None, b=None, game_id=None,
                comment='', winner=None, loser=None)
    if key in saved:
        row = saved[key]
        winners = {row['winner1'], row['winner2']}
        losers = {row['loser1'], row['loser2']}
        win, loss = row['winner_score'], row['loser_score']
        if (winners, losers) == (set(left), set(right)):
            game.update(a=win, b=loss, winner=left, loser=right)
        elif (winners, losers) == (set(right), set(left)):
            game.update(a=loss, b=win, winner=right, loser=left)
        else:
            raise ValueError('A linked game has different partners. Check the player names in Games.')
        game.update(game_id=row['id'], comment=row['comments'] or '')
    return game


def scorecard(event, saved):
    players, draw = event['players'], event['draw']
    games = []
    for rnd, pairs in enumerate(ROTATION, 1):
        for net, indices in enumerate(pairs, 1):
            names = [players[i] for i in indices]
            pool = 'B' if net == 1 else 'A'
            games.append(_match(f'{pool}{rnd}', rnd, net, f'Pool {pool}', names[:2], names[2:], saved))

    ready = all(g['game_id'] for g in games)
    order = _standings(players, games, draw if ready else None)
    counts = Counter((r['wins'], r['diff']) for r in order)
    for row in order:
        row.update(pool='B' if row['name'] in players[:4] else 'A',
                   drawn=ready and counts[row['wins'], row['diff']] > 1)
    pools = [dict(name=letter, net=net, stats=[r for r in order if r['pool'] == letter])
             for net, letter in enumerate(('B', 'A'), 1)]
    draft, teams = [], []
    locked = 'semi1' in saved or 'semi2' in saved
    if ready:
        available = event.get('draft_order', [r['name'] for r in order]).copy()
        for i in range(4):
            captain = available.pop(0)
            partner = available[0] if i == 3 else None
            if i < len(event['picks']):
                partner = event['picks'][i]
            draft.append(dict(number=i+1, captain=captain, partner=partner,
                              choices=available.copy() if i < 3 and not locked else []))
            if not partner:
                break
            teams.append([captain, partner])
            available.remove(partner)

    def playoff(rnd, pairs):
        # Keep the same anchor player on net 1. Match keys and bracket
        # order stay fixed even when the physical courts are swapped.
        result = []
        for key, title, left, right in pairs:
            net = 1 if players[2] in left + right else 2
            result.append(_match(key, rnd, net, title, left, right, saved))
        games.extend(sorted(result, key=lambda g: g['net']))
        return result

    places, champions = [], []
    if len(teams) == 4:
        semis = playoff(4, [('semi1', 'Teams 1 vs 4', teams[0], teams[3]),
                            ('semi2', 'Teams 2 vs 3', teams[1], teams[2])])
        if all(g['winner'] for g in semis):
            final, third = playoff(5, [('title', 'Championship', *(g['winner'] for g in semis)),
                                       ('third', 'Bronze Medal Match', *(g['loser'] for g in semis))])
            champions = final['winner'] or []
            for n, game in ((1, final), (3, third)):
                if game['winner']:
                    for rank, side in ((n, 'winner'), (n+1, 'loser')):
                        team = game[side]
                        places.append(dict(rank=rank, team=team, number=teams.index(team)+1))
    if len(saved) != sum(bool(g['game_id']) for g in games):
        raise ValueError('Check the earlier games before continuing the playoffs.')
    stage = ('Pool play' if not ready else 'Partner draft' if len(teams) < 4
             else 'Semis' if len(games) < 10 else 'Complete' if len(saved) == 10
             else 'Bronze Medal Match' if champions else 'Finals')
    result = {k: event[k] for k in ('id', 'name', 'day', 'location', 'buy_in', 'division', 'version')}
    result.update(players=players, stage=stage, complete=len(saved) == 10, played=len(saved), games=games,
                  pot=event['buy_in']*8, prize=event['buy_in']*4, champions=champions, places=places,
                  pools=pools, order=order, ready=ready, draft=draft, locked=locked,
                  revised=bool(event.get('draft_order') and event['draft_order'] != [r['name'] for r in order]),
                  playoffs=_standings(players, games[6:], None), overall=_standings(players, games, None))
    return result


def schedule_text(card):
    lines = [card['name'], ' · '.join(filter(None, [card['day'], card['location']])),
             '8 players · 2 nets · 5 games each · All games to 21']
    if card['pot']:
        lines.append(f"${card['buy_in']} buy-in · ${card['pot']} pot · ${card['prize']} per winner")
    for pool in card['pools']:
        names = sorted(r['name'] for r in pool['stats'])
        lines.append(f"Net {pool['net']} · Pool {pool['name']} · {', '.join(names)}")
    for game in card['games']:
        if game['round'] <= 3 and game['net'] == 1:
            lines.append(f"\nRound {game['round']}")
        score = f"  {game['a']}–{game['b']}" if game['game_id'] else ''
        label = f"Net {game['net']} · {game['title']}" if game['round'] <= 3 else game['heading']
        lines.append(f"{label} · {' & '.join(game['left'])} vs {' & '.join(game['right'])}{score}")
        if game['key'] == 'A3':
            lines.append('\nPartner draft · Wins, then point differential, then random draw')
            lines.append('Highest remaining player picks a partner from either pool. The last two pair up.')
            if card['ready']:
                for rank, row in enumerate(card['order'], 1):
                    marker = ' (draw)' if row['drawn'] else ''
                    lines.append(f"{rank}. {row['name']} · {row['pool']} · {row['wins']}–{row['losses']} · {row['diff']:+d}{marker}")
            if card['revised']:
                lines.append('Pool scores were corrected after the draft.')
            for team in card['draft']:
                if team['partner']:
                    lines.append(f"Team {team['number']} · {team['captain']} & {team['partner']}")
            lines.append('')
    if len(card['games']) < 8:
        lines.append('Semis · Team 1 vs 4 and Team 2 vs 3')
    if len(card['games']) < 10:
        lines.append('Finals · Winners of the semis')
        lines.append('Bronze Medal Match · Losers of the semis')
    for place in card['places']:
        lines.append(f"{place['rank']}. {' & '.join(place['team'])}")
    return '\n'.join(lines)
