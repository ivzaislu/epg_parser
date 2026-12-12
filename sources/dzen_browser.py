"""Opt-in browser transport for permitted public Dzen guest pages.

Normal browser navigation only. No account login, imported cookies, stealth,
challenge solving, request replay, or fallback after an access refusal.
"""
import logging
import re
import time
from urllib.parse import urlsplit
from core.models import StopSource, ScheduleUnavailable

log=logging.getLogger(__name__)
MAX_HTML=5*1024*1024
TV_PATH=re.compile(r'/tv/moscow(?:/channel/[a-z0-9][a-z0-9-]{0,159}(?:/(?:yesterday|tomorrow|\d{4}-\d{2}-\d{2}))?)?/?')

def tv_path(url):
    try:
        p=urlsplit(url)
        if p.scheme=='https' and p.netloc=='dzen.ru' and not p.query and not p.fragment and TV_PATH.fullmatch(p.path):
            return p.path.rstrip('/')
    except ValueError: pass
    return None

def navigation_kind(url,expected):
    if expected and tv_path(url)==expected: return 'tv'
    try:
        p=urlsplit(url)
        # Observed ordinary SSO initiation. No login page or other
        # authentication/challenge destination is approved.
        if p.scheme=='https' and p.netloc=='sso.passport.yandex.ru' and p.path=='/push':
            return 'guest-check'
    except ValueError: pass
    return 'blocked'

class Browser:
    def __init__(self):
        self.pw=self.browser=self.context=self.page=None
        self.expected=None
        self.blocked=None
        self.status=None
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise StopSource('Dzen browser transport not installed; use compose.browser.yaml') from exc
        try:
            self.pw=sync_playwright().start()
            self.browser=self.pw.chromium.launch(headless=True,chromium_sandbox=True,timeout=30000)
            self.context=self.browser.new_context(accept_downloads=False,service_workers='block')
            self.page=self.context.new_page()
            self.page.set_default_timeout(10000)
            self.agent=self.page.evaluate('navigator.userAgent')
            self.context.route('**/*',self._route)
            self.page.on('response',self._response)
            self.page.on('framenavigated',self._navigation)
            self.context.on('page',self._unexpected_page)
        except Exception as exc:
            self.close()
            raise StopSource('Chromium startup failed; check browser installation and sandbox support (sandbox must stay enabled)') from exc
        log.info('Dzen: isolated Chromium guest context started; sandbox required')

    def _unexpected_page(self,page):
        self.blocked='Unexpected additional browser window'
        try: page.close()
        except Exception: pass

    def _route(self,route):
        req=route.request
        try:
            if req.is_navigation_request() and req.frame==self.page.main_frame:
                if navigation_kind(req.url,self.expected)=='blocked':
                    self.blocked='Unexpected navigation or login/challenge page'
                    route.abort(); return
            route.continue_()
        except Exception:
            self.blocked='Browser request could not be verified'
            try: route.abort()
            except Exception: pass

    def _response(self,response):
        req=response.request
        try:
            if not req.is_navigation_request() or req.frame!=self.page.main_frame: return
            kind=navigation_kind(response.url,self.expected)
            if kind=='blocked': self.blocked='Unexpected navigation or login/challenge response'
            elif response.status in (401,403,429) or response.status>=500:
                self.blocked=f'Browser document HTTP {response.status}'
            elif kind=='tv':
                self.status=response.status
            elif response.status>=400:
                self.blocked=f'Guest session HTTP {response.status}'
        except Exception:
            self.blocked='Browser response could not be verified'

    def _navigation(self,frame):
        if frame==self.page.main_frame and navigation_kind(frame.url,self.expected)=='blocked':
            self.blocked='Unexpected navigation or login/challenge page'

    def get(self,url,cancelled=lambda:False):
        expected=tv_path(url)
        if expected is None: raise StopSource('Browser URL is not an approved Moscow TV page')
        if self.blocked: raise StopSource(self.blocked)
        self.expected=expected
        self.status=None
        if cancelled(): raise StopSource('Dzen collection cancelled')
        deadline=time.monotonic()+45
        try:
            self.page.goto(url,wait_until='domcontentloaded',timeout=30000)
            while time.monotonic()<deadline:
                if cancelled(): raise StopSource('Dzen collection cancelled')
                if self.blocked: raise StopSource(self.blocked)
                if tv_path(self.page.url)==expected:
                    if self.status==404: raise ScheduleUnavailable('HTTP 404: unavailable page')
                    if self.status==200:
                        # Only inspect ordinary publicly rendered data.
                        # No form filling, challenge execution or manual SSO steps.
                        if self.page.locator('input[type=password], iframe[src*="captcha"], form[action*="captcha"]').count():
                            raise StopSource('Login or challenge detected in browser')
                        html=self.page.content()
                        if len(html.encode('utf-8'))>MAX_HTML: raise StopSource('Browser HTML size limit')
                        if '"tv_guide"' in html:
                            return html
                self.page.wait_for_timeout(250)
            raise StopSource('Browser guest navigation did not reach a verified TV page in time')
        except (StopSource,ScheduleUnavailable): raise
        except Exception as exc:
            raise StopSource(self.blocked or 'Browser navigation failed; no retry or access workaround') from exc

    def close(self):
        for obj,method in ((self.context,'close'),(self.browser,'close'),(self.pw,'stop')):
            if obj is not None:
                try: getattr(obj,method)()
                except Exception: log.warning('Dzen browser cleanup failed')
        self.pw=self.browser=self.context=self.page=None
