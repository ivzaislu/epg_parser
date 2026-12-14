"""Local raster picons, bounded image fetching and persistent retry state."""
import io
import re
import os
import tempfile
import logging
import hashlib
import sqlite3
import json
from threading import RLock
from core.picon_processing import profile, process, preview_original, DEFAULT, encode, decode
from core.picon_background import style, compose
from core.picon_assignments import init_bindings, bound_path, bindings
from pathlib import Path
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser
import httpx
from PIL import Image, UnidentifiedImageError
from core.images import image_url
from core.models import StopSource
from core.http_body import read_body

MAX_BYTES=2*1024*1024
MAX_PIXELS=4_000_000
# Fixed public CDN hostnames only. No arbitrary user-supplied URL fetch,
# no redirects, no environment proxies. avatars.mds.yandex.net observed on channel page.
CDN_HOSTS={'avatars.mds.yandex.net','yastatic.net'}
ID=re.compile(r'[a-z][a-z0-9_]*\.[A-Za-z0-9_-]{1,100}')

def png_bytes(data):
    if not data or len(data)>MAX_BYTES:
        raise ValueError('Image must be 1–2097152 bytes')
    try:
        with Image.open(io.BytesIO(data),formats=['PNG','JPEG','WEBP']) as img:
            if img.width*img.height>MAX_PIXELS or getattr(img,'n_frames',1)!=1:
                raise ValueError('Image too large or animated')
            img.load()
            img=img.convert('RGBA')
            img.thumbnail((512,512),Image.Resampling.LANCZOS)
            out=io.BytesIO()
            img.save(out,format='PNG')
            return out.getvalue()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ValueError('Invalid PNG, JPEG or WebP') from exc

class Picons:
    def __init__(self,store,root):
        self.store=store
        self.root=Path(root)
        self.local_lock=RLock()
        for kind in ('manual','auto'):
            (self.root/kind).mkdir(parents=True,exist_ok=True)
            (self.root/'originals'/kind).mkdir(parents=True,exist_ok=True)
            (self.root/'layers'/kind).mkdir(parents=True,exist_ok=True)
        (self.root/'library').mkdir(parents=True,exist_ok=True)
        with store.db() as c:
            init_bindings(c)
            c.execute("""CREATE TABLE IF NOT EXISTS picon_attempts(
                channel TEXT NOT NULL, scope TEXT NOT NULL,
                attempted_at TEXT NOT NULL, result TEXT NOT NULL,
                PRIMARY KEY(channel,scope))""")
            c.execute("CREATE TABLE IF NOT EXISTS picon_migrations (id TEXT PRIMARY KEY)")
            c.execute("CREATE TABLE IF NOT EXISTS picon_processing (channel TEXT, kind TEXT, payload TEXT NOT NULL, PRIMARY KEY(channel,kind))")
            c.execute("CREATE TABLE IF NOT EXISTS picon_profile (id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL)")
            c.execute("CREATE TABLE IF NOT EXISTS picon_backgrounds (channel TEXT PRIMARY KEY, payload TEXT NOT NULL)")
            c.execute("BEGIN IMMEDIATE")
            if not c.execute("SELECT 1 FROM picon_migrations WHERE id=?",("header-selector-v20",)).fetchone():
                c.execute("DELETE FROM picon_attempts WHERE result=?",("Логотип не распознан",))
                c.execute("INSERT INTO picon_migrations VALUES (?)",("header-selector-v20",))
            if not c.execute("SELECT 1 FROM picon_migrations WHERE id=?",("default-profile-v27",)).fetchone():
                row=c.execute("SELECT payload FROM picon_profile WHERE id=1").fetchone()
                old_default={**DEFAULT,"width":220,"height":132,"padding":8}
                if row and {**DEFAULT,**json.loads(row[0])}==old_default:
                    c.execute("UPDATE picon_profile SET payload=? WHERE id=1",(json.dumps(DEFAULT),))
                c.execute("INSERT INTO picon_migrations VALUES (?)",("default-profile-v27",))

    def path(self,cid,kind):
        if not ID.fullmatch(cid) or kind not in ('manual','auto'):
            raise ValueError('Invalid picon ID')
        return self.root/kind/(cid+'.png')

    def get(self,cid):
        if not ID.fullmatch(cid): return None,None
        with self.store.db() as db:
            row=db.execute('SELECT digest FROM picon_bindings WHERE channel=?',(cid,)).fetchone()
        if row:
            path=bound_path(self.root,row[0])
            # A missing approved original is a storage error, not
            # permission to fall back to (or download) a provider logo.
            return (path if path and path.is_file() else None),'library'
        for kind in ('manual','auto'):
            p=self.path(cid,kind)
            if p.is_file(): return p,kind
        return None,None

    def covered(self,cid):
        path,kind=self.get(cid)
        return bool(path or kind=='library')

    def describe(self,cid):
        path,kind=self.get(cid)
        revision=''
        if path:
            try: revision=path.stem if kind=='library' else str(path.stat().st_mtime_ns)
            except FileNotFoundError: path=None
        return {'picon':'/picons/'+cid+'.png' if path else '',
                'picon_kind':kind,'picon_revision':revision}

    def url(self,cid):
        p,kind=self.get(cid)
        return '/picons/'+cid+'.png' if p else ''

    def retire_provider(self,cid):
        # Caller has already committed a verified library assignment.
        with self.local_lock:
            removed=0
            for path in (self.path(cid,'auto'),self.original_path(cid,'auto'),self.layer_path(cid,'auto')):
                if path.is_file():
                    path.unlink()
                    removed+=1
            with self.store.db() as db:
                db.execute("DELETE FROM picon_processing WHERE channel=? AND kind='auto'",(cid,))
                db.execute("DELETE FROM picon_attempts WHERE channel=? AND scope NOT LIKE '%:names'",(cid,))
            return removed

    def cleanup_assigned(self):
        """Retry interrupted provider cleanup, never delete an unverified replacement."""
        with self.local_lock:
            with self.store.db() as db:
                assigned=bindings(db)
                pending={r[0] for r in db.execute("SELECT channel FROM picon_processing WHERE kind='auto'")}
                pending.update(r[0] for r in db.execute("SELECT DISTINCT channel FROM picon_attempts WHERE scope NOT LIKE '%:names'"))
            removed=0
            for cid,digest in assigned.items():
                try:
                    if not ID.fullmatch(cid): continue
                    if cid not in pending and not any(p.exists() for p in (self.path(cid,'auto'),self.original_path(cid,'auto'),self.layer_path(cid,'auto'))): continue
                    replacement=bound_path(self.root,digest)
                    if not replacement or not replacement.is_file() or hashlib.sha256(replacement.read_bytes()).hexdigest()!=digest:
                        log.warning('Missing or damaged approved picon: %s',cid)
                        continue
                    removed+=self.retire_provider(cid)
                except (OSError,ValueError,sqlite3.DatabaseError) as exc:
                    log.warning('Provider cleanup %s: %s',cid,exc)
            return removed

    def original_path(self,cid,kind):
        self.path(cid,kind)
        return self.root/'originals'/kind/(cid+'.bin')

    def layer_path(self,cid,kind):
        self.path(cid,kind)
        return self.root/'layers'/kind/(cid+'.png')

    def backgrounds(self):
        with self.store.db() as c:
            return {cid:style(json.loads(raw)) for cid,raw in c.execute('SELECT channel,payload FROM picon_backgrounds')}

    def background(self,cid=''):
        values=self.backgrounds()
        return values.get(cid,values.get('',style()))

    def set_background(self,cid,value):
        if cid: self.path(cid,'auto')
        with self.store.db() as c:
            if value is None:
                c.execute('DELETE FROM picon_backgrounds WHERE channel=?',(cid,))
            else:
                value=style(value)
                if value['preset']=='custom' and not (self.root/'custom-background.bin').is_file():
                    raise ValueError('Upload a custom background first')
                c.execute('INSERT OR REPLACE INTO picon_backgrounds VALUES (?,?)',(cid,json.dumps(value)))
        return self.background(cid)

    def upload_background(self,data):
        decode(data)
        self.atomic_write(self.root/'custom-background.bin',data)

    def composite(self,layer,settings):
        raw=None
        if settings['preset']=='custom':
            path=self.root/'custom-background.bin'
            if path.exists(): raw=path.read_bytes()
        with Image.open(io.BytesIO(layer),formats=['PNG']) as img:
            return encode(compose(img.convert('RGBA'),settings,raw))

    def profile(self):
        with self.store.db() as c:
            row=c.execute('SELECT payload FROM picon_profile WHERE id=1').fetchone()
        return profile(json.loads(row[0]) if row else None)

    def set_profile(self,value):
        p=profile(value)
        with self.store.db() as c:
            c.execute('INSERT OR REPLACE INTO picon_profile VALUES (1,?)',(json.dumps(p),))
        return p

    def metadata(self):
        with self.store.db() as c:
            return {(cid,kind):json.loads(raw) for cid,kind,raw in c.execute('SELECT channel,kind,payload FROM picon_processing')}

    @staticmethod
    def atomic_write(target,data):
        fd,tmp=tempfile.mkstemp(dir=target.parent,prefix='.picon-')
        try:
            with os.fdopen(fd,'wb') as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp,target)
        finally:
            if os.path.exists(tmp): os.unlink(tmp)

    def record_processing(self,cid,kind,meta,legacy):
        meta={**meta,'legacy_original':legacy,'last_processed_at':datetime.now(timezone.utc).isoformat()}
        with self.store.db() as c:
            c.execute('INSERT OR REPLACE INTO picon_processing VALUES (?,?,?)',
                      (cid,kind,json.dumps(meta)))
        return meta

    def save(self,cid,data,kind='manual'):
        with self.local_lock:
            if self.get(cid)[1]=='library':
                raise ValueError('Сначала снимите назначение из собственной библиотеки')
            target=self.path(cid,kind)
            encoded,meta=process(data,self.profile())
            # Original bytes are retained, never served as untrusted raw content.
            self.atomic_write(self.original_path(cid,kind),data)
            background=self.background(cid)
            result=self.composite(encoded,background)
            self.atomic_write(self.layer_path(cid,kind),encoded)
            self.atomic_write(target,result)
            return self.record_processing(cid,kind,{**meta,'background':background},False)

    def source(self,cid,kind):
        target=self.original_path(cid,kind)
        if target.is_file():
            legacy=self.metadata().get((cid,kind),{}).get('legacy_original',False)
            return target.read_bytes(),legacy
        # Older versions retained only normalized PNG: preserve that file as
        # the best available source, clearly marked as not the true original.
        old=self.path(cid,kind)
        if not old.is_file(): raise ValueError('No local picon')
        return old.read_bytes(),True

    def preview(self,cid,settings=None,original=False,background=None):
        with self.local_lock:
            path,kind=self.get(cid)
            if not kind: raise ValueError('No local picon')
            if kind=='library':
                if path is None: raise ValueError('Назначенный пикон отсутствует на диске')
                return path.read_bytes()
            data,_=self.source(cid,kind)
            return preview_original(data) if original else self.composite(process(data,settings)[0],style(background) if background is not None else self.background(cid))

    def reprocess(self,cid,kind,settings=None,restore=False):
        with self.local_lock:
            data,legacy=self.source(cid,kind)
            encoded,meta=process(data,settings,restore=restore)
            original=self.original_path(cid,kind)
            if not original.exists(): self.atomic_write(original,data)
            background=style() if restore else self.background(cid)
            result=self.composite(encoded,background)
            self.atomic_write(self.layer_path(cid,kind),encoded)
            self.atomic_write(self.path(cid,kind),result)
            return self.record_processing(cid,kind,{**meta,'background':background},legacy)

    def restyle(self,cid,kind):
        with self.local_lock:
            layer=self.layer_path(cid,kind)
            meta=self.metadata().get((cid,kind),{})
            if not layer.is_file():
                # Pre-0.0.1.29 PNGs were transparent; preserve before adding a background.
                data=self.path(cid,kind).read_bytes()
                if not self.original_path(cid,kind).exists():
                    self.atomic_write(self.original_path(cid,kind),data)
                    meta['legacy_original']=True
                self.atomic_write(layer,data)
            bg=self.background(cid)
            result=self.composite(layer.read_bytes(),bg)
            self.atomic_write(self.path(cid,kind),result)
            return self.record_processing(cid,kind,{**meta,'background':bg},meta.get('legacy_original',False))

    def remove(self,cid):
        with self.local_lock:
            for kind in ('manual','auto'):
                self.path(cid,kind).unlink(missing_ok=True)
                self.original_path(cid,kind).unlink(missing_ok=True)
                self.layer_path(cid,kind).unlink(missing_ok=True)
            with self.store.db() as c:
                c.execute('DELETE FROM picon_attempts WHERE channel=?',(cid,))
                c.execute('DELETE FROM picon_processing WHERE channel=?',(cid,))
                c.execute('DELETE FROM picon_backgrounds WHERE channel=?',(cid,))
                c.execute('DELETE FROM picon_bindings WHERE channel=?',(cid,))

    def select(self,ids,scope,interval,limit,now=None):
        now=now or datetime.now(timezone.utc)
        cutoff=now-timedelta(hours=interval)
        with self.store.db() as c:
            attempts=dict(c.execute('SELECT channel,attempted_at FROM picon_attempts WHERE scope=?',(scope,)))
        due=[]
        for cid in ids:
            if not ID.fullmatch(cid): continue
            if self.covered(cid): continue
            stamp=attempts.get(cid)
            if stamp and datetime.fromisoformat(stamp)>cutoff: continue
            due.append((False,stamp or '',cid))
        return [cid for _,_,cid in sorted(due)[:limit]]

    def record(self,cid,scope,result,now=None):
        with self.store.db() as c:
            c.execute('INSERT OR REPLACE INTO picon_attempts VALUES (?,?,?,?)',
                      (cid,scope,(now or datetime.now(timezone.utc)).isoformat(),result[:250]))

    def attempts(self,scope):
        with self.store.db() as c:
            return {cid:{'last_attempt':stamp,'result':result} for cid,stamp,result in c.execute(
                'SELECT channel,attempted_at,result FROM picon_attempts WHERE scope=?',(scope,))}

log=logging.getLogger(__name__)

class CDNStatus(ValueError):
    def __init__(self,status):
        self.status=status
        super().__init__(f'CDN HTTP {status}')

class CDN:
    def __init__(self,agent,wait,*,hosts=None,require_robots=False):
        self.hosts=frozenset(CDN_HOSTS if hosts is None else hosts)
        self.require_robots=require_robots
        self.agent=agent
        self.wait=wait
        self.robots={}
        self.client=httpx.Client(timeout=15,follow_redirects=False,trust_env=False,
                                 headers={'User-Agent':agent,'Accept-Encoding':'identity'})
    def close(self): self.client.close()
    def read(self,url,limit):
        self.wait()
        try:
            with self.client.stream('GET',url) as r:
                if r.status_code in (401,403,429) or 300<=r.status_code<400 or r.status_code>=500:
                    raise StopSource(f'CDN HTTP {r.status_code}: stopping (no bypass)')
                if r.status_code!=200: raise CDNStatus(r.status_code)
                return read_body(r,limit)
        except httpx.HTTPError as exc:
            raise StopSource(f'CDN network error: {exc}') from exc
    def fetch(self,url):
        url=image_url(url)
        if not url or urlsplit(url).netloc not in self.hosts:
            raise ValueError('Unverified image host; not downloaded')
        host=urlsplit(url).netloc
        if host not in self.robots:
            robots=RobotFileParser()
            try:
                raw=self.read('https://'+host+'/robots.txt',256*1024)
            except CDNStatus as exc:
                # RFC 9309 §2.3.1.3: absent robots resource is not a
                # prohibition. Limit this exception to 404/410 on robots.txt.
                if self.require_robots or exc.status not in (404,410):
                    raise StopSource(f'Cannot verify CDN robots.txt: {exc}') from exc
                log.info('CDN %s: robots.txt absent (HTTP %d)',host,exc.status)
                robots.allow_all=True
            except ValueError as exc:
                raise StopSource(f'Cannot verify CDN robots.txt: {exc}') from exc
            else:
                text=raw.decode('utf-8',errors='replace')
                if self.require_robots and not re.search(r'(?im)^\s*user-agent\s*:',text):
                    raise StopSource('Cannot verify CDN robots.txt')
                robots.parse(text.splitlines())
            self.robots[host]=robots
        robots=self.robots[host]
        if not robots.can_fetch(self.agent,url):
            raise StopSource('CDN robots.txt disallows image')
        # Conservative extra wait when CDN advertises a longer crawl delay.
        import time
        delay=robots.crawl_delay(self.agent) or 0
        if delay: time.sleep(delay)
        return self.read(url,MAX_BYTES)
