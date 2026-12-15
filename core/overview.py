"""Read-only, bounded-rate dashboard metrics; no source requests."""
import os
import time
import threading
from datetime import datetime,timezone
from pathlib import Path
from core.store import archive_cutoff


def directory_bytes(root):
    total=0; seen=set()
    for folder,_,files in os.walk(root,followlinks=False):
        for name in files:
            try:
                path=Path(folder)/name
                if path.is_symlink(): continue
                stat=path.stat(); key=(stat.st_dev,stat.st_ino)
                if key not in seen:
                    seen.add(key); total+=stat.st_size
            except FileNotFoundError:
                continue
    return total


class Overview:
    def __init__(self,store,data):
        self.store=store
        self.data=Path(data)
        self.lock=threading.Lock()
        self.key=None
        self.sample=None
        self.sample_time=0
        self.started=time.monotonic()
        self.cpu_sample=(self.started,time.process_time())

    def statistics(self,days,now=None):
        now=now or datetime.now(timezone.utc)
        cutoff=archive_cutoff(days,now)
        with self.lock:
            tick=time.monotonic()
            if self.key==cutoff and self.sample is not None and tick-self.sample_time<60:
                return self.sample
            with self.store.db() as db:
                db.execute('BEGIN')
                channels=db.execute('SELECT id,source FROM channels').fetchall()
                # Same duplicate choice as Store.snapshot: latest broadcast day
                # for a channel/start among rows inside the archive window.
                counts=db.execute("""SELECT p.channel,COUNT(*),
                    SUM(CASE WHEN length(trim(coalesce(p.description,'')))>0 THEN 1 ELSE 0 END),
                    MIN(p.start),MAX(p.start)
                    FROM programmes p JOIN (
                        SELECT channel,start,MAX(day) AS day FROM programmes
                        WHERE start>=? OR stop>? GROUP BY channel,start
                    ) latest ON latest.channel=p.channel AND latest.start=p.start AND latest.day=p.day
                    GROUP BY p.channel""",(cutoff,cutoff)).fetchall()
            self.sample={'channels':channels,'counts':counts,
                         'picon_bytes':directory_bytes(self.data/'picons'),
                         'backup_bytes':directory_bytes(self.data/'backups'),
                         'sampled_at':datetime.now(timezone.utc).isoformat()}
            self.sample_time=time.monotonic()
            self.key=cutoff
            return self.sample

    def process(self):
        with self.lock:
            tick=time.monotonic()
            cpu=time.process_time()
            before,used=self.cpu_sample
            elapsed=tick-before
            percent=round(100*(cpu-used)/elapsed,1) if elapsed>=1 else None
            if elapsed>=1: self.cpu_sample=(tick,cpu)
        rss=None
        try:
            for line in Path('/proc/self/status').read_text().splitlines():
                if line.startswith('VmRSS:'):
                    rss=int(line.split()[1])*1024
                    break
        except (OSError,ValueError,IndexError):
            pass
        return {'uptime_seconds':int(tick-self.started),'process_cpu_percent':percent,
                'process_rss_bytes':rss}
