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


def confirmed_shift(s):
    """Strong negative evidence for the same UTC timeline, not identity."""
    shift=s.get('shift')
    return (s['status']=='different' and s['percent'] is not None and s['percent']<=10
            and shift is not None and abs(shift['minutes'])>=30
            and shift['percent']>=90 and shift['overlap_hours']>=24
            and shift['matched']>=20 and shift['distinct']>=8)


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


def incompatible_long_intervals(left,right):
    """Independent negative evidence for long, tightly overlapping slots.

    When starts differ by over five minutes, demand a unique reciprocal
    interval, no plausible title among any overlapping or nearby records,
    and disjoint title words. No inferred shift or positive matching.
    """
    def candidates(row,opposing):
        if duration(row) is None or duration(row)<1800: return []
        return [i for i,r in enumerate(opposing) if duration(r) is not None
                and min(row[3],r[3])-max(row[0],r[0])>=.85*max(duration(row),duration(r))]
    def plausible(row,opposing):
        return any(title_relation(row[2],r[2]) is not None
                   for r in opposing if abs(row[0]-r[0])<=600 or
                   (duration(r) is not None and row[0]<r[3] and r[0]<row[3]))
    count=0; titles=set()
    for i,x in enumerate(left):
        matches=candidates(x,right)
        if len(matches)!=1: continue
        j=matches[0]; y=right[j]
        if candidates(y,left)!=[i] or plausible(x,right) or plausible(y,left): continue
        if not words(x) or not words(y) or words(x)&words(y): continue
        count+=1
        titles.add((title_key(x[2]),title_key(y[2])))
    return count,len(titles)


def classify_edges(edges,groups,config,assignments,db,now,held):
    """Separate different content and different timelines, on fresh data.
    Every cross-member pair must support the same classification. An
    unexamined reserve, hold or missing member stays blocking. No time
    correction or identity inference is performed here."""
    start=(now-timedelta(days=2)).replace(hour=0,minute=0,second=0,microsecond=0)
    end=(now+timedelta(days=2)).replace(hour=0,minute=0,second=0,microsecond=0)
    raw={m['id']:m for g in groups.values() for m in g['members']}
    configs={}; fresh={}; events={}; rejected=set(); shifted=set()
    def cfg(cid):
        if cid not in configs: configs[cid]=member_config(raw[cid],config,assignments)
        return configs[cid]
    def data(cid,days):
        key=(cid,tuple(days))
        if key not in events: events[key]=read_events(db,cid,start,end,details=True,days=days)
        return events[key]
    def refuted(a,b,item):
        original=item['schedule']
        if not (clearly_different(original) or confirmed_shift(original)): return None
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
        if confirmed_shift(original):
            if confirmed_shift(s) and s['shift']['minutes']==original['shift']['minutes']:
                return 'shift',s['shift']['minutes']
            return None
        if not clearly_different(s): return None
        arows=[r for r in left if begin<=r[0]<=finish]
        brows=[r for r in right if begin<=r[0]<=finish]
        slots,distinct=incompatible_slots(arows,brows)
        if slots>=8 and distinct>=8 and slots*4>=min(len(arows),len(brows)):
            return 'different',0
        # Only run this bounded fallback after fresh, dense, low-score
        # evidence. Do not combine counts from the two proof methods.
        if max(len(arows),len(brows))>500: return None
        slots,distinct=incompatible_long_intervals(arows,brows)
        return ('different',0) if slots>=8 and distinct>=8 and slots*4>=min(len(arows),len(brows)) else None
    for ids,items in edges.items():
        if any(i in held for i in ids): continue
        a,b=(groups[i] for i in ids)
        pairs={tuple(sorted((x['id'],y['id']))) for x in a['members'] for y in b['members']}
        if not pairs or not pairs<=items.keys(): continue
        verdicts=[]
        left_ids={m['id'] for m in a['members']}
        for x,y in sorted(pairs):
            result=refuted(x,y,items[x,y])
            if not result: break
            kind,offset=result
            # Normalize offset direction relative to logical group order.
            verdicts.append((kind,offset if x in left_ids else -offset))
        if len(verdicts)!=len(pairs) or len(set(verdicts))!=1: continue
        if verdicts[0][0]=='shift': shifted.add(ids)
        else: rejected.add(ids)
    return rejected,shifted


def rejected_edges(edges,groups,config,assignments,db,now,held):
    """Compatibility helper: confirmed different content only."""
    return classify_edges(edges,groups,config,assignments,db,now,held)[0]
