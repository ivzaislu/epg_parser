import unittest
from unittest.mock import patch,MagicMock
from datetime import datetime,timedelta
from zoneinfo import ZoneInfo
import httpx
from sources.dzen import Source
from sources.dzen_browser import tv_path,navigation_kind,Browser
from core.models import StopSource,ScheduleNotPublished
from test_dzen import fixture,html

def config(**kw):
    return {'authorized':True,'region':'moscow','timezone':'Europe/Moscow','browser_mode':True,**kw}

class BrowserTests(unittest.TestCase):
    def test_navigation_policy(self):
        path='/tv/moscow/channel/test-1/tomorrow'
        url='https://dzen.ru'+path
        self.assertEqual(tv_path(url+'/'),path)
        self.assertEqual(navigation_kind(url,path),'tv')
        self.assertEqual(navigation_kind('https://sso.passport.yandex.ru/push?opaque=1',path),'guest-check')
        for bad in ['https://dzen.ru/tv/moscow','https://dzen.ru/showcaptcha',
                    'https://sso.passport.yandex.ru/login','http://dzen.ru'+path,
                    'https://dzen.ru.evil.org'+path,'https://u@dzen.ru'+path,url+'?x=1',
                    'https://127.0.0.1/','https://sso.passport.yandex.ru/push/other']:
            self.assertEqual(navigation_kind(bad,path),'blocked')

    def test_explicit_mode_and_robots(self):
        with self.assertRaises(StopSource): Source(config(authorized=False))
        with self.assertRaises(StopSource): Source(config(region='kaliningrad'))
        calls=[]
        def handler(req):
            calls.append(req.url.path)
            return httpx.Response(200,text='User-agent: *\nDisallow: /tv/\n')
        with httpx.Client(transport=httpx.MockTransport(handler)) as client,patch('sources.dzen.time.sleep'),patch('sources.dzen_browser.Browser') as browser:
            s=Source(config(),client)
            with self.assertRaises(StopSource): s.collection_candidates()
            browser.assert_not_called()
            self.assertEqual(calls,['/robots.txt'])
            s.close()

    def test_one_context_and_broadcast_date(self):
        zone=ZoneInfo('Europe/Moscow')
        now=datetime(2026,12,12,3,30,tzinfo=zone)
        day=now.date()-timedelta(days=1)
        catalog=fixture(day,False)
        detail=fixture(day+timedelta(days=1))
        detail['channel']['url']+='/tomorrow'
        calls=[]
        def handler(req):
            calls.append(req.url.path)
            return httpx.Response(200,text='User-agent: *\nDisallow:\n')
        with httpx.Client(transport=httpx.MockTransport(handler)) as client,patch('sources.dzen.time.sleep'),patch('sources.dzen.datetime') as clock,patch('sources.dzen_browser.Browser') as browser:
            # Patch now only; preserve real combine used in schedule validation.
            clock.side_effect=datetime
            clock.now.return_value=now
            clock.combine.side_effect=datetime.combine
            clock.min=datetime.min
            browser.return_value.agent='Chromium'
            browser.return_value.get.side_effect=[html(catalog),html(detail)]
            s=Source(config(),client)
            ch=s.channels()[0]
            self.assertEqual(s.reference_day,day)
            self.assertEqual(len(s.schedule(ch,day+timedelta(days=1))),1)
            self.assertTrue(browser.return_value.get.call_args.args[0].endswith('/tomorrow'))
            self.assertEqual(calls,['/robots.txt'])
            browser.assert_called_once()
            s.close()
            browser.return_value.close.assert_called_once()

    def test_browser_refusal_not_retried_with_http(self):
        with httpx.Client(transport=httpx.MockTransport(lambda req:httpx.Response(200,text='User-agent: *\nDisallow:\n'))) as client,patch('sources.dzen.time.sleep'),patch('sources.dzen_browser.Browser') as browser:
            browser.return_value.agent='Chromium'
            browser.return_value.get.side_effect=StopSource('Login or challenge detected')
            s=Source(config(),client)
            try:
                with self.assertRaisesRegex(StopSource,'Login or challenge'): s.collection_candidates()
                browser.return_value.get.assert_called_once()
            finally: s.close()

    def test_get_requires_verified_document_and_stops_on_block(self):
        b=Browser.__new__(Browser)
        b.blocked=None
        b.page=MagicMock()
        b.page.url='https://dzen.ru/tv/moscow'
        b.page.locator.return_value.count.return_value=0
        b.page.content.return_value='<script>{"tv_guide":{}}</script>'
        def goto(*args,**kwargs): b.status=200
        b.page.goto.side_effect=goto
        self.assertIn('tv_guide',b.get(b.page.url))
        b.blocked='Unexpected navigation or login/challenge page'
        with self.assertRaises(StopSource): b.get(b.page.url)
        b.page.goto.assert_called_once()
