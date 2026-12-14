"""Read-only, bounded duplicate suggestions based on names and cached UTC events.

A suggestion is not an identity decision. Never modifies groups or schedules,
never contacts a source, never strips a regional or time-shift suffix.
"""
import re
import unicodedata
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from itertools import combinations
from core.schedule_evidence import analyse
from core.schedule_fingerprints import content_pairs,MAX_CHANNELS

MAX_PAIRS=500
MAX_BUCKET=50
MAX_EVENTS=1200
TOLERANCE=300
MIN_EVENTS=8
MIN_SPAN=6*3600


def normalized(value):
    value=unicodedata.normalize('NFKC',value).casefold().replace('ё','е')
    value=re.sub(r'(?<=\d)\s*[хx×]\s*(?=\d)','x',value)
    return ' '.join(value.split())


def quality_base(value):
    return re.sub(r'(?:\s+|\s*[\[(])(?:uhd|hd|sd|4k)[\])]?$','',value).strip()


def shift(value):
    # Explicit +N or a standalone -N, not the hyphen in a channel number.
    value=normalized(value)
    matches=re.findall(r'\+\s*(\d{1,2})(?!\d)|(?:^|[\s(])[-−]\s*(\d{1,2})(?!\d)',value)
    return tuple(sorted({int(a) if a else -int(b) for a,b in matches}))


# Explicit, narrow naming families, not a proof of channel identity.
# Never erase numbers, regions or arbitrary words globally.
NAME_FAMILIES={
    'россия':'россия 1','россия 1':'россия 1','россия-1':'россия 1',
    'первый':'первый канал','первый канал':'первый канал',
    'спас':'спас тв','спас тв':'спас тв',
}


def name_family(value):
    name=quality_base(normalized(value))
    return NAME_FAMILIES.get(name,name)


def eligible(group):
    return (len(group['members'])==1 and group['id']==group['members'][0]['id']
            and not group['members'][0].get('missing'))


def candidates(groups,query='',limit=MAX_PAIRS,*,excluded=(),owners=None):
    """Bounded name/alias index. Exact keys outrank quality-suffix matches."""
    groups={g['id']:g for g in groups if eligible(g)}
    buckets=defaultdict(set)
    exact={}
    for gid,g in groups.items():
        names={normalized(n) for n in [g['name'],g['members'][0]['name'],*g['aliases']] if n.strip()}
        exact[gid]=names
        for n in names:
            buckets[n].add(gid)
            base=quality_base(n)
            if base: buckets[base].add(gid)
            family=name_family(n)
            if family: buckets[family].add(gid)
    q=normalized(query)
    searchable={gid:normalized(' '.join([gid,g['name'],g['members'][0]['name'],*g['aliases']]))
                for gid,g in groups.items()}
    pairs={}
    excluded=set(excluded)
    skipped=set()
    crowded=0
    shift_conflicts=set()
    # Deterministic limit on both pair work and returned results.
    for name,ids in sorted(buckets.items()):
        if len(ids)>MAX_BUCKET:
            crowded+=1
            continue
        for a,b in combinations(sorted(ids),2):
            if q and q not in searchable[a] and q not in searchable[b]: continue
            if (a,b) in excluded or (owners is not None and owners[a]==owners[b]):
                skipped.add((a,b))
                continue
            ga,gb=groups[a],groups[b]
            ma,mb=ga['members'][0],gb['members'][0]
            if (ma['source']=='demo')!=(mb['source']=='demo'): continue
            sa,sb=shift(ma['name']),shift(mb['name'])
            if sa!=sb and (sa or sb):
                shift_conflicts.add((a,b))
                continue
            reason=('name' if exact[a]&exact[b] else
                    'quality' if {quality_base(n) for n in exact[a]}&{quality_base(n) for n in exact[b]} else 'variant')
            rank={'name':0,'quality':1,'variant':2}
            if (a,b) not in pairs or rank[reason]<rank[pairs[a,b]]:
                pairs[a,b]=reason
    ordered=sorted(pairs,key=lambda p:(pairs[p]!='name',groups[p[0]]['members'][0]['source']==groups[p[1]]['members'][0]['source'],p))
    return [(groups[a],groups[b],pairs[a,b]) for a,b in ordered[:limit]],{
        'total_candidates':len(ordered),'truncated':len(ordered)>limit or crowded>0,
        'crowded_keys':crowded,'shift_conflicts':len(shift_conflicts),'excluded_pairs':len(skipped)}


def read_events(db,cid,start,end,*,details=False,days=None):
    # Primary key begins with channel/day. Extend local broadcast-day bounds
    # for UTC offsets and choose the latest day for duplicate starts.
    first=(start.date()-timedelta(days=1)).isoformat()
    last=(end.date()+timedelta(days=1)).isoformat()
    params=[cid,first,last,start.isoformat(),end.isoformat()]
    day_clause=''
    if days is not None:
        if not days: return []
        day_clause=' AND day IN ('+','.join('?' for _ in days)+')'
        params.extend(sorted(days))
    rows=db.execute('''SELECT start,title,day,stop,episode,subtitle FROM programmes
        WHERE channel=? AND day BETWEEN ? AND ? AND start>=? AND start<?'''+day_clause+
        ' ORDER BY start,day DESC LIMIT ?',(*params,MAX_EVENTS*2+1)).fetchall()
    if len(rows)>MAX_EVENTS*2: return []
    events={}
    for stamp,title,_,stop,episode,subtitle in rows:
        try:
            dt=datetime.fromisoformat(stamp)
            if dt.tzinfo is None: continue
            value=normalized(title or '')
            end_stamp=None
            if stop:
                try:
                    stop_dt=datetime.fromisoformat(stop)
                    if stop_dt.tzinfo is not None: end_stamp=stop_dt.timestamp()
                except (ValueError,TypeError): pass
            if value: events.setdefault(dt.timestamp(),(value,title,end_stamp,episode or '',subtitle or '') if details else (value,title))
        except (ValueError,TypeError):
            continue
    if len(events)>MAX_EVENTS: return []
    return [(t,*events[t]) for t in sorted(events)]


def compare(left,right):
    result={'status':'insufficient','matched':0,'left_count':0,'right_count':0,
            'percent':None,'overlap_hours':0,'distinct':0,'examples':[]}
    if not left or not right: return result
    begin=max(left[0][0],right[0][0])
    end=min(left[-1][0],right[-1][0])
    if end<begin: return result
    a=[r for r in left if begin<=r[0]<=end]
    b=[r for r in right if begin<=r[0]<=end]
    result.update(left_count=len(a),right_count=len(b),overlap_hours=round((end-begin)/3600,1))
    used=set()
    matched=[]
    j=0
    for t,name,title in a:
        while j<len(b) and b[j][0]<t-TOLERANCE: j+=1
        k=j
        best=None
        while k<len(b) and b[k][0]<=t+TOLERANCE:
            if k not in used and b[k][1]==name and (best is None or abs(b[k][0]-t)<abs(b[best][0]-t)):
                best=k
            k+=1
        if best is not None:
            used.add(best)
            matched.append((t,name,title,b[best][0]))
    result['matched']=len(matched)
    result['examples']=[{'start':datetime.fromtimestamp(t,timezone.utc).isoformat(),
                         'other_start':datetime.fromtimestamp(other,timezone.utc).isoformat(),
                         'title':title} for t,_,title,other in matched[:3]]
    if min(len(a),len(b))<MIN_EVENTS or end-begin<MIN_SPAN: return result
    percent=round(100*len(matched)/max(len(a),len(b)),1)
    result['percent']=percent
    distinct=len({r[1] for r in matched})
    result['distinct']=distinct
    if percent>=85 and len(matched)>=MIN_EVENTS and distinct>=4:
        result['status']='strong'
    elif percent<60:
        result['status']='different'
    else:
        result['status']='uncertain'
    return result


def scan(channel_groups,query='',now=None,*,db=None,include_members=False):
    if db is None:
        with channel_groups.store.db() as conn:
            conn.execute('BEGIN')
            return scan(channel_groups,query,now,db=conn,include_members=include_members)
    now=(now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    start=(now-timedelta(days=2)).replace(hour=0,minute=0,second=0,microsecond=0)
    end=(now+timedelta(days=2)).replace(hour=0,minute=0,second=0,microsecond=0)
    all_groups=channel_groups._list(db)
    owners={m['id']:g['id'] for g in all_groups for m in g['members']}
    groups=[g for g in all_groups if eligible(g)]
    if include_members:
        for g in all_groups:
            if len(g['members'])<2: continue
            for m in g['members']:
                if m.get('missing'): continue
                groups.append({'id':m['id'],'revision':g['revision'],'name':m['name'],
                               'custom_name':'','aliases':g['aliases'] if m['id']==g['primary'] else [],
                               'tvg_ids':[],'members':[m]})
    lookup={g['id']:g for g in groups}
    excluded=set(channel_groups.exclusions(db))
    pairs,meta=candidates(groups,query,excluded=excluded,owners=owners if include_members else None)
    # Index all eligible channels (within a fixed safety bound), not only
    # channels whose names already match. Reuse loaded events for scoring.
    ids=set(sorted(g['id'] for g in groups if g['members'][0]['source']!='demo')[:MAX_CHANNELS])
    ids.update(g['id'] for a,b,_ in pairs for g in (a,b))
    events={cid:read_events(db,cid,start,end,details=True) for cid in sorted(ids)}
    fingerprints,index_meta=content_pairs(groups,events,query,excluded)
    known={tuple(sorted((a['id'],b['id']))) for a,b,_ in pairs}
    extra=[]
    shift_rejected=0
    for (a,b),support in fingerprints.items():
        if (a,b) in known or (include_members and owners[a]==owners[b]): continue
        sa,sb=shift(lookup[a]['members'][0]['name']),shift(lookup[b]['members'][0]['name'])
        if sa!=sb and (sa or sb):
            shift_rejected+=1
            continue
        extra.append((a,b,support))
    extra.sort(key=lambda x:(-x[2]['sequences'],-x[2]['span_hours'],x[0],x[1]))
    remaining=max(0,MAX_PAIRS-len(pairs))
    pairs.extend((lookup[a],lookup[b],'schedule') for a,b,_ in extra[:remaining])
    meta.update(index_meta)
    meta['content_candidates']=len(extra)
    meta['total_candidates']+=len(extra)
    meta['shift_conflicts']+=shift_rejected
    meta['truncated']=meta['truncated'] or len(extra)>remaining or index_meta['fingerprint_incomplete']
    def evidence(a,b):
        left,right=events[a],events[b]
        exact=compare([r[:3] for r in left],[r[:3] for r in right])
        return analyse(left,right,exact,window_end=end.timestamp())
    def describe(g):
        member=g['members'][0]
        return {'id':g['id'],'revision':g['revision'],'name':g['name'],
                'source_name':member['name'],'source':member['source']}
    items=[{'left':describe(a),'right':describe(b),'reason':reason,
            'schedule':evidence(a['id'],b['id']),
            'fingerprint':fingerprints.get(tuple(sorted((a['id'],b['id']))))}
           for a,b,reason in pairs]
    ranks={'strong':0,'uncertain':1,'insufficient':2,'different':3}
    items.sort(key=lambda i:(ranks[i['schedule']['status']],-(i['schedule']['percent'] or 0),
                             i['left']['name'].casefold(),i['left']['id'],i['right']['id']))
    return {**meta,'items':items,'window_start':start.isoformat(),'window_end':end.isoformat(),
            'tolerance_minutes':TOLERANCE//60}
