"""Measure the actual output timeline and its scoped collection provenance."""
from collections import Counter, defaultdict
from datetime import datetime, timedelta
import json
from core.progress import collection_scope, effective_scope


def scoped_updates(db,ids,config,now):
    assignments={}
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='channel_regions'").fetchone():
        assignments={cid:json.loads(payload) for cid,payload in db.execute('SELECT channel,payload FROM channel_regions')}
    local={}; updates={}
    for rid in ids:
        source,cid=rid.split('.',1)
        cfg=config.get('sources',{}).get(source)
        assignment=assignments.get(cid,{}) if source=='yandex' else {}
        if not cfg or not cfg.get('enabled') or assignment.get('excluded'): continue
        try:
            cfg=effective_scope(cfg,assignment)
            local[rid]=(collection_scope(cfg),int(cfg['interval_hours']))
        except (KeyError,ValueError,TypeError): continue
        for day,stamp,scope in db.execute('SELECT day,updated_at,cache_scope FROM schedule_updates WHERE channel=?',(rid,)):
            if scope!=local[rid][0]: continue
            try:
                dt=datetime.fromisoformat(stamp)
                if dt.tzinfo is not None and dt<=now: updates[rid,day]=dt
            except (TypeError,ValueError): continue
    return local,updates


def origin_status(target,source,day,local,updates,now):
    stamp=updates.get((source,day))
    if stamp is None or target not in local or source not in local:
        return 'unverified',None
    hours=min(local[target][1],local[source][1])
    return ('fresh' if now<stamp+timedelta(hours=hours) else 'stale'),stamp.isoformat()


def union_seconds(intervals):
    total=0; last=None
    for a,b in sorted(intervals):
        if last is None or a>=last: total+=(b-a).total_seconds();last=b
        elif b>last: total+=(b-last).total_seconds();last=b
    return total


def measure(rows,provenance,begin,end,primary):
    all_intervals=[]; fresh=[]; stale=[]; unknown=[]
    sources=set(); stamps=[]; missing_stops=0; current=False; reserve=False
    n=0; latest=None
    for row in rows:
        try:
            start=datetime.fromisoformat(row[1]); stop=datetime.fromisoformat(row[2]) if row[2] else None
        except (TypeError,ValueError): continue
        if start.tzinfo is None or (stop and stop.tzinfo is None): continue
        if stop and stop>start: latest=max(latest,stop) if latest else stop
        if start>=end or (stop and stop<=begin) or (not stop and start<begin): continue
        n+=1
        source,state,stamp=provenance.get((row[0],row[1]),(row[0],'unverified',None))
        sources.add(source); reserve=reserve or source!=primary
        if stamp: stamps.append(stamp)
        if not stop or stop<=start:
            missing_stops+=1; continue
        a,b=max(begin,start),min(end,stop)
        if b<=a: continue
        current=current or start<=begin<stop
        all_intervals.append((a,b))
        {'fresh':fresh,'stale':stale,'unverified':unknown}[state].append((a,b))
    length=(end-begin).total_seconds()
    coverage=union_seconds(all_intervals); fresh_seconds=union_seconds(fresh)
    stale_seconds=union_seconds(stale); unknown_seconds=union_seconds(unknown)
    freshness='unverified' if unknown or missing_stops else 'stale' if stale else 'fresh' if fresh else 'none'
    status='no_data' if not n else 'incomplete' if coverage<length else freshness if freshness!='fresh' else 'complete'
    return dict(status=status,freshness=freshness,programme_count=len(rows),window_programmes=n,
                coverage_percent=round(100*coverage/length,2),fresh_coverage_percent=round(100*fresh_seconds/length,2),
                gap_minutes=round((length-coverage)/60,2),stale_minutes=round(stale_seconds/60,2),
                unverified_minutes=round(unknown_seconds/60,2),missing_stops=missing_stops,
                current_programme=current,latest_stop=latest.isoformat() if latest else None,
                sources=sorted(sources),reserve_used=reserve,last_update=min(stamps) if stamps else None)


def attach(report,rows,provenance,now,until,coverage_choices=None):
    horizon_end=datetime.fromisoformat(until)
    end=min(now+timedelta(hours=24),horizon_end)
    choices=defaultdict(list)
    for (cid,day),choice in sorted((coverage_choices or {}).items()):
        if datetime.fromisoformat(choice['window_end'])>now and datetime.fromisoformat(choice['window_start'])<horizon_end:
            choices[cid].append({'day':day,**choice})
    by_source=defaultdict(list)
    for r in rows: by_source[r[0]].append(r)
    metrics={}; counts=Counter(); horizon_counts=Counter(); cached={}
    for r in report['rows']:
        if r['status']!='ready': continue
        cid=r['source_id']; k=(cid,r['primary_id'])
        if k not in cached:
            q=measure(by_source[cid],provenance,now,end,r['primary_id'])
            horizon=q.copy() if end==horizon_end else measure(by_source[cid],provenance,now,horizon_end,r['primary_id'])
            q={**q,'horizon':horizon,'coverage_choices':choices[cid]}
            cached[k]=q
        q=cached[k]
        metrics[r['output_id']]=q;counts[q['status']]+=1;horizon_counts[q['horizon']['status']]+=1
    for r in report['rows']:
        r['quality']=metrics.get(r['output_id']) if r['status'] in ('ready','duplicate') else None
    report['quality']={'checked_at':now.isoformat(),'window_end':end.isoformat(),
                       'window_hours':round((end-now).total_seconds()/3600,2),
                       'counts':dict(counts),'checked_ids':len(metrics),
                       'horizon_end':horizon_end.isoformat(),'horizon_hours':round((horizon_end-now).total_seconds()/3600,2),
                       'horizon_counts':dict(horizon_counts),
                       'coverage_routed_ids':sum(bool(q['coverage_choices']) for q in metrics.values()),
                       'total_entries':len(report['rows']),
                       'not_exported_entries':sum(r['status'] not in ('ready','duplicate') for r in report['rows'])}
    return report
