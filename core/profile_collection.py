"""Prioritize the shared collection queue without adding network work.

A playlist is a demand signal, not another collector. Existing eligibility,
scope, cooldown, delegation and source limits remain authoritative.
"""
from datetime import datetime,timedelta,timezone
from zoneinfo import ZoneInfo
from core.progress import collection_scope,effective_scope


def demands(epg,config,known,standalone=None):
    """Deduplicate actual export targets across profiles in one read snapshot.

    Unresolved/held/disabled/conflicting entries are excluded by the existing
    EPG planner. Use the maximum requested horizon, never sum profile horizons.
    """
    result={}
    with epg.store.db() as db:
        db.execute('BEGIN')
        planners=[(epg,'iptv_playlists')]
        if standalone is not None: planners.append((standalone,'standalone_epg_profiles'))
        for planner,table in planners:
            ids=[r[0] for r in db.execute('SELECT id FROM '+table+' ORDER BY id')]
            for pid in ids:
                report,mapping,_=planner.plan(db,pid,config,known)
                days=report['options']['forward_days']+1
                for rid in mapping:
                    result[rid]=max(result.get(rid,0),days)
    return result


def prioritize(source,cfg,eligible,limit,needed,assignments,snapshot,now=None):
    """Return a queue of at most the ordinary limit and diagnostic counts.

    Preserve at least ceil(limit/2) slots from the persistent fair queue.
    Remaining slots may advance a requested channel missing fresh scoped days,
    with today ahead of future-only gaps. Never extend the collection horizon.
    """
    now=now or datetime.now(timezone.utc)
    baseline=eligible if limit is None else eligible[:limit]
    stat={'profile_needed':sum(source+'.'+ch.id in needed for ch in eligible),
          'profile_urgent':0,'profile_advanced_ids':[]}
    if not stat['profile_needed'] or limit is None or limit<2 or len(eligible)<=limit:
        return baseline,stat
    urgent=[]
    for pos,ch in enumerate(eligible):
        rid=source+'.'+ch.id
        if rid not in needed: continue
        a=assignments.get(ch.id,{})
        if a.get('excluded'): continue
        local=effective_scope(cfg,a)
        try:
            today=now.astimezone(ZoneInfo(local['timezone'])).date()
            days=min(needed[rid],int(cfg['days_forward']))
            cutoff=(now-timedelta(hours=int(cfg['interval_hours']))).isoformat()
            stamps=snapshot.get((rid,collection_scope(local)),{})
            missing=[i for i in range(days)
                     if not cutoff<=stamps.get((today+timedelta(days=i)).isoformat(),'')<=now.isoformat()]
        except (ValueError,TypeError,KeyError): continue
        if missing: urgent.append((0 if 0 in missing else 1,pos,ch))
    stat['profile_urgent']=len(urgent)
    prefix=eligible[:(limit+1)//2]
    selected=list(prefix); selected_ids={ch.id for ch in selected}
    for _,_,ch in sorted(urgent,key=lambda x:x[:2]):
        if len(selected)>=limit: break
        if ch.id not in selected_ids:
            selected.append(ch);selected_ids.add(ch.id)
    for ch in eligible:
        if len(selected)>=limit: break
        if ch.id not in selected_ids:
            selected.append(ch);selected_ids.add(ch.id)
    old={ch.id for ch in baseline}
    stat['profile_advanced_ids']=[ch.id for ch in selected if ch.id not in old]
    return selected,stat
