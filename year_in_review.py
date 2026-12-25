"""The 2026 edition. Card numbers stay stable even on a smaller shared view."""
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import date, timedelta
from itertools import accumulate, groupby, product
import calendar
import sqlite3

from game_locations import CATALOG, game_location
from player_identity import is_unknown_player, player_name_identity_key
from private_accounts import connect_data


def featured(today):
    return date(2026, 12, 25) <= today <= date(2027, 1, 10)


@dataclass(frozen=True)
class Game:
    day: date
    kind: str
    title: str
    category: str
    winners: tuple
    losers: tuple
    high: int
    low: int
    location: str
    tied: bool

    @property
    def players(self):
        return self.winners + self.losers

    @property
    def scored(self):
        return (not self.tied and isinstance(self.high, int)
                and isinstance(self.low, int) and self.high > self.low >= 0)

    @property
    def margin(self):
        return self.high - self.low

    @property
    def score(self):
        return f'{self.high}–{self.low}'


def read_games(path):
    """Read the authorized snapshot once, using saved local dates and game order."""
    games, names, titles = [], {}, {}

    def side(row, prefix, count):
        team = []
        for i in range(count):
            name = (row.get(prefix + str(i + 1) if count > 1 else prefix) or '').strip()
            if name and not is_unknown_player(name):
                team.append(names.setdefault(player_name_identity_key(name), name))
        return tuple(sorted(set(team)))

    with closing(connect_data(path)) as db:
        db.row_factory = sqlite3.Row
        db.execute('BEGIN')
        for table, slots, label in [('games', 2, 'Doubles'), ('vollis_games', 1, 'Vollis'),
                                    ('other_games', 15, '')]:
            rows = db.execute(f"""SELECT * FROM {table}
                WHERE game_date >= '2026-01-01' AND game_date < '2027-01-01'
                ORDER BY game_date, id""")
            for raw in rows:
                row = dict(raw)
                stamp = row['game_date']
                try:
                    day = date.fromisoformat(stamp[:10])
                except ValueError:
                    continue
                category = 'Volleyball' if label else (row.get('game_type') or 'Other').strip()
                title = label or (row.get('game_name') or 'Other').strip()
                title = titles.setdefault((table, category.casefold(), title.casefold()), title)
                game = Game(day, table, title, category, side(row, 'winner', slots),
                            side(row, 'loser', slots), row.get('winner_score'), row.get('loser_score'),
                            game_location(row.get('location')), bool(row.get('is_tie')))
                games.append((stamp, row['id'], game))
    return [item[2] for item in sorted(games, key=lambda item: item[:2])]


def _date(day):
    return f'{day:%b} {day.day}'


def _team(names):
    return ' & '.join(names) or 'An unnamed team'


def _count(n, unit='game'):
    return f'{n:,} {unit}' + ('' if n == 1 else 's')


def _record(results):
    return f'{sum(results)}–{len(results) - sum(results)}'


def _list(items):
    if len(items) < 3:
        return ' and '.join(items)
    return ', '.join(items[:-1]) + ', and ' + items[-1]


def _by_day(games):
    days = defaultdict(list)
    for game in games:
        days[game.day].append(game)
    return days


def _rates(results, minimum):
    return sorted(((key, sum(values) / len(values)) for key, values in results.items()
                   if len(values) >= minimum), key=lambda item: (-item[1], -len(results[item[0]])))


def _chart(pairs, percent=False):
    """Use the full scale for rates and the highest count for frequencies."""
    top = 100 if percent else max((value for _, value in pairs), default=0)
    return [dict(label=key, value=value, width=round(100 * value / top) if top else 0)
            for key, value in pairs]


def _calendar(games, add):
    days = _by_day(games)
    months = Counter(g.day.month for g in games)
    month, n = months.most_common(1)[0]
    active = sum(d.month == month for d in days)
    add(1, 'Peak month', calendar.month_name[month],
        f'{_count(n)} across {_count(active, "day")} made up {n / len(games):.0%} of the year’s games.',
        _chart([(calendar.month_abbr[m], months[m]) for m in range(1, 13)]))
    day = max(days, key=lambda d: len(days[d]))
    top = Counter(g.title for g in days[day]).most_common(1)[0]
    add(2, 'Busiest day', _count(len(days[day])),
        f'{day:%A}, {_date(day)} led the calendar. {top[0]} accounted for {top[1]} of them.')
    weekday, n = Counter(g.day.strftime('%A') for g in games).most_common(1)[0]
    add(3, 'Favorite day of the week', weekday,
        f'{_count(n)} fell on a {weekday}, the most of any day of the week.')
    runs = [list(group) for _, group in groupby(enumerate(days), lambda x: x[1].toordinal() - x[0])]
    streak = max(runs, key=len)
    if len(streak) > 1:
        add(4, 'Without a day off', _count(len(streak), 'day'),
            f'Every day from {_date(streak[0][1])} to {_date(streak[-1][1])} had a game. '
            f'That stretch packed in {_count(sum(len(days[d]) for _, d in streak))}.')
    starts = {min(day, date(2026, 12, 25)) for day in days}
    week, start = max((sum(len(days.get(d + timedelta(days=i), ())) for i in range(7)), d)
                      for d in starts)
    if len(days) > 1:
        add(5, 'Biggest seven days', _count(week),
            f'The busiest rolling week ran from {_date(start)} to {_date(start + timedelta(days=6))}.')
    players = {d: {name for g in group for name in g.players} for d, group in days.items()}
    day = max(players, key=lambda d: len(players[d]))
    if players[day]:
        add(7, 'Biggest turnout', _count(len(players[day]), 'player'),
            f'{_date(day)} brought together the most different players across {_count(len(days[day]))}.')
    variety = {d: list(dict.fromkeys(g.title for g in group)) for d, group in days.items()}
    day = max(variety, key=lambda d: len(variety[d]))
    if len(variety[day]) > 1:
        add(8, 'Most variety in a day', _count(len(variety[day]), 'format'),
            f'The lineup on {_date(day)} included {_list(variety[day][:3])}.')
    halfway = (len(games) + 1) // 2
    game = games[halfway - 1]
    add(10, 'Halfway through the games', _date(game.day),
        f'Game #{halfway:,} was {game.title}. That’s when the tally reached half the year’s total.')


def _scores(games, add):
    scored = [g for g in games if g.scored]
    if not scored:
        return
    scores = Counter(g.score for g in scored)
    score, n = scores.most_common(1)[0]
    add(11, 'The signature score', score,
        f'The most common final appeared {n:,} times, or {n / len(scored):.1%} of scored doubles games.',
        _chart(scores.most_common(4)))
    game = max(scored, key=lambda g: g.high + g.low)
    add(12, 'Most points in one game', game.score,
        f'{_team(game.winners)} beat {_team(game.losers)} on {_date(game.day)}. '
        f'They combined for {game.high + game.low} points.')
    total = sum(g.high + g.low for g in scored)
    add(13, 'Every point counts', f'{total:,}',
        f'That’s the combined point total for both sides, averaging {total / len(scored):.1f} per scored game.')
    close = [g for g in scored if g.margin <= 2]
    add(14, 'Down to the wire', f'{len(close) / len(scored):.1%}',
        f'{len(close):,} of {len(scored):,} scored games finished within two points.')
    extra = [g for g in scored if g.low >= 20]
    if extra:
        add(15, 'At least 20 apiece', _count(len(extra)),
            f'Both sides reached 20. Together they scored {sum(g.high + g.low - 40 for g in extra):,} points beyond 20–20.')
    game = max(scored, key=lambda g: g.margin)
    add(16, 'Widest gap', f'+{game.margin}',
        f'{_team(game.winners)} recorded the biggest winning margin on {_date(game.day)}, finishing {game.score}.')
    if close:
        day, n = Counter(g.day for g in close).most_common(1)[0]
        add(17, 'A day of nail-biters', _count(n),
            f'On {_date(day)}, {n} of {sum(g.day == day for g in scored)} scored games came down to two points or fewer.')
    days = _by_day(scored)
    day = max(days, key=lambda d: len({g.score for g in days[d]}))
    distinct = len({g.score for g in days[day]})
    if distinct > 1:
        add(18, 'Scoreboard sampler', _count(distinct, 'score'),
            f'{_date(day)} had the most different final scores across {_count(len(days[day]))}.')
    once = [g for g in scored if scores[g.score] == 1]
    if once:
        rare = _list([g.score for g in once[:3]])
        add(19, 'One of a kind', _count(len(once), 'score'),
            f'These finals appeared just once all year, including {rare}.')


def _locations(games, add):
    locations = Counter(g.location for g in games if g.location)
    if locations:
        place, n = locations.most_common(1)[0]
        add(6, 'Home court', _count(n),
            f'{place.removesuffix(", USA")} hosted {n / sum(locations.values()):.0%} of games with a saved location, the largest share.')

    states = defaultdict(set)
    for g in games:
        parts = g.location.split(', ')
        if len(parts) >= 2 and parts[-1] == 'USA' and parts[-2] in CATALOG['states'].values():
            states[parts[-2]].update(g.players)
    if len(states) >= 2:
        a, b = sorted(states, key=lambda state: -len(states[state]))[:2]
        both = states[a] & states[b]
        detail = f'{a} had {len(states[a])} players and {b} had {len(states[b])}. '
        if 0 < len(both) <= 6:
            detail += f'{_list(sorted(both))} played in both.'
        else:
            detail += f'{_count(len(both), "player")} appeared in both states.'
        add(9, 'Playing in both states', _count(len(both), 'player'), detail)

    venues = defaultdict(list)
    for g in games:
        if g.kind == 'games' and g.scored and g.location:
            venues[g.location].append(g.margin <= 2)
    rates = _rates(venues, 30)
    if rates:
        place, rate = rates[0]
        add(20, 'Tightest games by location', f'{rate:.1%}',
            f'Of {len(venues[place])} games tagged “{place.removesuffix(", USA")}”, {sum(venues[place])} '
            'finished within two points. That led locations with 30+ scored games.')


def _players(games, add):
    records, margins, deuce = defaultdict(list), defaultdict(list), defaultdict(list)
    runs, starts = Counter(), {}
    longest = 0
    daily, halves = defaultdict(list), defaultdict(lambda: ([], []))
    for g in games:
        for name in g.players:
            won = name in g.winners
            records[name].append(won)
            if not won:
                runs[name] = 0
            else:
                if not runs[name]:
                    starts[name] = g.day
                runs[name] += 1
                if runs[name] > longest:
                    longest = runs[name]
                    leader, first, last = name, starts[name], g.day
            daily[name, g.day].append(won)
            halves[name][int(g.day.month > 6)].append(won)
            if g.scored:
                margins[name].append(g.margin if won else -g.margin)
                if g.low >= 20:
                    deuce[name].append(won)
    rates = _rates(records, 30)
    if rates:
        name, rate = rates[0]
        add(21, 'Best winning percentage', f'{rate:.1%}',
            f'{name} went {_record(records[name])} to lead players with at least 30 games.',
            _chart([(p, round(r * 100, 1)) for p, r in rates[:4]], percent=True))
    rates = _rates(margins, 30)
    if rates:
        name, margin = rates[0]
        add(22, 'Best average margin', f'{margin:+.2f}',
            f'{name} led in point differential per game, with {sum(margins[name]):+,} points across '
            f'{_count(len(margins[name]), "scored game")} (30 minimum).')
    if longest:
        span = f'from {_date(first)} to {_date(last)}' if first != last else f'on {_date(first)}'
        add(23, 'Longest winning streak', _count(longest, 'win'),
            f'{leader} won {longest} straight {span}, the longest run of the year.')
    perfect = [(len(results), day, name) for (name, day), results in daily.items() if all(results)]
    if perfect:
        n, day, name = max(perfect)
        add(24, 'Perfect day', f'{n}–0', f'{name} won every game on {_date(day)}, the most wins in an unbeaten day.')
    bounce, openers, closers = defaultdict(list), defaultdict(list), defaultdict(list)
    for (name, day), results in daily.items():
        bounce[name].extend(b for a, b in zip(results, results[1:]) if not a)
        if len(results) >= 2:
            openers[name].append(results[0])
            closers[name].append(results[-1])
    for number, title, values, minimum, detail in [
        (25, 'Bounce-back wins', bounce, 12, 'in the very next game after a same-day loss'),
        (26, 'When both teams hit 20', deuce, 5, 'when both sides scored at least 20'),
        (28, 'Fast starts', openers, 10, 'in their first game on days they played at least twice'),
        (29, 'Last word', closers, 10, 'in their last game on days they played at least twice'),
    ]:
        rates = _rates(values, minimum)
        if rates:
            name, rate = rates[0]
            add(number, title, f'{rate:.1%}',
                f'{name} went {_record(values[name])} {detail}, the best rate with {minimum}+ chances.')
    swings = [(sum(b) / len(b) - sum(a) / len(a), name) for name, (a, b) in halves.items()
              if min(len(a), len(b)) >= 12]
    if swings and max(swings)[0] > 0:
        diff, name = max(swings)
        a, b = halves[name]
        add(27, 'Second-half surge', f'{_record(a)} → {_record(b)}',
            f'{name} improved by {100 * diff:.1f} percentage points after June, the biggest jump in win rate '
            '(12+ games per half).')
    partners = defaultdict(set)
    for g in games:
        for a, b in (g.winners, g.winners[::-1]):
            partners[a, g.day].add(b)
    if partners:
        name, day = max(partners, key=lambda key: len(partners[key]))
        add(30, 'Winning with everyone', _count(len(partners[name, day]), 'partner'),
            f'{name} won with the most different teammates in one day on {_date(day)}.')
    return records


def _teams(games, records, add):
    teams, rivals = defaultdict(list), defaultdict(list)
    matchups, rotations = defaultdict(list), defaultdict(set)
    for g in games:
        teams[g.winners].append(True)
        teams[g.losers].append(False)
        pair = tuple(sorted((g.winners, g.losers)))
        matchups[pair].append(g)
        rotations[tuple(sorted(g.players)), g.day].add(pair)
        for winner, loser in product(g.winners, g.losers):
            rivals[tuple(sorted((winner, loser)))].append(winner < loser)
    rates = _rates(teams, 10)
    if rates:
        team, rate = rates[0]
        add(31, 'Best team record', f'{rate:.1%}',
            f'{_team(team)} went {_record(teams[team])}, the highest win rate among teams with 10+ games.',
            _chart([(_team(t), round(r * 100, 1)) for t, r in rates[:3]], percent=True))
    team = max(teams, key=lambda key: len(teams[key]))
    add(32, 'Most games together', _count(len(teams[team])),
        f'{_team(team)} teamed up most often and finished {_record(teams[team])}.')
    gains = []
    for team, rate in rates:
        shared = teams[team]
        apart = [(sum(records[p]) - sum(shared), len(records[p]) - len(shared)) for p in team]
        if min(n for _, n in apart) >= 20:
            baseline = sum(w / n for w, n in apart) / 2
            gains.append((rate - baseline, team, baseline))
    if gains and max(gains)[0] > 0:
        gain, team, baseline = max(gains)
        add(33, 'Better together', f'{baseline:.1%} → {baseline + gain:.1%}',
            f'{_team(team)} gained {gain * 100:.1f} percentage points over their average win rate with other partners. '
            'That led teams with 10+ games together and 20+ apart each.')
    a, b = max(rivals, key=lambda key: len(rivals[key]))
    results = rivals[a, b]
    add(34, 'Familiar faces across the net', _count(len(results)),
        f'{a} went {_record(results)} against {b}. They faced each other more than any other two players.')
    even = [(len(values), pair) for pair, values in rivals.items() if 2 * sum(values) == len(values)]
    if even:
        n, (a, b) = max(even)
        add(35, 'All square', f'{n // 2}–{n // 2}',
            f'{a} and {b} faced off the most times without either taking the series.')
    flips = [(a.margin + b.margin, a, b) for group in matchups.values()
             for a, b in zip(group, group[1:]) if a.day == b.day and a.winners == b.losers
             and a.scored and b.scored]
    if flips:
        swing, a, b = max(flips, key=lambda x: x[0])
        add(36, 'Biggest rematch swing', _count(swing, 'point'),
            f'{_team(b.winners)} lost {a.low}–{a.high}, then beat {_team(a.winners)} {b.score} '
            f'in their next meeting on {_date(b.day)}.')
    unbeaten = [(len(values), team) for team, values in teams.items() if all(values)]
    if unbeaten:
        n, team = max(unbeaten)
        add(37, 'Unbeaten partnership', f'{n}–0',
            f'{_team(team)} played the most games together without losing one.')
    completed = Counter(group for (group, day), combos in rotations.items() if len(combos) == 3)
    if completed:
        group, n = completed.most_common(1)[0]
        add(38, 'All three pairings', _count(n, 'day'),
            f'{", ".join(group[:-1])} and {group[-1]} rotated through all three team combinations on each of those days.')
    (a, b), meetings = max(matchups.items(), key=lambda item: len(item[1]))
    add(39, 'Repeat matchup', _count(len(meetings)),
        f'{_team(a)} went {_record([g.winners == a for g in meetings])} against {_team(b)} '
        'in the most frequent team matchup.')
    leaders = {name for name, _ in _rates(records, 30)[:10]}
    against = defaultdict(list)
    for g in games:
        for team, opponents in ((g.winners, g.losers), (g.losers, g.winners)):
            if leaders.intersection(opponents):
                for name in team:
                    against[name].append(team == g.winners)
    rates = _rates(against, 20)
    if len(leaders) == 10 and rates:
        name, rate = rates[0]
        add(40, 'Against the top ten', f'{rate:.1%}',
            f'{name} went {_record(against[name])} when facing at least one of the top ten by win rate '
            '(30+ games). That led players with 20+ such matchups.')


def _beyond(games, records, add):
    other = [g for g in games if g.kind != 'games']
    if not other:
        return
    titles = Counter(g.title for g in other)
    top, n = titles.most_common(1)[0]
    add(41, 'The rest of the lineup', _count(len(titles), 'format'),
        f'{top} led the way with {n} of the {_count(len(other))} outside the doubles standings.',
        _chart(titles.most_common(4)))
    formats = defaultdict(set)
    solos = defaultdict(list)
    board = defaultdict(Counter)
    cards = defaultdict(list)
    coed, no_jump = defaultdict(list), defaultdict(list)
    for g in other:
        if g.tied:
            continue
        category = g.category.casefold()
        for name in g.winners:
            formats[name].add(g.title)
            if category == 'board games':
                board[name][g.title] += 1
        if len(g.winners) == len(g.losers) == 1 and g.winners != g.losers:
            pair = tuple(sorted(g.players))
            if category == 'volleyball':
                solos[pair].append(g.winners < g.losers)
            elif category == 'card games':
                cards[g.day, g.title, pair].append(g.winners[0])
        if category == 'volleyball' and g.title.casefold() == 'coed' and len(set(g.players)) == 4:
            if len(g.winners) == len(g.losers) == 2:
                coed[g.winners].append(True)
                coed[g.losers].append(False)
        if category == 'volleyball' and g.title.casefold() == 'no jump':
            for name in g.players:
                no_jump[name].append(name in g.winners)
    if formats:
        name = max(formats, key=lambda p: len(formats[p]))
        add(42, 'Most ways to win', _count(len(formats[name]), 'format'),
            f'{name} won in more kinds of games outside doubles than anyone else.')
    if solos:
        (a, b), results = max(solos.items(), key=lambda item: len(item[1]))
        add(43, 'One-on-one rivalry', _count(len(results)),
            f'{a} went {_record(results)} against {b} in the most frequent one-on-one volleyball matchup across all formats.')
    if board:
        name = max(board, key=lambda p: sum(board[p].values()))
        wins = board[name]
        breakdown = _list([f'{count} in {key}' for key, count in wins.most_common()])
        add(44, 'Board game leader', _count(sum(wins.values()), 'win'),
            f'{name} led the category with {breakdown}.')
    comebacks = []
    for (day, title, pair), results in cards.items():
        for name in pair:
            record = [p == name for p in results]
            leads = list(accumulate(1 if won else -1 for won in record))
            if leads[-1] > 0 and min(leads) < 0:
                comebacks.append((-min(leads), day, title, name, pair, record))
    if comebacks:
        gap, day, title, name, pair, record = max(comebacks, key=lambda item: item[0])
        opponent = next(p for p in pair if p != name)
        add(45, 'Card table comeback', _record(record),
            f'{name} trailed {opponent} by {_count(gap)} in {title} on {_date(day)} and came back to win '
            'the day’s series. That was the biggest comeback in head-to-head card games.')
    nonvolley = [g for g in other if g.category.casefold() != 'volleyball']
    if nonvolley:
        day, group = max(_by_day(nonvolley).items(), key=lambda item: len(item[1]))
        top, n = Counter(g.title for g in group).most_common(1)[0]
        add(46, 'Biggest day outside volleyball', _count(len(group)),
            f'{_date(day)} led the calendar for non-volleyball games. '
            + (f'Every one was {top}.' if n == len(group) else f'{top} accounted for {n} of them.'))
    vollis = [g for g in other if g.kind == 'vollis_games' and g.scored]
    if vollis:
        g = max(vollis, key=lambda game: game.high + game.low)
        add(47, 'Vollis marathon', g.score,
            f'{_team(g.winners)} beat {_team(g.losers)} on {_date(g.day)} in the highest-scoring Vollis game.')
    rates = _rates(coed, 3)
    if rates:
        pair, rate = rates[0]
        add(48, 'Best Coed partnership', _record(coed[pair]),
            f'{_team(pair)} won {rate:.1%} together, the best record among pairs with 3+ games.')
    regular = dict(_rates(records, 10))
    gains = [(rate - regular[name], name) for name, rate in _rates(no_jump, 6) if name in regular]
    if gains:
        diff, name = max(gains)
        add(49, 'Switching to No jump', f'{regular[name]:.1%} → {regular[name] + diff:.1%}',
            f'{name} went {_record(records[name])} in doubles and {_record(no_jump[name])} in No jump, '
            'the best change in win rate with 10+ doubles and 6+ No jump games.')
    crossover = defaultdict(set)
    for g in games:
        if not g.tied:
            for name in g.winners:
                crossover[name, g.day].add(g.category.casefold())
    winners = Counter(name for (name, day), categories in crossover.items()
                      if 'volleyball' in categories and len(categories) > 1)
    if winners:
        name, n = winners.most_common(1)[0]
        add(50, 'Crossover wins', _count(n, 'day'),
            f'{name} had the most days with a win in volleyball and a win in a different category.')


def year_in_review(path):
    games = read_games(path)
    cards = {}

    def add(number, label, value, detail, chart=None):
        cards[number] = dict(number=number, label=label, value=value, detail=detail, chart=chart)

    if games:
        _calendar(games, add)
        _locations(games, add)
        doubles = [g for g in games if g.kind == 'games']
        _scores(doubles, add)
        complete = [g for g in doubles if len(set(g.players)) == 4]
        records = _players(complete, add) if complete else {}
        if complete:
            _teams(complete, records, add)
        _beyond(games, records, add)
    chapters = []
    for i, (title, scope) in enumerate([
        ('The calendar', 'All games'), ('The scoreboard', 'Doubles'),
        ('Player highlights', 'Doubles'), ('Partners & rivals', 'Doubles'),
        ('Beyond doubles', 'Other games & Vollis'),
    ]):
        subset = [cards[n] for n in range(10 * i + 1, 10 * i + 11) if n in cards]
        if subset:
            chapters.append(dict(id=i + 1, title=title, scope=scope, cards=subset))
    return dict(chapters=chapters, count=len(cards), games=len(games),
                days=len({g.day for g in games}), players=len({p for g in games for p in g.players}),
                latest=_date(games[-1].day) if games else '')
