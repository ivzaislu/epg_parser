import unittest
from datetime import datetime,timedelta,timezone
from core.models import Channel
from core.progress import collection_scope
from core.profile_collection import prioritize


class ProfileCollectionTests(unittest.TestCase):
    def setUp(self):
        self.now=datetime(2026,12,14,12,tzinfo=timezone.utc)
        self.cfg={'timezone':'UTC','region':'213','interval_hours':48,'days_forward':2}
        self.channels=[Channel(str(i),str(i)) for i in range(1,9)]
        self.needed={'yandex.5':7,'yandex.6':7,'yandex.7':7,'yandex.8':1}

    def fresh(self,cid,days,cfg=None):
        return {(cid,collection_scope(cfg or self.cfg)):
                {(self.now.date()+timedelta(days=i)).isoformat():self.now.isoformat() for i in days}}

    def run_queue(self,limit=4,snapshot=None,assignments=None,needed=None,eligible=None):
        rows,stats=prioritize('yandex',self.cfg,self.channels if eligible is None else eligible,
                             limit,self.needed if needed is None else needed,
                             assignments or {},snapshot or {},self.now)
        return [r.id for r in rows],stats

    def test_priority_preserves_half_and_today_first(self):
        snapshot=self.fresh('yandex.5',[0])|self.fresh('yandex.7',[0,1])
        ids,stats=self.run_queue(snapshot=snapshot)
        self.assertEqual(ids,['1','2','6','8'])
        self.assertEqual(stats['profile_needed'],4)
        self.assertEqual(stats['profile_urgent'],3)
        self.assertEqual(stats['profile_advanced_ids'],['6','8'])
        ids,_=self.run_queue(limit=3,snapshot=snapshot)
        self.assertEqual(ids,['1','2','6'])

    def test_scope_and_horizon_are_respected(self):
        snapshot=self.fresh('yandex.5',[0,1])|self.fresh('yandex.6',[0,1])|self.fresh('yandex.7',[0,1])|self.fresh('yandex.8',[0])
        ids,stats=self.run_queue(snapshot=snapshot)
        self.assertEqual(ids,['1','2','3','4'])
        self.assertEqual(stats['profile_urgent'],0)
        assignments={'5':{'region':'other','timezone':'UTC'}}
        ids,stats=self.run_queue(snapshot=snapshot,assignments=assignments)
        self.assertEqual(ids,['1','2','5','3'])
        self.assertEqual(stats['profile_urgent'],1)

    def test_never_add_ineligible_or_exceed_limit(self):
        for limit in (None,1,8):
            ids,_=self.run_queue(limit=limit)
            self.assertEqual(ids,[r.id for r in self.channels[:limit]])
        ids,stats=self.run_queue(needed={'yandex.99':10})
        self.assertEqual(ids,['1','2','3','4'])
        self.assertEqual(stats['profile_needed'],0)
        rows=[r for r in self.channels if r.id not in ('6','8')]
        ids,_=self.run_queue(eligible=rows)
        self.assertEqual(ids,['1','2','5','7'])
