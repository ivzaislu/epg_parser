import tempfile
import unittest
from pathlib import Path
from datetime import datetime, timedelta, timezone
from core.store import Store
from core.quality import Quality
from core.models import Channel, Programme

class QualityTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/'db'
        self.store=Store(self.path)
        self.q=Quality(self.store)
        self.now=datetime.now(timezone.utc).replace(hour=0,minute=0,second=0,microsecond=0)
        self.cfg={'timezone':'UTC','days_forward':2,'interval_hours':6}
        self.a=Channel('1','A'); self.b=Channel('2','B')
    def put(self,channel,day=None,events=None):
        start=day or self.now
        self.store.put('demo',channel,start.date(),events or [Programme(start,'Test',start+timedelta(hours=1))])
    def test_unknown_and_missing_coverage(self):
        self.put(self.a)
        self.assertIsNone(self.q.report('demo',self.cfg,self.now)['coverage_percent'])
        self.q.catalogue('demo',self.cfg,[self.a,self.b,self.a])
        q=self.q.report('demo',self.cfg,self.now)
        self.assertEqual((q['catalogue_channels'],q['covered_channel_days'],q['missing_channel_days'],q['coverage_percent']),(2,1,3,25.0))
        self.put(self.a,self.now+timedelta(days=1))
        self.put(self.b)
        self.put(self.b,self.now+timedelta(days=1))
        q=self.q.report('demo',self.cfg,self.now)
        self.assertEqual(q['coverage_percent'],100)
        self.assertEqual(q['channels_all_days'],2)
    def test_scope_and_empty_catalogue(self):
        self.q.catalogue('demo',self.cfg,[self.a])
        with self.assertRaises(ValueError): self.q.catalogue('demo',self.cfg,[])
        self.assertTrue(self.q.report('demo',self.cfg,self.now)['catalogue_known'])
        self.assertFalse(self.q.report('demo',dict(self.cfg,timezone='Europe/Moscow'),self.now)['catalogue_known'])
    def test_gaps_and_overlaps(self):
        s=self.now
        events=[Programme(s,'A',s+timedelta(hours=2)),Programme(s+timedelta(hours=1),'B',s+timedelta(hours=3)),Programme(s+timedelta(hours=4),'C')]
        self.put(self.a,events=events)
        q=self.q.report('demo',self.cfg,self.now)
        self.assertEqual((q['overlaps'],q['gaps_over_5min'],q['unknown_stops']),(1,1,1))
    def test_freshness_and_failed_update(self):
        self.put(self.a)
        with self.store.db() as c:
            c.execute('UPDATE schedule_updates SET updated_at=?',((self.now-timedelta(hours=13)).isoformat(),))
        with self.assertRaises(ValueError): self.store.put('demo',self.a,self.now.date(),[])
        self.assertEqual(self.q.report('demo',self.cfg,self.now)['stale_channel_days'],1)
        with self.store.db() as c: c.execute('DELETE FROM schedule_updates')
        self.assertEqual(self.q.report('demo',self.cfg,self.now)['unknown_freshness_channel_days'],1)
    def test_persistent_history(self):
        stamp=self.now.isoformat()
        stat={'last_run':stamp,'last_success':stamp,'running':False,'success':2,'errors':0,'expected':2,'messages':['ok']}
        self.q.finish('demo',stat)
        self.q.finish('demo',dict(stat,success=0,errors=1))
        reopened=Quality(Store(self.path))
        self.assertEqual(len(reopened.history('demo')),2)
        self.assertEqual(reopened.latest(['demo'])['demo']['errors'],1)
        self.assertEqual(reopened.report('demo',self.cfg,self.now)['last_success'],stamp)


    def test_publication_success_is_not_full_coverage(self):
        from core.diagnostics import publication_success
        stamp=self.now.isoformat()
        stat={'collection_completed':True,'success':6,'reused':0,'skipped':2,
              'missing_schedule_days':2,'unavailable_schedule_days':0,'errors':0,'expected':8}
        self.assertTrue(publication_success(stat))
        for change in ({'collection_completed':False},{'errors':1},
                       {'unavailable_schedule_days':1},{'skipped':3},
                       {'expected':9},{'success':0,'missing_schedule_days':8,'skipped':8}):
            self.assertFalse(publication_success(dict(stat,**change)))
        self.q.finish('ostwest',dict(stat,last_run=stamp,last_success=None,last_publication_success=stamp))
        q=self.q.report('ostwest',self.cfg,self.now)
        self.assertIsNone(q['last_success'])
        self.assertEqual(q['last_publication_success'],stamp)
        self.q.finish('ostwest',dict(stat,last_run=stamp,last_success=None,last_publication_success=stamp,errors=1))
        self.assertEqual(self.q.latest(['ostwest'])['ostwest']['last_publication_success'],stamp)
