import tempfile
import unittest
from datetime import datetime,timezone,timedelta
from pathlib import Path
from core.store import Store
from core.models import Channel,Programme
from core.channel_groups import ChannelGroups,Conflict


class ChannelGroupTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store=Store(Path(temp.name)/'epg.sqlite')
        self.groups=ChannelGroups(self.store)
        self.now=datetime.now(timezone.utc)
        self.day=self.now.date()
        self.events=[Programme(self.now,'Broadcast',self.now+timedelta(hours=1))]
        for source,cid in [('yandex','29'),('tricolor','18_2x2')]:
            self.store.put(source,Channel(cid,'2x2',name_verified=True),self.day,self.events)

    def get(self,cid):
        return next(g for g in self.groups.all() if g['id']==cid)

    def data(self,**kw):
        return dict({'name':'2х2 HD','aliases':['2x2 HD','Дважды два'],
                     'tvg_ids':['2x2.ru'],'revision':0},**kw)

    def test_virtual_singletons_and_idempotent_schema(self):
        self.assertEqual(len(self.groups.all()),2)
        self.assertEqual(self.get('yandex.29')['revision'],0)
        with self.store.db() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM logical_channels').fetchone()[0],0)
        self.assertEqual(ChannelGroups(self.store).all(),self.groups.all())

    def test_edit_persists_without_touching_source_or_xml(self):
        before=self.store.xml({'yandex','tricolor'},now=self.now)
        saved=self.groups.update('yandex.29',self.data(),('yandex','tricolor'))
        self.assertEqual(saved['id'],'yandex.29')
        self.assertEqual(saved['revision'],1)
        self.assertEqual(saved['name'],'2х2 HD')
        self.assertEqual(saved['members'][0]['name'],'2x2')
        self.assertEqual(self.store.xml({'yandex','tricolor'},now=self.now),before)
        self.store.put('yandex',Channel('29','2x2 new',name_verified=True),self.day,self.events)
        self.assertEqual(ChannelGroups(self.store).all()[0]['revision'],1)
        self.assertEqual(self.get('yandex.29')['name'],'2х2 HD')
        reset=self.groups.update('yandex.29',self.data(name='',aliases=[],tvg_ids=[],revision=1))
        self.assertEqual(reset['name'],'2x2 new')
        self.assertEqual(reset['revision'],2)

    def test_conflicts_rollback(self):
        self.groups.update('yandex.29',self.data())
        with self.assertRaises(Conflict):
            self.groups.update('tricolor.18_2x2',self.data(tvg_ids=['2X2.RU']))
        self.assertEqual(self.get('tricolor.18_2x2')['revision'],0)
        with self.assertRaises(Conflict):
            self.groups.update('yandex.29',self.data(name='Stale'))
        self.assertEqual(self.get('yandex.29')['name'],'2х2 HD')
        for alias in ['tricolor.18_2x2','yandex.future','tv.future','future.1']:
            with self.assertRaises(Conflict):
                self.groups.update('tricolor.18_2x2',self.data(tvg_ids=[alias]),('future',))

    def test_validation(self):
        for data in [self.data(aliases=['Same','same']),self.data(name='bad\nname'),
                     self.data(revision=True),self.data(tvg_ids=['a']*51)]:
            with self.assertRaises(ValueError):
                self.groups.update('yandex.29',data)
        with self.assertRaises(KeyError):
            self.groups.update('unknown.1',self.data())

    def test_model_supports_multiple_members_without_merging_raw_data(self):
        with self.store.db() as db:
            db.execute("INSERT INTO logical_channels VALUES ('yandex.29','2x2','yandex.29',1)")
            db.executemany("INSERT INTO logical_members(raw_id,logical_id) VALUES (?,'yandex.29')",
                           [('yandex.29',),('tricolor.18_2x2',)])
        groups=self.groups.all()
        self.assertEqual(len(groups),1)
        self.assertEqual(len(groups[0]['members']),2)
        self.assertEqual(len(self.store.snapshot(now=self.now)[0]),2)
        self.assertEqual(len(self.store.snapshot(now=self.now)[1]),2)
        saved=self.groups.update('yandex.29',self.data(revision=1))
        self.assertEqual(len(saved['members']),2)
        self.assertEqual(saved['primary'],'yandex.29')

    def merge_payload(self,keep='yandex.29',priority=None):
        ids=['yandex.29','tricolor.18_2x2']
        return {'groups':[{'id':i,'revision':self.get(i)['revision']} for i in ids],
                'keep':keep,'priority':priority or ids}

    def test_merge_priority_split_and_raw_compatibility(self):
        y='yandex.29'; t='tricolor.18_2x2'
        self.groups.update(y,self.data(name='Яндекс 2x2',aliases=['Shared','Y'],tvg_ids=['y-id']))
        self.groups.update(t,self.data(name='Триколор 2x2',aliases=['shared','T'],tvg_ids=['t-id']))
        xml=self.store.xml({'yandex','tricolor'},now=self.now)
        before=self.store.snapshot(now=self.now)
        merged=self.groups.merge(self.merge_payload(priority=[t,y]))
        self.assertEqual(len(self.groups.all()),1)
        self.assertEqual(merged['id'],y)
        self.assertEqual(merged['primary'],t)
        self.assertEqual(merged['name'],'Яндекс 2x2')
        self.assertEqual([m['id'] for m in merged['members']],[t,y])
        self.assertEqual(set(merged['tvg_ids']),{'y-id','t-id'})
        self.assertEqual(self.store.snapshot(now=self.now),before)
        self.assertEqual(self.store.xml({'yandex','tricolor'},now=self.now),xml)
        edited=self.groups.update(y,self.data(name='New name',aliases=['Shared','T','new'],
                                 tvg_ids=['t-id','new-id'],revision=merged['revision'],priority=[y,t]))
        self.assertEqual([m['id'] for m in edited['members']],[y,t])
        self.groups=ChannelGroups(self.store)
        self.assertEqual(self.get(y)['primary'],y)
        self.groups.split(y,{'revision':edited['revision']})
        self.assertEqual(self.get(y)['name'],'New name')
        self.assertEqual(self.get(t)['name'],'Триколор 2x2')
        self.assertEqual(set(self.get(y)['aliases']),{'Shared','new'})
        self.assertEqual(set(self.get(t)['aliases']),{'Shared','T'})
        self.assertEqual(self.get(y)['tvg_ids'],['new-id'])
        self.assertEqual(self.get(t)['tvg_ids'],['t-id'])
        self.assertEqual(self.store.snapshot(now=self.now),before)

    def test_merge_rejects_stale_and_invalid_priority_without_mutation(self):
        payload=self.merge_payload()
        self.groups.update('yandex.29',self.data())
        before=self.groups.all()
        with self.assertRaises(Conflict): self.groups.merge(payload)
        payload=self.merge_payload(priority=['yandex.29','yandex.29'])
        with self.assertRaises(ValueError): self.groups.merge(payload)
        self.assertEqual(self.groups.all(),before)

    def test_split_rejects_stale_revision(self):
        merged=self.groups.merge(self.merge_payload())
        with self.assertRaises(Conflict):
            self.groups.split(merged['id'],{'revision':0})
        self.assertEqual(len(self.groups.all()),1)
        split=self.groups.split(merged['id'],{'revision':merged['revision']})
        self.assertEqual(len(split),2)
        for group in split:
            self.assertGreater(group['revision'],merged['revision'])


    def test_alternate_names_become_aliases_without_tvg_id_or_split_pollution(self):
        y='yandex.29';t='tricolor.18_2x2'
        self.groups.update(y,self.data(name='2x2',aliases=['Original'],tvg_ids=[]))
        self.groups.update(t,self.data(name='2x2 HD',aliases=['Another'],tvg_ids=[]))
        merged=self.groups.merge(self.merge_payload())
        self.assertEqual(set(merged['aliases']),{'Original','Another','2x2 HD'})
        self.assertEqual(merged['tvg_ids'],[])
        self.groups.split(y,{'revision':merged['revision']})
        self.assertEqual(self.get(y)['aliases'],['Original'])
        self.assertEqual(self.get(t)['aliases'],['Another'])
        self.assertEqual(self.get(t)['name'],'2x2 HD')
        self.assertIn(tuple(sorted((y,t))),self.groups.exclusions())


    def test_combine_groups_and_restore_exact_previous_groups(self):
        y='yandex.29';t='tricolor.18_2x2'
        for source,cid in [('yandex','30'),('tricolor','19')]:
            self.store.put(source,Channel(cid,'2x2 HD',name_verified=True),self.day,self.events)
        def merge(ids,keep,priority):
            return self.groups.merge({'groups':[{'id':i,'revision':self.get(i)['revision']} for i in ids],
                                      'keep':keep,'priority':priority})
        a=merge([y,'yandex.30'],y,[y,'yandex.30'])
        b=merge([t,'tricolor.19'],t,[t,'tricolor.19'])
        self.groups.update(y,self.data(name='First',aliases=['A'],tvg_ids=['a-id'],revision=a['revision']))
        self.groups.update(t,self.data(name='Second',aliases=['B'],tvg_ids=['b-id'],revision=b['revision']))
        before={g['id']:g for g in self.groups.all()}
        raw=self.store.snapshot(now=self.now)
        combined=merge([y,t],y,[y,'yandex.30',t,'tricolor.19'])
        self.assertEqual(len(combined['members']),4)
        self.assertEqual(combined['primary'],y)
        self.assertEqual(set(combined['aliases']),{'A','B','Second'})
        self.assertEqual(set(combined['tvg_ids']),{'a-id','b-id'})
        self.assertEqual(self.store.snapshot(now=self.now),raw)
        history=self.groups.merge_history()
        self.assertEqual(history[0]['mode'],'combine_manual')
        restored=self.groups.undo_merge(history[0]['id'])
        self.assertEqual(len(restored),2)
        for v in restored:
            self.assertGreater(v['revision'],combined['revision'])
            self.assertEqual({k:x for k,x in v.items() if k!='revision'},
                             {k:x for k,x in before[v['id']].items() if k!='revision'})
        self.assertEqual(len(self.groups.exclusions()),4)

    def test_combine_multiple_singletons_and_hold(self):
        y='yandex.29';t='tricolor.18_2x2'
        self.groups.merge(self.merge_payload())
        for cid in ('30','31'):
            self.store.put('yandex',Channel(cid,'2x2',name_verified=True),self.day,self.events)
        ids=[y,'yandex.30','yandex.31']
        data={'groups':[{'id':i,'revision':self.get(i)['revision']} for i in ids],
              'keep':y,'priority':[y,t,'yandex.30','yandex.31']}
        with self.store.db() as db:
            db.execute('INSERT INTO logical_group_holds VALUES (?,?,?)',(y,self.now.isoformat(),'conflict'))
        before=self.groups.all()
        with self.assertRaises(Conflict): self.groups.merge(data)
        self.assertEqual(self.groups.all(),before)
        with self.store.db() as db:
            db.execute('DELETE FROM logical_group_holds')
        group=self.groups.merge(data)
        self.assertEqual(len(group['members']),4)
        self.assertEqual(len(self.groups.undo_merge(self.groups.merge_history()[0]['id'])),3)


    def test_individual_time_offset_is_reversible_and_raw_unchanged(self):
        cid='yandex.29'
        raw=self.store.snapshot(now=self.now)
        saved=self.groups.update(cid,self.data(name='',aliases=[],tvg_ids=[],time_offset_minutes=-180))
        self.assertEqual(saved['members'][0]['time_offset_minutes'],-180)
        self.assertEqual(self.store.snapshot(now=self.now),raw)
        ch,rows=self.store.snapshot(now=self.now,corrected=True)
        for row in rows:
            expected=self.now-timedelta(hours=3) if row[0]==cid else self.now
            self.assertEqual(datetime.fromisoformat(row[1]),expected)
            self.assertEqual(datetime.fromisoformat(row[2]),expected+timedelta(hours=1))
        from xml.etree import ElementTree as ET
        tree=ET.fromstring(self.store.xml({'yandex','tricolor'},now=self.now))
        event=next(p for p in tree.findall('programme') if p.get('channel')==cid)
        self.assertEqual(event.get('start'),(self.now-timedelta(hours=3)).strftime('%Y%m%d%H%M%S +0000'))
        with self.assertRaises(Conflict):
            self.groups.merge({'groups':[{'id':cid,'revision':1},{'id':'tricolor.18_2x2','revision':0}],
                               'keep':cid,'priority':[cid,'tricolor.18_2x2']})
        # Other edits without the new field preserve the correction.
        saved=self.groups.update(cid,self.data(name='',aliases=[],tvg_ids=[],revision=1))
        self.assertEqual(saved['members'][0]['time_offset_minutes'],-180)
        self.groups.update(cid,self.data(name='',aliases=[],tvg_ids=[],revision=2,time_offset_minutes=0))
        self.assertEqual(self.store.snapshot(now=self.now,corrected=True),raw)

    def test_offset_validation_and_archive_boundary(self):
        cid='yandex.29'
        cutoff=self.now.replace(hour=0,minute=0,second=0,microsecond=0)-timedelta(days=7)
        self.store.put('yandex',Channel('29','2x2'),(cutoff-timedelta(days=1)).date(),
                       [Programme(cutoff-timedelta(hours=2),'Previous day',cutoff-timedelta(hours=1))])
        for bad in (True,721,-721,1.5,'180',None):
            with self.assertRaises(ValueError):
                self.groups.update(cid,self.data(time_offset_minutes=bad))
        self.groups.update(cid,self.data(name='',aliases=[],tvg_ids=[],time_offset_minutes=180))
        raw=self.store.snapshot(now=self.now)[1]
        corrected=self.store.snapshot(now=self.now,corrected=True)[1]
        self.assertFalse(any(r[3]=='Previous day' for r in raw))
        event=next(r for r in corrected if r[3]=='Previous day')
        self.assertEqual(datetime.fromisoformat(event[1]),cutoff+timedelta(hours=1))
        self.groups.update(cid,self.data(name='',aliases=[],tvg_ids=[],revision=1,time_offset_minutes=0))
        self.groups.merge({'groups':[{'id':cid,'revision':2},{'id':'tricolor.18_2x2','revision':0}],
                           'keep':cid,'priority':[cid,'tricolor.18_2x2']})
        with self.assertRaises(ValueError):
            self.groups.update(cid,self.data(revision=3,time_offset_minutes=-180))


    def test_offset_update_returns_current_value_and_rolls_back_invalid_alias(self):
        cid='yandex.29'
        saved=self.groups.update(cid,self.data(time_offset_minutes=180))
        self.assertEqual(saved,self.get(cid))
        with self.assertRaises(Conflict):
            self.groups.update(cid,self.data(revision=1,tvg_ids=['tricolor.18_2x2'],time_offset_minutes=-180))
        self.assertEqual(self.get(cid),saved)
        saved=self.groups.update(cid,self.data(revision=1,time_offset_minutes=0))
        self.assertNotIn('time_offset_minutes',saved['members'][0])
        self.assertEqual(saved,self.get(cid))


    def test_manual_merge_rejects_different_declared_versions(self):
        with self.store.db() as db:
            db.execute("UPDATE channels SET name='Канал +2' WHERE id='yandex.29'")
            db.execute("UPDATE channels SET name='Канал +4' WHERE id='tricolor.18_2x2'")
        request={'groups':[{'id':'yandex.29','revision':0},{'id':'tricolor.18_2x2','revision':0}],
                 'keep':'yandex.29','priority':['yandex.29','tricolor.18_2x2']}
        with self.assertRaises(Conflict): self.groups.merge(request)
        with self.store.db() as db:
            db.execute("UPDATE channels SET name='Канал' WHERE id='tricolor.18_2x2'")
        with self.assertRaises(Conflict): self.groups.merge(request)
        with self.store.db() as db:
            db.execute("UPDATE channels SET name='Канал (+2)' WHERE id='tricolor.18_2x2'")
        self.assertEqual(len(self.groups.merge(request)['members']),2)
