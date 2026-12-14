import tempfile
import unittest
from datetime import datetime,timedelta,timezone
from pathlib import Path
from xml.etree import ElementTree as ET
from core.store import Store
from core.models import Channel,Programme
from core.progress import collection_scope
from core.channel_groups import ChannelGroups,Conflict
from core.iptv_playlists import PlaylistLibrary,parse
from core.iptv_matches import PlaylistMatches
from core.iptv_epg import PlaylistEPG


class ProfileTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store=Store(Path(tmp.name)/'epg.sqlite')
        self.groups=ChannelGroups(self.store)
        self.lib=PlaylistLibrary(self.store)
        self.matches=PlaylistMatches(self.groups)
        self.epg=PlaylistEPG(self.matches)
        self.now=datetime.now(timezone.utc).replace(hour=12,minute=0,second=0,microsecond=0)
        self.cfg={'archive_days':3,'sources':{s:{'enabled':True,'timezone':'UTC','interval_hours':48,'days_forward':5}
                    for s in ('yandex','tricolor')}}
        self.cfg['sources']['yandex']['region']='213'
        for delta in (-2,-1,0,1,2):
            self.put('yandex.1','News',delta,'News '+str(delta))
        self.put('tricolor.2','Sports',0,'Sports today')
        self.put('yandex.3','Other',0,'Other today')

    def put(self,cid,name,delta,title):
        source,local=cid.split('.',1)
        day=self.now.date()+timedelta(days=delta)
        start=datetime.combine(day,datetime.min.time(),timezone.utc)
        self.store.put(source,Channel(local,name,name_verified=True),day,
                       [Programme(start,title,start+timedelta(hours=12))],
                       cache_scope=collection_scope(self.cfg['sources'][source]))
        with self.store.db() as db:
            db.execute('UPDATE schedule_updates SET updated_at=? WHERE channel=? AND day=?',
                       ((self.now-timedelta(hours=1)).isoformat(),cid,day.isoformat()))

    def playlist(self,*entries):
        raw=('#EXTM3U\n'+'\n'.join('#EXTINF:-1 '+e+'\nhttps://example.invalid/private' for e in entries)+'\n').encode()
        return self.lib.save('IPTV',raw,parse(raw)['token'])['id']

    def report(self,pid):
        return self.epg.report(pid,self.cfg,self.cfg['sources'])

    def xml(self,pid):
        return ET.fromstring(self.epg.xml(pid,self.cfg,self.cfg['sources'],self.now)[0])

    def bind(self,pid,i,gid,revision=0):
        self.matches.edit(pid,dict(index=i,action='bind',group_id=gid,revision=revision,expected=None))

    def test_independent_profiles_keep_original_ids(self):
        a=self.playlist('tvg-id="external.news",News','tvg-id="tricolor.2",Sports')
        b=self.playlist('tvg-id="external.sports",Sports')
        before=self.store.xml(set(self.cfg['sources']),now=self.now)
        original=self.lib.original(a)
        self.assertEqual(self.report(a)['channels'],1)
        self.matches.automatic(a,include_names=True)
        self.matches.automatic(b,include_names=True)
        self.assertEqual({e.get('id') for e in self.xml(a).findall('channel')},{'external.news','tricolor.2'})
        self.assertEqual({e.get('id') for e in self.xml(b).findall('channel')},{'external.sports'})
        self.assertEqual({e.get('channel') for e in self.xml(a).findall('programme')},{'external.news','tricolor.2'})
        self.assertEqual(self.lib.original(a),original)
        self.assertEqual(self.store.xml(set(self.cfg['sources']),now=self.now),before)
        self.assertTrue(all(not g['aliases'] and not g['tvg_ids'] for g in self.groups.all()))

    def test_profile_depth_and_revision(self):
        pid=self.playlist('tvg-id="yandex.1",News')
        self.epg.update(pid,dict(archive_days=1,forward_days=0,revision=0),self.cfg)
        self.assertEqual([e.findtext('title') for e in self.xml(pid).findall('programme')],['News -1','News 0'])
        with self.assertRaises(Conflict): self.epg.update(pid,dict(archive_days=0,forward_days=0,revision=0),self.cfg)
        self.epg.update(pid,dict(archive_days=30,forward_days=1,revision=1),self.cfg)
        self.assertEqual(self.report(pid)['options']['effective_archive_days'],3)
        self.assertEqual([e.findtext('title') for e in self.xml(pid).findall('programme')],['News -2','News -1','News 0','News 1'])

    def test_duplicate_conflict_and_missing_id(self):
        pid=self.playlist('tvg-id="shared",News','tvg-id="shared",Sports',
                          ',Other','tvg-id="yandex.1",News','tvg-id="yandex.1",News')
        self.bind(pid,1,'yandex.1');self.bind(pid,2,'tricolor.2');self.bind(pid,3,'yandex.3')
        r=self.report(pid)
        self.assertEqual([x['status'] for x in r['rows']],['output_conflict','output_conflict','ready','ready','duplicate'])
        self.assertEqual(r['name_fallback'],1)
        self.assertEqual({n.get('id') for n in self.xml(pid).findall('channel')},{'Other','yandex.1'})

    def test_group_reserve_and_hold(self):
        self.put('tricolor.4','News',0,'Primary')
        g=self.groups.merge({'groups':[{'id':'tricolor.4','revision':0},{'id':'yandex.1','revision':0}],
                             'keep':'tricolor.4','priority':['tricolor.4','yandex.1']})
        pid=self.playlist('tvg-id="news.client",News')
        self.bind(pid,1,g['id'],g['revision'])
        root=self.xml(pid)
        self.assertIn('Primary',[p.findtext('title') for p in root.findall('programme')])
        self.assertIn('News 1',[p.findtext('title') for p in root.findall('programme')])
        self.assertEqual({p.get('channel') for p in root.findall('programme')},{'news.client'})
        with self.store.db() as db:
            db.execute('INSERT INTO logical_group_holds VALUES (?,?,?)',
                       (g['id'],self.now.isoformat(),'conflict'))
        self.assertEqual(self.xml(pid).findall('channel'),[])

    def test_profile_deleted_with_playlist(self):
        pid=self.playlist('tvg-id="yandex.1",News')
        self.epg.update(pid,dict(archive_days=0,forward_days=0,revision=0),self.cfg)
        self.lib.delete(pid)
        with self.store.db() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM iptv_epg_profiles').fetchone()[0],0)
        with self.assertRaises(KeyError): self.xml(pid)

    def full_day(self,cid,name,delta,age=1,scope=None):
        source,local=cid.split('.',1)
        day=self.now.date()+timedelta(days=delta)
        start=datetime.combine(day,datetime.min.time(),timezone.utc)
        self.store.put(source,Channel(local,name,name_verified=True),day,
                       [Programme(start,'Day '+str(delta),start+timedelta(days=1))],
                       cache_scope=scope if scope is not None else collection_scope(self.cfg['sources'][source]))
        with self.store.db() as db:
            db.execute('UPDATE schedule_updates SET updated_at=? WHERE channel=? AND day=?',
                       ((self.now-timedelta(hours=age)).isoformat(),cid,day.isoformat()))

    def quality_report(self,pid):
        return self.epg.report(pid,self.cfg,self.cfg['sources'],now=self.now)

    def test_quality_counts_actual_coverage_not_matches(self):
        pid=self.playlist('tvg-id="yandex.1",News','tvg-id="tricolor.2",Sports',
                          'tvg-id="yandex.1",News',',Unknown')
        self.full_day('yandex.1','News',0)
        self.full_day('yandex.1','News',1)
        report=self.quality_report(pid)
        self.assertEqual(report['quality']['counts'],{'complete':1,'no_data':1})
        self.assertEqual(report['quality']['checked_ids'],2)
        self.assertEqual(report['quality']['not_exported_entries'],1)
        self.assertEqual(report['rows'][0]['quality']['coverage_percent'],100)
        self.assertEqual(report['rows'][0]['quality']['fresh_coverage_percent'],100)
        self.assertEqual(report['rows'][0]['quality'],report['rows'][2]['quality'])
        self.assertEqual(report['rows'][1]['quality']['gap_minutes'],1440)
        self.assertIsNone(report['rows'][3]['quality'])

    def test_quality_distinguishes_stale_and_wrong_scope(self):
        pid=self.playlist('tvg-id="yandex.1",News')
        self.full_day('yandex.1','News',0)
        self.full_day('yandex.1','News',1,age=49)
        q=self.quality_report(pid)['rows'][0]['quality']
        self.assertEqual(q['status'],'stale')
        self.assertEqual(q['coverage_percent'],100)
        self.assertEqual(q['fresh_coverage_percent'],50)
        self.assertEqual(q['stale_minutes'],720)
        # A real Store.put scope switch deletes all prior days. Simulate
        # an inconsistent legacy provenance row without replacing its events.
        with self.store.db() as db:
            day=(self.now.date()+timedelta(days=1)).isoformat()
            db.execute("UPDATE schedule_updates SET cache_scope='old region' WHERE channel=? AND day=?",('yandex.1',day))
        q=self.quality_report(pid)['rows'][0]['quality']
        self.assertEqual(q['status'],'unverified')
        self.assertEqual(q['unverified_minutes'],720)
        self.assertEqual(q['fresh_coverage_percent'],50)

    def test_quality_uses_routed_reserve_provenance(self):
        self.full_day('tricolor.4','News',0,age=49)
        self.full_day('yandex.1','News',0)
        self.full_day('yandex.1','News',1)
        g=self.groups.merge({'groups':[{'id':'tricolor.4','revision':0},{'id':'yandex.1','revision':0}],
                             'keep':'tricolor.4','priority':['tricolor.4','yandex.1']})
        pid=self.playlist('tvg-id="client.news",News')
        self.bind(pid,1,g['id'],g['revision'])
        q=self.quality_report(pid)['rows'][0]['quality']
        self.assertEqual(q['status'],'complete')
        self.assertEqual(q['sources'],['yandex.1'])
        self.assertTrue(q['reserve_used'])
        self.assertEqual(q['fresh_coverage_percent'],100)
        self.cfg['group_routing']=False
        q=self.quality_report(pid)['rows'][0]['quality']
        self.assertEqual(q['status'],'incomplete')
        self.assertEqual(q['freshness'],'stale')
        self.assertEqual(q['coverage_percent'],50)
        self.assertFalse(q['reserve_used'])

    def test_quality_respects_profile_window_and_gaps(self):
        pid=self.playlist('tvg-id="yandex.1",News')
        self.epg.update(pid,dict(archive_days=0,forward_days=0,revision=0),self.cfg)
        report=self.quality_report(pid)
        self.assertEqual(report['quality']['window_hours'],12)
        self.assertEqual(report['rows'][0]['quality']['status'],'no_data')
        self.full_day('yandex.1','News',0)
        q=self.quality_report(pid)['rows'][0]['quality']
        self.assertEqual(q['status'],'complete')
        self.assertEqual(q['gap_minutes'],0)
        self.epg.update(pid,dict(archive_days=0,forward_days=1,revision=1),self.cfg)
        self.assertEqual(self.quality_report(pid)['rows'][0]['quality']['coverage_percent'],100)
        # Remove the next day to expose a genuine twelve-hour gap.
        with self.store.db() as db:
            day=(self.now.date()+timedelta(days=1)).isoformat()
            db.execute('DELETE FROM programmes WHERE channel=? AND day=?',('yandex.1',day))
        q=self.quality_report(pid)['rows'][0]['quality']
        self.assertEqual(q['status'],'incomplete')
        self.assertEqual(q['gap_minutes'],720)

    def test_collection_demand_deduplicates_profiles_and_ignores_unresolved(self):
        from core.profile_collection import demands
        a=self.playlist('tvg-id="yandex.1",News','tvg-id="unknown",Other')
        b=self.playlist('tvg-id="external.news",News','tvg-id="tricolor.2",Sports')
        self.bind(b,1,'yandex.1')
        self.epg.update(a,dict(archive_days=0,forward_days=2,revision=0),self.cfg)
        self.epg.update(b,dict(archive_days=1,forward_days=6,revision=0),self.cfg)
        self.assertEqual(demands(self.epg,self.cfg,self.cfg['sources']),{'yandex.1':7,'tricolor.2':7})
        self.cfg['sources']['tricolor']['enabled']=False
        self.assertEqual(demands(self.epg,self.cfg,self.cfg['sources']),{'yandex.1':7})
        self.lib.delete(b)
        self.assertEqual(demands(self.epg,self.cfg,self.cfg['sources']),{'yandex.1':3})

    def test_collection_demand_excludes_output_id_conflict(self):
        from core.profile_collection import demands
        pid=self.playlist('tvg-id="shared",News','tvg-id="shared",Sports')
        self.bind(pid,1,'yandex.1');self.bind(pid,2,'tricolor.2')
        self.assertEqual(demands(self.epg,self.cfg,self.cfg['sources']),{})

    def test_profile_prefers_full_fresh_day_only_with_auto_quality(self):
        self.full_day('yandex.1','News',0)
        self.full_day('yandex.1','News',1)
        self.put('tricolor.4','News',0,'Partial primary')
        self.put('tricolor.4','News',1,'Partial tomorrow')
        g=self.groups.merge({'groups':[{'id':'tricolor.4','revision':0},{'id':'yandex.1','revision':0}],
                             'keep':'tricolor.4','priority':['tricolor.4','yandex.1']})
        pid=self.playlist('tvg-id="client.news",News')
        self.bind(pid,1,g['id'],g['revision'])
        self.epg.update(pid,dict(archive_days=0,forward_days=1,revision=0),self.cfg)
        self.assertEqual(self.quality_report(pid)['rows'][0]['quality']['coverage_percent'],50)
        updated=self.groups.update(g['id'],dict(name=g['custom_name'],aliases=g['aliases'],tvg_ids=g['tvg_ids'],
                                   revision=g['revision'],priority=['tricolor.4','yandex.1'],auto_quality=True))
        q=self.quality_report(pid)['rows'][0]['quality']
        self.assertEqual(q['coverage_percent'],100)
        self.assertEqual(q['sources'],['yandex.1'])
        self.assertTrue(q['reserve_used'])
        self.assertEqual(len([c for c in q['coverage_choices'] if c['day']>=self.now.date().isoformat()]),2)
        self.assertEqual(next(v for v in self.groups.all() if v['id']==g['id'])['primary'],'tricolor.4')
        self.assertEqual({p.findtext('title') for p in self.xml(pid).findall('programme')},{'Day 0','Day 1'})
        with self.store.db() as db:
            db.execute("UPDATE schedule_updates SET updated_at=? WHERE channel='yandex.1'",((self.now-timedelta(hours=49)).isoformat(),))
        q=self.quality_report(pid)['rows'][0]['quality']
        self.assertEqual(q['coverage_choices'],[])
        self.assertEqual(q['coverage_percent'],50)

    def test_full_horizon_reports_future_gaps_separately(self):
        pid=self.playlist('tvg-id="yandex.1",News')
        self.full_day('yandex.1','News',0)
        self.full_day('yandex.1','News',1)
        self.epg.update(pid,dict(archive_days=0,forward_days=3,revision=0),self.cfg)
        report=self.quality_report(pid)
        q=report['rows'][0]['quality']
        self.assertEqual(q['status'],'complete')
        self.assertEqual(q['horizon']['status'],'incomplete')
        self.assertEqual(report['quality']['horizon_hours'],84)
        self.assertEqual(report['quality']['horizon_counts'],{'incomplete':1})
        self.assertLess(q['horizon']['coverage_percent'],100)
