"""Conservative comparison of cached broadcasts, independent of channel identity.

The enhanced score counts explained title-format variants, not fuzzy semantic
similarity. Explicit episode, subtitle and duration contradictions are exposed
separately. Shift evidence never permits automatic merging.
"""
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from statistics import median
import unicodedata

TOLERANCE=300
MIN_EVENTS=8
MIN_SPAN=6*3600


def title_key(value):
    value=unicodedata.normalize('NFKC',value or '').casefold().replace('ё','е')
    # Strip only explicit presentation prefixes; never remove a season,
    # episode, year, age rating or a substantive suffix from a title.
    value=re.sub(r'^(?:(?:х|т|м|д)\s*/\s*(?:ф|с)|(?:художественный|документальный)\s+фильм|телесериал|мультфильм)\s*[:.]?\s+(?=\S)','',value)
    value=re.sub(r'(?<=\d)\s*[хx×]\s*(?=\d)','x',value)
    value=value.translate(str.maketrans({'«':'"','»':'"','“':'"','”':'"','„':'"','’':"'",'‘':"'",'–':'-','—':'-','−':'-'}))
    value=' '.join(value.split())
    if len(value)>1 and value[0]==value[-1] and value[0] in ('"',"'"):
        value=value[1:-1].strip()
    return value


def metadata_conflict(a,b):
    # Rows are (start, strict title key, original title, stop, episode, subtitle).
    for i,reason in ((4,'episode'),(5,'subtitle')):
        if a[i] and b[i] and title_key(a[i])!=title_key(b[i]):
            return reason
    return None


def duration(a):
    return a[3]-a[0] if a[3] is not None and a[3]>a[0] else None


def duration_ok(a,b):
    x,y=duration(a),duration(b)
    if x is None or y is None: return None
    return abs(x-y)<=max(120,min(300,0.10*max(x,y)))


def stamp(t):
    return datetime.fromtimestamp(t,timezone.utc).isoformat()


def matching(left,right,offset=0):
    """Match in chronological order, once per event, within a bounded time band."""
    if not left or not right: return [],[],[],0
    begin=max(left[0][0],right[0][0]-offset)
    end=min(left[-1][0],right[-1][0]-offset)
    if end<begin: return [],[],[],0
    # Include edge events up to the tolerance; a one-minute boundary
    # discrepancy must not by itself create an unmatched programme.
    a=[r for r in left if begin-TOLERANCE<=r[0]<=end+TOLERANCE]
    b=[r for r in right if begin-TOLERANCE<=r[0]-offset<=end+TOLERANCE]
    names=[title_key(r[2]) for r in b]
    pairs=[]
    cursor=0
    for i,row in enumerate(a):
        t=row[0]+offset
        while cursor<len(b) and b[cursor][0]<t-TOLERANCE: cursor+=1
        k=cursor;best=None;rank=None
        name=title_key(row[2])
        while k<len(b) and b[k][0]<=t+TOLERANCE:
            if name and names[k]==name:
                score=(metadata_conflict(row,b[k]) is not None,abs(t-b[k][0]))
                if rank is None or score<rank: best,rank=k,score
            k+=1
        if best is not None:
            pairs.append((i,best))
            cursor=best+1
    return a,b,pairs,end-begin


def detect_shift(left,right,direct):
    """Infer a persistent half-hour/hour offset from rare programme titles.

    Repeated generic titles do not generate offset candidates. At most three
    offsets are then validated with chronological matching over the overlap.
    """
    if direct is not None and direct>=85: return None
    if min(len(left),len(right))<20: return None
    a=defaultdict(list);b=defaultdict(list)
    for row in left: a[title_key(row[2])].append(row[0])
    for row in right: b[title_key(row[2])].append(row[0])
    votes=defaultdict(set)
    for name in a.keys() & b.keys():
        if not name or len(a[name])>4 or len(b[name])>4: continue
        for t in a[name]:
            for u in b[name]:
                delta=u-t
                offset=round(delta/1800)*1800
                if 1800<=abs(offset)<=43200 and abs(delta-offset)<=TOLERANCE:
                    votes[offset].add(name)
    best=None
    for offset in sorted(votes,key=lambda k:(-len(votes[k]),abs(k),k))[:3]:
        if len(votes[offset])<8: continue
        x,y,pairs,span=matching(left,right,offset)
        good=[(i,j) for i,j in pairs if not metadata_conflict(x[i],y[j])]
        if span<24*3600 or len(good)<20: continue
        score=100*len(good)/max(len(x),len(y))
        distinct=len({title_key(x[i][2]) for i,j in good})
        if distinct<8 or score<85 or score<(direct or 0)+15: continue
        candidate={'minutes':offset//60,'percent':round(score,1),'matched':len(good)}
        if best is None or candidate['percent']>best['percent']: best=candidate
    return best


def analyse(left,right,exact):
    a,b,pairs,span=matching(left,right)
    seen_a=set();seen_b=set();good=[];conflicts=[];examples=[]
    format_matches=duration_known=duration_agree=0
    for i,j in pairs:
        x,y=a[i],b[j]
        seen_a.add(i);seen_b.add(j)
        conflict=metadata_conflict(x,y)
        d=duration_ok(x,y)
        if conflict:
            conflicts.append(conflict)
        else:
            good.append((i,j))
            if x[1]!=y[1]: format_matches+=1
            if d is not None:
                duration_known+=1
                duration_agree+=int(d)
                if not d: conflicts.append('duration')
        if (conflict or d is False or x[1]!=y[1]) and len(examples)<12:
            examples.append({'left':x[2],'right':y[2],'left_start':stamp(x[0]),'right_start':stamp(y[0]),
                             'kind':conflict or ('duration' if d is False else 'format')})
    unmatched_a=[r for i,r in enumerate(a) if i not in seen_a]
    unmatched_b=[r for j,r in enumerate(b) if j not in seen_b]
    for side,rows in (('left',unmatched_a),('right',unmatched_b)):
        for r in rows[:6]:
            if len(examples)>=24: break
            examples.append({'left':r[2] if side=='left' else None,'right':r[2] if side=='right' else None,
                             'left_start':stamp(r[0]) if side=='left' else None,'right_start':stamp(r[0]) if side=='right' else None,
                             'kind':'unmatched'})
    percent=None
    if min(len(a),len(b))>=MIN_EVENTS and span>=MIN_SPAN:
        percent=round(100*len(good)/max(len(a),len(b)),1)
    distinct=len({title_key(a[i][2]) for i,j in good})
    shift=detect_shift(left,right,percent)
    status='insufficient'
    if percent is not None:
        if shift or percent<60: status='different'
        elif percent>=85 and len(good)>=MIN_EVENTS and distinct>=4: status='strong'
        else: status='uncertain'
    # Never present a known episode or duration contradiction as an
    # automatically explained title variant. Unmatched events remain evidence
    # for manual review regardless of how small their numerical effect is.
    if conflicts and status=='strong': status='uncertain'
    offsets=[abs(a[i][0]-b[j][0]) for i,j in good]
    return {**exact,'status':status,'exact_percent':exact['percent'],'percent':percent,
            'matched':len(good),'left_count':len(a),'right_count':len(b),
            'overlap_hours':round(span/3600,1),'distinct':distinct,
            'format_matches':format_matches,'duration_known':duration_known,
            'duration_agree':duration_agree,'conflicts':dict(Counter(conflicts)),
            'unmatched_left':len(unmatched_a),'unmatched_right':len(unmatched_b),
            'median_start_delta_seconds':round(median(offsets),1) if offsets else None,
            'shift':shift,'differences':examples,
            'examples':[{'start':stamp(a[i][0]),'other_start':stamp(b[j][0]),'title':a[i][2]} for i,j in good[:3]]}


def safe_for_auto(s):
    # All in-window broadcasts must be explained. Unknown duration is not
    # itself a contradiction, but at least 80% need matching known duration.
    return (s['status']=='strong' and s['percent'] is not None and s['percent']>=98
            and s['matched']>=20 and s['distinct']>=8 and s['overlap_hours']>=24
            and not s['shift'] and not s['conflicts']
            and not s['unmatched_left'] and not s['unmatched_right']
            and s['duration_known']*5>=s['matched']*4
            and s['duration_agree']==s['duration_known'])
