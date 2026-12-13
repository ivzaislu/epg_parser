import tempfile
import unittest
from datetime import datetime,timedelta,timezone
from pathlib import Path
from core.store import Store
from core.models import Channel,Programme
from core.channel_groups import ChannelGroups
from core.group_audit import run,report
from core.progress import collection_scope
from core.channel_regions import Regions


class GroupAuditTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store=Store(Path(tmp.name)/'epg.sqlite')
        self.groups=ChannelGroups(self.store)
        self.now=datetime(2026,12,13,12,tzinfo=timezone.utc)
        self.cfg={'sources':{s:{'enabled':True,'timezone':'UTC','interval_hours':48}
                            for s in ('yandex','tricolor')}}
        self.cfg['sources']['yandex']['region']='213'
        self.put('yandex','1')
        self.put('tricolor','2')
        self.groups.merge({'groups':[{'id':'yandex.1','revision':0},{'id':'tricolor.2','revision':0}],
                           'keep':'tricolor.2','priority':['tricolor.2','yandex.1']})

    def put(self,source,cid,prefix='Show',age=1,shift=0):
        for delta in (-1,0):
            day=self.now.date()+timedelta(days=delta)
            start=datetime.combine(day,datetime.min.time(),timezone.utc)+timedelta(hours=shift)
            events=[Programme(start+timedelta(hours=i),prefix+' '+str(i),
                              start+timedelta(hours=i+1)) for i in range(24)]
            self.store.put(source,Channel(cid,'Same',name_verified=True),day,events,
                          cache_scope=collection_scope(self.cfg['sources'][source]))
        with self.store.db() as db:
            db.execute('UPDATE schedule_updates SET updated_at=? WHERE channel=?',
                       ((self.now-timedelta(hours=age)).isoformat(),source+'.'+cid))

    def audit(self):
        result=run(self.groups,self.cfg,self.now,force=True)
        self.assertEqual(result['status'],'completed')
        return report(self.groups,self.cfg,self.now)['groups'][0]

    def test_strict_match_persists_without_mutating_channels(self):
        raw=self.store.snapshot(now=self.now)
        before=self.groups.all()
        self.assertEqual(report(self.groups,self.cfg,self.now)['counts']['unchecked'],1)
        row=self.audit()
        self.assertEqual(row['status'],'verified')
        self.assertEqual(row['pairs'][0]['schedule']['percent'],100)
        self.assertEqual(row['pairs'][0]['days'],['2026-12-12','2026-12-13'])
        self.assertEqual(self.store.snapshot(now=self.now),raw)
        self.assertEqual(self.groups.all(),before)
        self.assertEqual(run(self.groups,self.cfg,self.now+timedelta(hours=1))['status'],'cooldown')
        self.assertEqual(report(ChannelGroups(self.store),self.cfg,self.now)['counts']['verified'],1)
        self.assertTrue(report(self.groups,self.cfg,self.now+timedelta(hours=24))['outdated'])

    def test_stale_reserve_never_conflict(self):
        self.put('yandex','1',prefix='Different',age=49)
        row=self.audit()
        self.assertEqual(row['status'],'insufficient')
        self.assertEqual(row['pairs'][0]['reason'],'no_common_fresh_days')

    def test_real_difference_and_partial_difference(self):
        self.put('yandex','1',prefix='Different')
        row=self.audit()
        self.assertEqual(row['status'],'conflict')
        self.assertEqual(row['pairs'][0]['reason'],'different_content')
        self.put('yandex','1')
        with self.store.db() as db:
            db.execute("UPDATE programmes SET title='Other' WHERE channel='yandex.1' AND start=(SELECT MIN(start) FROM programmes WHERE channel='yandex.1')")
        row=self.audit()
        self.assertEqual(row['status'],'review')
        self.assertEqual(row['pairs'][0]['reason'],'unmatched_events')

    def test_config_and_revision_changes_invalidate_report(self):
        self.audit()
        self.cfg['sources']['yandex']['timezone']='Europe/Moscow'
        self.assertEqual(report(self.groups,self.cfg,self.now)['counts']['unchecked'],1)
        self.assertEqual(self.audit()['status'],'scope')
        self.cfg['sources']['yandex']['enabled']=False
        self.assertEqual(self.audit()['status'],'disabled')
        g=self.groups.all()[0]
        self.groups.update(g['id'],{'name':'Edited','aliases':[],'tvg_ids':[],'revision':g['revision']})
        self.assertEqual(report(self.groups,self.cfg,self.now)['counts']['unchecked'],1)

    def test_only_shared_fresh_days_are_compared(self):
        with self.store.db() as db:
            db.execute("UPDATE programmes SET title='Different' WHERE channel='yandex.1' AND day='2026-12-12'")
            db.execute("UPDATE schedule_updates SET updated_at=? WHERE channel='yandex.1' AND day='2026-12-12'",
                       ((self.now-timedelta(hours=49)).isoformat(),))
        row=self.audit()
        pair=row['pairs'][0]
        self.assertEqual(pair['days'],['2026-12-13'])
        self.assertEqual(pair['schedule']['percent'],100)
        self.assertNotEqual(row['status'],'conflict')

    def test_cancel_does_not_replace_report(self):
        self.audit()
        old=report(self.groups,self.cfg,self.now)
        self.assertEqual(run(self.groups,self.cfg,self.now,force=True,cancelled=lambda:True)['status'],'cancelled')
        self.assertEqual(report(self.groups,self.cfg,self.now),old)
