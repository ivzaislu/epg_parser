import json
import tempfile
import unittest
from datetime import datetime,timezone,timedelta
from pathlib import Path
from core.store import Store
from core.models import Channel,Programme
from core.channel_groups import ChannelGroups,Conflict
from core.alias_transfer import export,parse,transfer,SCHEMA


class AliasTransferTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.now=datetime.now(timezone.utc)
        self.src=self.make(Path(tmp.name)/'source.sqlite')
        self.dst=self.make(Path(tmp.name)/'destination.sqlite')

    def make(self,path):
        store=Store(path)
        groups=ChannelGroups(store)
        for source,cid,name in [('yandex','1','Original'),('tricolor','2','Other')]:
            store.put(source,Channel(cid,name,name_verified=True),self.now.date(),
                      [Programme(self.now,'Broadcast',self.now+timedelta(hours=1))])
        return groups

    def group(self,groups,gid='yandex.1'):
        return next(g for g in groups.all() if g['id']==gid)

    def row(self,gid='yandex.1',value='New alias',kind='name',status='accepted',raw_id=''):
        return dict(group_id=gid,members=[gid],kind=kind,status=status,value=value,
                    provenance=[],raw_id=raw_id,rejected_at=self.now.isoformat() if status=='rejected' else None)

    def payload(self,*rows):
        return json.dumps({'schema':SCHEMA,'rows':rows},ensure_ascii=False).encode()

    def test_roundtrip_json_csv_provenance_and_rejections(self):
        self.src.update('yandex.1',{'name':'Custom','revision':0,'aliases':['Old','+Formula',"'Literal"],
                                   'tvg_ids':['epg.example']})
        self.src.update('yandex.1',{'name':'Custom','revision':1,'aliases':['+Formula',"'Literal"],
                                   'tvg_ids':['epg.example']})
        raw=export(self.src,'json').encode()
        csv=export(self.src,'csv').encode()
        self.assertEqual(parse(raw,'json'),parse(csv,'csv'))
        self.assertIn("'+Formula",csv.decode())
        before=self.dst.store.snapshot(now=self.now)
        p=transfer(self.dst,csv,'csv')
        self.assertEqual(p['applicable'],4)
        self.assertEqual(self.group(self.dst)['aliases'],[])
        result=transfer(self.dst,csv,'csv',token=p['token'])
        self.assertEqual(result['applied'],4)
        g=self.group(self.dst)
        self.assertEqual(set(g['aliases']),{'+Formula',"'Literal"})
        self.assertEqual(g['tvg_ids'],['epg.example'])
        self.assertEqual(g['name'],'Original')
        self.assertEqual(self.dst.store.snapshot(now=self.now),before)
        rows=parse(export(self.dst,'json').encode(),'json')
        alias=next(r for r in rows if r['value']=='+Formula')
        self.assertEqual([p['origin'] for p in alias['provenance']],['manual','import'])
        rejected=next(r for r in rows if r['status']=='rejected')
        self.assertEqual(rejected,next(r for r in parse(raw,'json') if r['status']=='rejected'))
        self.assertEqual(transfer(self.dst,raw,'json')['counts'],{'known':4})

    def test_conflicts_unknown_members_and_limit(self):
        self.dst.update('tricolor.2',{'name':'Other','revision':0,'aliases':[],
                                    'tvg_ids':['occupied']})
        rows=[self.row(value='Other'),self.row(value='occupied',kind='tvg_id'),
              self.row(value='yandex.1',kind='tvg_id'),
              self.row(gid='yandex.99'),dict(self.row(value='Wrong group'),members=['yandex.1','tricolor.2']),
              self.row(value='Safe'),self.row(value='Safe')]
        payload=self.payload(*rows)
        p=transfer(self.dst,payload,'json')
        self.assertEqual([r['result'] for r in p['rows']],
                         ['name_conflict','id_conflict','internal_id','unknown_channel','changed_members','new','duplicate'])
        self.assertEqual(transfer(self.dst,payload,'json',token=p['token'])['applied'],1)
        self.assertEqual(self.group(self.dst)['aliases'],['Safe'])
        p=transfer(self.dst,self.payload(*(self.row(value='Alias '+str(i)) for i in range(50))),'json')
        self.assertEqual(p['counts'],{'limit':50})

    def test_stale_plan_and_incoming_conflicts(self):
        payload=self.payload(self.row(value='Unique'))
        p=transfer(self.dst,payload,'json')
        self.dst.update('tricolor.2',{'name':'Unique','revision':0,'aliases':[],'tvg_ids':[]})
        with self.assertRaises(Conflict): transfer(self.dst,payload,'json',token=p['token'])
        self.assertEqual(self.group(self.dst)['aliases'],[])
        p=transfer(self.dst,self.payload(self.row(value='Shared'),self.row('tricolor.2','Shared')),'json')
        self.assertEqual(p['counts'],{'name_conflict':2})

    def test_no_override_of_rejections_or_existing_aliases(self):
        self.dst.update('yandex.1',{'name':'','revision':0,'aliases':['Keep','Removed'],'tvg_ids':[]})
        self.dst.update('yandex.1',{'name':'','revision':1,'aliases':['Keep'],'tvg_ids':[]})
        p=transfer(self.dst,self.payload(self.row(value='Removed'),
                   self.row(value='Keep',status='rejected',raw_id='yandex.1'),
                   self.row(value='Mixed'),self.row(value='Mixed',status='rejected',raw_id='yandex.1')),'json')
        self.assertEqual([r['result'] for r in p['rows']],
                         ['rejected','accepted_conflict','rejected','accepted_conflict'])
        self.assertEqual(p['applicable'],0)
        self.assertEqual(self.group(self.dst)['aliases'],['Keep'])

    def test_invalid_format_and_provenance(self):
        with self.assertRaises(ValueError): parse(b'{}','json')
        with self.assertRaises(ValueError): parse(b'group_id,value\n1,Name','csv')
        with self.assertRaises(ValueError): parse(self.payload(dict(self.row(),provenance=[{'origin':'invented'}])),'json')
