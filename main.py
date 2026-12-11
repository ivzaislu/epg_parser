import json, os, re, threading, time, gzip, logging, importlib, html
from pathlib import Path
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from contextlib import asynccontextmanager
from urllib.parse import parse_qs
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import HTMLResponse, Response, RedirectResponse, JSONResponse
from core.store import Store
from core.quality import Quality
from core.progress import Progress, collection_scope
from core.images import image_url
from core.models import StopSource, ChannelUnavailable, ScheduleUnavailable, ScheduleNotPublished
from core.registry import discover_modules, merged_config, fields_for, apply_form, due_sources

logging.basicConfig(level=logging.INFO)
log=logging.getLogger('epg')
VERSION=Path(__file__).with_name('VERSION').read_text().strip()
DATA=Path(os.environ.get('EPG_DATA','data')); DATA.mkdir(parents=True,exist_ok=True)
CONFIG=DATA/'config.json'
if not CONFIG.exists(): CONFIG.write_text(Path(__file__).with_name('config.json').read_text())
store=Store(DATA/'epg.sqlite')
REGISTRY=discover_modules()
quality=Quality(store)
progress=Progress(store)
lock=threading.Lock(); config_lock=threading.Lock(); stop=threading.Event()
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
def collect(names):
    try:
        state.update(running=True,messages=[],success=0,errors=0,skipped=0,reused=0)
        c=settings()
        for name in names:
            if stop.is_set(): break
            cfg=c['sources'].get(name,{})
            if name not in REGISTRY or not cfg.get('enabled'): continue
            previous=state['sources'].get(name,{})
            stat={'running':True,'last_run':None,'last_success':previous.get('last_success'),'channels':0,'expected':0,'success':0,'errors':0,'skipped':0,'reused':0,'skipped_channels':0,'skipped_unrequested':0,'missing_schedule_days':0,'unavailable_schedule_days':0,'channels_with_data':0,'completed_channels':0,'messages':[]}
            state['sources'][name]=stat
            source=None
            try:
                source=REGISTRY[name][0].Source(cfg)
                rotating=callable(getattr(source,'collection_candidates',None))
                if rotating:
                    candidates=list({ch.id:ch for ch in source.collection_candidates()}.values())
                    limit=None if source.all_channels else source.test_channel_limit
                    channels=progress.select(name,cfg,candidates,limit)
                    stat['selected_ids']=[ch.id for ch in channels]
                    message(f"{name}: очередь: выбрано {len(channels)} из {len(candidates)}, ID: {','.join(stat['selected_ids'])}",stat)
                else:
                    channels=source.channels()
                channels=list({ch.id:ch for ch in channels}.values())
                quality.catalogue(name,cfg,channels)
                stat['channels']=len(channels)
                stat['candidate_count']=getattr(source,'candidate_count',len(channels))
                stat['expected']=len(channels)*(cfg['days_forward']+1)
                message(f'{name}: найдено каналов {len(channels)}',stat)
                day=datetime.now(ZoneInfo(cfg['timezone'])).date()
                for channel in channels:
                    if stop.is_set(): break
                    saved=0
                    fresh=progress.fresh_days(name,cfg,channel) if rotating else set()
                    for delta in range(-1,cfg['days_forward']):
                        if stop.is_set(): break
                        d=day+timedelta(days=delta)
                        try:
                            if d.isoformat() in fresh:
                                state['reused']+=1; stat['reused']+=1
                            else:
                                events=source.schedule(channel,d)
                                if rotating:
                                    store.put(name,channel,d,events,cache_scope=collection_scope(cfg))
                                else:
                                    store.put(name,channel,d,events)
                                state['success']+=1; stat['success']+=1
                            saved+=1
                            if saved==1: stat['channels_with_data']+=1
                        except ChannelUnavailable as exc:
                            remaining=cfg['days_forward']-delta
                            state['skipped']+=remaining; stat['skipped']+=remaining
                            stat['skipped_channels']+=1
                            stat['skipped_unrequested']+=remaining-1
                            message(f'{name}/{channel.id}/{d}: {exc}; пропущено дней {remaining}',stat)
                            break
                        except ScheduleUnavailable as exc:
                            state['skipped']+=1; stat['skipped']+=1
                            key='missing_schedule_days' if isinstance(exc,ScheduleNotPublished) else 'unavailable_schedule_days'
                            stat[key]+=1
                            message(f'{name}/{channel.id}/{d}: {exc}',stat)
                        except StopSource: raise
                        except Exception as exc:
                            state['errors']+=1; stat['errors']+=1
                            message(f'{name}/{channel.id}/{d}: {exc}',stat)
                    if not stop.is_set() and rotating:
                        progress.finish_channel(name,cfg,channel)
                    if saved==cfg['days_forward']+1:
                        stat['completed_channels']+=1
            except Exception as exc:
                state['errors']+=1; stat['errors']+=1; message(f'{name}: {exc}',stat)
            finally:
                try:
                    if source is not None: source.close()
                except Exception as exc:
                    state['errors']+=1; stat['errors']+=1; message(f'{name}: close: {exc}',stat)
                stat.update(running=False,last_run=datetime.now().astimezone().isoformat(timespec='seconds'))
                if stat['expected'] and stat['success']+stat['reused']==stat['expected'] and not stat['errors']:
                    stat['last_success']=stat['last_run']
                quality.finish(name,stat)
                log.info('%s: использовано свежих расписаний из SQLite %d',name,stat['reused'])
                log.info('%s: нет опубликованного расписания %d, недоступных отдельных дней %d',name,stat['missing_schedule_days'],stat['unavailable_schedule_days'])
                log.info('%s: сохранено %d/%d, пропущено %d, ошибок %d; каналы с данными %d, полные %d, пропущенные %d',name,stat['success'],stat['expected'],stat['skipped'],stat['errors'],stat['channels_with_data'],stat['completed_channels'],stat['skipped_channels'])
        store.prune()
    except Exception as exc:
        state['errors']+=1; message(str(exc))
    finally:
        state.update(running=False,last_run=datetime.now().astimezone().isoformat(timespec='seconds')); lock.release()
def launch(names=None):
    if not lock.acquire(blocking=False): return False
    state['running']=True
    try:
        threading.Thread(target=collect,args=(list(REGISTRY) if names is None else list(names),),daemon=True).start()
    except Exception:
        state['running']=False; lock.release(); raise
    return True

def scheduler():
    while not stop.is_set():
        try:
            if not state['running']:
                names=due_sources(settings(),REGISTRY,state['sources'],datetime.now().astimezone())
                if names: launch(names)
        except Exception as exc:
            log.exception('Scheduler: %s',exc)
        stop.wait(10)
@asynccontextmanager
async def lifespan(app):
    stop.clear(); t=threading.Thread(target=scheduler,daemon=True); t.start()
    yield
    stop.set(); t.join(timeout=2)
app=FastAPI(title='Modular EPG',version=VERSION,lifespan=lifespan)

def esc(s): return html.escape(str(s))
def enabled(): return {k for k,v in settings()['sources'].items() if k in REGISTRY and v.get('enabled')}
@app.get('/epg.xml')
def xml(): return Response(store.xml(enabled()),media_type='application/xml')
@app.get('/epg.xml.gz')
def zipped(): return Response(gzip.compress(store.xml(enabled())),media_type='application/gzip')
@app.get('/api/status')
def status(): return JSONResponse(state.copy())
@app.get('/api/channels')
def channels(): return [{'id':r[0],'source':r[1],'name':r[2],'logo':image_url(r[3])} for r in store.snapshot()[0] if r[1] in enabled()]
@app.get('/api/programmes')
def programmes(channel: str):
    if channel.split('.')[0] not in enabled(): return []
    return [{'start':r[1],'stop':r[2],'title':r[3],'description':r[4],'category':r[5],'subtitle':r[6],'episode':r[7],'rating':r[8],'image':r[9]} for r in store.snapshot()[1] if r[0]==channel]
@app.post('/update')
def update(): launch(); return RedirectResponse('/',303)
@app.get('/api/sources')
def sources_status():
    c=settings()
    return [{'id':name,'title':meta['title'],'config':c['sources'][name],
             'status':state['sources'].get(name,{})} for name,(_,meta) in REGISTRY.items()]
@app.get('/api/quality')
def quality_report():
    c=settings()
    return {name:quality.report(name,c['sources'][name]) for name in REGISTRY}
@app.get('/api/history/{name}')
def source_history(name: str, limit: int=20):
    if name not in REGISTRY: raise HTTPException(404,'Unknown source')
    return quality.history(name,limit)
@app.post('/update/{name}')
def update_source(name: str):
    if name not in REGISTRY: raise HTTPException(404,'Unknown source')
    if name not in enabled(): raise HTTPException(409,'Source disabled')
    if not launch([name]): raise HTTPException(409,'Collection already running')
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
    inputs=[]
    for key,spec in fields_for(meta).items():
        value=cfg.get(key,'')
        label=esc(spec['label']); key=esc(key)
        if spec['type']=='bool':
            inputs.append(f'<label><input type="checkbox" name="{key}" {"checked" if value else ""}> {label}</label>')
        elif spec['type']=='int':
            inputs.append(f'<label>{label} <input type="number" name="{key}" min="{spec["min"]}" max="{spec["max"]}" value="{esc(value)}" required></label>')
        else:
            inputs.append(f'<label>{label} <input name="{key}" value="{esc(value)}" required></label>')
    stat=state['sources'].get(name,{})
    q=quality.report(name,cfg)
    percent=str(q['coverage_percent'])+'%' if q['coverage_percent'] is not None else 'нет данных'
    recent=quality.history(name,5)
    history_rows=''.join(f'<tr><td>{esc(r["last_run"])}</td><td>{r["success"]}/{r.get("expected",0)}</td><td>{r.get("reused",0)}</td><td>{r.get("skipped",0)}</td><td>{r["errors"]}</td></tr>' for r in recent)
    messages=esc(chr(10).join(stat.get('messages',[])))
    notice=f'<p class="notice">{esc(meta["notice"])}</p>' if meta.get('notice') else ''
    disabled='disabled' if not cfg.get('enabled') or state['running'] else ''
    return f'''<section><h2>{esc(meta['title'])}</h2>{notice}
    <p>Кандидатов обнаружено: {stat.get('candidate_count',stat.get('channels',0))} · Каналов выбрано для сбора: {stat.get('channels',0)} · Сохранено: {stat.get('success',0)} · Из кэша: {stat.get('reused',0)} · Пропущено дней: {stat.get('skipped',0)} · Ошибок: {stat.get('errors',0)} · Последний запуск: {esc(stat.get('last_run') or '—')}</p>
    <p>Каналов с данными в этом запуске (включая кэш): {stat.get('channels_with_data','—')} · Полностью собраны: {stat.get('completed_channels','—')} · Пропущены по региональному редиректу: {stat.get('skipped_channels',0)}</p>
    <p>Дней без опубликованной программы: {stat.get('missing_schedule_days','—')} · Недоступных отдельных дней: {stat.get('unavailable_schedule_days','—')}</p>
    <p>Покрытие выбранных каналов: {esc(percent)} · Каналы на сегодня: {q['channels_today']} · Все дни: {q['channels_all_days']} · Пропуски дней: {esc(q['missing_channel_days'] if q['missing_channel_days'] is not None else '—')}</p>
    <p>Разрывы &gt; 5 мин: {q['gaps_over_5min']} · Пересечения: {q['overlaps']} · Неизвестный stop: {q['unknown_stops']} · Устаревших дней: {q['stale_channel_days']} · Неизвестная свежесть: {q['unknown_freshness_channel_days']}</p>
    <p>Последний полный успешный сбор: {esc(q['last_success'] or '—')}</p>
    <details><summary>История обновлений</summary><table><tr><th>Завершение</th><th>Сохранено / план</th><th>Из кэша</th><th>Пропущено</th><th>Ошибки</th></tr>{history_rows}</table></details>
    <form action="/settings/{esc(name)}" method="post">{''.join(inputs)}<button>Сохранить настройки</button></form>
    <form action="/update/{esc(name)}" method="post"><button {disabled}>Обновить источник</button></form>
    <details><summary>Журнал источника</summary><pre>{messages}</pre></details></section>'''
@app.get('/',response_class=HTMLResponse)
def home(channel: str='', images: bool=False):
    c=settings(); panels=''.join(source_panel(name,meta,c['sources'][name]) for name,(_,meta) in REGISTRY.items()); ch,rows=store.snapshot(); allowed=enabled(); ch=[r for r in ch if r[1] in allowed]; rows=[r for r in rows if r[0] in {v[0] for v in ch}]
    options=''.join(f'<option value="{esc(a)}" {"selected" if a==channel else ""}>{esc(b)} · {esc(n)}</option>' for a,b,n,_ in ch)
    selected=channel or (ch[0][0] if ch else '')
    def preview(url, css):
        url=image_url(url)
        if not images or not url: return ''
        return f'<img class="{css}" src="{esc(url)}" alt="" loading="lazy" referrerpolicy="no-referrer">'
    logo=next((preview(r[3],'logo') for r in ch if r[0]==selected),'')
    events=''.join(f'<tr><td>{esc(r[1])}</td><td>{preview(r[9],"poster")}{esc(r[3])}<div><small>{esc(r[6])} {esc(r[5])} {esc(r[8])}</small></div><div>{esc(r[4])}</div></td></tr>' for r in rows if r[0]==selected)
    messages='\n'.join(state['messages'][-20:]); checked=lambda b:'checked' if b else ''
    return f'''<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Modular EPG</title><style>
    *{{box-sizing:border-box}} body{{margin:0;background:#f4f6fa;color:#17233a;font:16px system-ui,sans-serif}}main{{max-width:1060px;margin:auto;padding:28px}}header{{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap}}h1{{margin:0}}h2{{font-size:20px}}section{{background:white;border:1px solid #dfe5ec;border-radius:12px;padding:20px;margin-top:16px}}.stats{{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:12px}}.stats div{{background:#f4f6fa;padding:12px;border-radius:8px}}strong{{display:block;font-size:25px}}label{{display:block;margin:10px 0}}input,select,button{{font:inherit;padding:8px}}button,a.btn{{background:#2257ab;color:white;border:0;border-radius:7px;padding:10px 16px;text-decoration:none;cursor:pointer;display:inline-block}}a{{color:#2257ab}}small{{color:#53627b}}table{{width:100%;border-collapse:collapse}}td,th{{text-align:left;padding:9px;border-bottom:1px solid #e6eaf0}}pre{{white-space:pre-wrap;overflow-wrap:anywhere;font-size:13px}}.links{{display:flex;gap:10px;flex-wrap:wrap}}.poster{{width:96px;max-height:120px;object-fit:contain;float:left;margin:0 12px 8px 0}}.logo{{width:48px;height:48px;object-fit:contain;vertical-align:middle}}.notice{{background:#fff8e6;padding:12px;border-radius:7px}} </style></head><body><main><header><div><h1>Modular EPG {esc(VERSION)}</h1><small>Панель управления телепрограммой</small></div><form action="/update" method="post"><button>Обновить EPG</button></form></header>
    <section><div class="stats"><div>Каналы<strong>{len(ch)}</strong></div><div>Передачи<strong>{len(rows)}</strong></div><div>Расписаний сохранено<strong>{state['success']}</strong></div><div>Ошибки<strong>{state['errors']}</strong></div></div><p>Статус: {"Сбор данных" if state['running'] else "Ожидание"} · Последний запуск: {esc(state['last_run'] or '—')} · <a href="/">Обновить страницу</a></p><div class="links"><a class="btn" href="/epg.xml">XMLTV</a><a class="btn" href="/epg.xml.gz">XMLTV.GZ</a></div></section>
    {panels}
    <section><h2>Телепрограмма {logo}</h2><form method="get"><select name="channel">{options}</select> <label><input type="checkbox" name="images" value="true" {"checked" if images else ""}> Показать внешние изображения (браузер обращается к их хостам)</label><button>Показать</button></form><p><small>Время UTC · ID: {esc(selected)}</small></p><table><tr><th>Начало</th><th>Передача</th></tr>{events}</table></section><section><h2>Журнал последнего запуска</h2><pre>{esc(messages or 'Нет сообщений')}</pre></section></main></body></html>'''
