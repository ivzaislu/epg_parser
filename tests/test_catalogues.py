import tempfile,unittest
from pathlib import Path
from unittest.mock import Mock
from core.catalogues import Catalogues
from core.store import Store
from core.models import Channel
from sources.yandex import validate_catalogue_channel

class CatalogueTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store=Store(Path(tmp.name)/'db')
        self.cat=Catalogues(self.store)
        self.cfg={'region':'213','timezone':'Europe/Moscow'}
        self.ch=Channel('1390','Мордовия 24','https://tv.yandex.ru/213/channel/mordoviya-24-1390')
        self.source=Mock(collection_candidates=Mock(return_value=[self.ch]))
    def test_discover_once_and_scope(self):
        first=self.cat.candidates('yandex',self.cfg,self.source,validate_catalogue_channel)
        self.assertEqual(first[0].url,'https://tv.yandex.ru/channel/mordoviya-24-1390')
        self.assertEqual(Catalogues(self.store).candidates('yandex',self.cfg,self.source,validate_catalogue_channel),first)
        self.source.collection_candidates.assert_called_once()
        self.cat.candidates('yandex',self.cfg,self.source,validate_catalogue_channel,refresh=True)
        self.assertEqual(self.source.collection_candidates.call_count,2)
        self.cat.candidates('yandex',dict(self.cfg,region='42'),self.source,validate_catalogue_channel)
        self.assertEqual(self.source.collection_candidates.call_count,3)
    def test_bundled_catalogue_skips_discovery(self):
        rows=self.cat.candidates('yandex',self.cfg,self.source,validate_catalogue_channel,seed=[self.ch])
        self.assertEqual(len(rows),1)
        self.source.collection_candidates.assert_not_called()
        self.assertEqual(self.cat.get('yandex',self.cfg)['origin'],'bundled')

    def test_invalid_import_and_refresh_preserve_snapshot(self):
        self.cat.candidates('yandex',self.cfg,self.source,validate_catalogue_channel)
        saved=self.cat.get('yandex',self.cfg)
        for channels in ([],[dict(saved['channels'][0],url='https://example.org/channel/mordoviya-24-1390')],saved['channels']*2):
            with self.assertRaises(ValueError):
                self.cat.import_snapshot('yandex',self.cfg,dict(saved,channels=channels),validate_catalogue_channel)
            self.assertEqual(self.cat.get('yandex',self.cfg),saved)
        with self.assertRaises(ValueError):
            self.cat.import_snapshot('yandex',dict(self.cfg,region='42'),saved,validate_catalogue_channel)
        self.source.collection_candidates.return_value=[]
        with self.assertRaises(ValueError):
            self.cat.candidates('yandex',self.cfg,self.source,validate_catalogue_channel,refresh=True)
        self.assertEqual(self.cat.get('yandex',self.cfg),saved)
        changed=dict(saved,channels=[dict(saved['channels'][0],name='Edited',name_verified=True)])
        rows=self.cat.import_snapshot('yandex',self.cfg,changed,validate_catalogue_channel)
        self.assertEqual(rows[0].name,'Edited')
        self.assertFalse(rows[0].name_verified)
        self.assertEqual(self.cat.get('yandex',self.cfg)['origin'],'import')
