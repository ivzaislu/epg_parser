import tempfile
import unittest
from datetime import datetime,timedelta,timezone
from pathlib import Path
from core.store import Store
from core.models import Channel,Programme
from core.channel_groups import ChannelGroups
from core.group_audit import run,report
from core.group_guard import holds,latest_updates,verification_due
from core.group_routing import GroupRouter
from core.group_collection import GroupCollection
from core.progress import collection_scope


class GroupGuardTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store=Store(Path(tmp.name)/'epg.sqlite')
        self.groups=ChannelGroups(self.store)
        self.now=datetime(2026,12,13,12,tzinfo=timezone.utc)
        self.cfg={'sources':{s:{'enabled':True,'timezone':'UTC','interval_hours':48,'days_forward':1}
                            for s in ('yandex','tricolor')}}
        self.cfg['sources']['yandex']['region']='213'
        self.y='yandex.1';self.t='tricolor.2'
        self.put(self.y,'Show',self.now-timedelta(hours=1))
        self.put(self.t,'Different',self.now-timedelta(hours=1))
        self.groups.merge({'groups':[{'id':self.y,'revision':0},{'id':self.t,'revision':0}],
                           'keep':self.t,'priority':[self.t,self.y]})

    def put(self,cid,prefix,stamp):
        source,local=cid.split('.',1)
        for delta in (-1,0):
            day=self.now.date()+timedelta(days=delta)
            start=datetime.combine(day,datetime.min.time(),timezone.utc)
            events=[Programme(start+timedelta(hours=i),prefix+' '+str(i),
                              start+timedelta(hours=i+1)) for i in range(24)]
            self.store.put(source,Channel(local,'Same',name_verified=True),day,events,
                          cache_scope=collection_scope(self.cfg['sources'][source]))
        with self.store.db() as db:
            db.execute('UPDATE schedule_updates SET updated_at=? WHERE channel=?',(stamp.isoformat(),cid))

    def held(self):
        with self.store.db() as db: return holds(db)

    def titles(self,now):
        rows=self.store.snapshot(now=now,router=GroupRouter(self.groups,self.cfg,self.cfg['sources'],now))[1]
        return {cid:{r[3].split(' ')[0] for r in rows if r[0]==cid} for cid in (self.y,self.t)}

    def test_suspend_and_resume_with_new_raw_evidence(self):
        self.assertEqual(self.titles(self.now)[self.y],{'Different'})
        result=run(self.groups,self.cfg,self.now,force=True)
        self.assertEqual(result['suspended'],[self.t])
        self.assertEqual(self.titles(self.now)[self.y],{'Show'})
        self.assertEqual(report(self.groups,self.cfg,self.now)['held_count'],1)
        self.groups=ChannelGroups(self.store)
        self.assertIn(self.t,self.held())
        self.put(self.t,'Show',self.now+timedelta(minutes=1))
        later=self.now+timedelta(hours=1)
        result=run(self.groups,self.cfg,later,force=True)
        self.assertEqual(result['resumed'],[])
        self.assertIn(self.t,self.held())
        self.put(self.y,'Show',self.now+timedelta(minutes=2))
        result=run(self.groups,self.cfg,later,force=True)
        self.assertEqual(result['resumed'],[self.t])
        self.assertEqual(self.held(),{})
        self.assertEqual(len(self.groups.all()),1)

    def test_hold_survives_insufficient_and_edit(self):
        run(self.groups,self.cfg,self.now,force=True)
        g=self.groups.all()[0]
        self.groups.update(g['id'],{'name':'Edited','aliases':[],'tvg_ids':[],'revision':g['revision']})
        self.assertEqual(report(self.groups,self.cfg,self.now)['held_count'],1)
        self.put(self.y,'Show',self.now-timedelta(hours=49))
        run(self.groups,self.cfg,self.now,force=True)
        self.assertIn(self.t,self.held())
        policy=GroupCollection(self.groups.all(),self.cfg,self.cfg['sources'],{},held=self.held())
        self.assertFalse(policy.higher)
        g=self.groups.all()[0]
        self.groups.split(g['id'],{'revision':g['revision']})
        self.assertEqual(self.held(),{})

    def test_scoped_verification_preserves_normal_delegation_when_recent(self):
        source='yandex';cfg=self.cfg['sources'][source];scope=collection_scope(cfg)
        updates=latest_updates(self.store,source)
        self.assertFalse(verification_due(updates,self.y,scope,self.now))
        self.assertTrue(verification_due(updates,self.y,scope,self.now+timedelta(days=7)))
        self.assertTrue(verification_due(updates,self.y,'wrong',self.now))
        from core.progress import Progress
        policy=GroupCollection(self.groups.all(),self.cfg,self.cfg['sources'],{})
        candidates=[Channel('1','Same')]
        fresh=Progress(self.store).fresh_snapshot
        self.assertEqual(policy.delegations(source,candidates,{}, {},fresh,self.now,
                                           verification_updates=updates),{'1':self.t})
        self.assertEqual(policy.delegations(source,candidates,{}, {},fresh,self.now,
                                           verification_updates={}),{})
        self.assertEqual(policy.verification_ids,{'1'})
