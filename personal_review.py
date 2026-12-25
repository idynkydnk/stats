"""Private 2026 reviews use only the signed-in account and its games with Kyle."""
import calendar
from collections import defaultdict
from contextlib import closing
from itertools import groupby
from pathlib import Path
import sqlite3

from content_safety import restricted_authors
from player_identity import is_unknown_player, player_name_identity_key
from private_accounts import private_database
from shared_game_copies import independently_entered_duplicates, shared_game_links
from year_in_review import games_from_rows, review_for_games, side_names, year_rows


def _read(path, *, owner=None, player=None):
    # connect_data would redirect the KT read to the viewer's private database.
    with closing(sqlite3.connect(Path(path).absolute().as_uri() + '?mode=ro', uri=True)) as db:
        db.execute('BEGIN')
        links = shared_game_links(db)
        rows = []
        for table, row in year_rows(db):
            # Only the site database can contain multiple legacy owners.
            # Uncredited entries there belong to KT Stats. Ignore later editors.
            if owner and ((row.get('entered_by') or '').strip().casefold() or 'kyle') != owner:
                continue
            if player is not None and not any(
                    player_name_identity_key(name) == player
                    for side in ('winner', 'loser') for name in side_names(table, row, side)):
                continue
            rows.append((table, row))
        if owner:
            links = {(t, row['id']): links[t, row['id']] for t, row in rows if (t, row['id']) in links}
        return rows, links


def _merge(owned, own_links, kt, kt_links):
    """Keep the owner's result and pair repeated matches one-for-one across sources."""
    linked = {(table, shared_id) for (table, _), shared_id in own_links.items()}
    unlinked = defaultdict(list)
    duplicates = set()
    for priority, rows, links in ((0, owned, own_links), (1, kt, kt_links)):
        for table, row in rows:
            key = (table, row['id'])
            shared_id = links.get(key)
            if not shared_id:
                unlinked[table].append((priority, row))
            elif priority and (table, shared_id) in linked:
                duplicates.add(key)
    # With exactly two sources the duplicate IDs always belong to KT. Filter
    # only that list, since the two databases can use the same numeric IDs.
    for table, entries in unlinked.items():
        duplicates.update((table, ident) for ident in independently_entered_duplicates(table, entries))
    additions = [(table, row) for table, row in kt if (table, row['id']) not in duplicates]
    return games_from_rows(owned, additions), len(additions), len(duplicates)


def _highlights(games, player):
    results = []
    partners, opponents = defaultdict(list), defaultdict(list)
    for game in games:
        winners, losers = game.winners, game.losers
        won = any(player_name_identity_key(p) == player for p in winners)
        lost = any(player_name_identity_key(p) == player for p in losers)
        if won == lost:
            continue
        results.append(None if game.tied else won)
        if game.kind != 'games' or game.tied or len(set(game.players)) != 4:
            continue
        team, rivals = (winners, losers) if won else (losers, winners)
        partner = next(p for p in team if player_name_identity_key(p) != player)
        partners[partner].append(won)
        for rival in rivals:
            opponents[rival].append(won)
    if not results:
        return []
    ties = results.count(None)
    record = f'{results.count(True):,}–{results.count(False):,}'
    if ties:
        record += f'–{ties:,}'
    highlights = [dict(label='Your record', value=record,
                       detail='Wins · Losses' + (' · Ties' if ties else ''))]
    for label, group in [('Most frequent partner', partners), ('Most frequent opponent', opponents)]:
        if group:
            name = max(group, key=lambda key: len(group[key]))
            wins, total = sum(group[name]), len(group[name])
            highlights.append(dict(label=label, value=name,
                                   detail=f'{wins:,}–{total - wins:,} in doubles'))
    return highlights


def personal_year_in_review(site_path, username, name):
    """The account middleware supplies the owner. Browsing filters never select it."""
    player = player_name_identity_key(name)
    owner = username.casefold()
    own_path = private_database()
    owned, own_links = _read(own_path) if own_path else _read(site_path, owner=owner)
    include_kt = (owner != 'kyle' and bool(player) and not is_unknown_player(player)
                  and 'kyle' not in restricted_authors(username))
    if include_kt:
        kt, kt_links = _read(site_path, owner='kyle', player=player)
        games, added, overlap = _merge(owned, own_links, kt, kt_links)
    else:
        games, added, overlap = games_from_rows(owned), 0, 0
    review = review_for_games(games, personal=True)
    review['personal'] = dict(
        name=name, owned=len(owned), added=added, overlap=overlap, include_kt=include_kt,
        highlights=_highlights(games, player),
        months=[(calendar.month_name[month], list(group))
                for month, group in groupby(reversed(games), key=lambda g: g.day.month)],
    )
    return review
