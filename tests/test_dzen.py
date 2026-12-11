import json,unittest
from datetime import date,datetime,timedelta,timezone
from zoneinfo import ZoneInfo
from unittest.mock import patch
import httpx
from core.models import StopSource,ScheduleNotPublished
from sources.dzen import Source,extract_guide,parse_catalogue,parse_schedule,channel_record,artwork

DAY=date(2026,12,11)
ZONE=ZoneInfo('Europe/Moscow')
def fixture(day=DAY,channel=True):
    start=datetime.combine(day,datetime.min.time(),ZONE)+timedelta(hours=5)
    row={'id':'165','url_part':'test-channel','url':'/tv/moscow/channel/test-channel',
         'display_name':'Synthetic channel','icon':{'namespace':'tv-guide','group_id':'123','name':'abc123'},
         'events':[{'start':int(start.timestamp()*1000),'stop':int((start+timedelta(hours=24)).timestamp()*1000),
                    'title':{'display_name':'Synthetic programme'},'description':{'full':'Description'},
                    'series_info':{'title':'Episode','description':'Details'},
                    'cover_image':{'namespace':'tv-guide','group_id':'123','name':'def456'}}]}
    guide={'city':'moscow','date':day.isoformat(),'today':DAY.isoformat(),'data_available':{'from':'2026-11-30','to':'2026-12-20'}}
    if channel: guide['channel']=row
    else: guide['index']={'channels':[row],'page_count':13}
    return guide
def html(g):
    return '<script>someFunction({"tv_guide":'+json.dumps(g,ensure_ascii=False)+'});</script>'

class DzenTests(unittest.TestCase):
    def test_capture_schema_and_milliseconds(self):
        g=extract_guide(html(fixture()),'moscow',DAY)
        ch=channel_record(g['channel'],'moscow')
        _,events=parse_schedule(g,ch,DAY,ZONE,'moscow')
        self.assertEqual(ch.id,'165')
        self.assertEqual(ch.logo,'https://avatars.dzeninfra.ru/get-tv-guide/123/abc123/96x96')
        self.assertEqual(events[0].start,datetime(2026,12,11,2,tzinfo=timezone.utc))
        self.assertEqual(events[0].subtitle,'Episode')
        self.assertEqual(events[0].description,'Description\nDetails')
        self.assertTrue(events[0].image.endswith('/320x180'))
        self.assertEqual(parse_catalogue(fixture(channel=False),'moscow')[1],13)
        with self.assertRaises(ValueError): extract_guide(html(g),'moscow',DAY+timedelta(days=1))
        with self.assertRaises(ValueError): extract_guide(html(g)+html(g),'moscow',DAY)
        self.assertEqual(artwork({'namespace':'tv-guide','group_id':'../','name':'x'},'96x96'),'')

    def test_source_links_and_robots(self):
        calls=[]
        today=datetime.now(ZONE).date()
        def handler(req):
            calls.append(req.url.path)
            if req.url.path=='/robots.txt': return httpx.Response(200,text='User-agent: *\nDisallow:\n')
            if req.url.path=='/tv/moscow':
                g=fixture(today,False)
            else:
                g=fixture(today+timedelta(days=1))
                g['channel']['url']+='/tomorrow'
            g['data_available']={'from':today.isoformat(),'to':(today+timedelta(days=2)).isoformat()}
            return httpx.Response(200,text=html(g),headers={'Content-Type':'text/html'})
        with httpx.Client(transport=httpx.MockTransport(handler)) as client,patch('sources.dzen.time.sleep'):
            s=Source({'authorized':True,'region':'moscow','timezone':'Europe/Moscow'},client)
            ch=s.channels()[0]
            self.assertEqual(len(s.schedule(ch,today+timedelta(days=1))),1)
            self.assertEqual(calls,['/robots.txt','/tv/moscow','/tv/moscow/channel/test-channel/tomorrow'])

    def test_denial_and_empty_data(self):
        with self.assertRaises(StopSource): Source({'authorized':False})
        with httpx.Client(transport=httpx.MockTransport(lambda req:httpx.Response(200,text='User-agent: *\nDisallow: /tv/'))) as client:
            s=Source({'authorized':True,'region':'moscow','timezone':'Europe/Moscow'},client)
            with self.assertRaises(StopSource): s.collection_candidates()
        g=fixture()
        ch=channel_record(g['channel'],'moscow')
        g['channel']['events']=[]
        with self.assertRaises(ScheduleNotPublished): parse_schedule(g,ch,DAY,ZONE,'moscow')

    def test_redirect_is_logged_but_never_followed(self):
        for location,expected in [
            ('/tv/moscow/','TV path /tv/moscow/'),
            ('/showcaptcha?token=private-value','challenge'),
            ('https://passport.example.org/auth?code=private-value','authentication'),
            ('https://example.org/secret/private-value','external or noncanonical origin'),
            ('https://user:private-value@dzen.ru/tv/moscow','credentials; hidden'),
            ('','Location missing'),
        ]:
            with self.subTest(location=location):
                calls=[]
                def handler(req):
                    calls.append(req.url.path)
                    if req.url.path=='/robots.txt':
                        return httpx.Response(200,text='User-agent: *\nDisallow:\n')
                    return httpx.Response(302,headers={'Location':location} if location else {})
                with httpx.Client(transport=httpx.MockTransport(handler)) as client,patch('sources.dzen.time.sleep'):
                    s=Source({'authorized':True,'region':'moscow','timezone':'Europe/Moscow'},client)
                    with self.assertRaises(StopSource) as ctx: s.collection_candidates()
                    self.assertIn(expected,str(ctx.exception))
                    self.assertNotIn('private-value',str(ctx.exception))
                    self.assertEqual(calls,['/robots.txt','/tv/moscow'])
