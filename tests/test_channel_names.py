import tempfile
import unittest
from pathlib import Path
from datetime import datetime, timezone
from xml.etree import ElementTree as ET
from core.store import Store
from core.models import Channel, Programme
from sources.yandex import channel_name

class ChannelNamesTests(unittest.TestCase):
    def test_confirmed_title(self):
        for name in ('Москва. Доверие','Aiva'):
            html=f'<title>Канал «{name}» — программа передач онлайн в Москве — Яндекс.Телепрограмма</title>'
            self.assertEqual(channel_name(html),name)
        self.assertEqual(channel_name('<title>Программа передач ТВ в Москве — Яндекс.Телепрограмма</title>'),'')
        self.assertEqual(channel_name('<title>Unrecognized</title>'),'')

    def test_name_survives_sitemap_refresh_and_xml(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=Store(Path(tmp)/'epg.sqlite')
            now=datetime.now(timezone.utc)
            events=[Programme(now,'Test')]
            store.put('yandex',Channel('16','pervyy'),now.date(),events)
            store.confirm_name('yandex.16','Первый канал')
            store.put('yandex',Channel('16','pervyy'),now.date(),events)
            self.assertEqual(store.snapshot()[0][0][2],'Первый канал')
            root=ET.fromstring(store.xml({'yandex'}))
            self.assertEqual(root.find('channel').get('id'),'yandex.16')
            self.assertEqual(root.find('channel/display-name').text,'Первый канал')
            store.put('yandex',Channel('16','Первый канал HD',name_verified=True),now.date(),events)
            self.assertEqual(store.snapshot()[0][0][2],'Первый канал HD')
