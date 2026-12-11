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
"""
            result=subprocess.run([sys.executable,'-c',script],env=dict(os.environ,EPG_DATA=tmp),capture_output=True,text=True,timeout=30)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)
