import unittest, tempfile
from pathlib import Path
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo
from xml.etree import ElementTree as ET
from sources.yandex import discover, parse_schedule
from sources.demo import Source
from core.store import Store
from core.models import Channel, Programme

class Tests(unittest.TestCase):
    def test_discovery(self):
        html='<a href="/213/channel/example-123">Тест</a><a href="/213/channel/example-123">Дубль</a><a href="https://evil.example/213/channel/e-42">Other</a>'
        self.assertEqual(discover(html),[Channel('123','Тест','https://tv.yandex.ru/213/channel/example-123')])
    def test_midnight(self):
        html='<ul><li><span>23:00</span><h3>A</h3></li><li><span>00:30</span><h3>B</h3></li></ul>'
        events=parse_schedule(html,date(2026,12,11),ZoneInfo('Europe/Moscow'))
        self.assertEqual(events[1].start.day,12); self.assertEqual(events[0].stop,events[1].start); self.assertIsNone(events[1].stop)
    def test_empty(self):
        with self.assertRaises(ValueError): parse_schedule('<h3>Not a schedule</h3>',date.today(),ZoneInfo('UTC'))
    def test_storage(self):
        with tempfile.TemporaryDirectory() as d:
            store=Store(Path(d)/'test.sqlite'); ch=Channel('1','A & B'); start=datetime.now(timezone.utc); today=start.date()
            store.put('demo',ch,today,[Programme(start,'<test>')])
            with self.assertRaises(ValueError): store.put('demo',ch,today,[])
            root=ET.fromstring(store.xml({'demo'})); self.assertEqual(root.find('channel/display-name').text,'A & B'); self.assertEqual(root.find('programme/title').text,'<test>')
            self.assertEqual(len(ET.fromstring(store.xml(set()))),0)
    def test_demo(self):
        source=Source({'timezone':'Europe/Moscow'}); self.assertEqual(len(source.schedule(source.channels()[0],date.today())),12)
if __name__=='__main__': unittest.main()
