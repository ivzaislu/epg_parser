import gzip,unittest,zlib
from contextlib import closing
import httpx
from unittest.mock import patch
from core.http_body import read_body
from core.models import StopSource
from sources.dzen import Source
from core.picons import CDN

def response(data,encoding):
    return httpx.Response(200,headers={'Content-Encoding':encoding},stream=httpx.ByteStream(data))

class BodyTests(unittest.TestCase):
    def test_identity_gzip_deflate_and_exact_limit(self):
        raw=b'hello'*10000
        for encoding,wire in [('identity',raw),('gzip',gzip.compress(raw)),('deflate',zlib.compress(raw))]:
            with self.subTest(encoding=encoding):
                with closing(response(wire,encoding)) as r:
                    self.assertEqual(read_body(r,len(raw)),raw)
                with closing(response(wire,encoding)) as r:
                    with self.assertRaisesRegex(ValueError,'too large'): read_body(r,len(raw)-1)

    def test_invalid_unsupported_truncated_and_bomb(self):
        for encoding,wire,limit in [
            ('br',b'x',100),('gzip',b'invalid',100),
            ('gzip',gzip.compress(b'abc')[:-4],100),
            ('gzip',gzip.compress(b'abc')+b'trailing',100),
            ('gzip',gzip.compress(b'x'*1000000),100),
            ('deflate',zlib.compress(b'x'*1000000),100)
        ]:
            with self.subTest(encoding=encoding,limit=limit):
                with closing(response(wire,encoding)) as r:
                    with self.assertRaises(ValueError): read_body(r,limit)

    def test_dzen_compressed_robots_and_html(self):
        calls=[]
        def handler(req):
            calls.append(req.url.path)
            data=b'User-agent: *\nDisallow: /blocked\n' if req.url.path=='/robots.txt' else b'<html>test</html>'
            return httpx.Response(200,headers={'Content-Encoding':'gzip','Content-Type':'text/html'},stream=httpx.ByteStream(gzip.compress(data)))
        with httpx.Client(transport=httpx.MockTransport(handler)) as client,patch('sources.dzen.time.sleep'):
            s=Source({'authorized':True,'region':'moscow','timezone':'Europe/Moscow'},client)
            self.assertEqual(s._get('https://dzen.ru/tv/moscow'),'<html>test</html>')
            with self.assertRaisesRegex(StopSource,'robots.txt disallows'): s._get('https://dzen.ru/blocked')
            self.assertEqual(calls,['/robots.txt','/tv/moscow'])

    def test_dzen_unsupported_encoding_stops_before_page(self):
        calls=[]
        def handler(req):
            calls.append(req.url.path)
            return response(b'unknown','br')
        with httpx.Client(transport=httpx.MockTransport(handler)) as client,patch('sources.dzen.time.sleep'):
            s=Source({'authorized':True,'region':'moscow','timezone':'Europe/Moscow'},client)
            with self.assertRaisesRegex(StopSource,'Unsupported Content-Encoding: br'): s._get('https://dzen.ru/tv/moscow')
            self.assertEqual(calls,['/robots.txt'])

    def test_compressed_cdn_robots(self):
        calls=[]
        def handler(req):
            calls.append(req.url.path)
            raw=b'User-agent: *\nDisallow: /blocked\n' if req.url.path=='/robots.txt' else b'fixture'
            return response(gzip.compress(raw),'gzip')
        cdn=CDN('ModularEPG',lambda:None,hosts={'avatars.dzeninfra.ru'},require_robots=True)
        cdn.client.close()
        cdn.client=httpx.Client(transport=httpx.MockTransport(handler))
        try:
            self.assertEqual(cdn.fetch('https://avatars.dzeninfra.ru/test.png'),b'fixture')
            with self.assertRaises(StopSource): cdn.fetch('https://avatars.dzeninfra.ru/blocked.png')
            self.assertEqual(calls,['/robots.txt','/test.png'])
        finally: cdn.close()

    def test_aws_chunked_unsigned_trailers_and_limits(self):
        raw=b'User-agent: *\nDisallow: /blocked\n'
        wire=('%x\r\n'%len(raw)).encode()+raw+b'\r\n0\r\nx-amz-checksum-crc32: AAAA==\r\n\r\n'
        headers={'Content-Encoding':'aws-chunked','x-amz-decoded-content-length':str(len(raw)),
                 'x-amz-trailer':'x-amz-checksum-crc32'}
        with closing(httpx.Response(200,headers=headers,stream=httpx.ByteStream(wire))) as r:
            self.assertEqual(read_body(r,len(raw)),raw)
        for data in (wire[:-2],wire+b'x',b'10\r\nshort\r\n0\r\n\r\n',b'1;chunk-signature=x\r\na\r\n0\r\n\r\n'):
            with closing(response(data,'aws-chunked')) as r:
                with self.assertRaises(ValueError): read_body(r,1024)
        with closing(httpx.Response(200,headers={**headers,'x-amz-decoded-content-length':'1'},stream=httpx.ByteStream(wire))) as r:
            with self.assertRaisesRegex(ValueError,'length mismatch'): read_body(r,1024)
        with closing(response(wire,'aws-chunked')) as r:
            with self.assertRaisesRegex(ValueError,'too large'): read_body(r,len(raw)-1)

    def test_aws_chunked_plain_robots_is_narrow_and_denial_retained(self):
        raw=b'# robots\nUser-agent: *\nDisallow: /blocked\n'
        for data in (raw,b'xyz\r\n'+raw,b'<html>\nUser-agent: *\n</html>',b'4\r\n'+raw):
            with closing(response(data,'aws-chunked')) as r:
                with self.assertRaises(ValueError): read_body(r,1024)
            with closing(response(data,'aws-chunked')) as r:
                if data==raw: self.assertEqual(read_body(r,1024,allow_plain_robots=True),raw)
                else:
                    with self.assertRaises(ValueError): read_body(r,1024,allow_plain_robots=True)
        for framed in (False,True):
            calls=[]
            def handler(req):
                calls.append(req.url.path)
                if req.url.path=='/robots.txt':
                    data=('%x\r\n'%len(raw)).encode()+raw+b'\r\n0\r\n\r\n' if framed else raw
                    return response(data,'aws-chunked')
                return httpx.Response(200,text='<html>test</html>',headers={'Content-Type':'text/html'})
            with httpx.Client(transport=httpx.MockTransport(handler)) as client,patch('sources.dzen.time.sleep'):
                s=Source({'authorized':True,'region':'moscow','timezone':'Europe/Moscow'},client)
                with self.assertRaisesRegex(StopSource,'robots.txt disallows'): s._get('https://dzen.ru/blocked')
                self.assertEqual(calls,['/robots.txt'])
                self.assertEqual(s._get('https://dzen.ru/tv/moscow'),'<html>test</html>')
