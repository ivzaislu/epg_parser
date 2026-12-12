"""Experimental HTML adapter; no private API or anti-bot circumvention."""
import re
import json
from dataclasses import replace
import logging
from collections import deque
from xml.etree import ElementTree as ET
from pathlib import Path
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin, urlsplit
from core.http_source import HTTPSource
from zoneinfo import ZoneInfo
import httpx
from bs4 import BeautifulSoup
from bs4.element import Tag
from core.images import image_url
from core.models import Channel, Programme, StopSource, ChannelUnavailable, ScheduleUnavailable, ScheduleNotPublished

SOURCE_META=json.loads(Path(__file__).with_name('source.json').read_text(encoding='utf-8'))
HOST = SOURCE_META['host']
AGENT = 'ModularEPG/' + (Path(__file__).resolve().parents[2] / 'VERSION').read_text().strip()
CHANNEL = re.compile(r'^/\d+/channel/([^/]+)-(\d+)/?$')
GLOBAL_CHANNEL = re.compile(r'^/channel/([^/]+)-(\d+)/?$')
SITEMAP = SOURCE_META['sitemap_url']
MAX_SITEMAPS = 8
MAX_XML_BYTES = 5 * 1024 * 1024
log = logging.getLogger(__name__)
CLOCK = re.compile(r'(?:[01]\d|2[0-3]):[0-5]\d')

class CatalogueNotRecognized(ValueError):
    """The response was accessible but the channel list was not recognized."""


class _ParsedHTML(str):
    """Keep the original response text and its already validated DOM together."""
    def __new__(cls, text, soup):
        result = super().__new__(cls, text)
        result.soup = soup
        return result


def _as_soup(html):
    if isinstance(html, _ParsedHTML):
        return html.soup
    if isinstance(html, Tag):
        return html
    return BeautifulSoup(html, 'html.parser')


def marked_image(row, prop, base=HOST):
    node = row.find(attrs={'itemprop': prop})
    if node is None:
        return ''
    for attr in ('content', 'src', 'href'):
        value = image_url(node.get(attr), base)
        if value:
            return value
    return ''


def channel_name(html):
    """Confirmed title pattern from Moscow channel pages, not slug guessing."""
    soup=_as_soup(html)
    if not soup.title: return ''
    title=' '.join(soup.title.get_text(' ',strip=True).split())
    match=re.fullmatch(r'Канал «(.{1,160})» — программа передач онлайн в .{1,100} — Яндекс\.Телепрограмма',title)
    return match[1].strip() if match else ''


def channel_logo(html, channel, *, page_is_channel=False):
    """Use only a logo explicitly associated with the channel, not site OG art."""
    soup=_as_soup(html)
    # Only use the header selector for a directly requested channel page
    # (channel_page validates the URL and refuses redirects).
    # Observed on the live First Channel page on 2026-12-11.
    if page_is_channel:
        headers=soup.select('figure.channel-header__logo.channel-logo img.image__img')
        if headers:
            urls=set()
            for node in headers:
                url=image_url(node.get('src'),HOST)
                parts=urlsplit(url)
                if (parts.netloc=='avatars.mds.yandex.net'
                        and parts.path.startswith('/get-tv-channel-logos/')):
                    urls.add(url)
                else:
                    return ''
            return next(iter(urls)) if len(urls)==1 else ''
    urls={ch.logo for ch in discover(soup) if ch.id==channel.id and ch.logo}
    # Explicit schema.org broadcasting entities, with a matching channel URL.
    for node in soup.select('[itemscope][itemtype]'):
        if not any(t.rstrip('/').rsplit('/',1)[-1] in ('BroadcastService','TelevisionStation')
                   for t in node.get('itemtype','').split()):
            continue
        link=node.find(attrs={'itemprop':'url'})
        if link is None: continue
        target=urlsplit(urljoin(HOST,link.get('content') or link.get('href') or ''))
        m=CHANNEL.fullmatch(target.path) or GLOBAL_CHANNEL.fullmatch(target.path)
        if target.scheme=='https' and target.netloc=='tv.yandex.ru' and m and m[2]==channel.id:
            logo=marked_image(node,'logo')
            if logo: urls.add(logo)
    return next(iter(urls)) if len(urls)==1 else ''


def discover(html, base=HOST, region=None):
    out = {}
    for a in _as_soup(html).find_all('a', href=True):
        url = urlsplit(urljoin(base, a['href']))
        m = CHANNEL.fullmatch(url.path)
        if url.scheme != 'https' or url.netloc != 'tv.yandex.ru' or not m:
            continue
        if region is not None and url.path.split('/')[1] != str(region):
            continue
        label = a.get('aria-label') or a.get('title') or a.get_text(' ', strip=True)
        if not label or len(label) > 100 or CLOCK.search(label):
            label = m[1].replace('-', ' ')
        channel = Channel(m[2], label, HOST+url.path, marked_image(a, 'logo', base))
        if m[2] not in out or (channel.logo and not out[m[2]].logo):
            out[m[2]] = channel
    return list(out.values())

def parse_sitemap(xml, region):
    """Parse regional and canonical channel paths observed in the public sitemap."""
    raw = xml.encode('utf-8')
    if len(raw) > MAX_XML_BYTES or re.search(r'<!\s*(?:DOCTYPE|ENTITY)', xml, re.I):
        raise CatalogueNotRecognized('Unsupported or oversized sitemap')
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise CatalogueNotRecognized('Invalid sitemap XML') from exc
    ns = '{http://www.sitemaps.org/schemas/sitemap/0.9}'
    if root.tag not in (ns+'urlset', ns+'sitemapindex'):
        raise CatalogueNotRecognized('Unrecognized sitemap root')
    index = root.tag == ns+'sitemapindex'
    channels, children = {}, []
    for loc in root.findall(f'{ns}{"sitemap" if index else "url"}/{ns}loc'):
        value = (loc.text or '').strip()
        try:
            url = urlsplit(value)
        except ValueError:
            continue
        if url.scheme != 'https' or url.netloc != 'tv.yandex.ru' or url.query or url.fragment:
            continue
        if index:
            if url.path.endswith('.xml'):
                children.append(value)
            continue
        m = CHANNEL.fullmatch(url.path)
        if m and url.path.split('/')[1] == str(region):
            channels[m[2]] = Channel(m[2], m[1].replace('-', ' '), HOST+url.path)
        elif not m:
            m = GLOBAL_CHANNEL.fullmatch(url.path)
            if m:
                channels.setdefault(m[2], Channel(m[2], m[1].replace('-', ' '), HOST+url.path))
    return list(channels.values()), children


def discover_sitemaps(fetch, root_url, region, limit=MAX_SITEMAPS):
    pending, visited, found = deque([root_url]), set(), {}
    while pending and len(visited) < limit:
        url = pending.popleft()
        if url in visited:
            continue
        visited.add(url)
        channels, children = parse_sitemap(fetch(url), region)
        for channel in channels:
            if channel.id not in found or CHANNEL.fullmatch(urlsplit(channel.url).path):
                found[channel.id] = channel
        pending.extend(child for child in children if child not in visited)
    if any(url not in visited for url in pending):
        log.warning('Sitemap limit reached; catalogue may be incomplete')
    return list(found.values())


def read_metadata(row):
    """Read only explicitly marked fields within the matched programme row.
    Generic HTML microdata support; live Yandex markup is not verified.
    """
    def value(prop):
        node = row.find(attrs={'itemprop': prop})
        if node is None:
            return ''
        return ' '.join((node.get('content') or node.get_text(' ', strip=True)).split())
    return {
        'description': value('description'),
        'category': value('genre'),
        'subtitle': value('alternateName'),
        'episode': value('episodeNumber'),
        'rating': value('contentRating'),
        'image': marked_image(row, 'image'),
    }


STATE_ASSIGNMENT=re.compile(r'(?:^|[;\n])\s*window\.__INITIAL_STATE__\s*=\s*')
PROGRAM_LINK=re.compile(r'/([0-9]{1,8})/program/[^/?#]+-([0-9]{1,16})')
EVENT_QUERY=re.compile(r'eventId=([0-9]{1,16})')

def state_events(soup,channel_id):
    """Read only the JSON assignment observed in public HTML; never execute JS.
    Do not log, persist or use the user/session part of the state.
    """
    if not channel_id: return {}
    matches=[]
    for script in soup.find_all('script'):
        text=script.string
        if not text or len(text)>MAX_XML_BYTES: continue
        match=STATE_ASSIGNMENT.search(text)
        if match: matches.append((text,match.end()))
    if len(matches)!=1: return {}
    text,offset=matches[0]
    try:
        state,end=json.JSONDecoder().raw_decode(text,offset)
        if text[end:].lstrip() and not text[end:].lstrip().startswith(';'): return {}
        channel=state['channel']
        if str(channel['channel']['familyId'])!=str(channel_id): return {}
        events=channel['schedule']['events']
        if not isinstance(events,list) or len(events)>10000: return {}
    except (ValueError,TypeError,KeyError,RecursionError):
        return {}
    result={}
    for event in events:
        if not isinstance(event,dict) or type(event.get('id')) is not int: continue
        key=str(event['id'])
        if key in result:
            result[key]=None
        else:
            result[key]=event
    return result

def state_text(value,limit=20000):
    if not isinstance(value,str) or len(value)>limit: return ''
    return ''.join(c for c in value if c in '\t\n\r' or 0x20<=ord(c)<=0xd7ff
                   or 0xe000<=ord(c)<=0xfffd or 0x10000<=ord(c)<=0x10ffff).strip()

def state_datetime(value):
    if not isinstance(value,str) or len(value)>64: return None
    try:
        dt=datetime.fromisoformat(value)
        return dt if dt.utcoffset() is not None else None
    except (ValueError,OverflowError): return None

def event_metadata(row,start,channel_id,region,events):
    links=row.select('a.channel-schedule__link[href]')
    if len(links)!=1: return {},None
    try: link=urlsplit(links[0]['href'])
    except ValueError: return {},None
    path=PROGRAM_LINK.fullmatch(link.path)
    query=EVENT_QUERY.fullmatch(link.query)
    if (link.scheme or link.netloc or link.fragment or not path or not query
            or path[1]!=str(region)): return {},None
    event=events.get(query[1])
    if not isinstance(event,dict) or str(event.get('channelFamilyId'))!=str(channel_id):
        return {},None
    program=event.get('program')
    if not isinstance(program,dict) or str(program.get('id'))!=path[2]: return {},None
    actual=state_datetime(event.get('start'))
    if actual is None or actual!=start: return {},None
    episode=event.get('episode')
    episode=episode if isinstance(episode,dict) else {}
    general=state_text(program.get('description'))
    specific=state_text(episode.get('description'))
    description=general or specific
    if specific and general and ' '.join(specific.split())!=' '.join(general.split()):
        combined=general+'\n\n'+specific
        description=combined if len(combined)<=20000 else specific
    kind=program.get('type')
    category=state_text(kind.get('name'),300) if isinstance(kind,dict) else ''
    finish=state_datetime(event.get('finish'))
    if finish is None or not timedelta(0)<finish-start<=timedelta(days=1): finish=None
    return {'description':description,'category':category},finish


class ScheduleNotRecognized(ValueError):
    """No identifiable schedule; stop rather than repeatedly request such pages."""


def clock_before(row, heading):
    clocks = []
    for node in row.descendants:
        if node is heading:
            break
        if isinstance(node, str) and CLOCK.fullmatch(node.strip()):
            clocks.append(node.strip())
    return clocks[0] if len(set(clocks)) == 1 else None


def schedule_rows(soup, marked_rows):
    if marked_rows:
        for row in marked_rows:
            headings = row.find_all('h3')
            if len(headings) != 1:
                raise ValueError('Expected exactly one h3 per channel-schedule__event')
            heading = headings[0]
            clock = clock_before(row, heading)
            if clock is None or not heading.get_text(' ', strip=True):
                raise ValueError('Invalid marked programme row')
            yield row, heading, clock
        return
    # Retain conservative generic HTML fallback for other layouts.
    for heading in soup.find_all('h3'):
        if not heading.get_text(' ', strip=True):
            continue
        for parent in heading.parents:
            if parent.name in ('body', 'html') or len(parent.find_all('h3')) != 1:
                break
            clock = clock_before(parent, heading)
            if clock is not None:
                yield parent, heading, clock
                break


def parse_schedule(html, day, zone, *, channel_id=None, region=None):
    soup = _as_soup(html)
    events = []
    previous = None
    current = day
    marked_rows = soup.select('.channel-schedule__event')
    embedded=state_events(soup,channel_id) if marked_rows else {}
    # AIVA, 2026-12-14: HTTP 200, no h3/event rows, explicit empty splash.
    # Require both the observed selector and its text, not just empty HTML.
    if not marked_rows and not soup.find('h3'):
        if any(' '.join(node.get_text(' ', strip=True).split()) == 'Информация о сеансах отсутствует'
               for node in soup.select('.channel-schedule__empty-splash')):
            raise ScheduleNotPublished('No schedule published: Информация о сеансах отсутствует')
    for parent, heading, clock in schedule_rows(soup, marked_rows):
        title = heading.get_text(' ', strip=True)
        if previous is not None and clock < previous:
            if previous >= '18:00' and clock <= '08:00' and current == day:
                current += timedelta(days=1)
            else:
                raise ValueError('Unexpected schedule order; refusing to replace cache')
        if marked_rows and current != day and clock > '08:00':
            raise ValueError('Marked schedule extends past 08:00 next day')
        start = datetime.combine(current, datetime.strptime(clock, '%H:%M').time(), zone)
        if events and start == events[-1].start:
            if title == events[-1].title: continue
            raise ValueError('Conflicting programme times')
        metadata=read_metadata(parent)
        extra,finish=event_metadata(parent,start,channel_id,region,embedded) if embedded else ({},None)
        metadata.update({k:v for k,v in extra.items() if v})
        events.append(Programme(start, title, stop=finish, **metadata))
        previous = clock
    if not events:
        raise ScheduleNotRecognized('No programme rows found; HTML structure not recognized')
    # Compare absolute times, including DST changes in configurable zones.
    starts = [event.start.astimezone(timezone.utc) for event in events]
    if any(a >= b for a, b in zip(starts, starts[1:])):
        raise ValueError('Non-increasing UTC programme times')
    # The observed marked schedule may start at 00:00 and run into the
    # following morning. Bound it by local dates (above) and absolute
    # elapsed time, allowing one extra hour for a DST fall-back.
    max_hours = 33 if marked_rows else 26
    if starts[-1] - starts[0] > timedelta(hours=max_hours):
        raise ValueError(f'Schedule exceeds {max_hours}-hour broadcast window')
    result=[]
    for i,p in enumerate(events):
        next_start=events[i+1].start if i+1<len(events) else None
        stop=p.stop if p.stop is not None and (next_start is None or p.stop<=next_start) else next_start
        result.append(replace(p,stop=stop))
    return result


def validate_catalogue_channel(channel):
    """Only known Yandex origin, path and the exact channel ID."""
    from core.channel_regions import channel_link
    _,url=channel_link(channel.url,channel.id)
    return replace(channel,url=url)

def regional_defaults():
    from core.channel_regions import validate
    data=json.loads(Path(__file__).with_name('channels.json').read_text(encoding='utf-8'))
    result={}
    for row in data['channels']:
        cid=row['id']
        if cid in result: raise ValueError('Duplicate bundled channel ID')
        value=validate(row,cid)
        result[cid]={k:value[k] for k in ('region','timezone','url')}
    return result

VERIFIED_REGIONS=regional_defaults()

class Source(HTTPSource):
    def __init__(self, config):
        if not config.get('authorized'):
            raise StopSource('Permission to reuse data has not been confirmed')
        self.region = str(config['region'])
        if not self.region.isdecimal(): raise ValueError('Invalid region')
        self.zone = ZoneInfo(config['timezone'])
        self.all_channels = config.get('all_channels') is True
        self.test_channel_limit = config.get('test_channel_limit', 1)
        if type(self.test_channel_limit) is not int or not 1 <= self.test_channel_limit <= 50:
            raise ValueError('test_channel_limit must be an integer from 1 to 50')
        self.candidate_count = 0
        self.init_http(HOST,AGENT,max(2,float(config.get('delay',2))))
        self.html_parse_seconds=0.0
    def close(self):
        super().close()
        log.info('Yandex timings: requests=%d throttle=%.2fs http=%.2fs html_parse=%.2fs',
                 self.request_count, self.wait_seconds, self.http_seconds, self.html_parse_seconds)
    def _request(self,url):
        return self.response(url,limit=MAX_XML_BYTES)
    def check_status(self,url,r):
        # Only the observed channel-to-regional-home 302 is a local skip.
        # Never request the redirect target, even when it is on our host.
        requested = urlsplit(url)
        if (r.status_code == 302 and requested.scheme == 'https'
                and requested.netloc == 'tv.yandex.ru' and not requested.fragment
                and CHANNEL.fullmatch(requested.path)
                and requested.path.split('/')[1] == self.region
                and re.fullmatch(r'date=\d{4}-\d{2}-\d{2}', requested.query)):
            target = f'/{self.region}?{requested.query}'
            if r.headers.get('location') in (target, HOST + target):
                raise ChannelUnavailable('HTTP 302 to regional home; channel unavailable for this run (redirect not followed)')
        if r.status_code in (401,403,429) or 300 <= r.status_code < 400 or r.status_code >= 500:
            raise StopSource(f'HTTP {r.status_code}: stopping source (no bypass)')
    def _robots_text(self,url):
        r=self._request(url)
        if r.status_code!=200: raise StopSource('Unable to verify robots.txt')
        return r.text
    def _get(self,url):
        self.require_allowed(url,self._robots_text)
        r=self._request(url); r.raise_for_status()
        # XML is parsed by ElementTree in parse_sitemap, not by HTML parser.
        text = r.text
        is_xml = ('xml' in r.headers.get('content-type','').lower()
                  or text.lstrip('\ufeff \t\r\n').startswith(('<?xml','<urlset','<sitemapindex')))
        if 'captcha' in str(r.url).lower():
            raise StopSource('Possible CAPTCHA; stopping')
        if is_xml:
            return text
        before_parse = time.monotonic()
        soup = BeautifulSoup(text,'html.parser')
        self.html_parse_seconds += time.monotonic()-before_parse
        if soup.find('input',attrs={'name':'rep'}):
            raise StopSource('Possible CAPTCHA; stopping')
        return _ParsedHTML(text,soup)
    def collection_candidates(self):
        items=discover(self._get(SOURCE_META['discovery_url'].format(region=self.region)), region=self.region)
        if not items:
            log.info('No HTML channel links; checking official sitemap')
            items=discover_sitemaps(self._get, SITEMAP, self.region)
        if not items: raise CatalogueNotRecognized('No channel links in HTML or sitemap; full channel discovery unverified')
        global_count = sum(bool(GLOBAL_CHANNEL.fullmatch(urlsplit(ch.url).path)) for ch in items)
        log.info('Yandex catalogue: %d unique candidates, %d canonical/global; regional availability not verified', len(items), global_count)
        self.candidate_count = len(items)
        return items

    def channels(self):
        # Direct/standalone probes retain their explicit limited mode.
        items = self.collection_candidates()
        if not self.all_channels:
            # Keep the verified channel first; the other IDs were present in
            # the observed sitemap but regional availability is unverified.
            preferred = ('641', '29', '95', '191', '22')
            by_id = {ch.id: ch for ch in items}
            selected = [by_id[cid] for cid in preferred if cid in by_id]
            selected.extend(ch for ch in items if ch.id not in preferred)
            selected = selected[:self.test_channel_limit]
            log.info('Limited channel test: %d of %d candidates; ids=%s',
                     len(selected), len(items), ','.join(ch.id for ch in selected))
            return selected
        return items
    def channel_page(self,channel,day):
        # The public sitemap uses canonical paths; the live Moscow test
        # confirmed the regional path, not the canonical redirect to '/'.
        url = urlsplit(channel.url)
        canonical = GLOBAL_CHANNEL.fullmatch(url.path)
        regional = CHANNEL.fullmatch(url.path)
        if (url.scheme != 'https' or url.netloc != 'tv.yandex.ru'
                or url.query or url.fragment):
            raise ValueError('Invalid channel URL')
        if canonical and canonical[2] == channel.id:
            path = f'/{self.region}{url.path}'
        elif regional and regional[2] == channel.id and url.path.split('/')[1] == self.region:
            path = url.path
        else:
            raise ValueError('Channel URL does not match configured region or ID')
        try:
            return self._get(SOURCE_META['schedule_url'].format(path=path,date=day.isoformat()))
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                raise ScheduleUnavailable('HTTP 404: schedule unavailable') from exc
            raise
    def schedule(self,channel,day):
        self.last_channel_logo=''
        self.last_channel_name=''
        soup=_as_soup(self.channel_page(channel,day))
        self.last_channel_name=channel_name(soup)
        self.last_channel_logo=channel_logo(soup,channel,page_is_channel=True)
        try:
            events = parse_schedule(soup, day, self.zone, channel_id=channel.id, region=self.region)
        except ScheduleNotPublished:
            raise
        except ScheduleNotRecognized as exc:
            raise StopSource(f'Unrecognized schedule: {exc}') from exc
        except ValueError as exc:
            # main.collect records a per-channel/day error and preserves
            # old data; network/robots/redirect errors still stop the source.
            raise ValueError(f'Invalid schedule: {exc}') from exc
        log.info('Yandex schedule: channel=%s (%s) day=%s programmes=%d descriptions=%d', channel.id, self.last_channel_name or channel.name, day, len(events),sum(bool(p.description) for p in events))
        return events
)
EVENT_QUERY=re.compile(r'eventId=([0-9]{1,16})')

def state_events(soup,channel_id):
    """Read only the JSON assignment observed in the public HTML; never execute JS.
    Do not log, persist or use the user/session part of the state.
    """
    if not channel_id: return {}
    matches=[]
    for script in soup.find_all('script'):
        text=script.string
        if not text or len(text)>MAX_XML_BYTES: continue
        match=STATE_ASSIGNMENT.search(text)
        if match: matches.append((text,match.end()))
    if len(matches)!=1: return {}
    text,offset=matches[0]
    try:
        state,end=json.JSONDecoder().raw_decode(text,offset)
        if text[end:].lstrip() and not text[end:].lstrip().startswith(';'): return {}
        channel=state['channel']
        if str(channel['channel']['familyId'])!=str(channel_id): return {}
        events=channel['schedule']['events']
        if not isinstance(events,list) or len(events)>10000: return {}
    except (ValueError,TypeError,KeyError,RecursionError):
        return {}
    result={}
    for event in events:
        if not isinstance(event,dict) or type(event.get('id')) is not int: continue
        key=str(event['id'])
        if key in result:
            result[key]=None  # Ambiguous event ID: never attach its data.
        else:
            result[key]=event
    return result

def state_text(value,limit=20000):
    if not isinstance(value,str) or len(value)>limit: return ''
    # Keep paragraph breaks; strip characters invalid in XML 1.0.
    return ''.join(c for c in value if c in '\t\n\r' or 0x20<=ord(c)<=0xd7ff
                   or 0xe000<=ord(c)<=0xfffd or 0x10000<=ord(c)<=0x10ffff).strip()

def state_datetime(value):
    if not isinstance(value,str) or len(value)>64: return None
    try:
        dt=datetime.fromisoformat(value)
        return dt if dt.utcoffset() is not None else None
    except (ValueError,OverflowError): return None

def event_metadata(row,start,channel_id,region,events):
    links=row.select('a.channel-schedule__link[href]')
    if len(links)!=1: return {},None
    try: link=urlsplit(links[0]['href'])
    except ValueError: return {},None
    path=PROGRAM_LINK.fullmatch(link.path)
    query=EVENT_QUERY.fullmatch(link.query)
    if (link.scheme or link.netloc or link.fragment or not path or not query
            or path[1]!=str(region)): return {},None
    event=events.get(query[1])
    if not isinstance(event,dict) or str(event.get('channelFamilyId'))!=str(channel_id):
        return {},None
    program=event.get('program')
    if not isinstance(program,dict) or str(program.get('id'))!=path[2]: return {},None
    actual=state_datetime(event.get('start'))
    if actual is None or actual!=start: return {},None
    episode=event.get('episode')
    episode=episode if isinstance(episode,dict) else {}
    general=state_text(program.get('description'))
    specific=state_text(episode.get('description'))
    # Prefer the exact episode when published; include both if distinct.
    description=general or specific
    if specific and general and ' '.join(specific.split())!=' '.join(general.split()):
        combined=general+'\n\n'+specific
        description=combined if len(combined)<=20000 else specific
    kind=program.get('type')
    category=state_text(kind.get('name'),300) if isinstance(kind,dict) else ''
    finish=state_datetime(event.get('finish'))
    if finish is None or not timedelta(0)<finish-start<=timedelta(days=1): finish=None
    return {'description':description,'category':category},finish


class ScheduleNotRecognized(ValueError):
    """No identifiable schedule; stop rather than repeatedly request such pages."""


def clock_before(row, heading):
    clocks = []
    for node in row.descendants:
        if node is heading:
            break
        if isinstance(node, str) and CLOCK.fullmatch(node.strip()):
            clocks.append(node.strip())
    return clocks[0] if len(set(clocks)) == 1 else None


def schedule_rows(soup, marked_rows):
    if marked_rows:
        for row in marked_rows:
            headings = row.find_all('h3')
            if len(headings) != 1:
                raise ValueError('Expected exactly one h3 per channel-schedule__event')
            heading = headings[0]
            clock = clock_before(row, heading)
            if clock is None or not heading.get_text(' ', strip=True):
                raise ValueError('Invalid marked programme row')
            yield row, heading, clock
        return
    # Retain conservative generic HTML fallback for other layouts.
    for heading in soup.find_all('h3'):
        if not heading.get_text(' ', strip=True):
            continue
        for parent in heading.parents:
            if parent.name in ('body', 'html') or len(parent.find_all('h3')) != 1:
                break
            clock = clock_before(parent, heading)
            if clock is not None:
                yield parent, heading, clock
                break


def parse_schedule(html, day, zone):
    soup = _as_soup(html)
    events = []
    previous = None
    current = day
    marked_rows = soup.select('.channel-schedule__event')
    # AIVA, 2026-12-14: HTTP 200, no h3/event rows, explicit empty splash.
    # Require both the observed selector and its text, not just empty HTML.
    if not marked_rows and not soup.find('h3'):
        if any(' '.join(node.get_text(' ', strip=True).split()) == 'Информация о сеансах отсутствует'
               for node in soup.select('.channel-schedule__empty-splash')):
            raise ScheduleNotPublished('No schedule published: Информация о сеансах отсутствует')
    for parent, heading, clock in schedule_rows(soup, marked_rows):
        title = heading.get_text(' ', strip=True)
        if previous is not None and clock < previous:
            if previous >= '18:00' and clock <= '08:00' and current == day:
                current += timedelta(days=1)
            else:
                raise ValueError('Unexpected schedule order; refusing to replace cache')
        if marked_rows and current != day and clock > '08:00':
            raise ValueError('Marked schedule extends past 08:00 next day')
        start = datetime.combine(current, datetime.strptime(clock, '%H:%M').time(), zone)
        if events and start == events[-1].start:
            if title == events[-1].title: continue
            raise ValueError('Conflicting programme times')
        events.append(Programme(start, title, **read_metadata(parent)))
        previous = clock
    if not events:
        raise ScheduleNotRecognized('No programme rows found; HTML structure not recognized')
    # Compare absolute times, including DST changes in configurable zones.
    starts = [event.start.astimezone(timezone.utc) for event in events]
    if any(a >= b for a, b in zip(starts, starts[1:])):
        raise ValueError('Non-increasing UTC programme times')
    # The observed marked schedule may start at 00:00 and run into the
    # following morning. Bound it by local dates (above) and absolute
    # elapsed time, allowing one extra hour for a DST fall-back.
    max_hours = 33 if marked_rows else 26
    if starts[-1] - starts[0] > timedelta(hours=max_hours):
        raise ValueError(f'Schedule exceeds {max_hours}-hour broadcast window')
    return [replace(p, stop=events[i+1].start if i+1<len(events) else None) for i,p in enumerate(events)]


def validate_catalogue_channel(channel):
    """Only known Yandex origin, path and the exact channel ID."""
    from core.channel_regions import channel_link
    _,url=channel_link(channel.url,channel.id)
    return replace(channel,url=url)

def regional_defaults():
    from core.channel_regions import validate
    data=json.loads(Path(__file__).with_name('channels.json').read_text(encoding='utf-8'))
    result={}
    for row in data['channels']:
        cid=row['id']
        if cid in result: raise ValueError('Duplicate bundled channel ID')
        value=validate(row,cid)
        result[cid]={k:value[k] for k in ('region','timezone','url')}
    return result

VERIFIED_REGIONS=regional_defaults()

class Source(HTTPSource):
    def __init__(self, config):
        if not config.get('authorized'):
            raise StopSource('Permission to reuse data has not been confirmed')
        self.region = str(config['region'])
        if not self.region.isdecimal(): raise ValueError('Invalid region')
        self.zone = ZoneInfo(config['timezone'])
        self.all_channels = config.get('all_channels') is True
        self.test_channel_limit = config.get('test_channel_limit', 1)
        if type(self.test_channel_limit) is not int or not 1 <= self.test_channel_limit <= 50:
            raise ValueError('test_channel_limit must be an integer from 1 to 50')
        self.candidate_count = 0
        self.init_http(HOST,AGENT,max(2,float(config.get('delay',2))))
        self.html_parse_seconds=0.0
    def close(self):
        super().close()
        log.info('Yandex timings: requests=%d throttle=%.2fs http=%.2fs html_parse=%.2fs',
                 self.request_count, self.wait_seconds, self.http_seconds, self.html_parse_seconds)
    def _request(self,url):
        return self.response(url,limit=MAX_XML_BYTES)
    def check_status(self,url,r):
        # Only the observed channel-to-regional-home 302 is a local skip.
        # Never request the redirect target, even when it is on our host.
        requested = urlsplit(url)
        if (r.status_code == 302 and requested.scheme == 'https'
                and requested.netloc == 'tv.yandex.ru' and not requested.fragment
                and CHANNEL.fullmatch(requested.path)
                and requested.path.split('/')[1] == self.region
                and re.fullmatch(r'date=\d{4}-\d{2}-\d{2}', requested.query)):
            target = f'/{self.region}?{requested.query}'
            if r.headers.get('location') in (target, HOST + target):
                raise ChannelUnavailable('HTTP 302 to regional home; channel unavailable for this run (redirect not followed)')
        if r.status_code in (401,403,429) or 300 <= r.status_code < 400 or r.status_code >= 500:
            raise StopSource(f'HTTP {r.status_code}: stopping source (no bypass)')
    def _robots_text(self,url):
        r=self._request(url)
        if r.status_code!=200: raise StopSource('Unable to verify robots.txt')
        return r.text
    def _get(self,url):
        self.require_allowed(url,self._robots_text)
        r=self._request(url); r.raise_for_status()
        # XML is parsed by ElementTree in parse_sitemap, not by HTML parser.
        text = r.text
        is_xml = ('xml' in r.headers.get('content-type','').lower()
                  or text.lstrip('\ufeff \t\r\n').startswith(('<?xml','<urlset','<sitemapindex')))
        if 'captcha' in str(r.url).lower():
            raise StopSource('Possible CAPTCHA; stopping')
        if is_xml:
            return text
        before_parse = time.monotonic()
        soup = BeautifulSoup(text,'html.parser')
        self.html_parse_seconds += time.monotonic()-before_parse
        if soup.find('input',attrs={'name':'rep'}):
            raise StopSource('Possible CAPTCHA; stopping')
        return _ParsedHTML(text,soup)
    def collection_candidates(self):
        items=discover(self._get(SOURCE_META['discovery_url'].format(region=self.region)), region=self.region)
        if not items:
            log.info('No HTML channel links; checking official sitemap')
            items=discover_sitemaps(self._get, SITEMAP, self.region)
        if not items: raise CatalogueNotRecognized('No channel links in HTML or sitemap; full channel discovery unverified')
        global_count = sum(bool(GLOBAL_CHANNEL.fullmatch(urlsplit(ch.url).path)) for ch in items)
        log.info('Yandex catalogue: %d unique candidates, %d canonical/global; regional availability not verified', len(items), global_count)
        self.candidate_count = len(items)
        return items

    def channels(self):
        # Direct/standalone probes retain their explicit limited mode.
        items = self.collection_candidates()
        if not self.all_channels:
            # Keep the verified channel first; the other IDs were present in
            # the observed sitemap but regional availability is unverified.
            preferred = ('641', '29', '95', '191', '22')
            by_id = {ch.id: ch for ch in items}
            selected = [by_id[cid] for cid in preferred if cid in by_id]
            selected.extend(ch for ch in items if ch.id not in preferred)
            selected = selected[:self.test_channel_limit]
            log.info('Limited channel test: %d of %d candidates; ids=%s',
                     len(selected), len(items), ','.join(ch.id for ch in selected))
            return selected
        return items
    def channel_page(self,channel,day):
        # The public sitemap uses canonical paths; the live Moscow test
        # confirmed the regional path, not the canonical redirect to '/'.
        url = urlsplit(channel.url)
        canonical = GLOBAL_CHANNEL.fullmatch(url.path)
        regional = CHANNEL.fullmatch(url.path)
        if (url.scheme != 'https' or url.netloc != 'tv.yandex.ru'
                or url.query or url.fragment):
            raise ValueError('Invalid channel URL')
        if canonical and canonical[2] == channel.id:
            path = f'/{self.region}{url.path}'
        elif regional and regional[2] == channel.id and url.path.split('/')[1] == self.region:
            path = url.path
        else:
            raise ValueError('Channel URL does not match configured region or ID')
        try:
            return self._get(SOURCE_META['schedule_url'].format(path=path,date=day.isoformat()))
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                raise ScheduleUnavailable('HTTP 404: schedule unavailable') from exc
            raise
    def schedule(self,channel,day):
        self.last_channel_logo=''
        self.last_channel_name=''
        soup=_as_soup(self.channel_page(channel,day))
        self.last_channel_name=channel_name(soup)
        self.last_channel_logo=channel_logo(soup,channel,page_is_channel=True)
        try:
            events = parse_schedule(soup, day, self.zone)
        except ScheduleNotPublished:
            raise
        except ScheduleNotRecognized as exc:
            raise StopSource(f'Unrecognized schedule: {exc}') from exc
        except ValueError as exc:
            # main.collect records a per-channel/day error and preserves
            # old data; network/robots/redirect errors still stop the source.
            raise ValueError(f'Invalid schedule: {exc}') from exc
        log.info('Yandex schedule: channel=%s (%s) day=%s programmes=%d', channel.id, self.last_channel_name or channel.name, day, len(events))
        return events
