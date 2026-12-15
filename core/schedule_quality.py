"""Compare raw EPG quality on the same fresh, scoped broadcast days.
Quality is not identity evidence and cannot authorize a merge.
"""
import json
from datetime import datetime,timedelta,timezone
from zoneinfo import ZoneInfo
from core.progress import collection_scope,effective_scope
from core.channel_groups import Conflict
from core.channel_time_versions import compatible
from core.group_guard import holds

MIN_MARGIN=3.0


def measurements(events,day,tz):
    start=datetime.fromisoformat(day).replace(tzinfo=tz).timestamp()
    end=(datetime.fromisoformat(day)+timedelta(days=1)).replace(tzinfo=tz).timestamp()
    intervals=[]; count=known=described=categorized=0
    for a,b,desc,cat in events:
        try:
            a=datetime.fromisoformat(a).timestamp()
            b=datetime.fromisoformat(b).timestamp() if b else None
        except (ValueError,TypeError,OverflowError): continue
        if a>=end or (b is not None and b<=start) or (b is None and a<start): continue
        count+=1
        described+=int(bool((desc or '').strip()))
        categorized+=int(bool((cat or '').strip()))
        if b is not None and b>a:
            known+=1
            if min(b,end)>max(a,start): intervals.append((max(a,start),min(b,end)))
    covered=overlap=0; last=start
    for a,b in sorted(intervals):
        overlap+=max(0,min(last,b)-a)
        covered+=max(0,b-max(a,last))
        last=max(last,b)
    return end-start,covered,overlap,count,known,described,categorized


def compare_quality(db,members,config,now,assignments=None):
    """Retain fallback order if data are insufficient or gain is under 3 points."""
    now=now.astimezone(timezone.utc)
    fallback=[m['id'] for m in members]
    result={'order':fallback,'recommended':fallback[0] if fallback else None,
            'reason':'insufficient_data','days':[],'scores':[],'minimum_margin':MIN_MARGIN}
    if len(members)<2 or any(m.get('missing') or m.get('time_offset_minutes') for m in members) or not compatible(members):
        return result
    if assignments is None:
        assignments={cid:json.loads(payload) for cid,payload in db.execute('SELECT channel,payload FROM channel_regions')} if db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='channel_regions'").fetchone() else {}
    per_member={}; zones=set()
    for m in members:
        cfg=config.get('sources',{}).get(m['source'],{})
        assignment=assignments.get(m['id'].split('.',1)[1],{}) if m['source']=='yandex' else {}
        if not cfg.get('enabled') or assignment.get('excluded'): return result
        try:
            local=effective_scope(cfg,assignment)
            tz=ZoneInfo(local['timezone']);zones.add(local['timezone'])
            cutoff=now-timedelta(hours=int(cfg['interval_hours']))
            today=now.astimezone(tz).date()
            days={}
            for day,stamp,scope in db.execute('SELECT day,updated_at,cache_scope FROM schedule_updates WHERE channel=? AND day BETWEEN ? AND ?',
                (m['id'],(today-timedelta(days=2)).isoformat(),(today+timedelta(days=1)).isoformat())):
                if scope!=collection_scope(local): continue
                try:
                    dt=datetime.fromisoformat(stamp)
                    if not cutoff<=dt<=now: continue
                except (TypeError,ValueError): continue
                events=db.execute('SELECT start,stop,description,category FROM programmes WHERE channel=? AND day=?',
                                  (m['id'],day)).fetchall()
                metric=measurements(events,day,tz)
                if metric[3]: days[day]=metric
            per_member[m['id']]=days
        except (KeyError,ValueError,TypeError): return result
    if len(zones)!=1: return result
    common=sorted(set.intersection(*(set(d) for d in per_member.values())))
    if len(common)<2: return result
    result['days']=common
    for rid in fallback:
        length,coverage,overlap,count,known,described,categorized=map(sum,zip(*(per_member[rid][d] for d in common)))
        if not count or not length: return result
        cov=100*coverage/length; stops=100*known/count
        clean=100*(1-min(1,overlap/length)); desc=100*described/count; cat=100*categorized/count
        score=round(.65*cov+.15*stops+.10*clean+.07*desc+.03*cat,2)
        result['scores'].append({'id':rid,'score':score,'coverage_percent':round(cov,2),
            'gap_minutes':round((length-coverage)/60,1),'overlap_minutes':round(overlap/60,1),
            'known_stop_percent':round(stops,2),'description_percent':round(desc,2),
            'category_percent':round(cat,2),'programmes':count})
    scores={r['id']:r['score'] for r in result['scores']}
    best=max(fallback,key=lambda rid:scores[rid])
    if scores[best]-scores[fallback[0]]>=MIN_MARGIN:
        result.update(order=[best,*[rid for rid in fallback if rid!=best]],recommended=best,reason='better_quality')
    else:
        result['reason']='comparable_quality'
    return result


def recommend(groups,data,config,now=None):
    if not isinstance(data,dict) or set(data)!={'groups'} or not isinstance(data['groups'],list) or not 1<=len(data['groups'])<=50:
        raise ValueError('Выберите от 1 до 50 групп')
    now=now or datetime.now(timezone.utc)
    with groups.store.db() as db:
        db.execute('BEGIN')
        current={g['id']:g for g in groups._list(db)}
        held=holds(db);selected=[]
        for row in data['groups']:
            if not isinstance(row,dict) or set(row)!={'id','revision'} or not isinstance(row['id'],str) or type(row['revision']) is not int:
                raise ValueError('Некорректная запись')
            g=current.get(row['id'])
            if not g or g['revision']!=row['revision']: raise Conflict('Состав группы изменился')
            if g in selected or g['id'] in held: raise Conflict('Повтор или защищённая группа')
            selected.append(g)
        members=[m for g in selected for m in g['members']]
        if len(members)>50: raise ValueError('Не более 50 участников')
        return compare_quality(db,members,config,now)
