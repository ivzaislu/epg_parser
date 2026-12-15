import tempfile
import unittest
from datetime import datetime,timedelta,timezone
from pathlib import Path
from xml.etree import ElementTree as ET
from core.store import Store
from core.models import Channel,Programme
from core.channel_groups import ChannelGroups
from core.group_routing import GroupRouter
from core.progress import collection_scope


class RoutingTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store=Store(Path(tmp.name)/'epg.sqlite')
        self.groups=ChannelGroups(self.store)
        self.now=datetime.now(timezone.utc).replace(hour=12,minute=0,second=0,microsecond=0)
        self.day=self.now.date()
        self.cfg={'sources':{s:{'enabled':True,'timezone':'UTC','interval_hours':48,'days_forward':2}
                             for s in ('yandex','tricolor')}}
        self.cfg['sources']['yandex']['region']='213'
        self.y='yandex.2';self.t='tricolor.1'
        self.put(self.t,self.day,'Primary')
        self.put(self.y,self.day,'Reserve')
        self.groups.merge({'groups':[{'id':self.t,'revision':0},{'id':self.y,'revision':0}],
                           'keep':self.t,'priority':[self.t,self.y]})

    def put(self,cid,day,title,*,age=1,scope=None):
        source,local=cid.split('.',1)
        start=datetime.combine(day,datetime.min.time(),timezone.utc)
        self.store.put(source,Channel(local,'Name '+local),day,
                       [Programme(start,title,start+timedelta(hours=12))],
                       cache_scope=scope or collection_scope(self.cfg['sources'][source]))
        with self.store.db() as db:
            db.execute('UPDATE schedule_updates SET updated_at=? WHERE channel=? AND day=?',
                       ((self.now-timedelta(hours=age)).isoformat(),cid,day.isoformat()))

    def route(self,targets=None):
        router=GroupRouter(self.groups,self.cfg,self.cfg['sources'],self.now,targets)
        rows=self.store.snapshot(now=self.now,router=router)[1]
        return {cid:{r[1][:10]:r[3] for r in rows if r[0]==cid} for cid in (self.y,self.t)},router

    def test_same_primary_and_missing_day_fallback(self):
        self.put(self.y,self.day+timedelta(days=1),'Next reserve')
        before=self.store.snapshot(now=self.now)
        values,router=self.route()
        for cid in (self.y,self.t):
            self.assertEqual(values[cid][self.day.isoformat()],'Primary')
            self.assertEqual(values[cid][(self.day+timedelta(days=1)).isoformat()],'Next reserve')
        self.assertIsNotNone(router.expires_at)
        self.assertEqual(self.store.snapshot(now=self.now),before)
        root=ET.fromstring(self.store.xml({'yandex','tricolor'},now=self.now,
            router=GroupRouter(self.groups,self.cfg,self.cfg['sources'],self.now),
            channel_filter=lambda cid,s:cid==self.y))
        self.assertEqual([x.get('id') for x in root.findall('channel')],[self.y])
        self.assertEqual({x.get('channel') for x in root.findall('programme')},{self.y})
        self.assertEqual(root.find('programme/title').text,'Primary')

    def test_stale_primary_yields_to_fresh_reserve_and_expiry(self):
        self.put(self.t,self.day,'Old primary',age=49)
        values,router=self.route()
        self.assertEqual(values[self.t][self.day.isoformat()],'Reserve')
        self.assertEqual(values[self.y][self.day.isoformat()],'Reserve')
        self.assertGreater(router.expires_at,self.now.timestamp())

    def test_wrong_scope_not_shared_and_disabled_member(self):
        self.put(self.t,self.day,'Other region',scope='old')
        values,_=self.route()
        self.assertEqual(values[self.y][self.day.isoformat()],'Reserve')
        self.cfg['sources']['yandex']['enabled']=False
        values,_=self.route()
        self.assertEqual(values[self.t][self.day.isoformat()],'Other region')
        self.assertEqual(values[self.y][self.day.isoformat()],'Reserve')

    def test_timezone_mismatch_and_targeted_view(self):
        self.cfg['sources']['tricolor']['timezone']='Europe/Moscow'
        values,_=self.route()
        self.assertEqual(values[self.y][self.day.isoformat()],'Reserve')
        self.cfg['sources']['tricolor']['timezone']='UTC'
        values,_=self.route([self.y])
        self.assertEqual(values[self.y][self.day.isoformat()],'Primary')
        self.assertEqual(values[self.t][self.day.isoformat()],'Primary')

    def test_raw_history_retained_if_no_compatible_day(self):
        old=self.day-timedelta(days=2)
        self.put(self.y,old,'Old own',scope='old')
        values,_=self.route()
        self.assertEqual(values[self.y][old.isoformat()],'Old own')
        self.assertNotIn(old.isoformat(),values[self.t])


    def test_legacy_mixed_declared_versions_do_not_route(self):
        with self.store.db() as db:
            db.execute("UPDATE channels SET name='Канал +2' WHERE id=?",(self.y,))
            db.execute("UPDATE channels SET name='Канал +4' WHERE id=?",(self.t,))
        rows,_=self.route()
        self.assertEqual(rows[self.y][self.day.isoformat()],'Reserve')
        self.assertEqual(rows[self.t][self.day.isoformat()],'Primary')

    def test_merge_statistics_sample_and_retained_collection_records(self):
        from core.merge_statistics import report
        from core.quality import Quality
        quality=Quality(self.store)
        quality.finish('yandex',{'last_run':self.now.isoformat(),'delegated_channels':3,
                                 'delegated_within_limit':1,'schedule_calls':5})
        quality.finish('yandex',{'last_run':self.now.isoformat()})
        before=self.store.snapshot(now=self.now)
        stats=report(self.groups,self.cfg,self.cfg['sources'],self.now)
        self.assertEqual(stats['groups'],1)
        self.assertEqual(stats['group_members'],2)
        self.assertEqual(stats['routing']['channel_days'],2)
        self.assertEqual(stats['routing']['from_other_id'],1)
        self.assertEqual(stats['routing']['from_reserve'],0)
        self.assertEqual(stats['collection']['yandex']['retained_runs'],2)
        self.assertEqual(stats['collection']['yandex']['delegation_recorded_runs'],1)
        self.assertEqual(stats['collection']['yandex']['delegated_candidates'],3)
        self.assertEqual(stats['collection']['yandex']['delegated_within_limit'],1)
        self.assertEqual(stats['collection']['yandex']['schedule_calls'],5)
        self.assertIsNone(stats['periodic_cumulative'])
        self.assertEqual(self.store.snapshot(now=self.now),before)
        self.put(self.t,self.day,'Old primary',age=49)
        stats=report(self.groups,self.cfg,self.cfg['sources'],self.now)
        self.assertEqual(stats['routing']['from_reserve'],2)
        with self.store.db() as db:
            db.execute('INSERT INTO logical_group_holds VALUES (?,?,?)',
                       (self.t,self.now.isoformat(),'conflict'))
        stats=report(self.groups,self.cfg,self.cfg['sources'],self.now)
        self.assertEqual(stats['held_groups'],1)
        self.assertEqual(stats['routing']['channel_days'],0)

    def set_export_aliases(self):
        g=next(g for g in self.groups.all() if g['id']==self.t)
        return self.groups.update(self.t,{'name':'Unified','revision':g['revision'],
                  'aliases':['Search only'],'tvg_ids':['epg.example','other.example']})

    def alias_xml(self,targets=None,route=True):
        from core.alias_export import AliasExport
        return ET.fromstring(self.store.xml({'yandex','tricolor'},now=self.now,
            router=GroupRouter(self.groups,self.cfg,self.cfg['sources'],self.now) if route else None,
            alias_export=AliasExport(self.groups,self.cfg['sources']),
            picon_url=lambda cid:'https://local.example/'+cid+'.png',
            channel_filter=lambda cid,s:targets is None or cid in targets))

    def test_alias_export_preserves_originals_and_routed_programmes(self):
        self.set_export_aliases()
        self.put(self.y,self.day+timedelta(days=1),'Next reserve')
        before=self.store.snapshot(now=self.now)
        root=self.alias_xml()
        channels={n.get('id'):n for n in root.findall('channel')}
        self.assertEqual(set(channels),{self.t,self.y,'epg.example','other.example'})
        self.assertEqual(channels['epg.example'].findtext('display-name'),'Unified')
        self.assertEqual(channels[self.t].findtext('display-name'),'Name 1')
        self.assertEqual(channels['epg.example'].find('icon').get('src'),channels[self.t].find('icon').get('src'))
        def events(cid):
            return [(p.get('start'),p.get('stop'),p.findtext('title')) for p in root.findall('programme') if p.get('channel')==cid]
        self.assertEqual(events('epg.example'),events(self.t))
        self.assertEqual(events('other.example'),events(self.t))
        self.assertEqual([x[2] for x in events('epg.example')],['Primary','Next reserve'])
        self.assertEqual(self.store.snapshot(now=self.now),before)

    def test_alias_export_respects_selection_and_disabled_routing(self):
        self.set_export_aliases()
        root=self.alias_xml({self.y},route=False)
        self.assertEqual({n.get('id') for n in root.findall('channel')},{self.y,'epg.example','other.example'})
        self.assertEqual(root.find("programme[@channel='epg.example']/title").text,'Reserve')
        self.assertEqual(self.alias_xml(set()).findall('channel'),[])
        root=self.alias_xml({self.t,self.y},route=False)
        self.assertEqual(root.find("programme[@channel='epg.example']/title").text,'Primary')

    def test_protected_or_incompatible_group_does_not_export_aliases(self):
        self.set_export_aliases()
        with self.store.db() as db:
            db.execute('INSERT INTO logical_group_holds VALUES (?,?,?)',
                       (self.t,self.now.isoformat(),'conflict'))
        self.assertEqual({n.get('id') for n in self.alias_xml().findall('channel')},{self.t,self.y})
        with self.store.db() as db:
            db.execute('DELETE FROM logical_group_holds')
            db.execute("UPDATE channels SET name='Name +2' WHERE id=?",(self.y,))
        self.assertEqual({n.get('id') for n in self.alias_xml().findall('channel')},{self.t,self.y})

    def test_alias_export_skips_rejected_or_future_internal_ids(self):
        self.set_export_aliases()
        with self.store.db() as db:
            self.groups._set_alias_rejections(db,[self.y],'tvg_id',['epg.example'],True)
            db.execute("INSERT INTO channels(id,source,name) VALUES ('other.example','other','New source')")
        self.assertEqual({n.get('id') for n in self.alias_xml().findall('channel')},{self.t,self.y})

    def test_alias_export_cache_updates_for_alias_edits(self):
        import gzip
        from core.alias_export import AliasExport
        from core.export_cache import ExportCache
        cache=ExportCache(self.store.path,Path(self.store.path).parent/'picons')
        self.addCleanup(cache.close)
        def prepare():
            return ('test',),lambda:self.store.xml({'yandex','tricolor'},now=self.now,
                 alias_export=AliasExport(self.groups,self.cfg['sources']))
        before=cache.get(prepare,compressed=False)
        self.assertNotIn(b'epg.example',before)
        g=self.set_export_aliases()
        after=cache.get(prepare,compressed=True)
        self.assertIn(b'epg.example',gzip.decompress(after))
        self.assertEqual(gzip.decompress(after),cache.get(prepare,compressed=False))
        self.groups.update(self.t,{'name':'Unified','revision':g['revision'],'aliases':[],'tvg_ids':[]})
        self.assertNotIn(b'epg.example',cache.get(prepare,compressed=False))
