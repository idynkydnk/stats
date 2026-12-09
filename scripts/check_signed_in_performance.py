"""Run an aggregate-only inspection on the hosting server; no databases leave it."""
import base64
from datetime import datetime, timedelta, timezone
import json
import os
import shlex
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
import uuid
from install_passkeys_cloud import python_command
base = 'https://www.pythonanywhere.com/api/v0/user/' + os.environ['PA_USERNAME']
def api(path, method='GET', data=None):
    request = Request(base + path, method=method,
                      data=urlencode(data).encode() if data is not None else None,
                      headers={'Authorization': 'Token ' + os.environ['PA_API_TOKEN']})
    with urlopen(request, timeout=60) as response:
        raw = response.read()
        return json.loads(raw) if raw else None
executable, _ = python_command(api('/webapps/' + os.environ['PA_DOMAIN'] + '/'))
report='/home/Idynkydnk/.stats-game-counts-' + uuid.uuid4().hex + '.json'
code='''
import json, os, pathlib, sqlite3, sys, time
from contextlib import closing
report=pathlib.Path(REPORT)
if time.time() > DEADLINE or report.exists():
    raise SystemExit(0)
try:
    root=pathlib.Path('/home/Idynkydnk/stats')
    os.chdir(root)
    sys.path.insert(0,str(root))
    from ai_auto_send_daemon import _load_missing_env_from_wsgi
    _load_missing_env_from_wsgi()
    from shared_game_copies import _match_details, shared_game_links
    from account_stats_views import build_stats_view
    site_path=root/'stats.db'
    with closing(sqlite3.connect(site_path.resolve().as_uri()+'?mode=ro',uri=True)) as conn:
        account_id, sharing=conn.execute("SELECT id,share_stats FROM private_accounts WHERE lower(username)='tyler'").fetchone()
    tyler_path=pathlib.Path(os.environ.get('STATS_PRIVATE_DATA_DIR') or root/'private_data')/(account_id+'.db')
    result={'records':{},'comparisons':[]}
    rows_by_owner={}
    for owner,path in [('kyle',site_path),('tyler',tyler_path)]:
        with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)) as conn:
            conn.row_factory=sqlite3.Row
            links=shared_game_links(conn)
            rows=[dict(row) for row in conn.execute("SELECT * FROM games WHERE game_date >= '2026-12-09' AND game_date < '2026-12-10' ORDER BY id")]
        rows_by_owner[owner]=rows
        result['records'][owner]=[{**{k:r.get(k) for k in ['id','game_date','entered_timezone','division','location','winner_score','loser_score']},'has_shared_link':bool(links.get(('games',r['id']))),'can_match':_match_details('games',r) is not None} for r in rows]
    for a in rows_by_owner['kyle']:
        for b in rows_by_owner['tyler']:
            da,db=_match_details('games',a),_match_details('games',b)
            result['comparisons'].append({'kyle_id':a['id'],'tyler_id':b['id'],'signature_matches':bool(da and db and da[0]==db[0]),'time_seconds_apart':abs((da[1]-db[1]).total_seconds()) if da and db else None,'locations_match':bool(da and db and da[2]==db[2]),'signature_a':str(da[0]) if da else None,'signature_b':str(db[0]) if db else None})
    selections={'combined':(site_path,[dict(owner='tyler',enabled=True,number=2,account_id=account_id)]),'combined_from_tyler':(tyler_path,[dict(owner='kyle',enabled=True,number=1,account_id=None)])}
    result['snapshots']={}
    for label,(own,sources) in selections.items():
        snapshot=build_stats_view(str(site_path),str(own),sources)
        try:
            with closing(sqlite3.connect(snapshot)) as conn:
                result['snapshots'][label]=conn.execute("SELECT count(*) FROM games WHERE game_date >= '2026-12-09' AND game_date < '2026-12-10'").fetchone()[0]
        finally:
            os.unlink(snapshot)
    if sharing:
        from itsdangerous import URLSafeSerializer
        from urllib.parse import urlencode
        from urllib.request import Request,urlopen
        signer=URLSafeSerializer(os.environ['SECRET_KEY'],salt='shared-stats-view-v1')
        result['live']={}
        for label,selection in {'combined':dict(base=None,sources=[account_id]),'combined_from_tyler':dict(base=account_id,sources=[None])}.items():
            query=urlencode(dict(year='All years',start_date='2026-12-09',end_date='2026-12-09',view=signer.dumps(selection)))
            with urlopen(Request('https://idynkydnk.pythonanywhere.com/api/doubles/games?'+query,headers={'Cache-Control':'no-cache'}),timeout=60) as response:
                games=json.load(response)['games']
            with urlopen(Request('https://idynkydnk.pythonanywhere.com/api/doubles/stats?'+query,headers={'Cache-Control':'no-cache'}),timeout=60) as response:
                stats=json.load(response)
            result['live'][label]={'games':len(games),'player_game_total':sum(r.get('games',0) for r in stats['stats']+stats.get('rare_stats',[]))}
    result['ok']=True
except Exception as error:
    result={'ok':False,'error_type':type(error).__name__}
fd=os.open(report,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
with os.fdopen(fd,'w') as out: json.dump(result,out)
time.sleep(600)
'''.replace('REPORT',repr(report)).replace('DEADLINE',repr(time.time()+600))
command=shlex.join(executable+['-c','import base64; exec(base64.b64decode('+repr(base64.b64encode(code.encode()).decode())+'))'])
endpoint='/always_on/'
try:
    task=api(endpoint,'POST',dict(command=command,description='Temporary Stats shared game verification',enabled='true'))
except HTTPError as error:
    if error.code != 403: raise
    endpoint='/schedule/'
    start=datetime.now(timezone.utc)+timedelta(minutes=2)
    task=api(endpoint,'POST',dict(command=command,description='Temporary Stats shared game verification',enabled='true',interval='daily',hour=start.hour,minute=start.minute))
print('Started server-side count check.',flush=True)
try:
    deadline=time.monotonic()+570
    while time.monotonic()<deadline:
        try: result=api('/files/path'+report)
        except HTTPError as error:
            if error.code!=404: raise
        else:
            print(json.dumps(result),flush=True)
            if not result.get('ok'): raise RuntimeError('Count inspection failed')
            break
        time.sleep(5)
    else: raise TimeoutError('Server count check timed out')
finally:
    api(endpoint+str(task['id'])+'/','DELETE')
    try: api('/files/path'+report,'DELETE')
    except HTTPError as error:
        if error.code!=404: raise
    print('Removed temporary count check.',flush=True)
