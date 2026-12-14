import unittest
from datetime import datetime,timedelta,timezone
from core.models import Channel
from core.group_collection import GroupCollection
from core.progress import collection_scope


class GroupCollectionTests(unittest.TestCase):
    def setUp(self):
        self.now=datetime(2026,12,13,12,tzinfo=timezone.utc)
        cfg={'enabled':True,'timezone':'Europe/Moscow','interval_hours':48,'days_forward':2}
        self.config={'group_routing':False,'sources':{'tricolor':dict(cfg),'yandex':dict(cfg,region='213')}}
        self.groups=[{'members':[{'id':'tricolor.1','source':'tricolor'},
                                 {'id':'yandex.2','source':'yandex'}]}]
        self.selection={'yandex':{'mode':'follow','channels':{'yandex.2':False}}}
        days=[(self.now.date()+timedelta(days=i)).isoformat() for i in (-1,0,1)]
        self.stamps={d:self.now.isoformat() for d in days}
        self.scope=collection_scope(self.config['sources']['tricolor'])
        self.calls=[]
        self.candidates=[Channel('2','Reserve'),Channel('3','Unrelated')]

    def snapshot(self,source,cfg,now):
        self.calls.append(source)
        return {('tricolor.1',self.scope):dict(self.stamps)}

    def run_policy(self,assignments=None,recovery=None):
        p=GroupCollection(self.groups,self.config,self.config['sources'],self.selection)
        return p.delegations('yandex',self.candidates,assignments or {},recovery or {},self.snapshot,self.now)

    def test_delegates_only_complete_fresh_excluded_reserve(self):
        self.assertEqual(self.run_policy(),{'2':'tricolor.1'})
        self.assertEqual(self.calls,['tricolor'])
        self.selection={}
        self.assertEqual(self.run_policy(),{})
        self.assertEqual(self.calls,['tricolor'])

    def test_missing_stale_or_future_day_keeps_reserve(self):
        day=next(iter(self.stamps))
        del self.stamps[day]
        self.assertEqual(self.run_policy(),{})
        self.stamps[day]=(self.now-timedelta(hours=49)).isoformat()
        self.assertEqual(self.run_policy(),{})
        self.stamps[day]=(self.now+timedelta(seconds=1)).isoformat()
        self.assertEqual(self.run_policy(),{})

    def test_disabled_blocked_and_excluded_primary(self):
        self.config['sources']['tricolor']['enabled']=False
        self.assertEqual(self.run_policy(),{})
        self.config['sources']['tricolor']['enabled']=True
        self.assertEqual(self.run_policy(recovery={'tricolor':{'blocked':True}}),{})
        self.selection['tricolor']={'mode':'none'}
        self.assertEqual(self.run_policy(),{})

    def test_region_timezone_scope_and_stricter_interval(self):
        self.assertEqual(self.run_policy(assignments={'2':{'region':'54','timezone':'Asia/Yekaterinburg'}}),{})
        self.assertEqual(self.run_policy(assignments={'2':{'excluded':True}}),{})
        self.scope='old'
        self.assertEqual(self.run_policy(),{})
        self.scope=collection_scope(self.config['sources']['tricolor'])
        self.config['sources']['yandex']['interval_hours']=6
        day=next(iter(self.stamps))
        self.stamps[day]=(self.now-timedelta(hours=7)).isoformat()
        self.assertEqual(self.run_policy(),{})

    def test_due_source_order_and_cycles(self):
        p=GroupCollection(self.groups,self.config,self.config['sources'],self.selection)
        self.assertEqual(p.order_sources(['yandex','tricolor']),['tricolor','yandex'])
        self.assertEqual(p.order_sources(['yandex']),['yandex'])
        self.groups.append({'members':[{'id':'yandex.3','source':'yandex'},
                                       {'id':'tricolor.4','source':'tricolor'}]})
        p=GroupCollection(self.groups,self.config,self.config['sources'],self.selection)
        self.assertEqual(p.order_sources(['yandex','tricolor']),['yandex','tricolor'])

    def test_routing_allows_exported_reserve_and_nonexported_primary(self):
        self.config['group_routing']=True
        self.selection={'tricolor':{'mode':'none'}}
        self.assertEqual(self.run_policy(),{'2':'tricolor.1'})
        self.config['group_routing']=False
        self.assertEqual(self.run_policy(),{})


    def test_legacy_mixed_declared_versions_do_not_delegate(self):
        self.groups[0]['members'][0]['name']='Канал +2'
        self.groups[0]['members'][1]['name']='Канал +4'
        self.assertEqual(self.run_policy(),{})
        self.assertEqual(self.calls,[])

    def test_profile_target_protected_without_routing(self):
        p=GroupCollection(self.groups,self.config,self.config['sources'],self.selection)
        self.assertEqual(p.delegations('yandex',self.candidates,{}, {},self.snapshot,self.now,
                                       protected={'yandex.2':3}),{})
        self.config['group_routing']=True
        p=GroupCollection(self.groups,self.config,self.config['sources'],self.selection)
        self.assertEqual(p.delegations('yandex',self.candidates,{}, {},self.snapshot,self.now,
                                       protected={'yandex.2':3}),{'2':'tricolor.1'})
