import json,unittest,tempfile
from pathlib import Path
from xml.etree import ElementTree as ET
from core.store import Store
from core.models import Channel, Programme
from datetime import date,datetime,timedelta,timezone
from unittest.mock import patch
import httpx
from core.models import StopSource, ScheduleNotPublished, ScheduleUnavailable
from sources.tricolor import Source,ENDPOINT,broadcast_bounds,parse_page,parse_programmes,CONFLICT

DAY=date(2026,12,11)
def fixture(day=DAY, ids=('1','2'), total=2,more=False):
    a,b=broadcast_bounds(day)
    return {'timeNow':int(a.timestamp()),'dayStartTime':int(a.timestamp()),
            'dayEndTime':int(b.timestamp()),'total':str(total),'notResult':not total,
            'isShowMore':more,'channels':[{
                'mds_id':cid,'name':'Synthetic channel '+cid,'label':'','logo':'/upload/test.png',
                'link':'/channels/test-'+cid+'/', 'program_type':'mds',
                'programs':[{'mds_id':'100','name':'Synthetic programme',
                             'description':'Synthetic description',
                             'timeStart':str(int((a-timedelta(minutes=30)).timestamp())),
                             'timeEnd':str(int((a+timedelta(hours=1)).timestamp()))}]
            } for cid in ids]}

class TricolorTests(unittest.TestCase):
    def test_html_entities_in_json_and_xml(self):
        payload=fixture()
        row=payload['channels'][0]
        row['name']='Зал &quot;35&quot;'
        row['programs'][0]['name']='Эфир телеканала &quot;Кинозал 35&quot;'
        row['programs'][0]['description']='A &amp; B &lt; C; &#171;фильм&#187;; AT&T &unknown;'
        ch,raw=parse_page(payload,DAY)[0]['1_test-1']
        events=parse_programmes(raw,DAY)
        self.assertEqual(ch.name,'Зал "35"')
        self.assertEqual(events[0].title,'Эфир телеканала "Кинозал 35"')
        self.assertEqual(events[0].description,'A & B < C; «фильм»; AT&T &unknown;')
        with tempfile.TemporaryDirectory() as tmp:
            store=Store(Path(tmp)/'epg.sqlite')
            store.put('tricolor',ch,DAY,events)
            xml=store.xml({'tricolor'},now=datetime(2026,12,12,tzinfo=timezone.utc))
            root=ET.fromstring(xml)
            self.assertEqual(root.findtext('programme/title'),events[0].title)
            self.assertEqual(root.findtext('programme/desc'),events[0].description)
            self.assertNotIn(b'&amp;quot;',xml)

    def test_existing_database_entity_migration_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'epg.sqlite'
            store=Store(path)
            a,b=broadcast_bounds(DAY)
            ch=Channel('1','Зал &quot;35&quot;')
            event=Programme(a,'Эфир &quot;35&quot;',b,description='A &amp; B; &amp;quot;')
            store.put('tricolor',ch,DAY,[event])
            store.put('yandex',ch,DAY,[event])
            with store.db() as db:
                db.execute("DELETE FROM data_migrations WHERE name='tricolor_html_entities_v1'")
                updates=db.execute('SELECT * FROM schedule_updates ORDER BY channel,day').fetchall()
            store=Store(path)
            store=Store(path)
            with store.db() as db:
                self.assertEqual(db.execute("SELECT title,description FROM programmes WHERE channel='tricolor.1'").fetchone(),('Эфир "35"','A & B; &quot;'))
                self.assertEqual(db.execute("SELECT title,description FROM programmes WHERE channel='yandex.1'").fetchone(),(event.title,event.description))
                self.assertEqual(db.execute("SELECT name FROM channels WHERE id='tricolor.1'").fetchone()[0],'Зал "35"')
                self.assertEqual(db.execute('SELECT * FROM schedule_updates ORDER BY channel,day').fetchall(),updates)

    def test_broadcast_day_and_exact_utc(self):
        payload=fixture()
        rows,n,more,count=parse_page(payload,DAY)
        self.assertEqual((n,more,count),(2,False,2))
        ch,raw=rows['1_test-1']
        self.assertTrue(ch.name_verified)
        self.assertEqual(ch.logo,'https://www.tricolor.ru/upload/test.png')
        e=parse_programmes(raw,DAY)[0]
        self.assertEqual(e.start,datetime(2026,12,11,1,30,tzinfo=timezone.utc))
        self.assertEqual(e.stop,datetime(2026,12,11,3,0,tzinfo=timezone.utc))
        with self.assertRaises(ValueError): parse_page(payload,DAY+timedelta(days=1))
        with self.assertRaises(ScheduleNotPublished): parse_programmes([],DAY)
        with self.assertRaises(ValueError): parse_programmes(raw+raw,DAY)
        with self.assertRaises(ValueError): parse_programmes([dict(raw[0],timeEnd=raw[0]['timeStart'])],DAY)

    def test_pagination_shared_by_channels(self):
        requests=[]
        def handler(req):
            requests.append(req.url)
            if req.url.path=='/robots.txt':
                return httpx.Response(200,text='User-agent: *\nDisallow:\n')
            self.assertEqual(req.url.params['day'],'2026-12-12')
            self.assertEqual(req.url.params['pageSize'],'12')
            page=req.url.params['pageNum']
            return httpx.Response(200,json=fixture(ids=('1',) if page=='1' else ('2',),more=page=='1'))
        with httpx.Client(transport=httpx.MockTransport(handler)) as client,patch('sources.tricolor.time.sleep'):
            s=Source({'authorized':True,'timezone':'Europe/Moscow'},client)
            rows=s._day(DAY)
            for ch,_ in rows.values():
                self.assertEqual(len(s.schedule(ch,DAY)),1)
            self.assertEqual(len(requests),3) # robots + two group pages
            self.assertEqual(len(s._day(DAY)),2)
            self.assertEqual(len(requests),3)

    def test_start_date_convention_detected_without_shifting_events(self):
        requests=[]
        def handler(req):
            if req.url.path=='/robots.txt':
                return httpx.Response(200,text='User-agent: *\nDisallow:\n')
            requested=date.fromisoformat(req.url.params['day'])
            page=req.url.params['pageNum']
            requests.append((requested,page))
            return httpx.Response(200,json=fixture(requested,ids=('1',) if page=='1' else ('2',),more=page=='1'))
        with httpx.Client(transport=httpx.MockTransport(handler)) as client,patch('sources.tricolor.time.sleep'):
            s=Source({'authorized':True,'timezone':'Europe/Moscow'},client)
            rows=s._day(DAY)
            self.assertEqual(s.date_offset,0)
            self.assertEqual(requests,[(DAY+timedelta(days=1),'1'),(DAY,'1'),(DAY,'2')])
            self.assertEqual(s.schedule(rows['1_test-1'][0],DAY)[0].start,datetime(2026,12,11,1,30,tzinfo=timezone.utc))
            s._day(DAY-timedelta(days=1))
            self.assertEqual(requests[-2:],[(DAY-timedelta(days=1),'1'),(DAY-timedelta(days=1),'2')])

    def test_adjacent_day_retry_is_bounded_and_later_pages_are_strict(self):
        for later_page in (False,True):
            requests=[]
            def handler(req):
                if req.url.path=='/robots.txt':
                    return httpx.Response(200,text='User-agent: *\nDisallow:\n')
                requests.append((req.url.params['day'],req.url.params['pageNum']))
                if later_page and req.url.params['pageNum']=='1':
                    return httpx.Response(200,json=fixture(DAY,ids=('1',),more=True))
                return httpx.Response(200,json=fixture(DAY+timedelta(days=1)))
            with httpx.Client(transport=httpx.MockTransport(handler)) as client,patch('sources.tricolor.time.sleep'):
                s=Source({'authorized':True,'timezone':'Europe/Moscow'},client)
                with self.assertRaisesRegex(StopSource,'Unexpected broadcast-day bounds'):
                    s._day(DAY)
                self.assertEqual(len(requests),2)
                self.assertNotIn(DAY,s.cache)
                self.assertEqual(s.date_offset,1)

    def test_date_convention_can_change_between_days(self):
        requests=[]
        def handler(req):
            if req.url.path=='/robots.txt':
                return httpx.Response(200,text='User-agent: *\nDisallow:\n')
            requested=date.fromisoformat(req.url.params['day'])
            requests.append(requested)
            # First collection uses start dates; the next uses end dates.
            actual=requested if len(requests)<=2 else requested-timedelta(days=1)
            return httpx.Response(200,json=fixture(actual))
        with httpx.Client(transport=httpx.MockTransport(handler)) as client,patch('sources.tricolor.time.sleep'):
            s=Source({'authorized':True,'timezone':'Europe/Moscow'},client)
            s._day(DAY)
            self.assertEqual(s.date_offset,0)
            s._day(DAY+timedelta(days=2))
            self.assertEqual(s.date_offset,1)
            self.assertEqual(requests,[DAY+timedelta(days=1),DAY,DAY+timedelta(days=2),DAY+timedelta(days=3)])

    def test_denial_and_malformed_response_stop(self):
        with self.assertRaises(StopSource): Source({'authorized':False})
        for result in ('robots','403','429','302','html','wrong_day','duplicate'):
            requests=[]
            def handler(req):
                requests.append(req.url.path)
                if req.url.path=='/robots.txt':
                    return httpx.Response(200,text='User-agent: *\nDisallow: /local/' if result=='robots' else 'User-agent: *\nDisallow:\n')
                if result in ('403','429','302'): return httpx.Response(int(result))
                if result=='html': return httpx.Response(200,text='<html>challenge</html>')
                if result=='wrong_day': return httpx.Response(200,json=fixture(DAY+timedelta(days=2)))
                return httpx.Response(200,json=fixture(ids=('1',),more=True))
            with httpx.Client(transport=httpx.MockTransport(handler)) as client,patch('sources.tricolor.time.sleep'):
                s=Source({'authorized':True,'timezone':'Europe/Moscow'},client)
                with self.assertRaises(StopSource,msg=result): s._day(DAY)
                self.assertNotIn(DAY,s.cache)
                self.assertEqual(len(requests),1 if result=='robots' else 3 if result=='duplicate' else 2)

    def test_cancel_before_network(self):
        with httpx.Client(transport=httpx.MockTransport(lambda req: self.fail('unexpected request'))) as client:
            s=Source({'authorized':True,'timezone':'Europe/Moscow'},client)
            s.cancelled=lambda:True
            with self.assertRaises(StopSource): s._day(DAY)

    def test_same_mds_id_different_channel_codes_and_exact_duplicates(self):
        payload=fixture(ids=('1','1','2'),total=3)
        payload['channels'][1]['link']='/channels/another-variant/'
        payload['channels'][1]['name']='Regional variant'
        rows,n,more,count=parse_page(payload,DAY)
        self.assertEqual(set(rows),{'1_test-1','1_another-variant','2_test-2'})
        self.assertEqual(count,3)
        self.assertEqual(parse_page(fixture(ids=('1',),total=1),DAY)[0]['1_test-1'][0].id,rows['1_test-1'][0].id)
        payload=fixture(ids=('1','1','2'),total=3)
        rows,n,more,count=parse_page(payload,DAY)
        self.assertEqual((len(rows),count),(2,3))
        self.assertEqual(len(parse_programmes(rows['1_test-1'][1],DAY)),1)
        payload['channels'][1]['programs'][0]['name']='Conflicting programme'
        rows,n,more,count=parse_page(payload,DAY)
        self.assertIs(rows['1_test-1'][1],CONFLICT)
        with self.assertRaisesRegex(ValueError,'Conflicting duplicate'): parse_programmes(rows['1_test-1'][1],DAY)
        self.assertEqual(len(parse_programmes(rows['2_test-2'][1],DAY)),1)

    def test_row_count_and_duplicates_across_pages(self):
        def handler(req):
            if req.url.path=='/robots.txt':
                return httpx.Response(200,text='User-agent: *\nDisallow:\n')
            if req.url.params['pageNum']=='1':
                return httpx.Response(200,json=fixture(ids=('1','1','2'),total=5,more=True))
            return httpx.Response(200,json=fixture(ids=('2','3'),total=5))
        with httpx.Client(transport=httpx.MockTransport(handler)) as client,patch('sources.tricolor.time.sleep'):
            s=Source({'authorized':True,'timezone':'Europe/Moscow'},client)
            rows=s._day(DAY)
            self.assertEqual(set(rows),{'1_test-1','2_test-2','3_test-3'})
            self.assertTrue(all(len(s.schedule(ch,DAY))==1 for ch,_ in rows.values()))
