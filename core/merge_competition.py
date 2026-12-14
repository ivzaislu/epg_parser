"""Separate rejected alternatives from genuinely unresolved candidates.

Negative evidence must be based on fresh, scoped raw schedules. A small
score, missing day or incompatible timezone is not in itself sufficient.
All alternatives remain visible; only the blocking graph is narrowed.
"""
from bisect import bisect_left
from datetime import timedelta
import re
from core.group_audit import member_config,fresh_days,contiguous
from core.channel_duplicates import read_events,compare
from core.schedule_evidence import analyse,title_key,title_relation,duration


def clearly_different(s):
    return (s['status']=='different' and s['percent'] is not None
            and s['percent']<60 and not s['shift']
            and s['overlap_hours']>=24 and min(s['left_count'],s['right_count'])>=20)


def words(row):
    return set(re.findall(r'[^\W\d_]+',title_key(row[2])))


def covered(rows,start,end):
    last=start; seconds=0
    for r in rows:
        if duration(r) is None: return False
        a,b=max(start,r[0]),min(end,r[3])
        seconds+=max(0,b-max(a,last))
        last=max(last,b)
    return seconds>=.85*(end-start)


def incompatible_slots(left,right):
    """Count unrelated titles in genuinely overlapping scheduled slots.
    Use each right-hand record once; a nearby plausible title prevents
    negative evidence. Ignore purely numerical differences."""
    times=[r[0] for r in right]
    used=set(); titles=set(); count=0
    for x in left:
        pos=bisect_left(times,x[0]-300); candidates=[]
        while pos<len(right) and times[pos]<=x[0]+300:
            candidates.append(pos);pos+=1
        if not candidates or any(title_relation(x[2],right[i][2]) is not None for i in candidates): continue
        i=min(candidates,key=lambda i:abs(x[0]-times[i]))
        y=right[i]
        if i in used or duration(x) is None or duration(y) is None: continue
        overlap=max(0,min(x[3],y[3])-max(x[0],y[0]))
        if overlap<.75*max(duration(x),duration(y)): continue
        a,b=words(x),words(y)
        if not a or not b or a&b: continue
        used.add(i);count+=1
        titles.add((title_key(x[2]),title_key(y[2])))
    return count,len(titles)


def rejected_edges(edges,groups,config,assignments,db,now,held):
    """Refute an alternative only if every cross-member pair is confirmed
    different. An unexamined reserve, hold or missing member stays blocking.
    A full scan is required by the caller before any merge can be applied."""
    start=(now-timedelta(days=2)).replace(hour=0,minute=0,second=0,microsecond=0)
    end=(now+timedelta(days=2)).replace(hour=0,minute=0,second=0,microsecond=0)
    raw={m['id']:m for g in groups.values() for m in g['members']}
    configs={}; fresh={}; events={}; rejected=set()
    def cfg(cid):
        if cid not in configs: configs[cid]=member_config(raw[cid],config,assignments)
        return configs[cid]
    def data(cid,days):
        key=(cid,tuple(days))
        if key not in events: events[key]=read_events(db,cid,start,end,details=True,days=days)
        return events[key]
    def refuted(a,b,item):
        if not clearly_different(item['schedule']): return False
        x,y=cfg(a),cfg(b)
        if any(m['source'] not in ('yandex','tricolor') or not m['enabled'] or m['excluded'] or m['missing'] or not m['scope']
               for m in (x,y)): return False
        if x['timezone']!=y['timezone'] or (x['source']==y['source'] and x['scope']!=y['scope']): return False
        for cid,m in ((a,x),(b,y)):
            if cid not in fresh: fresh[cid]=fresh_days(db,m,now,start,end)
        days=contiguous(set(fresh[a])&set(fresh[b]))
        if len(days)<2: return False
        left,right=data(a,days),data(b,days)
        if not left or not right: return False
        begin=max(left[0][0],right[0][0])
        finish=min(left[-1][0],right[-1][0])
        if finish-begin<24*3600 or not covered(left,begin,finish) or not covered(right,begin,finish): return False
        s=analyse(left,right,compare([r[:3] for r in left],[r[:3] for r in right]),window_end=end.timestamp())
        if not clearly_different(s): return False
        arows=[r for r in left if begin<=r[0]<=finish]
        brows=[r for r in right if begin<=r[0]<=finish]
        slots,distinct=incompatible_slots(arows,brows)
        return slots>=8 and distinct>=8 and slots*4>=min(len(arows),len(brows))
    for ids,items in edges.items():
        if any(i in held for i in ids): continue
        a,b=(groups[i] for i in ids)
        pairs={tuple(sorted((x['id'],y['id']))) for x in a['members'] for y in b['members']}
        if not pairs or not pairs<=items.keys(): continue
        if all(refuted(x,y,items[x,y]) for x,y in sorted(pairs)):
            rejected.add(ids)
    return rejected
