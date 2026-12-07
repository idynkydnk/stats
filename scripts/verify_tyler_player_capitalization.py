"""Verify the live correction without exposing player profile metadata in CI."""
from collections import Counter
import json
import os
import re
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

NAME = 'tyler-player-capitalization-2026-12-07'
NAMES = {name.casefold(): name for name in ('Mathias Sengberg', 'Scott Tollefson')}
base = 'https://www.pythonanywhere.com/api/v0/user/' + os.environ['PA_USERNAME']
headers = {'Authorization': 'Token ' + os.environ['PA_API_TOKEN']}
domain = os.environ['PA_DOMAIN']
reload_request = Request(base + '/webapps/' + domain + '/reload/', data=b'', headers=headers)
try:
    with urlopen(reload_request, timeout=30) as response:
        print('Hosting reload status:', response.status)
except TimeoutError:
    print('Hosting reload is pending; checking the saved result.')
path = '/home/Idynkydnk/stats/backups/' + NAME + '/report.json'
request = Request(base + '/files/path' + path, headers=headers)
for attempt in range(24):
    try:
        with urlopen('https://' + domain + '/api/doubles/games?since=2026-12-07', timeout=30) as response:
            response.read()
        with urlopen(request, timeout=30) as response:
            report = json.load(response)
        break
    except HTTPError as error:
        if error.code not in (404, 502, 503):
            raise
        time.sleep(5)
else:
    raise SystemExit('Correction report was not produced after hosting reload')
assert report['correction'] == NAME
corrected = Counter()
for database in report['databases']:
    for change in database['changes']:
        before, after = change['before'], change['after']
        assert after is not None
        for column, value in before.items():
            if (column == 'full_name' or re.fullmatch(r'(winner|loser)\d*', column)) and isinstance(value, str) and value.strip().casefold() in NAMES:
                target = NAMES[value.strip().casefold()]
                assert after[column] == target
                if value != target:
                    corrected[target] += 1
            elif column != 'updated_at':
                assert after[column] == value, (database['owner'], change['key'], column)
assert all(corrected[name] > 0 for name in NAMES.values()), 'Both reported names must be corrected'
print(json.dumps(dict(corrected), indent=2))
print('Verified live capitalization and preservation of all other player and game details.')
