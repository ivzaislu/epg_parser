import gzip
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock
from core.export_cache import ExportCache


class ExportCacheTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.db=self.root/'test.sqlite'
        with sqlite3.connect(self.db) as c:
            c.execute('CREATE TABLE programmes(title TEXT)')
        for kind in ('manual','auto'):
            (self.root/kind).mkdir()
        self.cache=ExportCache(self.db,self.root)
        self.addCleanup(self.cache.close)
        self.context=('http://localhost',7,'2026-12-06')
        self.build=Mock(return_value=b'<tv><programme/></tv>')

    def prepare(self):
        return self.context,self.build

    def get(self,compressed=True):
        return self.cache.get(self.prepare,compressed=compressed)

    def test_share_gzip_and_xml(self):
        raw=self.get(False)
        packed=self.get()
        self.assertEqual(raw,gzip.decompress(packed))
        self.assertEqual(self.get(False),raw)
        self.assertEqual(self.get(),packed)
        self.build.assert_called_once()

    def test_db_changes_invalidate(self):
        self.get()
        with sqlite3.connect(self.db) as c:
            c.execute("INSERT INTO programmes VALUES ('New')")
        self.build.return_value=b'<tv><programme>New</programme></tv>'
        self.assertEqual(gzip.decompress(self.get()),self.build.return_value)
        self.assertEqual(self.build.call_count,2)

    def test_context_changes_invalidate(self):
        self.get()
        for ctx in [('http://other',7,'2026-12-06'),
                    ('http://other',8,'2026-12-05'),
                    ('http://other',8,'2026-12-06')]:
            self.context=ctx
            self.get()
            self.get()
        self.assertEqual(self.build.call_count,4)

    def test_picons_add_replace_remove_invalidate(self):
        self.get()
        path=self.root/'auto'/'yandex.29.png'
        path.write_bytes(b'old')
        self.get()
        tmp=path.with_suffix('.tmp')
        tmp.write_bytes(b'new')
        tmp.replace(path)
        self.get()
        manual=self.root/'manual'/path.name
        manual.write_bytes(b'manual')
        self.get()
        manual.unlink()
        self.get()
        path.unlink()
        self.get()
        self.get()
        self.assertEqual(self.build.call_count,6)

    def test_changed_during_build_not_retained(self):
        def mutate():
            with sqlite3.connect(self.db) as c:
                c.execute("INSERT INTO programmes VALUES ('New')")
            return b'<tv/>'
        self.build.side_effect=mutate
        self.assertEqual(gzip.decompress(self.get()),b'<tv/>')
        self.assertIsNone(self.cache.compressed)
        self.build.side_effect=None
        self.get()
        self.get()
        self.assertEqual(self.build.call_count,2)

    def test_bounded_and_failed_build(self):
        self.cache.max_bytes=1
        self.get()
        self.get()
        self.assertIsNone(self.cache.compressed)
        self.assertEqual(self.build.call_count,2)
        self.cache.max_bytes=1024
        self.build.side_effect=ValueError('bad')
        with self.assertRaises(ValueError):
            self.get()
        self.assertIsNone(self.cache.compressed)
        self.build.side_effect=None
        self.get()
        self.get()
        self.assertEqual(self.build.call_count,4)

    def test_parallel_requests_share_build(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            results=list(pool.map(lambda _: self.get(),range(8)))
        self.assertTrue(all(result==results[0] for result in results))
        self.build.assert_called_once()

    def test_routing_expiry_invalidates_without_database_change(self):
        from unittest.mock import patch
        self.build.return_value=(b'<tv>primary</tv>',2000)
        with patch('core.export_cache.time.time',return_value=1000):
            self.assertEqual(self.get(False),b'<tv>primary</tv>')
            self.assertEqual(self.get(False),b'<tv>primary</tv>')
            self.assertEqual(self.cache.info(self.prepare)['cache_state'],'ready')
        self.build.assert_called_once()
        self.build.return_value=(b'<tv>reserve</tv>',3000)
        with patch('core.export_cache.time.time',return_value=2000):
            self.assertEqual(self.cache.info(self.prepare)['cache_state'],'empty')
            self.assertEqual(self.get(False),b'<tv>reserve</tv>')
            self.assertEqual(gzip.decompress(self.get()),b'<tv>reserve</tv>')
        self.assertEqual(self.build.call_count,2)
