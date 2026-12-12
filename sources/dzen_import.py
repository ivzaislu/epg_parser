"""Offline inspection/import of user-provided Dzen HAR responses.

No network calls, cookies, tokens, replay, or execution of scripts. The
catalogue's shortened event lists are never used as full-day schedules.
"""
import argparse
import base64
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from urllib.parse import urlsplit, parse_qs
from zoneinfo import ZoneInfo
from core.store import Store
from core.progress import collection_scope
from sources.dzen import extract_guide, parse_catalogue, parse_schedule, channel_record, MAX_BYTES

MAX_HAR=256*1024*1024
CITY='moscow'
ZONE=ZoneInfo('Europe/Moscow')
MORE='/api/web/v1/tv-guide/more'
CHANNEL_PATH=re.compile(r'/tv/moscow/channel/([a-z0-9][a-z0-9-]{0,159})(?:/(yesterday|tomorrow|\d{4}-\d{2}-\d{2}))?/?')

def content_text(response):
    c=response.get('content',{})
    raw=c.get('text')
    if not isinstance(raw,str): raise ValueError('Response body missing')
    if c.get('encoding')=='base64':
        if len(raw)>MAX_BYTES*2: raise ValueError('Encoded body too large')
        raw=base64.b64decode(raw,validate=True).decode('utf-8-sig')
    elif c.get('encoding') not in (None,''): raise ValueError('Unsupported HAR body encoding')
    if len(raw.encode('utf-8'))>MAX_BYTES: raise ValueError('Response body too large')
    return raw

def guide_day(g):
    if g.get('city')!=CITY: raise ValueError('Unexpected city')
    day=date.fromisoformat(g['date'])
    bounds=g['data_available']
    if not date.fromisoformat(bounds['from'])<=day<=date.fromisoformat(bounds['to']):
        raise ValueError('Date outside advertised range')
    return day

def complete_catalogue(pages):
    """Combine exactly all declared nonempty pages of one city/date."""
    if 1 not in pages: raise ValueError('Missing first catalogue page')
    day=guide_day(pages[1])
    first,total=parse_catalogue(pages[1],CITY)
    if set(pages)-set(range(1,total+2)): raise ValueError('Unexpected page number')
    if set(range(1,total+1))-set(pages): raise ValueError('Incomplete catalogue pagination')
    found={}; urls=set()
    for number in range(1,total+1):
        g=pages[number]
        if guide_day(g)!=day: raise ValueError('Mixed catalogue dates')
        channels,n=parse_catalogue(g,CITY)
        if n!=total or (number<total and len(channels)!=24):
            raise ValueError('Inconsistent catalogue page size or total')
        for ch in channels:
            if ch.id in found or ch.url in urls: raise ValueError('Duplicate channel across pages')
            found[ch.id]=ch; urls.add(ch.url)
    if total+1 in pages:
        terminal=pages[total+1]
        if (guide_day(terminal)!=day or terminal['index']['page_count']!=total
                or terminal['index']['channels']!=[]):
            raise ValueError('Invalid terminal page')
    return day,found,total

def inspect_har(har):
    entries=har['log']['entries']
    if not isinstance(entries,list) or len(entries)>20000: raise ValueError('Invalid HAR entries')
    groups={}; details=[]; rejected=0
    for entry in entries:
        request=entry.get('request',{}); response=entry.get('response',{})
        if request.get('method')!='GET' or response.get('status')!=200: continue
        try: p=urlsplit(request.get('url',''))
        except ValueError: continue
        if p.scheme!='https' or p.netloc!='dzen.ru' or p.fragment: continue
        match=CHANNEL_PATH.fullmatch(p.path)
        if p.path not in ('/tv/moscow','/tv/moscow/',MORE) and not match: continue
        try:
            if p.path==MORE:
                query=parse_qs(p.query,keep_blank_values=True)
                if query.get('city')!=[CITY] or len(query.get('page',[]))!=1 or len(query.get('date',[]))!=1:
                    raise ValueError('Invalid page parameters')
                number=int(query['page'][0])
                if not 2<=number<=101: raise ValueError('Invalid page number')
                if 'application/json' not in response['content'].get('mimeType','').lower(): raise ValueError('Expected JSON')
                g=json.loads(content_text(response)); day=guide_day(g)
                if query['date']!=[day.isoformat()]: raise ValueError('Date mismatch')
            else:
                if 'text/html' not in response['content'].get('mimeType','').lower(): raise ValueError('Expected HTML')
                g=extract_guide(content_text(response),CITY); day=guide_day(g)
                if match:
                    ch=channel_record(g['channel'],CITY)
                    if ch.url.rsplit('/',1)[1]!=match[1]: raise ValueError('Channel path mismatch')
                    suffix=match[2]
                    if suffix and re.fullmatch(r'\d{4}-\d{2}-\d{2}',suffix) and suffix!=day.isoformat():
                        raise ValueError('Date mismatch')
                    if suffix in ('yesterday','tomorrow') or not suffix:
                        today=date.fromisoformat(g['today'])
                        if day!=today+timedelta(days={'yesterday':-1,'tomorrow':1}.get(suffix,0)):
                            raise ValueError('Relative date mismatch')
                    details.append((ch,day,g)); continue
                number=1
            by_page=groups.setdefault(day,{})
            # Repeated captures of a page may differ in event data. Require
            # identical channel identities before replacing its snapshot.
            old=by_page.get(number)
            if old is not None:
                def identity(value):
                    return (value['index']['page_count'],[channel_record(r,CITY) for r in value['index']['channels']])
                if identity(old)!=identity(g): raise ValueError('Conflicting page capture')
            by_page[number]=g
        except (ValueError,TypeError,KeyError,AttributeError,OverflowError):
            rejected+=1
    chosen=None
    for day in sorted(groups,reverse=True):
        try: chosen=complete_catalogue(groups[day]);break
        except (ValueError,TypeError,KeyError): continue
    if chosen is None: raise ValueError('No complete catalogue in HAR')
    day,channels,total=chosen
    schedules={}; conflicts=set(); partial=0
    for ch,d,g in details:
        known=channels.get(ch.id)
        if known is None or known.url!=ch.url:
            rejected+=1; continue
        try:
            _,events=parse_schedule(g,ch,d,ZONE,CITY)
            # Do not mistake the shortened catalogue or a truncated detail
            # response for a full schedule. Preserve genuine timestamps.
            if events[-1].stop-events[0].start<timedelta(hours=22):
                partial+=1; continue
            if any(b.start-a.stop>timedelta(minutes=30) for a,b in zip(events,events[1:])):
                partial+=1; continue
            key=(ch.id,d)
            if key in conflicts: continue
            if key in schedules and schedules[key][1]!=events:
                conflicts.add(key); del schedules[key]; continue
            schedules[key]=(ch,events)
        except (ValueError,TypeError,KeyError,AttributeError,OverflowError):
            rejected+=1
    return {'date':day.isoformat(),'city':CITY,'pages':total,'channels':channels,
            'schedules':schedules,'rejected':rejected,'partial_details':partial,'conflicting_details':len(conflicts)}

def summary(result):
    return {k:v for k,v in result.items() if k not in ('channels','schedules')} | {
        'channels':len(result['channels']),'full_channel_days':len(result['schedules']),
        'programmes':sum(len(events) for _,events in result['schedules'].values())}

def apply(result,data):
    # Explicit local import only. Run with the main service stopped.
    cfg=json.loads((data/'config.json').read_text()).get('sources',{}).get('dzen',{})
    if cfg.get('authorized') is not True: raise ValueError('Confirm permission to store Dzen data in source settings first')
    if cfg.get('region','moscow')!=CITY or cfg.get('timezone','Europe/Moscow')!='Europe/Moscow':
        raise ValueError('Only Moscow capture and timezone are supported')
    scope=collection_scope({'region':CITY,'timezone':'Europe/Moscow'})
    store=Store(data/'epg.sqlite')
    saved=skipped=0
    for (cid,day),(ch,events) in sorted(result['schedules'].items()):
        # Never replace any existing day or change an existing regional scope.
        with store.db() as db:
            if (db.execute('SELECT 1 FROM programmes WHERE channel=? AND day=?',('dzen.'+cid,day.isoformat())).fetchone()
                or db.execute('SELECT 1 FROM schedule_updates WHERE channel=? AND (cache_scope IS NULL OR cache_scope<>?)',('dzen.'+cid,scope)).fetchone()
                or events[-1].stop<datetime.now(timezone.utc)-timedelta(days=2)):
                skipped+=1; continue
        store.put('dzen',ch,day,events,cache_scope=scope)
        saved+=1
    manifest={'date':result['date'],'city':CITY,'pages':result['pages'],
              'channels':[asdict(ch) for ch in result['channels'].values()]}
    with tempfile.NamedTemporaryFile(mode='w',encoding='utf-8',dir=data,delete=False) as f:
        path=Path(f.name)
        try:
            json.dump(manifest,f,ensure_ascii=False,indent=2); f.flush();os.fsync(f.fileno())
            path.replace(data/'dzen_catalogue.json')
        finally: path.unlink(missing_ok=True)
    return {'saved_channel_days':saved,'skipped_channel_days':skipped,'catalogue_file':'dzen_catalogue.json'}

def main():
    parser=argparse.ArgumentParser(description='Offline Dzen HAR validation; no requests')
    parser.add_argument('file',help='HAR path or - for stdin')
    parser.add_argument('--apply',action='store_true',help='Store validated catalogue and missing full days (stop service first)')
    args=parser.parse_args()
    try:
        if args.file=='-': raw=sys.stdin.buffer.read(MAX_HAR+1)
        else:
            with open(args.file,'rb') as f: raw=f.read(MAX_HAR+1)
        if len(raw)>MAX_HAR: raise ValueError('HAR exceeds 256 MiB')
        result=inspect_har(json.loads(raw))
        output=summary(result)
        if args.apply: output.update(apply(result,Path(os.environ.get('EPG_DATA','data'))))
        print(json.dumps(output,ensure_ascii=False,indent=2))
    except (ValueError,TypeError,KeyError,AttributeError,OSError) as exc:
        # Do not echo arbitrary capture contents, URLs or header values.
        print('HAR import failed: invalid/incomplete capture, configuration or local storage',file=sys.stderr)
        return 1
    return 0

if __name__=='__main__': raise SystemExit(main())
