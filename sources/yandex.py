"""Experimental HTML adapter; no private API or anti-bot circumvention."""
import re
from dataclasses import replace
import logging
from collections import deque
from xml.etree import ElementTree as ET
from pathlib import Path
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser
from zoneinfo import ZoneInfo
import httpx
from bs4 import BeautifulSoup
from core.images import image_url
from core.models import Channel, Programme, StopSource

HOST = 'https://tv.yandex.ru'
AGENT = 'ModularEPG/' + (Path(__file__).resolve().parents[1] / 'VERSION').read_text().strip()
CHANNEL = re.compile(r'^/\d+/channel/([^/]+)-(\d+)/?$')
GLOBAL_CHANNEL = re.compile(r'^/channel/([^/]+)-(\d+)/? + '/sitemap.xml'
MAX_SITEMAPS = 8
MAX_XML_BYTES = 5 * 1024 * 1024
log = logging.getLogger(__name__)
CLOCK = re.compile(r'(?:[01]\d|2[0-3]):[0-5]\d')

class CatalogueNotRecognized(ValueError):
    """The response was accessible but the channel list was not recognized."""


def marked_image(row, prop, base=HOST):
    node = row.find(attrs={'itemprop': prop})
    if node is None:
        return ''
    for attr in ('content', 'src', 'href'):
        value = image_url(node.get(attr), base)
        if value:
            return value
    return ''


def discover(html, base=HOST, region=None):
    out = {}
    for a in BeautifulSoup(html, 'html.parser').find_all('a', href=True):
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


def parse_schedule(html, day, zone):
    soup = BeautifulSoup(html, 'html.parser')
    events = []
    previous = None
    current = day
    for heading in soup.find_all('h3'):
        title = heading.get_text(' ', strip=True)
        if not title: continue
        clock = None
        # Structural heuristic: a single programme heading and a clock before it.
        for parent in heading.parents:
            if parent.name in ('body', 'html') or len(parent.find_all('h3')) != 1:
                break
            strings = []
            for node in parent.descendants:
                if node is heading: break
                if isinstance(node, str) and CLOCK.fullmatch(node.strip()):
                    strings.append(node.strip())
            if len(set(strings)) == 1:
                clock = strings[0]; break
        if clock is None: continue
        if previous is not None and clock < previous:
            if previous >= '18:00' and clock <= '08:00' and current == day:
                current += timedelta(days=1)
            else:
                raise ValueError('Unexpected schedule order; refusing to replace cache')
        start = datetime.combine(current, datetime.strptime(clock, '%H:%M').time(), zone)
        if events and start == events[-1].start:
            if title == events[-1].title: continue
            raise ValueError('Conflicting programme times')
        events.append(Programme(start, title, **read_metadata(parent)))
        previous = clock
    if not events:
        raise ValueError('No programme rows found; HTML structure not recognized')
    # Compare absolute times, including DST changes in configurable zones.
    starts = [event.start.astimezone(timezone.utc) for event in events]
    if any(a >= b for a, b in zip(starts, starts[1:])):
        raise ValueError('Non-increasing UTC programme times')
    if starts[-1] - starts[0] > timedelta(hours=26):
        raise ValueError('Schedule exceeds 26-hour broadcast window')
    return [replace(p, stop=events[i+1].start if i+1<len(events) else None) for i,p in enumerate(events)]

SOURCE_META = {
    'title': 'Яндекс — экспериментальный модуль',
    'notice': 'Глобальный sitemap подтверждён серверным тестом; региональная доступность и разметка расписаний не подтверждены. По умолчанию тестируется один канал. Используйте только при наличии необходимых прав: https://yandex.ru/legal/tv_termsofuse/ru/',
    'defaults': {'enabled': False, 'timezone': 'Europe/Moscow', 'region': '213', 'delay': 2, 'authorized': False, 'all_channels': False},
    'fields': {'region': {'label': 'Регион', 'type': 'region'}, 'delay': {'label': 'Пауза между запросами, сек.', 'type': 'int', 'min': 2, 'max': 120}, 'authorized': {'label': 'Подтверждаю наличие необходимых разрешений', 'type': 'bool'}, 'all_channels': {'label': 'Собирать все обнаруженные каналы (после успешного теста одного канала)', 'type': 'bool'}},
    'requires_authorization': True,
}

class Source:
    def __init__(self, config):
        if not config.get('authorized'):
            raise StopSource('Permission to reuse data has not been confirmed')
        self.region = str(config['region'])
        if not self.region.isdecimal(): raise ValueError('Invalid region')
        self.zone = ZoneInfo(config['timezone'])
        self.delay = max(2, float(config.get('delay',2)))
        self.all_channels = config.get('all_channels') is True
        self.last = 0.0
        self.client = httpx.Client(timeout=30, headers={'User-Agent': AGENT}, follow_redirects=False)
        self.robots = None
    def close(self): self.client.close()
    def _request(self, url):
        time.sleep(max(0, self.delay-(time.monotonic()-self.last)))
        self.last = time.monotonic()
        try: r = self.client.get(url)
        except httpx.HTTPError as exc: raise StopSource(f'Network error: {exc}') from exc
        if r.status_code in (401,403,429) or 300 <= r.status_code < 400 or r.status_code >= 500:
            raise StopSource(f'HTTP {r.status_code}: stopping source (no bypass)')
        return r
    def _get(self,url):
        if self.robots is None:
            r=self._request(HOST+'/robots.txt')
            if r.status_code != 200: raise StopSource('Unable to verify robots.txt')
            self.robots=RobotFileParser(); self.robots.parse(r.text.splitlines())
            self.delay=max(self.delay, self.robots.crawl_delay(AGENT) or 0)
        if not self.robots.can_fetch(AGENT,url): raise StopSource('robots.txt disallows URL')
        r=self._request(url); r.raise_for_status()
        # XML is parsed by ElementTree in parse_sitemap, not by HTML parser.
        text = r.text
        is_xml = ('xml' in r.headers.get('content-type','').lower()
                  or text.lstrip('\ufeff \t\r\n').startswith(('<?xml','<urlset','<sitemapindex')))
        if 'captcha' in str(r.url).lower() or (not is_xml and BeautifulSoup(text,'html.parser').find('input',attrs={'name':'rep'})):
            raise StopSource('Possible CAPTCHA; stopping')
        return text
    def channels(self):
        items=discover(self._get(f'{HOST}/{self.region}'), region=self.region)
        if not items:
            log.info('No HTML channel links; checking official sitemap')
            items=discover_sitemaps(self._get, SITEMAP, self.region)
        if not items: raise CatalogueNotRecognized('No channel links in HTML or sitemap; full channel discovery unverified')
        global_count = sum(bool(GLOBAL_CHANNEL.fullmatch(urlsplit(ch.url).path)) for ch in items)
        log.info('Yandex catalogue: %d unique candidates, %d canonical/global; regional availability not verified', len(items), global_count)
        if not self.all_channels:
            chosen = next((ch for ch in items if ch.id == '641'), items[0])
            log.info('Single-channel test: id=%s, url=%s; full catalogue collection disabled', chosen.id, chosen.url)
            return [chosen]
        return items
    def schedule(self,channel,day):
        html=self._get(f'{channel.url}?date={day.isoformat()}')
        try: return parse_schedule(html,day,self.zone)
        except ValueError as exc: raise StopSource(f'Unrecognized schedule: {exc}') from exc
)
SITEMAP = HOST + '/sitemap.xml'
MAX_SITEMAPS = 8
MAX_XML_BYTES = 5 * 1024 * 1024
log = logging.getLogger(__name__)
CLOCK = re.compile(r'(?:[01]\d|2[0-3]):[0-5]\d')

class CatalogueNotRecognized(ValueError):
    """The response was accessible but the channel list was not recognized."""


def marked_image(row, prop, base=HOST):
    node = row.find(attrs={'itemprop': prop})
    if node is None:
        return ''
    for attr in ('content', 'src', 'href'):
        value = image_url(node.get(attr), base)
        if value:
            return value
    return ''


def discover(html, base=HOST, region=None):
    out = {}
    for a in BeautifulSoup(html, 'html.parser').find_all('a', href=True):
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
    """Standard sitemap XML, not an assertion about Yandex's actual format."""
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
            found.setdefault(channel.id, channel)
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


def parse_schedule(html, day, zone):
    soup = BeautifulSoup(html, 'html.parser')
    events = []
    previous = None
    current = day
    for heading in soup.find_all('h3'):
        title = heading.get_text(' ', strip=True)
        if not title: continue
        clock = None
        # Structural heuristic: a single programme heading and a clock before it.
        for parent in heading.parents:
            if parent.name in ('body', 'html') or len(parent.find_all('h3')) != 1:
                break
            strings = []
            for node in parent.descendants:
                if node is heading: break
                if isinstance(node, str) and CLOCK.fullmatch(node.strip()):
                    strings.append(node.strip())
            if len(set(strings)) == 1:
                clock = strings[0]; break
        if clock is None: continue
        if previous is not None and clock < previous:
            if previous >= '18:00' and clock <= '08:00' and current == day:
                current += timedelta(days=1)
            else:
                raise ValueError('Unexpected schedule order; refusing to replace cache')
        start = datetime.combine(current, datetime.strptime(clock, '%H:%M').time(), zone)
        if events and start == events[-1].start:
            if title == events[-1].title: continue
            raise ValueError('Conflicting programme times')
        events.append(Programme(start, title, **read_metadata(parent)))
        previous = clock
    if not events:
        raise ValueError('No programme rows found; HTML structure not recognized')
    # Compare absolute times, including DST changes in configurable zones.
    starts = [event.start.astimezone(timezone.utc) for event in events]
    if any(a >= b for a, b in zip(starts, starts[1:])):
        raise ValueError('Non-increasing UTC programme times')
    if starts[-1] - starts[0] > timedelta(hours=26):
        raise ValueError('Schedule exceeds 26-hour broadcast window')
    return [replace(p, stop=events[i+1].start if i+1<len(events) else None) for i,p in enumerate(events)]

SOURCE_META = {
    'title': 'Яндекс — экспериментальный модуль',
    'notice': 'Реальная разметка и полнота каталога не подтверждены. Используйте только при наличии необходимых прав: https://yandex.ru/legal/tv_termsofuse/ru/',
    'defaults': {'enabled': False, 'timezone': 'Europe/Moscow', 'region': '213', 'delay': 2, 'authorized': False},
    'fields': {'region': {'label': 'Регион', 'type': 'region'}, 'delay': {'label': 'Пауза между запросами, сек.', 'type': 'int', 'min': 2, 'max': 120}, 'authorized': {'label': 'Подтверждаю наличие необходимых разрешений', 'type': 'bool'}},
    'requires_authorization': True,
}

class Source:
    def __init__(self, config):
        if not config.get('authorized'):
            raise StopSource('Permission to reuse data has not been confirmed')
        self.region = str(config['region'])
        if not self.region.isdecimal(): raise ValueError('Invalid region')
        self.zone = ZoneInfo(config['timezone'])
        self.delay = max(2, float(config.get('delay',2)))
        self.last = 0.0
        self.client = httpx.Client(timeout=30, headers={'User-Agent': AGENT}, follow_redirects=False)
        self.robots = None
    def close(self): self.client.close()
    def _request(self, url):
        time.sleep(max(0, self.delay-(time.monotonic()-self.last)))
        self.last = time.monotonic()
        try: r = self.client.get(url)
        except httpx.HTTPError as exc: raise StopSource(f'Network error: {exc}') from exc
        if r.status_code in (401,403,429) or 300 <= r.status_code < 400 or r.status_code >= 500:
            raise StopSource(f'HTTP {r.status_code}: stopping source (no bypass)')
        return r
    def _get(self,url):
        if self.robots is None:
            r=self._request(HOST+'/robots.txt')
            if r.status_code != 200: raise StopSource('Unable to verify robots.txt')
            self.robots=RobotFileParser(); self.robots.parse(r.text.splitlines())
            self.delay=max(self.delay, self.robots.crawl_delay(AGENT) or 0)
        if not self.robots.can_fetch(AGENT,url): raise StopSource('robots.txt disallows URL')
        r=self._request(url); r.raise_for_status()
        if 'captcha' in str(r.url).lower() or BeautifulSoup(r.text,'html.parser').find('input',attrs={'name':'rep'}):
            raise StopSource('Possible CAPTCHA; stopping')
        return r.text
    def channels(self):
        items=discover(self._get(f'{HOST}/{self.region}'), region=self.region)
        if not items:
            log.info('No HTML channel links; checking official sitemap')
            items=discover_sitemaps(self._get, SITEMAP, self.region)
        if not items: raise CatalogueNotRecognized('No regional channel links in HTML or sitemap; full channel discovery unverified')
        return items
    def schedule(self,channel,day):
        html=self._get(f'{channel.url}?date={day.isoformat()}')
        try: return parse_schedule(html,day,self.zone)
        except ValueError as exc: raise StopSource(f'Unrecognized schedule: {exc}') from exc
