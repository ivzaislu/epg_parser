"""Bounded single-snapshot XMLTV cache, shared by plain and gzip endpoints.

SQLite data_version is compared on one persistent connection. Any committed
database change invalidates the cache, even when made by another connection.
No database lock is held while serializing, compressing or sending the feed.
"""
import gzip
import os
import sqlite3
import threading
import time
import logging
from pathlib import Path

log=logging.getLogger(__name__)
MAX_CACHED_BYTES=32*1024*1024


class ExportCache:
    def __init__(self,db_path,picon_root,*,max_bytes=MAX_CACHED_BYTES):
        self.db_path=Path(db_path)
        self.picon_root=Path(picon_root)
        self.max_bytes=max_bytes
        self.lock=threading.Lock()
        self.db=None
        self.key=None
        self.compressed=None
        self.last_generation=None
        self.expires_at=None

    def info(self,prepare):
        # Never block the dashboard behind a large export build.
        if not self.lock.acquire(blocking=False):
            return {'cache_state':'busy','last_generation':self.last_generation}
        try:
            context,_=prepare()
            current=self.compressed is not None and self.key==(context,self.revision()) and self.valid_time()
            return {'cache_state':'ready' if current else 'empty','last_generation':self.last_generation}
        finally:
            self.lock.release()

    def valid_time(self):
        return self.expires_at is None or time.time()<self.expires_at

    def close(self):
        with self.lock:
            self.key=self.compressed=None
            if self.db is not None:
                self.db.close()
                self.db=None

    def revision(self):
        if self.db is None:
            self.db=sqlite3.connect(self.db_path,timeout=30,check_same_thread=False)
        version=self.db.execute('PRAGMA data_version').fetchone()[0]
        # Include the actual served PNGs, not only database metadata:
        # picons can also be added, removed or replaced independently.
        icons=[]
        for kind in ('manual','auto'):
            try:
                with os.scandir(self.picon_root/kind) as entries:
                    for entry in entries:
                        if not entry.name.endswith('.png'): continue
                        try:
                            if not entry.is_file(): continue
                            stat=entry.stat()
                        except FileNotFoundError:
                            continue
                        icons.append((kind,entry.name,stat.st_mtime_ns,stat.st_size,stat.st_ino))
            except FileNotFoundError:
                continue
        return version,tuple(sorted(icons))

    def get(self,prepare,*,compressed):
        """prepare() returns a semantic key and a builder for that exact context.

        Serialize only one miss at a time; a changed revision during generation
        is served as that request's snapshot but never retained for future use.
        Keep only one bounded gzip representation to avoid retaining huge XML.
        """
        raw=None
        with self.lock:
            context,build=prepare()
            key=(context,self.revision())
            if key==self.key and self.compressed is not None and self.valid_time():
                packed=self.compressed
                log.debug('XMLTV cache hit: gzip=%d bytes',len(packed))
            else:
                self.key=self.compressed=None
                before=time.monotonic()
                built=build()
                raw,expiry=built if isinstance(built,tuple) else (built,None)
                packed=gzip.compress(raw,compresslevel=6,mtime=0)
                final_context,_=prepare()
                stable=(final_context,self.revision())==key
                retained=stable and len(packed)<=self.max_bytes and (expiry is None or time.time()<expiry)
                if retained:
                    self.key,self.compressed=key,packed
                    self.expires_at=expiry
                elapsed=time.monotonic()-before
                self.last_generation={'xml_bytes':len(raw),'gzip_bytes':len(packed),'seconds':round(elapsed,3)}
                log.info('XMLTV generated: xml=%d gzip=%d elapsed=%.2fs cached=%s',
                         len(raw),len(packed),elapsed,retained)
        if compressed:
            return packed
        return raw if raw is not None else gzip.decompress(packed)
