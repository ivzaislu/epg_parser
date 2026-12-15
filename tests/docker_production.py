"""Run against the same volume after the synthetic smoke test."""
import gzip
import json
import time
from urllib.request import urlopen
from xml.etree import ElementTree as ET

BASE='http://127.0.0.1:8000'
def get(path):
    with urlopen(BASE+path,timeout=5) as r: return r.read()
for _ in range(60):
    try:
        sources=json.loads(get('/api/sources'))
        if all(s['id']!='demo' for s in sources): break
    except OSError: pass
    time.sleep(2)
else: raise AssertionError('Production server still advertises demo')
assert json.loads(get('/api/channels'))==[]
assert json.loads(get('/api/picons'))['total']==0
assert not ET.fromstring(get('/epg.xml')).findall('channel')
assert not ET.fromstring(gzip.decompress(get('/epg.xml.gz'))).findall('programme')
assert 'demo' not in json.loads(get('/api/status'))['sources']
assert b'data-source="demo"' not in get('/')
assert {'yandex','tricolor','ostwest'} <= {s['id'] for s in sources}
ostwest=next(s for s in sources if s['id']=='ostwest')
assert ostwest['catalogue_mode']=='single' and not ostwest['config']['enabled']
home=get('/')
assert b'data-module="yandex" aria-pressed="true"' in home
assert b'data-module="tricolor"' in home
assert b'data-module="demo"' not in home
print('Production restart smoke test passed')
