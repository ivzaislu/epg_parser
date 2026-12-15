"""Shared, bounded HTTP transport for trusted source adapters.

No automatic retries, redirects, cookies from browsers, or access-control bypass.
Adapters define response semantics; transport handles pacing, robots, and limits.
"""
import re
import time
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser
import httpx
from core.http_body import read_body
from core.models import StopSource, TransientNetworkError

def wait_request(source,cancelled):
    if cancelled(): raise StopSource('Collection stopped')
    before=time.monotonic()
    time.sleep(max(0,source.delay-(before-source.last)))
    if cancelled(): raise StopSource('Collection stopped')
    source.last=time.monotonic()
    return source.last-before

class HTTPSource:
    def init_http(self,host,agent,delay,client=None,*,identity_only=False,trust_env=True):
        self.http_host=host
        self.http_agent=agent
        self.delay=delay
        self.last=0.0
        self.cancelled=lambda:False
        self.robots=None
        self.request_count=0
        self.wait_seconds=0.0
        self.http_seconds=0.0
        self.identity_only=identity_only
        headers={'User-Agent':agent,'Accept-Encoding':'identity' if identity_only else 'gzip, deflate'}
        self.client=client or httpx.Client(timeout=30,follow_redirects=False,trust_env=trust_env,headers=headers)
    def close(self):
        self.client.close()
    def check_origin(self,url):
        try:
            p=urlsplit(url)
            if (p.scheme!='https' or p.netloc!=urlsplit(self.http_host).netloc or p.fragment
                    or any(ord(c)<33 or c in '\\<>"' for c in url)):
                raise ValueError()
        except ValueError as exc:
            raise StopSource('Unexpected request origin or URL') from exc
    def check_status(self,url,response):
        if response.status_code!=200:
            raise StopSource(f'HTTP {response.status_code}: stopping source (no bypass)')
    def response(self,url,params=None,*,limit=5*1024*1024,expected_type=None):
        self.check_origin(url)
        self.wait_seconds+=wait_request(self,self.cancelled)
        self.request_count+=1
        try:
            with self.client.stream('GET',url,params=params,follow_redirects=False) as r:
                self.check_origin(str(r.request.url))
                self.check_status(str(r.request.url),r)
                if expected_type and expected_type not in r.headers.get('content-type','').lower():
                    raise StopSource('Unexpected content type; stopping source')
                if self.identity_only and r.headers.get('content-encoding','identity').lower() not in ('','identity'):
                    raise StopSource('Unexpected compressed response')
                if self.cancelled(): raise StopSource('Collection stopped')
                # A non-200 response allowed by an adapter (e.g. a channel 404)
                # carries status only. Never read or parse its error body.
                try:
                    body=read_body(r,limit,cancelled=self.cancelled) if r.status_code==200 else b''
                except ValueError as exc:
                    raise StopSource(f'Invalid response body: {exc}') from exc
                if self.cancelled(): raise StopSource('Collection stopped')
                headers={k:v for k,v in r.headers.items() if k.lower() not in ('content-encoding','content-length','transfer-encoding')}
                return httpx.Response(r.status_code,headers=headers,content=body,request=r.request)
        except (httpx.ConnectTimeout,httpx.ReadTimeout,httpx.ReadError) as exc:
            if self.cancelled():
                raise StopSource('Collection stopped') from exc
            raise TransientNetworkError(f'Network interruption: {type(exc).__name__}') from exc
        except httpx.HTTPError as exc:
            raise StopSource(f'Network error: {exc}') from exc
        finally:
            self.http_seconds+=time.monotonic()-self.last
    def ensure_robots(self,read):
        if self.robots is not None: return
        text=read(self.http_host+'/robots.txt')
        if not isinstance(text,str) or not re.search(r'(?im)^\s*user-agent\s*:\s*\S+',text):
            raise StopSource('Cannot verify robots.txt')
        robots=RobotFileParser()
        robots.parse(text.splitlines())
        self.robots=robots
        self.delay=max(self.delay,robots.crawl_delay(self.http_agent) or 0)
    def require_allowed(self,url,read):
        self.check_origin(url)
        self.ensure_robots(read)
        if not self.robots.can_fetch(self.http_agent,url):
            raise StopSource('robots.txt disallows URL')
