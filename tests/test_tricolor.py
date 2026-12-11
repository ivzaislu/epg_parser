import json,unittest
from datetime import date,datetime,timedelta,timezone
from unittest.mock import patch
import httpx
from core.models import StopSource, ScheduleNotPublished, ScheduleUnavailable
from sources.tricolor import Source,ENDPOINT,broadcast_bounds,parse_page,parse_programmes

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
    def test_broadcast_day_and_exact_utc(self):
        payload=fixture()
        rows,n,more=parse_page(payload,DAY)
        self.assertEqual((n,more),(2,False))
        ch,raw=rows['1']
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
                if result=='wrong_day': return httpx.Response(200,json=fixture(DAY+timedelta(days=1)))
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
