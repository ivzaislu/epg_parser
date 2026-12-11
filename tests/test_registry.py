import unittest
from datetime import datetime, timezone, timedelta
from core.registry import discover_modules, merged_config, apply_form, due_sources

class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.registry=discover_modules()
        self.config=merged_config({'days_forward':4,'interval_hours':9,'sources':{'demo':{'module':'evil.module'},'yandex':{'enabled':True}}},self.registry)
    def test_discovery_and_legacy_migration(self):
        self.assertIn('demo',self.registry)
        self.assertIn('yandex',self.registry)
        self.assertEqual(self.config['sources']['demo']['module'],'sources.demo')
        self.assertEqual(self.config['sources']['demo']['days_forward'],4)
        self.assertEqual(self.config['sources']['demo']['interval_hours'],9)
        self.assertFalse(self.config['sources']['yandex']['enabled'])
        self.assertFalse(self.config['sources']['yandex']['auto_picons'])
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
