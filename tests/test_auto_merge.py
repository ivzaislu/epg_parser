import tempfile
import unittest
from datetime import datetime,timedelta,timezone
from pathlib import Path
from core.store import Store
from core.models import Channel,Programme
from core.channel_groups import ChannelGroups,Conflict
from core.progress import collection_scope
from core.auto_merge import preview,apply,run_periodic,periodic_status,periodic_attempt,record_periodic_attempt,idle_readiness


class AutoMergeTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store=Store(Path(tmp.name)/'epg.sqlite')
        self.groups=ChannelGroups(self.store)
        self.now=datetime(2026,12,13,12,tzinfo=timezone.utc)
        self.config={'sources':{s:{'enabled':True,'timezone':'UTC','interval_hours':48}
                               for s in ('yandex','tricolor')}}
        self.config['sources']['yandex']['region']='213'
        self.put('yandex','1','Same')
        self.put('tricolor','2','Same')

    def put(self,source,cid,name,verified=True,age=1):
        for delta in (-1,0):
            day=self.now.date()+timedelta(days=delta)
            start=datetime.combine(day,datetime.min.time(),timezone.utc)
            programmes=[Programme(start+timedelta(hours=i),'Show '+str(i),
                                  start+timedelta(hours=i+1)) for i in range(24)]
            self.store.put(source,Channel(cid,name,name_verified=verified),day,programmes,
                           cache_scope=collection_scope(self.config['sources'][source]))
        with self.store.db() as db:
            db.execute('UPDATE schedule_updates SET updated_at=? WHERE channel=?',
                       ((self.now-timedelta(hours=age)).isoformat(),source+'.'+cid))

    def plan(self):
        return preview(self.groups,self.config,self.now)['plans']

    def payload(self,mode='auto'):
        return {'mode':mode,'plans':[{k:p[k] for k in ('ids','groups','keep','priority')} for p in self.plan()]}

    def test_preview_apply_and_undo(self):
        before=self.store.snapshot(now=self.now)
        p=self.plan()
        self.assertEqual(len(p),1)
        self.assertTrue(p[0]['auto'])
        self.assertEqual(p[0]['priority'][0],'tricolor.2')
        result=apply(self.groups,self.config,self.payload(),self.now)
        self.assertEqual(len(result),1)
        self.assertEqual(len(self.groups.all()),1)
        self.assertEqual(self.store.snapshot(now=self.now),before)
        history=self.groups.merge_history()
        self.assertTrue(history[0]['can_undo'])
        self.assertEqual(history[0]['mode'],'auto')
        self.groups.undo_merge(history[0]['id'])
        self.assertEqual(len(self.groups.all()),2)
        self.assertFalse(self.groups.merge_history()[0]['can_undo'])

    def test_stale_evidence_and_exclusion(self):
        data=self.payload()
        self.groups.exclude({'ids':['yandex.1','tricolor.2'],'excluded':True})
        self.assertEqual(self.plan(),[])
        with self.assertRaises(Conflict): apply(self.groups,self.config,data,self.now)
        self.groups.exclude({'ids':['yandex.1','tricolor.2'],'excluded':False})
        self.put('tricolor','2','Same',age=49)
        self.assertFalse(self.plan()[0]['auto'])
        with self.assertRaises(Conflict): apply(self.groups,self.config,data,self.now)
        self.assertEqual(len(self.groups.all()),2)

    def test_ambiguity_and_atomic_failure(self):
        data=self.payload()
        self.put('yandex','3','Same')
        # A near-identical third candidate with one genuine substitution
        # remains unresolved, rather than a fully confirmed group.
        with self.store.db() as db:
            db.execute("UPDATE programmes SET title='Regional news' WHERE channel='yandex.3' AND start=(SELECT MIN(start) FROM programmes WHERE channel='yandex.3')")
        self.assertEqual(self.plan(),[])
        with self.assertRaises(Conflict): apply(self.groups,self.config,data,self.now)
        self.assertEqual(len(self.groups.all()),3)

    def test_custom_metadata_requires_manual_confirmation(self):
        self.groups.update('yandex.1',{'name':'Same','aliases':['Alias'],'tvg_ids':[],'revision':0})
        self.assertFalse(self.plan()[0]['auto'])
        result=apply(self.groups,self.config,self.payload('batch'),self.now)
        self.assertEqual(result[0]['id'],'yandex.1')
        self.assertEqual(result[0]['aliases'],['Alias'])
        g=result[0]
        self.groups.update(g['id'],{'name':'Edited','aliases':g['aliases'],'tvg_ids':[],'revision':g['revision']})
        h=self.groups.merge_history()[0]
        self.assertFalse(h['can_undo'])
        with self.assertRaises(Conflict): self.groups.undo_merge(h['id'])

    def test_format_differences_are_automatically_explained(self):
        # A provider adds a presentation prefix; underlying broadcasts agree.
        with self.store.db() as db:
            db.execute("UPDATE programmes SET title='Х/ф «'||title||'»' WHERE channel='tricolor.2'")
        p=self.plan()[0]
        self.assertTrue(p['auto'])
        self.assertEqual(p['percent'],100)
        self.assertEqual(p['exact_percent'],0)
        self.assertEqual(p['format_matches'],48)

    def test_high_score_with_content_difference_needs_review(self):
        with self.store.db() as db:
            db.execute("UPDATE programmes SET title='Regional news' WHERE channel='tricolor.2' AND start=(SELECT MIN(start) FROM programmes WHERE channel='tricolor.2')")
        p=self.plan()[0]
        self.assertGreater(p['percent'],95)
        self.assertFalse(p['auto'])

    def test_verified_hd_name_can_pass_strict_evidence(self):
        self.put('tricolor','2','Same HD')
        self.assertTrue(self.plan()[0]['auto'])


    def test_periodic_is_opt_in_and_persists_cooldown(self):
        self.assertEqual(run_periodic(self.groups,self.config,self.now)['status'],'disabled')
        self.assertIsNone(periodic_status(self.groups))
        self.config['auto_channel_merge']=True
        result=run_periodic(self.groups,self.config,self.now)
        self.assertEqual(result['merged'],1)
        self.assertEqual(periodic_status(ChannelGroups(self.store))['merged'],1)
        self.assertEqual(periodic_status(self.groups)['cumulative']['runs'],1)
        self.assertEqual(periodic_status(self.groups)['cumulative']['merged'],1)
        self.assertEqual(run_periodic(self.groups,self.config,self.now+timedelta(hours=1))['status'],'cooldown')
        self.groups.undo_merge(self.groups.merge_history()[0]['id'])
        self.assertEqual(self.plan(),[])
        self.assertEqual(run_periodic(self.groups,self.config,self.now+timedelta(hours=6))['merged'],0)
        self.assertEqual(periodic_status(self.groups)['cumulative']['runs'],2)
        self.assertEqual(periodic_status(self.groups)['cumulative']['merged'],1)

    def test_idle_readiness_and_durable_attempt(self):
        self.assertEqual(idle_readiness(self.groups,self.config,self.now),'disabled')
        self.config['auto_channel_merge']=True
        self.assertEqual(idle_readiness(self.groups,self.config,self.now),'ready')
        attempt={'status':'started','trigger':'idle','at':self.now.isoformat()}
        self.assertIsNone(periodic_attempt(self.groups))
        record_periodic_attempt(self.groups,attempt)
        self.assertEqual(periodic_attempt(ChannelGroups(self.store)),attempt)
        self.put('tricolor','2','Same',age=49)
        self.assertEqual(idle_readiness(self.groups,self.config,self.now),'no_fresh_data')
        self.put('tricolor','2','Same')
        self.assertEqual(run_periodic(self.groups,self.config,self.now)['merged'],1)
        self.assertEqual(idle_readiness(self.groups,self.config,self.now+timedelta(hours=1)),'cooldown')
        self.assertEqual(idle_readiness(self.groups,self.config,self.now+timedelta(hours=6)),'ready')

    def test_periodic_cancellation_leaves_no_changes(self):
        self.config['auto_channel_merge']=True
        checks=iter([False,True])
        self.assertEqual(run_periodic(self.groups,self.config,self.now,cancelled=lambda:next(checks))['status'],'cancelled')
        self.assertIsNone(periodic_status(self.groups))
        self.assertEqual(len(self.groups.all()),2)

    def test_periodic_keeps_unexplained_pairs_for_review(self):
        self.config['auto_channel_merge']=True
        with self.store.db() as db:
            db.execute("UPDATE programmes SET title='Regional news' WHERE channel='tricolor.2' AND start=(SELECT MIN(start) FROM programmes WHERE channel='tricolor.2')")
        result=run_periodic(self.groups,self.config,self.now)
        self.assertEqual(result['merged'],0)
        self.assertEqual(result['review'],1)
        self.assertEqual(len(self.groups.all()),2)


    def test_same_name_without_schedule_visible_for_review(self):
        with self.store.db() as db:
            db.execute("DELETE FROM programmes WHERE channel='yandex.1'")
            db.execute("UPDATE channels SET name='Анекдот ТВ'")
        result=preview(self.groups,self.config,self.now)
        self.assertEqual(result['plans'],[])
        self.assertEqual(result['candidate_count'],1)
        row=result['review'][0]
        self.assertEqual(row['reason'],'insufficient')
        self.assertTrue(row['manual'])
        self.assertEqual(row['groups'][0]['name'],'Анекдот ТВ')
        self.config['auto_channel_merge']=True
        self.assertEqual(run_periodic(self.groups,self.config,self.now)['review'],1)
        self.assertEqual(len(self.groups.all()),2)

    def test_ambiguous_pairs_are_visible(self):
        self.put('yandex','3','Same')
        # A near-identical third candidate with one genuine substitution
        # remains unresolved, rather than a fully confirmed group.
        with self.store.db() as db:
            db.execute("UPDATE programmes SET title='Regional news' WHERE channel='yandex.3' AND start=(SELECT MIN(start) FROM programmes WHERE channel='yandex.3')")
        result=preview(self.groups,self.config,self.now)
        self.assertFalse(result['plans'])
        self.assertEqual(len(result['review']),3)
        self.assertTrue(all(r['reason']=='ambiguous' for r in result['review']))


    def test_contextual_detail_matches_with_same_name_but_not_renamed_channel(self):
        for source,cid,name in [('yandex','1','Same'),('tricolor','2','Same')]:
            for delta in (-2,-1,0,1):
                day=self.now.date()+timedelta(days=delta)
                start=datetime.combine(day,datetime.min.time(),timezone.utc)
                events=[Programme(start+timedelta(hours=i),
                                  f'Show {i}'+('. Extra' if source=='yandex' and i<12 else ''),
                                  start+timedelta(hours=i+1)) for i in range(24)]
                self.store.put(source,Channel(cid,name,name_verified=True),day,events,
                               cache_scope=collection_scope(self.config['sources'][source]))
        with self.store.db() as db:
            db.execute('UPDATE schedule_updates SET updated_at=?',((self.now-timedelta(hours=1)).isoformat(),))
        p=self.plan()[0]
        self.assertTrue(p['auto'])
        self.assertEqual(p['evidence'],'contextual')
        with self.store.db() as db:
            db.execute("UPDATE channels SET name='Different name' WHERE id='yandex.1'")
        self.assertFalse(self.plan()[0]['auto'])


    def test_auto_blocker_visible_for_stale_evidence(self):
        self.put('yandex','1','Same',age=49)
        p=self.plan()[0]
        self.assertFalse(p['auto'])
        self.assertEqual(p['auto_blocker'],'stale_data')


    def test_archive_corroborates_only_with_independent_fresh_window(self):
        for source,cid in [('yandex','1'),('tricolor','2')]:
            for delta in (-2,-1,0,1):
                day=self.now.date()+timedelta(days=delta)
                start=datetime.combine(day,datetime.min.time(),timezone.utc)
                events=[Programme(start+timedelta(hours=i),f'Show {i}',start+timedelta(hours=i+1)) for i in range(24)]
                self.store.put(source,Channel(cid,'Same',name_verified=True),day,events,
                               cache_scope=collection_scope(self.config['sources'][source]))
            with self.store.db() as db:
                db.execute('UPDATE schedule_updates SET updated_at=? WHERE channel=?',((self.now-timedelta(hours=1)).isoformat(),source+'.'+cid))
                db.execute('UPDATE schedule_updates SET updated_at=? WHERE channel=? AND day<?',((self.now-timedelta(hours=72)).isoformat(),source+'.'+cid,self.now.date().isoformat()))
        self.assertTrue(self.plan()[0]['auto'])
        with self.store.db() as db:
            db.execute('UPDATE schedule_updates SET updated_at=? WHERE channel=? AND day=?',((self.now-timedelta(hours=72)).isoformat(),'yandex.1',self.now.date().isoformat()))
        self.assertFalse(self.plan()[0]['auto'])

    def test_duplicate_diagnostics_does_not_claim_global_approval(self):
        from core.auto_merge import duplicate_diagnostics
        r=duplicate_diagnostics(self.groups,self.config,now=self.now)
        self.assertIsNone(r['items'][0]['auto_blocker'])
        self.put('yandex','1','Same',age=49)
        r=duplicate_diagnostics(self.groups,self.config,now=self.now)
        self.assertEqual(r['items'][0]['auto_blocker'],'stale_data')


    def test_independent_observations_not_repeated_scans(self):
        from core.auto_merge import duplicate_diagnostics
        self.config['auto_channel_merge']=True
        # Five exact anchors per day; the rest add one-sided subtitles.
        # The usual 30% contextual threshold is not met.
        for cycle in range(3):
            now=self.now+timedelta(days=cycle)
            for source,cid in [('yandex','1'),('tricolor','2')]:
                for delta in (-1,0):
                    day=now.date()+timedelta(days=delta)
                    start=datetime.combine(day,datetime.min.time(),timezone.utc)
                    events=[Programme(start+timedelta(hours=i),f'Show {i}'+('. Extra' if source=='yandex' and i>=5 else ''),
                                      start+timedelta(hours=i+1)) for i in range(24)]
                    self.store.put(source,Channel(cid,'Same',name_verified=True),day,events,
                                   cache_scope=collection_scope(self.config['sources'][source]))
                with self.store.db() as db:
                    db.execute('UPDATE schedule_updates SET updated_at=? WHERE channel=? AND day>=?',
                               ((now-timedelta(hours=1)).isoformat(),source+'.'+cid,(now.date()-timedelta(days=1)).isoformat()))
            r=run_periodic(self.groups,self.config,now)
            self.assertEqual(r['new_observations'],1)
            if cycle<2:
                self.assertEqual(r['merged'],0)
                for _ in range(2):
                    report=duplicate_diagnostics(self.groups,self.config,now=now)
                    self.assertEqual(report['items'][0]['history']['count'],cycle+1)
                again=run_periodic(self.groups,self.config,now+timedelta(hours=6))
                self.assertEqual(again['new_observations'],0)
                self.assertEqual(again['merged'],0)
            else:
                self.assertEqual(r['merged'],1)
        self.assertEqual(len(self.groups.all()),1)


    def test_confirmed_different_competitor_no_longer_blocks_strict_pair(self):
        self.put('yandex','3','Same')
        with self.store.db() as db:
            db.execute("UPDATE programmes SET title=replace(title,'Show','Film') WHERE channel='yandex.3'")
        report=preview(self.groups,self.config,self.now)
        self.assertEqual(report['candidate_count'],3)
        self.assertEqual(report['refuted_competitors'],2)
        self.assertEqual(len(report['plans']),1)
        p=report['plans'][0]
        self.assertTrue(p['auto'])
        self.assertEqual(p['ids'],['tricolor.2','yandex.1'])
        self.assertEqual(p['refuted_alternatives'],2)
        self.assertEqual({r['reason'] for r in report['review']},{'refuted_competitor'})
        result=apply(self.groups,self.config,self.payload(),self.now)
        self.assertEqual(len(result),1)
        self.assertEqual(len(self.groups.all()),2)

    def test_stale_or_missing_competitor_still_blocks(self):
        self.put('yandex','3','Same',age=72)
        with self.store.db() as db:
            db.execute("UPDATE programmes SET title=replace(title,'Show','Film') WHERE channel='yandex.3'")
        report=preview(self.groups,self.config,self.now)
        self.assertEqual(report['refuted_competitors'],0)
        self.assertFalse(report['plans'])
        with self.store.db() as db:
            db.execute("DELETE FROM programmes WHERE channel='yandex.3'")
        report=preview(self.groups,self.config,self.now)
        self.assertFalse(report['plans'])
        self.assertEqual(report['refuted_competitors'],0)

    def test_competing_exact_pair_remains_ambiguous_with_identified_rival(self):
        self.put('yandex','3','Same')
        # A near-identical third candidate with one genuine substitution
        # remains unresolved, rather than a fully confirmed group.
        with self.store.db() as db:
            db.execute("UPDATE programmes SET title='Regional news' WHERE channel='yandex.3' AND start=(SELECT MIN(start) FROM programmes WHERE channel='yandex.3')")
        report=preview(self.groups,self.config,self.now)
        self.assertFalse(report['plans'])
        self.assertEqual(report['refuted_competitors'],0)
        row=next(r for r in report['review'] if r['ids']==['tricolor.2','yandex.1'])
        self.assertEqual(row['competitors'],[{'id':'yandex.3','name':'Same'}])
        self.assertEqual(row['competitor_count'],1)


    def test_complete_component_merges_all_three_atomically(self):
        self.put('yandex','3','Same HD')
        before=self.store.snapshot(now=self.now)
        report=preview(self.groups,self.config,self.now)
        self.assertEqual(report['candidate_count'],3)
        self.assertEqual(report['component_plans'],1)
        self.assertFalse(report['review'])
        p=report['plans'][0]
        self.assertTrue(p['auto'])
        self.assertEqual(p['pair_count'],3)
        self.assertEqual(p['ids'],['tricolor.2','yandex.1','yandex.3'])
        result=apply(self.groups,self.config,self.payload(),self.now)
        self.assertEqual(len(result),1)
        self.assertEqual(len(result[0]['members']),3)
        self.assertEqual(result[0]['primary'],'tricolor.2')
        self.assertEqual(self.store.snapshot(now=self.now),before)
        self.groups.undo_merge(self.groups.merge_history()[0]['id'])
        self.assertEqual(len(self.groups.all()),3)
        self.assertFalse(self.plan())

    def test_component_requires_all_links_and_freshness(self):
        self.put('yandex','3','Same')
        self.groups.exclude({'ids':['yandex.1','yandex.3'],'excluded':True})
        self.assertFalse(self.plan())
        self.groups.exclude({'ids':['yandex.1','yandex.3'],'excluded':False})
        payload=self.payload()
        self.assertEqual(len(payload['plans'][0]['ids']),3)
        self.put('yandex','3','Same',age=72)
        self.assertFalse(self.plan())
        with self.assertRaises(Conflict): apply(self.groups,self.config,payload,self.now)
        self.assertEqual(len(self.groups.all()),3)

    def test_component_periodic_and_same_source_only(self):
        self.put('yandex','3','Same')
        self.config['auto_channel_merge']=True
        self.assertEqual(run_periodic(self.groups,self.config,self.now)['merged'],1)
        self.assertEqual(len(self.groups.all()[0]['members']),3)

    def test_same_source_only_component_not_automatic(self):
        with self.store.db() as db:
            db.execute("DELETE FROM programmes WHERE channel='tricolor.2'")
            db.execute("DELETE FROM channels WHERE id='tricolor.2'")
        self.put('yandex','3','Same')
        self.put('yandex','4','Same')
        self.assertFalse(self.plan())


    def test_strict_existing_groups_can_combine_and_restore(self):
        self.put('yandex','3','Same')
        self.put('tricolor','4','Same HD')
        for ids in (['yandex.1','yandex.3'],['tricolor.2','tricolor.4']):
            self.groups.merge({'groups':[{'id':i,'revision':0} for i in ids],'keep':ids[0],'priority':ids})
        report=preview(self.groups,self.config,self.now)
        p=report['plans'][0]
        self.assertTrue(p['auto'])
        self.assertTrue(p['combination'])
        self.assertEqual(p['pair_count'],6)
        self.assertEqual(p['priority'],['tricolor.2','tricolor.4','yandex.1','yandex.3'])
        result=apply(self.groups,self.config,self.payload(),self.now)
        self.assertEqual(len(result[0]['members']),4)
        self.assertEqual(len(self.groups.undo_merge(self.groups.merge_history()[0]['id'])),2)
        self.assertFalse(self.plan())

    def test_established_group_and_two_singletons_can_combine(self):
        self.groups.merge({'groups':[{'id':'tricolor.2','revision':0},{'id':'yandex.1','revision':0}],
                           'keep':'tricolor.2','priority':['tricolor.2','yandex.1']})
        self.put('yandex','3','Same')
        self.put('tricolor','4','Same HD')
        p=self.plan()[0]
        self.assertTrue(p['combination'])
        self.assertTrue(p['auto'])
        self.assertEqual(p['member_count'],4)
        self.assertEqual(p['priority'][:2],['tricolor.2','yandex.1'])
        with self.store.db() as db:
            db.execute("UPDATE programmes SET title='Different' WHERE channel='yandex.1'")
        self.assertFalse(any(p.get('combination') for p in self.plan()))


    def test_known_name_variants_require_long_strict_schedule(self):
        for source,cid,name in [('yandex','1','Россия 1'),('tricolor','2','Россия HD')]:
            for delta in (-2,-1,0,1):
                day=self.now.date()+timedelta(days=delta)
                start=datetime.combine(day,datetime.min.time(),timezone.utc)
                events=[Programme(start+timedelta(hours=i),f'Show {i}',start+timedelta(hours=i+1)) for i in range(24)]
                self.store.put(source,Channel(cid,name,name_verified=True),day,events,
                               cache_scope=collection_scope(self.config['sources'][source]))
            with self.store.db() as db:
                db.execute('UPDATE schedule_updates SET updated_at=? WHERE channel=?',((self.now-timedelta(hours=1)).isoformat(),source+'.'+cid))
        p=self.plan()[0]
        self.assertTrue(p['auto'])
        self.assertEqual(p['evidence'],'name_variant')
        self.assertEqual(p['reason'],'variant')
        with self.store.db() as db:
            db.execute("UPDATE programmes SET title='Regional news' WHERE channel='yandex.1' AND start=(SELECT MIN(start) FROM programmes WHERE channel='yandex.1')")
        self.assertFalse(self.plan()[0]['auto'])

    def test_unrelated_names_require_history(self):
        self.put('yandex','1','Belros')
        self.put('tricolor','2','Soyuzny')
        p=self.plan()[0]
        self.assertFalse(p['auto'])
        self.assertEqual(p['auto_blocker'],'renamed_schedule')
        self.assertEqual(p['history']['count'],0)

    def test_component_exposes_problem_pair(self):
        self.put('yandex','3','Same',age=72)
        report=preview(self.groups,self.config,self.now)
        self.assertFalse(report['plans'])
        for r in report['review']:
            self.assertEqual(r['component_blocker']['reason'],'stale_data')
            self.assertIn('yandex.3',r['component_blocker']['raw_ids'])


    def put_shifted_alternative(self,age=1,offset=3):
        # Distinct titles per broadcast date prevent daily repetition from
        # voting for spurious offsets; source-day rows use genuine timestamps.
        for source,cid,name,h in [('yandex','1','Same HD',0),('tricolor','2','Same HD',0),('tricolor','3','Same',offset)]:
            for delta in (-2,-1,0,1):
                day=self.now.date()+timedelta(days=delta)
                start=datetime.combine(day,datetime.min.time(),timezone.utc)
                events=[Programme(start+timedelta(hours=i+h),f'Show {day.isoformat()} {i}',
                                  start+timedelta(hours=i+h+1)) for i in range(24)]
                self.store.put(source,Channel(cid,name,name_verified=True),day,events,
                               cache_scope=collection_scope(self.config['sources'][source]))
            with self.store.db() as db:
                db.execute('UPDATE schedule_updates SET updated_at=? WHERE channel=?',
                           ((self.now-timedelta(hours=age if cid=='3' else 1)).isoformat(),source+'.'+cid))

    def test_confirmed_shift_does_not_block_same_timeline(self):
        self.put_shifted_alternative()
        report=preview(self.groups,self.config,self.now)
        self.assertEqual(report['shifted_competitors'],2)
        self.assertEqual(len(report['plans']),1)
        p=report['plans'][0]
        self.assertTrue(p['auto'])
        self.assertEqual(p['ids'],['tricolor.2','yandex.1'])
        self.assertEqual(p['refuted_alternatives'],2)
        self.assertEqual({r['reason'] for r in report['review']},{'shifted_competitor'})
        self.assertTrue(all(not r['manual'] and r['shift'] for r in report['review']))
        before=self.store.snapshot(now=self.now)
        self.assertEqual(len(apply(self.groups,self.config,self.payload(),self.now)),1)
        self.assertEqual(self.store.snapshot(now=self.now),before)
        self.assertEqual(len(self.groups.all()),2)

    def test_stale_shift_does_not_remove_competition(self):
        self.put_shifted_alternative(age=72)
        report=preview(self.groups,self.config,self.now)
        self.assertEqual(report['shifted_competitors'],0)
        self.assertFalse(report['plans'])

    def test_shifted_pair_alone_never_becomes_merge_plan(self):
        self.put_shifted_alternative()
        self.groups.exclude({'ids':['tricolor.2','yandex.1'],'excluded':True})
        report=preview(self.groups,self.config,self.now)
        self.assertEqual(report['shifted_competitors'],2)
        self.assertFalse(report['plans'])


    def test_corrected_channel_is_visible_but_cannot_merge_or_compete(self):
        self.put('yandex','3','Same')
        self.groups.update('yandex.3',{'name':'','aliases':[],'tvg_ids':[],'revision':0,'time_offset_minutes':-180})
        report=preview(self.groups,self.config,self.now)
        self.assertEqual(len(report['plans']),1)
        self.assertEqual(report['plans'][0]['ids'],['tricolor.2','yandex.1'])
        self.assertTrue(report['plans'][0]['auto'])
        self.assertEqual(len(report['review']),2)
        self.assertTrue(all(r['reason']=='time_correction' and not r['manual'] for r in report['review']))


    def test_preview_and_periodic_agree_and_never_change_raw_schedules(self):
        self.put_shifted_alternative()
        self.config['auto_channel_merge']=True
        self.groups.update('tricolor.3',{'name':'','aliases':[],'tvg_ids':[],'revision':0,'time_offset_minutes':-180})
        raw=self.store.snapshot(now=self.now)
        shown=preview(self.groups,self.config,self.now)
        accepted=[p for p in shown['plans'] if p['auto']]
        self.assertEqual(len(accepted),1)
        self.assertEqual(shown['corrected_competitors'],2)
        with self.store.db() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM logical_pair_evidence').fetchone()[0],0)
        self.assertEqual(run_periodic(self.groups,self.config,self.now)['merged'],len(accepted))
        self.assertEqual(self.store.snapshot(now=self.now),raw)
        self.groups.undo_merge(self.groups.merge_history()[0]['id'])
        self.assertFalse(self.plan())
        self.assertEqual(self.store.snapshot(now=self.now),raw)

    def test_freshness_requires_common_consecutive_days_even_without_stale_rows(self):
        # The programme times still agree, but the cached day labels on one
        # side are inconsistent with the other's two-day collection.
        with self.store.db() as db:
            db.execute("UPDATE programmes SET day=date(day,'-2 days') WHERE channel='yandex.1'")
            db.execute("UPDATE schedule_updates SET day=date(day,'-2 days') WHERE channel='yandex.1'")
        p=self.plan()[0]
        self.assertFalse(p['auto'])
        self.assertEqual(p['auto_blocker'],'fresh_overlap')


    def test_sequence_requires_same_verified_name_and_fresh_subwindow(self):
        for source,cid in [('yandex','1'),('tricolor','2')]:
            for delta in (-2,-1,0,1):
                day=self.now.date()+timedelta(days=delta)
                start=datetime.combine(day,datetime.min.time(),timezone.utc)
                events=[]
                for i in range(48):
                    n=(delta+2)*48+i
                    title=f'Цикл {n%13}'
                    if source=='yandex' and n%10: title+=f'. Выпуск {n}'
                    stop=start+timedelta(minutes=[15,20,25,30,35,45,55,15][i%8])
                    events.append(Programme(start,title,stop))
                    start=stop
                self.store.put(source,Channel(cid,'Same',name_verified=True),day,events,
                               cache_scope=collection_scope(self.config['sources'][source]))
            with self.store.db() as db:
                db.execute('UPDATE schedule_updates SET updated_at=? WHERE channel=?',((self.now-timedelta(hours=1)).isoformat(),source+'.'+cid))
                db.execute('UPDATE schedule_updates SET updated_at=? WHERE channel=? AND day<?',
                           ((self.now-timedelta(hours=72)).isoformat(),source+'.'+cid,self.now.date().isoformat()))
        p=self.plan()[0]
        self.assertTrue(p['auto'])
        self.assertEqual(p['evidence'],'sequence')
        request=self.payload()
        with self.store.db() as db:
            db.execute("UPDATE schedule_updates SET updated_at=? WHERE channel='yandex.1' AND day=?",((self.now-timedelta(hours=72)).isoformat(),self.now.date().isoformat()))
        self.assertFalse(self.plan()[0]['auto'])
        with self.assertRaises(Conflict): apply(self.groups,self.config,request,self.now)
        with self.store.db() as db:
            db.execute("UPDATE schedule_updates SET updated_at=? WHERE channel='yandex.1'",((self.now-timedelta(hours=1)).isoformat(),))
            db.execute("UPDATE channels SET name='Other name' WHERE id='yandex.1'")
        # A renamed channel may not be found at all without enough exact
        # fingerprints; if found, the sequence may not authorize a merge.
        self.assertFalse(any(p['auto'] for p in self.plan()))


    def test_same_declared_shift_requires_strict_utc_match(self):
        for source,cid,name in [('yandex','1','Same (+2)'),('tricolor','2','Same+2 HD')]:
            for delta in (-2,-1,0,1):
                day=self.now.date()+timedelta(days=delta)
                start=datetime.combine(day,datetime.min.time(),timezone.utc)
                events=[Programme(start+timedelta(hours=i),f'Show {day.isoformat()} {i}',start+timedelta(hours=i+1)) for i in range(24)]
                self.store.put(source,Channel(cid,name,name_verified=True),day,events,
                               cache_scope=collection_scope(self.config['sources'][source]))
            with self.store.db() as db:
                db.execute('UPDATE schedule_updates SET updated_at=? WHERE channel=?',((self.now-timedelta(hours=1)).isoformat(),source+'.'+cid))
        self.assertTrue(self.plan()[0]['auto'])
        request=self.payload()
        with self.store.db() as db:
            db.execute("UPDATE channels SET name='Same+4 HD' WHERE id='tricolor.2'")
        self.assertFalse(any(p['auto'] for p in self.plan()))
        with self.assertRaises(Conflict): apply(self.groups,self.config,request,self.now)
        with self.store.db() as db:
            db.execute("UPDATE channels SET name='Same+2 HD' WHERE id='tricolor.2'")
            db.execute("UPDATE programmes SET title='Other broadcast' WHERE channel='tricolor.2' AND start=(SELECT MIN(start) FROM programmes WHERE channel='tricolor.2')")
        self.assertFalse(self.plan()[0]['auto'])
        self.assertEqual(self.plan()[0]['auto_blocker'],'shift_version_schedule')

    def test_group_sequence_combination_requires_all_fresh_links(self):
        # Both established groups are internally strict. Across providers
        # titles differ in detail but the diverse actual timeline agrees.
        start=self.now.replace(hour=0,minute=0,second=0)-timedelta(days=2)
        for source,cid in [('yandex','1'),('yandex','3'),('tricolor','2'),('tricolor','4')]:
            t=start; events={}
            i=0
            while t<start+timedelta(days=4):
                stop=t+timedelta(minutes=[20,25,30,35,40,45,50,55][i%8])
                title=f'Цикл передач {i%13}'
                if source=='yandex' and i%4!=0: title+=f'. Выпуск о городе {i}'
                events.setdefault(t.date(),[]).append(Programme(t,title,stop))
                t=stop; i+=1
            for day,rows in events.items():
                self.store.put(source,Channel(cid,'Same',name_verified=True),day,rows,
                               cache_scope=collection_scope(self.config['sources'][source]))
            with self.store.db() as db:
                db.execute('UPDATE schedule_updates SET updated_at=? WHERE channel=?',
                           ((self.now-timedelta(hours=1)).isoformat(),source+'.'+cid))
        for ids in (['yandex.1','yandex.3'],['tricolor.2','tricolor.4']):
            self.groups.merge({'groups':[{'id':i,'revision':0} for i in ids],'keep':ids[0],'priority':ids})
        report=preview(self.groups,self.config,self.now)
        p=report['plans'][0]
        self.assertTrue(p['auto'])
        self.assertEqual(p['evidence'],'group_sequence')
        self.assertEqual(len(p['group_sequence_pairs']),4)
        self.assertEqual(p['pair_count'],6)
        payload=self.payload()
        with self.store.db() as db:
            db.execute("UPDATE programmes SET title='Regional news' WHERE channel='yandex.3' AND start=(SELECT MIN(start) FROM programmes WHERE channel='yandex.3')")
        self.assertFalse(self.plan())
        with self.assertRaises(Conflict): apply(self.groups,self.config,payload,self.now)
        self.assertEqual(len(self.groups.all()),2)

    def test_long_interval_negative_evidence_requires_unrelated_titles(self):
        from core.merge_competition import incompatible_long_intervals,incompatible_slots
        left=[(i*7200,'',f'Film {i}',(i+1)*7200,'','') for i in range(24)]
        right=[(i*7200+420,'',f'Show {i}',(i+1)*7200+420,'','') for i in range(24)]
        self.assertEqual(incompatible_slots(left,right),(0,0))
        self.assertEqual(incompatible_long_intervals(left,right),(24,24))
        right=[(r[0],'',left[i][2],r[3],'','') for i,r in enumerate(right)]
        self.assertEqual(incompatible_long_intervals(left,right),(0,0))

    def test_long_interval_negative_evidence_still_requires_fresh_data(self):
        self.put('yandex','3','Same')
        with self.store.db() as db:
            db.execute("UPDATE programmes SET title=replace(title,'Show','Film'), start=datetime(start,'+7 minutes'), stop=datetime(stop,'+7 minutes') WHERE channel='yandex.3'")
            # read_events expects UTC ISO timestamps.
            db.execute("UPDATE programmes SET start=replace(start,' ','T')||'+00:00',stop=replace(stop,' ','T')||'+00:00' WHERE channel='yandex.3'")
        report=preview(self.groups,self.config,self.now)
        self.assertEqual(report['refuted_competitors'],2)
        self.assertTrue(report['plans'][0]['auto'])
        with self.store.db() as db:
            db.execute('UPDATE schedule_updates SET updated_at=? WHERE channel=?',
                       ((self.now-timedelta(hours=72)).isoformat(),'yandex.3'))
        report=preview(self.groups,self.config,self.now)
        self.assertEqual(report['refuted_competitors'],0)
        self.assertFalse(report['plans'])

    def test_primary_prefers_richer_fresh_epg_without_changing_identity(self):
        with self.store.db() as db:
            db.execute("UPDATE programmes SET description='Programme details', category='Documentary' WHERE channel='yandex.1'")
        p=self.plan()[0]
        self.assertTrue(p['auto'])
        self.assertEqual(p['keep'],'tricolor.2')
        self.assertEqual(p['priority'],['yandex.1','tricolor.2'])
        q=p['schedule_quality']
        self.assertTrue(q['applied'])
        self.assertEqual(q['reason'],'better_quality')
        self.assertEqual(len(q['days']),2)
        self.assertEqual({s['id']:s['score'] for s in q['scores']},{'yandex.1':100.0,'tricolor.2':90.0})
        before=self.store.snapshot(now=self.now)
        g=apply(self.groups,self.config,self.payload(),self.now)[0]
        self.assertEqual(g['id'],'tricolor.2')
        self.assertEqual(g['primary'],'yandex.1')
        self.assertEqual(self.store.snapshot(now=self.now),before)

    def test_quality_missing_fresh_comparison_does_not_change_fallback(self):
        from core.schedule_quality import recommend
        request={'groups':[{'id':'tricolor.2','revision':0},{'id':'yandex.1','revision':0}]}
        q=recommend(self.groups,request,self.config,self.now)
        self.assertEqual(q['reason'],'comparable_quality')
        self.assertEqual(q['recommended'],'tricolor.2')
        self.put('yandex','1','Same',age=49)
        with self.store.db() as db:
            db.execute("UPDATE programmes SET description='Programme details' WHERE channel='yandex.1'")
        q=recommend(self.groups,request,self.config,self.now)
        self.assertEqual(q['reason'],'insufficient_data')
        self.assertEqual(q['order'],['tricolor.2','yandex.1'])

    def test_quality_coverage_penalizes_gaps_and_overlap(self):
        from core.schedule_quality import measurements
        from zoneinfo import ZoneInfo
        day='2026-12-13'
        rows=[(day+'T00:00:00+00:00',day+'T08:00:00+00:00','Description',''),
              (day+'T07:00:00+00:00',day+'T12:00:00+00:00','',''),
              (day+'T14:00:00+00:00',day+'T23:00:00+00:00','',''),
              (day+'T23:00:00+00:00',None,'','')]
        length,coverage,overlap,count,known,described,categorized=measurements(rows,day,ZoneInfo('UTC'))
        self.assertEqual((length,coverage,overlap),(24*3600,21*3600,3600))
        self.assertEqual((count,known,described,categorized),(4,3,1,0))

    def test_quality_of_new_reserve_does_not_override_established_priority(self):
        self.groups.merge({'groups':[{'id':'tricolor.2','revision':0},{'id':'yandex.1','revision':0}],
                           'keep':'tricolor.2','priority':['tricolor.2','yandex.1']})
        self.put('yandex','3','Same')
        with self.store.db() as db:
            db.execute("UPDATE programmes SET description='Programme details',category='Documentary' WHERE channel='yandex.3'")
        plans=self.plan()
        self.assertEqual(len(plans),1)
        p=plans[0]
        self.assertEqual(p['priority'],['tricolor.2','yandex.1','yandex.3'])
        self.assertEqual(p['schedule_quality']['recommended'],'yandex.3')
        self.assertFalse(p['schedule_quality']['applied'])
