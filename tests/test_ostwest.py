"""Synthetic fixtures based on observed visible labels, not captured live HTML."""
import unittest
from datetime import date,datetime,timedelta,timezone
from zoneinfo import ZoneInfo
from unittest.mock import patch
import httpx
from sources.ostwest.parser import Source,parse_html,local_stamp,URL
from core.models import StopSource,ScheduleNotPublished,ScheduleUnavailable


def row(day,clock,title='Example',extra=''):
    return (f'<article><span>{clock[:5]}</span><h4>{title}</h4><button>Подробнее</button>'
            f'<div><b>Дата:</b><span>{day}</span><b>Время:</b><span>{clock}</span>'
            f'<b>Жанр:</b><span>Новости</span><b>Название фильма:</b><span>{title}</span>'
            f'<b>Возраст:</b><span>12+</span>{extra}</div></article>')


def fixture():
    return ('<html><body><h2>Понедельник, 14 декабря</h2>'
            +row('14.12.2026','00:00:00',extra='<b>Номер серии:</b><span>2 серия</span><b>Краткое содержание:</b><p>Описание.</p>')
            +row('14.12.2026','23:15:00')
            +'<h2>Вторник, 15 декабря</h2>'
            +row('15.12.2026','00:10:00')
            +row('15.12.2026','22:00:00')
            +'<h2>Среда, 16 декабря</h2>'
            +row('16.12.2026','00:00:00')+'</body></html>').encode()


class OstWestTests(unittest.TestCase):
    def test_dates_fields_and_next_day(self):
        days,published=parse_html(fixture(),ZoneInfo('Europe/Berlin'))
        self.assertEqual(len(days),2)
        self.assertEqual(len(published),3)
        first,last=days[date(2026,12,14)]
        self.assertEqual(first.start,datetime(2026,12,13,23,tzinfo=timezone.utc))
        self.assertEqual(first.episode,'2 серия')
        self.assertEqual(first.description,'Описание.')
        self.assertEqual(first.rating,'12+')
        self.assertEqual(last.stop,datetime(2026,12,14,23,10,tzinfo=timezone.utc))

    def test_mismatch_and_dst(self):
        raw=fixture().replace(b'14.12.2026',b'15.12.2026',1)
        with self.assertRaises(ValueError): parse_html(raw,ZoneInfo('Europe/Berlin'))
        zone=ZoneInfo('Europe/Berlin')
        for d in (datetime(2026,3,29,2,30),datetime(2026,10,25,2,30)):
            with self.assertRaises(ValueError): local_stamp(d,zone)
        self.assertEqual(local_stamp(datetime(2026,7,1,12),zone).hour,10)

    def test_single_fetch_and_unpublished_day(self):
        requests=[]
        def handler(req):
            requests.append(req.url.path)
            if req.url.path=='/robots.txt':
                return httpx.Response(200,text='User-agent: *\nAllow: /')
            self.assertEqual(str(req.url),URL)
            return httpx.Response(200,headers={'content-type':'text/html'},content=fixture())
        with httpx.Client(transport=httpx.MockTransport(handler)) as client,patch('core.http_source.wait_request',return_value=0),patch('sources.ostwest.parser.datetime',wraps=datetime) as clock:
            clock.now.return_value=datetime(2026,12,14,tzinfo=timezone.utc)
            source=Source({'timezone':'Europe/Berlin'},client)
            channel=source.channels()[0]
            self.assertEqual(channel.id,'1')
            self.assertEqual(requests,[])
            self.assertEqual(len(source.schedule(channel,date(2026,12,14))),2)
            self.assertEqual(len(source.schedule(channel,date(2026,12,15))),2)
            with self.assertRaises(ScheduleUnavailable): source.schedule(channel,date(2026,12,16))
            with self.assertRaises(ScheduleNotPublished): source.schedule(channel,date(2026,12,17))
            self.assertEqual(requests,['/robots.txt','/broadcast/'])

    def test_robots_denial(self):
        def handler(req):
            self.assertEqual(req.url.path,'/robots.txt')
            return httpx.Response(200,text='User-agent: *\nDisallow: /broadcast/')
        with httpx.Client(transport=httpx.MockTransport(handler)) as client,patch('core.http_source.wait_request',return_value=0):
            source=Source({'timezone':'Europe/Berlin'},client)
            with self.assertRaises(StopSource): source.schedule(source.channels()[0],date(2026,12,14))
