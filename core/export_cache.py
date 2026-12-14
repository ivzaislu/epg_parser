"""Bounded multi-profile XMLTV cache, shared by plain and gzip endpoints.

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
from collections import OrderedDict

log=logging.getLogger(__name__)
MAX_CACHED_BYTES=32*1024*1024
MAX_CACHED_FEEDS=8


class ExportCache:
    def __init__(self,db_path,picon_root,*,max_bytes=MAX_CACHED_BYTES,max_feeds=MAX_CACHED_FEEDS):
        self.db_path=Path(db_path)
        self.picon_root=Path(picon_root)
        self.max_bytes=max_bytes
        self.max_feeds=max_feeds
        self.entries=OrderedDict()
        self.cached_bytes=0
        self.cached_revision=None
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
            revision=self.revision()
            self._sync(revision)
            entry=self.entries.get(context)
            return {'cache_state':'ready' if entry is not None else 'empty',
                    'last_generation':entry[2] if entry else self.last_generation}
        finally:
            self.lock.release()

    def valid_time(self):
        return self.expires_at is None or time.time()<self.expires_at

    def _drop(self,context):
        packed,_,_=self.entries.pop(context)
        self.cached_bytes-=len(packed)
        if self.key is not None and self.key[0]==context:
            self.key=self.compressed=self.expires_at=None

    def _sync(self,revision):
        if revision!=self.cached_revision:
            self.entries.clear()
            self.cached_bytes=0
            self.key=self.compressed=self.expires_at=None
            self.cached_revision=revision
        now=time.time()
        for context,(_,expiry,_) in list(self.entries.items()):
            if expiry is not None and now>=expiry: self._drop(context)
        while self.entries and (self.cached_bytes>self.max_bytes or len(self.entries)>self.max_feeds):
            self._drop(next(iter(self.entries)))

    def close(self):
        with self.lock:
            self.entries.clear()
            self.cached_bytes=0
            self.cached_revision=None
            self.key=self.compressed=self.expires_at=None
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
        """One generation at a time; retain up to eight recently used feeds.

        The memory budget is global, not per profile. A revision change
        invalidates every feed. Plain XML is decompressed on cache hits.
        """
        raw=None
        with self.lock:
            context,build=prepare()
            revision=self.revision()
            self._sync(revision)
            entry=self.entries.get(context)
            if entry is not None:
                packed,expiry,stats=entry
                self.entries.move_to_end(context)
                self.key,self.compressed,self.expires_at=(context,revision),packed,expiry
                log.debug('XMLTV cache hit: gzip=%d bytes',len(packed))
            else:
                self.key=self.compressed=self.expires_at=None
                before=time.monotonic()
                built=build()
                raw,expiry=built if isinstance(built,tuple) else (built,None)
                packed=gzip.compress(raw,compresslevel=6,mtime=0)
                # A profile may be deleted while its snapshot is serialized.
                # Serve the already-built snapshot, but do not retain it.
                try:
                    final_context,_=prepare()
                except KeyError:
                    final_context=None
                final_revision=self.revision()
                self._sync(final_revision)
                stable=final_context==context and final_revision==revision
                retained=(stable and self.max_feeds>0 and len(packed)<=self.max_bytes
                          and (expiry is None or time.time()<expiry))
                elapsed=time.monotonic()-before
                stats={'xml_bytes':len(raw),'gzip_bytes':len(packed),'seconds':round(elapsed,3)}
                self.last_generation=stats
                if retained:
                    while self.entries and (self.cached_bytes+len(packed)>self.max_bytes
                                            or len(self.entries)>=self.max_feeds):
                        self._drop(next(iter(self.entries)))
                    self.entries[context]=(packed,expiry,stats)
                    self.cached_bytes+=len(packed)
                    self.key,self.compressed,self.expires_at=(context,revision),packed,expiry
                log.info('XMLTV generated: xml=%d gzip=%d elapsed=%.2fs cached=%s',
                         len(raw),len(packed),elapsed,retained)
        if compressed:
            return packed
        return raw if raw is not None else gzip.decompress(packed)
