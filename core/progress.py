"""Persistent fair channel selection and scoped schedule freshness."""
import json
from core.diagnostics import partial_reason
from datetime import datetime, timedelta, timezone

def collection_scope(cfg):
    # A different region/timezone must not reuse schedule dates from old settings.
    return json.dumps({'region':str(cfg.get('region','')), 'timezone':cfg['timezone']},
                      sort_keys=True)

def retry_after(row, cfg):
    """Negative cache is scoped to the exact region/timezone, not the channel name."""
    if not row or not row.get('attempted_at'): return None
    status=row.get('status')
    kinds={d.get('kind') for d in row.get('days',{}).values()}
    if status in ('complete','cached','interrupted','running','unknown'): return None
    if status=='region_unavailable' or 'region_unavailable' in kinds: hours=168
    elif status=='not_published': hours=24
    else: hours=max(6,int(cfg['interval_hours']))
    return datetime.fromisoformat(row['attempted_at'])+timedelta(hours=hours)

def effective_scope(cfg,assignment):
    if assignment and assignment.get('region'):
        return {**cfg,'region':assignment['region'],'timezone':assignment['timezone']}
    return cfg

class Progress:
    def __init__(self, store):
        self.store = store

    def select(self, name, cfg, candidates, limit, assignments=None, now=None):
        scope = collection_scope(cfg)
        assignments=assignments or {}
        now=now or datetime.now(timezone.utc)
        with self.store.db() as c:
            attempts = {(sc,cid):stamp for sc,cid,stamp in c.execute('SELECT scope,channel,attempted_at FROM channel_attempts WHERE source=?',(name,))}
            diagnostics={(sc,cid):json.loads(raw) for sc,cid,raw in c.execute('SELECT scope,channel,payload FROM channel_diagnostics WHERE source=?',(name,))}
            # Pre-0.0.1.16 successful saves are useful ordering hints, not
            # reliable cache provenance. Only use them for the old catalogue scope.
            old = c.execute('SELECT scope FROM source_catalogues WHERE source=?',(name,)).fetchone()
            if old and collection_scope(json.loads(old[0])) == scope:
                legacy = c.execute("""SELECT ch.id,MAX(u.updated_at) FROM schedule_updates u
                    JOIN channels ch ON ch.id=u.channel WHERE ch.source=? AND u.cache_scope IS NULL
                    GROUP BY ch.id""",(name,)).fetchall()
                for cid, stamp in legacy:
                    key = cid.removeprefix(name+'.')
                    attempts.setdefault((scope,key),stamp)
        # Stable ordering: untouched first, then least recently attempted.
        # An ID, not an array offset, makes catalogue insertion/reordering safe.
        eligible=[]
        for ch in candidates:
            a=assignments.get(ch.id,{})
            if a.get('excluded'): continue
            local=effective_scope(cfg,a); key=(collection_scope(local),ch.id)
            row=diagnostics.get(key)
            until=retry_after(row,local) if name=='yandex' else None
            if until and until>now: continue
            # A just-completed targeted refresh is a real attempt too.
            stamp=max(attempts.get(key,''),row.get('attempted_at','') if row else '')
            eligible.append((stamp,int(ch.id) if ch.id.isdecimal() else 0,ch.id,ch))
        ordered=[item[3] for item in sorted(eligible,key=lambda item:item[:3])]
        return ordered if limit is None else ordered[:limit]

    def finish_channel(self,name,cfg,channel,now=None):
        stamp = (now or datetime.now(timezone.utc)).isoformat()
        with self.store.db() as c:
            c.execute('INSERT OR REPLACE INTO channel_attempts VALUES (?,?,?,?)',
                      (name,collection_scope(cfg),channel.id,stamp))

    def fresh_snapshot(self,name,cfg,now=None):
        """One read for the source, with exact scope and existing programme rows.

        The collection lock excludes other application writers. Each channel is
        visited at most once in a run. Recheck age at use time; a long run must
        not extend the configured freshness interval.
        """
        now=now or datetime.now(timezone.utc)
        cutoff=(now-timedelta(hours=cfg['interval_hours'])).isoformat()
        result={}
        with self.store.db() as c:
            for cid,scope,day,stamp in c.execute("""SELECT u.channel,u.cache_scope,u.day,u.updated_at
                FROM channels ch JOIN schedule_updates u ON ch.id=u.channel
                WHERE ch.source=? AND u.cache_scope IS NOT NULL
                AND u.updated_at>=? AND u.updated_at<=?
                AND EXISTS (SELECT 1 FROM programmes p WHERE p.channel=u.channel AND p.day=u.day)""",
                (name,cutoff,now.isoformat())):
                result.setdefault((cid,scope),{})[day]=stamp
        return result

    def fresh_days(self,name,cfg,channel,now=None,*,snapshot=None):
        now=now or datetime.now(timezone.utc)
        cutoff=(now-timedelta(hours=cfg['interval_hours'])).isoformat()
        if snapshot is not None:
            rows=snapshot.get((name+'.'+channel.id,collection_scope(cfg)),{})
            return {day for day,stamp in rows.items() if cutoff<=stamp<=now.isoformat()}
        with self.store.db() as c:
            return {row[0] for row in c.execute("""SELECT u.day FROM schedule_updates u
                WHERE u.channel=? AND u.cache_scope=? AND u.updated_at>=? AND u.updated_at<=?
                AND EXISTS (SELECT 1 FROM programmes p WHERE p.channel=u.channel AND p.day=u.day)""",
                (name+'.'+channel.id,collection_scope(cfg),cutoff,now.isoformat()))}

    def save_diagnostic(self,name,cfg,channel,result,*,finished=False):
        stamp=datetime.now(timezone.utc).isoformat()
        payload={**result,'id':channel.id,'name':channel.name,'name_verified':channel.name_verified,
                 'region':str(cfg.get('region','')),'timezone':cfg['timezone'],'attempted_at':stamp,'url':channel.url}
        with self.store.db() as c:
            c.execute('INSERT OR REPLACE INTO channel_diagnostics VALUES (?,?,?,?,?)',
                      (name,collection_scope(cfg),channel.id,stamp,json.dumps(payload,ensure_ascii=False)))
            if finished:
                c.execute('INSERT OR REPLACE INTO channel_attempts VALUES (?,?,?,?)',
                          (name,collection_scope(cfg),channel.id,stamp))
        return payload

    def diagnostics(self,name,cfg):
        with self.store.db() as c:
            return [json.loads(row[0]) for row in c.execute(
                'SELECT payload FROM channel_diagnostics WHERE source=? AND scope=? ORDER BY attempted_at DESC,channel',
                (name,collection_scope(cfg)))]

    def all_diagnostics(self,name):
        with self.store.db() as c:
            return [(scope,cid,json.loads(raw)) for scope,cid,raw in c.execute(
                'SELECT scope,channel,payload FROM channel_diagnostics WHERE source=? ORDER BY attempted_at DESC',(name,))]

    def current_diagnostics(self,name,cfg,assignments,now=None):
        now=now or datetime.now(timezone.utc)
        rows=self.all_diagnostics(name)
        latest={}
        by_scope={}
        for scope,cid,row in rows:
            latest.setdefault(cid,row)
            by_scope[(scope,cid)]=row
        output=[]
        for cid in dict.fromkeys([*latest,*assignments]):
            a=assignments.get(cid,{})
            local=effective_scope(cfg,a)
            row=by_scope.get((collection_scope(local),cid))
            old=latest.get(cid,{})
            if row:
                result=dict(row)
            else:
                result={'id':cid,'name':old.get('name',cid),'name_verified':old.get('name_verified',False),
                        'status':'unknown','expected':0,'days':{},'attempted_at':None,
                        'url':a.get('url') or old.get('url',''),'region':str(local.get('region','')),
                        'timezone':local['timezone'],'previous_status':old.get('status')}
            until=retry_after(row,local) if name=='yandex' else None
            result.update(partial_reason=partial_reason(result),assignment=a,retry_after=until.isoformat() if until else None,
                          retry_ready=not a.get('excluded') and (until is None or until<=now))
            output.append(result)
        return output

    def saved_links(self,name):
        links={}
        for _,cid,row in self.all_diagnostics(name):
            if row.get('url'): links.setdefault(cid,row)
        return links
