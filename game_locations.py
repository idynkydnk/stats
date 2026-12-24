"""One location label for game entry, old links, and saved statistics."""
import json
from pathlib import Path

CATALOG = json.loads((Path(__file__).parent / 'data' / 'game_locations.json').read_text(encoding='utf8'))
USA = 'USA'
UNKNOWN = '—'
_STATES = {key.casefold(): name for code, name in CATALOG['states'].items() for key in (code, name)}
_VENUES = {name.casefold(): v for v in CATALOG['venues'] for name in [v['place'], *v['aliases']]}
_TOWNS = {name.casefold(): name for name in (
    'Hermosa Beach', 'Manhattan Beach', 'St. Petersburg', 'Gainesville', 'Largo', 'Dunedin', 'Clearwater')}
_TOWNS.update({'st. pete': 'St. Petersburg', 'st pete': 'St. Petersburg', 'st petersburg': 'St. Petersburg'})


def game_location(value, *, historical=True):
    """Expand familiar labels and omit unknown parts, including old placeholders."""
    parts = [' '.join(part.split()) for part in str(value or '').split(',')]
    parts = ['' if part in ('-', UNKNOWN) else part for part in parts]
    if not any(parts):
        return ''
    # Preserve commas within a legacy venue as part of its name.
    if len(parts) > 4:
        parts = [' / '.join(parts[:-3]), *parts[-3:]]
    # Older entries used town/state and place/town/state without the country.
    if len(parts) < 4 and parts[-1].casefold() in _STATES:
        parts = [''] * (3 - len(parts)) + parts + [USA]
        if historical and not parts[0] and _STATES[parts[2].casefold()] == 'Florida':
            # Town-only labels from before automatic entry. Never infer a court
            # from a modern city-level GPS result or a city stats selection.
            parts[0] = {'clearwater': 'Clearwater Beach', 'dunedin': 'The Oasis'}.get(parts[1].casefold(), '')
    elif len(parts) < 4 and _is_us(parts[-1]):
        parts = [''] * (4 - len(parts)) + parts
    place, town, state, country = parts + [''] * (4 - len(parts))
    if _is_us(country) or (not country and state.casefold() in _STATES):
        country = USA
        state = _STATES.get(state.casefold(), state)
        town = _TOWNS.get(town.casefold(), town)
    if town.casefold() == 'clearwater beach' and state == 'Florida' and country == USA:
        place, town = place or 'Clearwater Beach', 'Clearwater'
    venue = _VENUES.get(place.casefold())
    if venue and all(not given or given.casefold() == known.casefold() for given, known in (
            (town, venue['town']), (state, venue['state']), (country, USA))):
        place, town, state, country = venue['place'], venue['town'], venue['state'], USA
    return ', '.join(part for part in (place, town, state, country) if part)


def _is_us(value):
    return value.casefold().replace('.', '') in {'us', 'usa', 'united states', 'united states of america'}


def location_tree(locations):
    """Clickable parent scopes share the same suffix as all their games."""
    roots = {}
    for raw in locations:
        value = game_location(raw)
        if not value:
            continue
        parts = value.split(', ')
        # Domestic locations start at the state. International locations
        # start at the country, avoiding collisions across borders.
        start = len(parts) - (2 if len(parts) > 1 and parts[-1] == USA else 1)
        level = roots
        for index in range(start, -1, -1):
            scope = ', '.join(parts[index:])
            item = level.setdefault(scope.casefold(), {
                'label': parts[index], 'value': scope, 'children': {}})
            level = item['children']

    def sorted_rows(level):
        return [dict(item, children=sorted_rows(item['children']))
                for item in sorted(level.values(), key=lambda row: row['label'].casefold())]
    return sorted_rows(roots)
