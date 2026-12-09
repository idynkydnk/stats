"""Temporary cloud transfer for the requested Kyle photo on Tyler's account."""
import base64
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import shlex
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
import uuid
from install_passkeys_cloud import python_command

base = 'https://www.pythonanywhere.com/api/v0/user/' + os.environ['PA_USERNAME']
headers = {'Authorization': 'Token ' + os.environ['PA_API_TOKEN']}
def api(path, method='GET', data=None, raw=None, content_type=None):
    body = raw if raw is not None else urlencode(data).encode() if data is not None else None
    request_headers = dict(headers)
    if content_type:
        request_headers['Content-Type'] = content_type
    with urlopen(Request(base + path, data=body, method=method, headers=request_headers), timeout=60) as response:
        content = response.read()
        return json.loads(content) if content else None
def upload(path, raw):
    boundary = 'StatsTransfer' + uuid.uuid4().hex
    body = (f'--{boundary}\r\nContent-Disposition: form-data; name="content"; filename="upload"\r\nContent-Type: application/octet-stream\r\n\r\n'.encode()
            + raw + f'\r\n--{boundary}--\r\n'.encode())
    api('/files/path' + path, 'POST', raw=body, content_type='multipart/form-data; boundary=' + boundary)

server_code = '\nimport json, os, pathlib, sqlite3, sys, time\nfrom contextlib import closing\nreport=pathlib.Path(REPORT)\nif time.time() > DEADLINE or report.exists():\n    raise SystemExit(0)\ntry:\n    root=pathlib.Path(\'/home/Idynkydnk/stats\')\n    os.chdir(root)\n    sys.path.insert(0,str(root))\n    from ai_auto_send_daemon import _load_missing_env_from_wsgi\n    _load_missing_env_from_wsgi()\n    from shared_game_copies import _match_details, shared_game_links\n    from account_stats_views import build_stats_view\n    site_path=root/\'stats.db\'\n    with closing(sqlite3.connect(site_path.resolve().as_uri()+\'?mode=ro\',uri=True)) as conn:\n        account_id, sharing=conn.execute("SELECT id,share_stats FROM private_accounts WHERE lower(username)=\'tyler\'").fetchone()\n    tyler_path=pathlib.Path(os.environ.get(\'STATS_PRIVATE_DATA_DIR\') or root/\'private_data\')/(account_id+\'.db\')\n    result={\'records\':{},\'comparisons\':[]}\n    rows_by_owner={}\n    for owner,path in [(\'kyle\',site_path),(\'tyler\',tyler_path)]:\n        with closing(sqlite3.connect(path.resolve().as_uri()+\'?mode=ro\',uri=True)) as conn:\n            conn.row_factory=sqlite3.Row\n            links=shared_game_links(conn)\n            rows=[dict(row) for row in conn.execute("SELECT * FROM games WHERE game_date >= \'2026-12-09\' AND game_date < \'2026-12-10\' ORDER BY id")]\n        rows_by_owner[owner]=rows\n        result[\'records\'][owner]=[{**{k:r.get(k) for k in [\'id\',\'game_date\',\'entered_timezone\',\'division\',\'location\',\'winner_score\',\'loser_score\']},\'has_shared_link\':bool(links.get((\'games\',r[\'id\']))),\'can_match\':_match_details(\'games\',r) is not None} for r in rows]\n    for a in rows_by_owner[\'kyle\']:\n        for b in rows_by_owner[\'tyler\']:\n            da,db=_match_details(\'games\',a),_match_details(\'games\',b)\n            result[\'comparisons\'].append({\'kyle_id\':a[\'id\'],\'tyler_id\':b[\'id\'],\'signature_matches\':bool(da and db and da[0]==db[0]),\'time_seconds_apart\':abs((da[1]-db[1]).total_seconds()) if da and db else None,\'locations_match\':bool(da and db and da[2]==db[2]),\'signature_a\':str(da[0]) if da else None,\'signature_b\':str(db[0]) if db else None})\n    selections={\'combined\':(site_path,[dict(owner=\'tyler\',enabled=True,number=2,account_id=account_id)]),\'combined_from_tyler\':(tyler_path,[dict(owner=\'kyle\',enabled=True,number=1,account_id=None)])}\n    result[\'snapshots\']={}\n    for label,(own,sources) in selections.items():\n        snapshot=build_stats_view(str(site_path),str(own),sources)\n        try:\n            with closing(sqlite3.connect(snapshot)) as conn:\n                result[\'snapshots\'][label]=conn.execute("SELECT count(*) FROM games WHERE game_date >= \'2026-12-09\' AND game_date < \'2026-12-10\'").fetchone()[0]\n        finally:\n            os.unlink(snapshot)\n    if sharing:\n        from itsdangerous import URLSafeSerializer\n        from urllib.parse import urlencode\n        from urllib.request import Request,urlopen\n        signer=URLSafeSerializer(os.environ[\'SECRET_KEY\'],salt=\'shared-stats-view-v1\')\n        result[\'live\']={}\n        for label,selection in {\'combined\':dict(base=None,sources=[account_id]),\'combined_from_tyler\':dict(base=account_id,sources=[None])}.items():\n            query=urlencode(dict(year=\'All years\',start_date=\'2026-12-09\',end_date=\'2026-12-09\',view=signer.dumps(selection)))\n            with urlopen(Request(\'https://idynkydnk.pythonanywhere.com/api/doubles/games?\'+query,headers={\'Cache-Control\':\'no-cache\'}),timeout=60) as response:\n                games=json.load(response)[\'games\']\n            with urlopen(Request(\'https://idynkydnk.pythonanywhere.com/api/doubles/stats?\'+query,headers={\'Cache-Control\':\'no-cache\'}),timeout=60) as response:\n                stats=json.load(response)\n            result[\'live\'][label]={\'games\':len(games),\'player_game_total\':sum(r.get(\'games\',0) for r in stats[\'stats\']+stats.get(\'rare_stats\',[]))}\n            original = [g for g in games if g.get(\'winner_score\')==21 and g.get(\'loser_score\')==16 and {g.get(\'winner1\'),g.get(\'winner2\')}=={\'Christian Vincent\',\'Tyler Weston\'} and {g.get(\'loser1\'),g.get(\'loser2\')}=={\'Kyle Thomson\',\'Eddie Molina\'} and g.get(\'game_date\',\'\').startswith(\'2026-12-09 17:27:\')]\n            result[\'live\'][label][\'reported_game_copies\']=len(original)\n            from bs4 import BeautifulSoup\n            with urlopen(Request(\'https://idynkydnk.pythonanywhere.com/games/2026/?\'+query,headers={\'Cache-Control\':\'no-cache\'}),timeout=60) as response:\n                soup=BeautifulSoup(response.read(),\'html.parser\')\n            cards=soup.select(\'.sr-game-card\')\n            original_cards=[card for card in cards if \'05:27 PM\' in card.get_text(\' \',strip=True) and all(name in card.get_text(\' \',strip=True) for name in (\'Christian Vincent\',\'Tyler Weston\',\'Kyle Thomson\',\'Eddie Molina\'))]\n            result[\'live\'][label][\'web_game_cards\']=len(cards)\n            result[\'live\'][label][\'reported_web_game_copies\']=len(original_cards)\n            assert len(original)==1 and len(original_cards)==1, \'Reported match must appear once in API and web games\'\n            assert result[\'live\'][label][\'player_game_total\']==4*len(games), \'Stats and games totals must agree\'\n            assert len(cards)==len(games), \'Web and API games totals must agree\'\n    result[\'ok\']=True\nexcept Exception as error:\n    result.update(ok=False,error_type=type(error).__name__)\n    if isinstance(error,AssertionError): result[\'check\']=str(error)\nfd=os.open(report,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)\nwith os.fdopen(fd,\'w\') as out: json.dump(result,out)\n'

# Remove only this check's obsolete inline task, whose command was too long.
for endpoint in ('/always_on/','/schedule/'):
    for old in api(endpoint):
        if old.get('description') == 'Temporary Stats shared game verification' and 'base64.b64decode' in old.get('command',''):
            api(endpoint+str(old['id'])+'/','DELETE')
            print('Removed obsolete inline verification task.',flush=True)
executable, _ = python_command(api('/webapps/' + os.environ['PA_DOMAIN'] + '/'))
prefix = '/home/Idynkydnk/.stats-shared-verify-' + uuid.uuid4().hex
task = None
try:
    code = server_code.replace('REPORT',repr(prefix+'.json')).replace('DEADLINE',repr(time.time()+800))
    upload(prefix + '.py', code.encode())
    command = shlex.join(executable + [prefix + '.py'])
    assert len(command) < 1024
    start = datetime.now(timezone.utc) + timedelta(minutes=2)
    task = api('/schedule/', 'POST', dict(command=command, description='Temporary Stats shared game verification', enabled='true', interval='daily', hour=start.hour, minute=start.minute))
    assert task.get('command', command) == command
    print('Scheduled read-only shared game check:', task['id'], flush=True)
    deadline = time.monotonic() + 660
    while time.monotonic() < deadline:
        try:
            result = api('/files/path' + prefix + '.json')
        except HTTPError as error:
            if error.code != 404:
                raise
        else:
            output = Path('output/signed-in-performance')
            output.mkdir(parents=True, exist_ok=True)
            (output / 'shared-game-result.json').write_text(json.dumps(result, indent=2))
            print(json.dumps(result), flush=True)
            assert result.get('ok'), 'Shared game verification failed; see result'
            break
        time.sleep(5)
    else:
        raise TimeoutError('Shared game check did not report completion')
finally:
    if task:
        api('/schedule/' + str(task['id']) + '/', 'DELETE')
    for suffix in ('.py', '.json'):
        try:
            api('/files/path' + prefix + suffix, 'DELETE')
        except HTTPError as error:
            if error.code != 404:
                raise
    print('Removed temporary hosting task and verification files.', flush=True)
