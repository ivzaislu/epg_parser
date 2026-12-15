import json, os, re, threading, time, logging, importlib, html, sqlite3, shutil
from pathlib import Path
from datetime import datetime, timedelta, date, timezone
from zoneinfo import ZoneInfo
from contextlib import asynccontextmanager
from urllib.parse import parse_qs, urlsplit, quote
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import HTMLResponse, Response, RedirectResponse, JSONResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from webui import render_home
from core.store import Store, archive_cutoff
from core.channel_groups import ChannelGroups, Conflict as ChannelGroupConflict
from core.alias_library import report as alias_report, apply as apply_alias_suggestions, accumulate as accumulate_aliases, reject as reject_alias, edit_batch as edit_alias_batch
from core.channel_lookup import lookup as lookup_channel
from core.alias_transfer import export as export_aliases, transfer as transfer_aliases, MAX_BYTES as MAX_ALIAS_BYTES
import csv
from core.channel_duplicates import scan as scan_channel_duplicates
from core.auto_merge import preview as preview_auto_merge, apply as apply_auto_merge, run_periodic, periodic_status, duplicate_diagnostics, periodic_attempt, record_periodic_attempt, idle_readiness
from core.group_collection import GroupCollection
from core.profile_collection import demands as profile_demands, prioritize as prioritize_profiles
from core.merge_statistics import report as merge_statistics
from core.group_audit import run as run_group_audit, report as group_audit_report
from core.group_guard import holds, latest_updates
from core.group_routing import GroupRouter, routing_enabled
from core.export_selection import current_selection, validate_selection, included
from core.export_cache import ExportCache
from core.alias_export import AliasExport
from core.schedule_quality import recommend as recommend_schedule_quality
from core.group_quality import run as run_group_quality, view as group_quality_view
from core.quality_history import report as quality_history_report
from core.iptv_playlists import PlaylistLibrary, parse as parse_playlist, MAX_BYTES as MAX_PLAYLIST_BYTES
from core.iptv_matches import PlaylistMatches
from core.iptv_epg import PlaylistEPG
from core.standalone_epg import StandaloneEPG
from core.profile_import import preview as preview_profile_import
from core.recovery import Recovery
from core.overview import Overview
from core.quality import Quality
from core.progress import Progress, collection_scope
from core.diagnostics import new_result, mark as mark_day, finish as finish_diagnostic, publication_success
from core.channel_regions import Regions, CITIES, effective, channel_link
from core.catalogues import Catalogues, bundled_channels, bundled_snapshot, validate_rows, MAX_BYTES as MAX_CATALOGUE_BYTES
from sources.yandex import VERIFIED_REGIONS
from core.models import Channel
from core.http_source import wait_request
from core.images import image_url
from core.picons import Picons, CDN, MAX_BYTES, ID
from core.picon_library import PiconLibrary
from core.picon_health import audit as audit_picon_health, restore as restore_picon_health
from core.picon_storage import optimize as optimize_picon_storage
from core.picon_import import import_images, MAX_UPLOAD as MAX_PICON_IMPORT
from core.picon_output import PiconOutput
from core.picon_assignments import change as change_picon_assignment, batch_change as batch_picon_assignment, AssignmentConflict
from core.picon_matching import report as picon_match_report, bulk_preview as picon_bulk_preview
from core.picon_processing import profile as validate_picon_profile, is_current as picon_is_current
from core.test_cleanup import remove_demo_data
from dataclasses import replace, asdict
from core.models import StopSource, TransientNetworkError, ChannelUnavailable, ScheduleUnavailable, ScheduleNotPublished
from core.registry import discover_modules, merged_config, fields_for, apply_form, due_sources, migrate_common, migrate_legacy_flags, is_single, single_channels

logging.basicConfig(level=logging.INFO)
log=logging.getLogger('epg')
VERSION=Path(__file__).with_name('VERSION').read_text().strip()
DATA=Path(os.environ.get('EPG_DATA','data')); DATA.mkdir(parents=True,exist_ok=True)
CONFIG=DATA/'config.json'
if not CONFIG.exists(): CONFIG.write_text(Path(__file__).with_name('config.json').read_text())
store=Store(DATA/'epg.sqlite')
TEST_MODE=os.environ.get('EPG_TEST_MODE')=='1'
REGISTRY=discover_modules(include_test=TEST_MODE)
quality=Quality(store)
progress=Progress(store)
recovery=Recovery(store)
regions=Regions(store)
catalogues=Catalogues(store)
channel_groups=ChannelGroups(store)
playlists=PlaylistLibrary(store)
playlist_matches=PlaylistMatches(channel_groups)
playlist_epg=PlaylistEPG(playlist_matches)
standalone_epg=StandaloneEPG(playlist_matches)
picons=Picons(store,DATA/'picons')
picon_library=PiconLibrary(Path(__file__).with_name('picon_220x132'),DATA/'picons'/'imports')
picon_output=PiconOutput(store)
export_cache=ExportCache(store.path,picons.root)
overview=Overview(store,DATA)
if not TEST_MODE:
    remove_demo_data(store,picons)
picons.cleanup_assigned()
# Retire obsolete settings without deleting previously collected data.
raw_config=json.loads(CONFIG.read_text())
changed=migrate_common(raw_config)
changed=migrate_legacy_flags(raw_config) or changed
for section in ('sources','export_selection'):
    entries=raw_config.get(section,{})
    for retired in (('dzen',) if TEST_MODE else ('demo','dzen')):
        if retired in entries and (retired!='demo' or section=='sources'):
            del entries[retired]
            changed=True
if changed:
    tmp=CONFIG.with_suffix('.tmp')
    tmp.write_text(json.dumps(raw_config,ensure_ascii=False,indent=2)); tmp.replace(CONFIG)
picon_state={'running':False,'selected':0,'done':0,'saved':0,'missing':0,'errors':0,'recognized':0,'message':''}
lock=threading.Lock(); config_lock=threading.Lock(); stop=threading.Event()
cancel=threading.Event(); paused=threading.Event()
class StorageFailure(RuntimeError): pass

def halted(): return stop.is_set() or cancel.is_set()
def disk_guard(cfg):
    if shutil.disk_usage(DATA).free < int(cfg.get('min_free_mb',500))*1024**2:
        raise StorageFailure('Недостаточно свободного места для записи EPG')

state={'version':VERSION,'running':False,'last_run':None,'messages':[], 'success':0,'errors':0,'skipped':0,'reused':0,'sources':quality.latest(REGISTRY)}

def settings():
    with config_lock: return merged_config(json.loads(CONFIG.read_text()), REGISTRY)
def save(c):
    with config_lock:
        tmp=CONFIG.with_suffix('.tmp'); tmp.write_text(json.dumps(c,ensure_ascii=False,indent=2)); tmp.replace(CONFIG)
def message(s, source=None):
    log.info(s); state['messages']=(state['messages']+[s])[-100:]
    if source is not None:
        source['messages']=(source['messages']+[s])[-50:]
PICON_RETRY_HOURS=168

def picon_wait(source):
    wait_request(source,halted)

class InlinePicons:
    """One bounded attempt per missing channel, on an existing EPG page."""
    def __init__(self,source,cfg,global_cfg,stat,name='yandex'):
        self.name=name
        self.source=source
        self.scope=collection_scope(cfg)
        self.global_cfg=global_cfg
        self.stat=stat
        self.attempts=picons.attempts(self.scope)
        self.attempts_by_scope={self.scope:self.attempts}
        self.cutoff=datetime.now(timezone.utc)-timedelta(hours=PICON_RETRY_HOURS)
        self.done=set()
        self.cdn=None
        self.blocked=False

    def set_scope(self,scope):
        if scope!=self.scope:
            if scope not in self.attempts_by_scope:
                self.attempts_by_scope[scope]=picons.attempts(scope)
            self.scope=scope
            self.attempts=self.attempts_by_scope[scope]

    def eligible(self,cid):
        if self.blocked or halted() or cid in self.done or not ID.fullmatch(cid): return False
        if picons.covered(cid):
            self.done.add(cid)
            self.stat['picons_existing']+=1
            return False
        stamp=self.attempts.get(cid,{}).get('last_attempt')
        if stamp and datetime.fromisoformat(stamp)>self.cutoff:
            self.done.add(cid)
            self.stat['picons_deferred']+=1
            return False
        return True

    def attempt(self,cid,channel,logo):
        if not self.eligible(cid) or not logo: return
        self.done.add(cid)
        label=f'{channel.name} ({cid})'
        try:
            disk_guard(self.global_cfg)
            if self.cdn is None:
                if self.name=='tricolor':
                    from sources.tricolor import AGENT as TRICOLOR_AGENT
                    self.cdn=CDN(TRICOLOR_AGENT,lambda:picon_wait(self.source),hosts={'www.tricolor.ru'},require_robots=True)
                else:
                    from sources.yandex import AGENT
                    self.cdn=CDN(AGENT,lambda:picon_wait(self.source))
            message(f'Picons/EPG: {label}: logo found {logo}',self.stat)
            data=self.cdn.fetch(logo)
            disk_guard(self.global_cfg)
            picons.save(cid,data,'auto')
            picons.record(cid,self.scope,'Сохранён')
            self.stat['picons_saved']+=1
            message(f'Picons/EPG: {label}: saved',self.stat)
        except StopSource as exc:
            self.blocked=True
            if halted(): return
            picons.record(cid,self.scope,str(exc))
            self.stat['picons_errors']+=1
            self.stat['picons_blocked']=True
            message(f'Picons/EPG: {label}: CDN остановлен до следующего запуска: {exc}',self.stat)
            if self.name=='tricolor': raise
        except ValueError as exc:
            picons.record(cid,self.scope,str(exc))
            self.stat['picons_errors']+=1
            message(f'Picons/EPG: {label}: {exc}',self.stat)

    def missing(self,cid,channel):
        if not self.eligible(cid): return
        self.done.add(cid)
        picons.record(cid,self.scope,'Логотип не распознан')
        self.stat['picons_missing']+=1
        message(f'Picons/EPG: {channel.name} ({cid}): logo not recognized',self.stat)

    def close(self):
        if self.cdn: self.cdn.close()

def module_candidates(name,cfg,source,refresh=False):
    module,meta=REGISTRY[name]
    if meta.get('catalogue_mode')=='independent':
        cached=catalogues.get(name,cfg)
        seed=None if cached['channels'] else bundled_channels(module,cfg)
        rows=catalogues.candidates(name,cfg,source,module.validate_catalogue_channel,refresh,seed)
        log.info('%s: catalogue %s, %d candidates',name,
                 'stored' if cached['channels'] and not refresh else 'bundled' if seed is not None else 'discovered',len(rows))
        return rows
    return source.collection_candidates()

def collect(names,target=None,manual=False):
    try:
        state.update(running=True,messages=[],success=0,errors=0,skipped=0,reused=0,current=None)
        c=settings()
        disk_guard(c)
        picons.cleanup_assigned()
        # Explicit source/channel commands retain their existing semantics.
        group_policy=None
        needed={}
        if not target and (not manual or len(names)>1):
            try:
                needed=profile_demands(playlist_epg,c,REGISTRY,standalone_epg)
            except Exception:
                # A profile failure must not stop ordinary collection.
                log.exception('EPG profile demand unavailable; retaining normal collection queue')
        if c.get('group_collection') is True and not target and not (manual and len(names)==1):
            with store.db() as db:
                db.execute('BEGIN')
                group_policy=GroupCollection(channel_groups._list(db),c,REGISTRY,current_selection(c,REGISTRY),held=holds(db))
            names=group_policy.order_sources(names)
        auto_merge_ready=False
        for name in names:
            if halted(): break
            cfg=c['sources'].get(name,{})
            if name not in REGISTRY or not cfg.get('enabled'): continue
            if manual and not target:
                recovery.clear(name)
            previous=state['sources'].get(name,{})
            stat={'running':True,'last_run':None,'last_success':previous.get('last_success'),'channels':0,'expected':0,'success':0,'errors':0,'skipped':0,'reused':0,'skipped_channels':0,'skipped_unrequested':0,'missing_schedule_days':0,'unavailable_schedule_days':0,'channels_with_data':0,'completed_channels':0,'messages':[]}
            single=is_single(REGISTRY[name][1])
            if single: stat['last_publication_success']=previous.get('last_publication_success')
            state['sources'][name]=stat
            source=None; inline=None; diagnostic=None; channel=None; channel_cfg=cfg
            completed=False
            assignments=regions.all() if name=='yandex' else {}
            targets=set(target if isinstance(target,(list,tuple,set)) else [target]) if target else set()
            stat['targeted']=bool(targets)
            stat['schedule_calls']=0
            stat['channel_results']={}
            try:
                disk_guard(c)
                state['current']={'source':name,'channel':None,'date':None}
                source=REGISTRY[name][0].Source(cfg)
                if name=='yandex' and not targets:
                    installed=regions.apply_verified_defaults(cfg,VERIFIED_REGIONS)
                    if installed:
                        assignments=regions.all()
                        message(f'{name}: проверенные региональные привязки: {", ".join(installed)}',stat)
                grouped=not single and getattr(source,'grouped',False) is True
                if grouped or hasattr(source,'cancelled'): source.cancelled=halted
                if name in ('yandex','tricolor') and cfg.get('auto_picons') is True:
                    stat.update(picons_saved=0,picons_existing=0,picons_missing=0,picons_errors=0,picons_deferred=0,picons_blocked=False)
                    inline=InlinePicons(source,cfg,c,stat,name=name)
                rotating=not single and callable(getattr(source,'collection_candidates',None))
                if rotating:
                    saved_links=progress.saved_links(name) if targets else {}
                    resolved={}
                    for cid in targets:
                        a=assignments.get(cid,{})
                        row=saved_links.get(cid,{})
                        url=a.get('url') or row.get('url')
                        if url and name=='yandex':
                            try: _,url=channel_link(url,cid)
                            except ValueError: continue
                            resolved[cid]=Channel(cid,row.get('name',cid),url,name_verified=bool(row.get('name_verified')))
                    if targets and targets<=resolved.keys():
                        candidates=list(resolved.values())
                    else:
                        candidates=list({ch.id:ch for ch in module_candidates(name,cfg,source)}.values())
                        candidates.extend(resolved.values())
                    by_id={ch.id:ch for ch in candidates}
                    for cid,a in assignments.items():
                        if a.get('url') and cid not in by_id:
                            by_id[cid]=Channel(cid,cid,a['url'])
                    candidates=[ch for ch in by_id.values() if not assignments.get(ch.id,{}).get('excluded')]
                    limit=None if source.all_channels else source.test_channel_limit
                    if targets:
                        channels=[ch for ch in candidates if ch.id in targets]
                        stat['deferred_channels']=0
                    else:
                        eligible=progress.select(name,cfg,candidates,None,assignments=assignments)
                        stat['deferred_channels']=len(candidates)-len(eligible)
                        # Grouped endpoints already fetch batches; do not pretend
                        # that skipping a row avoids a grouped HTTP request.
                        if group_policy and not grouped and REGISTRY[name][1].get('catalogue_mode')=='independent':
                            delegated=group_policy.delegations(name,eligible,regions.all(),recovery.all(),progress.fresh_snapshot,
                                                               verification_updates=latest_updates(store,name),protected=needed)
                            stat['delegated_channels']=len(delegated)
                            stat['delegated_ids']=delegated
                            original_queue=eligible if limit is None else eligible[:limit]
                            stat['delegated_within_limit']=sum(ch.id in delegated for ch in original_queue)
                            eligible=[ch for ch in eligible if ch.id not in delegated]
                            if delegated: message(f'{name}: резервных каналов не запрошено: {len(delegated)}; актуальное расписание у приоритетных участников',stat)
                        channels=eligible if limit is None else eligible[:limit]
                        if not manual and not grouped and REGISTRY[name][1].get('catalogue_mode')=='independent' and needed:
                            # Only finite independent queues can benefit from
                            # advancement. No additional collection requests.
                            snapshot={}
                            if limit is not None and 1<limit<len(eligible) and any(name+'.'+ch.id in needed for ch in eligible):
                                snapshot=progress.fresh_snapshot(name,cfg)
                            channels,profile_stat=prioritize_profiles(name,cfg,eligible,limit,needed,assignments,snapshot)
                            stat.update(profile_stat)
                            if stat['profile_advanced_ids']:
                                message(f"{name}: приоритет профилей EPG: {len(stat['profile_advanced_ids'])} каналов продвинуто в текущую очередь",stat)
                        if group_policy and not grouped and REGISTRY[name][1].get('catalogue_mode')=='independent':
                            stat['verification_ids']=[ch.id for ch in channels if ch.id in group_policy.verification_ids]
                            if stat['verification_ids']: message(f"{name}: в обычной очереди резервов для контрольного обновления: {len(stat['verification_ids'])}",stat)
                    if targets and not channels: raise ValueError('Канал не найден в каталоге или исключён; проверьте ссылку и настройки')
                    if not channels:
                        message(f'{name}: нет каналов, готовых к сбору; отложено {stat["deferred_channels"]}',stat)
                    stat['selected_ids']=[ch.id for ch in channels]
                    message(f"{name}: очередь: выбрано {len(channels)} из {len(candidates)}, ID: {','.join(stat['selected_ids'])}",stat)
                else:
                    channels=single_channels(source,REGISTRY[name][1],targets) if single else source.channels()
                    if REGISTRY[name][1].get('catalogue_mode')=='grouped' and channels:
                        catalogues.save(name,cfg,list({ch.id:ch for ch in channels}.values()),'grouped',merge=True,seed=bundled_channels(REGISTRY[name][0],cfg))
                channels=list({ch.id:ch for ch in channels}.values())
                with store.db() as db:
                    known_names={cid:(label,bool(verified)) for cid,label,verified in db.execute('SELECT id,name,name_verified FROM channels WHERE source=?',(name,))}
                    known_logos=dict(db.execute('SELECT id,logo FROM channels WHERE source=?',(name,))) if inline else {}
                channels=[replace(ch,name=known_names[name+'.'+ch.id][0],name_verified=True) if known_names.get(name+'.'+ch.id,('',False))[1] else ch for ch in channels]
                stat['selected_ids']=[ch.id for ch in channels]
                stat['channel_names']={ch.id:ch.name for ch in channels}
                stat['verified_names']=[ch.id for ch in channels if ch.name_verified]
                if not target and channels: quality.catalogue(name,cfg,channels)
                stat['channels']=len(channels)
                stat['candidate_count']=getattr(source,'candidate_count',len(channels))
                stat['expected']=len(channels)*(cfg['days_forward']+1)
                message(f'{name}: найдено каналов {len(channels)}',stat)
                stat['finished_ids']=[]
                use_freshness=(rotating or grouped) and not isinstance(target,str)
                fresh_snapshot=progress.fresh_snapshot(name,cfg) if use_freshness and channels else {}
                if use_freshness:
                    log.info('%s: SQLite freshness snapshot: %d channel/scope pairs, %d days',
                             name,len(fresh_snapshot),sum(map(len,fresh_snapshot.values())))
                for channel in channels:
                    if halted(): break
                    saved=0; fetched=False
                    assignment=assignments.get(channel.id,{})
                    channel_cfg=effective(cfg,assignment)
                    if name=='yandex' and rotating:
                        source.region=str(channel_cfg['region']); source.zone=ZoneInfo(channel_cfg['timezone'])
                        if assignment.get('url') or assignment.get('region'):
                            _,url=channel_link(assignment.get('url') or channel.url,channel.id)
                            channel=replace(channel,url=url)
                        if inline:
                            scope=collection_scope(channel_cfg)
                            inline.set_scope(scope)
                    day=datetime.now(ZoneInfo(channel_cfg['timezone'])).date()
                    diagnostic=new_result(cfg['days_forward']+1)
                    stat['channel_results'][channel.id]=diagnostic
                    cid=name+'.'+channel.id
                    if inline: inline.eligible(cid)
                    fresh=progress.fresh_days(name,channel_cfg,channel,snapshot=fresh_snapshot) if use_freshness else set()
                    for delta in range(-1,cfg['days_forward']):
                        if halted(): break
                        d=day+timedelta(days=delta)
                        state['current']={'source':name,'channel':channel.id,'name':channel.name,'date':d.isoformat()}
                        try:
                            if d.isoformat() in fresh:
                                state['reused']+=1; stat['reused']+=1
                                mark_day(diagnostic,d,'cached')
                            else:
                                disk_guard(c)
                                stat['schedule_calls']+=1
                                events=source.schedule(channel,d)
                                fetched=True
                                original=getattr(source,'last_channel_name','')
                                if original:
                                    channel=replace(channel,name=original,name_verified=True)
                                    stat['channel_names'][channel.id]=original
                                    if channel.id not in stat['verified_names']: stat['verified_names'].append(channel.id)
                                    state['current']['name']=original
                                logo=getattr(source,'last_channel_logo','')
                                if logo: channel=replace(channel,logo=logo)
                                if rotating or grouped:
                                    store.put(name,channel,d,events,cache_scope=collection_scope(channel_cfg),replace_scope=bool(assignment.get('region')))
                                else:
                                    store.put(name,channel,d,events)
                                state['success']+=1; stat['success']+=1
                                mark_day(diagnostic,d,'saved')
                            saved+=1
                            if saved==1: stat['channels_with_data']+=1
                            if inline:
                                inline.attempt(cid,channel,channel.logo or known_logos.get(cid,''))
                        except ChannelUnavailable as exc:
                            remaining=cfg['days_forward']-delta
                            mark_day(diagnostic,d,'region_unavailable',exc)
                            for following in range(1,remaining):
                                mark_day(diagnostic,d+timedelta(days=following),'not_requested','После регионального перенаправления')
                            state['skipped']+=remaining; stat['skipped']+=remaining
                            stat['skipped_channels']+=1
                            stat['skipped_unrequested']+=remaining-1
                            message(f'{name}/{channel.id} ({channel.name})/{d}: {exc}; пропущено дней {remaining}',stat)
                            break
                        except ScheduleUnavailable as exc:
                            state['skipped']+=1; stat['skipped']+=1
                            key='missing_schedule_days' if isinstance(exc,ScheduleNotPublished) else 'unavailable_schedule_days'
                            stat[key]+=1
                            mark_day(diagnostic,d,'not_published' if isinstance(exc,ScheduleNotPublished) else 'unavailable',exc)
                            original=getattr(source,'last_channel_name','')
                            if original:
                                channel=replace(channel,name=original,name_verified=True)
                                stat['channel_names'][channel.id]=original
                                if channel.id not in stat['verified_names']: stat['verified_names'].append(channel.id)
                                store.confirm_name(cid,original)
                            message(f'{name}/{channel.id} ({channel.name})/{d}: {exc}',stat)
                        except (sqlite3.DatabaseError, OSError, StorageFailure, StopSource) as exc:
                            if d.isoformat() not in diagnostic['days']: mark_day(diagnostic,d,'stopped',exc)
                            raise
                        except Exception as exc:
                            if d.isoformat() not in diagnostic['days']: mark_day(diagnostic,d,'error',exc)
                            state['errors']+=1; stat['errors']+=1
                            message(f'{name}/{channel.id} ({channel.name})/{d}: {exc}',stat)
                    finish_diagnostic(diagnostic,halted())
                    finished=not halted()
                    stat['channel_results'][channel.id]=progress.save_diagnostic(
                        name,channel_cfg,channel,diagnostic,finished=rotating and finished)
                    diagnostic=None
                    if finished and not halted():
                        if inline and (fetched or name=='tricolor') and not (channel.logo or known_logos.get(cid,'')): inline.missing(cid,channel)
                        stat['finished_ids'].append(channel.id)
                    if saved==cfg['days_forward']+1:
                        stat['completed_channels']+=1
                completed=not halted()
            except StopSource as exc:
                state['errors']+=1; stat['errors']+=1; message(f'{name}: {exc}',stat)
                if not halted():
                    temporary=isinstance(exc,TransientNetworkError)
                    # A targeted timeout does not schedule an unsolicited full run.
                    # Protective stops always hold automatic collection of this source.
                    if not target or not temporary:
                        pending=recovery.fail(name,exc,temporary=temporary)
                        if pending['blocked']:
                            message(f'{name}: автоматический сбор остановлен до ручного запуска: {pending["reason"]}',stat)
                        else:
                            message(f'{name}: повторный сбор не раньше {pending["retry_at"]} (попытка {pending["attempts"]})',stat)
            except (sqlite3.DatabaseError, OSError, StorageFailure) as exc:
                stat['errors']+=1; message(f'{name}: {exc}',stat)
                paused.set(); raise
            except Exception as exc:
                state['errors']+=1; stat['errors']+=1; message(f'{name}: {exc}',stat)
                if not target and not halted() and name in recovery.all():
                    recovery.fail(name,exc,temporary=False)
            finally:
                if diagnostic is not None and channel is not None:
                    finish_diagnostic(diagnostic,True)
                    try: stat['channel_results'][channel.id]=progress.save_diagnostic(name,channel_cfg,channel,diagnostic)
                    except (sqlite3.DatabaseError,OSError) as exc:
                        paused.set(); message(f'Диагностика не сохранена: {exc}',stat)
                try:
                    if inline: inline.close()
                    if source is not None: source.close()
                except Exception as exc:
                    state['errors']+=1; stat['errors']+=1; message(f'{name}: close: {exc}',stat)
                stat.update(running=False,last_run=datetime.now().astimezone().isoformat(timespec='seconds'))
                if stat['expected'] and stat['success']+stat['reused']==stat['expected'] and not stat['errors']:
                    stat['last_success']=stat['last_run']
                try:
                    if not target:
                        if completed and not halted(): recovery.clear(name)
                        stat['collection_completed']=completed and not halted()
                        if single:
                            stat['publication_success']=publication_success(stat)
                            if stat['publication_success']: stat['last_publication_success']=stat['last_run']
                        quality.finish(name,stat)
                except (sqlite3.DatabaseError,OSError) as exc:
                    paused.set(); message(f'История не сохранена: {exc}',stat)
                    raise
                if completed and stat['success']>0 and not target: auto_merge_ready=True
                if target: state['sources'][name]=previous
                log.info('%s: использовано свежих расписаний из SQLite %d',name,stat['reused'])
                log.info('%s: нет опубликованного расписания %d, недоступных отдельных дней %d',name,stat['missing_schedule_days'],stat['unavailable_schedule_days'])
                log.info('%s: сохранено %d/%d, пропущено %d, ошибок %d; каналы с данными %d, полные %d, пропущенные %d',name,stat['success'],stat['expected'],stat['skipped'],stat['errors'],stat['channels_with_data'],stat['completed_channels'],stat['skipped_channels'])
        if not halted(): store.prune(settings().get('archive_days',7))
        if auto_merge_ready and not halted() and not paused.is_set():
            after_collection_group_audit()
            after_collection_auto_merge()
            after_collection_quality()
            after_collection_aliases()
        elif not target and settings().get('auto_channel_merge') is True:
            note_auto_merge_attempt('cancelled' if halted() or paused.is_set() else 'no_new_data')
    except (sqlite3.DatabaseError,OSError,StorageFailure) as exc:
        paused.set(); state['errors']+=1; message(f'Сбор приостановлен: {exc}')
    except Exception as exc:
        state['errors']+=1; message(str(exc))
    finally:
        state.update(running=False,current=None,last_run=datetime.now().astimezone().isoformat(timespec='seconds')); lock.release()
def note_auto_merge_attempt(status,trigger='collection',*,persist=True):
    attempt={'status':status,'at':datetime.now(timezone.utc).isoformat(),'trigger':trigger}
    state['auto_merge_attempt']=attempt
    if persist:
        try:
            disk_guard(settings())
            record_periodic_attempt(channel_groups,attempt)
        except (sqlite3.DatabaseError,OSError,StorageFailure):
            # Keep the in-memory diagnosis without masking the original failure.
            log.exception('Не сохранена диагностика автообъединения')
    return status


def after_collection_auto_merge(trigger='collection'):
    cfg=settings()
    if cfg.get('auto_channel_merge') is not True: return note_auto_merge_attempt('disabled',trigger)
    if halted() or paused.is_set(): return note_auto_merge_attempt('cancelled',trigger)
    if recovery.all(): return note_auto_merge_attempt('recovery',trigger)
    if not duplicate_scan_lock.acquire(blocking=False): return note_auto_merge_attempt('busy',trigger)
    try:
        disk_guard(cfg)
        note_auto_merge_attempt('started',trigger)
        # Recheck the switch and source settings before committing, without
        # holding the configuration lock across the entire scan.
        result=run_periodic(channel_groups,cfg,cancelled=lambda:halted() or paused.is_set() or settings()!=cfg or bool(recovery.all()))
        note_auto_merge_attempt(result['status'],trigger)
        if result['status']=='completed':
            message(f"Автообъединение: {result['merged']} операций, расширений {result['extensions']}, на проверку {result['review']}, новых наблюдений {result['new_observations']}")
        return result['status']
    except (sqlite3.DatabaseError,OSError,StorageFailure):
        note_auto_merge_attempt('error',trigger,persist=False)
        raise
    except Exception as exc:
        note_auto_merge_attempt('error',trigger)
        log.exception('Автообъединение: %s',exc)
        message(f'Автообъединение не выполнено: {exc}')
        return 'error'
    finally:
        duplicate_scan_lock.release()


def idle_auto_merge():
    """Use cached evidence only while the normal collection lock is free."""
    cfg=settings()
    if cfg.get('auto_channel_merge') is not True: return 'disabled'
    if halted() or paused.is_set(): return 'cancelled'
    if not lock.acquire(blocking=False): return 'busy'
    try:
        if halted() or paused.is_set(): return 'cancelled'
        if recovery.all(): return note_auto_merge_attempt('recovery','idle')
        disk_guard(cfg)
        readiness=idle_readiness(channel_groups,cfg)
        if readiness=='cooldown': return readiness
        if readiness!='ready': return note_auto_merge_attempt(readiness,'idle')
        # Preserve the audit-before-merge order of the normal collection path.
        after_collection_group_audit()
        return after_collection_auto_merge('idle')
    except (sqlite3.DatabaseError,OSError,StorageFailure) as exc:
        paused.set()
        note_auto_merge_attempt('error','idle',persist=False)
        message(f'Автообъединение приостановлено: {exc}')
        return 'error'
    finally:
        lock.release()

def after_collection_group_audit():
    if halted() or paused.is_set(): return
    if not duplicate_scan_lock.acquire(blocking=False): return
    try:
        cfg=settings()
        disk_guard(cfg)
        result=run_group_audit(channel_groups,cfg,cancelled=lambda:halted() or paused.is_set() or settings()!=cfg)
        if result['status']=='completed':
            c=result['counts']
            message(f"Контроль объединений: совпадают {c['verified']}, конфликтов {c['conflict']}, требуют проверки {c['review']+c['scope']}, недостаточно данных {c['insufficient']}")
            if result['suspended']: message('Независимый сбор и XMLTV восстановлены для групп: '+', '.join(result['suspended']))
            if result['resumed']: message('Единое расписание восстановлено для групп: '+', '.join(result['resumed']))
    except (sqlite3.DatabaseError,OSError,StorageFailure):
        raise
    except Exception as exc:
        log.exception('Контроль объединений: %s',exc)
        message(f'Контроль объединений не выполнен: {exc}')
    finally:
        duplicate_scan_lock.release()

def launch(names=None, manual=False,target=None):
    if not lock.acquire(blocking=False): return False
    if paused.is_set() and not manual:
        lock.release(); return False
    if manual: paused.clear()
    cancel.clear()
    state['running']=True
    try:
        threading.Thread(target=collect,args=(list(REGISTRY) if names is None else list(names),target,manual),daemon=True).start()
    except Exception:
        state['running']=False; lock.release(); raise
    return True

def after_collection_aliases():
    cfg=settings()
    if cfg.get('auto_channel_aliases') is not True or halted() or paused.is_set() or recovery.all(): return
    disk_guard(cfg)
    result=accumulate_aliases(channel_groups,cfg,cancelled=lambda:halted() or paused.is_set() or settings()!=cfg)
    if result['added']: message(f"Библиотека алиасов: добавлено {result['added']} имён")


def idle_aliases():
    if settings().get('auto_channel_aliases') is not True or not lock.acquire(blocking=False): return
    try:
        after_collection_aliases()
    except (sqlite3.DatabaseError,OSError,StorageFailure) as exc:
        paused.set()
        message(f'Пополнение алиасов приостановлено: {exc}')
    finally:
        lock.release()


def after_collection_quality():
    cfg=settings()
    if not routing_enabled(cfg) or halted() or paused.is_set() or recovery.all(): return
    disk_guard(cfg)
    try:
        result=run_group_quality(channel_groups,cfg,cancelled=lambda:halted() or paused.is_set() or settings()!=cfg or bool(recovery.all()))
    except (sqlite3.DatabaseError,OSError,StorageFailure):
        raise
    except Exception as exc:
        log.exception('Оценка качества: %s',exc)
        return
    if result['promoted']:
        message('Качество EPG: новый основной источник для '+', '.join(result['promoted']))


def idle_quality():
    if not lock.acquire(blocking=False): return
    try:
        after_collection_quality()
    except (sqlite3.DatabaseError,OSError,StorageFailure) as exc:
        paused.set()
        message(f'Оценка качества приостановлена: {exc}')
    except Exception as exc:
        log.exception('Оценка качества: %s',exc)
    finally:
        lock.release()


def scheduler():
    next_idle_check=0
    while not stop.is_set():
        try:
            if not state['running'] and not paused.is_set():
                names=due_sources(settings(),REGISTRY,state['sources'],datetime.now().astimezone(),recovery.all())
                if names: launch(names)
                elif time.monotonic()>=next_idle_check:
                    next_idle_check=time.monotonic()+300
                    idle_auto_merge()
                    idle_quality()
                    idle_aliases()
        except Exception as exc:
            log.exception('Scheduler: %s',exc)
        stop.wait(10)
@asynccontextmanager
async def lifespan(app):
    stop.clear(); t=threading.Thread(target=scheduler,daemon=True); t.start()
    yield
    stop.set(); t.join(timeout=2)
    export_cache.close()
app=FastAPI(title='Modular EPG',version=VERSION,lifespan=lifespan)
app.mount('/static',StaticFiles(directory=Path(__file__).with_name('webui')/'static'),name='static')

def esc(s): return html.escape(str(s))
def enabled(): return {k for k,v in settings()['sources'].items() if k in REGISTRY and v.get('enabled')}
def export_base(request):
    return settings().get('export_base_url','') or str(request.base_url).rstrip('/')

def export_context():
    cfg=settings()
    active={k for k,v in cfg['sources'].items() if k in REGISTRY and v.get('enabled')}
    return cfg,active,current_selection(cfg,REGISTRY)

def prepare_export(request):
    cfg,active,selection=export_context()
    base=cfg.get('export_base_url','') or str(request.base_url).rstrip('/')
    days=cfg.get('archive_days',7)
    now=datetime.now(timezone.utc)
    sources=set(REGISTRY)
    output_size=picon_output.size()
    key=(base,output_size,tuple(sorted(sources)),tuple(sorted(active)),
         json.dumps(selection,sort_keys=True),days,archive_cutoff(days,now),routing_enabled(cfg),
         tuple(sorted((s, str(v.get('region','')),v['timezone'],v['interval_hours']) for s,v in cfg['sources'].items() if s in sources)))
    def build():
        router=GroupRouter(channel_groups,cfg,sources,now) if routing_enabled(cfg) else None
        raw=store.xml(sources,lambda cid: export_picon(base,cid,output_size),remote_channel_icons=False,
                         channel_filter=lambda cid,source: included(cid,source,active,selection),
                         archive_days=days,now=now,router=router,alias_export=AliasExport(channel_groups,sources))
        return raw,router.expires_at if router else None
    return key,build

def export_xml(request):
    return export_cache.get(lambda: prepare_export(request),compressed=False)

@app.get('/epg.xml')
def xml(request: Request):
    return Response(export_xml(request),media_type='application/xml',headers={'Cache-Control':'no-cache'})
@app.get('/epg.xml.gz')
def zipped(request: Request):
    return Response(export_cache.get(lambda: prepare_export(request),compressed=True),
                    media_type='application/gzip',headers={'Cache-Control':'no-cache'})
@app.get('/api/status')
def status(): return JSONResponse({**state,'paused':paused.is_set(),'stopping':cancel.is_set() and state['running'],'recovery':recovery.all()})
@app.get('/api/channels')
def channels():
    with store.db() as c: rows=c.execute('SELECT id,source,name,logo,name_verified FROM channels ORDER BY id').fetchall()
    allowed=enabled()
    size=picon_output.size()
    return [{'id':r[0],'source':r[1],'name':r[2],**channel_logo_view(r[0],r[3],size),
             'name_verified':bool(r[4])} for r in rows if r[1] in allowed]


def channel_logo_view(cid,remote,size):
    info=picons.describe(cid)
    if info['picon_revision']:
        info['picon_revision']+='-'+str(size[0])+'x'+str(size[1])
    remote='' if info['picon_kind']=='library' else image_url(remote)
    return {**info,'logo':info['picon'] or remote,'remote_logo':remote}


def channel_group_view(group,allowed):
    size=picon_output.size()
    return {**group,'members':[{**m,**channel_logo_view(m['id'],m['logo'],size),
            'enabled':m['source'] in allowed} for m in group['members']]}

@app.get('/api/channel-groups')
def get_channel_groups():
    allowed=enabled()
    with store.db() as db:
        db.execute('BEGIN')
        held=holds(db)
        return {'channels':[{**channel_group_view(g,allowed),'hold':held.get(g['id']),**group_quality_view(db,g)} for g in channel_groups._list(db)]}

duplicate_scan_lock=threading.Lock()

@app.get('/api/channel-groups/audit')
def get_group_audit():
    return group_audit_report(channel_groups,settings())

@app.post('/api/channel-groups/audit')
def check_group_audit():
    if not lock.acquire(blocking=False):
        raise HTTPException(409,'Дождитесь завершения сбора или другой операции')
    try:
        if not duplicate_scan_lock.acquire(blocking=False):
            raise HTTPException(409,'Поиск или контроль уже выполняется')
        try:
            cfg=settings()
            disk_guard(cfg)
            run_group_audit(channel_groups,cfg,force=True,cancelled=lambda:stop.is_set() or settings()!=cfg)
            return group_audit_report(channel_groups,settings())
        except StorageFailure as exc: raise HTTPException(503,str(exc))
        finally: duplicate_scan_lock.release()
    finally: lock.release()

@app.get('/api/channel-groups/duplicates')
def channel_duplicates(q: str=''):
    if len(q)>160: raise HTTPException(400,'Слишком длинный поиск')
    if not duplicate_scan_lock.acquire(blocking=False):
        raise HTTPException(409,'Поиск дубликатов уже выполняется')
    try:
        return duplicate_diagnostics(channel_groups,settings(),q)
    finally:
        duplicate_scan_lock.release()

@app.get('/api/channel-groups/merge-plan')
def channel_merge_plan():
    if not duplicate_scan_lock.acquire(blocking=False): raise HTTPException(409,'Поиск уже выполняется')
    try:
        cfg=settings()
        return {**preview_auto_merge(channel_groups,cfg),'periodic_enabled':cfg.get('auto_channel_merge') is True,
                'periodic_last':periodic_status(channel_groups),'periodic_attempt':state.get('auto_merge_attempt') or periodic_attempt(channel_groups),
                'statistics':merge_statistics(channel_groups,cfg,REGISTRY)}
    finally: duplicate_scan_lock.release()

@app.get('/api/channel-groups/quality-history')
def channel_quality_history(group_id: str|None=None,changes_only: bool=False,before: int|None=None,limit: int=50):
    try:
        return quality_history_report(channel_groups,group_id,changes_only=changes_only,before=before,limit=limit)
    except ValueError as exc:
        raise HTTPException(400,str(exc))


@app.get('/api/channel-groups/merge-history')
def channel_merge_history():
    return {'items':channel_groups.merge_history()}

@app.put('/api/channel-groups/exclusions')
async def channel_merge_exclusions(request: Request):
    data=await channel_group_body(request)
    try: return {'exclusions':await run_in_threadpool(channel_groups.exclude,data)}
    except (ValueError,TypeError) as exc: raise HTTPException(400,str(exc))

@app.post('/api/channel-groups/merge-batch')
async def channel_merge_batch(request: Request):
    data=await channel_group_body(request)
    if not duplicate_scan_lock.acquire(blocking=False): raise HTTPException(409,'Поиск уже выполняется')
    try:
        result=await run_in_threadpool(apply_auto_merge,channel_groups,settings(),data)
        return {'channels':[channel_group_view(g,enabled()) for g in result]}
    except ChannelGroupConflict as exc: raise HTTPException(409,str(exc))
    except (ValueError,TypeError) as exc: raise HTTPException(400,str(exc))
    finally: duplicate_scan_lock.release()

@app.post('/api/channel-groups/merge-history/{operation_id}/undo')
async def channel_merge_undo(operation_id: int):
    try:
        result=await run_in_threadpool(channel_groups.undo_merge,operation_id)
        return {'channels':[channel_group_view(g,enabled()) for g in result]}
    except ChannelGroupConflict as exc: raise HTTPException(409,str(exc))
    except KeyError: raise HTTPException(404,'Операция не найдена')
    except (ValueError,TypeError) as exc: raise HTTPException(400,str(exc))

@app.get('/api/channel-groups/lookup')
def channel_lookup(name: str='',tvg_id: str=''):
    try:
        return lookup_channel(channel_groups,name,tvg_id)
    except (ValueError,TypeError) as exc: raise HTTPException(400,str(exc))

# IPTV files are local data; never fetch URLs from uploaded playlists.
def playlist_json(data):
    return JSONResponse(data,headers={'Cache-Control':'no-store'})

@app.get('/api/epg/profiles')
def standalone_list():
    return playlist_json({'profiles':standalone_epg.list()})


@app.post('/api/epg/profiles')
async def standalone_create(request: Request):
    data=await channel_group_body(request)
    try:
        if not isinstance(data,dict) or set(data)!={'name'}: raise ValueError('Укажите название')
        disk_guard(settings())
        return playlist_json(await run_in_threadpool(standalone_epg.create,data['name']))
    except ChannelGroupConflict as exc: raise HTTPException(409,str(exc))
    except (ValueError,TypeError) as exc: raise HTTPException(400,str(exc))
    except StorageFailure as exc: raise HTTPException(503,str(exc))


@app.get('/api/epg/profiles/{profile_id}')
def standalone_report(profile_id: str,request: Request):
    try:
        result=standalone_epg.report(profile_id,settings(),tuple(REGISTRY))
        base=export_base(request)+'/epg/profiles/'+quote(result['slug'],safe='')+'.xml'
        return playlist_json({**result,'xml_url':base,'gzip_url':base+'.gz'})
    except KeyError: raise HTTPException(404,'Профиль не найден')


@app.post('/api/epg/profiles/{profile_id}/import-preview')
async def standalone_import_preview(profile_id: str,request: Request,revision: int):
    payload=bytearray()
    async for chunk in request.stream():
        if len(payload)+len(chunk)>MAX_PLAYLIST_BYTES: raise HTTPException(413,'Файл больше 4 МиБ')
        payload.extend(chunk)
    try:
        return playlist_json(await run_in_threadpool(preview_profile_import,standalone_epg,profile_id,bytes(payload),revision))
    except KeyError: raise HTTPException(404,'Профиль не найден')
    except ChannelGroupConflict as exc: raise HTTPException(409,str(exc))
    except (ValueError,TypeError) as exc: raise HTTPException(400,str(exc))


@app.put('/api/epg/profiles/{profile_id}')
async def standalone_update(profile_id: str,request: Request):
    # Bounded streaming body for up to 2000 output IDs.
    payload=bytearray()
    async for chunk in request.stream():
        if len(payload)+len(chunk)>2*1024*1024: raise HTTPException(413,'Слишком большой профиль')
        payload.extend(chunk)
    try:
        data=json.loads(payload)
        disk_guard(settings())
        return playlist_json(await run_in_threadpool(standalone_epg.update,profile_id,data,settings()))
    except KeyError: raise HTTPException(404,'Профиль не найден')
    except ChannelGroupConflict as exc: raise HTTPException(409,str(exc))
    except (ValueError,TypeError) as exc: raise HTTPException(400,str(exc))
    except StorageFailure as exc: raise HTTPException(503,str(exc))


@app.delete('/api/epg/profiles/{profile_id}')
def standalone_delete(profile_id: str,revision: int):
    try:
        disk_guard(settings())
        return playlist_json(standalone_epg.delete(profile_id,revision))
    except KeyError: raise HTTPException(404,'Профиль не найден')
    except ChannelGroupConflict as exc: raise HTTPException(409,str(exc))
    except StorageFailure as exc: raise HTTPException(503,str(exc))


def prepare_standalone_epg(request,pid):
    cfg=settings();now=datetime.now(timezone.utc);base=cfg.get('export_base_url','') or str(request.base_url).rstrip('/')
    output_size=picon_output.size()
    context=('standalone',pid,base,output_size,archive_cutoff(0,now),json.dumps(cfg,sort_keys=True),tuple(sorted(REGISTRY)))
    return context,lambda:standalone_epg.xml(pid,cfg,tuple(REGISTRY),now,lambda cid:export_picon(base,cid,output_size))


def prepare_named_profile(request,ref):
    # Both profile types share the readable namespace. Canonical cache keys
    # are still the internal UUID + type, including for the legacy endpoints.
    with store.db() as db:
        db.execute('BEGIN')
        try: pid=standalone_epg._resolve(db,ref)
        except KeyError:
            pid=playlists.resolve_path(db,ref)
            kind='iptv'
        else: kind='standalone'
    return prepare_iptv_epg(request,pid) if kind=='iptv' else prepare_standalone_epg(request,pid)


@app.get('/epg/profiles/{profile_id}.xml')
@app.get('/epg/profiles/{profile_id}.xml.gz')
def standalone_xml(profile_id: str,request: Request):
    compressed=request.url.path.endswith('.gz')
    try:
        data=export_cache.get(lambda:prepare_named_profile(request,profile_id),compressed=compressed)
        return Response(data,media_type='application/gzip' if compressed else 'application/xml',
                        headers={'Cache-Control':'no-cache'})
    except KeyError: raise HTTPException(404,'Профиль не найден')


@app.get('/api/iptv/playlists')
def iptv_list():
    return playlist_json({'playlists':playlists.list()})

@app.post('/api/iptv/import-preview')
@app.post('/api/iptv/import')
async def iptv_import(request: Request,name: str='',token: str=''):
    payload=bytearray()
    async for chunk in request.stream():
        if len(payload)+len(chunk)>MAX_PLAYLIST_BYTES: raise HTTPException(413,'Файл больше 4 МиБ')
        payload.extend(chunk)
    try:
        if request.url.path.endswith('/import-preview'):
            return playlist_json(await run_in_threadpool(parse_playlist,bytes(payload)))
        if not re.fullmatch(r'[0-9a-f]{64}',token): raise ValueError('Требуется предварительная проверка')
        disk_guard(settings())
        return playlist_json(await run_in_threadpool(playlists.save,name,bytes(payload),token))
    except ChannelGroupConflict as exc: raise HTTPException(409,str(exc))
    except (ValueError,TypeError) as exc: raise HTTPException(400,str(exc))
    except StorageFailure as exc: raise HTTPException(503,str(exc))

@app.get('/api/iptv/playlists/{playlist_id}')
def iptv_detail(playlist_id: str):
    try: return playlist_json(playlists.detail(playlist_id))
    except KeyError: raise HTTPException(404,'Плейлист не найден')

@app.get('/api/iptv/playlists/{playlist_id}/matches')
def iptv_matches(playlist_id: str):
    try: return playlist_json(playlist_matches.report(playlist_id))
    except KeyError: raise HTTPException(404,'Плейлист не найден')

@app.post('/api/iptv/playlists/{playlist_id}/matches/automatic')
def iptv_match_automatic(playlist_id: str):
    try:
        disk_guard(settings())
        return playlist_json(playlist_matches.automatic(playlist_id))
    except KeyError: raise HTTPException(404,'Плейлист не найден')
    except ChannelGroupConflict as exc: raise HTTPException(409,str(exc))
    except StorageFailure as exc: raise HTTPException(503,str(exc))

@app.put('/api/iptv/playlists/{playlist_id}/matches')
async def iptv_match_edit(playlist_id: str,request: Request):
    data=await channel_group_body(request)
    try:
        disk_guard(settings())
        return playlist_json(await run_in_threadpool(playlist_matches.edit,playlist_id,data))
    except KeyError: raise HTTPException(404,'Плейлист не найден')
    except ChannelGroupConflict as exc: raise HTTPException(409,str(exc))
    except (ValueError,TypeError) as exc: raise HTTPException(400,str(exc))
    except StorageFailure as exc: raise HTTPException(503,str(exc))

@app.post('/api/iptv/playlists/{playlist_id}/matches/confirm-names')
def iptv_confirm_names(playlist_id: str):
    try:
        disk_guard(settings())
        return playlist_json(playlist_matches.automatic(playlist_id,include_names=True))
    except KeyError: raise HTTPException(404,'Плейлист не найден')
    except StorageFailure as exc: raise HTTPException(503,str(exc))

@app.get('/api/iptv/playlists/{playlist_id}/epg')
def iptv_epg_report(playlist_id: str,request: Request):
    try:
        result=playlist_epg.report(playlist_id,settings(),tuple(REGISTRY))
        slug=playlists.slug(playlist_id)
        base=export_base(request)+'/epg/profiles/'+quote(slug,safe='')+'.xml'
        return playlist_json({**result,'slug':slug,'xml_url':base,'gzip_url':base+'.gz'})
    except KeyError: raise HTTPException(404,'Плейлист не найден')

@app.put('/api/iptv/playlists/{playlist_id}/epg')
async def iptv_epg_options(playlist_id: str,request: Request):
    data=await channel_group_body(request)
    try:
        disk_guard(settings())
        return playlist_json(await run_in_threadpool(playlist_epg.update,playlist_id,data,settings()))
    except KeyError: raise HTTPException(404,'Плейлист не найден')
    except ChannelGroupConflict as exc: raise HTTPException(409,str(exc))
    except (ValueError,TypeError) as exc: raise HTTPException(400,str(exc))
    except StorageFailure as exc: raise HTTPException(503,str(exc))

def prepare_iptv_epg(request,pid):
    cfg=settings();now=datetime.now(timezone.utc);base=cfg.get('export_base_url','') or str(request.base_url).rstrip('/')
    # The database revision covers both assignments and per-playlist options.
    output_size=picon_output.size()
    context=('iptv',pid,base,output_size,archive_cutoff(0,now),json.dumps(cfg,sort_keys=True),tuple(sorted(REGISTRY)))
    return context,lambda:playlist_epg.xml(pid,cfg,tuple(REGISTRY),now,lambda cid:export_picon(base,cid,output_size))

@app.get('/epg/iptv/{playlist_id}.xml')
@app.get('/epg/iptv/{playlist_id}.xml.gz')
def iptv_epg_xml(playlist_id: str,request: Request):
    compressed=request.url.path.endswith('.gz')
    try:
        data=export_cache.get(lambda:prepare_iptv_epg(request,playlist_id),compressed=compressed)
        return Response(data,media_type='application/gzip' if compressed else 'application/xml',
                        headers={'Cache-Control':'no-cache'})
    except KeyError: raise HTTPException(404,'Плейлист не найден')

@app.get('/api/iptv/playlists/{playlist_id}/original')
def iptv_original(playlist_id: str):
    try:
        return Response(playlists.original(playlist_id),media_type='application/octet-stream',
            headers={'Cache-Control':'no-store','Content-Disposition':'attachment; filename="playlist.m3u8"',
                     'X-Content-Type-Options':'nosniff'})
    except KeyError: raise HTTPException(404,'Плейлист не найден')

@app.delete('/api/iptv/playlists/{playlist_id}')
def iptv_delete(playlist_id: str):
    try:
        disk_guard(settings())
        return playlist_json(playlists.delete(playlist_id))
    except KeyError: raise HTTPException(404,'Плейлист не найден')
    except StorageFailure as exc: raise HTTPException(503,str(exc))

@app.get('/api/channel-groups/aliases/export')
def channel_alias_export(fmt: str='json'):
    try:
        data=export_aliases(channel_groups,fmt)
        return Response(data,media_type='application/json' if fmt=='json' else 'text/csv',
                        headers={'Content-Disposition':f'attachment; filename="epg-aliases.{fmt}"'})
    except ValueError as exc: raise HTTPException(400,str(exc))

@app.post('/api/channel-groups/aliases/import-preview')
@app.post('/api/channel-groups/aliases/import-apply')
async def channel_alias_import(request: Request,fmt: str='json',token: str=''):
    payload=bytearray()
    async for chunk in request.stream():
        if len(payload)+len(chunk)>MAX_ALIAS_BYTES: raise HTTPException(413,'Файл больше 4 МиБ')
        payload.extend(chunk)
    try:
        preview=request.url.path.endswith('/import-preview')
        if not preview:
            if not re.fullmatch(r'[0-9a-f]{64}',token): raise ValueError('Требуется предварительная проверка')
            disk_guard(settings())
        return await run_in_threadpool(transfer_aliases,channel_groups,bytes(payload),fmt,tuple(REGISTRY),
                                       token=None if preview else token)
    except ChannelGroupConflict as exc: raise HTTPException(409,str(exc))
    except (ValueError,TypeError,csv.Error,RecursionError) as exc: raise HTTPException(400,str(exc))
    except StorageFailure as exc: raise HTTPException(503,str(exc))

@app.get('/api/channel-groups/aliases')
def channel_alias_library():
    return alias_report(channel_groups)

@app.post('/api/channel-groups/aliases/apply')
async def channel_alias_apply(request: Request):
    data=await channel_group_body(request)
    try:
        disk_guard(settings())
        return await run_in_threadpool(apply_alias_suggestions,channel_groups,data)
    except ChannelGroupConflict as exc: raise HTTPException(409,str(exc))
    except (ValueError,TypeError) as exc: raise HTTPException(400,str(exc))
    except StorageFailure as exc: raise HTTPException(503,str(exc))

@app.post('/api/channel-groups/aliases/edit-preview')
@app.post('/api/channel-groups/aliases/edit-batch')
async def channel_alias_edit_batch(request: Request):
    data=await channel_group_body(request)
    try:
        preview=request.url.path.endswith('/edit-preview')
        if not preview: disk_guard(settings())
        return await run_in_threadpool(edit_alias_batch,channel_groups,data,tuple(REGISTRY),preview=preview)
    except ChannelGroupConflict as exc: raise HTTPException(409,str(exc))
    except (ValueError,TypeError) as exc: raise HTTPException(400,str(exc))
    except StorageFailure as exc: raise HTTPException(503,str(exc))

@app.post('/api/channel-groups/aliases/reject')
async def channel_alias_reject(request: Request):
    data=await channel_group_body(request)
    try:
        disk_guard(settings())
        return await run_in_threadpool(reject_alias,channel_groups,data)
    except ChannelGroupConflict as exc: raise HTTPException(409,str(exc))
    except (ValueError,TypeError) as exc: raise HTTPException(400,str(exc))
    except StorageFailure as exc: raise HTTPException(503,str(exc))

@app.put('/api/channel-groups/{group_id}')
async def edit_channel_group(group_id: str,request: Request):
    body=await request.body()
    if len(body)>65536: raise HTTPException(400,'Слишком большой запрос')
    try:
        data=json.loads(body)
        group=await run_in_threadpool(channel_groups.update,group_id,data,tuple(REGISTRY))
        return channel_group_view(group,enabled())
    except ChannelGroupConflict as exc: raise HTTPException(409,str(exc))
    except KeyError: raise HTTPException(404,'Канал не найден')
    except (ValueError,TypeError) as exc: raise HTTPException(400,str(exc))

async def channel_group_body(request):
    body=await request.body()
    if len(body)>65536: raise HTTPException(400,'Слишком большой запрос')
    try: return json.loads(body)
    except (ValueError,TypeError) as exc: raise HTTPException(400,'Некорректный JSON') from exc

@app.post('/api/channel-groups/schedule-quality')
async def channel_schedule_quality(request: Request):
    data=await channel_group_body(request)
    try:
        return await run_in_threadpool(recommend_schedule_quality,channel_groups,data,settings())
    except ChannelGroupConflict as exc: raise HTTPException(409,str(exc))
    except (ValueError,TypeError) as exc: raise HTTPException(400,str(exc))

@app.post('/api/channel-groups/merge')
async def merge_channel_groups(request: Request):
    data=await channel_group_body(request)
    try:
        group=await run_in_threadpool(channel_groups.merge,data)
        return channel_group_view(group,enabled())
    except ChannelGroupConflict as exc: raise HTTPException(409,str(exc))
    except (ValueError,TypeError) as exc: raise HTTPException(400,str(exc))

@app.post('/api/channel-groups/{group_id}/split')
async def split_channel_group(group_id: str,request: Request):
    data=await channel_group_body(request)
    try:
        groups=await run_in_threadpool(channel_groups.split,group_id,data)
        allowed=enabled()
        return {'channels':[channel_group_view(g,allowed) for g in groups]}
    except ChannelGroupConflict as exc: raise HTTPException(409,str(exc))
    except KeyError: raise HTTPException(404,'Канал не найден')
    except (ValueError,TypeError) as exc: raise HTTPException(400,str(exc))

def export_picon(base,cid,output_size):
    path,kind=picons.get(cid)
    if not path: return ''
    try: revision=path.stat().st_mtime_ns
    except FileNotFoundError: return ''
    token=path.stem if kind=='library' else str(revision)
    return base.rstrip('/')+'/picons/'+cid+'.png?v='+token+'-'+str(output_size[0])+'x'+str(output_size[1])

def validate_export_base(value):
    if not isinstance(value,str): raise ValueError('URL required')
    value=value.strip().rstrip('/')
    if not value: return ''
    if len(value)>1024 or any(ord(c)<33 or c in '\\<>"' for c in value):
        raise ValueError('Invalid URL')
    parts=urlsplit(value)
    if (parts.scheme not in ('http','https') or not parts.hostname or parts.username is not None
            or parts.password is not None or parts.query or parts.fragment or '?' in value or '#' in value
            or parts.port==0):
        raise ValueError('Enter an HTTP(S) base URL without credentials, query or fragment')
    return value

@app.get('/api/export')
def export_info(request: Request):
    cfg,active,selection=export_context()
    configured=cfg.get('export_base_url','')
    base=configured or str(request.base_url).rstrip('/')
    with store.db() as db:
        rows=[cid for cid,source in db.execute('SELECT id,source FROM channels')
              if source in REGISTRY and included(cid,source,active,selection)]
    local=sum(bool(picons.get(cid)[0]) for cid in rows)
    return {'base_url':configured,'effective_base_url':base,
            'xml_url':base+'/epg.xml','gzip_url':base+'/epg.xml.gz',
            'channels':len(rows),'local_icons':local,'missing_icons':len(rows)-local}

@app.get('/api/export/selection')
def export_selection():
    cfg,active,selection=export_context()
    sources={name:{'id':name,'title':meta['title'],'collection_enabled':name in active,
                   'total':0,'included':0} for name,(_,meta) in REGISTRY.items()}
    with store.db() as db:
        rows=db.execute('SELECT id,source,name,name_verified FROM channels ORDER BY name COLLATE NOCASE,id').fetchall()
    result=[]
    size=picon_output.size()
    for cid,source,name,verified in rows:
        if source not in sources: continue
        selected=included(cid,source,active,selection)
        sources[source]['total']+=1
        sources[source]['included']+=int(selected)
        result.append({'id':cid,'source':source,'name':name,'name_verified':bool(verified),
                       'included':selected,**channel_logo_view(cid,'',size)})
    return {'selection':selection,'sources':list(sources.values()),'channels':result,
            'total':len(result),'included':sum(r['included'] for r in result)}

@app.put('/api/export/selection')
async def configure_export_selection(request: Request):
    if request.headers.get('content-type','').split(';')[0]!='application/json':
        raise HTTPException(415,'JSON required')
    raw=bytearray()
    async for chunk in request.stream():
        if len(raw)+len(chunk)>1024*1024: raise HTTPException(413,'Selection too large')
        raw.extend(chunk)
    try:
        data=json.loads(raw)
        if not isinstance(data,dict) or set(data)!={'selection'}: raise ValueError('Invalid selection request')
        selection=validate_selection(data['selection'],REGISTRY)
    except (ValueError,TypeError) as exc: raise HTTPException(400,str(exc))
    with config_lock:
        cfg=json.loads(CONFIG.read_text()); cfg['export_selection']=selection
        tmp=CONFIG.with_suffix('.tmp')
        tmp.write_text(json.dumps(cfg,ensure_ascii=False,indent=2)); tmp.replace(CONFIG)
    return export_selection()

@app.put('/api/export')
async def configure_export(request: Request):
    data=await picon_json(request)
    try: base=validate_export_base(data.get('base_url'))
    except ValueError as exc: raise HTTPException(400,str(exc))
    with config_lock:
        cfg=json.loads(CONFIG.read_text()); cfg['export_base_url']=base
        tmp=CONFIG.with_suffix('.tmp')
        tmp.write_text(json.dumps(cfg,ensure_ascii=False,indent=2)); tmp.replace(CONFIG)
    return export_info(request)

def known_channel(cid):
    if not ID.fullmatch(cid) or cid.split('.')[0] not in REGISTRY: raise HTTPException(404,'Unknown channel')
    with store.db() as c:
        row=c.execute('SELECT id FROM channels WHERE id=?',(cid,)).fetchone()
    if not row: raise HTTPException(404,'Unknown channel')

@app.get('/picons/{cid}.png')
def picon_file(cid: str):
    known_channel(cid)
    path,_=picons.get(cid)
    if not path: raise HTTPException(404,'No local picon')
    try: raw=picon_output.render(path)
    except FileNotFoundError: raise HTTPException(404,'No local picon')
    except (ValueError,OSError) as exc: raise HTTPException(422,'Invalid local picon') from exc
    return Response(raw,media_type='image/png',headers={'Cache-Control':'no-cache','X-Content-Type-Options':'nosniff'})

@app.get('/api/picon-library')
def get_picon_library(q: str='',status: str='all',page: int=1,limit: int=50):
    try: return picon_library.report(q,status,page,limit)
    except ValueError as exc: raise HTTPException(400,str(exc))


@app.get('/api/picon-library/health')
def picon_library_health():
    return audit_picon_health(picons,channel_groups,enabled())


@app.post('/api/picon-library/restore-assigned')
async def restore_assigned_picons(request: Request):
    if request.headers.get('x-epg-upload')!='1': raise HTTPException(400,'Upload header required')
    if not lock.acquire(blocking=False): raise HTTPException(409,'Дождитесь окончания сбора или обработки')
    try:
        disk_guard(settings())
        return await run_in_threadpool(restore_picon_health,picons,picon_library,channel_groups,enabled())
    except (OSError,StorageFailure) as exc: raise HTTPException(507,'Ошибка восстановления пиконов') from exc
    finally: lock.release()


@app.post('/api/picon-library/optimize')
async def optimize_picon_library(request: Request):
    if request.headers.get('x-epg-upload')!='1': raise HTTPException(400,'Upload header required')
    if not lock.acquire(blocking=False): raise HTTPException(409,'Дождитесь окончания сбора или обработки')
    try:
        return await run_in_threadpool(optimize_picon_storage,picons,picon_library)
    except OSError as exc: raise HTTPException(507,'Ошибка оптимизации хранилища') from exc
    finally: lock.release()


@app.post('/api/picon-library/import')
async def import_picon_library(request: Request,filename: str):
    if request.headers.get('x-epg-upload')!='1': raise HTTPException(400,'Upload header required')
    if request.headers.get('content-type','').split(';')[0] not in ('image/png','application/zip','application/x-zip-compressed','application/octet-stream'):
        raise HTTPException(415,'PNG or ZIP required')
    if len(filename)>240: raise HTTPException(400,'Invalid filename')
    raw=bytearray()
    async for chunk in request.stream():
        if len(raw)+len(chunk)>MAX_PICON_IMPORT: raise HTTPException(413,'Maximum 64 MiB')
        raw.extend(chunk)
    if not lock.acquire(blocking=False): raise HTTPException(409,'Дождитесь окончания сбора или обработки')
    try:
        disk_guard(settings())
        return await run_in_threadpool(import_images,picon_library,filename,bytes(raw))
    except ValueError as exc: raise HTTPException(400,str(exc))
    except (OSError,StorageFailure) as exc: raise HTTPException(507,'Ошибка записи; ранее сохранённые PNG остаются в библиотеке') from exc
    finally: lock.release()


@app.get('/api/picon-library/images/{digest}.png')
def picon_library_image(digest: str,width: int|None=None,height: int|None=None):
    try:
        if width is None and height is None: raw=picon_library.image(digest)
        elif width is not None and height is not None: raw=picon_library.resized(digest,width,height)
        else: raise ValueError('Both dimensions required')
    except KeyError: raise HTTPException(404,'Пикон не найден')
    except ValueError as exc: raise HTTPException(400,str(exc))
    return Response(raw,media_type='image/png',headers={'Cache-Control':
                    'public, max-age=31536000, immutable' if width is None else 'no-store',
                    'X-Content-Type-Options':'nosniff'})


@app.get('/api/picon-library/provider/{cid}.png')
def picon_provider_preview(cid: str):
    known_channel(cid)
    # Never resolve through get(): a manual/library icon is not a
    # provider preview. Only read an existing local auto file.
    try: raw=picon_output.render(picons.path(cid,'auto'))
    except FileNotFoundError: raise HTTPException(404,'Провайдерский пикон отсутствует')
    except (ValueError,OSError) as exc: raise HTTPException(422,'Invalid local picon') from exc
    return Response(raw,media_type='image/png',headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff'})


@app.get('/api/picon-library/matches')
def get_picon_matches(q: str='',status: str='all',page: int=1,limit: int=25):
    try: return picon_match_report(picon_library,channel_groups,q,status,page,limit,picons=picons)
    except ValueError as exc: raise HTTPException(400,str(exc))


@app.get('/api/picon-library/bulk-preview')
def get_picon_bulk_preview(q: str='',status: str='all'):
    try: return picon_bulk_preview(picon_library,channel_groups,picons,q,status)
    except ValueError as exc: raise HTTPException(400,str(exc))


@app.post('/api/picon-library/assignments/batch')
async def batch_assign_picons(request: Request):
    data=await picon_json(request,max_bytes=512*1024)
    if not lock.acquire(blocking=False): raise HTTPException(409,'Дождитесь окончания сбора или обработки')
    try:
        disk_guard(settings())
        return await run_in_threadpool(batch_picon_assignment,picons,picon_library,channel_groups,data)
    except ValueError as exc: raise HTTPException(400,str(exc))
    except (OSError,StorageFailure) as exc: raise HTTPException(507,str(exc))
    finally: lock.release()


@app.put('/api/picon-library/assignments/{gid}')
async def assign_picon(gid: str,request: Request):
    data=await picon_json(request)
    if not lock.acquire(blocking=False): raise HTTPException(409,'Дождитесь окончания сбора или обработки')
    try:
        disk_guard(settings())
        return await run_in_threadpool(change_picon_assignment,picons,picon_library,channel_groups,gid,data)
    except AssignmentConflict as exc: raise HTTPException(409,str(exc))
    except KeyError: raise HTTPException(404,'Канал или изображение не найдены')
    except ValueError as exc: raise HTTPException(400,str(exc))
    except (OSError,StorageFailure) as exc: raise HTTPException(507,str(exc))
    finally: lock.release()


@app.get('/api/picons')
def picon_list():
    cfgs=settings()['sources']
    cfg=cfgs.get('yandex',{})
    attempts={}
    readiness={}
    for name in ('yandex','tricolor'):
        sc=cfgs.get(name,{})
        if not sc: continue
        attempts.update({cid:a for cid,a in picons.attempts(collection_scope(sc)).items() if cid.startswith(name+'.')})
        ready=bool(sc.get('enabled'))
        readiness[name]={'source_ready':ready,'download_ready':ready,'auto_picons':sc.get('auto_picons') is True}
    rows=channels()
    meta=picons.metadata(); current_profile=picons.profile(); backgrounds=picons.backgrounds()
    for row in rows:
        kind=row['picon_kind']
        processing=meta.get((row['id'],kind),{})
        row.update(kind=kind,processing=processing,background_override=backgrounds.get(row['id']),standard=bool(row['picon'] and (kind=='library' or picon_is_current(processing,current_profile))),**attempts.get(row['id'],{}))
    return {'channels':rows,'total':len(rows),'local':sum(bool(r['picon']) for r in rows),
            'coverage':{'assigned':sum(r['kind']=='library' for r in rows),
                        'assigned_missing':sum(r['kind']=='library' and not r['picon'] for r in rows),
                        'manual':sum(r['kind']=='manual' and bool(r['picon']) for r in rows),
                        'provider':sum(r['kind']=='auto' and bool(r['picon']) for r in rows),
                        'unassigned_missing':sum(r['kind']!='library' and not r['picon'] for r in rows)},
            'verified_names':sum(r['name_verified'] for r in rows),'profile':current_profile,
            'standard':sum(r['standard'] for r in rows),'output':picon_output.report(),'background':picons.background(),
            'custom_background':(picons.root/'custom-background.bin').is_file(),
            'source_ready':bool(cfg.get('enabled')),
            'download_ready':bool(cfg.get('enabled')),
            'auto_picons':cfg.get('auto_picons') is True,
            'download_sources':readiness,'job':picon_state.copy()}

@app.put('/api/picons/{cid}')
async def upload_picon(cid: str,request: Request):
    known_channel(cid)
    if request.headers.get('x-epg-upload')!='1': raise HTTPException(400,'Upload header required')
    if request.headers.get('content-type','').split(';')[0] not in ('image/png','image/jpeg','image/webp','application/octet-stream'):
        raise HTTPException(415,'PNG, JPEG or WebP required')
    data=bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data)>MAX_BYTES: raise HTTPException(413,'Maximum 2 MiB')
    if not lock.acquire(blocking=False): raise HTTPException(409,'Дождитесь окончания сбора или обработки')
    try:
        disk_guard(settings()); await run_in_threadpool(picons.save,cid,bytes(data))
    except ValueError as exc: raise HTTPException(400,str(exc))
    except (OSError,StorageFailure) as exc: raise HTTPException(507,str(exc))
    finally: lock.release()
    return {'picon':picons.url(cid)}

@app.delete('/api/picons/{cid}')
def delete_picon(cid: str,request: Request):
    known_channel(cid)
    if request.headers.get('x-epg-upload')!='1': raise HTTPException(400,'Upload header required')
    if not lock.acquire(blocking=False): raise HTTPException(409,'Дождитесь окончания сбора или обработки')
    try:
        if picons.get(cid)[1]=='library': raise HTTPException(409,'Снимите назначение в разделе подбора пиконов')
        picons.remove(cid)
    finally: lock.release()
    return {'removed':True}

async def picon_json(request,max_bytes=65536):
    if request.headers.get('content-type','').split(';')[0]!='application/json':
        raise HTTPException(415,'JSON required')
    raw=bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw)>max_bytes: raise HTTPException(413,'Request too large')
    try:
        value=json.loads(raw)
        if not isinstance(value,dict): raise ValueError()
        return value
    except (ValueError,TypeError): raise HTTPException(400,'Invalid JSON')

@app.get('/api/picon-output')
def get_picon_output(): return picon_output.report()


@app.put('/api/picon-output')
async def set_picon_output(request: Request):
    data=await picon_json(request)
    if not lock.acquire(blocking=False): raise HTTPException(409,'Дождитесь окончания сбора или обработки')
    try:
        disk_guard(settings())
        return await run_in_threadpool(picon_output.set,data)
    except ValueError as exc: raise HTTPException(400,str(exc))
    except (OSError,StorageFailure) as exc: raise HTTPException(507,str(exc))
    finally: lock.release()


@app.get('/api/picon-profile')
def get_picon_profile(): return picons.profile()

@app.put('/api/picon-profile')
async def set_picon_profile(request: Request):
    data=await picon_json(request)
    if not lock.acquire(blocking=False): raise HTTPException(409,'Дождитесь окончания сбора или обработки')
    try:
        disk_guard(settings())
        return picons.set_profile(data)
    except ValueError as exc: raise HTTPException(400,str(exc))
    except (OSError,StorageFailure) as exc: raise HTTPException(507,str(exc))
    finally: lock.release()

@app.get('/api/picons/{cid}/original')
def original_preview(cid: str):
    known_channel(cid)
    try: data=picons.preview(cid,original=True)
    except ValueError as exc: raise HTTPException(404,str(exc))
    return Response(data,media_type='image/png',headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff'})

@app.post('/api/picons/{cid}/preview')
async def preview_picon(cid: str,request: Request):
    known_channel(cid)
    data=await picon_json(request)
    try:
        background=data.pop('background',None)
        result=await run_in_threadpool(picons.preview,cid,validate_picon_profile(data),background=background)
    except ValueError as exc: raise HTTPException(400,str(exc))
    return Response(result,media_type='image/png',headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff'})

def process_local_picons(tasks,p,restore,restyle=False):
    try:
        cfg=settings()
        for cid,kind in tasks:
            if halted(): break
            disk_guard(cfg)
            picon_state['message']=cid+' ('+kind+')'
            try:
                if restyle: picons.restyle(cid,kind)
                else: picons.reprocess(cid,kind,p,restore=restore)
                picon_state['saved']+=1
            except ValueError as exc:
                picon_state['errors']+=1
                log.info('Picon processing %s: %s',cid,exc)
            picon_state['done']+=1
        picon_state['message']='Остановлено' if halted() else 'Локальная обработка завершена'
    except Exception as exc:
        picon_state['errors']+=1; picon_state['message']=str(exc)
        log.info('Picon processing: %s',exc)
        if isinstance(exc,(sqlite3.DatabaseError,OSError,StorageFailure)): paused.set()
    finally:
        picon_state['running']=False
        lock.release()

@app.post('/api/picons/process')
async def process_picons(request: Request):
    data=await picon_json(request)
    mode=data.get('mode','all')
    ids=data.get('ids',[])
    if mode not in ('all','outdated','selected','restore','background','background_selected') or not isinstance(ids,list) or len(ids)>2000 or any(not isinstance(x,str) or not ID.fullmatch(x) for x in ids):
        raise HTTPException(400,'Invalid processing selection')
    if mode in ('selected','restore','background_selected') and not ids: raise HTTPException(400,'Select channels')
    if not lock.acquire(blocking=False): raise HTTPException(409,'Дождитесь окончания сбора или обработки')
    try:
        p=picons.profile()
        meta=picons.metadata()
        with store.db() as db:
            known={cid for cid,source in db.execute('SELECT id,source FROM channels') if source in REGISTRY}
        if any(cid not in known for cid in ids): raise HTTPException(404,'Unknown channel')
        tasks=[]
        for cid in sorted(known if mode in ('all','outdated','background') else set(ids)):
            if picons.get(cid)[1]=='library': continue
            for kind in ('manual','auto'):
                if not ID.fullmatch(cid) or not picons.path(cid,kind).is_file(): continue
                if mode=='restore' and picons.get(cid)[1]!=kind: continue
                if mode=='outdated' and picon_is_current(meta.get((cid,kind),{}),p): continue
                tasks.append((cid,kind))
        cancel.clear()
        picon_state.update(running=True,selected=len(tasks),done=0,saved=0,missing=0,errors=0,
                           recognized=0,names_updated=0,names_only=False,processing=True,message='Локальная обработка')
        threading.Thread(target=process_local_picons,args=(tasks,p,mode=='restore',mode in ('background','background_selected')),daemon=True).start()
    except Exception:
        picon_state['running']=False; lock.release(); raise
    return {'started':True,'selected':len(tasks)}

@app.put('/api/picon-background')
async def set_background(request: Request):
    data=await picon_json(request)
    cid=data.get('channel','')
    if not isinstance(cid,str): raise HTTPException(400,'Invalid channel')
    if cid: known_channel(cid)
    if not lock.acquire(blocking=False): raise HTTPException(409,'Дождитесь окончания сбора или обработки')
    try:
        disk_guard(settings())
        return picons.set_background(cid,data.get('style'))
    except ValueError as exc: raise HTTPException(400,str(exc))
    finally: lock.release()

@app.put('/api/picon-background/custom')
async def upload_background(request: Request):
    if request.headers.get('x-epg-upload')!='1': raise HTTPException(400,'Upload header required')
    data=bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data)>MAX_BYTES: raise HTTPException(413,'Maximum 2 MiB')
    if not lock.acquire(blocking=False): raise HTTPException(409,'Дождитесь окончания сбора или обработки')
    try:
        disk_guard(settings())
        await run_in_threadpool(picons.upload_background,bytes(data))
    except ValueError as exc: raise HTTPException(400,str(exc))
    finally: lock.release()
    return {'saved':True}

def collect_tricolor_picons(cfg,interval,limit,source_name='tricolor'):
    source=cdn=None
    try:
        c=settings(); disk_guard(c)
        picons.cleanup_assigned()
        source=REGISTRY[source_name][0].Source(cfg)
        scope=collection_scope(cfg)
        with store.db() as db:
            known={cid:(name,logo) for cid,name,logo in db.execute("SELECT id,name,logo FROM channels WHERE source=?",(source_name,))}
        selected=picons.select(known,scope,interval,limit)
        picon_state['selected']=len(selected)
        from sources.tricolor import AGENT as TRICOLOR_AGENT
        cdn=CDN(TRICOLOR_AGENT,lambda:picon_wait(source),hosts={'www.tricolor.ru'},require_robots=True)
        for cid in selected:
            if halted(): break
            if picons.covered(cid): continue
            disk_guard(c)
            label,logo=known[cid]
            picon_state['message']=label+' ('+cid+')'
            try:
                if not logo:
                    picons.record(cid,scope,'Логотип не распознан')
                    picon_state['missing']+=1
                else:
                    picon_state['recognized']+=1
                    data=cdn.fetch(logo)
                    disk_guard(c)
                    picons.save(cid,data,'auto')
                    picons.record(cid,scope,'Сохранён')
                    picon_state['saved']+=1
                    log.info('Picons/Tricolor: %s: saved',cid)
            except ValueError as exc:
                picons.record(cid,scope,str(exc))
                picon_state['errors']+=1
                log.info('Picons/Tricolor: %s: %s',cid,exc)
            except StopSource as exc:
                if not halted(): picons.record(cid,scope,str(exc))
                raise
            picon_state['done']+=1
        picon_state['message']='Остановлено' if halted() else 'Завершено'
    except Exception as exc:
        picon_state['errors']+=1; picon_state['message']=str(exc)
        log.info('Picons/Tricolor: %s',exc)
        if isinstance(exc,(sqlite3.DatabaseError,OSError,StorageFailure,StopSource)): paused.set()
    finally:
        try:
            if cdn: cdn.close()
            if source: source.close()
        finally:
            picon_state['running']=False
            lock.release()

def collect_picons(cfg,interval,limit,names_only=False):
    source=cdn=None
    try:
        c=settings(); disk_guard(c)
        if not names_only: picons.cleanup_assigned()
        source=REGISTRY['yandex'][0].Source(cfg)
        # Reuse the official discovery route; do not construct slugs from names.
        items={ch.id:ch for ch in module_candidates('yandex',cfg,source)}
        with store.db() as db:
            known={r[0]:(r[1],bool(r[2])) for r in db.execute("SELECT id,name,name_verified FROM channels WHERE source='yandex'")}
        scope=collection_scope(cfg)
        eligible=[cid for cid in known if cid.split('.',1)[1] in items]
        if names_only:
            scope+=':names'
            attempts=picons.attempts(scope)
            cutoff=datetime.now(timezone.utc)-timedelta(hours=interval)
            selected=sorted((cid for cid in eligible if not known[cid][1] and
                             (cid not in attempts or datetime.fromisoformat(attempts[cid]['last_attempt'])<=cutoff)),
                            key=lambda cid:(attempts.get(cid,{}).get('last_attempt',''),cid))[:limit]
        else:
            selected=picons.select(eligible,scope,interval,limit)
        picon_state['selected']=len(selected)
        def wait(): picon_wait(source)
        from sources.yandex import channel_logo, channel_name, AGENT
        if not names_only: cdn=CDN(AGENT,wait)
        for cid in selected:
            if halted(): break
            disk_guard(c)
            if not names_only and picons.covered(cid): continue
            ch=items[cid.split('.',1)[1]]
            picon_state['message']=known[cid][0]+' ('+cid+')'
            try:
                # A confirmed catalogue logo can avoid a page request.
                # Otherwise fetch one public channel page, not its week of schedules.
                page=''
                if names_only or not ch.logo or not known[cid][1]:
                    page=source.channel_page(ch,datetime.now(source.zone).date())
                original=channel_name(page) if page else ''
                if original:
                    store.confirm_name(cid,original)
                    picon_state['names_updated']+=1
                    picon_state['message']=original+' ('+cid+')'
                if names_only:
                    picons.record(cid,scope,'Название подтверждено' if original else 'Название не распознано')
                    picon_state['saved' if original else 'missing']+=1
                    picon_state['done']+=1
                    continue
                logo=(channel_logo(page,ch,page_is_channel=True) if page else '') or ch.logo
                if not logo:
                    picons.record(cid,scope,'Логотип не распознан')
                    picon_state['missing']+=1
                    log.info('Picons: %s: logo not recognized',picon_state['message'])
                else:
                    picon_state['recognized']+=1
                    log.info('Picons: %s: logo found %s',picon_state['message'],logo)
                    with store.db() as db:
                        db.execute('UPDATE channels SET logo=? WHERE id=?',(logo,cid))
                    data=cdn.fetch(logo)
                    picons.save(cid,data,'auto')
                    path=picons.path(cid,'auto')
                    log.info('Picons: %s: saved %d bytes',picon_state['message'],path.stat().st_size)
                    picons.record(cid,scope,'Сохранён')
                    picon_state['saved']+=1
            except (ChannelUnavailable,ScheduleUnavailable,ValueError) as exc:
                picons.record(cid,scope,str(exc))
                picon_state['errors']+=1
                log.info('Picons: %s: %s',picon_state['message'],exc)
            picon_state['done']+=1
        picon_state['message']='Остановлено' if halted() else 'Завершено'
    except Exception as exc:
        picon_state['errors']+=1; picon_state['message']=str(exc)
        log.info('Picons: %s',exc)
        if isinstance(exc,(sqlite3.DatabaseError,OSError,StorageFailure,StopSource)):
            paused.set()
    finally:
        try:
            if cdn: cdn.close()
            if source: source.close()
        finally:
            picon_state['running']=False
            lock.release()

@app.post('/api/picons/update')
async def update_picons(request: Request):
    data=await picon_json(request)
    try:
        source_name=data.get('source','yandex')
        if source_name not in ('yandex','tricolor'): raise ValueError('Unknown picon source')
        names_only=data.get('names_only') is True
        if names_only and source_name!='yandex': raise ValueError('Name lookup is only supported for Yandex')
        interval=data.get('interval',168); limit=data.get('limit',20)
        if type(interval) is not int or not 1<=interval<=720 or type(limit) is not int or not 1<=limit<=50: raise ValueError('Invalid interval or limit')
    except (ValueError,TypeError,AttributeError) as exc: raise HTTPException(400,str(exc))
    cfg=settings()['sources'].get(source_name,{})
    if not cfg.get('enabled'):
        raise HTTPException(409,'Включите выбранный источник в настройках')
    if not lock.acquire(blocking=False): raise HTTPException(409,'Дождитесь окончания сбора EPG')
    cancel.clear()
    picon_state.update(running=True,selected=0,done=0,saved=0,missing=0,errors=0,recognized=0,names_updated=0,names_only=names_only,processing=False,message='Обнаружение каталога')
    try:
        worker,args=(collect_tricolor_picons,(cfg,interval,limit,source_name)) if source_name=='tricolor' else (collect_picons,(cfg,interval,limit,names_only))
        threading.Thread(target=worker,args=args,daemon=True).start()
    except Exception:
        picon_state['running']=False; lock.release(); raise
    return {'started':True}

def guide_snapshot(cfg,ids):
    router=GroupRouter(channel_groups,cfg,REGISTRY,targets=ids) if routing_enabled(cfg) else None
    return store.snapshot(cfg.get('archive_days',7),router=router,corrected=True)[1]

@app.get('/api/programmes')
def programmes(channel: str):
    cfg=settings()
    if channel.split('.')[0] not in REGISTRY or not cfg['sources'].get(channel.split('.')[0],{}).get('enabled'): return []
    return [{'start':r[1],'stop':r[2],'title':r[3],'description':r[4],'category':r[5],'subtitle':r[6],'episode':r[7],'rating':r[8],'image':r[9]} for r in guide_snapshot(cfg,[channel]) if r[0]==channel]
@app.post('/update')
def update():
    if not launch(manual=True): raise HTTPException(409,'Collection already running')
    return RedirectResponse('/',303)
@app.post('/stop')
def pause_collection():
    paused.set(); cancel.set()
    return RedirectResponse('/',303)
@app.get('/api/sources')
def sources_status():
    c=settings()
    return [{'id':name,'title':meta['title'],'catalogue_mode':meta.get('catalogue_mode'),
             'channel_id':meta.get('channel_id') if is_single(meta) else None,'config':c['sources'][name],
             'status':state['sources'].get(name,{})} for name,(_,meta) in REGISTRY.items()]
def catalogue_module(name):
    if name not in REGISTRY: raise HTTPException(404,'Unknown source')
    module,meta=REGISTRY[name]
    if meta.get('catalogue_mode') not in ('independent','grouped'):
        raise HTTPException(404,'Catalogue not supported')
    return module,meta,settings()['sources'][name]

@app.get('/api/catalogues/{name}')
def get_catalogue(name: str, summary: bool=False):
    module,meta,cfg=catalogue_module(name)
    result=catalogues.get(name,cfg)
    if not result['channels']:
        seed=bundled_snapshot(module,cfg)
        if seed is not None:
            rows=validate_rows(seed['channels'],getattr(module,'validate_catalogue_channel',None))
            result.update(channels=[asdict(ch) for ch in rows],origin='bundled',updated_at=seed.get('updated_at'))
    rows=catalogues.enrich(name,result['channels'])
    result['channels']=[asdict(ch) for ch in rows]
    result['mode']=meta['catalogue_mode']
    result['count']=len(rows)
    result['verified_names']=sum(ch.name_verified for ch in rows)
    result['logos']=sum(bool(ch.logo) for ch in rows)
    if summary: del result['channels']
    return result

@app.get('/api/catalogues/{name}/download')
def download_catalogue(name: str):
    data=get_catalogue(name)
    return Response(json.dumps(data,ensure_ascii=False,indent=2),
                    media_type='application/json',
                    headers={'Content-Disposition':f'attachment; filename="{name}.channels.json"'})

@app.put('/api/catalogues/{name}')
async def import_catalogue(name: str,request: Request):
    if request.headers.get('content-type','').split(';')[0]!='application/json':
        raise HTTPException(415,'JSON required')
    raw=bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw)>MAX_CATALOGUE_BYTES: raise HTTPException(413,'Request too large')
    if not lock.acquire(blocking=False): raise HTTPException(409,'Дождитесь окончания сбора или обработки')
    try:
        module,meta,cfg=catalogue_module(name)
        if meta['catalogue_mode']!='independent':
            raise HTTPException(409,'Групповой источник получает каталог из ответа расписания')
        disk_guard(settings())
        rows=catalogues.import_snapshot(name,cfg,json.loads(raw),module.validate_catalogue_channel)
        return {'count':len(rows)}
    except (ValueError,TypeError,AttributeError) as exc: raise HTTPException(400,str(exc))
    except (OSError,StorageFailure) as exc: raise HTTPException(507,str(exc))
    finally: lock.release()

@app.post('/api/catalogues/{name}/refresh')
def refresh_catalogue(name: str):
    if not lock.acquire(blocking=False): raise HTTPException(409,'Дождитесь окончания сбора или обработки')
    source=None
    try:
        module,meta,cfg=catalogue_module(name)
        if not cfg.get('enabled'): raise HTTPException(409,'Источник выключен')
        disk_guard(settings())
        cancel.clear()
        state.update(running=True,current={'source':name,'name':'Обновление каталога','channel':None,'date':None})
        source=module.Source(cfg)
        if hasattr(source,'cancelled'): source.cancelled=halted
        if meta['catalogue_mode']=='grouped':
            rows=catalogues.save(name,cfg,source.channels(),'grouped',merge=True,seed=bundled_channels(module,cfg))
        else:
            rows=module_candidates(name,cfg,source,refresh=True)
        return {'count':len(rows)}
    except (StopSource,ValueError) as exc: raise HTTPException(502,str(exc))
    except (OSError,StorageFailure) as exc: raise HTTPException(507,str(exc))
    finally:
        try:
            if source is not None: source.close()
        finally:
            state.update(running=False,current=None)
            lock.release()

@app.get('/api/quality')
def quality_report():
    c=settings()
    return {name:quality.report(name,c['sources'][name]) for name in REGISTRY}
@app.get('/api/channel-diagnostics/{name}')
def channel_diagnostics(name: str):
    if name not in REGISTRY: raise HTTPException(404,'Unknown source')
    cfg=settings()['sources'][name]
    assignments=regions.all() if name=='yandex' else {}
    return {'source':name,'region':str(cfg.get('region','')),'timezone':cfg['timezone'],
            'cities':CITIES if name=='yandex' else [],'channels':progress.current_diagnostics(name,cfg,assignments)}

@app.post('/api/channel-retry')
async def retry_channels(request: Request):
    data=await picon_json(request)
    ids=data.get('ids',[])
    if not isinstance(ids,list) or not 1<=len(ids)<=50 or any(not isinstance(cid,str) or not re.fullmatch(r'[0-9]{1,12}',cid) for cid in ids):
        raise HTTPException(400,'Выберите от 1 до 50 каналов')
    if 'yandex' not in enabled(): raise HTTPException(409,'Источник Яндекс выключен')
    cfg=settings()['sources']['yandex']
    rows={r['id']:r for r in progress.current_diagnostics('yandex',cfg,regions.all())}
    selected=[cid for cid in dict.fromkeys(ids) if cid in rows and rows[cid]['retry_ready'] and rows[cid]['status'] not in ('complete','cached')]
    if not selected: raise HTTPException(409,'Нет проблемных каналов, готовых к повторной попытке')
    if not launch(['yandex'],manual=True,target=selected): raise HTTPException(409,'Дождитесь окончания сбора или обработки')
    return {'started':True,'selected':len(selected),'deferred':len(set(ids))-len(selected)}

@app.put('/api/channel-region/{cid}')
async def set_channel_region(cid: str,request: Request):
    data=await picon_json(request)
    if not lock.acquire(blocking=False): raise HTTPException(409,'Дождитесь окончания сбора или обработки')
    try:
        # Remember the catalogue path if known, without guessing a slug.
        if not data.get('url') and data.get('region'):
            cfg=settings()['sources']['yandex']
            old=regions.all().get(cid,{})
            row=progress.saved_links('yandex').get(cid,{})
            url=old.get('url') or row.get('url','')
            if url: data['url']=channel_link(url,cid)[1]
        return regions.set(cid,data)
    except (ValueError,TypeError,AttributeError) as exc: raise HTTPException(400,str(exc))
    finally: lock.release()

@app.post('/api/channel-refresh/{cid}')
def refresh_channel(cid: str):
    if not re.fullmatch(r'[0-9]{1,12}',cid): raise HTTPException(400,'Invalid channel ID')
    if 'yandex' not in enabled(): raise HTTPException(409,'Источник Яндекс выключен')
    if regions.all().get(cid,{}).get('excluded'): raise HTTPException(409,'Канал исключён из сбора')
    if not launch(['yandex'],manual=True,target=cid): raise HTTPException(409,'Дождитесь окончания сбора или обработки')
    return {'started':True}

@app.get('/api/history/{name}')
def source_history(name: str, limit: int=20):
    if name not in REGISTRY: raise HTTPException(404,'Unknown source')
    return quality.history(name,limit)
@app.post('/update/{name}')
def update_source(name: str):
    if name not in REGISTRY: raise HTTPException(404,'Unknown source')
    if name not in enabled(): raise HTTPException(409,'Source disabled')
    if not launch([name],manual=True): raise HTTPException(409,'Collection already running')
    return RedirectResponse('/',303)
@app.post('/settings/{name}')
async def configure_source(name: str, request: Request):
    if name not in REGISTRY: raise HTTPException(404,'Unknown source')
    raw=await request.body()
    if len(raw)>8192: raise HTTPException(400,'Form too large')
    try:
        form=parse_qs(raw.decode(),keep_blank_values=True)
        with config_lock:
            c=merged_config(json.loads(CONFIG.read_text()),REGISTRY)
            c['sources'][name]=apply_form(c['sources'][name],REGISTRY[name][1],form)
            tmp=CONFIG.with_suffix('.tmp')
            tmp.write_text(json.dumps(c,ensure_ascii=False,indent=2))
            tmp.replace(CONFIG)
    except (ValueError, KeyError, TypeError) as exc: raise HTTPException(400,str(exc))
    return RedirectResponse('/',303)
def source_panel(name,meta,cfg):
    """Render settings from the registry; collection and catalogue APIs stay unchanged."""
    groups={'general':[], 'schedule':[], 'picons':[], 'scope':[], 'extra':[]}
    labels={'enabled':'Источник включён', 'inherit_days_forward':'Использовать общий горизонт',
            'days_forward':'Дней вперёд', 'inherit_interval':'Использовать общий интервал',
            'interval_hours':'Интервал, часов', 'all_channels':'Весь каталог',
            'test_channel_limit':'Лимит каналов в ограниченном режиме',
            'auto_picons':'Автоматически загружать отсутствующие пиконы'}
    for field,spec in fields_for(meta).items():
        value=cfg.get(field,'')
        label=esc(labels.get(field,spec['label']))
        key=esc(field)
        group=('general' if field in ('enabled','timezone','region','delay') else
               'schedule' if field in ('inherit_days_forward','days_forward','inherit_interval','interval_hours') else
               'picons' if field=='auto_picons' else
               'scope' if field in ('all_channels','test_channel_limit') else 'extra')
        if spec['type']=='bool':
            control=f'<label class="source-check"><input type="checkbox" name="{key}" {"checked" if value else ""}> {label}</label>'
        elif spec['type']=='int':
            control=f'<label class="source-field"><span>{label}</span><input type="number" name="{key}" min="{spec["min"]}" max="{spec["max"]}" value="{esc(value)}" required></label>'
        else:
            control=f'<label class="source-field"><span>{label}</span><input name="{key}" value="{esc(value)}" required></label>'
        groups[group].append(control)
    headings={'general':'Основные параметры','schedule':'Расписание обновлений',
              'picons':'Пиконы','scope':'Объём сбора','extra':'Дополнительные параметры'}
    hints={'schedule':'Общий интервал и горизонт можно наследовать независимо. Значения сохраняются в форме; при наследовании действуют общие настройки.',
           'scope':'Ограниченный режим применяется, когда выключен сбор всего каталога.'}
    settings_groups=''.join(
        f'<fieldset class="source-fieldset"><legend>{headings[group]}</legend>'
        f'<div class="source-fields">{"".join(controls)}</div>'
        + (f'<small>{hints[group]}</small>' if group in hints else '') + '</fieldset>'
        for group,controls in groups.items() if controls)
    disabled='disabled' if not cfg.get('enabled') or state['running'] else ''
    key=esc(name)
    title=esc(meta['title'])
    catalogue_panel=''
    mode=meta.get('catalogue_mode')
    if mode in ('independent','grouped'):
        independent=mode=='independent'
        controls=f'<button type="button" class="secondary" data-catalogue-action="refresh" {disabled}>Обновить каталог</button>'
        if independent:
            controls+='<button type="button" class="secondary" data-catalogue-action="edit">Импорт / редактор JSON</button>'
        editor=(f'<dialog class="catalogue-editor" aria-labelledby="catalogue-title-{key}">'
                f'<h3 id="catalogue-title-{key}">Каталог — {title}</h3>'
                '<p class="muted">Импорт заменяет список кандидатов, но не удаляет расписания и пиконы.</p>'
                '<p class="catalogue-editor-error" role="alert" hidden></p>'
                '<label>Открыть файл JSON <input type="file" class="catalogue-file" accept=".json,application/json"></label>'
                '<label>Каталог JSON <textarea class="catalogue-json" rows="12" spellcheck="false"></textarea></label>'
                '<div class="actions"><button type="button" data-catalogue-action="save">Сохранить каталог</button>'
                '<button type="button" class="secondary" data-catalogue-action="close">Закрыть</button></div></dialog>') if independent else ''
        info=('Обновление дополняет каталог, не удаляя отсутствующие каналы.' if independent else
              'Обновление получает список из группового ответа без записи расписания.')
        catalogue_panel=f'''<article class="panel source-catalogue" data-catalogue="{key}">
            <h3>Каталог каналов</h3>
            <div class="source-metrics">
              <div><small>Каналов</small><b data-catalogue-count>—</b></div>
              <div><small>Названия</small><b data-catalogue-names>—</b></div>
              <div><small>Логотипы</small><b data-catalogue-logos>—</b></div>
            </div>
            <p class="catalogue-status muted" role="status">Загрузка каталога…</p>
            <p class="muted">{info}</p>
            <div class="actions">{controls}<a class="btn source-export-link" href="/api/catalogues/{key}/download">Экспорт JSON</a></div>
            {editor}</article>'''
    single_note=''
    if is_single(meta):
        single_note='<p class="muted">Часовой пояс должен соответствовать времени публикации. Изменение настройки не исправляет автоматически уже сохранённые передачи. При расхождении проверьте эфир и расписание.</p>'
        url=image_url(meta.get('schedule_url',''))
        if url: single_note+=f'<p><a href="{esc(url)}" target="_blank" rel="noopener noreferrer">Официальная программа передач ↗</a></p>'
    mode_label={'independent':'Индивидуальный сбор','grouped':'Групповой сбор','single':'Один телеканал · '+esc(name+'.'+str(meta.get('channel_id','')))}.get(mode,'Модуль EPG')
    return f'''<section class="source-workspace" data-source="{key}">
      <header class="source-workspace-head"><div><h2>{title}</h2><small>{mode_label}</small></div>
        <span class="source-state status" aria-live="polite">{"Включён" if cfg.get("enabled") else "Выключен"}</span></header>
      <div class="source-layout">
        <article class="panel source-settings-panel"><h3>Настройки модуля</h3>
          <p class="muted">Общие параметры находятся в разделе <a href="#settings">Настройки</a>.</p>
          {single_note}
          <form action="/settings/{key}" class="source-module-form" method="post">
            {settings_groups}<div class="source-save"><button>Сохранить настройки</button></div>
          </form>
        </article>
        <div class="source-side">
          {catalogue_panel}
          <article class="panel source-management"><h3>Управление источником</h3>
            <div class="live-source" aria-live="polite"><p class="muted">Загрузка состояния…</p></div>
            <form action="/update/{key}" method="post"><button {disabled}>Обновить источник</button></form>
            <div class="source-links"><a href="#queue" data-source-queue="{key}">Очередь сбора →</a><a href="#logs" data-source-log="{key}">Журнал →</a></div>
          </article>
        </div>
      </div>
    </section>'''

@app.get('/api/system')
def system_info():
    usage=shutil.disk_usage(DATA)
    return {'version':VERSION,'disk_total':usage.total,'disk_free':usage.free,
            'database_bytes':(DATA/'epg.sqlite').stat().st_size,
            'min_free_mb':int(settings().get('min_free_mb',500))}

@app.get('/api/dashboard')
def dashboard(request: Request):
    cfg=settings()
    allowed={name for name in REGISTRY if cfg['sources'][name].get('enabled')}
    days=cfg.get('archive_days',7)
    now=datetime.now(timezone.utc)
    sample=overview.statistics(days,now)
    ids={cid for cid,source in sample['channels'] if source in allowed}
    counts={cid:(n,desc,first,last) for cid,n,desc,first,last in sample['counts']}
    rows=[counts[cid] for cid in ids if cid in counts]
    pending=recovery.all()
    sources=[]
    for name,(module,meta) in REGISTRY.items():
        sc=cfg['sources'][name]
        st=state['sources'].get(name,{})
        rec=pending.get(name)
        saved={cid for cid,source in sample['channels'] if source==name and cid in counts}
        catalogue=catalogues.get(name,sc)
        if not catalogue['channels']:
            catalogue=bundled_snapshot(module,sc) or {'channels':[]}
        candidates=({name+'.'+str(meta['channel_id'])} if is_single(meta) else
                    {name+'.'+str(ch['id']) for ch in catalogue['channels']})
        next_run=None
        if name in allowed and not paused.is_set() and not st.get('running'):
            if rec:
                next_run=rec['retry_at'] if not rec['blocked'] else None
            else:
                last=st.get('last_run')
                next_run=(datetime.fromisoformat(last)+timedelta(hours=sc['interval_hours'])).isoformat() if last else now.isoformat()
        sources.append({'id':name,'title':meta['title'],'enabled':name in allowed,
                        'channels_with_schedule':len(saved),
                        'catalogue_channels':len(candidates) if candidates else None,
                        'covered_catalogue_channels':len(saved & candidates) if candidates else None,
                        'last_run':st.get('last_run'),'next_run':next_run,'recovery':rec,
                        'last_publication_success':st.get('last_publication_success')})
    export=export_info(request)
    export.update(export_cache.info(lambda: prepare_export(request)))
    system=system_info()
    system.update(overview.process(),picon_bytes=sample['picon_bytes'],backup_bytes=sample['backup_bytes'])
    return {'channels':len(ids),'channels_with_schedule':len(rows),
            'programmes':sum(row[0] for row in rows),'described':sum(row[1] for row in rows),
            'first_start':min((row[2] for row in rows),default=None),
            'last_start':max((row[3] for row in rows),default=None),
            'archive_days':days,'sampled_at':sample['sampled_at'],'sources':sources,
            'status':{**state,'paused':paused.is_set(),'stopping':cancel.is_set() and state['running'],
                      'picons_running':picon_state['running'],'recovery':pending},
            'system':system,'export':export}

@app.get('/api/guide')
def guide(day: date, ids: str):
    requested=list(dict.fromkeys(ids.split(',')))
    if len(requested)>8 or len(ids)>1024: raise HTTPException(400,'Up to 8 channels')
    start=datetime.combine(day,datetime.min.time(),timezone.utc).isoformat()
    end=(datetime.fromisoformat(start)+timedelta(days=1)).isoformat()
    cfg=settings()
    allowed={s for s in REGISTRY if cfg['sources'].get(s,{}).get('enabled')}
    rows=guide_snapshot(cfg,requested)
    return [{'channel':r[0],'start':r[1],'stop':r[2],'title':r[3],'description':r[4],
             'category':r[5],'subtitle':r[6],'episode':r[7],'rating':r[8],'image':r[9]}
            for r in rows if r[0] in requested and r[0].split('.')[0] in allowed
            and r[1]<end and (r[1]>=start or (r[2] and r[2]>start))]

@app.post('/settings-common')
async def configure_common(request: Request):
    raw=await request.body()
    try:
        if len(raw)>1024: raise ValueError()
        form=parse_qs(raw.decode())
        values={}
        for flag in ('group_collection','group_routing','auto_channel_merge','auto_channel_aliases'):
            if flag+'_present' in form:
                if form[flag+'_present']!=['1'] or form.get(flag,[]) not in ([],['on']): raise ValueError()
                values[flag]=flag in form
        for key,lo,hi in (('archive_days',7,30),('days_forward',1,14),('interval_hours',1,168)):
            if len(form[key])!=1: raise ValueError()
            value=int(form[key][0])
            if not lo<=value<=hi: raise ValueError()
            values[key]=value
    except (ValueError,KeyError,TypeError):
        raise HTTPException(400,'Архив 7–30 дней, вперёд 1–14 дней, интервал 1–168 часов')
    with config_lock:
        cfg=json.loads(CONFIG.read_text()); cfg.update(values)
        tmp=CONFIG.with_suffix('.tmp')
        tmp.write_text(json.dumps(cfg,ensure_ascii=False,indent=2)); tmp.replace(CONFIG)
    return RedirectResponse('/#settings',303)

@app.post('/settings-system')
async def configure_system(request: Request):
    raw=await request.body()
    try:
        if len(raw)>1024: raise ValueError()
        reserve=int(parse_qs(raw.decode())['min_free_mb'][0])
        if not 100<=reserve<=10240: raise ValueError()
    except (ValueError,KeyError,TypeError): raise HTTPException(400,'Reserve: 100–10240 MiB')
    with config_lock:
        cfg=json.loads(CONFIG.read_text()); cfg['min_free_mb']=reserve
        tmp=CONFIG.with_suffix('.tmp')
        tmp.write_text(json.dumps(cfg,ensure_ascii=False,indent=2)); tmp.replace(CONFIG)
    return RedirectResponse('/#settings',303)

@app.get('/',response_class=HTMLResponse)
def home(channel: str='', images: bool=False):
    c=settings()
    panels=''.join(source_panel(name,meta,c['sources'][name]) for name,(_,meta) in REGISTRY.items())
    modules=[(name,meta['title'],c['sources'][name]) for name,(_,meta) in REGISTRY.items()]
    single_ids={name for name,(_,meta) in REGISTRY.items() if is_single(meta)}
    return HTMLResponse(render_home(VERSION,panels,int(c.get('min_free_mb',500)),c,modules,single_ids=single_ids),
                        headers={'Cache-Control':'no-cache'})
