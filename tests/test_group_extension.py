import tempfile
import unittest
from datetime import datetime,timedelta,timezone
from pathlib import Path
from core.store import Store
from core.models import Channel,Programme
from core.channel_groups import ChannelGroups,Conflict
from core.progress import collection_scope
from core.auto_merge import preview,apply


class ExtensionTests(unittest.TestCase):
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
                           'keep':'yandex.1','priority':['tricolor.2','yandex.1']})
        self.put('yandex','3')

    def put(self,source,cid,age=1,title='Same',prefix='Show'):
        for delta in (-1,0):
            day=self.now.date()+timedelta(days=delta)
            start=datetime.combine(day,datetime.min.time(),timezone.utc)
            events=[Programme(start+timedelta(hours=i),prefix+' '+str(i),
                              start+timedelta(hours=i+1)) for i in range(24)]
            self.store.put(source,Channel(cid,title,name_verified=True),day,events,
                          cache_scope=collection_scope(self.cfg['sources'][source]))
        with self.store.db() as db:
            db.execute('UPDATE schedule_updates SET updated_at=? WHERE channel=?',
                       ((self.now-timedelta(hours=age)).isoformat(),source+'.'+cid))

    def plans(self):
        return preview(self.groups,self.cfg,self.now)['plans']

    def request(self,mode='auto'):
        return {'mode':mode,'plans':[{k:p[k] for k in ('ids','groups','keep','priority')} for p in self.plans()]}

    def test_auto_extension_and_targeted_undo(self):
        before=self.store.snapshot(now=self.now)
        p=self.plans()[0]
        self.assertTrue(p['extension'])
        self.assertTrue(p['auto'])
        self.assertEqual(p['priority'],['tricolor.2','yandex.1','yandex.3'])
        result=apply(self.groups,self.cfg,self.request(),self.now)[0]
        self.assertEqual(result['id'],'yandex.1')
        self.assertEqual(result['primary'],'tricolor.2')
        self.assertEqual(len(result['members']),3)
        self.assertEqual(self.store.snapshot(now=self.now),before)
        history=self.groups.merge_history()
        self.assertEqual(history[0]['mode'],'extend_auto')
        self.assertTrue(history[0]['can_undo'])
        self.groups.undo_merge(history[0]['id'])
        rows={g['id']:g for g in self.groups.all()}
        self.assertEqual(len(rows['yandex.1']['members']),2)
        self.assertEqual(len(rows['yandex.3']['members']),1)
        self.assertEqual(self.plans(),[])
        self.assertEqual(self.store.snapshot(now=self.now),before)

    def test_stale_reserve_and_aliases_require_review(self):
        self.put('yandex','1',age=49)
        self.groups.update('yandex.3',{'name':'Custom','aliases':['Alias'],'tvg_ids':['playlist-id'],'revision':0})
        plan=self.plans()[0]
        self.assertFalse(plan['auto'])
        merged=apply(self.groups,self.cfg,self.request('batch'),self.now)[0]
        self.assertEqual(merged['tvg_ids'],['playlist-id'])
        self.assertIn('Custom',merged['aliases'])
        self.groups.undo_merge(self.groups.merge_history()[0]['id'])
        rows={g['id']:g for g in self.groups.all()}
        self.assertEqual(rows['yandex.1']['tvg_ids'],[])
        self.assertEqual(rows['yandex.3']['name'],'Custom')
        self.assertEqual(rows['yandex.3']['tvg_ids'],['playlist-id'])

    def test_exclusion_or_conflicting_existing_member(self):
        request=self.request()
        self.groups.exclude({'ids':['yandex.1','yandex.3'],'excluded':True})
        self.assertEqual(self.plans(),[])
        with self.assertRaises(Conflict): apply(self.groups,self.cfg,request,self.now)
        self.groups.exclude({'ids':['yandex.1','yandex.3'],'excluded':False})
        self.put('yandex','1',prefix='Other')
        self.assertEqual(self.plans(),[])

    def test_fully_matching_singletons_extend_group_together(self):
        self.put('tricolor','4')
        plans=self.plans()
        self.assertEqual(len(plans),1)
        p=plans[0]
        self.assertTrue(p['auto'])
        self.assertTrue(p['combination'])
        self.assertEqual(p['pair_count'],6)
        self.assertEqual(p['keep'],'yandex.1')
        self.assertEqual(p['priority'],['tricolor.2','yandex.1','tricolor.4','yandex.3'])
        merged=apply(self.groups,self.cfg,self.request(),self.now)[0]
        self.assertEqual(len(merged['members']),4)
        self.assertEqual(self.groups.merge_history()[0]['mode'],'combine_auto')
        restored=self.groups.undo_merge(self.groups.merge_history()[0]['id'])
        self.assertEqual(sorted(len(g['members']) for g in restored),[1,1,2])

    def test_unresolved_competing_singleton_still_blocks_plan(self):
        self.put('tricolor','4')
        with self.store.db() as db:
            db.execute("UPDATE programmes SET title='Regional news' WHERE channel='tricolor.4' AND start=(SELECT MIN(start) FROM programmes WHERE channel='tricolor.4')")
        self.assertEqual(self.plans(),[])
