import io
import tempfile
import unittest
from pathlib import Path
from datetime import datetime, timedelta, timezone
from PIL import Image
from core.store import Store
from core.models import Channel
from core.picons import Picons, png_bytes, CDN
from sources.yandex import channel_logo

def raster():
    b=io.BytesIO()
    Image.new('RGBA',(600,300),(255,0,0,128)).save(b,format='PNG')
    return b.getvalue()

class PiconTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store=Store(Path(tmp.name)/'db.sqlite')
        self.p=Picons(self.store,Path(tmp.name)/'picons')

    def test_validate_normalize_and_manual_priority(self):
        self.p.save('demo.1',raster(),'auto')
        self.p.save('demo.1',raster(),'manual')
        path,kind=self.p.get('demo.1')
        self.assertEqual(kind,'manual')
        with Image.open(path) as img:
            self.assertEqual(img.size,(400,240))
            self.assertEqual(img.mode,'RGBA')
        with self.assertRaises(ValueError): self.p.save('demo.1',b'<svg/>')
        self.assertEqual(self.p.get('demo.1')[1],'manual')
        with self.assertRaises(ValueError): self.p.save('../x',raster())
        self.p.remove('demo.1')
        self.assertEqual(self.p.get('demo.1'),(None,None))

    def test_retry_rotation_persistent_and_manual_excluded(self):
        now=datetime.now(timezone.utc)
        self.p.save('demo.1',raster())
        self.p.record('demo.2','scope','missing',now)
        self.p.save('demo.3',raster(),'auto')
        ids=['demo.1','demo.2','demo.3','demo.4']
        p=Picons(self.store,self.p.root)
        self.assertEqual(p.select(ids,'scope',24,2,now),['demo.4'])
        self.assertEqual(p.select(ids,'scope',24,3,now+timedelta(hours=25)),['demo.4','demo.2'])
        self.assertIn('demo.2',p.select(ids,'other',24,4,now))

    def test_logo_is_bound_to_matching_id(self):
        ch=Channel('16','Test')
        self.assertEqual(channel_logo('<meta property="og:image" content="https://yastatic.net/site.png">',ch),'')
        html='<a href="/213/channel/test-16"><img itemprop="logo" src="https://yastatic.net/logo.png"></a>'
        self.assertEqual(channel_logo(html,ch),'https://yastatic.net/logo.png')
        self.assertEqual(channel_logo(html,Channel('17','Other')),'')
        html+='<div itemscope itemtype="https://schema.org/BroadcastService"><link itemprop="url" href="/channel/test-16"><img itemprop="logo" src="https://yastatic.net/other.png"></div>'
        self.assertEqual(channel_logo(html,ch),'')

    def test_untrusted_cdn_rejected_before_network(self):
        calls=[]
        cdn=CDN('Test',lambda:calls.append(1))
        self.addCleanup(cdn.close)
        for url in ('https://127.0.0.1/a','https://evil.example/a','https://yastatic.net.evil.example/a'):
            with self.assertRaises(ValueError): cdn.fetch(url)
        self.assertEqual(calls,[])

    def test_observed_header_logo(self):
        ch=Channel('16','Первый канал')
        html='<div class="header__logo"><img src="https://avatars.mds.yandex.net/get-tv-channel-logos/site"></div><figure class="image image_size_l channel-logo channel-logo_size_l channel-header__logo"><img class="image__img" src="//avatars.mds.yandex.net/get-tv-channel-logos/70787/2a000001600801d5c4aa045cec97f5f97429/orig"/></figure>'
        expected='https://avatars.mds.yandex.net/get-tv-channel-logos/70787/2a000001600801d5c4aa045cec97f5f97429/orig'
        self.assertEqual(channel_logo(html,ch,page_is_channel=True),expected)
        self.assertEqual(channel_logo(html,ch),'')
        self.assertEqual(channel_logo(html.replace('avatars.mds.yandex.net','example.org'),ch,page_is_channel=True),'')
        self.assertEqual(channel_logo(html+html.replace('70787','12345'),ch,page_is_channel=True),'')

    def test_old_missing_only_reset_once(self):
        with self.store.db() as db:
            db.execute("DELETE FROM picon_migrations")
        self.p.record('demo.1','scope','Логотип не распознан')
        self.p.record('demo.2','scope','Сохранён')
        self.p.record('demo.3','scope','CDN HTTP 403')
        p=Picons(self.store,self.p.root)
        self.assertNotIn('demo.1',p.attempts('scope'))
        self.assertIn('demo.2',p.attempts('scope'))
        self.assertIn('demo.3',p.attempts('scope'))
        p.record('demo.1','scope','Логотип не распознан')
        self.assertIn('demo.1',Picons(self.store,self.p.root).attempts('scope'))

    def test_absent_robots_404_410_only(self):
        import httpx
        from core.models import StopSource
        from core.picons import CDNStatus
        url='https://avatars.mds.yandex.net/get-tv-channel-logos/test/orig'
        for status in (404,410):
            with self.subTest(status=status):
                calls=[]
                def handler(req):
                    calls.append(req.url.path)
                    return httpx.Response(status if req.url.path=='/robots.txt' else 200,content=b'fixture')
                cdn=CDN('ModularEPG',lambda:None)
                cdn.client.close()
                cdn.client=httpx.Client(transport=httpx.MockTransport(handler))
                try:
                    self.assertEqual(cdn.fetch(url),b'fixture')
                    self.assertEqual(cdn.fetch(url),b'fixture')
                    self.assertEqual(calls,['/robots.txt','/get-tv-channel-logos/test/orig','/get-tv-channel-logos/test/orig'])
                finally: cdn.close()
        for status in (400,401,403,429,500,503,302):
            with self.subTest(status=status):
                calls=[]
                def handler(req):
                    calls.append(req.url.path)
                    return httpx.Response(status)
                cdn=CDN('ModularEPG',lambda:None)
                cdn.client.close()
                cdn.client=httpx.Client(transport=httpx.MockTransport(handler))
                try:
                    with self.assertRaises(StopSource): cdn.fetch(url)
                    self.assertEqual(calls,['/robots.txt'])
                finally: cdn.close()

    def test_robots_disallow_and_image_410(self):
        import httpx
        from core.models import StopSource
        from core.picons import CDNStatus
        url='https://avatars.mds.yandex.net/get-tv-channel-logos/test/orig'
        calls=[]
        def handler(req):
            calls.append(req.url.path)
            return httpx.Response(200,content=b'User-agent: *\nDisallow: /get-tv-channel-logos/\n')
        cdn=CDN('ModularEPG',lambda:None)
        cdn.client.close()
        cdn.client=httpx.Client(transport=httpx.MockTransport(handler))
        try:
            with self.assertRaises(StopSource): cdn.fetch(url)
            self.assertEqual(calls,['/robots.txt'])
        finally: cdn.close()
        cdn=CDN('ModularEPG',lambda:None)
        cdn.client.close()
        cdn.client=httpx.Client(transport=httpx.MockTransport(lambda req:httpx.Response(410)))
        try:
            with self.assertRaises(CDNStatus) as ctx: cdn.fetch(url)
            self.assertEqual(ctx.exception.status,410)
        finally: cdn.close()

    def test_tricolor_cdn_scope_and_robots(self):
        import httpx
        from core.models import StopSource
        calls=[]
        def handler(req):
            calls.append(str(req.url))
            return httpx.Response(200,content=b'User-agent: *\nDisallow: /upload/blocked' if req.url.path=='/robots.txt' else b'fixture')
        cdn=CDN('ModularEPG',lambda:None,hosts={'www.tricolor.ru'},require_robots=True)
        cdn.client.close()
        cdn.client=httpx.Client(transport=httpx.MockTransport(handler))
        try:
            with self.assertRaises(ValueError): cdn.fetch('https://avatars.mds.yandex.net/test.png')
            self.assertEqual(calls,[])
            self.assertEqual(cdn.fetch('https://www.tricolor.ru/upload/test.png'),b'fixture')
            with self.assertRaises(StopSource): cdn.fetch('https://www.tricolor.ru/upload/blocked.png')
            self.assertEqual(len(calls),2)
        finally: cdn.close()
