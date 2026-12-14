"""Read-time routing of confirmed channel groups; no copied SQLite schedules.

Choose a whole source broadcast day, not individual broadcasts from several
providers. Keep raw IDs and metadata. Scope/timezone mismatches cannot supply
another ID. Old or unscoped raw data remain available under their own ID.
"""
import json
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from core.progress import collection_scope, effective_scope
from core.group_guard import holds
from core.channel_time_versions import compatible


def routing_enabled(config):
    return config.get('group_routing',True) is True


class GroupRouter:
    def __init__(self,groups,config,known_sources,now=None,targets=None,*,measure=False):
        self.groups=groups
        self.config=config
        self.known=set(known_sources)
        self.now=(now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        self.targets=None if targets is None else set(targets)
        self.expires_at=None
        self.measure=measure
        self.metrics={}
        self.trace=False
        self.origins={}

    def _expire(self,stamp,hours):
        expiry=(stamp+timedelta(hours=hours)).timestamp()
        if expiry>self.now.timestamp():
            self.expires_at=expiry if self.expires_at is None else min(expiry,self.expires_at)

    def __call__(self,db,channels,rows):
        # Called inside the same read transaction as the raw snapshot.
        self.metrics={'channel_days':0,'from_other_id':0,'from_reserve':0,'own_unverified':0}
        held=holds(db)
        groups=[g for g in self.groups._list(db) if len(g['members'])>1 and g['id'] not in held and compatible(g['members'])]
        if not groups:
            return rows
        assignments={cid:json.loads(raw) for cid,raw in db.execute('SELECT channel,payload FROM channel_regions')} if db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='channel_regions'").fetchone() else {}
        configs=self.config.get('sources',{})
        raw_ids={r[0] for r in channels}
        by_group={}
        local={}
        for g in groups:
            for m in g['members']:
                cid,source=m['id'],m['source']
                if cid not in raw_ids or source not in self.known: continue
                by_group[cid]=g
                cfg=configs.get(source)
                if not cfg: continue
                a=assignments.get(cid.split('.',1)[1],{}) if source=='yandex' else {}
                cfg=effective_scope(cfg,a)
                local[cid]=(source,cfg,collection_scope(cfg),bool(a.get('excluded')))
        targets=set(by_group)
        if self.targets is not None: targets.intersection_update(self.targets)
        if not targets: return rows
        relevant={m['id'] for cid in targets for m in by_group[cid]['members']}
        day_rows=defaultdict(dict)
        keep=[]
        for row in rows:
            cid,day=row[0],row[6]
            if cid in relevant:
                day_rows[cid].setdefault(day,[]).append(row)
            if cid not in targets: keep.append(row)
        updates={}
        for cid in sorted(relevant):
            if cid not in local: continue
            for day,stamp,scope in db.execute('SELECT day,updated_at,cache_scope FROM schedule_updates WHERE channel=?',(cid,)):
                if day not in day_rows.get(cid,{}) or scope!=local[cid][2]: continue
                try:
                    value=datetime.fromisoformat(stamp)
                    if value.tzinfo is not None and value<=self.now:
                        updates[cid,day]=value
                except (TypeError,ValueError):
                    continue
        for target in sorted(targets):
            own=day_rows.get(target,{})
            if target not in local:
                keep.extend(r for day in own.values() for r in day)
                continue
            source,cfg,scope,_=local[target]
            members=[]
            for member in by_group[target]['members']:
                rid=member['id']
                if rid not in local: continue
                other,other_cfg,other_scope,excluded=local[rid]
                if not other_cfg.get('enabled') or excluded: continue
                if other_cfg['timezone']!=cfg['timezone']: continue
                if other==source and other_scope!=scope: continue
                members.append(rid)
            today=self.now.astimezone(ZoneInfo(cfg['timezone'])).date().isoformat()
            days=set(own)
            for rid in members: days.update(day_rows.get(rid,{}))
            for day in sorted(days):
                valid=[rid for rid in members if (rid,day) in updates]
                selected=None
                # Preserve archive preference. For current/future days fresh
                # candidates outrank stale ones; among fresh, priority wins.
                if day>=today:
                    fresh=[]
                    for rid in valid:
                        hours=min(int(cfg['interval_hours']),int(local[rid][1]['interval_hours']))
                        stamp=updates[rid,day]
                        self._expire(stamp,hours)
                        if self.now<stamp+timedelta(hours=hours): fresh.append(rid)
                    if fresh: selected=fresh[0]
                    elif valid: selected=max(valid,key=lambda rid:updates[rid,day])
                elif valid:
                    selected=valid[0]
                chosen=day_rows[selected][day] if selected else own.get(day,[])
                if self.trace and chosen: self.origins[target,day]=selected or target
                if self.measure and chosen and today<=day<=(self.now.astimezone(ZoneInfo(cfg['timezone'])).date()+timedelta(days=1)).isoformat():
                    self.metrics['channel_days']+=1
                    self.metrics['from_other_id']+=int(selected is not None and selected!=target)
                    self.metrics['from_reserve']+=int(selected is not None and selected!=by_group[target]['primary'])
                    self.metrics['own_unverified']+=int(selected is None)
                keep.extend((target,*r[1:]) for r in chosen)
            # A change of local calendar date can change archive preference.
            tomorrow=self.now.astimezone(ZoneInfo(cfg['timezone'])).date()+timedelta(days=1)
            midnight=datetime.combine(tomorrow,datetime.min.time(),ZoneInfo(cfg['timezone'])).timestamp()
            self.expires_at=midnight if self.expires_at is None else min(midnight,self.expires_at)
        # Match Store's existing normalization ordering across source/day
        # boundaries: latest broadcast day wins duplicate UTC starts.
        keep.sort(key=lambda r:r[6],reverse=True)
        keep.sort(key=lambda r:(r[0],r[1]))
        return keep
