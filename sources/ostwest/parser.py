"""Experimental parser of the published weekly OstWest programme.

Field labels and heading hierarchy are observed in the public page.
A deployment log confirms a successful live collection on 2026-12-14.
The broadcast timezone still needs independent verification.
Fail closed on unexpected structure; never guess dates.
"""
import json
import re
from datetime import datetime,timedelta,timezone
from pathlib import Path
from zoneinfo import ZoneInfo
from bs4 import BeautifulSoup
from core.http_source import HTTPSource
from core.models import Channel,Programme,StopSource,ScheduleUnavailable,ScheduleNotPublished

SOURCE_META=json.loads(Path(__file__).with_name('source.json').read_text(encoding='utf-8'))
HOST=SOURCE_META['host']
URL=SOURCE_META['schedule_url']
AGENT='ModularEPG/'+(Path(__file__).resolve().parents[2]/'VERSION').read_text().strip()
MAX_BYTES=5*1024*1024
MAX_EVENTS=1000
LABELS=('Дата','Время','Жанр','Номер серии','Название фильма','Год','Актеры','Актёры','Возраст','Краткое содержание')
FIELD=re.compile(r'^('+'|'.join(map(re.escape,LABELS))+r')\s*:\s*(.*)$')
WEEKDAYS=('понедельник','вторник','среда','четверг','пятница','суббота','воскресенье')
MONTHS=('января','февраля','марта','апреля','мая','июня','июля','августа','сентября','октября','ноября','декабря')
DAY_HEADING=re.compile(r'^('+'|'.join(WEEKDAYS)+r'),\s*(\d{1,2})\s+('+'|'.join(MONTHS)+r')$',re.I)


def local_stamp(value,zone):
    # A nonexistent spring time or ambiguous fall time must not silently
    # become a different broadcast. Explicitly refuse that timestamp.
    choices=set()
    for fold in (0,1):
        instant=value.replace(tzinfo=zone,fold=fold).astimezone(timezone.utc)
        if instant.astimezone(zone).replace(tzinfo=None)==value:
            choices.add(instant)
    if len(choices)!=1: raise ValueError('Ambiguous or nonexistent broadcast time')
    return choices.pop()


def parse_fields(strings):
    fields={}; current=None
    for value in strings:
        value=' '.join(value.split())
        if not value: continue
        match=FIELD.fullmatch(value)
        if match:
            current=match[1]
            if current in fields: raise ValueError('Repeated programme field')
            fields[current]=match[2]
        elif current is not None:
            # Visible next-row clock and its "Подробнее" control are
            # outside metadata; do not attach them to a description.
            if re.fullmatch(r'\d{1,2}:\d{2}',value) or value=='Подробнее':
                current=None
                continue
            fields[current]=(fields[current]+' '+value).strip()
    if any(len(v)>20000 for v in fields.values()): raise ValueError('Programme field too long')
    return fields


def parse_html(raw,zone):
    soup=BeautifulSoup(raw,'html.parser')
    # Traverse document order rather than relying on unverified CSS classes.
    # Headings are visible in the official page's rendered representation.
    for tag in soup(['script','style','noscript','template','svg','footer','nav','header']):
        tag.decompose()
    sections={}; day=None; title=None; strings=[]
    def finish():
        if title is None: return
        fields=parse_fields(strings)
        if not fields: raise ValueError('Programme without metadata')
        if not all(fields.get(k) for k in ('Дата','Время','Название фильма')):
            raise ValueError('Incomplete programme metadata')
        if not re.fullmatch(r'\d{2}\.\d{2}\.\d{4}',fields['Дата']) or not re.fullmatch(r'\d{2}:\d{2}(?::\d{2})?',fields['Время']):
            raise ValueError('Invalid programme date or time')
        clock=fields['Время']
        stamp=datetime.strptime(fields['Дата']+' '+clock, '%d.%m.%Y %H:%M:%S' if len(clock)==8 else '%d.%m.%Y %H:%M')
        if (stamp.weekday(),stamp.day,stamp.month)!=day:
            raise ValueError('Programme date disagrees with day heading')
        label=fields['Название фильма']
        if len(label)>1000 or len(title)>1000: raise ValueError('Programme title too long')
        if ' '.join(title.split()).casefold()!=' '.join(label.split()).casefold():
            raise ValueError('Programme title disagrees with metadata')
        desc=fields.get('Краткое содержание','')
        # The existing Programme model has no year/cast fields.
        # Keep explicitly published values in the description.
        extra=[]
        for field in ('Год','Актеры','Актёры'):
            if fields.get(field): extra.append(field+': '+fields[field])
        desc='\n'.join(filter(None,[desc,*extra]))
        event=Programme(local_stamp(stamp,zone),label,description=desc,
                        category=fields.get('Жанр',''),episode=fields.get('Номер серии',''),
                        rating=fields.get('Возраст',''))
        sections.setdefault(stamp.date(),[]).append(event)

    # Walk text nodes, treating each h2/h4 as one heading even with
    # nested inline markup. Ignore unrelated sections.
    for node in soup.descendants:
        if getattr(node,'name',None) in ('h2','h4'):
            heading=node.get_text(' ',strip=True)
            if node.name=='h2':
                finish();title=None;strings=[]
                m=DAY_HEADING.fullmatch(heading)
                day=(WEEKDAYS.index(m[1].casefold()),int(m[2]),MONTHS.index(m[3].casefold())+1) if m else None
            elif day is not None:
                finish();title=heading;strings=[]
        elif isinstance(node,str) and title is not None and not node.find_parent(['h2','h4']):
            strings.append(str(node))
    finish()
    if not sections or sum(map(len,sections.values()))>MAX_EVENTS or len(sections)>7:
        raise ValueError('Missing or oversized weekly schedule')
    days=sorted(sections)
    if any(b-a!=timedelta(days=1) for a,b in zip(days,days[1:])):
        raise ValueError('Nonconsecutive published dates')
    from dataclasses import replace
    complete={}
    for day,events in sorted(sections.items()):
        # Strict order and no duplicate start times. Reject partial days
        # rather than overwrite a previously collected full schedule.
        if any(a.start>=b.start for a,b in zip(events,events[1:])):
            raise ValueError('Unordered or duplicate programme time')
        first=events[0].start.astimezone(zone)
        last=events[-1].start.astimezone(zone)
        if len(events)<2 or first.hour>3 or last.hour<20:
            continue
        following=sections.get(day+timedelta(days=1),[])
        next_start=following[0].start if following else None
        if next_start and next_start-events[-1].start>timedelta(hours=6):
            next_start=None
        ends=[e.start for e in events[1:]]+[next_start]
        if any(stop is not None and stop<=e.start for e,stop in zip(events,ends)):
            raise ValueError('Invalid programme boundary')
        complete[day]=[replace(e,stop=stop) for e,stop in zip(events,ends)]
    if not complete: raise ValueError('No complete programme days')
    # The observed final day can contain just the midnight boundary of
    # the weekly publication. It is not a full daily schedule. Treat only
    # this narrow edge pattern as a publication limit, not a parser error.
    # An incomplete middle day or a non-midnight tail remains unavailable.
    boundary=set()
    tail=days[-1]
    if (len(sections[tail])==1 and tail-timedelta(days=1) in complete
            and sections[tail][0].start.astimezone(zone).strftime('%H:%M:%S')=='00:00:00'):
        boundary.add(tail)
    return complete,set(sections),boundary


class Source(HTTPSource):
    def __init__(self,config,client=None):
        self.zone=ZoneInfo(config['timezone'])
        self.init_http(HOST,AGENT,max(2,float(config.get('delay',3))),client)
        self.cache=None
        self.published=set()
        self.boundary=set()

    def channels(self):
        return [Channel('1','OstWest',URL,name_verified=True)]

    def _robots_text(self,url):
        try: return self.response(url,limit=256*1024).content.decode('utf-8-sig')
        except UnicodeError as exc: raise StopSource('Cannot verify OstWest robots.txt') from exc

    def schedule(self,channel,day):
        if channel.id!='1': raise ValueError('Unknown OstWest channel')
        if self.cache is None:
            self.require_allowed(URL,self._robots_text)
            raw=self.response(URL,limit=MAX_BYTES,expected_type='text/html').content
            try:
                self.cache,self.published,self.boundary=parse_html(raw,self.zone)
                today=datetime.now(self.zone).date()
                if max(self.published)<today-timedelta(days=1) or min(self.published)>today+timedelta(days=7):
                    raise ValueError('Stale or unexpected weekly schedule')
            except (ValueError,TypeError,OverflowError) as exc:
                self.cache=None
                raise StopSource(f'Unrecognized OstWest schedule: {exc}') from exc
        if day in self.cache: return self.cache[day]
        if day in self.boundary: raise ScheduleNotPublished('OstWest: only the midnight boundary of the published week; cached schedule preserved')
        if day in self.published: raise ScheduleUnavailable('OstWest day appears incomplete; cached schedule preserved')
        raise ScheduleNotPublished('OstWest date not present in the published week')
