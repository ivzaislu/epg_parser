import tempfile
import unittest
from datetime import datetime,timedelta,timezone
from pathlib import Path
from core.store import Store
from core.models import Channel,Programme
from core.channel_groups import ChannelGroups
from core.channel_duplicates import scan
from core.schedule_fingerprints import content_pairs
from core.progress import collection_scope
from core.auto_merge import preview,apply


def group(cid,name):
    return {'id':cid,'name':name,'aliases':[],
            'members':[{'id':cid,'source':cid.split('.')[0],'name':name}]}


def events(prefix='Film',offset=0,count=30):
    return [(i*3600+offset,'',prefix+' '+str(i),None,'','') for i in range(count)]


class FingerprintTests(unittest.TestCase):
    def test_different_names_and_time_bucket_boundary(self):
        gs=[group('yandex.1','Old name'),group('tricolor.1','New name'),
            group('tricolor.2','Other')]
        data={'yandex.1':events(offset=299),'tricolor.1':events(offset=301),
              'tricolor.2':events('Different')}
        pairs,meta=content_pairs(gs,data)
        self.assertEqual(set(pairs),{('tricolor.1','yandex.1')})
        self.assertGreaterEqual(pairs['tricolor.1','yandex.1']['sequences'],5)
        self.assertFalse(meta['fingerprint_incomplete'])
        self.assertFalse(content_pairs(gs,data,'unknown')[0])
        self.assertFalse(content_pairs(gs,data,excluded=[('tricolor.1','yandex.1')])[0])

    def test_shift_and_generic_repeats_are_not_candidates(self):
        gs=[group('yandex.1','One'),group('tricolor.1','Two')]
        self.assertFalse(content_pairs(gs,{'yandex.1':events(),'tricolor.1':events(offset=7200)})[0])
        repeated=[(i*3600,'','News',None,'','') for i in range(50)]
        self.assertFalse(content_pairs(gs,{g['id']:repeated for g in gs})[0])
        self.assertFalse(content_pairs(gs,{g['id']:events(count=5) for g in gs})[0])

    def test_scan_and_manual_batch_for_different_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=Store(Path(tmp)/'epg.sqlite')
            groups=ChannelGroups(store)
            now=datetime(2026,12,13,12,tzinfo=timezone.utc)
            cfg={'sources':{s:{'enabled':True,'timezone':'UTC','interval_hours':48} for s in ('yandex','tricolor')}}
            cfg['sources']['yandex']['region']='213'
            for source,cid,name in [('yandex','1','Old name'),('tricolor','2','New name')]:
                for delta in (-1,0):
                    day=now.date()+timedelta(days=delta)
                    start=datetime.combine(day,datetime.min.time(),timezone.utc)
                    items=[Programme(start+timedelta(hours=i),'Show '+str(i),
                                     start+timedelta(hours=i+1)) for i in range(24)]
                    store.put(source,Channel(cid,name,name_verified=True),day,items,
                              cache_scope=collection_scope(cfg['sources'][source]))
            with store.db() as db:
                db.execute('UPDATE schedule_updates SET updated_at=?',((now-timedelta(hours=1)).isoformat(),))
            before=store.snapshot(now=now)
            report=scan(groups,now=now)
            self.assertEqual(report['content_candidates'],1)
            self.assertEqual(len(report['items']),1)
            item=report['items'][0]
            self.assertEqual(item['reason'],'schedule')
            self.assertEqual(item['schedule']['percent'],100)
            self.assertEqual(len(scan(groups,'Old name',now=now)['items']),1)
            plans=preview(groups,cfg,now)['plans']
            self.assertEqual(len(plans),1)
            self.assertFalse(plans[0]['auto'])
            request={'mode':'batch','plans':[{k:plans[0][k] for k in ('ids','groups','keep','priority')}]}
            apply(groups,cfg,request,now)
            self.assertEqual(len(groups.all()),1)
            self.assertEqual(store.snapshot(now=now),before)
