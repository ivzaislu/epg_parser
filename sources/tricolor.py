"""Experimental adapter based on the observed getProgram JSON schema.

No browser cookies, private credentials, redirects or anti-bot circumvention.
Network use requires explicit permission and robots.txt approval.
"""
import json
import logging
import hashlib
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser
from zoneinfo import ZoneInfo
import httpx
from core.images import image_url
from core.text_entities import decode_entities
from core.models import Channel, Programme, StopSource, ScheduleUnavailable, ScheduleNotPublished

HOST='https://www.tricolor.ru'
ENDPOINT=HOST+'/local/api/program/getProgram/'
AGENT='ModularEPG/'+(Path(__file__).resolve().parents[1]/'VERSION').read_text().strip()
PAGE_SIZE=12  # Observed in the browser capture, not an assumed larger limit.
MAX_PAGES=50
MAX_BYTES=5*1024*1024
ZONE=ZoneInfo('Europe/Moscow')
log=logging.getLogger(__name__)
CONFLICT=object()
SOURCE_META={
    'title':'Триколор — экспериментальный модуль',
    'description':'Групповая телепрограмма JSON. Разрешение на автоматизированное получение и хранение должно быть подтверждено.',
    'requires_authorization':True,
    'defaults':{'enabled':False,'authorized':False,'timezone':'Europe/Moscow','delay':3,'picons_authorized':False,'auto_picons':False},
    'fields':{
        'authorized':{'label':'Есть разрешение на автоматизированное получение и хранение EPG','type':'bool'},
        'delay':{'label':'Пауза между запросами, сек.','type':'int','min':2,'max':60},
        'picons_authorized':{'label':'Есть права на загрузку и локальное хранение пиконов','type':'bool'},
        'auto_picons':{'label':'Автоматически загружать отсутствующие пиконы при сборе EPG','type':'bool'},
    },
}

def integer(value,label,maximum=4102444800):
    if type(value) is int:
        n=value
    elif isinstance(value,str) and re.fullmatch(r'[0-9]{1,10}',value):
        n=int(value)
    else:
        raise ValueError('Invalid '+label)
    if not 0<=n<=maximum: raise ValueError('Invalid '+label)
    return n

def text_field(value,label,max_length=10000,required=False,*,entities=False):
    if not isinstance(value,str) or len(value)>max_length:
        raise ValueError('Invalid '+label)
    value=(decode_entities(value) if entities else value).strip()
    if required and not value: raise ValueError('Empty '+label)
    return value

def broadcast_bounds(day):
    start=datetime.combine(day,datetime.min.time(),ZONE)+timedelta(hours=5)
    return start.astimezone(timezone.utc),(start+timedelta(days=1)).astimezone(timezone.utc)

def payload_bounds(payload):
    if not isinstance(payload,dict): raise ValueError('Invalid JSON root')
    return (integer(payload.get('dayStartTime'),'dayStartTime'),
            integer(payload.get('dayEndTime'),'dayEndTime'))

def expected_bounds(day):
    return tuple(int(dt.timestamp()) for dt in broadcast_bounds(day))

def channel_key(mds_id,slug):
    # mds_id is not unique in the observed live catalogue. Always include the
    # channel code, even when today's page contains no collision.
    key=mds_id+'_'+slug
    if len(key)>100:
        key=mds_id+'_'+hashlib.sha256(slug.encode('ascii')).hexdigest()
    return key

def merge_channel(found,cid,entry):
    if cid not in found:
        found[cid]=entry
        return
    old,previous=found[cid]
    ch,raw=entry
    if old!=ch or previous is CONFLICT or raw is CONFLICT or previous!=raw:
        log.warning('Tricolor conflicting repeated channel key %s; schedule quarantined',cid)
        found[cid]=(old,CONFLICT)
    else:
        log.info('Tricolor identical duplicate %s ignored',cid)

def parse_page(payload,day):
    actual=payload_bounds(payload)
    expected=expected_bounds(day)
    if actual!=expected:
        raise ValueError(f'Unexpected broadcast-day bounds; refusing date shift: expected={expected}, received={actual}')
    total=integer(payload.get('total'),'total',PAGE_SIZE*MAX_PAGES)
    more=payload.get('isShowMore'); empty=payload.get('notResult')
    if type(more) is not bool or type(empty) is not bool: raise ValueError('Invalid pagination flags')
    raw=payload.get('channels')
    if not isinstance(raw,list) or len(raw)>PAGE_SIZE: raise ValueError('Invalid channel list')
    if empty and (raw or more or total): raise ValueError('Inconsistent empty response')
    if not raw and (more or total): raise ValueError('Empty page in nonempty catalogue')
    channels={}
    for row in raw:
        if not isinstance(row,dict): raise ValueError('Invalid channel row')
        mds_id=str(integer(row.get('mds_id'),'channel ID'))
        name=text_field(row.get('name'),'channel name',300,True,entities=True)
        path=text_field(row.get('link'),'channel link',1024)
        p=urlsplit(urljoin(HOST,path))
        if p.scheme!='https' or p.netloc!='www.tricolor.ru' or p.query or p.fragment or not re.fullmatch(r'/channels/[a-zA-Z0-9_-]+/?',p.path):
            raise ValueError('Invalid channel link')
        slug=p.path.rstrip('/').rsplit('/',1)[-1]
        cid=channel_key(mds_id,slug)
        logo=image_url(row.get('logo'),HOST)
        if logo and urlsplit(logo).netloc!='www.tricolor.ru': logo=''
        ch=Channel(cid,name,HOST+p.path.rstrip('/')+'/',logo,True)
        merge_channel(channels,cid,(ch,row.get('programs')))
    return channels,total,more,len(raw)

def parse_programmes(raw,day):
    if raw is CONFLICT: raise ValueError('Conflicting duplicate channel records; previous schedule preserved')
    if not isinstance(raw,list) or len(raw)>2000: raise ValueError('Invalid programmes list')
    if not raw: raise ScheduleNotPublished('No programmes in channel response')
    start,end=broadcast_bounds(day)
    events=[]
    for row in raw:
        if not isinstance(row,dict): raise ValueError('Invalid programme')
        title=text_field(row.get('name'),'programme title',1000,True,entities=True)
        desc=text_field(row.get('description',''),'description',20000,entities=True)
        a=datetime.fromtimestamp(integer(row.get('timeStart'),'timeStart'),timezone.utc)
        b=datetime.fromtimestamp(integer(row.get('timeEnd'),'timeEnd'),timezone.utc)
        if b<=a or b<=start or a>=end or a<start-timedelta(days=1) or b>end+timedelta(days=1):
            raise ValueError('Programme outside expected broadcast day or invalid interval')
        events.append(Programme(a,title,b,description=desc))
    for a,b in zip(events,events[1:]):
        if a.start>=b.start or a.stop>b.start: raise ValueError('Duplicate, unordered or overlapping programmes')
    return events

class Source:
    grouped=True
    def __init__(self,config,client=None):
        if config.get('authorized') is not True: raise StopSource('Permission to reuse Tricolor EPG has not been confirmed')
        if config.get('timezone')!='Europe/Moscow':
            raise ValueError('Only the observed Moscow broadcast-day convention is supported')
        self.delay=max(2,float(config.get('delay',3)))
        self.last=0.0
        self.client=client or httpx.Client(timeout=30,follow_redirects=False,trust_env=False,headers={'User-Agent':AGENT,'Accept-Encoding':'identity'})
        self.robots=None
        self.cache={}
        # Prefer the previously observed end-date convention, learn only from validated pages.
        self.date_offset=1
        self.cancelled=lambda:False
        self.candidate_count=0
        self.last_channel_name=''
        self.last_channel_logo=''
    def close(self):
        self.client.close()
    def _read(self,url,params=None):
        if self.cancelled(): raise StopSource('Collection stopped')
        time.sleep(max(0,self.delay-(time.monotonic()-self.last)))
        if self.cancelled(): raise StopSource('Collection stopped')
        self.last=time.monotonic()
        try:
            with self.client.stream('GET',url,params=params) as r:
                if r.status_code!=200: raise StopSource(f'HTTP {r.status_code}: stopping Tricolor (no bypass)')
                if r.headers.get('content-encoding','identity').lower() not in ('','identity'):
                    raise StopSource('Unexpected compressed response')
                if url==ENDPOINT and 'json' not in r.headers.get('content-type','').lower():
                    raise StopSource('Expected JSON; stopping Tricolor')
                data=bytearray()
                for chunk in r.iter_bytes():
                    if self.cancelled(): raise StopSource('Collection stopped')
                    data.extend(chunk)
                    if len(data)>MAX_BYTES: raise StopSource('Response size limit')
                return bytes(data)
        except httpx.HTTPError as exc: raise StopSource('Tricolor network error') from exc
    def _page(self,day,number):
        if self.robots is None:
            data=self._read(HOST+'/robots.txt')
            try: text=data.decode('utf-8-sig')
            except UnicodeError as exc: raise StopSource('Cannot verify robots.txt') from exc
            if not re.search(r'(?im)^\s*user-agent\s*:',text):
                raise StopSource('Cannot verify robots.txt')
            self.robots=RobotFileParser()
            self.robots.parse(text.splitlines())
            self.delay=max(self.delay,self.robots.crawl_delay(AGENT) or 0)
        def request_page(offset):
            params={'pageNum':number,'pageSize':PAGE_SIZE,'day':(day+timedelta(days=offset)).isoformat()}
            url=str(httpx.URL(ENDPOINT,params=params))
            if not self.robots.can_fetch(AGENT,url):
                raise StopSource('robots.txt disallows Tricolor programme API')
            return json.loads(self._read(ENDPOINT,params))
        try:
            offset=self.date_offset
            payload=request_page(offset)
            actual=payload_bounds(payload)
            if actual==expected_bounds(day):
                return parse_page(payload,day)
            # On the first page only, an exact adjacent broadcast day can
            # indicate the other documented/observed date convention.
            # Discard this page; never relabel its programme timestamps.
            adjacent=day+timedelta(days=1 if offset==1 else -1)
            if number==1 and actual==expected_bounds(adjacent):
                parse_page(payload,adjacent)  # malformed data is not a date negotiation
                other=1-offset
                log.info('Tricolor date convention: day=%s offset=%d returned adjacent day=%s; checking offset=%d',day,offset,adjacent,other)
                result=parse_page(request_page(other),day)
                self.date_offset=other
                log.info('Tricolor date convention confirmed: day=%s offset=%d',day,other)
                return result
            # Any other mismatch, including later pagination pages, is fatal.
            return parse_page(payload,day)
        except (ValueError,TypeError,OverflowError,OSError) as exc:
            raise StopSource(f'Unrecognized Tricolor JSON: {exc}') from exc
    def _day(self,day):
        if day in self.cache: return self.cache[day]
        found={}; total=None; raw_count=0; page_keys=set()
        for number in range(1,MAX_PAGES+1):
            page,n,more,count=self._page(day,number)
            if total is None: total=n
            if n!=total:
                raise StopSource('Inconsistent Tricolor pagination total')
            signature=tuple(sorted(page))
            if signature and signature in page_keys:
                raise StopSource('Repeated Tricolor page; incomplete catalogue')
            page_keys.add(signature)
            raw_count+=count
            for cid,entry in page.items():
                merge_channel(found,cid,entry)
            log.info('Tricolor day=%s page=%d rows=%d/%d unique=%d',day,number,raw_count,total,len(found))
            if raw_count>total or (more and raw_count>=total):
                raise StopSource('Inconsistent Tricolor pagination count')
            if not more:
                if raw_count!=total: raise StopSource('Tricolor catalogue row count mismatch')
                log.info('Tricolor day=%s complete: %d rows, %d distinct channel keys, %d conflicts',day,raw_count,len(found),sum(raw is CONFLICT for _,raw in found.values()))
                self.cache[day]=found
                return found
        raise StopSource('Tricolor pagination limit reached')
    def channels(self):
        today=datetime.now(ZONE).date()
        rows=self._day(today)
        if not rows: raise StopSource('Empty Tricolor catalogue')
        self.candidate_count=len(rows)
        return [ch for ch,_ in rows.values()]
    def schedule(self,channel,day):
        self.last_channel_name='';self.last_channel_logo=''
        row=self._day(day).get(channel.id)
        if row is None: raise ScheduleUnavailable('Channel absent from this broadcast day')
        ch,raw=row
        self.last_channel_name=ch.name;self.last_channel_logo=ch.logo
        return parse_programmes(raw,day)
