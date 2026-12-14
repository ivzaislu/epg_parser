import tempfile
import unittest
from pathlib import Path
from datetime import datetime,timezone,timedelta
from PIL import Image
from core.store import Store
from core.models import Channel,Programme
from core.channel_groups import ChannelGroups
from core.picon_library import PiconLibrary
from core.picon_matching import report,variants


class MatchingTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.store=Store(self.root/'epg.sqlite')
        self.groups=ChannelGroups(self.store)
        self.library=PiconLibrary(self.root)

    def put(self,cid,name):
        now=datetime.now(timezone.utc)
        self.store.put('yandex',Channel(cid,name,name_verified=True),now.date(),
                       [Programme(now,'Broadcast',now+timedelta(hours=1))])

    def image(self,name,color):
        img=Image.new('RGBA',(10,10))
        img.putpixel((3,3),color)
        img.save(self.root/(name+'.png'))

    def test_exact_id_alias_suffix_and_duplicates(self):
        self.put('1','News')
        self.put('2','Sports')
        self.put('3','Missing')
        self.groups.update('yandex.1',{'name':'News','aliases':['Новости'],
                           'tvg_ids':['news.example'],'revision':0})
        self.image('news.example',(1,2,3,255))
        (self.root/'Новости.png').write_bytes((self.root/'news.example.png').read_bytes())
        self.image('Sports HD RU orig',(4,5,6,255))
        before=self.groups.all()
        rows={r['id']:r for r in report(self.library,self.groups)['items']}
        self.assertEqual(rows['yandex.1']['status'],'suggested')
        self.assertEqual(rows['yandex.1']['candidate_count'],1)
        self.assertEqual(rows['yandex.1']['candidates'][0]['rank'],0)
        self.assertEqual(rows['yandex.2']['status'],'review')
        self.assertEqual(rows['yandex.3']['status'],'not_found')
        self.assertEqual(self.groups.all(),before)

    def test_conflicts_and_no_shift_stripping(self):
        self.put('1','News')
        self.put('2','News +2')
        self.put('3','Sports')
        self.image('News',(1,2,3,255))
        self.image('News orig',(2,3,4,255))
        self.image('News +2 HD RU',(3,4,5,255))
        self.image('Sports',(4,5,6,255))
        self.put('4','Sports')
        rows={r['id']:r for r in report(self.library,self.groups)['items']}
        self.assertEqual(rows['yandex.1']['candidate_count'],2)
        self.assertEqual(rows['yandex.2']['candidate_count'],1)
        self.assertEqual(rows['yandex.3']['status'],'review')
        self.assertEqual(rows['yandex.4']['status'],'review')
        self.assertEqual(rows['yandex.3']['candidates'][0]['group_count'],2)
        self.assertIn(('News +2',3),variants('News +2 HD RU.png'))

    def test_ambiguity_and_opaque_exclusion(self):
        self.put('1','News')
        self.image('News',(1,2,3,255))
        self.image('NEWS',(2,3,4,255))
        Image.new('RGB',(10,10),'red').save(self.root/'News HD.png')
        r=report(self.library,self.groups,status='ambiguous')
        self.assertEqual(r['total'],1)
        self.assertEqual(r['items'][0]['candidate_count'],2)


    def test_presentation_and_reverse_quality_are_review_only(self):
        from core.picons import Picons
        self.put('1','News HD')
        self.put('2','Music_TV')
        self.put('3','100% News')
        self.put('4','Cinema +2')
        self.put('5','Cinema')
        self.image('News',(1,2,3,255))
        self.image('Music TV',(2,3,4,255))
        self.image('100 % News',(3,4,5,255))
        self.image('Cinema (+2)',(4,5,6,255))
        picons=Picons(self.store,self.root/'picons')
        rows={r['id']:r for r in report(self.library,self.groups,picons=picons)['items']}
        for cid in ('1','2','3','4'):
            row=rows['yandex.'+cid]
            self.assertEqual(row['status'],'review')
            self.assertIsNone(row['bulk_candidate'])
        self.assertEqual(rows['yandex.1']['candidates'][0]['reason'],'quality')
        self.assertEqual(rows['yandex.2']['candidates'][0]['reason'],'presentation')
        self.assertEqual(rows['yandex.4']['candidate_count'],1)
        self.assertEqual(rows['yandex.5']['candidate_count'],0)

    def test_suffix_order_and_significant_names(self):
        self.assertIn(('News',3),variants('News (RU) HD [orig].png'))
        self.assertIn(('News +2',3),variants('News +2 orig HD RU.png'))
        self.assertEqual(variants('1HD.png'),[('1HD',0)])
        self.assertEqual(variants('News (Москва).png'),[('News (Москва)',0)])
        self.put('1','Россия 1')
        self.image('Россия-1',(1,2,3,255))
        row=report(self.library,self.groups)['items'][0]
        self.assertEqual(row['status'],'review')
        self.assertEqual(row['candidates'][0]['reason'],'family')

    def test_alias_search_and_exact_precedence(self):
        from core.picons import Picons
        self.put('1','News HD')
        self.groups.update('yandex.1',{'name':'News HD','aliases':['Новости'],
                           'tvg_ids':['news.example'],'revision':0})
        self.image('news.example',(1,2,3,255))
        self.image('News',(2,3,4,255))
        picons=Picons(self.store,self.root/'picons')
        row=report(self.library,self.groups,query='Новости',picons=picons)['items'][0]
        self.assertEqual(row['candidates'][0]['reason'],'id')
        self.assertEqual(row['candidate_count'],2)
        self.assertIsNone(row['bulk_candidate'])
        self.assertEqual(report(self.library,self.groups,query='news.example')['total'],1)
