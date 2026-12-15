import tempfile,unittest
from pathlib import Path
from datetime import datetime,timezone,date
from core.channel_regions import Regions,validate,effective,CITIES
from zoneinfo import ZoneInfo
from core.store import Store
from core.models import Channel,Programme
from core.progress import Progress
from sources.yandex_regions import VERIFIED_REGIONS

class RegionTests(unittest.TestCase):
    def test_city_directory(self):
        by_code={c['region']:c for c in CITIES}
        self.assertEqual(len(by_code),len(CITIES))
        self.assertEqual(len(CITIES),75)
        for city in CITIES:
            self.assertTrue(city['region'].isdecimal())
            ZoneInfo(city['timezone'])
        self.assertEqual(by_code['47']['timezone'],'Europe/Moscow')
        self.assertEqual(by_code['75']['timezone'],'Asia/Vladivostok')
        self.assertEqual(by_code['22']['timezone'],'Europe/Kaliningrad')

    def test_verified_defaults_require_refusal_and_preserve_existing(self):
        self.assertEqual(len(VERIFIED_REGIONS),56)
        for cid,region,zone in [
            ('1520','54','Asia/Yekaterinburg'),
            ('1521','54','Asia/Yekaterinburg'),
            ('1522','54','Asia/Yekaterinburg'),
            ('1523','65','Asia/Novosibirsk'),
            ('1524','65','Asia/Novosibirsk'),
            ('1525','65','Asia/Novosibirsk'),
            ('1517','75','Asia/Vladivostok'),
            ('1518','75','Asia/Vladivostok'),
            ('1519','75','Asia/Vladivostok'),
            ('1261','11080','Europe/Moscow'),
            ('1198','63','Asia/Irkutsk'),
            ('1158','63','Asia/Irkutsk'),
            ('1197','65','Asia/Novosibirsk'),
            ('1116','172','Asia/Yekaterinburg'),
            ('1646','10','Europe/Moscow'),
            ('1645','64','Asia/Novokuznetsk'),
            ('1555','10675','Europe/Moscow'),
            ('1432','11121','Europe/Moscow'),
            ('1472','1091','Asia/Yekaterinburg'),
            ('1325','959','Europe/Simferopol'),
            ('1254','35','Europe/Moscow'),
            ('1193','57','Asia/Yekaterinburg'),
            ('1186','1092','Europe/Moscow'),
        ]:
            self.assertEqual(VERIFIED_REGIONS[cid]['region'],region)
            self.assertEqual(VERIFIED_REGIONS[cid]['timezone'],zone)
        for cid in ('1385','1255','1135','1250','1140'):
            self.assertNotIn(cid,VERIFIED_REGIONS)
        self.assertEqual(VERIFIED_REGIONS['1602']['region'],'163')
        self.assertEqual(VERIFIED_REGIONS['1262']['timezone'],'Asia/Bishkek')
        self.assertEqual(VERIFIED_REGIONS['1384']['region'],'11436')
        self.assertEqual(VERIFIED_REGIONS['1390']['region'],'42')
        for cid,data in VERIFIED_REGIONS.items():
            self.assertEqual(validate(data,cid)['url'],data['url'])
            self.assertIn(data['region'],{c['region'] for c in CITIES})
        with tempfile.TemporaryDirectory() as tmp:
            store=Store(Path(tmp)/'db'); regions=Regions(store); progress=Progress(store)
            cfg={'region':'213','timezone':'Europe/Moscow','authorized':True}
            for cid in ('24','1551','1481','1464','1418','1413','1412'):
                url=VERIFIED_REGIONS[cid]['url']
                if cid=='1412': url='https://tv.yandex.ru/channel/different-1412'
                progress.save_diagnostic('yandex',cfg,Channel(cid,cid,url),{
                    'status':'complete' if cid=='1413' else 'partial' if cid=='1418' else 'region_unavailable'})
            regions.set('1551',{'excluded':True})
            regions.set('1481',{'region':'47','timezone':'Europe/Moscow'})
            now=datetime.now(timezone.utc)
            store.put('yandex',Channel('1464','Existing'),now.date(),[Programme(now,'Old')])
            self.assertEqual(regions.apply_verified_defaults(dict(cfg,region='2'),VERIFIED_REGIONS),[])
            self.assertEqual(regions.apply_verified_defaults(cfg,VERIFIED_REGIONS),['24'])
            self.assertEqual(regions.apply_verified_defaults(cfg,VERIFIED_REGIONS),[])
            assigned=regions.all()
            self.assertEqual(assigned['24']['region'],'66')
            self.assertTrue(assigned['1551']['excluded'])
            self.assertEqual(assigned['1481']['region'],'47')
            self.assertEqual(set(assigned),{'24','1551','1481'})
            self.assertEqual(store.snapshot()[1][0][3],'Old')

    def test_validate_link_and_scope(self):
        a=validate({'url':'https://tv.yandex.ru/47/channel/dzerjinsk-tv-764?date=2026-12-11','timezone':'Europe/Moscow'},'764')
        self.assertEqual(a['region'],'47')
        self.assertEqual(a['url'],'https://tv.yandex.ru/channel/dzerjinsk-tv-764')
        self.assertEqual(effective({'region':'213'},a)['region'],'47')
        for u in ('https://evil.example/47/channel/test-764','https://tv.yandex.ru/47/channel/test-765'):
            with self.assertRaises(ValueError): validate({'url':u,'timezone':'Europe/Moscow'},'764')

    def test_persistence_and_switch(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=Store(Path(tmp)/'db'); r=Regions(s)
            r.set('764',{'region':'47','timezone':'Europe/Moscow'})
            self.assertEqual(Regions(s).all()['764']['region'],'47')
            now=datetime.now(timezone.utc)
            ch=Channel('764','Test')
            s.put('yandex',ch,now.date(),[Programme(now,'Old')],cache_scope='moscow')
            with self.assertRaises(ValueError): s.put('yandex',ch,now.date(),[],cache_scope='nn')
            self.assertEqual(s.snapshot()[1][0][3],'Old')
            s.put('yandex',ch,now.date(),[Programme(now,'New')],cache_scope='nn')
            self.assertEqual([x[3] for x in s.snapshot()[1]],['New'])
            r.set('764',{})
            self.assertEqual(r.all(),{})
