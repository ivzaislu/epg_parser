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
        days,published,boundary=parse_html(fixture(),ZoneInfo('Europe/Berlin'))
        self.assertEqual(len(days),2)
        self.assertEqual(len(published),3)
        self.assertEqual(boundary,{date(2026,12,16)})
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
            with self.assertRaisesRegex(ScheduleNotPublished,'midnight boundary'): source.schedule(channel,date(2026,12,16))
            with self.assertRaises(ScheduleNotPublished): source.schedule(channel,date(2026,12,17))
            self.assertEqual(requests,['/robots.txt','/broadcast/'])

    def test_robots_denial(self):
        def handler(req):
            self.assertEqual(req.url.path,'/robots.txt')
            return httpx.Response(200,text='User-agent: *\nDisallow: /broadcast/')
        with httpx.Client(transport=httpx.MockTransport(handler)) as client,patch('core.http_source.wait_request',return_value=0):
            source=Source({'timezone':'Europe/Berlin'},client)
            with self.assertRaises(StopSource): source.schedule(source.channels()[0],date(2026,12,14))


    def test_incomplete_middle_day_is_not_publication_boundary(self):
        raw=fixture().replace(row('15.12.2026','22:00:00').encode(),b'')
        days,published,boundary=parse_html(raw,ZoneInfo('Europe/Berlin'))
        self.assertEqual(set(days),{date(2026,12,14)})
        self.assertEqual(len(published),3)
        self.assertEqual(boundary,set())
        with httpx.Client(transport=httpx.MockTransport(lambda req: self.fail('unexpected request'))) as client:
            source=Source({'timezone':'Europe/Berlin'},client)
            source.cache,source.published,source.boundary=days,published,boundary
            with self.assertRaises(ScheduleUnavailable) as err:
                source.schedule(source.channels()[0],date(2026,12,15))
            self.assertNotIsInstance(err.exception,ScheduleNotPublished)

    def test_sqlite_xmltv_and_publication_diagnostics(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from xml.etree import ElementTree as ET
        from core.store import Store
        from core.models import Programme
        from core.diagnostics import new_result,mark,finish
        zone=ZoneInfo('Europe/Berlin')
        days,published,boundary=parse_html(fixture(),zone)
        with TemporaryDirectory() as tmp, httpx.Client(transport=httpx.MockTransport(lambda req: self.fail('unexpected request'))) as client:
            store=Store(Path(tmp)/'epg.sqlite')
            source=Source({'timezone':'Europe/Berlin'},client)
            source.cache,source.published,source.boundary=days,published,boundary
            channel=source.channels()[0]
            tail=date(2026,12,16)
            start=datetime(2026,12,16,0,tzinfo=zone)
            store.put('ostwest',channel,tail,[Programme(start,'Previously cached programme',start+timedelta(hours=1))])
            result=new_result(4)
            for day in (date(2026,12,13),date(2026,12,14),date(2026,12,15),tail):
                try:
                    store.put('ostwest',channel,day,source.schedule(channel,day))
                except ScheduleNotPublished as exc:
                    mark(result,day,'not_published',exc)
                else:
                    mark(result,day,'saved')
            finish(result)
            self.assertEqual(result['saved'],2)
            self.assertEqual(result['partial_reason'],'not_published')
            now=datetime(2026,12,14,tzinfo=timezone.utc)
            root=ET.fromstring(store.xml({'ostwest'},now=now))
            self.assertEqual(root.find('channel').get('id'),'ostwest.1')
            self.assertEqual(root.find('channel/display-name').text,'OstWest')
            programmes=root.findall('programme')
            self.assertEqual(len(programmes),5)
            self.assertEqual(programmes[0].get('start'),'20261213230000 +0000')
            self.assertEqual(programmes[1].get('stop'),'20261214231000 +0000')
            self.assertEqual(programmes[0].findtext('desc'),'Описание.')
            self.assertEqual(programmes[0].findtext('category'),'Новости')
            self.assertEqual(programmes[0].findtext('episode-num'),'2 серия')
            self.assertEqual(programmes[0].findtext('rating/value'),'12+')
            self.assertEqual(programmes[-1].findtext('title'),'Previously cached programme')
            self.assertIsNone(root.find('channel/icon'))
            self.assertEqual(ET.fromstring(store.xml(set(),now=now)).findall('programme'),[])

    def test_previous_full_schedule_guard(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from core.store import Store
        from core.models import Programme,Channel
        zone=ZoneInfo('Europe/Berlin')
        day=date(2026,12,14)
        begin=datetime(2026,12,14,tzinfo=zone)
        old=[Programme(begin+timedelta(hours=h),str(h),begin+timedelta(hours=h+3)) for h in range(0,24,3)]
        days,_,_=parse_html(fixture(),zone)
        with TemporaryDirectory() as tmp:
            store=Store(Path(tmp)/'epg.sqlite')
            channel=Channel('1','OstWest')
            store.put('ostwest',channel,day,old)
            with self.assertRaisesRegex(ValueError,'Possible partial schedule'):
                store.put('ostwest',channel,day,days[day])
            with store.db() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM programmes WHERE channel='ostwest.1'").fetchone()[0],8)


    def test_logical_group_and_library_picon_xmltv(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from xml.etree import ElementTree as ET
        from PIL import Image
        from core.store import Store
        from core.channel_groups import ChannelGroups
        from core.picons import Picons
        from core.picon_library import PiconLibrary
        from core.picon_matching import report
        from core.picon_assignments import change
        from core.picon_output import PiconOutput
        from core.models import Channel
        from io import BytesIO
        days,_,_=parse_html(fixture(),ZoneInfo('Europe/Berlin'))
        day=date(2026,12,14)
        now=datetime(2026,12,14,tzinfo=timezone.utc)
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            store=Store(root/'db')
            groups=ChannelGroups(store)
            picons=Picons(store,root/'picons')
            folder=root/'collection';folder.mkdir()
            image=Image.new('RGBA',(220,132));image.putpixel((0,0),(255,255,255,255))
            image.save(folder/'OstWest.png')
            library=PiconLibrary(folder)
            store.put('ostwest',Channel('1','OstWest',name_verified=True),day,days[day])
            store.put('yandex',Channel('1','OstWest',name_verified=True),day,days[day])
            group=groups.merge({'groups':[{'id':'ostwest.1','revision':0},{'id':'yandex.1','revision':0}],
                                'keep':'ostwest.1','priority':['ostwest.1','yandex.1']})
            row=next(r for r in report(library,groups,picons=picons)['items'] if r['id']=='ostwest.1')
            digest=library.report()['items'][0]['sha256']
            change(picons,library,groups,'ostwest.1',{'digest':digest,'revision':row['revision'],'expected':row['expected']})
            self.assertEqual(picons.get('ostwest.1'),picons.get('yandex.1'))
            output=PiconOutput(store)
            path,_=picons.get('ostwest.1')
            self.assertEqual(Image.open(BytesIO(output.render(path))).size,(256,256))
            xml=ET.fromstring(store.xml({'ostwest'},now=now,picon_url=picons.url))
            self.assertEqual(xml.find('channel').get('id'),'ostwest.1')
            self.assertEqual(xml.find('channel/icon').get('src'),'/picons/ostwest.1.png')
            self.assertEqual(len(xml.findall('programme')),2)
            self.assertTrue(all(p.get('channel')=='ostwest.1' for p in xml.findall('programme')))
