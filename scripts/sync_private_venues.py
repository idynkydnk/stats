"""Keep the private lookup index out of source control and published assets."""
import json
import os
from pathlib import Path
import re
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import uuid


def validate(raw):
    catalog = json.loads((Path(__file__).resolve().parents[1] / 'data/game_locations.json').read_text())
    names = {v['place'] for v in catalog['venues'] if v.get('lookupArea')}
    index = json.loads(raw)
    if not isinstance(index, dict) or any(
            not re.fullmatch('[0-9a-f]{64}', cell) or place not in names
            for cell, place in index.items()):
        raise ValueError('Invalid private venue index')


def main():
    raw = os.environ.get('STATS_VENUE_CELLS', '').strip().encode()
    if not raw:
        print('No private venue index supplied. Leaving hosted settings alone.')
        return
    validate(raw)
    username = os.environ['PA_USERNAME']
    if username.lower() != 'idynkydnk':
        raise ValueError('Unexpected hosting account')
    url = ('https://www.pythonanywhere.com/api/v0/user/' + username +
           '/files/path/home/Idynkydnk/stats/private_data/venue_cells.json')
    headers = {'Authorization': 'Token ' + os.environ['PA_API_TOKEN']}

    def read():
        try:
            with urlopen(Request(url, headers=headers), timeout=30) as response:
                return response.read()
        except HTTPError as exc:
            if exc.code != 404:
                raise
            return None

    if read() != raw:
        boundary = uuid.uuid4().hex
        body = (('--' + boundary + '\r\nContent-Disposition: form-data; name="content"; filename="index.json"'
                 '\r\nContent-Type: application/json\r\n\r\n').encode()
                + raw + ('\r\n--' + boundary + '--\r\n').encode())
        upload = Request(url, headers=headers, data=body)
        upload.add_header('Content-Type', 'multipart/form-data; boundary=' + boundary)
        with urlopen(upload, timeout=30) as response:
            response.read()
        if read() != raw:
            raise RuntimeError('Could not verify private venue settings')
    print('Verified private venue settings.')


if __name__ == '__main__':
    main()
