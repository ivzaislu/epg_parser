"""Persistent fair channel selection and scoped schedule freshness."""
import json
from datetime import datetime, timedelta, timezone

def collection_scope(cfg):
    # A different region/timezone must not reuse schedule dates from old settings.
    return json.dumps({'region':str(cfg.get('region','')), 'timezone':cfg['timezone']},
                      sort_keys=True)

class Progress:
    def __init__(self, store):
        self.store = store

    def select(self, name, cfg, candidates, limit):
        scope = collection_scope(cfg)
        with self.store.db() as c:
            attempts = dict(c.execute('SELECT channel,attempted_at FROM channel_attempts WHERE source=? AND scope=?',(name,scope)))
            # Pre-0.0.1.16 successful saves are useful ordering hints, not
            # reliable cache provenance. Only use them for the old catalogue scope.
            old = c.execute('SELECT scope FROM source_catalogues WHERE source=?',(name,)).fetchone()
            if old and collection_scope(json.loads(old[0])) == scope:
                legacy = c.execute("""SELECT ch.id,MAX(u.updated_at) FROM schedule_updates u
                    JOIN channels ch ON ch.id=u.channel WHERE ch.source=? AND u.cache_scope IS NULL
                    GROUP BY ch.id""",(name,)).fetchall()
                for cid, stamp in legacy:
                    key = cid.removeprefix(name+'.')
                    attempts.setdefault(key,stamp)
        # Stable ordering: untouched first, then least recently attempted.
        # An ID, not an array offset, makes catalogue insertion/reordering safe.
        ordered = sorted(candidates, key=lambda ch: (attempts.get(ch.id,''),int(ch.id) if ch.id.isdecimal() else 0,ch.id))
        return ordered if limit is None else ordered[:limit]

    def finish_channel(self,name,cfg,channel,now=None):
        stamp = (now or datetime.now(timezone.utc)).isoformat()
        with self.store.db() as c:
            c.execute('INSERT OR REPLACE INTO channel_attempts VALUES (?,?,?,?)',
                      (name,collection_scope(cfg),channel.id,stamp))

    def fresh_days(self,name,cfg,channel,now=None):
        now=now or datetime.now(timezone.utc)
        cutoff=(now-timedelta(hours=cfg['interval_hours'])).isoformat()
        with self.store.db() as c:
            return {row[0] for row in c.execute("""SELECT u.day FROM schedule_updates u
                WHERE u.channel=? AND u.cache_scope=? AND u.updated_at>=? AND u.updated_at<=?
                AND EXISTS (SELECT 1 FROM programmes p WHERE p.channel=u.channel AND p.day=u.day)""",
                (name+'.'+channel.id,collection_scope(cfg),cutoff,now.isoformat()))}

    def save_diagnostic(self,name,cfg,channel,result):
        stamp=datetime.now(timezone.utc).isoformat()
        payload={**result,'id':channel.id,'name':channel.name,'name_verified':channel.name_verified,
                 'region':str(cfg.get('region','')),'timezone':cfg['timezone'],'attempted_at':stamp,'url':channel.url}
        with self.store.db() as c:
            c.execute('INSERT OR REPLACE INTO channel_diagnostics VALUES (?,?,?,?,?)',
                      (name,collection_scope(cfg),channel.id,stamp,json.dumps(payload,ensure_ascii=False)))
        return payload

    def diagnostics(self,name,cfg):
        with self.store.db() as c:
            return [json.loads(row[0]) for row in c.execute(
                'SELECT payload FROM channel_diagnostics WHERE source=? AND scope=? ORDER BY attempted_at DESC,channel',
                (name,collection_scope(cfg)))]
