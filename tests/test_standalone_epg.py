import tempfile
import unittest
from pathlib import Path
from datetime import datetime,timedelta,timezone
from xml.etree import ElementTree as ET
from core.store import Store
from core.models import Channel,Programme
from core.channel_groups import ChannelGroups,Conflict
from core.iptv_playlists import PlaylistLibrary,parse
from core.iptv_matches import PlaylistMatches
from core.iptv_epg import PlaylistEPG
from core.standalone_epg import StandaloneEPG
from core.profile_collection import demands
from core.progress import collection_scope


class StandaloneTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store=Store(Path(tmp.name)/'epg.sqlite')
        self.groups=ChannelGroups(self.store)
        self.library=PlaylistLibrary(self.store)
        self.matches=PlaylistMatches(self.groups)
        self.iptv=PlaylistEPG(self.matches)
        self.epg=StandaloneEPG(self.matches)
        self.now=datetime.now(timezone.utc).replace(hour=12,minute=0,second=0,microsecond=0)
        self.config={'archive_days':3,'sources':{s:{'enabled':True,'timezone':'UTC','interval_hours':48,'days_forward':5} for s in ('yandex','tricolor')}}
        self.a='yandex.1';self.b='tricolor.2'
        for cid in (self.a,self.b):
            source,local=cid.split('.')
            for offset in (-1,0,1):
                day=self.now.date()+timedelta(days=offset)
                start=datetime.combine(day,datetime.min.time(),timezone.utc)
                self.store.put(source,Channel(local,'News',name_verified=True),day,[Programme(start,'News',start+timedelta(days=1))],cache_scope=collection_scope(self.config['sources'][source]))
        with self.store.db() as db:
            db.execute('UPDATE schedule_updates SET updated_at=?',((self.now-timedelta(hours=1)).isoformat(),))
        self.pid=self.epg.create('Favorite')['id']

    def save(self,entries,revision=1,**kw):
        return self.epg.update(self.pid,dict({'name':'Favorite','archive_days':0,'forward_days':0,'revision':revision,'entries':entries},**kw),self.config)

    def entry(self,gid,oid=None,revision=0):
        return {'group_id':gid,'output_id':oid or gid,'revision':revision}

    def xml(self):
        return ET.fromstring(self.epg.xml(self.pid,self.config,self.config['sources'],self.now)[0])

    def report(self):
        return self.epg.report(self.pid,self.config,self.config['sources'],self.now)

    def test_create_export_delete_without_playlist(self):
        self.save([self.entry(self.a,'client.news')])
        self.assertEqual(self.library.list(),[])
        xml=self.xml()
        self.assertEqual([x.get('id') for x in xml.findall('channel')],['client.news'])
        self.assertEqual([x.get('channel') for x in xml.findall('programme')],['client.news'])
        self.assertEqual(self.report()['quality']['counts'],{'complete':1})
        self.assertEqual(self.epg.list()[0]['channels'],1)
        self.epg.delete(self.pid,2)
        with self.assertRaises(KeyError): self.report()
        self.assertEqual(len(self.groups.all()),2)

    def test_profile_validation_and_revision(self):
        with self.assertRaises(ValueError): self.save([self.entry(self.a,'ABC'),self.entry(self.b,'abc')])
        with self.assertRaises(Conflict): self.save([self.entry(self.a,revision=None)])
        self.save([self.entry(self.a)])
        with self.assertRaises(Conflict): self.save([])
        with self.assertRaises(Conflict): self.epg.delete(self.pid,1)
        self.save([self.entry(self.a,'other.id',None)],2)
        self.assertEqual(self.xml().find('channel').get('id'),'other.id')

    def test_group_membership_and_hold(self):
        self.save([self.entry(self.a)])
        g=self.groups.merge({'groups':[{'id':self.a,'revision':0},{'id':self.b,'revision':0}],'keep':self.a,'priority':[self.a,self.b]})
        self.assertEqual(self.report()['rows'][0]['status'],'stale')
        self.assertEqual(self.xml().findall('channel'),[])
        self.save([self.entry(self.a,revision=g['revision'])],2)
        updated=self.groups.update(g['id'],{'name':g['custom_name'],'aliases':g['aliases'],'tvg_ids':g['tvg_ids'],'revision':g['revision'],'priority':[self.b,self.a]})
        self.assertEqual(self.report()['rows'][0]['source_id'],self.b)
        self.assertEqual(self.xml().find('channel').get('id'),self.a)
        with self.store.db() as db:
            db.execute('INSERT INTO logical_group_holds VALUES (?,?,?)',(self.a,self.now.isoformat(),'conflict'))
        self.assertEqual(self.report()['rows'][0]['status'],'held')
        self.assertEqual(self.xml().findall('channel'),[])

    def test_shared_collection_demands_and_independence(self):
        self.save([self.entry(self.a)],forward_days=2)
        raw=b'#EXTM3U\n#EXTINF:-1 tvg-id="yandex.1",News\nhttps://example.invalid/stream\n'
        pid=self.library.save('IPTV',raw,parse(raw)['token'])['id']
        self.iptv.update(pid,{'archive_days':0,'forward_days':5,'revision':0},self.config)
        # Both independent raw channels are named News. The exact ID is
        # deliberately not auto-matched when a second group owns the name.
        self.assertEqual(demands(self.iptv,self.config,self.config['sources'],self.epg),{self.a:3})
        self.matches.edit(pid,dict(index=1,action='bind',group_id=self.a,revision=0,expected=None))
        self.assertEqual(demands(self.iptv,self.config,self.config['sources'],self.epg),{self.a:6})
        self.assertEqual(self.library.original(pid),raw)
        self.config['sources']['yandex']['enabled']=False
        self.assertEqual(demands(self.iptv,self.config,self.config['sources'],self.epg),{})
        self.assertEqual(self.report()['rows'][0]['status'],'source_disabled')

    def test_readable_profile_paths_and_rename(self):
        self.save([self.entry(self.a)],name='LunaTV')
        self.assertEqual(self.report()['slug'],'lunatv')
        for ref in ('lunatv','favorite',self.pid):
            self.assertEqual(self.epg.xml(ref,self.config,self.config['sources'],self.now)[0],
                             self.epg.xml(self.pid,self.config,self.config['sources'],self.now)[0])
        with self.assertRaises(Conflict): self.epg.create('LUNATV')
        with self.assertRaises(Conflict): self.epg.create('Favorite')
        self.save([self.entry(self.a,revision=None)],2,name='Luna TV')
        self.assertEqual(self.report()['slug'],'luna-tv')
        self.assertEqual(self.epg.report('lunatv',self.config,self.config['sources'],self.now)['id'],self.pid)
        self.epg.delete(self.pid,3)
        for ref in ('luna-tv','lunatv','favorite',self.pid):
            with self.assertRaises(KeyError): self.epg.xml(ref,self.config,self.config['sources'],self.now)

    def test_migration_of_duplicate_names_is_idempotent(self):
        other=self.epg.create('Other')['id']
        with self.store.db() as db:
            db.execute('DROP TABLE standalone_epg_paths')
            db.execute("UPDATE standalone_epg_profiles SET name='LunaTV'")
        migrated=StandaloneEPG(self.matches)
        rows=migrated.list()
        self.assertEqual({r['slug'] for r in rows},{'lunatv','lunatv-2'})
        self.assertEqual({r['id'] for r in rows},{self.pid,other})
        self.assertEqual(StandaloneEPG(self.matches).list(),rows)
        for row in rows:
            self.assertEqual(migrated.report(row['slug'],self.config,self.config['sources'],self.now)['id'],row['id'])

    def test_slug_safety(self):
        from core.standalone_epg import profile_slug
        self.assertEqual(profile_slug('  Luna / TV  '),'luna-tv')
        self.assertEqual(profile_slug('Русское ТВ'),'русское-тв')
        self.assertEqual(profile_slug('..'),'profile')
        self.assertEqual(profile_slug('a'*32),'profile-'+'a'*32)

    def test_imported_profile_paths_share_namespace(self):
        raw=b'#EXTM3U\n#EXTINF:-1 tvg-id="yandex.1",News\nhttps://example.invalid/stream\n'
        imported=self.library.save('Favorite',raw,parse(raw)['token'])
        self.assertEqual(imported['slug'],'favorite-2')
        self.assertEqual(self.library.slug(imported['id']),'favorite-2')
        with self.store.db() as db:
            self.assertEqual(self.library.resolve_path(db,'favorite-2'),imported['id'])
        with self.assertRaises(Conflict): self.epg.create('favorite-2')
        with self.assertRaises(Conflict): self.save([],name='favorite-2')
        self.assertEqual(self.report()['slug'],'favorite')
        self.assertEqual(self.library.original(imported['id']),raw)
        # Reopening an existing library keeps both links.
        self.assertEqual(PlaylistLibrary(self.store).list()[0]['slug'],'favorite-2')
        self.library.delete(imported['id'])
        with self.store.db() as db:
            with self.assertRaises(KeyError): self.library.resolve_path(db,'favorite-2')

    def test_migrate_existing_imported_profile(self):
        raw=b'#EXTM3U\n#EXTINF:-1 tvg-id="yandex.1",News\nhttps://example.invalid/stream\n'
        p=self.library.save('LunaTV',raw,parse(raw)['token'])
        self.matches.edit(p['id'],dict(index=1,action='bind',group_id=self.a,revision=0,expected=None))
        before=self.iptv.xml(p['id'],self.config,self.config['sources'],self.now)[0]
        with self.store.db() as db:
            db.execute('DROP TABLE iptv_profile_paths')
        library=PlaylistLibrary(self.store)
        self.assertEqual(library.slug(p['id']),'lunatv')
        self.assertEqual(library.original(p['id']),raw)
        self.assertEqual(self.iptv.xml(p['id'],self.config,self.config['sources'],self.now)[0],before)
