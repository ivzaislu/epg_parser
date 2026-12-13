import tempfile
import unittest
from pathlib import Path
from datetime import date, datetime, timedelta, timezone
from core.models import Channel, Programme
from core.store import Store
from core.quality import Quality
from core.progress import Progress, collection_scope
from core.diagnostics import new_result, mark, finish, partial_reason

class ProgressTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store=Store(Path(tmp.name)/'test.sqlite')
        self.p=Progress(self.store)
        self.cfg={'region':'213','timezone':'Europe/Moscow','interval_hours':6}
        self.channels=[Channel(str(i),str(i)) for i in range(1,7)]
        self.now=datetime.now(timezone.utc)
        self.day=self.now.date()

    def test_partial_publication_and_collection_errors(self):
        for kind,reason in [('not_published','not_published'),('error','collection_error'),
                            ('region_unavailable','region_unavailable'),('unavailable','unavailable')]:
            result=new_result(2)
            mark(result,self.day,'saved')
            mark(result,self.day+timedelta(days=1),kind)
            finish(result)
            self.assertEqual(result['status'],'partial')
            self.assertEqual(result['partial_reason'],reason)
            # Old rows without the new property are enriched when read.
            del result['partial_reason']
            self.p.save_diagnostic('yandex',self.cfg,self.channels[0],result)
            row=self.p.current_diagnostics('yandex',self.cfg,{})[0]
            self.assertEqual(row['partial_reason'],reason)
        incomplete=new_result(3)
        mark(incomplete,self.day,'saved')
        mark(incomplete,self.day+timedelta(days=1),'not_published')
        finish(incomplete)
        self.assertEqual(partial_reason(incomplete),'unknown')
        complete=new_result(1)
        mark(complete,self.day,'saved')
        self.assertIsNone(finish(complete)['partial_reason'])

    def test_persistent_rotation_and_reordered_catalogue(self):
        a,b=self.p.select('yandex',self.cfg,self.channels,2)
        self.assertEqual([a.id,b.id],['1','2'])
        for ch in (a,b):
            self.p.finish_channel('yandex',self.cfg,ch,self.now)
        p=Progress(Store(self.store.path))
        self.assertEqual([ch.id for ch in p.select('yandex',self.cfg,list(reversed(self.channels)),2)],['3','4'])
        for ch in self.channels[2:]:
            p.finish_channel('yandex',self.cfg,ch,self.now+timedelta(seconds=1))
        self.assertEqual([ch.id for ch in p.select('yandex',self.cfg,self.channels,2)],['1','2'])
        self.assertEqual([ch.id for ch in p.select('yandex',dict(self.cfg,region='2'),self.channels,2)],['1','2'])

    def test_legacy_saves_prioritized_after_new_channels(self):
        self.store.put('yandex',self.channels[0],self.day,[Programme(self.now,'old')])
        Quality(self.store).catalogue('yandex',self.cfg,self.channels)
        self.assertEqual([ch.id for ch in self.p.select('yandex',self.cfg,self.channels,2)],['2','3'])
        self.assertEqual(self.p.fresh_days('yandex',self.cfg,self.channels[0]),set())
        self.assertEqual(self.p.select('yandex',dict(self.cfg,region='2'),self.channels,1)[0].id,'1')

    def test_freshness_scoped_and_expires(self):
        ch=self.channels[0]
        self.store.put('yandex',ch,self.day,[Programme(self.now,'new')],cache_scope=collection_scope(self.cfg))
        now=datetime.now(timezone.utc)
        self.assertEqual(self.p.fresh_days('yandex',self.cfg,ch,now),{self.day.isoformat()})
        self.assertEqual(self.p.fresh_days('yandex',dict(self.cfg,region='2'),ch,now),set())
        self.assertEqual(self.p.fresh_days('yandex',self.cfg,ch,now+timedelta(hours=7)),set())
        with self.store.db() as c:
            c.execute('DELETE FROM programmes')
        self.assertEqual(self.p.fresh_days('yandex',self.cfg,ch,now),set())

    def test_batch_freshness_matches_individual_queries_and_expires(self):
        ch1,ch2,ch3,ch4,ch5,ch6=self.channels
        alternative=dict(self.cfg,region='47')
        for name,cfg,ch in [('yandex',self.cfg,ch1),('yandex',alternative,ch2),
                            ('yandex',self.cfg,ch3),('tricolor',self.cfg,ch4),
                            ('yandex',self.cfg,ch5)]:
            self.store.put(name,ch,self.day,[Programme(self.now,'Test')],cache_scope=collection_scope(cfg))
        self.store.put('yandex',ch6,self.day,[Programme(self.now,'Legacy')])
        with self.store.db() as c:
            c.execute("DELETE FROM programmes WHERE channel='yandex.3'")
            c.execute("UPDATE schedule_updates SET updated_at=? WHERE channel='yandex.5'",
                      ((self.now+timedelta(days=1)).isoformat(),))
        now=datetime.now(timezone.utc)
        snapshot=self.p.fresh_snapshot('yandex',self.cfg,now)
        self.assertEqual(len(snapshot),2)
        for cfg in (self.cfg,alternative):
            for ch in self.channels:
                self.assertEqual(self.p.fresh_days('yandex',cfg,ch,now,snapshot=snapshot),
                                 self.p.fresh_days('yandex',cfg,ch,now))
        self.assertEqual(self.p.fresh_days('yandex',self.cfg,ch1,now+timedelta(hours=7),snapshot=snapshot),set())
        self.assertEqual(self.p.fresh_days('yandex',self.cfg,ch1,now-timedelta(hours=1),snapshot=snapshot),set())

    def test_finish_and_diagnostic_are_atomic(self):
        ch=self.channels[0]
        self.p.save_diagnostic('yandex',self.cfg,ch,{'status':'interrupted','days':{}})
        with self.store.db() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM channel_attempts').fetchone()[0],0)
        row=self.p.save_diagnostic('yandex',self.cfg,ch,{'status':'complete','days':{}},finished=True)
        with self.store.db() as c:
            self.assertEqual(c.execute('SELECT attempted_at FROM channel_attempts').fetchone()[0],row['attempted_at'])
            c.execute("CREATE TRIGGER reject_attempt BEFORE INSERT ON channel_attempts BEGIN SELECT RAISE(ABORT,'test rollback'); END")
        import sqlite3
        with self.assertRaises(sqlite3.DatabaseError):
            self.p.save_diagnostic('yandex',self.cfg,ch,{'status':'error','days':{}},finished=True)
        self.assertEqual(self.p.diagnostics('yandex',self.cfg)[0]['status'],'complete')

    def test_scoped_negative_cache_and_reassignment(self):
        from core.progress import retry_after
        ch=self.channels[0]
        self.p.save_diagnostic('yandex',self.cfg,ch,{'status':'region_unavailable','days':{}})
        now=datetime.now(timezone.utc)
        self.assertNotIn(ch,self.p.select('yandex',self.cfg,self.channels,None,now=now))
        self.assertIn(ch,self.p.select('yandex',self.cfg,self.channels,None,now=now+timedelta(days=8)))
        assignments={ch.id:{'region':'47','timezone':'Europe/Moscow'}}
        self.assertIn(ch,self.p.select('yandex',self.cfg,self.channels,None,assignments=assignments,now=now))
        row=self.p.current_diagnostics('yandex',self.cfg,assignments,now)[0]
        self.assertEqual(row['status'],'unknown')
        self.assertEqual(row['previous_status'],'region_unavailable')
        self.assertTrue(row['retry_ready'])
        self.p.save_diagnostic('yandex',dict(self.cfg,region='47'),ch,{'status':'not_published','days':{}})
        self.assertNotIn(ch,self.p.select('yandex',self.cfg,self.channels,None,assignments=assignments))
        self.assertIn(ch,self.p.select('yandex',self.cfg,self.channels,None,assignments=assignments,now=now+timedelta(hours=25)))
        self.assertFalse(self.p.current_diagnostics('yandex',self.cfg,assignments)[0]['retry_ready'])
        self.assertEqual(retry_after({'status':'complete','attempted_at':now.isoformat()},self.cfg),None)
