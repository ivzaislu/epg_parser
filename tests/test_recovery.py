import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from datetime import datetime,timedelta,timezone
from core.recovery import Recovery,RETRY_MINUTES
from core.registry import due_sources
from core.store import Store


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store=Store(Path(tmp.name)/'db')
        self.recovery=Recovery(self.store)
        self.now=datetime.now(timezone.utc)
        self.registry={'yandex':None,'tricolor':None}
        self.cfg={'sources':{name:{'enabled':True,'interval_hours':48} for name in self.registry}}
        self.stats={name:{'last_run':self.now.isoformat()} for name in self.registry}

    def due(self,now):
        return due_sources(self.cfg,self.registry,self.stats,now,self.recovery.all())

    def test_persistent_backoff_and_limit(self):
        now=self.now
        for minutes in RETRY_MINUTES:
            row=self.recovery.fail('yandex','timeout',temporary=True,now=now)
            self.assertFalse(row['blocked'])
            self.assertEqual(row['retry_at'],(now+timedelta(minutes=minutes)).isoformat())
            self.recovery=Recovery(Store(self.store.path))
            self.assertNotIn('yandex',self.due(now+timedelta(minutes=minutes,seconds=-1)))
            now+=timedelta(minutes=minutes)
            self.assertIn('yandex',self.due(now))
        row=self.recovery.fail('yandex','timeout',temporary=True,now=now)
        self.assertTrue(row['blocked'])
        self.assertIsNone(row['retry_at'])
        self.assertNotIn('yandex',self.due(now+timedelta(days=30)))
        self.recovery.clear('yandex')
        self.assertIn('yandex',self.due(now+timedelta(days=30)))

    def test_protective_stop_and_disabled_source(self):
        self.recovery.fail('yandex','HTTP 429',temporary=False,now=self.now)
        self.assertNotIn('yandex',self.due(self.now+timedelta(days=3)))
        self.assertIn('tricolor',self.due(self.now+timedelta(days=3)))
        self.recovery.fail('tricolor','timeout',temporary=True,now=self.now)
        self.cfg['sources']['tricolor']['enabled']=False
        self.assertEqual(self.due(self.now+timedelta(days=3)),[])
        self.assertTrue(self.recovery.fail('yandex','timeout',temporary=True,now=self.now)['blocked'])

    def test_collection_resume_preserves_saved_days(self):
        with tempfile.TemporaryDirectory() as tmp:
            script="""
import main
from datetime import datetime,timezone
from unittest.mock import Mock
from core.models import Channel,Programme,TransientNetworkError,StopSource
cfg={'enabled':True,'region':'213','timezone':'Europe/Moscow','days_forward':2,'interval_hours':48,'all_channels':True}
ch=Channel('29','Test','https://tv.yandex.ru/channel/test-29')
calls=[]; failure=TransientNetworkError('ReadTimeout')
class Source:
    all_channels=True
    test_channel_limit=1
    def __init__(self,cfg): pass
    def collection_candidates(self): return [ch]
    def close(self): pass
    def schedule(self,channel,day):
        calls.append(day)
        if failure and len(calls)>1: raise failure
        return [Programme(datetime.combine(day,datetime.min.time(),timezone.utc),'Test')]
main.REGISTRY={'yandex':(Mock(Source=Source),{})}
main.settings=lambda: {'sources':{'yandex':cfg}}
def run(manual=False,target=None):
    main.lock.acquire()
    main.collect(['yandex'],target,manual)
run()
assert len(calls)==2,calls
first=calls[0]
assert main.recovery.all()['yandex']['attempts']==1
assert main.progress.diagnostics('yandex',cfg)[0]['status']=='interrupted'
failure=None; calls.clear()
run()
assert len(calls)==2 and first not in calls,calls
assert main.state['sources']['yandex']['reused']==1
assert main.recovery.all()=={}
failure=StopSource('HTTP 429'); calls[:]=[first]
run(target='29')
assert main.recovery.all()['yandex']['blocked']
failure=None
run(manual=True)
assert main.recovery.all()=={}
"""
            result=subprocess.run([sys.executable,'-c',script],env=dict(os.environ,EPG_DATA=tmp,EPG_TEST_MODE='1'),capture_output=True,text=True,timeout=30)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)
