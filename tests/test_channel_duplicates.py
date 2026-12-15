import tempfile
import unittest
from datetime import datetime,timedelta,timezone
from pathlib import Path
from core.store import Store
from core.models import Channel,Programme
from core.channel_groups import ChannelGroups
from core.channel_duplicates import normalized,quality_base,candidates,compare,scan


def group(cid,name,aliases=()):
    return {'id':cid,'name':name,'revision':0,'aliases':list(aliases),
            'members':[{'id':cid,'name':name,'source':cid.split('.')[0]}]}


def events(offset=0,count=12,prefix='Show',step=3600):
    return [(i*step+offset,normalized(prefix+str(i)),prefix+str(i)) for i in range(count)]


class DuplicateTests(unittest.TestCase):
    def test_names_and_quality_suffix(self):
        self.assertEqual(normalized(' 2 Х 2 '),'2x2')
        self.assertEqual(quality_base('нтв (hd)'),'нтв')
        self.assertEqual(quality_base('нтв +2'),'нтв +2')
        self.assertEqual(quality_base('world'),'world')
        groups=[group('y.1','2х2'),group('t.1','2x2 HD'),
                group('y.2','Other',['2x2'])]
        pairs,meta=candidates(groups)
        self.assertEqual(meta['total_candidates'],3)
        self.assertEqual(pairs[0][2],'name')
        self.assertEqual(len(candidates(groups,'t.1')[0]),2)

    def test_time_shift_not_hidden_by_alias(self):
        rows=[group('y.1','Viju (+2)',['Viju']),group('t.1','Viju',['Viju +2']),
              group('y.2','Viju (+4)',['Viju'])]
        pairs,meta=candidates(rows)
        self.assertFalse(pairs)
        self.assertEqual(meta['shift_conflicts'],3)
        rows=[group('y.1','2x2+2',['2x2']),group('t.1','2x2')]
        self.assertEqual(candidates(rows)[1]['shift_conflicts'],1)
        self.assertFalse(candidates(rows)[0])

    def test_compare_evidence(self):
        same=compare(events(),events(60))
        self.assertEqual(same['status'],'strong')
        self.assertGreaterEqual(same['percent'],85)
        self.assertGreaterEqual(same['matched'],8)
        self.assertEqual(compare(events(),events(prefix='Different'))['status'],'different')
        self.assertEqual(compare(events(),events(7200))['status'],'different')
        self.assertEqual(compare(events(count=4),events(count=4))['status'],'insufficient')
        self.assertEqual(compare(events(step=60),events(step=60))['status'],'insufficient')
        repeated=[(i*3600,'news','News') for i in range(12)]
        self.assertEqual(compare(repeated,repeated)['status'],'uncertain')

    def test_limits_and_group_exclusion(self):
        rows=[group('y.'+str(i),'Same') for i in range(5)]
        pairs,meta=candidates(rows,limit=3)
        self.assertEqual(len(pairs),3)
        self.assertEqual(meta['total_candidates'],10)
        self.assertTrue(meta['truncated'])
        rows[0]['members'].append(rows[1]['members'][0])
        self.assertTrue(all(rows[0]['id'] not in (a['id'],b['id']) for a,b,_ in candidates(rows)[0]))
        crowded=[group('y.'+str(i),'Same') for i in range(51)]
        self.assertTrue(candidates(crowded)[1]['truncated'])

    def test_cached_scan_does_not_change_storage(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=Store(Path(tmp)/'test.sqlite')
            groups=ChannelGroups(store)
            now=datetime(2026,12,13,12,tzinfo=timezone.utc)
            start=now.replace(hour=0)
            for source,cid,name in [('yandex','29','2x2'),('tricolor','18_2x2','2х2 HD')]:
                programmes=[Programme(start+timedelta(hours=i),'Show '+str(i),
                                      start+timedelta(hours=i+1)) for i in range(12)]
                store.put(source,Channel(cid,name),start.date(),programmes)
            before=store.snapshot(now=now)
            group_before=groups.all()
            result=scan(groups,now=now)
            self.assertEqual(len(result['items']),1)
            self.assertEqual(result['items'][0]['schedule']['status'],'strong')
            self.assertEqual(groups.all(),group_before)
            self.assertEqual(store.snapshot(now=now),before)
            self.assertEqual(scan(groups,'unknown',now=now)['items'],[])


    def test_excluded_and_internal_pairs_do_not_consume_limit(self):
        rows=[group('y.1','Same'),group('y.2','Same'),group('t.1','Same'),group('t.2','Same')]
        owners={'y.1':'one','y.2':'one','t.1':'two','t.2':'two'}
        pairs,meta=candidates(rows,limit=1,owners=owners,
                             excluded=[('t.1','y.1'),('t.1','y.2'),('t.2','y.1')])
        self.assertEqual([(a['id'],b['id']) for a,b,_ in pairs],[('t.2','y.2')])
        self.assertEqual(meta['total_candidates'],1)
        self.assertFalse(meta['truncated'])


    def test_narrow_name_families_do_not_remove_regions_or_numbers(self):
        from core.channel_duplicates import name_family
        self.assertEqual(name_family('Россия HD'),name_family('Россия 1'))
        self.assertEqual(name_family('Первый'),name_family('Первый канал HD'))
        self.assertEqual(name_family('Спас'),name_family('Спас ТВ'))
        for name in ('Россия-24','Россия - Культура','Россия 1 +2','Россия 1 Урал'):
            self.assertNotEqual(name_family(name),name_family('Россия 1'))
        rows=[group('y.1','Россия 1'),group('t.1','Россия HD'),group('t.2','Россия-24')]
        pairs,_=candidates(rows)
        self.assertEqual([(a['id'],b['id'],r) for a,b,r in pairs],[('t.1','y.1','variant')])


    def test_explicit_hour_versions_keep_distinct_keys(self):
        from core.channel_duplicates import shift,name_family
        for n in (2,4,7,9):
            self.assertEqual(shift(f'Канал (+{n})'),(n,))
            self.assertEqual(name_family(f'Канал (+{n})'),name_family(f'Канал+{n} HD'))
            self.assertNotEqual(name_family(f'Канал+{n}'),name_family('Канал'))
        self.assertEqual(shift('Россия-24'),())
        self.assertEqual(shift('Кино 16+'),())
        self.assertNotEqual(name_family('Канал+2'),name_family('Канал+4'))
        pairs,_=candidates([group('y.1','Канал (+2)'),group('t.1','Канал+2 HD'),group('t.2','Канал+4')])
        self.assertEqual([(a['id'],b['id']) for a,b,_ in pairs],[('t.1','y.1')])
