"""Build a writing brief from the selected games, without looking up other results."""
from collections import defaultdict
from dataclasses import dataclass

from player_identity import is_unknown_player


@dataclass(frozen=True)
class _Game:
    kind: str
    date: str
    winners: tuple
    losers: tuple
    scores: tuple
    comment: str = ''
    tied: bool = False
    individual_scores: tuple = ()

    def result(self):
        def side(names):
            if self.individual_scores:
                scores = dict(self.individual_scores)
                return ', '.join(f'{name} ({scores[name]})' if name in scores else name
                                 for name in names)
            return ' & '.join(name or '?' for name in names) or '?'

        verb = 'tied with' if self.tied else 'beat'
        line = f"{side(self.winners)} {verb} {side(self.losers)}"
        if not self.individual_scores and all(score not in (None, '') for score in self.scores):
            line += f' ({self.scores[0]}–{self.scores[1]})'
        return line


def _game(kind, row):
    """Read the same display rows as the recap's games table."""
    if kind == 'doubles':
        return _Game('Doubles volleyball', row[1], tuple(row[2:4]), tuple(row[5:7]),
                     (row[4], row[7]), row[9] if len(row) > 9 else '')
    if kind == 'vollis':
        return _Game('Vollis (1v1)', row[1], (row[2],), (row[4],), (row[3], row[5]))
    label = ' / '.join(filter(None, (row.get('game_type'), row.get('game_name'))))
    # In multi-player games such as gin, the two aggregate fields may just
    # repeat the first person's score on each side.
    individual = ()
    if any(p.get('score') not in (None, '') for p in row['winners'][1:] + row['losers'][1:]):
        individual = tuple((p['name'], p['score']) for p in row['winners'] + row['losers']
                           if p.get('name') and p.get('score') not in (None, ''))
    return _Game(
        label or 'Other',
        row.get('game_date', ''),
        tuple(p['name'] for p in row['winners'] if p.get('name')),
        tuple(p['name'] for p in row['losers'] if p.get('name')),
        (row.get('winner_score'), row.get('loser_score')),
        row.get('comment'), row.get('is_tie', False), individual,
    )


def _patterns(games):
    """Find a few verifiable contrasts. Count only a player's own appearances."""
    matchups = {}
    runs = defaultdict(int)
    partners = defaultdict(dict)
    reversal = ''
    longest = 0
    streak = ''
    for number, game in enumerate(games, 1):
        winners, losers = frozenset(game.winners), frozenset(game.losers)
        if not winners or not losers or winners & losers or any(
                not name or is_unknown_player(name) for name in winners | losers):
            # Missing identities can make unrelated teams look like a rematch.
            for player in winners | losers:
                runs[game.kind, player] = 0
            continue
        matchup = (game.kind, frozenset((winners, losers)))
        if game.tied:
            matchups.pop(matchup, None)
            for player in winners | losers:
                runs[game.kind, player] = 0
            continue

        previous = matchups.get(matchup)
        if previous and previous[0] == losers:
            reversal = (f"{game.kind}: {' & '.join(game.winners)} lost game {previous[1]} "
                        f"to {' & '.join(game.losers)} and won the rematch in game {number}.")
        matchups[matchup] = (winners, number)

        for player in game.losers:
            runs[game.kind, player] = 0
        for player in game.winners:
            key = (game.kind, player)
            runs[key] += 1
            if runs[key] >= 3 and runs[key] > longest:
                longest = runs[key]
                streak = (f'{game.kind}: {player} won {longest} straight appearances '
                          f'through game {number}.')
            if not game.individual_scores and len(winners) == len(losers) == 2:
                partner, = winners - {player}
                partners[key].setdefault(partner, number)

    rotation = ''
    if partners:
        (kind, player), wins = max(partners.items(), key=lambda item: len(item[1]))
        if len(wins) >= 2:
            examples = ', '.join(f'{name} (game {n})' for name, n in list(wins.items())[:3])
            rotation = f'{kind}: {player} won with different partners: {examples}.'
    return [fact for fact in (reversal, rotation, streak) if fact]


def game_context(game_type, games, leaders):
    """Format newest-first rows in play order, keeping each comment with its result."""
    ordered = [_game(game_type, row) for row in reversed(games)]
    lines = ['Selected games in play order (game numbers are for reference only)']
    for number, game in enumerate(ordered, 1):
        day = (game.date or '').split(' ')[0]
        lines.append(f'Game {number} [{day}, {game.kind}] {game.result()}')
        if game.comment and game.comment.strip():
            lines.append(f'  Game comment: {game.comment}')

    patterns = _patterns(ordered)
    if patterns:
        lines.append('\nConnections within this selection, if useful')
        lines.extend(f'- {fact}' for fact in patterns)

    if leaders and any(not game.tied for game in ordered):
        label = 'Shared lead' if len(leaders) > 1 else 'Leader'
        lines.append(f'\n{label} across the selected games: {", ".join(leaders)}')
    return '\n'.join(lines)


def selected_standings(game_type, stats):
    """Supply the figures for custom requests for statistical analysis."""
    lines = ['Selected results for reference if requested (wins-losses, point differential)']
    for row in stats:
        detail = f'{row[1]}-{row[2]}, {row[4]:+d}'
        if game_type == 'other' and row[5]:
            detail += f', ties: {row[5]}'
        if game_type == 'doubles' and len(row) > 5 and row[5] is not None:
            detail += f', session rating: {row[5]:.2f}'
        lines.append(f'- {row[0]}: {detail}')
    return '\n'.join(lines)
