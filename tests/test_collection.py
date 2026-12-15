import os
import subprocess
import sys
import tempfile
import unittest

class CollectionTests(unittest.TestCase):
    def test_channel_skip_preserves_cache_and_continues(self):
        # Isolate application initialization and its SQLite volume.
        with tempfile.TemporaryDirectory() as tmp:
            script = """
import main
from datetime import datetime, timedelta, timezone
from core.models import Channel, Programme, ChannelUnavailable, ScheduleUnavailable, ScheduleNotPublished, StopSource
from unittest.mock import Mock
from zoneinfo import ZoneInfo
day = datetime.now(ZoneInfo('UTC')).date()
cfg = {'enabled':True,'timezone':'UTC','days_forward':2,'interval_hours':6}
channels = [Channel('1','A'),Channel('2','B'),Channel('3','C')]
calls = []
class TestSource:
    def __init__(self,cfg): pass
    def channels(self): return channels
    def close(self): pass
    def schedule(self,ch,d):
        calls.append((ch.id,d))
        if ch.id=='1': raise ChannelUnavailable('regional home')
        if ch.id=='2' and d==day: raise ScheduleNotPublished('empty splash')
        if ch.id=='2' and d==day+timedelta(days=1): raise ScheduleUnavailable('404')
        return [Programme(datetime.combine(d,datetime.min.time(),timezone.utc),'Test')]
main.REGISTRY={'test':(Mock(Source=TestSource),{})}
main.settings=lambda: {'sources':{'test':cfg}}
main.store.put('test',channels[0],day,[Programme(datetime.combine(day,datetime.min.time(),timezone.utc),'Cached')])
main.store.put('test',channels[1],day,[Programme(datetime.combine(day,datetime.min.time(),timezone.utc),'Cached day')])
main.lock.acquire()
main.collect(['test'])
s=main.state['sources']['test']
assert (s['expected'],s['success'],s['skipped'],s['skipped_unrequested'],s['errors'])==(9,4,5,2,0),s
assert (s['channels_with_data'],s['completed_channels'],s['skipped_channels'])==(2,1,1),s
assert s['last_success'] is None,s
assert len([c for c in calls if c[0]=='1'])==1,calls
assert len([c for c in calls if c[0]=='3'])==3,calls
assert any(r[0]=='test.1' and r[3]=='Cached' for r in main.store.snapshot()[1])
assert any(r[0]=='test.2' and r[3]=='Cached day' for r in main.store.snapshot()[1])
assert (s['missing_schedule_days'],s['unavailable_schedule_days'])==(1,1),s
assert main.quality.history('test')[0]['skipped']==5
assert main.quality.history('test')[0]['missing_schedule_days']==1
results={r['id']:r for r in main.progress.diagnostics('test',cfg)}
assert results['1']['status']=='region_unavailable',results
assert results['1']['unattempted']==2
assert results['2']['status']=='partial'
assert results['2']['days'][day.isoformat()]['kind']=='not_published'
assert results['2']['days'][(day+timedelta(days=1)).isoformat()]['kind']=='unavailable'
assert results['3']['status']=='complete'
assert main.quality.history('test')[0]['channel_results']['1']['status']=='region_unavailable'
"""
            result=subprocess.run([sys.executable,'-c',script],env=dict(os.environ,EPG_DATA=tmp,EPG_TEST_MODE='1'),capture_output=True,text=True,timeout=30)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)

    def test_storage_error_stops_requests_and_pauses(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = """
import main, sqlite3
from unittest.mock import Mock
from core.models import Channel, Programme
from datetime import datetime, timezone
cfg={'enabled':True,'timezone':'UTC','days_forward':2,'interval_hours':6}
calls=[]
class TestSource:
    def __init__(self,cfg): pass
    def channels(self): return [Channel('1','A'),Channel('2','B')]
    def close(self): pass
    def schedule(self,ch,d):
        calls.append((ch.id,d))
        return [Programme(datetime.now(timezone.utc),'Test')]
main.REGISTRY={'test':(Mock(Source=TestSource),{})}
main.settings=lambda: {'sources':{'test':cfg}}
main.store.put=Mock(side_effect=sqlite3.OperationalError('database or disk is full'))
main.lock.acquire()
main.collect(['test'])
assert len(calls)==1,calls
assert main.paused.is_set()
assert not main.state['running']
assert main.state['errors']==1,main.state
assert main.state['sources']['test']['success']==0
assert main.progress.diagnostics('test',cfg)[0]['status']=='interrupted'
assert main.launch(['test']) is False
"""
            result=subprocess.run([sys.executable,'-c',script],env=dict(os.environ,EPG_DATA=tmp,EPG_TEST_MODE='1'),capture_output=True,text=True,timeout=30)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)

    def test_disk_reserve_prevents_network_calls(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = """
import main
from unittest.mock import Mock
from collections import namedtuple
usage=namedtuple('Usage','total used free')
main.shutil.disk_usage=lambda path: usage(1024**3,1024**3-1024,1024)
factory=Mock()
main.REGISTRY={'test':(Mock(Source=factory),{})}
main.settings=lambda: {'min_free_mb':500,'sources':{'test':{'enabled':True}}}
main.lock.acquire()
main.collect(['test'])
factory.assert_not_called()
assert main.paused.is_set()
assert main.state['errors']==1
assert not main.state['running']
"""
            result=subprocess.run([sys.executable,'-c',script],env=dict(os.environ,EPG_DATA=tmp,EPG_TEST_MODE='1'),capture_output=True,text=True,timeout=30)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)

    def test_inline_picons_missing_only_and_cdn_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = """
import main, io
from PIL import Image
from unittest.mock import Mock
from core.models import Channel, Programme, StopSource
from datetime import datetime, timezone
cfg={'enabled':True,'authorized':True,'picons_authorized':True,'auto_picons':True,'timezone':'UTC','region':'213','days_forward':2,'interval_hours':6}
calls=[]; downloads=[]
buf=io.BytesIO(); Image.new('RGBA',(40,20),(0,0,255,255)).save(buf,format='PNG'); png=buf.getvalue()
class TestSource:
    delay=2; last=0
    def __init__(self,cfg): pass
    def channels(self): return [Channel(str(i),str(i)) for i in range(1,7)]
    def close(self): pass
    def schedule(self,ch,d):
        calls.append((ch.id,d))
        self.last_channel_logo='' if ch.id=='3' else 'https://avatars.mds.yandex.net/get-tv-channel-logos/'+ch.id
        return [Programme(datetime.combine(d,datetime.min.time(),timezone.utc),'Test')]
class TestCDN:
    def __init__(self,*args): pass
    def close(self): pass
    def fetch(self,url):
        downloads.append(url.rsplit('/',1)[1])
        if url.endswith('/5'): raise StopSource('CDN HTTP 403')
        return png
main.CDN=TestCDN
main.REGISTRY={'yandex':(Mock(Source=TestSource),{})}
main.settings=lambda: {'sources':{'yandex':cfg}}
main.picons.save('yandex.1',png,'auto')
main.picons.save('yandex.2',png,'manual')
main.lock.acquire(); main.collect(['yandex'])
s=main.state['sources']['yandex']
assert downloads==['4','5'],downloads
assert len(calls)==18,calls
assert (s['success'],s['errors'],s['picons_saved'],s['picons_existing'],s['picons_missing'],s['picons_errors'])==(18,0,1,2,1,1),s
assert s['picons_blocked']
assert main.picons.get('yandex.4')[1]=='auto'
assert main.picons.original_path('yandex.4','auto').read_bytes()==png
assert not main.picons.get('yandex.6')[0]
assert main.picons.get('yandex.2')[1]=='manual'
# Existing files, missing-logo cooldown and failed download cooldown.
downloads.clear(); calls.clear()
main.lock.acquire(); main.collect(['yandex'])
assert downloads==['6'],downloads
assert len(calls)==18,calls
assert main.state['sources']['yandex']['picons_deferred']==2
# Opt-out leaves EPG untouched and does not fetch another image.
cfg['auto_picons']=False
main.picons.remove('yandex.4')
downloads.clear()
main.lock.acquire(); main.collect(['yandex'])
assert downloads==[]
assert main.state['sources']['yandex']['success']==18
"""
            result=subprocess.run([sys.executable,'-c',script],env=dict(os.environ,EPG_DATA=tmp,EPG_TEST_MODE='1'),capture_output=True,text=True,timeout=30)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)

    def test_manual_picons_require_enabled_source_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = """
import main
from fastapi.testclient import TestClient
from unittest.mock import patch
cfg={'enabled':False,'auto_picons':False,'timezone':'UTC','region':'213'}
main.settings=lambda: {'sources':{'yandex':cfg}}
client=TestClient(main.app)
r=client.post('/api/picons/update',json={'limit':5})
assert r.status_code==409,r.text
# Isolate only worker launch, without replacing threading.Thread globally
# (the test client itself needs real threads).
import types
real_threading=main.threading
from unittest.mock import Mock
worker=Mock()
main.threading=types.SimpleNamespace(Thread=Mock(return_value=worker))
try:
    cfg['enabled']=True
    r=client.post('/api/picons/update',json={'limit':5})
    assert r.status_code==200,r.text
    worker.start.assert_called_once()
    main.lock.release()
    main.picon_state['running']=False
    r=client.post('/api/picons/update',json={'names_only':True})
    assert r.status_code==200,r.text
    main.lock.release()
finally:
    main.threading=real_threading
"""
            result=subprocess.run([sys.executable,'-c',script],env=dict(os.environ,EPG_DATA=tmp,EPG_TEST_MODE='1'),capture_output=True,text=True,timeout=30)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)

    def test_refresh_catalogues_without_schedule_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = """
import main
from fastapi.testclient import TestClient
from unittest.mock import Mock,patch
from core.models import Channel
cfg=main.settings()
for name in ('yandex','tricolor'):
    cfg['sources'][name]['enabled']=True
main.settings=lambda:cfg
client=TestClient(main.app)
for name in ('yandex','tricolor'):
    module,meta=main.REGISTRY[name]
    ch=Channel('29','Test','https://tv.yandex.ru/channel/test-29') if name=='yandex' else Channel('1_test','Test','https://www.tricolor.ru/channels/test/')
    adapter=Mock()
    adapter.collection_candidates.return_value=[ch]
    adapter.channels.return_value=[ch]
    initial=client.get('/api/catalogues/'+name).json()
    assert initial['origin']=='bundled',initial['origin']
    assert initial['count']==(670 if name=='yandex' else 299),initial['count']
    with patch.object(module,'Source',return_value=adapter):
        result=client.post('/api/catalogues/'+name+'/refresh')
        assert result.status_code==200,result.text
        assert result.json()['count']==(670 if name=='yandex' else 300),result.text
        adapter.schedule.assert_not_called()
        adapter.close.assert_called_once()
    assert ch.id in {row['id'] for row in client.get('/api/catalogues/'+name+'/download').json()['channels']}
with main.store.db() as db:
    assert db.execute('SELECT COUNT(*) FROM programmes').fetchone()[0]==0
"""
            result=subprocess.run([sys.executable,'-c',script],env=dict(os.environ,EPG_DATA=tmp,EPG_TEST_MODE='1'),capture_output=True,text=True,timeout=30)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)

    def test_catalogue_export_reflects_collected_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = """
import main
from datetime import datetime,timezone
from fastapi.testclient import TestClient
from core.models import Channel,Programme
now=datetime.now(timezone.utc)
ch=Channel('29','Confirmed 2x2',logo='https://avatars.mds.yandex.net/logo',name_verified=True)
main.store.put('yandex',ch,now.date(),[Programme(now,'Test')])
client=TestClient(main.app)
data=client.get('/api/catalogues/yandex/download').json()
assert data['count']==670,data['count']
row=next(row for row in data['channels'] if row['id']=='29')
assert row['name']==ch.name and row['logo']==ch.logo and row['name_verified'],row
assert row['url']=='https://tv.yandex.ru/channel/2x2-29',row
summary=client.get('/api/catalogues/yandex?summary=true').json()
assert summary['verified_names']==494 and summary['logos']==482,summary
assert 'channels' not in summary
assert main.catalogues.get('yandex',main.settings()['sources']['yandex'])['channels']==[]
"""
            result=subprocess.run([sys.executable,'-c',script],env=dict(os.environ,EPG_DATA=tmp,EPG_TEST_MODE='1'),capture_output=True,text=True,timeout=30)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)

    def test_export_only_local_channel_icons(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = """
import main, io, gzip
from PIL import Image
from datetime import datetime, timezone
from core.models import Channel, Programme
from fastapi.testclient import TestClient
from xml.etree import ElementTree as ET
now=datetime.now(timezone.utc)
remote='https://avatars.mds.yandex.net/get-tv-channel-logos/test/orig'
for cid in ('1','2'):
    main.store.put('demo',Channel(cid,'Test '+cid,logo=remote),now.date(),
                   [Programme(now,'Test',image='https://example.org/programme.png')])
b=io.BytesIO()
Image.new('RGBA',(40,20),(255,0,0,255)).save(b,format='PNG')
main.picons.save('demo.1',b.getvalue(),'auto')
client=TestClient(main.app)
root=ET.fromstring(client.get('/epg.xml').content)
icon=root.find("channel[@id='demo.1']/icon").get('src')
assert icon.startswith('http://testserver/picons/demo.1.png?v='),icon
assert root.find("channel[@id='demo.2']/icon") is None
assert root.find('programme/icon').get('src')=='https://example.org/programme.png'
assert Image.open(io.BytesIO(client.get(icon).content)).size==(256,256)
assert client.get(icon).content==main.picon_output.render(main.picons.path('demo.1','auto'))
assert ET.fromstring(gzip.decompress(client.get('/epg.xml.gz').content)).find("channel[@id='demo.1']/icon").get('src')==icon
for bad in ('ftp://host','https://user:pass@host','https://host:99999','https://host/?x=1','https://host/#frag'):
    assert client.put('/api/export',json={'base_url':bad}).status_code==400,bad
assert client.put('/api/export',json={'base_url':'https://epg.example.org/prefix/'}).status_code==200
assert main.settings()['export_base_url']=='https://epg.example.org/prefix'
assert ET.fromstring(client.get('/epg.xml').content).find("channel[@id='demo.1']/icon").get('src').startswith('https://epg.example.org/prefix/picons/demo.1.png?v=')
main.picons.remove('demo.1')
assert ET.fromstring(client.get('/epg.xml').content).find("channel[@id='demo.1']/icon") is None
"""
            result=subprocess.run([sys.executable,'-c',script],env=dict(os.environ,EPG_DATA=tmp,EPG_TEST_MODE='1'),capture_output=True,text=True,timeout=30)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)

    def test_production_cleanup_preserves_real_channels(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = """
import os, json, io
from pathlib import Path
from datetime import datetime, timezone
from PIL import Image
from core.store import Store
from core.picons import Picons
from core.models import Channel, Programme
from core.quality import Quality
from core.progress import Progress
root=Path(os.environ['EPG_DATA'])
store=Store(root/'epg.sqlite')
picons=Picons(store,root/'picons')
now=datetime.now(timezone.utc)
for source in ('demo','yandex'):
    store.put(source,Channel('1',source),now.date(),[Programme(now,'Test')])
    picons.record(source+'.1','scope','saved')
b=io.BytesIO()
Image.new('RGBA',(40,20),(0,0,255,255)).save(b,format='PNG')
for source in ('demo','yandex'):
    picons.save(source+'.1',b.getvalue())
(root/'config.json').write_text(json.dumps({'sources':{'demo':{'enabled':True},'yandex':{'enabled':True,'authorized':True,'region':'47'}}}))
import main
assert 'demo' not in main.REGISTRY
assert 'demo' not in main.settings()['sources']
assert main.settings()['sources']['yandex']['region']=='47'
with main.store.db() as db:
    for table,column in [('channels','id'),('programmes','channel'),('schedule_updates','channel'),('picon_attempts','channel'),('picon_processing','channel')]:
        assert db.execute('SELECT '+column+' FROM '+table).fetchall()==[('yandex.1',)],table
assert not main.picons.path('demo.1','manual').exists()
assert not main.picons.original_path('demo.1','manual').exists()
assert not main.picons.layer_path('demo.1','manual').exists()
assert main.picons.path('yandex.1','manual').exists()
assert main.picons.original_path('yandex.1','manual').exists()
assert main.picons.layer_path('yandex.1','manual').exists()
from fastapi.testclient import TestClient
from xml.etree import ElementTree as ET
client=TestClient(main.app)
assert [c['id'] for c in client.get('/api/channels').json()]==['yandex.1']
assert [c.get('id') for c in ET.fromstring(client.get('/epg.xml').content).findall('channel')]==['yandex.1']
"""
            result=subprocess.run([sys.executable,'-c',script],env=dict(os.environ,EPG_DATA=tmp,EPG_TEST_MODE='0'),capture_output=True,text=True,timeout=30)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)

    def test_targeted_regional_refresh_and_normal_collection(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = """
import main
from datetime import datetime, timezone
from core.models import Channel, Programme
from unittest.mock import Mock
cfg={'enabled':True,'authorized':True,'timezone':'Europe/Moscow','region':'213','days_forward':1,'interval_hours':6}
calls=[]; discoveries=[]
class Source:
    all_channels=True; test_channel_limit=1
    def __init__(self,cfg): self.region=cfg['region']
    def collection_candidates(self):
        discoveries.append(self.region)
        return [Channel('764','Test','https://tv.yandex.ru/channel/dzerjinsk-tv-764'),Channel('2','Other','https://tv.yandex.ru/channel/other-2')]
    def schedule(self,ch,d):
        calls.append((ch.id,self.region))
        return [Programme(datetime.combine(d,datetime.min.time(),self.zone),'Test')]
    def close(self): pass
main.REGISTRY={'yandex':(Mock(Source=Source),{})}
main.settings=lambda: {'sources':{'yandex':cfg}}
main.regions.set('764',{'region':'47','timezone':'Europe/Moscow','url':'https://tv.yandex.ru/47/channel/dzerjinsk-tv-764'})
main.lock.acquire(); main.collect(['yandex'],'764')
assert calls==[('764','47')]*2,calls
assert not discoveries,discoveries
assert main.progress.diagnostics('yandex',{**cfg,'region':'47'})[0]['status']=='complete'
assert not main.quality.history('yandex')
calls.clear()
main.lock.acquire(); main.collect(['yandex'])
assert calls==[('2','213')]*2,calls
assert discoveries==['213']
main.regions.set('2',{'excluded':True})
calls.clear()
main.lock.acquire(); main.collect(['yandex'])
assert not calls,calls
"""
            result=subprocess.run([sys.executable,'-c',script],env=dict(os.environ,EPG_DATA=tmp,EPG_TEST_MODE='1'),capture_output=True,text=True,timeout=30)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)

    def test_retry_saved_paths_uses_cache_and_avoids_catalogue(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = """
import main
from datetime import datetime, timedelta, timezone
from core.models import Channel, Programme
from core.progress import collection_scope
from unittest.mock import Mock
from zoneinfo import ZoneInfo
cfg={'enabled':True,'authorized':True,'timezone':'Europe/Moscow','region':'213','days_forward':2,'interval_hours':6}
day=datetime.now(ZoneInfo(cfg['timezone'])).date()
ch=Channel('1','Test','https://tv.yandex.ru/channel/test-1',name_verified=True)
main.store.put('yandex',ch,day,[Programme(datetime.combine(day,datetime.min.time(),ZoneInfo(cfg['timezone'])),'Cached')],cache_scope=collection_scope(cfg))
main.progress.save_diagnostic('yandex',cfg,ch,{'status':'partial','days':{}})
calls=[]
class Source:
    all_channels=False;test_channel_limit=50
    def __init__(self,cfg): self.region=cfg['region']
    def collection_candidates(self): raise AssertionError('No catalogue request')
    def schedule(self,ch,d):
        calls.append((ch.id,d))
        return [Programme(datetime.combine(d,datetime.min.time(),self.zone),'Test')]
    def close(self): pass
main.REGISTRY={'yandex':(Mock(Source=Source),{})}
main.settings=lambda: {'sources':{'yandex':cfg}}
main.lock.acquire();main.collect(['yandex'],['1'])
assert calls==[('1',day-timedelta(days=1)),('1',day+timedelta(days=1))],calls
r=main.progress.diagnostics('yandex',cfg)[0]
assert r['status']=='complete' and r['reused']==1,r
assert not main.quality.history('yandex')
"""
            result=subprocess.run([sys.executable,'-c',script],env=dict(os.environ,EPG_DATA=tmp,EPG_TEST_MODE='1'),capture_output=True,text=True,timeout=30)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)

    def test_tricolor_picon_backfill_without_epg_requests(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = """
import main,io
from datetime import datetime,timezone
from PIL import Image
from unittest.mock import Mock
from core.models import Channel,Programme
cfg={'enabled':True,'authorized':True,'picons_authorized':True,'timezone':'Europe/Moscow','delay':3}
main.settings=lambda: {'sources':{'tricolor':cfg}}
now=datetime.now(timezone.utc)
for i in ('1','2','3'):
    main.store.put('tricolor',Channel(i+'_test','Test',logo='https://www.tricolor.ru/upload/'+i+'.png',name_verified=True),now.date(),[Programme(now,'Test')])
out=io.BytesIO()
Image.new('RGBA',(60,30),'blue').save(out,format='PNG')
raw=out.getvalue()
main.picons.save('tricolor.1_test',raw,'manual')
main.picons.save('tricolor.2_test',raw,'auto')
calls=[]
class TestSource:
    def __init__(self,cfg): pass
    def channels(self): raise AssertionError('No EPG request')
    def close(self): pass
class TestCDN:
    def __init__(self,agent,wait,**kw): assert kw=={'hosts':{'www.tricolor.ru'},'require_robots':True}
    def fetch(self,url): calls.append(url); return raw
    def close(self): pass
main.REGISTRY={'tricolor':(Mock(Source=TestSource),{})}
main.CDN=TestCDN
main.picon_state.update(selected=0,done=0,saved=0,missing=0,errors=0,recognized=0,running=True)
main.lock.acquire();main.collect_tricolor_picons(cfg,168,50)
assert calls==['https://www.tricolor.ru/upload/3.png'],calls
assert main.picons.original_path('tricolor.3_test','auto').read_bytes()==raw
assert Image.open(main.picons.path('tricolor.3_test','auto')).size==(400,240)
assert main.picons.get('tricolor.1_test')[1]=='manual'
main.lock.acquire();main.collect_tricolor_picons(cfg,168,50)
assert len(calls)==1,calls
"""
            result=subprocess.run([sys.executable,'-c',script],env=dict(os.environ,EPG_DATA=tmp,EPG_TEST_MODE='1'),capture_output=True,text=True,timeout=30)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)

    def test_independent_export_constructor_and_persistence(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = """
import json,gzip,io,os
from pathlib import Path
config=Path(os.environ['EPG_DATA'])/'config.json'
config.write_text(json.dumps({'sources':{'dzen':{'enabled':True,'authorized':True,'browser_mode':True}},'export_selection':{'dzen':{'mode':'all','channels':{}}}}))
import main
assert 'dzen' not in main.REGISTRY
assert 'dzen' not in main.settings()['sources']
assert 'dzen' not in json.loads(config.read_text())['export_selection']
from datetime import datetime,timezone
from PIL import Image
from core.models import Channel,Programme
from fastapi.testclient import TestClient
from xml.etree import ElementTree as ET
now=datetime.now(timezone.utc)
cfg=main.settings()
for source in ('yandex','tricolor'):
    cfg['sources'][source].update(enabled=True,authorized=True)
main.save(cfg)
for source,ids in [('yandex',('1','2')),('tricolor',('1_test',)),('dzen',('165',))]:
    for cid in ids: main.store.put(source,Channel(cid,source+' '+cid),now.date(),[Programme(now,'Test')])
client=TestClient(main.app)
def ids():
    root=ET.fromstring(client.get('/epg.xml').content)
    zipped=ET.fromstring(gzip.decompress(client.get('/epg.xml.gz').content))
    ch={r.get('id') for r in root.findall('channel')}
    assert {r.get('channel') for r in root.findall('programme')}==ch
    assert {r.get('id') for r in zipped.findall('channel')}==ch
    assert {r.get('channel') for r in zipped.findall('programme')}==ch
    assert client.get('/api/export').json()['channels']==len(ch)
    return ch
all_ids={'yandex.1','yandex.2','tricolor.1_test'}
assert ids()==all_ids
sel={'yandex':{'mode':'none','channels':{'yandex.2':True}},'tricolor':{'mode':'all','channels':{'tricolor.1_test':False}}}
r=client.put('/api/export/selection',json={'selection':sel})
assert r.status_code==200,r.text
assert ids()=={'yandex.2'}
assert len(client.get('/api/channels').json())==3
assert main.enabled()>={'yandex','tricolor'}
assert json.loads(main.CONFIG.read_text())['export_selection']==sel
# New channels inherit the source default, including none.
main.store.put('yandex',Channel('3','New'),now.date(),[Programme(now,'Test')])
main.store.put('tricolor',Channel('2_test','New'),now.date(),[Programme(now,'Test')])
assert ids()=={'yandex.2','tricolor.2_test'}
# Explicitly export saved data from a disabled collector.
cfg=main.settings();cfg['sources']['tricolor']['enabled']=False;main.save(cfg)
sel.pop('tricolor')
assert client.put('/api/export/selection',json={'selection':sel}).status_code==200
assert ids()=={'yandex.2'}
sel['tricolor']={'mode':'all','channels':{}}
assert client.put('/api/export/selection',json={'selection':sel}).status_code==200
assert ids()=={'yandex.2','tricolor.1_test','tricolor.2_test'}
assert 'tricolor.1_test' not in {r['id'] for r in client.get('/api/channels').json()}
# Retired source data remain stored but never appear in active interfaces or exports.
assert 'dzen.165' not in ids()
assert client.get('/api/programmes',params={'channel':'dzen.165'}).json()==[]
assert client.get('/picons/dzen.165.png').status_code==404
assert client.post('/api/picons/update',json={'source':'dzen'}).status_code==400
assert client.put('/api/export/selection',json={'selection':{'dzen':{'mode':'all'}}}).status_code==400
cfg=main.settings();cfg['sources']['tricolor']['enabled']=True;main.save(cfg)
# Reject invalid source, cross-source IDs and nonboolean values; no partial save.
for bad in ({'unknown':{'mode':'all'}},{'yandex':{'mode':'none','channels':{'dzen.165':True}}},{'yandex':{'mode':'none','channels':{'yandex.1':1}}}):
    assert client.put('/api/export/selection',json={'selection':bad}).status_code==400
assert json.loads(main.CONFIG.read_text())['export_selection']==sel
# Empty output is intentionally supported and does not delete database rows.
assert client.put('/api/export/selection',json={'selection':{s:{'mode':'none'} for s in main.REGISTRY}}).status_code==200
assert not ids()
with main.store.db() as db: assert db.execute('SELECT COUNT(*) FROM channels').fetchone()[0]==6
assert client.put('/api/export/selection',json={'selection':{}}).status_code==200
assert ids()=={'yandex.1','yandex.2','yandex.3','tricolor.1_test','tricolor.2_test'}
"""
            result=subprocess.run([sys.executable,'-c',script],env=dict(os.environ,EPG_DATA=tmp,EPG_TEST_MODE='0'),capture_output=True,text=True,timeout=30)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)


    def test_group_collection_opt_in_and_explicit_refresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = """
import main
from datetime import datetime,timedelta
from zoneinfo import ZoneInfo
from unittest.mock import Mock
from core.models import Channel,Programme
from core.progress import collection_scope
cfg={'enabled':True,'timezone':'Europe/Moscow','days_forward':1,'interval_hours':48,'region':'213'}
tcfg={k:v for k,v in cfg.items() if k!='region'}
calls=[]
ch=Channel('2','Reserve','https://tv.yandex.ru/channel/test-2')
p=Channel('1','Primary')
zone=ZoneInfo(cfg['timezone'])
today=datetime.now(zone).date()
def events(day): return [Programme(datetime.combine(day,datetime.min.time(),zone),'Test')]
for delta in (-1,0):
    day=today+timedelta(days=delta)
    main.store.put('tricolor',p,day,events(day),cache_scope=collection_scope(tcfg))
main.store.put('yandex',ch,today,events(today),cache_scope=collection_scope(cfg))
main.channel_groups.merge({'groups':[{'id':'tricolor.1','revision':0},{'id':'yandex.2','revision':0}],
                           'keep':'tricolor.1','priority':['tricolor.1','yandex.2']})
class Source:
    all_channels=True; test_channel_limit=1
    def __init__(self,cfg): self.region=cfg['region']; self.zone=zone
    def collection_candidates(self): return [ch]
    def schedule(self,channel,day):
        calls.append((channel.id,day))
        return events(day)
    def close(self): pass
main.REGISTRY={'yandex':(Mock(Source=Source),{'catalogue_mode':'independent'}),
               'tricolor':(Mock(),{'catalogue_mode':'grouped'})}
main.module_candidates=lambda *args: [ch]
main.regions.apply_verified_defaults=lambda *args: []
config={'sources':{'yandex':cfg,'tricolor':tcfg},
        'export_selection':{'yandex':{'mode':'none'}},'group_collection':True}
main.settings=lambda: config
main.lock.acquire();main.collect(['yandex'])
assert not calls,calls
assert main.state['sources']['yandex']['delegated_ids']=={'2':'tricolor.1'},main.state
assert not main.progress.diagnostics('yandex',cfg)
main.lock.acquire();main.collect(['yandex'],'2',True)
assert len(calls)==2,calls
calls.clear()
with main.store.db() as db:
    db.execute("DELETE FROM schedule_updates WHERE channel='tricolor.1' AND day=?",(today.isoformat(),))
    db.execute("DELETE FROM schedule_updates WHERE channel='yandex.2'")
main.lock.acquire();main.collect(['yandex'])
assert len(calls)==2,calls
assert main.state['sources']['yandex']['delegated_channels']==0,main.state
"""
            result=subprocess.run([sys.executable,'-c',script],env=dict(os.environ,EPG_DATA=tmp,EPG_TEST_MODE='1'),capture_output=True,text=True,timeout=30)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)


    def test_group_routing_preserves_old_ids_in_export_and_guide(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = """
import main,gzip
from datetime import datetime,timedelta,timezone
from core.models import Channel,Programme
from core.progress import collection_scope
from fastapi.testclient import TestClient
from xml.etree import ElementTree as ET
now=datetime.now(timezone.utc)
day=now.date()
cfg=main.settings()
for source in ('yandex','tricolor'):
    cfg['sources'][source].update(enabled=True,timezone='UTC')
main.save(cfg)
for source,cid,title in [('yandex','2','Reserve'),('tricolor','1','Primary')]:
    main.store.put(source,Channel(cid,source),day,[Programme(now,title,now+timedelta(hours=1))],
                   cache_scope=collection_scope(cfg['sources'][source]))
client=TestClient(main.app)
def feed():
    raw=client.get('/epg.xml').content
    assert raw==gzip.decompress(client.get('/epg.xml.gz').content)
    root=ET.fromstring(raw)
    return {p.get('channel'):p.find('title').text for p in root.findall('programme')}
assert feed()=={'yandex.2':'Reserve','tricolor.1':'Primary'}
main.channel_groups.merge({'groups':[{'id':'yandex.2','revision':0},{'id':'tricolor.1','revision':0}],
                           'keep':'yandex.2','priority':['tricolor.1','yandex.2']})
assert feed()=={'yandex.2':'Primary','tricolor.1':'Primary'}
assert client.get('/api/programmes',params={'channel':'yandex.2'}).json()[0]['title']=='Primary'
assert client.get('/api/guide',params={'day':day.isoformat(),'ids':'yandex.2'}).json()[0]['title']=='Primary'
assert client.put('/api/export/selection',json={'selection':{'tricolor':{'mode':'none'}}}).status_code==200
assert feed()=={'yandex.2':'Primary'}
cfg=main.settings();cfg['group_routing']=False;main.save(cfg)
assert feed()=={'yandex.2':'Reserve'}
assert client.get('/api/programmes',params={'channel':'yandex.2'}).json()[0]['title']=='Reserve'
"""
            result=subprocess.run([sys.executable,'-c',script],env=dict(os.environ,EPG_DATA=tmp,EPG_TEST_MODE='0'),capture_output=True,text=True,timeout=30)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)

    def test_idle_auto_merge_obeys_locks_and_uses_cached_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = """
import main
from datetime import datetime, timedelta, timezone
from core.models import Channel, Programme
from core.progress import collection_scope
from core.auto_merge import periodic_attempt,periodic_status
from unittest.mock import Mock
cfg={'auto_channel_merge':True,'min_free_mb':0,
     'sources':{s:{'enabled':True,'timezone':'UTC','interval_hours':48}
                for s in ('yandex','tricolor')}}
cfg['sources']['yandex']['region']='213'
main.settings=lambda:cfg
main.after_collection_group_audit=Mock()
main.REGISTRY={s:(Mock(Source=Mock(side_effect=AssertionError('network'))),{}) for s in cfg['sources']}
assert main.idle_auto_merge()=='no_fresh_data'
assert periodic_status(main.channel_groups) is None
assert periodic_attempt(main.channel_groups)['status']=='no_fresh_data'
main.lock.acquire()
try: assert main.idle_auto_merge()=='busy'
finally: main.lock.release()
main.paused.set()
assert main.idle_auto_merge()=='cancelled'
main.paused.clear()
now=datetime.now(timezone.utc)
for source in cfg['sources']:
    for delta in (-1,0):
        day=now.date()+timedelta(days=delta)
        start=datetime.combine(day,datetime.min.time(),timezone.utc)
        events=[Programme(start+timedelta(hours=i),f'Show {i}',start+timedelta(hours=i+1)) for i in range(24)]
        main.store.put(source,Channel('1','Same',name_verified=True),day,events,
                       cache_scope=collection_scope(cfg['sources'][source]))
main.recovery.all=Mock(return_value={'yandex':{'blocked':True}})
assert main.idle_auto_merge()=='recovery'
main.recovery.all=Mock(return_value={})
main.duplicate_scan_lock.acquire()
try: assert main.idle_auto_merge()=='busy'
finally: main.duplicate_scan_lock.release()
assert periodic_status(main.channel_groups) is None
assert main.idle_auto_merge()=='completed'
assert periodic_status(main.channel_groups)['merged']==1
assert periodic_attempt(main.channel_groups)['trigger']=='idle'
assert main.idle_auto_merge()=='cooldown'
assert not main.lock.locked()
assert all(not module.Source.called for module,_ in main.REGISTRY.values())
"""
            result=subprocess.run([sys.executable,'-c',script],env=dict(os.environ,EPG_DATA=tmp,EPG_TEST_MODE='1'),capture_output=True,text=True,timeout=30)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)
