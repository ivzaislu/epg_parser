import json
import tempfile
import unittest
from pathlib import Path
from core.store import Store
from core.iptv_playlists import PlaylistLibrary, parse, MAX_BYTES
from core.channel_groups import Conflict

SAMPLE=('\ufeff#EXTM3U x-tvg-url="https://example.invalid/epg?key=private"\r\n'
        '#EXTINF:-1 tvg-id="epg.1" tvg-name="News, HD" group-title="News, World" tvg-logo="https://example.invalid/logo?key=secret",News, live\r\n'
        '#EXTVLCOPT:http-user-agent=Private value\r\n'
        'https://user:password@example.invalid/live/secret\r\n'
        '#EXTINF:0 tvg-name="Radio",Radio\r\n#EXTGRP:Radio\r\n'
        'udp://239.1.1.1:1234\r\n'
        'relative.ts\r\n').encode('utf-8')


class PlaylistTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store=Store(Path(tmp.name)/'epg.sqlite')
        self.lib=PlaylistLibrary(self.store)

    def test_parse_metadata_and_preserve_opaque_urls(self):
        p=parse(SAMPLE)
        self.assertEqual(p['count'],3)
        self.assertEqual(p['groups'],2)
        first,second,third=p['entries']
        self.assertEqual((first['title'],first['tvg_name'],first['group'],first['tvg_id']),
                         ('News, live','News, HD','News, World','epg.1'))
        self.assertEqual((first['line'],first['url_line']),(2,4))
        self.assertTrue(first['has_logo'])
        self.assertEqual(second['group'],'Radio')
        self.assertEqual(second['transport'],'udp')
        self.assertEqual(third['warnings'],['missing_name','missing_id','relative_address'])
        self.assertEqual(p['warnings']['missing_id'],2)
        for secret in ('password','Private value','example.invalid','/live/secret'):
            self.assertNotIn(secret,json.dumps(p))

    def test_local_library_roundtrip_and_delete(self):
        p=parse(SAMPLE)
        self.assertEqual(self.lib.list(),[])
        before=self.store.snapshot()
        saved=self.lib.save('Home IPTV',SAMPLE,p['token'])
        pid=saved['id']
        reopened=PlaylistLibrary(self.store)
        self.assertEqual(reopened.list(),[saved])
        self.assertEqual(reopened.original(pid),SAMPLE)
        self.assertEqual(reopened.detail(pid)['entries'],p['entries'])
        with self.assertRaises(Conflict): reopened.save('Duplicate',SAMPLE,p['token'])
        with self.assertRaises(Conflict): reopened.save('Stale',SAMPLE+b'\n',p['token'])
        self.assertEqual(reopened.delete(pid),{'deleted':pid})
        self.assertEqual(reopened.list(),[])
        with self.assertRaises(KeyError): reopened.original(pid)
        self.assertEqual(self.store.snapshot(),before)

    def test_invalid_or_hls_files(self):
        for data in (b'',b'plain text',b'#EXTM3U\n#EXT-X-TARGETDURATION:10\nsegment.ts',
                     b'#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1000\nchild.m3u8',
                     b'#EXTM3U\n#EXTINF:-1 tvg-id="bad,Title\nhttps://example.invalid',
                     b'#EXTM3U\n#EXTINF:-1,Missing address',
                     b'#EXTM3U\n#EXTINF:-1,First\n#EXTINF:-1,Second\nhttps://example.invalid',
                     b'#EXTM3U\n\xff',b'x'*(MAX_BYTES+1)):
            with self.subTest(data=data[:60]):
                with self.assertRaises(ValueError): parse(data)
        self.assertEqual(self.lib.list(),[])

    def test_limits_and_validation(self):
        with self.assertRaises(ValueError): self.lib.save('',SAMPLE,parse(SAMPLE)['token'])
        with self.assertRaises(ValueError): parse(b'#EXTM3U\n'+b'http://example.invalid\n'*10001)
        for i in range(20):
            payload=('#EXTM3U\n#EXTINF:-1,Channel '+str(i)+'\nhttp://example.invalid\n').encode()
            self.lib.save(str(i),payload,parse(payload)['token'])
        payload=b'#EXTM3U\nhttp://example.invalid/extra\n'
        with self.assertRaises(Conflict): self.lib.save('Extra',payload,parse(payload)['token'])
        self.assertEqual(len(self.lib.list()),20)
