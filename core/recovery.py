"""Persistent per-source recovery policy for collection runs, not HTTP retries."""
from datetime import datetime,timedelta,timezone

RETRY_MINUTES=(15,30,60,120,240)


class Recovery:
    def __init__(self,store):
        self.store=store
        with store.db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS source_recovery (
                source TEXT PRIMARY KEY, attempts INTEGER NOT NULL,
                retry_at TEXT, reason TEXT NOT NULL, blocked INTEGER NOT NULL)""")

    def all(self):
        with self.store.db() as db:
            return {name:{'attempts':attempts,'retry_at':retry_at,'reason':reason,'blocked':bool(blocked)}
                    for name,attempts,retry_at,reason,blocked in db.execute(
                        'SELECT source,attempts,retry_at,reason,blocked FROM source_recovery')}

    def fail(self,name,reason,*,temporary,now=None):
        now=now or datetime.now(timezone.utc)
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            old=db.execute('SELECT attempts,blocked FROM source_recovery WHERE source=?',(name,)).fetchone()
            attempts=(old[0] if old else 0)+1
            blocked=not temporary or bool(old and old[1]) or attempts>len(RETRY_MINUTES)
            retry_at=None if blocked else (now+timedelta(minutes=RETRY_MINUTES[attempts-1])).isoformat()
            reason=str(reason)[:500]
            db.execute('INSERT OR REPLACE INTO source_recovery VALUES (?,?,?,?,?)',
                       (name,attempts,retry_at,reason,int(blocked)))
        return {'attempts':attempts,'retry_at':retry_at,'reason':reason,'blocked':blocked}

    def clear(self,name):
        with self.store.db() as db:
            db.execute('DELETE FROM source_recovery WHERE source=?',(name,))


