import unittest, tempfile
from pathlib import Path
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo
from xml.etree import ElementTree as ET
from sources.yandex import discover, parse_schedule, CatalogueNotRecognized, parse_sitemap, discover_sitemaps, SITEMAP, Source as Yandex
from core.models import StopSource
from tests.live_yandex import probe
from unittest.mock import Mock
from sources.demo import Source
from core.store import Store
from core.models import Channel, Programme

class Tests(unittest.TestCase):
    def test_discovery(self):
        html='<a href="/213/channel/example-123">Тест</a><a href="/213/channel/example-123">Дубль</a><a href="https://evil.example/213/channel/e-42">Other</a>'
        self.assertEqual(discover(html),[Channel('123','Тест','https://tv.yandex.ru/213/channel/example-123')])
    def test_region_filter(self):
        html='<a href="/213/channel/a-12">A</a><a href="/2/channel/b-13">B</a>'
        self.assertEqual([c.id for c in discover(html, region='213')], ['12'])
    def test_live_probe_catalogue_missing(self):
        source=Mock()
        source.zone=ZoneInfo('Europe/Moscow')
        source.channels.side_effect=CatalogueNotRecognized('no links')
        source.schedule.return_value=[Programme(datetime.now(timezone.utc),'Synthetic')]
        self.assertFalse(probe(source))
        source.schedule.assert_called_once()
    def test_live_probe_stops_on_denial(self):
        source=Mock()
        source.channels.side_effect=StopSource('HTTP 403')
        with self.assertRaises(StopSource): probe(source)
        source.schedule.assert_not_called()
    def test_sitemap_region_and_origin(self):
        xml = '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + ''.join(
            f'<url><loc>{url}</loc></url>' for url in [
                'https://tv.yandex.ru/213/channel/example-123',
                'https://tv.yandex.ru/213/channel/example-123',
                'https://tv.yandex.ru/2/channel/other-13',
                'https://evil.example/213/channel/e-42',
                'https://tv.yandex.ru/213/program/show-10',
            ]) + '</urlset>'
        channels, children = parse_sitemap(xml, '213')
        self.assertEqual(channels, [Channel('123','example','https://tv.yandex.ru/213/channel/example-123')])
        self.assertEqual(children, [])
    def test_sitemap_index_limit_and_cycle(self):
        index = '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><sitemap><loc>https://tv.yandex.ru/sitemap.xml</loc></sitemap><sitemap><loc>https://tv.yandex.ru/channels.xml</loc></sitemap><sitemap><loc>https://evil.example/x.xml</loc></sitemap></sitemapindex>'
        leaf = '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>https://tv.yandex.ru/213/channel/a-12</loc></url></urlset>'
        fetch = Mock(side_effect=[index, leaf])
        self.assertEqual([c.id for c in discover_sitemaps(fetch,SITEMAP,'213')], ['12'])
        self.assertEqual([x.args[0] for x in fetch.call_args_list],[SITEMAP,'https://tv.yandex.ru/channels.xml'])
        fetch = Mock(return_value=index)
        self.assertEqual(discover_sitemaps(fetch,SITEMAP,'213',limit=1),[])
        fetch.assert_called_once_with(SITEMAP)
    def test_sitemap_reject_invalid(self):
        for xml in ['<html>not XML sitemap</html>', '<urlset', '<!DOCTYPE urlset><urlset/>']:
            with self.subTest(xml=xml), self.assertRaises(CatalogueNotRecognized):
                parse_sitemap(xml,'213')
    def test_catalogue_fallback_and_denial(self):
        source=Yandex({'authorized':True,'region':'213','timezone':'Europe/Moscow'})
        self.addCleanup(source.close)
        leaf='<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>https://tv.yandex.ru/213/channel/a-12</loc></url></urlset>'
        source._get=Mock(side_effect=['<html></html>',leaf])
        self.assertEqual([c.id for c in source.channels()],['12'])
        self.assertEqual([x.args[0] for x in source._get.call_args_list],['https://tv.yandex.ru/213',SITEMAP])
        source._get=Mock(side_effect=StopSource('HTTP 403'))
        with self.assertRaises(StopSource): source.channels()
        source._get.assert_called_once()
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
