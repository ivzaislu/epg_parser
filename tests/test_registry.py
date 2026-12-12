import unittest
from datetime import datetime, timezone, timedelta
from core.registry import discover_modules, merged_config, apply_form, due_sources, migrate_common

class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.registry=discover_modules(include_test=True)
        self.config=merged_config({'days_forward':4,'interval_hours':9,'sources':{'demo':{'module':'evil.module'},'yandex':{'enabled':True}}},self.registry)
    def test_package_metadata(self):
        from pathlib import Path
        for name,mode in [('yandex','independent'),('tricolor','grouped')]:
            module,meta=self.registry[name]
            self.assertEqual(meta['id'],name)
            self.assertEqual(meta['catalogue_mode'],mode)
            self.assertTrue(Path(module.__file__).with_name('source.json').is_file())
            self.assertTrue(Path(module.__file__).with_name('channels.json').is_file())
            self.assertTrue(Path(module.__file__).with_name('parser.py').is_file())

    def test_discovery_and_legacy_migration(self):
        self.assertIn('demo',self.registry)
        self.assertIn('yandex',self.registry)
        self.assertIn('tricolor',self.registry)
        self.assertNotIn('dzen',self.registry)
        self.assertNotIn('dzen',self.config['sources'])
        self.assertFalse(self.config['sources']['tricolor']['enabled'])
        self.assertFalse(self.config['sources']['tricolor']['authorized'])
        self.assertEqual(self.config['sources']['demo']['module'],'sources.demo')
        self.assertEqual(self.config['sources']['demo']['days_forward'],4)
        self.assertEqual(self.config['sources']['demo']['interval_hours'],9)
        self.assertFalse(self.config['sources']['yandex']['enabled'])
        self.assertFalse(self.config['sources']['yandex']['auto_picons'])
        self.assertFalse(self.config['sources']['yandex']['picons_authorized'])
    def test_common_migration_and_inheritance(self):
        raw={'days_forward':7,'interval_hours':6,'sources':{
            'yandex':{'days_forward':3,'interval_hours':6,'region':'47'},
            'tricolor':{'days_forward':3,'interval_hours':24}}}
        self.assertTrue(migrate_common(raw))
        self.assertFalse(migrate_common(raw))
        cfg=merged_config(raw,self.registry)
        self.assertEqual(cfg['archive_days'],7)
        self.assertEqual(cfg['interval_hours'],48)
        self.assertTrue(cfg['sources']['yandex']['inherit_interval'])
        self.assertFalse(cfg['sources']['yandex']['inherit_days_forward'])
        self.assertEqual(cfg['sources']['yandex']['interval_hours'],48)
        self.assertEqual(cfg['sources']['yandex']['region'],'47')
        self.assertFalse(cfg['sources']['tricolor']['inherit_interval'])
        self.assertEqual(cfg['sources']['tricolor']['interval_hours'],24)
        raw.update(days_forward=9,interval_hours=72)
        cfg=merged_config(raw,self.registry)
        self.assertEqual(cfg['sources']['yandex']['days_forward'],3)
        self.assertEqual(cfg['sources']['yandex']['interval_hours'],72)
        self.assertEqual(cfg['sources']['tricolor']['days_forward'],3)
        self.assertEqual(cfg['sources']['demo']['interval_hours'],72)
        self.assertEqual(cfg['sources']['demo']['days_forward'],9)

    def test_form_validation(self):
        cfg=self.config['sources']['yandex']
        meta=self.registry['yandex'][1]
        form={'enabled':['on'],'timezone':['Europe/Moscow'],'days_forward':['3'],'interval_hours':['12'],'region':['213'],'delay':['3'],'test_channel_limit':['5']}
        with self.assertRaises(ValueError): apply_form(cfg,meta,form)
        form['authorized']=['on']
        updated=apply_form(cfg,meta,form)
        self.assertTrue(updated['enabled'])
        self.assertEqual(updated['interval_hours'],12)
        self.assertEqual(updated['test_channel_limit'],5)
        form['test_channel_limit']=['51']
        with self.assertRaises(ValueError): apply_form(cfg,meta,form)
        form['test_channel_limit']=['5']
        form['delay']=['0']
        with self.assertRaises(ValueError): apply_form(cfg,meta,form)
    def test_independent_schedule(self):
        now=datetime.now(timezone.utc)
        self.config['sources']['yandex'].update(enabled=True,authorized=True,interval_hours=24)
        stats={k:{'last_run':(now-timedelta(hours=10)).isoformat()} for k in ['demo','yandex']}
        self.assertEqual(due_sources(self.config,self.registry,stats,now),['demo'])
        self.assertCountEqual(due_sources(self.config,self.registry,{},now),['demo','yandex'])

    def test_persistent_image_permission_migration(self):
        for old,expected in [
            ({'authorized':True},False),
            ({'authorized':True,'auto_picons':True},True),
            ({'authorized':True,'auto_picons':True,'picons_authorized':False},False),
            ({'authorized':True,'auto_picons':False,'picons_authorized':True},True),
        ]:
            cfg=merged_config({'sources':{'yandex':old}},self.registry)['sources']['yandex']
            self.assertIs(cfg['picons_authorized'],expected)

    def test_saved_image_permission_independent_of_auto_mode(self):
        cfg=self.config['sources']['yandex']
        meta=self.registry['yandex'][1]
        form={'enabled':['on'],'authorized':['on'],'picons_authorized':['on'],
              'timezone':['Europe/Moscow'],'days_forward':['3'],'interval_hours':['12'],
              'region':['213'],'delay':['3'],'test_channel_limit':['5']}
        updated=apply_form(cfg,meta,form)
        self.assertTrue(updated['picons_authorized'])
        self.assertFalse(updated['auto_picons'])
        saved=merged_config({'sources':{'yandex':updated}},self.registry)['sources']['yandex']
        self.assertTrue(saved['picons_authorized'])
        del form['picons_authorized']
        self.assertFalse(apply_form(saved,meta,form)['picons_authorized'])

    def test_demo_hidden_in_production(self):
        self.assertNotIn('demo',discover_modules())
        self.assertIn('demo',discover_modules(include_test=True))
