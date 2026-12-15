import tempfile,unittest
from pathlib import Path
from unittest.mock import Mock
from core.catalogues import Catalogues, bundled_channels
from core.store import Store
from core.models import Channel, Programme
from datetime import datetime, timezone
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

    def test_bundled_production_catalogues(self):
        from sources import yandex,tricolor
        y=bundled_channels(yandex,self.cfg)
        t=bundled_channels(tricolor,{'timezone':'Europe/Moscow'})
        self.assertEqual(len(y),670)
        self.assertEqual(len(t),299)
        by_id={row['id']:row['url'] for row in y}
        for cid,entry in yandex.VERIFIED_REGIONS.items():
            self.assertEqual(by_id[cid],entry['url'])
        self.assertIsNone(bundled_channels(yandex,dict(self.cfg,region='42')))
        rows=self.cat.candidates('yandex',self.cfg,self.source,validate_catalogue_channel,seed=y)
        self.assertEqual(len(rows),670)
        self.source.collection_candidates.assert_not_called()

    def test_refresh_merges_without_deleting_old_channels(self):
        known=Channel('1390','Verified name',self.ch.url,'https://example.org/logo.png',True)
        other=Channel('29','2x2','https://tv.yandex.ru/channel/2x2-29')
        self.cat.save('yandex',self.cfg,[known,other],normalizer=validate_catalogue_channel)
        self.source.collection_candidates.return_value=[self.ch,Channel('30','New','https://tv.yandex.ru/channel/new-30')]
        rows=self.cat.candidates('yandex',self.cfg,self.source,validate_catalogue_channel,refresh=True)
        by_id={ch.id:ch for ch in rows}
        self.assertEqual(set(by_id),{'1390','29','30'})
        self.assertEqual(by_id['1390'].name,'Verified name')
        self.assertEqual(by_id['1390'].logo,'https://example.org/logo.png')
        self.assertTrue(by_id['1390'].name_verified)

    def test_enrichment_uses_existing_source_ids_without_changing_membership(self):
        same=Channel('1390','Confirmed','', 'https://avatars.mds.yandex.net/logo',True)
        other=Channel('29','2x2','https://tv.yandex.ru/channel/2x2-29')
        now=datetime.now(timezone.utc)
        self.store.put('yandex',same,now.date(),[Programme(now,'Test')])
        self.store.put('tricolor',Channel('29','Wrong source',name_verified=True),now.date(),[Programme(now,'Test')])
        self.store.put('yandex',Channel('999','Not in catalogue',name_verified=True),now.date(),[Programme(now,'Test')])
        self.cat.save('yandex',self.cfg,[self.ch,other],normalizer=validate_catalogue_channel)
        saved=self.cat.get('yandex',self.cfg)
        rows=self.cat.enrich('yandex',saved['channels'])
        self.assertEqual([ch.id for ch in rows],['1390','29'])
        self.assertEqual(rows[0].name,'Confirmed')
        self.assertTrue(rows[0].name_verified)
        self.assertEqual(rows[0].logo,same.logo)
        self.assertEqual(rows[0].url,saved['channels'][0]['url'])
        self.assertEqual(rows[1],other)
        self.assertEqual(self.cat.get('yandex',self.cfg),saved)
        self.store.confirm_name('yandex.1390','New confirmed name')
        self.assertEqual(self.cat.enrich('yandex',saved['channels'])[0].name,'New confirmed name')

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
