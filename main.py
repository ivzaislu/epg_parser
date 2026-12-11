import json, os, re, threading, time, gzip, logging, importlib, html
from pathlib import Path
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from contextlib import asynccontextmanager
from urllib.parse import parse_qs
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import HTMLResponse, Response, RedirectResponse, JSONResponse
from core.store import Store
from core.images import image_url
from core.models import StopSource

logging.basicConfig(level=logging.INFO)
log=logging.getLogger('epg')
VERSION=Path(__file__).with_name('VERSION').read_text().strip()
DATA=Path(os.environ.get('EPG_DATA','data')); DATA.mkdir(parents=True,exist_ok=True)
CONFIG=DATA/'config.json'
if not CONFIG.exists(): CONFIG.write_text(Path(__file__).with_name('config.json').read_text())
store=Store(DATA/'epg.sqlite')
lock=threading.Lock(); config_lock=threading.Lock(); stop=threading.Event()
state={'version':VERSION,'running':False,'last_run':None,'messages':[], 'success':0,'errors':0}

def settings():
    with config_lock: return json.loads(CONFIG.read_text())
def save(c):
    with config_lock:
        tmp=CONFIG.with_suffix('.tmp'); tmp.write_text(json.dumps(c,ensure_ascii=False,indent=2)); tmp.replace(CONFIG)
def message(s):
    log.info(s); state['messages']=(state['messages']+[s])[-100:]
def collect():
    try:
        state.update(running=True,messages=[],success=0,errors=0)
        c=settings()
        for name,cfg in c['sources'].items():
            if stop.is_set(): break
            if not cfg.get('enabled'): continue
            source=None
            try:
                module=importlib.import_module(cfg['module']); source=module.Source(cfg)
                channels=source.channels(); message(f'{name}: найдено каналов {len(channels)}')
                day=datetime.now(ZoneInfo(cfg['timezone'])).date()
                for channel in channels:
                    if stop.is_set(): break
                    for delta in range(-1,c['days_forward']):
                        if stop.is_set(): break
                        d=day+timedelta(days=delta)
                        try:
                            store.put(name,channel,d,source.schedule(channel,d)); state['success']+=1
                        except StopSource: raise
                        except Exception as exc:
                            state['errors']+=1; message(f'{name}/{channel.id}/{d}: {exc}')
            except Exception as exc:
                state['errors']+=1; message(f'{name}: {exc}')
            finally:
                if source is not None: source.close()
        store.prune()
    except Exception as exc:
        state['errors']+=1; message(str(exc))
    finally:
        state.update(running=False,last_run=datetime.now().astimezone().isoformat(timespec='seconds')); lock.release()
def launch():
    if not lock.acquire(blocking=False): return False
    state['running']=True
    threading.Thread(target=collect,daemon=True).start(); return True

def scheduler():
    launch()
    while not stop.wait(10):
        last=state['last_run']
        if not state['running'] and (not last or (datetime.now().astimezone()-datetime.fromisoformat(last)).total_seconds() >= settings()['interval_hours']*3600): launch()
@asynccontextmanager
async def lifespan(app):
    stop.clear(); t=threading.Thread(target=scheduler,daemon=True); t.start()
    yield
    stop.set(); t.join(timeout=2)
app=FastAPI(title='Modular EPG',version=VERSION,lifespan=lifespan)

def esc(s): return html.escape(str(s))
def enabled(): return {k for k,v in settings()['sources'].items() if v['enabled']}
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
@app.post('/settings')
async def configure(request: Request):
    raw=await request.body()
    if len(raw)>8192: raise HTTPException(400,'Form too large')
    form=parse_qs(raw.decode()); c=settings()
    try:
        c['days_forward']=int(form.get('days',['7'])[0]); c['interval_hours']=int(form.get('interval',['6'])[0]); region=form.get('region',['213'])[0]; zone=form.get('zone',['Europe/Moscow'])[0]
        if not (1<=c['days_forward']<=14 and 1<=c['interval_hours']<=168 and re.fullmatch(r'\d{1,8}',region)): raise ValueError()
        ZoneInfo(zone)
    except Exception: raise HTTPException(400,'Invalid settings')
    c['sources']['demo']['enabled']='demo' in form
    y=c['sources']['yandex']; y.update(region=region,timezone=zone,authorized='authorized' in form,enabled='yandex' in form and 'authorized' in form)
    save(c); return RedirectResponse('/',303)
@app.get('/',response_class=HTMLResponse)
def home(channel: str='', images: bool=False):
    c=settings(); y=c['sources']['yandex']; ch,rows=store.snapshot(); allowed=enabled(); ch=[r for r in ch if r[1] in allowed]; rows=[r for r in rows if r[0] in {v[0] for v in ch}]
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
    <section><h2>Источники и расписание</h2><form action="/settings" method="post"><label><input type="checkbox" name="demo" {checked(c['sources']['demo']['enabled'])}> Демо (синтетические данные)</label><label><input type="checkbox" name="yandex" {checked(y['enabled'])}> Яндекс — экспериментальный модуль</label><p class="notice">Полный каталог и исходная HTML-разметка не проверены. <a href="https://yandex.ru/legal/tv_termsofuse/ru/">Условия использования</a>.</p><label><input type="checkbox" name="authorized" {checked(y['authorized'])}> Подтверждаю наличие необходимого разрешения на использование данных Яндекса</label><label>Регион Яндекса <input name="region" value="{esc(y['region'])}"></label><label>Часовой пояс Яндекса <input name="zone" value="{esc(y['timezone'])}"></label><label>Дней вперёд (включая сегодня) <input name="days" type="number" min="1" max="14" value="{c['days_forward']}"></label><label>Интервал, часов <input name="interval" type="number" min="1" max="168" value="{c['interval_hours']}"></label><button>Сохранить настройки</button></form></section>
    <section><h2>Телепрограмма {logo}</h2><form method="get"><select name="channel">{options}</select> <label><input type="checkbox" name="images" value="true" {"checked" if images else ""}> Показать внешние изображения (браузер обращается к их хостам)</label><button>Показать</button></form><p><small>Время UTC · ID: {esc(selected)}</small></p><table><tr><th>Начало</th><th>Передача</th></tr>{events}</table></section><section><h2>Журнал последнего запуска</h2><pre>{esc(messages or 'Нет сообщений')}</pre></section></main></body></html>'''
