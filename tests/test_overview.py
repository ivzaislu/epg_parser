import tempfile
import unittest
from pathlib import Path
from datetime import datetime,timedelta,timezone
from core.store import Store
from core.models import Channel,Programme
from core.overview import Overview

class OverviewTests(unittest.TestCase):
    def test_counts_match_snapshot_and_expire_at_cutoff(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=Store(Path(tmp)/'db')
            now=datetime(2026,12,13,12,tzinfo=timezone.utc)
            ch=Channel('1','Test')
            start=now-timedelta(hours=12)
            store.put('demo',ch,start.date()-timedelta(days=1),[Programme(start,'old',description='old')])
            store.put('demo',ch,start.date(),[Programme(start,'new')])
            past=now.replace(hour=0)-timedelta(days=7)
            store.put('demo',ch,past.date(),[Programme(past,'past',description='yes')])
            view=Overview(store,tmp)
            sample=view.statistics(7,now)
            self.assertEqual(sample['counts'],[('demo.1',2,1,past.isoformat(),start.isoformat())])
            self.assertIs(view.statistics(7,now),sample)
            self.assertEqual(view.statistics(7,now+timedelta(days=1))['counts'][0][1:3],(1,0))
            self.assertGreaterEqual(view.process()['uptime_seconds'],0)
