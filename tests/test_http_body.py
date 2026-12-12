import gzip,unittest,zlib
from contextlib import closing
import httpx
from core.http_body import read_body
from core.models import StopSource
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

    def test_compressed_cdn_robots(self):
        calls=[]
        def handler(req):
            calls.append(req.url.path)
            raw=b'User-agent: *\nDisallow: /blocked\n' if req.url.path=='/robots.txt' else b'fixture'
            return response(gzip.compress(raw),'gzip')
        cdn=CDN('ModularEPG',lambda:None,hosts={'example.test'},require_robots=True)
        cdn.client.close()
        cdn.client=httpx.Client(transport=httpx.MockTransport(handler))
        try:
            self.assertEqual(cdn.fetch('https://example.test/test.png'),b'fixture')
            with self.assertRaises(StopSource): cdn.fetch('https://example.test/blocked.png')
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

    def test_aws_chunked_plain_robots_is_narrow(self):
        raw=b'# robots\nUser-agent: *\nDisallow: /blocked\n'
        for data in (raw,b'xyz\r\n'+raw,b'<html>\nUser-agent: *\n</html>',b'4\r\n'+raw):
            with closing(response(data,'aws-chunked')) as r:
                with self.assertRaises(ValueError): read_body(r,1024)
            with closing(response(data,'aws-chunked')) as r:
                if data==raw: self.assertEqual(read_body(r,1024,allow_plain_robots=True),raw)
                else:
                    with self.assertRaises(ValueError): read_body(r,1024,allow_plain_robots=True)
