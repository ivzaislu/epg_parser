import tempfile
import unittest
from datetime import datetime,timezone,timedelta
from pathlib import Path
from core.store import Store
from core.models import Channel,Programme
from core.channel_groups import ChannelGroups
from core.channel_lookup import lookup,ChannelIndex


class ChannelLookupTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store=Store(Path(tmp.name)/'epg.sqlite')
        self.groups=ChannelGroups(self.store)
        self.now=datetime.now(timezone.utc)
        self.put('yandex','1','Discovery HD')
        self.put('tricolor','2','Other')
        self.groups.update('yandex.1',{'name':'Discovery HD','aliases':['Дискавери'],
                                      'tvg_ids':['discovery.example'],'revision':0})

    def put(self,source,cid,name,verified=True):
        self.store.put(source,Channel(cid,name,name_verified=verified),self.now.date(),
                       [Programme(self.now,'Broadcast',self.now+timedelta(hours=1))])

    def find(self,name='',tvg_id=''):
        return lookup(self.groups,name,tvg_id)

    def test_exact_name_alias_and_ids_have_distinct_statuses(self):
        self.assertEqual(self.find('  DISCOVERY   HD  ')['status'],'suggested')
        self.assertEqual(self.find('ДИСКАВЕРИ')['selected'],'yandex.1')
        self.assertFalse(self.find('Дискавери')['automatic'])
        self.assertTrue(self.find('Discovery HD','DISCOVERY.EXAMPLE')['automatic'])
        self.assertEqual(self.find(tvg_id='yandex.1')['selected'],'yandex.1')
        self.assertEqual(self.find(tvg_id='YANDEX.1')['status'],'not_found')
        self.assertEqual(self.find('Other','discovery.example')['status'],'id_name_conflict')
        self.assertEqual(self.find('Unknown','discovery.example')['status'],'id_name_conflict')
        self.assertEqual(self.find('Discovery')['status'],'review')

    def test_ambiguity_and_conflicting_versions_never_automatically_selected(self):
        self.put('tricolor','3','Discovery HD')
        self.assertEqual(self.find('Discovery HD')['status'],'ambiguous')
        self.assertFalse(self.find('Discovery HD','discovery.example')['automatic'])
        self.put('yandex','4','Discovery +2')
        r=self.find('Discovery +2','discovery.example')
        self.assertFalse(r['automatic'])
        self.assertIn('shift_version',next(c for c in r['candidates'] if c['id']=='yandex.1')['blockers'])
        self.assertEqual(self.find('Discovery +2')['selected'],'yandex.4')

    def test_rejected_unverified_and_held(self):
        self.put('yandex','3','Unverified',False)
        self.assertEqual(self.find('Unverified')['status'],'review')
        g=next(g for g in self.groups.all() if g['id']=='yandex.1')
        self.groups.update(g['id'],{'name':'New','aliases':[],'tvg_ids':g['tvg_ids'],'revision':g['revision']})
        self.assertEqual(self.find('Дискавери')['status'],'not_found')
        self.assertFalse(self.find('Дискавери','discovery.example')['automatic'])
        with self.store.db() as db:
            db.execute('INSERT INTO logical_group_holds VALUES (?,?,?)',('yandex.1',self.now.isoformat(),'conflict'))
        self.assertEqual(self.find(tvg_id='discovery.example')['status'],'blocked')

    def test_group_raw_ids_resolve_to_one_identity_and_no_writes(self):
        g=self.groups.merge({'groups':[{'id':'yandex.1','revision':1},{'id':'tricolor.2','revision':0}],
                             'keep':'yandex.1','priority':['yandex.1','tricolor.2']})
        before=self.groups.all()
        with self.store.db() as db:
            db.execute('BEGIN')
            index=ChannelIndex(self.groups,db)
            r=index.lookup(tvg_id='tricolor.2')
            self.assertEqual(r['selected'],g['id'])
            self.assertTrue(r['automatic'])
            self.assertEqual(index.lookup('Other')['candidate_count'],1)
        self.assertEqual(self.groups.all(),before)

    def test_result_limit_and_validation(self):
        for i in range(55): self.put('tricolor',str(100+i),'Crowded')
        r=self.find('Crowded')
        self.assertEqual(r['candidate_count'],55)
        self.assertEqual(len(r['candidates']),50)
        self.assertTrue(r['truncated'])
        self.assertFalse(r['automatic'])
        with self.assertRaises(ValueError): self.find()
        with self.assertRaises(ValueError): self.find('x'*161)
