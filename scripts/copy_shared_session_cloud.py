"""Complete and verify the authorized December 7 Tyler-to-Kyle copy on the host.

Only counts and verification flags enter the report. Databases, game records,
backups and signed read URLs remain on the hosting server.
"""
import argparse
import json
import os
from pathlib import Path
import time


PROGRESS = {}

def run_copy():
    import hashlib
    import json
    import os
    from pathlib import Path
    import sqlite3
    import subprocess
    import sys
    from urllib.parse import urlencode
    from urllib.request import Request, urlopen

    root = Path('/home/Idynkydnk/stats')
    os.chdir(root)
    sys.path.insert(0, str(root))
    subprocess.run(['git', 'merge-base', '--is-ancestor', '8d8a112c2e16682da2620c65bffc9da8263997b6', 'HEAD'], check=True, capture_output=True)
    from migrations.copy_tyler_session import copy_day
    from account_stats_views import build_stats_view
    from ai_auto_send_daemon import _load_missing_env_from_wsgi
    from itsdangerous import URLSafeSerializer
    _load_missing_env_from_wsgi()
    site = root / 'stats.db'
    day = '2026-12-07'
    tables = ('games', 'vollis_games', 'other_games')
    with sqlite3.connect(site) as conn:
        account_id, sharing = conn.execute("SELECT id, share_stats FROM private_accounts WHERE lower(username)='tyler'").fetchone()
        if not sharing:
            raise ValueError('Tyler sharing is not enabled for live combined verification')
    private_root = Path(os.environ.get('STATS_PRIVATE_DATA_DIR') or root / 'private_data')
    tyler = private_root / (account_id + '.db')
    def counts(path):
        with sqlite3.connect(path) as conn:
            return {table: conn.execute(f'SELECT count(*) FROM {table} WHERE substr(game_date,1,10)=?', (day,)).fetchone()[0] for table in tables}
    def game_digest(path):
        with sqlite3.connect(path) as conn:
            records = [(table, conn.execute(f'SELECT * FROM {table} ORDER BY id').fetchall()) for table in tables]
        return hashlib.sha256(json.dumps(records, default=str).encode()).hexdigest()
    PROGRESS['stage'] = 'reading-session'
    source_before = game_digest(tyler)
    own_before = counts(site)
    tyler_before = counts(tyler)
    dry = copy_day(site, day)
    PROGRESS.update(stage='before-copy', day=day, found=dry['counts'], own_before=own_before, tyler_before=tyler_before)
    if sum(dry['counts'].values()) == 0:
        raise ValueError('No Tyler entries for the requested night')
    applied = copy_day(site, day, apply=True, expected_count=sum(dry['counts'].values()))
    if game_digest(tyler) != source_before:
        raise AssertionError('Source game records changed during the copy')
    own_after = counts(site)
    if not dry['already_applied']:
        assert own_after == {t: own_before[t] + dry['counts'][t] for t in tables}, 'Owned game counts differ'
    PROGRESS.update(stage='verifying-snapshots', copied=applied['counts'])
    # Verify both independent histories and both combined viewing directions.
    selections = {
        'your_stats': (site, []),
        'tyler_stats': (tyler, []),
        'combined': (site, [dict(owner='tyler', enabled=True, number=2, account_id=account_id)]),
        'combined_from_tyler': (tyler, [dict(owner='kyle', enabled=True, number=1, account_id=None)]),
    }
    views = {}
    for label, (own, sources) in selections.items():
        snapshot = build_stats_view(str(site), str(own), sources)
        try:
            views[label] = counts(snapshot)
        finally:
            os.unlink(snapshot)
    expected_combined = {t: own_after[t] + tyler_before[t] - dry['counts'][t] for t in tables}
    assert views['your_stats'] == own_after
    assert views['tyler_stats'] == tyler_before
    assert views['combined'] == expected_combined
    assert views['combined_from_tyler'] == expected_combined
    PROGRESS.update(stage='verifying-live-views', snapshots=views)
    # Send only local requests from this server to its own public HTTPS endpoints.
    # Share tokens and complete responses remain on the server and are never logged.
    signer = URLSafeSerializer(os.environ['SECRET_KEY'], salt='shared-stats-view-v1')
    web_selections = {
        'your_stats': dict(base=None, sources=[]),
        'tyler_stats': dict(base=account_id, sources=[]),
        'combined': dict(base=None, sources=[account_id]),
        'combined_from_tyler': dict(base=account_id, sources=[None]),
    }
    api_names = dict(games='doubles', vollis_games='vollis', other_games='other')
    live = {}
    for label, selection in web_selections.items():
        live[label] = {}
        query = urlencode(dict(year='All years', start_date=day, end_date=day, view=signer.dumps(selection)))
        for table in tables:
            if not dry['counts'][table]:
                continue
            url = 'https://idynkydnk.pythonanywhere.com/api/' + api_names[table] + '/games?' + query
            with urlopen(Request(url, headers={'Cache-Control': 'no-cache'}), timeout=60) as response:
                payload = json.load(response)
            live[label][table] = len(payload['games'])
            assert live[label][table] == views[label][table], 'Live games do not match verified history'
        if dry['counts']['games']:
            url = 'https://idynkydnk.pythonanywhere.com/api/doubles/stats?' + query
            with urlopen(Request(url, headers={'Cache-Control': 'no-cache'}), timeout=60) as response:
                payload = json.load(response)
            # Player counts are a second check against double-counting in stats.
            live[label]['player_game_total'] = sum(row.get('games', 0) for row in payload['stats'])
            assert live[label]['player_game_total'] == 4 * views[label]['games'], 'Live player totals count games incorrectly'
    # A persisted import marker makes retries safe, even if verification is retried.
    assert copy_day(site, day, apply=True, expected_count=sum(dry['counts'].values()))['already_applied']
    return dict(ok=True, day=day, copied=applied['counts'], source_unchanged=True,
                  snapshots=views, live=live, repeat_safe=True)

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report', required=True)
    parser.add_argument('--deadline', type=float, required=True)
    args = parser.parse_args()
    report = Path(args.report)
    if report.parent != Path('/home/Idynkydnk') or not report.name.startswith('.stats-shared-session-'):
        raise SystemExit('Invalid report destination')
    if time.time() > args.deadline or report.exists():
        raise SystemExit(0)
    try:
        result = run_copy()
    except Exception as error:
        result = dict(PROGRESS, ok=False, error_type=type(error).__name__)
        if isinstance(error, AssertionError):
            result['check'] = str(error)
    temporary = report.with_suffix('.writing')
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, 'w') as output:
        json.dump(result, output)
    os.replace(temporary, report)
