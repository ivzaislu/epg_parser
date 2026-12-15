import tempfile
import unittest
from datetime import datetime,timedelta,timezone
from pathlib import Path
from unittest.mock import patch
from core.store import Store
from core.channel_groups import ChannelGroups
from core.models import Channel,Programme
from core.group_quality import advance,policy,run,observe
from core.progress import collection_scope
from core.quality_history import report as history_report,record,trim


class GroupQualityTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store=Store(Path(temp.name)/'epg.sqlite')
        self.groups=ChannelGroups(self.store)
        self.now=datetime(2026,12,14,12,tzinfo=timezone.utc)
        self.a='yandex.1';self.b='tricolor.2'
        for source,cid in [('yandex','1'),('tricolor','2')]:
            self.store.put(source,Channel(cid,'News',name_verified=True),self.now.date(),
                           [Programme(self.now,'Broadcast',self.now+timedelta(hours=1))])
        self.config={'group_routing':True}
        self.payload={'groups':[{'id':self.a,'revision':0},{'id':self.b,'revision':0}],
                      'keep':self.a,'priority':[self.a,self.b]}

    def merge(self,mode='auto'):
        with self.store.db() as db:
            db.execute('PRAGMA foreign_keys=ON')
            db.execute('BEGIN IMMEDIATE')
            return self.groups._merge(db,self.payload,mode)

    def observation(self,now,**kw):
        return dict({'status':'better','recommended':self.b,'signature':'scope',
                     'oldest':(now-timedelta(hours=1)).isoformat(),'newest':now.isoformat(),
                     'margin':6.0,'days':['2026-12-14','2026-12-15']},**kw)

    def test_independence_and_cooldown(self):
        o=self.observation(self.now)
        state,change=advance({},o,self.now)
        self.assertFalse(change)
        state,change=advance(state,o,self.now+timedelta(days=1))
        self.assertFalse(change)
        self.assertEqual(state['status'],'awaiting_independent')
        later=self.now+timedelta(days=7)
        state,change=advance(state,self.observation(later),later)
        self.assertTrue(change)
        state,change=advance(state,self.observation(later+timedelta(days=1),recommended=self.a),later+timedelta(days=1))
        self.assertFalse(change)
        self.assertEqual(state['status'],'cooldown')

    def test_insufficient_preserves_pending_but_changed_scope_resets(self):
        state,_=advance({},self.observation(self.now),self.now)
        later=self.now+timedelta(days=2)
        state,change=advance(state,{'status':'insufficient'},later)
        self.assertFalse(change);self.assertIn('pending',state)
        state,change=advance(state,self.observation(later,signature='changed'),later)
        self.assertFalse(change);self.assertEqual(state['pending']['signature'],'changed')
        state,change=advance(state,{'status':'held'},later)
        self.assertFalse(change);self.assertNotIn('pending',state)

    def test_manual_group_not_enabled_by_default_and_explicit_opt_in(self):
        g=self.merge('manual')
        with self.store.db() as db:
            self.assertFalse(policy(db,g)[0])
        updated=self.groups.update(g['id'],{'name':g['custom_name'],'aliases':g['aliases'],
            'tvg_ids':g['tvg_ids'],'revision':g['revision'],'priority':[self.a,self.b],'auto_quality':True})
        with self.store.db() as db:
            self.assertTrue(policy(db,updated)[0])
        updated=self.groups.update(g['id'],{'name':g['custom_name'],'aliases':g['aliases'],
            'tvg_ids':g['tvg_ids'],'revision':updated['revision'],'priority':[self.b,self.a]})
        with self.store.db() as db:
            self.assertFalse(policy(db,updated)[0])

    def test_periodic_promotion_preserves_identity_and_raw_rows(self):
        g=self.merge()
        with self.store.db() as db:
            raw=db.execute('SELECT * FROM programmes ORDER BY channel,day,start').fetchall()
        with patch('core.group_quality.observe',side_effect=lambda db,g,c,r,n:self.observation(n)):
            first=run(self.groups,self.config,self.now)
            self.assertEqual(first['promoted'],[])
            self.assertEqual(run(self.groups,self.config,self.now+timedelta(hours=1))['status'],'cooldown')
            later=self.now+timedelta(days=7)
            second=run(self.groups,self.config,later)
        self.assertEqual(second['promoted'],[self.a])
        updated=self.groups.all()[0]
        self.assertEqual(updated['id'],g['id'])
        self.assertEqual(updated['name'],g['name'])
        self.assertEqual(updated['primary'],self.b)
        self.assertEqual(updated['revision'],g['revision']+1)
        self.assertEqual(updated['aliases'],g['aliases'])
        self.assertEqual(updated['tvg_ids'],g['tvg_ids'])
        with self.store.db() as db:
            self.assertEqual(raw,db.execute('SELECT * FROM programmes ORDER BY channel,day,start').fetchall())
            self.assertTrue(policy(db,updated)[0])

    def test_hold_and_disabled_routing_block_promotion(self):
        g=self.merge()
        with self.store.db() as db:
            db.execute('INSERT INTO logical_group_holds VALUES (?,?,?)',(g['id'],self.now.isoformat(),'conflict'))
        with patch('core.group_quality.observe') as check:
            self.assertEqual(run(self.groups,self.config,self.now)['promoted'],[])
            check.assert_not_called()
        self.assertEqual(run(self.groups,{'group_routing':False},self.now)['status'],'disabled')

    def test_raw_quality_requires_same_current_days_and_real_identity(self):
        g=self.merge()
        settings={'enabled':True,'timezone':'UTC','interval_hours':48,'days_forward':3}
        config={'group_routing':True,'sources':{'yandex':dict(settings,region='213'),'tricolor':dict(settings)}}
        titles=['Morning News','Wildlife World','Cooking Today','Science Lab','Travel Guide',
                'City Stories','History Hour','Sport Review','Daily Report','Art Gallery',
                'Cinema Club','Garden Life','Technology News','Ocean Journey','Space Mission',
                'Music Show','Weather Report','Village Life','Movie Night','Book Review',
                'Mountain Adventure','Global Economy','Evening News','Night Talk']
        for offset in (-1,0,1):
            start=self.now.replace(hour=0,minute=0)+timedelta(days=offset)
            for source,cid in [('yandex','1'),('tricolor','2')]:
                events=[Programme(start+timedelta(hours=i),title,start+timedelta(hours=i+1),
                                  description='Details' if source=='tricolor' else '',
                                  category='Culture' if source=='tricolor' else '')
                        for i,title in enumerate(titles)]
                self.store.put(source,Channel(cid,'News',name_verified=True),start.date(),events,
                               cache_scope=collection_scope(config['sources'][source]))
        with self.store.db() as db:
            db.execute('UPDATE schedule_updates SET updated_at=?',(self.now.isoformat(),))
            q=observe(db,g,config,{},self.now)
            self.assertEqual(q['status'],'better')
            self.assertEqual(q['recommended'],self.b)
            self.assertEqual(q['margin'],10.0)
            self.assertEqual(len(q['days']),3)
            # Equal quality cannot authorize a different feed.
            db.execute("UPDATE programmes SET title='Unrelated movie' WHERE channel=?",(self.b,))
            self.assertEqual(observe(db,g,config,{},self.now)['status'],'identity_unverified')
            # No current-day cache -> no promotion even if past and future match.
            db.execute('DELETE FROM schedule_updates WHERE channel=? AND day=?',(self.b,self.now.date().isoformat()))
            self.assertEqual(observe(db,g,config,{},self.now)['status'],'insufficient')

    def test_cancelled_scan_rolls_back_state(self):
        g=self.merge()
        with patch('core.group_quality.observe',return_value=self.observation(self.now)):
            called=iter([False,False,True])
            self.assertEqual(run(self.groups,self.config,self.now,cancelled=lambda:next(called))['status'],'cancelled')
        with self.store.db() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM logical_quality_policy').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM logical_quality_run').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM logical_quality_history').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM logical_quality_totals').fetchone()[0],0)

    def test_quality_history_distinguishes_checks_and_switches(self):
        g=self.merge()
        with patch('core.group_quality.observe',side_effect=lambda db,g,c,r,n:self.observation(n,scores=[{'id':self.b,'score':98,'coverage_percent':100}])):
            run(self.groups,self.config,self.now)
            run(self.groups,self.config,self.now+timedelta(days=7))
        h=history_report(self.groups,self.a)
        self.assertEqual(h['totals']['checks'],2)
        self.assertEqual(h['totals']['automatic_switches'],1)
        self.assertEqual([x['status'] for x in h['items']],['promoted','awaiting_independent'])
        self.assertEqual(h['items'][0]['before'],[self.a,self.b])
        self.assertEqual(h['items'][0]['after'],[self.b,self.a])
        self.assertEqual(h['items'][0]['previous_confirmation'],self.now.isoformat())
        self.assertEqual(h['items'][0]['scores'][0]['score'],98)
        page=history_report(self.groups,limit=1)
        self.assertEqual(history_report(self.groups,before=page['next_before'])['items'][0]['status'],'awaiting_independent')
        self.assertEqual(len(history_report(self.groups,changes_only=True)['items']),1)
        self.assertEqual(history_report(self.groups,'unknown')['items'],[])
        self.assertEqual(ChannelGroups(self.store).all(),self.groups.all())

    def test_manual_switch_and_retention_are_independent(self):
        g=self.merge('manual')
        updated=self.groups.update(g['id'],{'name':g['custom_name'],'aliases':g['aliases'],
            'tvg_ids':g['tvg_ids'],'revision':g['revision'],'priority':[self.b,self.a]})
        with self.store.db() as db:
            for i in range(5):
                record(db,updated,[self.b,self.a],'insufficient','no_common_current_days',
                       self.now+timedelta(hours=i))
            with patch('core.quality_history.CHECK_LIMIT',2):
                trim(db)
        h=history_report(self.groups)
        self.assertEqual(h['totals']['checks'],5)
        self.assertEqual(h['totals']['manual_switches'],1)
        self.assertEqual(h['totals']['automatic_switches'],0)
        self.assertEqual(len(h['items']),3)
        self.assertEqual(history_report(self.groups,changes_only=True)['items'][0]['status'],'manual_switch')
        self.groups.split(updated['id'],{'revision':updated['revision']})
        self.assertEqual(history_report(self.groups,self.a,changes_only=True)['items'][0]['status'],'manual_switch')
        with self.assertRaises(ValueError): history_report(self.groups,limit=101)
