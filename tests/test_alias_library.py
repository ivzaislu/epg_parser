import tempfile
import unittest
from datetime import datetime,timezone,timedelta
from pathlib import Path
from core.store import Store
from core.models import Channel,Programme
from core.channel_groups import ChannelGroups,Conflict
from core.alias_library import report,apply


class AliasLibraryTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store=Store(Path(tmp.name)/'epg.sqlite')
        self.groups=ChannelGroups(self.store)
        self.now=datetime.now(timezone.utc)
        self.put('yandex','1','Original')
        self.put('tricolor','2','Other HD')
        self.groups.update('yandex.1',{'name':'Custom','aliases':[],'tvg_ids':['playlist-id'],'revision':0})

    def put(self,source,cid,name,verified=True):
        self.store.put(source,Channel(cid,name,name_verified=verified),self.now.date(),
                       [Programme(self.now,'Broadcast',self.now+timedelta(hours=1))])

    def row(self,cid):
        return next(r for r in report(self.groups)['channels'] if r['id']==cid)

    def request(self,cid):
        r=self.row(cid)
        return {'id':cid,'revision':r['revision'],'names':[p['value'] for p in r['suggestions']]}

    def test_suggest_and_apply_without_changing_raw_or_tvg_ids(self):
        before=self.store.snapshot(now=self.now)
        r=self.row('yandex.1')
        self.assertEqual([p['value'] for p in r['suggestions']],['Original'])
        self.assertEqual(apply(self.groups,{'channels':[self.request('yandex.1')]}),{'channels':1,'added':1})
        r=self.row('yandex.1')
        self.assertEqual(r['aliases'],['Original'])
        self.assertEqual(r['tvg_ids'],['playlist-id'])
        self.assertFalse(r['suggestions'])
        self.assertEqual(self.store.snapshot(now=self.now),before)

    def test_conflict_and_unverified_block_suggestions(self):
        self.put('tricolor','3','Original')
        r=self.row('yandex.1')
        self.assertFalse(r['suggestions'])
        self.assertEqual(r['blocked'][0]['conflicts'],['tricolor.3'])
        self.assertEqual(report(self.groups)['counts']['conflicts'],1)
        self.put('yandex','4','Unverified',False)
        self.groups.update('yandex.4',{'name':'New','aliases':[],'tvg_ids':[],'revision':0})
        self.assertFalse(self.row('yandex.4')['suggestions'])

    def test_stale_batch_is_atomic(self):
        self.groups.update('tricolor.2',{'name':'Custom two','aliases':[],'tvg_ids':[],'revision':0})
        payload={'channels':[self.request('yandex.1'),self.request('tricolor.2')]}
        self.groups.update('tricolor.2',{'name':'Changed','aliases':[],'tvg_ids':[],'revision':1})
        with self.assertRaises(Conflict): apply(self.groups,payload)
        self.assertEqual(self.row('yandex.1')['aliases'],[])

    def test_old_group_restores_name_only_after_explicit_confirmation(self):
        g=self.groups.merge({'groups':[{'id':'yandex.1','revision':1},{'id':'tricolor.2','revision':0}],
                             'keep':'yandex.1','priority':['yandex.1','tricolor.2']})
        g=self.groups.update(g['id'],{'name':'Custom','aliases':[],'tvg_ids':g['tvg_ids'],'revision':g['revision']})
        self.assertEqual(set(self.request(g['id'])['names']),{'Original','Other HD'})
        apply(self.groups,{'channels':[self.request(g['id'])]})
        row=self.row(g['id'])
        self.assertEqual(set(row['aliases']),{'Original','Other HD'})
        self.groups.split(g['id'],{'revision':row['revision']})
        self.assertEqual(self.row('tricolor.2')['aliases'],[])
        self.assertEqual(self.row('yandex.1')['aliases'],[])

    def test_provenance_preserved_on_edit_and_restart(self):
        apply(self.groups,{'channels':[self.request('yandex.1')]})
        before=self.row('yandex.1')
        records={r['value']:r for r in before['alias_records']}
        self.assertEqual(records['Original']['provenance'][0]['origin'],'provider')
        self.assertEqual(records['Original']['provenance'][0]['raw_ids'],['yandex.1'])
        self.assertEqual(records['playlist-id']['provenance'][0]['origin'],'manual')
        self.groups.update('yandex.1',{'name':'Custom 2','aliases':['Original','Extra'],
                            'tvg_ids':['playlist-id'],'revision':before['revision']})
        self.groups=ChannelGroups(self.store)
        after={r['value']:r for r in self.row('yandex.1')['alias_records']}
        self.assertEqual(after['Original'],records['Original'])
        self.assertEqual(after['playlist-id'],records['playlist-id'])
        self.assertEqual(after['Extra']['provenance'][0]['origin'],'manual')

    def test_legacy_provenance_is_unknown_not_invented(self):
        with self.store.db() as db:
            db.execute("UPDATE logical_aliases SET provenance='[]'")
        self.groups=ChannelGroups(self.store)
        record=self.row('yandex.1')['alias_records'][0]
        self.assertEqual(record['status'],'accepted')
        self.assertEqual(record['provenance'][0]['origin'],'legacy')
        self.assertIsNone(record['provenance'][0]['added_at'])
        self.assertIsNone(record['provenance'][0]['last_seen_at'])

    def test_shared_alias_provenance_survives_merge_and_split(self):
        for cid in ('yandex.1','tricolor.2'):
            r=self.row(cid)
            self.groups.update(cid,{'name':r['name'],'aliases':['Shared'],'tvg_ids':r['tvg_ids'],'revision':r['revision']})
        def shared(cid):
            return next(r for r in self.row(cid)['alias_records'] if r['value']=='Shared')
        original={cid:shared(cid) for cid in ('yandex.1','tricolor.2')}
        g=self.groups.merge({'groups':[{'id':cid,'revision':self.row(cid)['revision']} for cid in original],
                             'keep':'yandex.1','priority':['yandex.1','tricolor.2']})
        self.assertEqual({r['owner'] for r in shared('yandex.1')['provenance']},set(original))
        self.groups.split(g['id'],{'revision':g['revision']})
        for cid in original: self.assertEqual(shared(cid),original[cid])

    def test_extension_and_combination_undo_restore_alias_metadata(self):
        def add(source,cid,name):
            self.put(source,cid,name)
            rid=source+'.'+cid
            self.groups.update(rid,{'name':name,'aliases':['Alias '+cid],'tvg_ids':[],'revision':0})
            return rid
        def merge(ids):
            return self.groups.merge({'groups':[{'id':cid,'revision':self.row(cid)['revision']} for cid in ids],
                'keep':ids[0],'priority':[m['id'] for cid in ids for g in self.groups.all() if g['id']==cid for m in g['members']]})
        a=add('yandex','3','Three'); b=add('tricolor','4','Four')
        c=add('yandex','5','Five'); d=add('tricolor','6','Six')
        merge([a,b])
        before={cid:self.row(cid)['alias_records'] for cid in (a,c)}
        merge([a,c])
        self.groups.undo_merge(self.groups.merge_history()[0]['id'])
        for cid in before: self.assertEqual(self.row(cid)['alias_records'],before[cid])
        merge([c,d])
        before={cid:self.row(cid)['alias_records'] for cid in (a,c)}
        merge([a,c])
        self.groups.undo_merge(self.groups.merge_history()[0]['id'])
        for cid in before: self.assertEqual(self.row(cid)['alias_records'],before[cid])
