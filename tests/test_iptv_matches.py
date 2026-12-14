import tempfile
import unittest
from pathlib import Path
from datetime import datetime, timezone, timedelta
from core.store import Store
from core.models import Channel, Programme
from core.channel_groups import ChannelGroups, Conflict
from core.iptv_playlists import PlaylistLibrary, parse
from core.iptv_matches import PlaylistMatches


class PlaylistMatchTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store=Store(Path(tmp.name)/'epg.sqlite')
        self.groups=ChannelGroups(self.store)
        self.lib=PlaylistLibrary(self.store)
        self.matches=PlaylistMatches(self.groups)
        self.now=datetime.now(timezone.utc)
        self.put('yandex','1','News')
        self.put('tricolor','2','Sports')
        self.put('yandex','3','News +2')

    def put(self,source,cid,name):
        self.store.put(source,Channel(cid,name,name_verified=True),self.now.date(),
            [Programme(self.now,'Broadcast',self.now+timedelta(hours=1))])

    def playlist(self,*entries,header='#EXTM3U'):
        data=(header+'\n'+'\n'.join('#EXTINF:-1 '+e+'\nhttps://example.invalid/private' for e in entries)+'\n').encode()
        return self.lib.save('IPTV',data,parse(data)['token'])['id']

    def report(self,pid):
        return self.matches.report(pid)['rows']

    def edit(self,pid,i,action,gid=None,revision=None,expected=None):
        return self.matches.edit(pid,dict(index=i,action=action,group_id=gid,revision=revision,expected=expected))

    def test_exact_id_and_name_suggestions_are_distinct(self):
        pid=self.playlist('tvg-id="yandex.1" tvg-name="News",News',
                          'tvg-id="unknown",Sports',
                          'tvg-id="yandex.1" tvg-name="Sports",News',
                          'tvg-id="yandex.3",News +2',
                          'tvg-id="yandex.1" tvg-shift="2",News',
                          ',Unknown channel')
        before=self.groups.all()
        original=self.lib.original(pid)
        r=self.report(pid)
        self.assertEqual([x['status'] for x in r],
                         ['matched_id','suggested','conflict','matched_id','blocked','not_found'])
        self.assertEqual(self.matches.automatic(pid),{'added':2})
        self.assertEqual(self.matches.automatic(pid),{'added':0})
        r=self.report(pid)
        self.assertEqual(r[0]['status'],'bound')
        self.assertEqual(r[0]['binding']['mode'],'auto')
        self.assertEqual(r[3]['binding']['id'],'yandex.3')
        self.assertEqual(r[1]['status'],'suggested')
        self.assertEqual(self.groups.all(),before)
        self.assertEqual(self.lib.original(pid),original)

    def test_manual_binding_ignore_clear_and_stale_request(self):
        pid=self.playlist(',Sports',',Unknown')
        self.edit(pid,1,'bind','tricolor.2',0)
        self.edit(pid,2,'ignore')
        r=self.report(pid)
        self.assertEqual([x['status'] for x in r],['bound','ignored'])
        self.assertEqual(r[0]['binding']['mode'],'manual')
        with self.assertRaises(Conflict): self.edit(pid,1,'clear')
        self.edit(pid,1,'clear',expected=r[0]['binding']['updated_at'])
        self.assertEqual(self.report(pid)[0]['status'],'suggested')
        self.assertEqual(self.matches.automatic(pid),{'added':0})
        self.edit(pid,2,'clear',expected=r[1]['binding']['updated_at'])
        self.assertEqual(self.report(pid)[1]['status'],'not_found')

    def test_stale_membership_and_hold_do_not_reassign(self):
        pid=self.playlist('tvg-id="yandex.1",News')
        self.matches.automatic(pid)
        self.put('tricolor','4','News')
        g=self.groups.merge({'groups':[{'id':'yandex.1','revision':0},{'id':'tricolor.4','revision':0}],
                             'keep':'yandex.1','priority':['yandex.1','tricolor.4']})
        self.assertEqual(self.report(pid)[0]['status'],'stale')
        self.assertEqual(self.matches.automatic(pid),{'added':0})
        old=self.report(pid)[0]['binding']['updated_at']
        self.edit(pid,1,'bind',g['id'],g['revision'],old)
        self.assertEqual(self.report(pid)[0]['status'],'bound')
        with self.store.db() as db:
            db.execute('INSERT INTO logical_group_holds VALUES (?,?,?)',
                       (g['id'],self.now.isoformat(),'conflict'))
        self.assertEqual(self.report(pid)[0]['status'],'stale')

    def test_header_shift_and_wrong_version_are_blocked(self):
        pid=self.playlist('tvg-id="yandex.1",News',header='#EXTM3U tvg-shift="1"')
        self.assertEqual(self.report(pid)[0]['status'],'blocked')
        with self.assertRaises(Conflict): self.edit(pid,1,'bind','yandex.1',0)
        pid=self.playlist('tvg-id="yandex.3",News')
        self.assertEqual(self.matches.automatic(pid),{'added':0})
        with self.assertRaises(Conflict): self.edit(pid,1,'bind','yandex.3',0)

    def test_playlist_deletion_cascades_and_alias_rejection_blocks(self):
        pid=self.playlist('tvg-id="yandex.1",News')
        self.edit(pid,1,'bind','yandex.1',0)
        with self.store.db() as db:
            self.groups._set_alias_rejections(db,['yandex.1'],'name',['News'],True)
        self.assertEqual(self.report(pid)[0]['status'],'stale')
        self.lib.delete(pid)
        with self.store.db() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM iptv_matches').fetchone()[0],0)
        with self.assertRaises(KeyError): self.report(pid)

    def test_learning_review_preserves_original_and_output_id(self):
        from core.iptv_learning import learn
        from core.alias_transfer import export,parse as parse_aliases
        pid=self.playlist('tvg-id="external.news" tvg-name="News HD",News Live')
        self.edit(pid,1,'bind','yandex.1',0)
        original=self.lib.original(pid)
        before=self.groups.all()
        self.assertEqual(self.report(pid)[0]['output_id'],'yandex.1')
        p=learn(self.matches,pid)
        self.assertEqual(p['applicable'],3)
        self.assertEqual(p['assigned'],1)
        self.assertEqual(self.groups.all(),before)
        result=learn(self.matches,pid,token=p['token'])
        self.assertEqual(result['applied'],3)
        g=next(g for g in self.groups.all() if g['id']=='yandex.1')
        self.assertEqual(set(g['aliases']),{'News HD','News Live'})
        self.assertEqual(g['tvg_ids'],['external.news'])
        self.assertEqual(self.lib.original(pid),original)
        self.assertEqual(self.report(pid)[0]['status'],'bound')
        self.assertEqual(learn(self.matches,pid)['applicable'],0)
        self.assertTrue(all(r['provenance'][0]['origin']=='iptv' for r in parse_aliases(export(self.groups,'json').encode(),'json')))
        with self.assertRaises(Conflict): learn(self.matches,pid,token=p['token'])

    def test_learning_conflicts_and_unconfirmed_entries(self):
        from core.iptv_learning import learn
        pid=self.playlist('tvg-id="shared",Shared Name','tvg-id="shared",Other stream',
                          'tvg-id="tricolor.2",Sports')
        self.edit(pid,1,'bind','yandex.1',0)
        self.edit(pid,3,'bind','yandex.1',0)
        p=learn(self.matches,pid)
        self.assertEqual({r['value']:r['result'] for r in p['rows']},
                         {'Shared Name':'new','shared':'playlist_conflict',
                          'Sports':'name_conflict','tricolor.2':'internal_id'})
        self.assertEqual(p['applicable'],1)
        self.assertIsNone(self.report(pid)[1]['output_id'])

    def test_learning_ignores_auto_and_stale_bindings(self):
        from core.iptv_learning import learn
        pid=self.playlist('tvg-id="yandex.1",News')
        self.matches.automatic(pid)
        self.assertEqual(learn(self.matches,pid)['rows'],[])
        self.assertEqual(learn(self.matches,pid)['assigned'],1)
        self.assertEqual(self.report(pid)[0]['output_id'],'yandex.1')
        with self.store.db() as db:
            db.execute('INSERT INTO logical_group_holds VALUES (?,?,?)',
                       ('yandex.1',self.now.isoformat(),'conflict'))
        self.assertIsNone(self.report(pid)[0]['output_id'])
        self.assertEqual(learn(self.matches,pid)['assigned'],0)

    def test_spelling_hints_and_quality_are_separate(self):
        self.put('yandex','4','BBC One')
        self.put('tricolor','5','Nature HD')
        pid=self.playlist('tvg-id="external.bbc" tvg-name="BBC-One",BBC One',
                          'tvg-id="yandex.4",BBC_One',
                          ',Nature (HD)',',Nature')
        before=self.groups.all()
        r=self.report(pid)
        self.assertEqual([x['status'] for x in r],
                         ['format_suggested','format_suggested','format_suggested','variant_suggested'])
        self.assertEqual([x['selected'] for x in r],['yandex.4','yandex.4','tricolor.5','tricolor.5'])
        self.assertEqual(self.matches.automatic(pid),{'added':0})
        self.assertEqual(self.matches.automatic(pid,include_names=True),{'added':3})
        self.assertEqual([x['status'] for x in self.report(pid)],
                         ['bound','bound','bound','variant_suggested'])
        self.assertEqual(self.report(pid)[0]['binding']['mode'],'name')
        self.assertEqual(self.groups.all(),before)

    def test_new_competitor_invalidates_batch_name_binding(self):
        self.put('yandex','4','BBC One')
        pid=self.playlist(',BBC-One')
        self.matches.automatic(pid,include_names=True)
        self.assertEqual(self.report(pid)[0]['status'],'bound')
        self.put('tricolor','5','BBC-One')
        self.assertEqual(self.report(pid)[0]['status'],'stale')
        self.assertEqual(self.matches.automatic(pid,include_names=True),{'added':0})

    def test_spelling_never_overrides_conflicting_id_or_version(self):
        self.put('yandex','4','BBC One')
        self.put('tricolor','5','BBC One +2')
        self.put('tricolor','6','BBC One Europe')
        pid=self.playlist('tvg-id="tricolor.2",BBC-One',
                          ',BBC-One +3',',BBC-One Europe',',BBC-One 2',
                          'tvg-name="BBC-One",Sports')
        rows=self.report(pid)
        self.assertIsNone(rows[0]['selected'])
        self.assertIsNone(rows[1]['selected'])
        self.assertEqual(rows[2]['selected'],'tricolor.6')
        self.assertIsNone(rows[3]['selected'])
        self.assertIsNone(rows[4]['selected'])

    def test_rejected_spelling_and_competing_quality_variant(self):
        self.put('yandex','4','BBC One')
        self.put('tricolor','5','Nature HD')
        self.put('yandex','6','Nature SD')
        with self.store.db() as db:
            self.groups._set_alias_rejections(db,['yandex.4'],'name',['BBC One'],True)
        pid=self.playlist(',BBC-One',',Nature')
        rows=self.report(pid)
        self.assertEqual(rows[0]['status'],'blocked')
        self.assertIsNone(rows[1]['selected'])
        self.assertEqual(self.matches.automatic(pid,include_names=True),{'added':0})
