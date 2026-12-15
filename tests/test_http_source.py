import unittest
from unittest.mock import patch
import httpx
from core.http_source import HTTPSource
from core.models import StopSource, ChannelUnavailable, TransientNetworkError

HOST='https://example.org'
class HTTPSourceTests(unittest.TestCase):
    def source(self,handler):
        s=HTTPSource()
        s.init_http(HOST,'TestEPG/1',0,httpx.Client(transport=httpx.MockTransport(handler)))
        self.addCleanup(s.close)
        return s
    def test_robots_and_pacing(self):
        requests=[]
        def handler(req):
            requests.append(req.url.path)
            return httpx.Response(200,text='User-agent: *\nDisallow: /blocked\nCrawl-delay: 3' if req.url.path=='/robots.txt' else 'ok')
        s=self.source(handler)
        with patch('core.http_source.time.sleep'):
            for _ in range(2):
                s.require_allowed(HOST+'/epg',lambda url:s.response(url).text)
                self.assertEqual(s.response(HOST+'/epg').text,'ok')
            with self.assertRaises(StopSource):
                s.require_allowed(HOST+'/blocked',lambda url:s.response(url).text)
        self.assertEqual(requests,['/robots.txt','/epg','/epg'])
        self.assertEqual(s.delay,3)
        self.assertEqual(s.request_count,3)
    def test_denial_and_limit(self):
        for status in (301,403,429,503):
            s=self.source(lambda req:httpx.Response(status,headers={'location':HOST+'/other'}))
            with self.assertRaises(StopSource): s.response(HOST+'/epg')
            self.assertEqual(s.request_count,1)
        s=self.source(lambda req:httpx.Response(200,content=b'a'*30))
        with self.assertRaisesRegex(StopSource,'too large'): s.response(HOST+'/epg',limit=10)
        with self.assertRaises(StopSource): s.response('https://other.example/epg')
        self.assertEqual(s.request_count,1)
    def test_only_selected_network_interruptions_are_recoverable(self):
        for error in (httpx.ConnectTimeout,httpx.ReadTimeout,httpx.ReadError,
                      httpx.ConnectError,httpx.RemoteProtocolError):
            def handler(req):
                raise error('test interruption',request=req)
            s=self.source(handler)
            with self.assertRaises(StopSource) as caught:
                s.response(HOST+'/epg')
            self.assertEqual(isinstance(caught.exception,TransientNetworkError),
                             error in (httpx.ConnectTimeout,httpx.ReadTimeout,httpx.ReadError))
            self.assertEqual(s.request_count,1)
        for status in (401,403,429,503):
            s=self.source(lambda req:httpx.Response(status))
            with self.assertRaises(StopSource) as caught:
                s.response(HOST+'/epg')
            self.assertNotIsInstance(caught.exception,TransientNetworkError)

    def test_adapter_local_error_is_not_converted_to_stop(self):
        class LocalSource(HTTPSource):
            def check_status(self,url,response):
                raise ChannelUnavailable('Local refusal')
        s=LocalSource()
        s.init_http(HOST,'TestEPG/1',0,httpx.Client(transport=httpx.MockTransport(lambda req:httpx.Response(302))))
        self.addCleanup(s.close)
        with self.assertRaises(ChannelUnavailable):
            s.response(HOST+'/epg')

    def test_cancel_and_invalid_robots(self):
        s=self.source(lambda req:httpx.Response(200,text='<html>challenge</html>'))
        with self.assertRaisesRegex(StopSource,'robots'): s.require_allowed(HOST+'/epg',lambda url:s.response(url).text)
        s.cancelled=lambda:True
        with self.assertRaises(StopSource): s.response(HOST+'/epg')
        self.assertEqual(s.request_count,1)
