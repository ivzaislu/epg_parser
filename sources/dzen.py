"""Experimental public HTML adapter based on the uploaded browser capture.
Only the observed first catalogue page and individual channel links are used.
HTTP mode never follows redirects. Optional browser mode uses ordinary guest navigation only.
"""
import json,logging,re,time
from datetime import datetime,timedelta,timezone,date
from pathlib import Path
from urllib.parse import urlsplit, urljoin, unquote
from urllib.robotparser import RobotFileParser
from zoneinfo import ZoneInfo
import httpx
from bs4 import BeautifulSoup
from core.models import Channel,Programme,StopSource,ScheduleUnavailable,ScheduleNotPublished
from core.http_body import read_body

HOST='https://dzen.ru'
IMAGE_HOST='avatars.dzeninfra.ru'
AGENT='ModularEPG/'+(Path(__file__).resolve().parents[1]/'VERSION').read_text().strip()
MAX_BYTES=5*1024*1024
SLUG=re.compile(r'[a-z0-9][a-z0-9-]{0,159}')
ID=re.compile(r'[0-9]{1,12}')
MARKER=re.compile(r'"tv_guide"\s*:\s*(?=\{)')
log=logging.getLogger(__name__)
SOURCE_META={
    'title':'Дзен — экспериментальный модуль',
    'description':'Структурированные данные публичных страниц. Пока только первая страница каталога; полный каталог не подтверждён.',
    'requires_authorization':True,
    'defaults':{'enabled':False,'authorized':False,'timezone':'Europe/Moscow','region':'moscow','delay':3,
                'test_channel_limit':5,'browser_mode':False,'picons_authorized':False,'auto_picons':False},
    'fields':{
        'authorized':{'label':'Есть разрешение на автоматизированное получение и хранение EPG','type':'bool'},
        'region':{'label':'Город (подтверждена только Москва: moscow)','type':'text'},
        'browser_mode':{'label':'Chromium (экспериментальный гостевой режим; отдельный образ)','type':'bool'},
        'delay':{'label':'Пауза между запросами, сек.','type':'int','min':2,'max':60},
        'test_channel_limit':{'label':'Каналов за один запуск (первая страница)','type':'int','min':1,'max':24},
        'picons_authorized':{'label':'Есть права на загрузку и локальное хранение пиконов','type':'bool'},
        'auto_picons':{'label':'Автоматически загружать отсутствующие пиконы при сборе EPG','type':'bool'},
    },
}

def text(value,maxlen=20000,required=False):
    if not isinstance(value,str) or len(value)>maxlen or (required and not value.strip()):
        raise ValueError('Invalid text field')
    return value.strip()

def extract_guide(html,city,day=None):
    if not isinstance(html,str) or len(html.encode('utf-8'))>MAX_BYTES: raise ValueError('HTML size limit')
    found=[]
    for script in BeautifulSoup(html,'html.parser').find_all('script'):
        raw=script.string or ''
        for m in MARKER.finditer(raw):
            try: value,_=json.JSONDecoder().raw_decode(raw,m.end())
            except ValueError: continue
            if isinstance(value,dict) and {'city','date','data_available'}<=value.keys():
                found.append(value)
    if len(found)!=1: raise ValueError('Expected exactly one tv_guide object')
    g=found[0]
    if g['city']!=city: raise ValueError('Unexpected city')
    actual=date.fromisoformat(g['date'])
    if day is not None and actual!=day: raise ValueError('Unexpected schedule date')
    bounds=g['data_available']
    if not isinstance(bounds,dict): raise ValueError('Invalid available dates')
    a,b=date.fromisoformat(bounds['from']),date.fromisoformat(bounds['to'])
    if not a<=actual<=b: raise ValueError('Schedule date outside advertised range')
    return g

def artwork(raw,alias):
    if not isinstance(raw,dict) or raw.get('namespace')!='tv-guide': return ''
    group=raw.get('group_id',''); name=raw.get('name','')
    if not isinstance(group,str) or not re.fullmatch(r'[0-9]{1,16}',group): return ''
    if not isinstance(name,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',name): return ''
    if alias not in ('96x96','320x180'): return ''
    return f'https://{IMAGE_HOST}/get-tv-guide/{group}/{name}/{alias}'

def channel_record(raw,city):
    if not isinstance(raw,dict): raise ValueError('Invalid channel')
    cid=raw.get('id'); slug=raw.get('url_part')
    if not isinstance(cid,str) or not ID.fullmatch(cid) or not isinstance(slug,str) or not SLUG.fullmatch(slug):
        raise ValueError('Invalid channel ID or slug')
    path=f'/tv/{city}/channel/{slug}'
    url=raw.get('url')
    if not isinstance(url,str) or not (url==path or re.fullmatch(re.escape(path)+r'/(?:yesterday|tomorrow|\d{4}-\d{2}-\d{2})',url)):
        raise ValueError('Channel URL does not match city or slug')
    return Channel(cid,text(raw.get('display_name'),300,True),HOST+path,artwork(raw.get('icon'),'96x96'),True)

def parse_catalogue(g,city):
    index=g.get('index')
    if not isinstance(index,dict): raise ValueError('Expected catalogue, not a channel')
    raw=index.get('channels'); pages=index.get('page_count')
    if not isinstance(raw,list) or not 1<=len(raw)<=24 or type(pages) is not int or not 1<=pages<=100:
        raise ValueError('Invalid catalogue page')
    channels=[channel_record(r,city) for r in raw]
    if len({c.id for c in channels})!=len(channels) or len({c.url for c in channels})!=len(channels):
        raise ValueError('Ambiguous channel identity')
    return channels,pages

def timestamp(value):
    if type(value) is not int or not 0<=value<=4102444800000: raise ValueError('Invalid millisecond timestamp')
    return datetime(1970,1,1,tzinfo=timezone.utc)+timedelta(milliseconds=value)

def parse_schedule(g,channel,day,zone,city):
    raw=g.get('channel')
    actual=channel_record(raw,city)
    if actual.id!=channel.id or actual.url!=channel.url: raise ValueError('Channel identity mismatch')
    rows=raw.get('events')
    if not isinstance(rows,list) or len(rows)>2000: raise ValueError('Invalid event list')
    if not rows: raise ScheduleNotPublished('No events on channel page')
    start=datetime.combine(day,datetime.min.time(),zone)+timedelta(hours=5)
    end=start+timedelta(days=1)
    events=[]
    for row in rows:
        if not isinstance(row,dict): raise ValueError('Invalid event')
        a,b=timestamp(row.get('start')),timestamp(row.get('stop'))
        if b<=a or b<=start or a>=end or a<start-timedelta(days=1) or b>end+timedelta(days=1):
            raise ValueError('Event outside expected broadcast day')
        title=row.get('title'); desc=row.get('description') or {}; series=row.get('series_info') or {}
        if not all(isinstance(x,dict) for x in (title,desc,series)): raise ValueError('Invalid event metadata')
        description=text(desc.get('full',''))
        extra=text(series.get('description',''))
        if extra and extra!=description: description=(description+'\n'+extra).strip()
        events.append(Programme(a,text(title.get('display_name'),1000,True),b,description=description,
                                subtitle=text(series.get('title',''),1000),image=artwork(row.get('cover_image'),'320x180')))
    for a,b in zip(events,events[1:]):
        if a.start>=b.start or a.stop>b.start: raise ValueError('Duplicate, unordered or overlapping events')
    return actual,events

def redirect_summary(url,location):
    """Describe a redirect without following it or logging credentials/tokens."""
    if not location: return 'Location missing'
    if len(location)>8192 or any(ord(c)<32 or ord(c)==127 for c in location):
        return 'Invalid Location'
    try:
        p=urlsplit(urljoin(url,location))
        if p.scheme not in ('http','https') or not p.hostname or p.username is not None or p.password is not None:
            return 'Unexpected Location scheme or credentials; hidden'
        host=p.hostname
        if not re.fullmatch(r'[A-Za-z0-9.-]{1,253}',host):
            return 'Invalid Location host'
        # Show only known TV paths and conventional public challenge/auth
        # labels. Never print arbitrary paths, query strings or fragments.
        path=unquote(p.path)
        labels=set(re.split(r'[^a-z0-9]+',(host+' '+path).lower()))
        if labels & {'captcha','smartcaptcha','showcaptcha','challenge','checkcaptcha','verify','verification'}:
            kind='challenge'
        elif labels & {'login','signin','sign','auth','oauth','passport','sso','authorize'}:
            kind='authentication'
        elif p.scheme=='https' and p.netloc=='dzen.ru' and re.fullmatch(r'/tv/[a-z0-9-]{1,160}(?:/channel/[a-z0-9-]{1,160}(?:/(?:yesterday|tomorrow|\d{4}-\d{2}-\d{2}))?)?/?',p.path):
            kind='TV path '+p.path
        elif p.scheme=='https' and p.netloc=='dzen.ru':
            kind='other same-site path (hidden)'
        else:
            kind='external or noncanonical origin'
        return f'Location host={host}; {kind}; query={"present" if p.query else "absent"}'
    except (ValueError,TypeError):
        return 'Invalid Location'

class Source:
    all_channels=False
    def __init__(self,cfg,client=None):
        if cfg.get('authorized') is not True: raise StopSource('Permission to reuse Dzen EPG has not been confirmed')
        self.region=cfg['region']
        if not isinstance(self.region,str) or not SLUG.fullmatch(self.region): raise ValueError('Invalid city slug')
        self.zone=ZoneInfo(cfg['timezone'])
        self.browser_mode=cfg.get('browser_mode') is True
        if self.browser_mode and (self.region!='moscow' or cfg['timezone']!='Europe/Moscow'):
            raise StopSource('Browser mode supports only Moscow / Europe/Moscow')
        self.browser=None
        self.cancelled=lambda:False
        self.reference_day=None
        self.available_days=None
        self.delay=max(2,float(cfg.get('delay',3)))
        self.last=0.0
        self.test_channel_limit=cfg.get('test_channel_limit',5)
        if type(self.test_channel_limit) is not int or not 1<=self.test_channel_limit<=24: raise ValueError('Invalid channel limit')
        self.client=client or httpx.Client(timeout=30,follow_redirects=False,trust_env=False,
                        headers={'User-Agent':AGENT,'Accept-Encoding':'gzip, deflate'})
        self.robots=None
        self.candidate_count=0
        self.last_channel_name='';self.last_channel_logo=''
    def close(self):
        try:
            if self.browser is not None: self.browser.close()
        finally: self.client.close()
    def _read(self,url,robots=False):
        time.sleep(max(0,self.delay-(time.monotonic()-self.last)))
        self.last=time.monotonic()
        try:
            with self.client.stream('GET',url) as r:
                if r.status_code==404 and not robots: raise ScheduleUnavailable('HTTP 404: unavailable page')
                if 300<=r.status_code<400:
                    detail=redirect_summary(url,r.headers.get('location'))
                    raise StopSource(f'Dzen HTTP {r.status_code}: {detail}; redirect not followed')
                if r.status_code!=200: raise StopSource(f'Dzen HTTP {r.status_code}: stopping source (no bypass)')
                if not robots and 'text/html' not in r.headers.get('content-type','').lower(): raise StopSource('Expected HTML')
                encoding=r.headers.get('content-encoding','identity')
                log.info('Dzen response: Content-Encoding=%s',encoding[:80])
                try: data=read_body(r,256*1024 if robots else MAX_BYTES,allow_plain_robots=robots)
                except ValueError as exc: raise StopSource(f'Dzen response: {exc}') from exc
                try: return data.decode('utf-8-sig')
                except UnicodeError as exc: raise StopSource('Invalid UTF-8') from exc
        except httpx.HTTPError as exc: raise StopSource('Dzen network error') from exc
    def _get(self,url):
        if self.robots is None:
            raw=self._read(HOST+'/robots.txt',robots=True)
            if not re.search(r'(?im)^\s*user-agent\s*:',raw): raise StopSource('Cannot verify Dzen robots.txt')
            self.robots=RobotFileParser();self.robots.parse(raw.splitlines())
            self.delay=max(self.delay,self.robots.crawl_delay(AGENT) or 0)
        if not self.robots.can_fetch(AGENT,url): raise StopSource('robots.txt disallows Dzen page')
        if not self.browser_mode: return self._read(url)
        if self.cancelled(): raise StopSource('Dzen collection cancelled')
        if self.browser is None:
            from sources.dzen_browser import Browser
            self.browser=Browser()
            self.delay=max(self.delay,self.robots.crawl_delay(self.browser.agent) or 0)
        if not self.robots.can_fetch(self.browser.agent,url): raise StopSource('robots.txt disallows browser access')
        time.sleep(max(0,self.delay-(time.monotonic()-self.last)))
        try: return self.browser.get(url,cancelled=self.cancelled)
        finally: self.last=time.monotonic()
    def collection_candidates(self):
        try:
            g=extract_guide(self._get(f'{HOST}/tv/{self.region}'),self.region)
            now=datetime.now(self.zone)
            day=date.fromisoformat(g['date'])
            valid={now.date()}
            if now.hour<6: valid.add(now.date()-timedelta(days=1))
            if day not in valid: raise ValueError('Unexpected current broadcast date')
            self.reference_day=day
            self.available_days=(date.fromisoformat(g['data_available']['from']),date.fromisoformat(g['data_available']['to']))
            channels,pages=parse_catalogue(g,self.region)
        except (ValueError,TypeError,KeyError) as exc: raise StopSource(f'Unrecognized Dzen catalogue: {exc}') from exc
        self.candidate_count=len(channels)
        log.info('Dzen catalogue: %d observed channels, page_count=%d; first page only',len(channels),pages)
        return channels
    def channels(self): return self.collection_candidates()[:self.test_channel_limit]
    def schedule(self,channel,day):
        self.last_channel_name='';self.last_channel_logo=''
        p=urlsplit(channel.url)
        if p.scheme!='https' or p.netloc!='dzen.ru' or p.query or p.fragment or not re.fullmatch(r'/tv/'+re.escape(self.region)+r'/channel/[a-z0-9][a-z0-9-]{0,159}',p.path):
            raise ValueError('Invalid channel URL')
        if self.available_days and not self.available_days[0]<=day<=self.available_days[1]:
            raise ScheduleNotPublished('Outside advertised Dzen date range')
        today=self.reference_day or datetime.now(self.zone).date()
        delta=(day-today).days
        # These link forms occur in the captured date navigation.
        suffix={-1:'/yesterday',0:'',1:'/tomorrow'}.get(delta,'/'+day.isoformat())
        html=self._get(channel.url+suffix)
        try:
            g=extract_guide(html,self.region,day)
            actual,events=parse_schedule(g,channel,day,self.zone,self.region)
        except ScheduleNotPublished: raise
        except (TypeError,KeyError,ValueError) as exc: raise StopSource('Unrecognized Dzen schedule or date; stopping source') from exc
        self.last_channel_name=actual.name;self.last_channel_logo=actual.logo
        return events
