"""Publish the approved stats correction at the existing flyer link."""
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import sys
import time
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
import uuid

SHARE_ID = 'uDEex_nrb-Ag'
ROOT = Path('/home/Idynkydnk/stats')


def apply_on_host(prefix, image_url, digest, deadline):
    if not re.fullmatch(r'/home/Idynkydnk/\.stats-flyer-replace-[a-f0-9]{32}', prefix):
        raise ValueError('Invalid replacement destination')
    if not time.time() < deadline <= time.time() + 905:
        return
    try:
        claim = os.open(prefix + '-claimed', os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        return
    os.close(claim)
    result = dict(ok=False, share_id=SHARE_ID)
    try:
        expected_url = '/static/email_images/' + SHARE_ID + '-corrected-' + digest[:12] + '.png'
        if image_url != expected_url or not re.fullmatch('[a-f0-9]{64}', digest):
            raise ValueError('Unexpected image destination')
        picture = ROOT / image_url.lstrip('/')
        if hashlib.sha256(picture.read_bytes()).hexdigest() != digest:
            raise ValueError('Uploaded image verification failed')
        before = json.loads(Path(prefix + '-before.json').read_text())
        if before.get('share_id') != SHARE_ID:
            raise ValueError('Unexpected flyer')
        os.chdir(ROOT)
        sys.path.insert(0, str(ROOT))
        from ai_auto_send_daemon import _load_missing_env_from_wsgi
        _load_missing_env_from_wsgi()
        import flyer_functions as flyers
        from ai_library import library_lock
        from email_content import _image_labels_for_players, _refresh_flyer_stats
        from private_accounts import ai_account_context
        from stats import app, _stats_db_path
        with ai_account_context(app, _stats_db_path(), before['username']):
            with library_lock():
                current = flyers.get_flyer_page(SHARE_ID)
                if current != before:
                    raise ValueError('Flyer changed since review; left it unchanged')
                scene = _refresh_flyer_stats(
                    before['scene_prompt'], before['players'], before['game_type'],
                    _image_labels_for_players(before['players']), before['season_id'], before['game_name'],
                )
                changed = flyers.update_flyer_page(
                    SHARE_ID, flyer_image_url=image_url, flyer_image_error='', scene_prompt=scene,
                )
                allowed = {'flyer_image_url', 'flyer_image_error', 'scene_prompt'}
                if any(changed.get(key) != value for key, value in before.items() if key not in allowed):
                    raise AssertionError('Flyer details were not preserved')
                if flyers.get_flyer_page(SHARE_ID) != changed:
                    raise AssertionError('Saved flyer readback differs')
        result.update(ok=True, image_url=image_url, image_sha256=digest,
                      details_preserved=True, stats_refreshed=True)
    except Exception as error:
        result.update(error_type=type(error).__name__)
        if isinstance(error, (ValueError, AssertionError)):
            result['error'] = str(error)
    report = Path(prefix + '-report.json')
    report.write_text(json.dumps(result))
    report.chmod(0o600)
    while time.time() < deadline:
        time.sleep(5)


def main():
    if not os.environ.get('GITHUB_ACTIONS'):
        raise SystemExit('Run through the approved replacement workflow.')
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
    from install_passkeys_cloud import python_command
    domain = os.environ['PA_DOMAIN']
    if domain != 'idynkydnk.pythonanywhere.com':
        raise ValueError('Unexpected website')
    base = 'https://www.pythonanywhere.com/api/v0/user/' + os.environ['PA_USERNAME']
    headers = {'Authorization': 'Token ' + os.environ['PA_API_TOKEN']}

    def api(path, method='GET', fields=None, raw=None, binary=False):
        data, request_headers = None, dict(headers)
        if raw is not None:
            boundary = uuid.uuid4().hex
            data = (('--' + boundary + '\r\nContent-Disposition: form-data; name="content"; filename="upload"'
                     '\r\nContent-Type: application/octet-stream\r\n\r\n').encode()
                    + raw + ('\r\n--' + boundary + '--\r\n').encode())
            request_headers['Content-Type'] = 'multipart/form-data; boundary=' + boundary
        elif fields is not None:
            data = urlencode(fields).encode()
        with urlopen(Request(base + path, data=data, method=method, headers=request_headers), timeout=60) as response:
            body = response.read()
        return body if binary else json.loads(body) if body else None

    local = Path(__file__).resolve().parent
    image = (local / 'corrected.png').read_bytes()
    digest = hashlib.sha256(image).hexdigest()
    image_url = '/static/email_images/' + SHARE_ID + '-corrected-' + digest[:12] + '.png'
    image_path = str(ROOT / image_url.lstrip('/'))
    before = json.loads((local / 'before.json').read_text())
    metadata_path = str(ROOT / 'static/flyers' / (SHARE_ID + '.json'))
    current = api('/files/path' + metadata_path)
    if current.get('flyer_image_url') == image_url:
        if hashlib.sha256(api('/files/path' + image_path, binary=True)).hexdigest() != digest:
            raise ValueError('Existing correction does not match approved image')
        print('Approved correction is already published at the same flyer link.')
        return
    if current != before:
        raise ValueError('Flyer changed since review; no files replaced')
    prefix = '/home/Idynkydnk/.stats-flyer-replace-' + uuid.uuid4().hex
    deadline = time.time() + 900
    task = None
    endpoint = '/always_on/'
    try:
        api('/files/path' + image_path, 'POST', raw=image, binary=True)
        api('/files/path' + prefix + '.py', 'POST', raw=Path(__file__).read_bytes(), binary=True)
        api('/files/path' + prefix + '-before.json', 'POST', raw=(local / 'before.json').read_bytes(), binary=True)
        if hashlib.sha256(api('/files/path' + image_path, binary=True)).hexdigest() != digest:
            raise ValueError('Uploaded image does not match approved image')
        executable, _ = python_command(api('/webapps/' + domain + '/'))
        command = shlex.join(executable + [prefix + '.py', '--apply', prefix, image_url, digest, str(deadline)])
        fields = dict(command=command, description='Replace approved Brad flyer picture at existing link', enabled='true')
        try:
            task = api(endpoint, 'POST', fields=fields)
        except HTTPError as error:
            if error.code != 403:
                raise
            endpoint = '/schedule/'
            start = datetime.now(timezone.utc) + timedelta(minutes=2)
            task = api(endpoint, 'POST', fields=dict(fields, interval='daily', hour=start.hour, minute=start.minute))
        print('Started temporary flyer replacement task:', task['id'], flush=True)
        while time.time() < deadline - 60:
            try:
                result = api('/files/path' + prefix + '-report.json')
                break
            except HTTPError as error:
                if error.code != 404:
                    raise
            time.sleep(10)
        else:
            raise TimeoutError('Replacement did not complete before deadline')
        print(json.dumps(result), flush=True)
        if not result['ok']:
            raise RuntimeError('Flyer replacement failed')
        saved = api('/files/path' + metadata_path)
        if saved['flyer_image_url'] != image_url:
            raise ValueError('Published image URL differs')
        allowed = {'flyer_image_url', 'flyer_image_error', 'scene_prompt'}
        if any(saved.get(key) != value for key, value in before.items() if key not in allowed):
            raise ValueError('Published event details differ')
        with urlopen('https://' + domain + image_url, timeout=60) as response:
            if hashlib.sha256(response.read()).hexdigest() != digest:
                raise ValueError('Public image differs from approved correction')
        with urlopen('https://' + domain + '/flyer/' + SHARE_ID + '/', timeout=60) as response:
            if image_url not in response.read().decode():
                raise ValueError('Existing flyer page does not show the replacement')
        print('Verified corrected image and unchanged flyer link.', flush=True)
    finally:
        if task:
            api(endpoint + str(task['id']) + '/', 'DELETE')
        for suffix in ('.py', '-before.json', '-claimed', '-report.json'):
            try:
                api('/files/path' + prefix + suffix, 'DELETE')
            except HTTPError as error:
                if error.code != 404:
                    raise
        print('Removed temporary replacement task and helper files.', flush=True)


if __name__ == '__main__':
    if len(sys.argv) == 6 and sys.argv[1] == '--apply':
        apply_on_host(sys.argv[2], sys.argv[3], sys.argv[4], float(sys.argv[5]))
    else:
        main()
