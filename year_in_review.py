"""The 2026 edition. Card numbers stay stable even on a smaller shared view."""
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import date, timedelta
from itertools import accumulate, groupby, product
import calendar
import sqlite3

from account_stats_views import SOURCE_ID_STRIDE
from game_locations import CATALOG, game_location
from player_identity import is_unknown_player, player_name_identity_key
from private_accounts import connect_data


def featured(today):
    return date(2026, 12, 25) <= today <= date(2027, 1, 10)


@dataclass(frozen=True)
class ReviewPlace:
    name: str
    scope: str
    include_coed: bool = False
    extra_owners: tuple = ()

    def includes(self, label):
        # Match entire components so a court shares its city and state, but
        # another town named Gainesville or a nearby venue is never included.
        label, scope = label.casefold(), self.scope.casefold()
        return label == scope or label.endswith(', ' + scope) or label == self.name.casefold()


FLORIDA_OWNERS = ('kyle', 'dan', 'tyler')
REVIEW_PLACES = {
    'gainesville': ReviewPlace('Gainesville', 'Gainesville, Florida, USA',
                               include_coed=True, extra_owners=FLORIDA_OWNERS),
    'california': ReviewPlace('California', 'California, USA'),
    'the-oasis': ReviewPlace('The Oasis', 'The Oasis, Dunedin, Florida, USA',
                             include_coed=True, extra_owners=FLORIDA_OWNERS),
}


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
    from_kt: bool = False
    source: int = 0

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

    @property
    def result_label(self):
        # Some formats award the win to the lower score. A 0–0 placeholder
        # for an unscored win should never look like a draw in the game log.
        if self.high is not None and self.low is not None and (self.tied or self.high != self.low):
            return self.score
        return 'Tie' if self.tied else '—'


FORMATS = {'games': (2, 'Doubles'), 'vollis_games': (1, 'Vollis'), 'other_games': (15, '')}


def year_rows(db, *, tables=FORMATS):
    """Keep the original fields until cross-account matches have been resolved."""
    db.row_factory = sqlite3.Row
    for table in tables:
        rows = db.execute(f"""SELECT * FROM {table}
                WHERE game_date >= '2026-01-01' AND game_date < '2027-01-01'
                ORDER BY game_date, id""")
        for raw in rows:
            row = dict(raw)
            try:
                row['day'] = date.fromisoformat(row['game_date'][:10])
            except ValueError:
                continue
            yield table, row


def side_names(table, row, side):
    slots, _ = FORMATS[table]
    for i in range(1, slots + 1):
        name = (row.get(f'{side}{i}' if slots > 1 else side) or '').strip()
        if name and not is_unknown_player(name):
            yield name


def games_from_rows(rows, additions=()):
    games, names, titles = [], {}, {}

    def team(table, row, side):
        return tuple(sorted({names.setdefault(player_name_identity_key(name), name)
                             for name in side_names(table, row, side)}))

    for from_kt, source in ((False, rows), (True, additions)):
        for table, row in source:
            _, label = FORMATS[table]
            category = 'Volleyball' if label else (row.get('game_type') or 'Other').strip()
            title = label or (row.get('game_name') or 'Other').strip()
            title = titles.setdefault((table, category.casefold(), title.casefold()), title)
            game = Game(row['day'], table, title, category, team(table, row, 'winner'),
                        team(table, row, 'loser'), row.get('winner_score'), row.get('loser_score'),
                        game_location(row.get('location')), bool(row.get('is_tie')), from_kt,
                        row['id'] // SOURCE_ID_STRIDE)
            games.append((row['game_date'], from_kt, row['id'], game))
    return [item[-1] for item in sorted(games, key=lambda item: item[:3])]


def read_games(path, place=None):
    """Use the authorized, deduplicated snapshot before applying the place filter."""
    with closing(connect_data(path)) as db:
        db.execute('BEGIN')
        tables = ('games', 'other_games') if place and place.include_coed else ('games',)
        rows = year_rows(db, tables=tables)
        if place:
            rows = ((table, row) for table, row in rows
                    if (table == 'games' or _is_coed(row.get('game_type'), row.get('game_name')))
                    and place.includes(game_location(row.get('location'))))
        return games_from_rows(rows)


def _is_coed(category, title):
    return ((category or '').strip().casefold() == 'volleyball'
            and (title or '').strip().casefold() == 'coed')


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


def _calendar(games, add, *, personal, place):
    days = _by_day(games)
    months = Counter(g.day.month for g in games)
    month, n = months.most_common(1)[0]
    active = sum(d.month == month for d in days)
    add(1, 'Peak month', calendar.month_name[month],
        f'{_count(n)} across {_count(active, "day")} made up {n / len(games):.0%} of the year’s games.',
        _chart([(calendar.month_abbr[m], months[m]) for m in range(1, 13)]))
    day = max(days, key=lambda d: len(days[d]))
    if not personal:
        points = sum(g.high + g.low for g in days[day] if g.scored)
        add(2, 'Busiest day', _count(len(days[day])),
            f'{day:%A}, {_date(day)} led the calendar.'
            + (f' The teams scored {points:,} points that day.' if points else ''))
    else:
        top = Counter(g.title for g in days[day]).most_common(1)[0]
        add(2, 'Busiest day', _count(len(days[day])),
            f'{day:%A}, {_date(day)} led the calendar. {top[0]} accounted for {top[1]} of them.'
            if len(days[day]) > 1 else f'{top[0]} was played on {day:%A}, {_date(day)}.')
    weekday, n = Counter(g.day.strftime('%A') for g in games).most_common(1)[0]
    add(3, 'Favorite day of the week', weekday,
        f'{_count(n)} fell on a {weekday}, the most of any day of the week.')
    runs = [list(group) for _, group in groupby(enumerate(days), lambda x: x[1].toordinal() - x[0])]
    streak = max(runs, key=len)
    if len(streak) > 1:
        add(4, 'Without a day off', _count(len(streak), 'day'),
            f'Every day from {_date(streak[0][1])} to {_date(streak[-1][1])} had a game. '
            f'That stretch packed in {_count(sum(len(days[d]) for _, d in streak))}.')
    elif place and len(days) > 1:
        a, b = max(zip(days, list(days)[1:]), key=lambda pair: pair[1] - pair[0])
        add(4, 'Longest break', _count((b - a).days - 1, 'day'),
            f'The longest pause between game days ran from {_date(a)} to {_date(b)}.')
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
    if personal:
        variety = {d: list(dict.fromkeys(g.title for g in group)) for d, group in days.items()}
        day = max(variety, key=lambda d: len(variety[d]))
        if len(variety[day]) > 1:
            add(8, 'Most variety in a day', _count(len(variety[day]), 'format'),
                f'The lineup on {_date(day)} included {_list(variety[day][:3])}.')
    halfway = (len(games) + 1) // 2
    game = games[halfway - 1]
    if not personal and not place and len(set(game.players)) == 4 and not game.tied:
        score = f' {game.score}' if game.scored else ''
        detail = f'In game #{halfway:,}, {_team(game.winners)} beat {_team(game.losers)}{score}.'
    else:
        detail = f'Game #{halfway:,} was {game.title}. That’s when the tally reached half the year’s total.'
    add(10, 'Halfway through the games', _date(game.day), detail)


def _scores(games, add):
    scored = [g for g in games if g.scored]
    if not scored:
        return
    scores = Counter(g.score for g in scored)
    score, n = scores.most_common(1)[0]
    add(11, 'The signature score', score,
        f'The most common final appeared in {_count(n)}, or {n / len(scored):.1%} of scored games.',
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
            f'{rare} appeared just once all year.' if len(once) <= 3
            else f'Finals that appeared just once all year included {rare}.')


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


def _players(games, add, *, local=False):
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
        elif local and number in (28, 29) and values:
            name = max(values, key=lambda p: sum(values[p]))
            if sum(values[name]) > 1:
                add(number, title, _count(sum(values[name]), 'win'),
                    f'{name} recorded the most wins {detail}, going {_record(values[name])}.')
    swings = [(sum(b) / len(b) - sum(a) / len(a), name) for name, (a, b) in halves.items()
              if min(len(a), len(b)) >= 12]
    if swings and max(swings)[0] > 0:
        diff, name = max(swings)
        a, b = halves[name]
        add(27, 'Second-half surge', f'{_record(a)} → {_record(b)}',
            f'{name} improved by {100 * diff:.1f} percentage points after June, the biggest jump in win rate '
            '(12+ games per half).')
    elif local:
        active = Counter(name for name, month in {(name, day.month) for name, day in daily})
        name = max(records, key=lambda p: (active[p], len(records[p])))
        if active[name] > 1:
            add(27, 'Most active months', _count(active[name], 'month'),
                f'{name} appeared in the most months, playing {_count(len(records[name]))} in all.')
    partners = defaultdict(set)
    for g in games:
        for a, b in (g.winners, g.winners[::-1]):
            partners[a, g.day].add(b)
    if partners:
        name, day = max(partners, key=lambda key: len(partners[key]))
        add(30, 'Winning with everyone', _count(len(partners[name, day]), 'partner'),
            f'{name} won with the most different teammates in one day on {_date(day)}.')
    return records


def _teams(games, records, add, *, local=False):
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
    elif local and len(matchups) > 1:
        opponents = Counter(team for matchup in matchups for team in matchup)
        team, n = opponents.most_common(1)[0]
        add(40, 'Widest field', _count(n, 'team'),
            f'{_team(team)} faced the most different opposing teams and went {_record(teams[team])}.')
    return matchups


def _doubles_stories(games, matchups, add):
    """Follow partnerships in game order, even when the players switch teams."""
    teams, fours = defaultdict(list), defaultdict(list)
    daily, venues = defaultdict(set), defaultdict(Counter)
    partners, winning = defaultdict(set), defaultdict(set)
    previous, switches = {}, defaultdict(list)
    for g in games:
        fours[g.day, tuple(sorted(g.players))].append(g)
        if g.location:
            venues[g.winners][g.location] += 1
        for team, opponents in ((g.winners, g.losers), (g.losers, g.winners)):
            teams[team].append(g)
            daily[g.day].add(team)
            for player, partner in (team, team[::-1]):
                partners[player].add(partner)
                if team == g.winners:
                    winning[player].add(partner)
                day, last = previous.get(player, (None, None))
                if day == g.day and last in opponents:
                    switches[player].append(team == g.winners)
                previous[player] = (g.day, partner)

    day = max(daily, key=lambda d: len(daily[d]))
    n = sum(g.day == day for g in games)
    add(8, 'Most teams in a day', _count(len(daily[day]), 'team'),
        f'{_date(day)} had the most distinct partnerships across {_count(n)}. Each pair counts once.')
    sizes = Counter(len(results) for results in teams.values())
    add(41, 'How often teams played together', _count(len(teams), 'team'),
        f'{len(teams) - sizes[1]:,} of the year’s partnerships played together more than once.',
        _chart([('1 game', sizes[1]), ('2–4 games', sum(sizes[n] for n in range(2, 5))),
                ('5–9 games', sum(sizes[n] for n in range(5, 10))),
                ('10+ games', sum(count for n, count in sizes.items() if n >= 10))]))
    name = max(winning, key=lambda p: len(winning[p]))
    add(42, 'Most winning partners', _count(len(winning[name]), 'partner'),
        f'{name} won with {len(winning[name])} of {len(partners[name])} teammates, the most different winning partners all year.')
    if venues:
        team = max(venues, key=lambda t: len(venues[t]))
        if len(venues[team]) > 1:
            location, n = venues[team].most_common(1)[0]
            add(43, 'Wins in the most places', _count(len(venues[team]), 'location'),
                f'{_team(team)} won together in the most places, including {_count(n, "win")} '
                f'at {location.removesuffix(", USA")}.')

    _team_streaks(teams, add)
    rates = _rates(switches, 12)
    if rates:
        name, rate = rates[0]
        add(47, 'Facing a former partner', f'{rate:.1%}',
            f'{name} went {_record(switches[name])} when their last partner became their next opponent '
            'on the same day. That led players with 12+ chances.')
    _rematches(matchups, fours, add)


def _team_streaks(teams, add):
    reunions = [(b.day - a.day, team, a, b) for team, results in teams.items()
                for a, b in zip(results, results[1:]) if a.day != b.day]
    if reunions:
        gap, team, a, b = max(reunions, key=lambda r: r[0])
        outcome = 'won' if team == b.winners else 'lost'
        if b.scored:
            outcome += f' {b.score}' if team == b.winners else f' {b.low}–{b.high}'
        add(44, 'Longest wait for a reunion', _count(gap.days, 'day'),
            f'{_team(team)} played together on {_date(a.day)}, then teamed up again on {_date(b.day)}. '
            f'They {outcome} on their return.')
    runs, close = Counter(), Counter()
    for team, results in teams.items():
        for won, group in groupby(results, key=lambda g: g.winners == team):
            if won:
                runs[team] = max(runs[team], len(list(group)))
        for tight, group in groupby(results, key=lambda g: g.scored and g.margin <= 2):
            if tight:
                close[team] = max(close[team], len(list(group)))
    team, n = runs.most_common(1)[0]
    if n > 1:
        add(45, 'Longest team winning streak', _count(n, 'win'),
            f'{_team(team)} won {n} straight together. Games with other partners don’t break a team’s streak.')
    if close:
        team, n = close.most_common(1)[0]
        if n > 1:
            add(46, 'One close finish after another', _count(n),
                f'{_team(team)} had the longest run of games together decided by two points or fewer.')


def _rematches(matchups, fours, add):
    rematches = [a.winners != b.winners for results in matchups.values()
                 for a, b in zip(results, results[1:]) if a.day == b.day]
    if rematches:
        add(48, 'Revenge in the rematch', f'{sum(rematches) / len(rematches):.1%}',
            f'In {sum(rematches):,} of {len(rematches):,} same-day rematches, the losing team '
            'won the next time the two pairs met.')
    rotations = [group[:3] for group in fours.values()
                 if len({tuple(sorted((g.winners, g.losers))) for g in group[:3]}) == 3]
    if rotations:
        sweeps = sum(bool(set(a.winners) & set(b.winners) & set(c.winners)) for a, b, c in rotations)
        add(49, 'Sweeping the rotation', f'{sweeps / len(rotations):.1%}',
            f'One player won with every partner in {sweeps:,} of {len(rotations):,} rotations. '
            'We counted a foursome’s first three games each day if they used all three pairings.')
    series = []
    for (a, b), results in matchups.items():
        if len(results) < 4 or not all(g.scored for g in results):
            continue
        points_a = sum(g.high if g.winners == a else g.low for g in results)
        points_b = sum(g.high if g.winners == b else g.low for g in results)
        series.append((abs(points_a - points_b), -len(results), a, b, points_a, points_b))
    if series:
        _, _, a, b, points_a, points_b = min(series)
        record = _record([g.winners == a for g in matchups[a, b]])
        add(50, 'Closest rivalry on points', f'{points_a:,}–{points_b:,}',
            f'{_team(a)} went {record} against {_team(b)}. Their point totals were the closest '
            'among teams that met at least four times with every score recorded.')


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


def _local_games(games, add):
    """A one-place edition compares courts or days within that place."""
    locations = Counter(g.location.removesuffix(', USA') for g in games)
    if len(locations) > 1:
        labels = locations.most_common(4)
        if len(locations) > 4:
            labels.append(('Other locations', len(games) - sum(count for _, count in labels)))
        add(6, 'Where the games were played', _count(len(locations), 'location'),
            'Each label counts separately. A city alone means the court wasn’t recorded.',
            _chart(labels))
    else:
        weekends = sum(g.day.weekday() >= 5 for g in games)
        add(6, 'Weekend games', f'{weekends / len(games):.1%}',
            f'{weekends:,} of {len(games):,} games fell on a Saturday or Sunday.')
    for number, title, game in [(8, 'First game on record', games[0]), (9, 'Latest game on record', games[-1])]:
        if (number == 9 and len(games) == 1) or len(set(game.players)) < 4 or game.tied:
            continue
        score = f' {game.score}' if game.scored else ''
        add(number, title, _date(game.day),
            f'{_team(game.winners)} beat {_team(game.losers)}{score}.')
    margins = Counter(g.margin for g in games if g.scored)
    if margins:
        margin, count = margins.most_common(1)[0]
        add(20, 'Most common winning margin', _count(margin, 'point'),
            f'{_count(count)} ended with this gap, or {count / sum(margins.values()):.1%} of scored games.')


def _local_players(games, records, add):
    """Use the same complete two-on-two results for the table and local leaders."""
    played = Counter({name: len(results) for name, results in records.items()})
    wins = Counter({name: sum(results) for name, results in records.items()})
    days, partners, opponents = defaultdict(set), defaultdict(set), defaultdict(set)
    close, pair_wins, pair_points = Counter(), Counter(), Counter()
    together, apart = Counter(), Counter()
    for g in games:
        pair_wins[g.winners] += 1
        if g.scored and g.margin <= 2:
            close.update(g.winners)
        for pair, other, points in ((g.winners, g.losers, g.high), (g.losers, g.winners, g.low)):
            together[pair] += 1
            if g.scored:
                pair_points[pair] += points
            for name, partner in (pair, pair[::-1]):
                days[name].add(g.day)
                partners[name].add(partner)
                opponents[name].update(other)
        apart.update(tuple(sorted(pair)) for pair in product(g.winners, g.losers))

    name, n = played.most_common(1)[0]
    add(41, 'Most games played', _count(n),
        f'{name} played in {n / len(games):.1%} of games with four named players.',
        _chart(played.most_common(4)))
    name, n = wins.most_common(1)[0]
    add(42, 'Most wins', _count(n, 'win'), f'{name} finished {_record(records[name])}.')
    name = max(days, key=lambda p: len(days[p]))
    if len(days[name]) > 1:
        add(43, 'Most days on court', _count(len(days[name]), 'day'),
            f'{name} played from {_date(min(days[name]))} through {_date(max(days[name]))}.')
    name = max(partners, key=lambda p: len(partners[p]))
    add(44, 'Most partners', _count(len(partners[name]), 'partner'),
        f'{name} teamed up with the most different players across {_count(played[name])}.')
    name = max(opponents, key=lambda p: len(opponents[p]))
    add(45, 'Most opponents', _count(len(opponents[name]), 'opponent'),
        f'{name} faced the widest range of players across the net.')
    if close:
        name, n = close.most_common(1)[0]
        add(46, 'Close wins', _count(n, 'win'), f'{name} won the most games decided by two points or fewer.')
    pair, n = pair_wins.most_common(1)[0]
    add(47, 'Most wins together', _count(n, 'win'),
        f'{_team(pair)} put up the most team wins with a record of {n}–{together[pair] - n}.')
    if pair_points:
        pair, n = pair_points.most_common(1)[0]
        add(48, 'Most points as a team', f'{n:,}', f'{_team(pair)} scored the most points together, including losses.')
    shared = together.keys() & apart.keys()
    if shared:
        pair = max(shared, key=lambda p: (min(together[p], apart[p]), together[p] + apart[p], p))
        add(49, 'On both sides of the net', _count(min(together[pair], apart[pair])),
            f'{_team(pair)} played {_count(together[pair])} together and {_count(apart[pair])} against each other. '
            'No other pair reached this many games in both roles.')
        add(50, 'Partners and rivals', _count(len(shared), 'pair'),
            f'In {len(shared) / len(together):.1%} of the {len(together)} partnerships, the players also faced each other as opponents.')

    return [dict(name=name, played=played[name], wins=wins[name], losses=played[name] - wins[name],
                 rate=f'{wins[name] / played[name]:.1%}', days=len(days[name]))
            for name in sorted(records, key=lambda p: (-wins[p], played[p], p.casefold()))]


def year_in_review(path, place=None, *, game_format=None):
    return review_for_games(read_games(path, place), place=place, game_format=game_format)


def review_for_games(games, *, place=None, personal=False, game_format=None):
    scope = 'Doubles'
    formats = []
    results = [g for g in games if g.kind == 'games']
    if place and place.include_coed:
        combined = [g for g in games if g.kind == 'games' or
                    (g.kind == 'other_games' and _is_coed(g.category, g.title))]
        coed = [g for g in combined if g.kind == 'other_games']
        # Coed is doubles too. Keep existing filter links working, but don't
        # offer redundant choices or an empty view when only one group exists.
        if results and coed:
            options = {'all': ('All', combined), 'doubles': ('Non-Coed', results), 'coed': ('Coed', coed)}
            game_format = game_format if game_format in options else 'all'
            label, results = options[game_format]
            if game_format != 'all':
                scope = f'{label} doubles'
            formats = [dict(key=key, label=title, count=len(group))
                       for key, (title, group) in options.items()]
        else:
            game_format = None
            results = combined
            if coed:
                scope = 'Coed doubles'
    else:
        game_format = None
    if not personal:
        games = results
    cards = {}
    standings = []

    def add(number, label, value, detail, chart=None):
        cards[number] = dict(number=number, label=label, value=value, detail=detail, chart=chart)

    if games:
        _calendar(games, add, personal=personal, place=place)
        if place:
            _local_games(games, add)
        else:
            _locations(games, add)
        _scores(results, add)
        complete = [g for g in results if not g.tied and len(g.winners) == len(g.losers) == 2
                    and len(set(g.players)) == 4]
        records = _players(complete, add, local=bool(place)) if complete else {}
        if complete:
            matchups = _teams(complete, records, add, local=bool(place))
            if place:
                standings = _local_players(complete, records, add)
            elif not personal:
                _doubles_stories(complete, matchups, add)
        if personal:
            _beyond(games, records, add)
    chapters = []
    final_chapter = ('Local leaders' if place else 'Rotations & rematches', scope)
    if personal:
        final_chapter = ('Beyond doubles', 'Other games & Vollis')
    for i, (title, chapter_scope) in enumerate([
        ('The calendar', 'All games' if personal else scope), ('The scoreboard', scope),
        ('Player highlights', scope), ('Partners & rivals', scope),
        final_chapter,
    ]):
        subset = [cards[n] for n in range(10 * i + 1, 10 * i + 11) if n in cards]
        if subset:
            chapters.append(dict(id=i + 1, title=title, scope=chapter_scope, cards=subset))
    return dict(chapters=chapters, count=len(cards), games=len(games), standings=standings,
                place=place, places=REVIEW_PLACES, scope=scope, formats=formats, game_format=game_format,
                source_counts=Counter(g.source for g in games),
                days=len({g.day for g in games}), players=len({p for g in games for p in g.players}),
                latest=_date(games[-1].day) if games else '')
