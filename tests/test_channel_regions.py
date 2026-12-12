import tempfile,unittest
from pathlib import Path
from datetime import datetime,timezone,date
from core.channel_regions import Regions,validate,effective,CITIES
from zoneinfo import ZoneInfo
from core.store import Store
from core.models import Channel,Programme

class RegionTests(unittest.TestCase):
    def test_city_directory(self):
        by_code={c['region']:c for c in CITIES}
        self.assertEqual(len(by_code),len(CITIES))
        self.assertEqual(len(CITIES),61)
        for city in CITIES:
            self.assertTrue(city['region'].isdecimal())
            ZoneInfo(city['timezone'])
        self.assertEqual(by_code['47']['timezone'],'Europe/Moscow')
        self.assertEqual(by_code['75']['timezone'],'Asia/Vladivostok')
        self.assertEqual(by_code['22']['timezone'],'Europe/Kaliningrad')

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
