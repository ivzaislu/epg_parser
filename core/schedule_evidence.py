"""Conservative comparison of cached broadcasts, independent of channel identity.

The enhanced score counts explained title-format variants, not fuzzy semantic
similarity. Explicit episode, subtitle and duration contradictions are exposed
separately. Shift evidence never permits automatic merging.
"""
import re
from collections import Counter, defaultdict
from bisect import bisect_left
from functools import lru_cache
from datetime import datetime, timezone
from statistics import median
import unicodedata

TOLERANCE=300
MIN_EVENTS=8
MIN_SPAN=6*3600


def surface_key(value):
    # NFKC expands № to "No"; handle spacing before that expansion.
    value=re.sub(r'№\s*(?=\d)','№',value or '')
    value=unicodedata.normalize('NFKC',value).casefold().replace('ё','е')
    # Strip only explicit presentation prefixes; never remove a season,
    # episode, year, age rating or a substantive suffix from a title.
    value=re.sub(r'^(?:(?:х|т|м|д)\s*/\s*(?:ф|с)|(?:художественный|документальный)\s+фильм|телесериал|мультфильм)\s*[:.]?\s+(?=\S)','',value)
    value=re.sub(r'(?<=\d)\s*[хx×]\s*(?=\d)','x',value)
    value=value.translate(str.maketrans({'«':'"','»':'"','“':'"','”':'"','„':'"','’':"'",'‘':"'",'–':'-','—':'-','−':'-'}))
    value=' '.join(value.split())
    if len(value)>1 and value[0]==value[-1] and value[0] in ('"',"'"):
        value=value[1:-1].strip()
    # Quotation marks around words within a title are presentation too.
    value=value.replace('"','')
    # Ellipses and expressive sentence endings are delimiters, not part of
    # episode numbers. Preserve the word boundary and the text after it.
    value=re.sub(r'\.{2,}|…','.',value)
    value=re.sub(r'[!?]+(?=\s|$)','.',value)
    value=re.sub(r':(?=\s|$)','.',value)
    if value.count('(')==value.count(')')+1:
        value=re.sub(r'\s*\((?=\s*(?:\.|$))','',value)
    value=re.sub(r'\.(?=[^\W\d_])','. ',value)
    # Correct lookalike Latin characters only in otherwise Cyrillic
    # words. Do not transliterate English titles or alter pure Latin IDs.
    confusables=str.maketrans('aceopxykhmtb','асеорхукнмтв')
    def mixed(m):
        word=m.group()
        if re.search(r'[а-я]',word) and re.search(r'[a-z]',word) and all(c in 'aceopxykhmtb' for c in word if 'a'<=c<='z'):
            return word.translate(confusables)
        return word
    value=re.sub(r'[a-zа-я]+',mixed,value)
    value=re.sub(r'(?<=№)\s+(?=\d)','',value)
    value=re.sub(r'\s*\|\s*','. ',value)
    return ' '.join(value.split()).rstrip(' .')


# Only standalone metadata components are reordered. Years, arbitrary
# numbers, film subtitles and other substantive text are not removed.
SEASON=re.compile(r'^(?:сезон\s+(\d{1,4})|(\d{1,4})(?:\s*-\s*(?:й|ый|ой))?\s+сезон)$')
EPISODE=re.compile(r'^(?:серия\s+(\d{1,4})|(\d{1,4})(?:\s*-\s*(?:я|ая|ья))?\s+серия)$')


EPISODE_RANGE=re.compile(r'^(\d{1,4})(?:\s*-\s*(?:я|ая|ья))?\s*(?:-\s*|и\s+)(\d{1,4})(?:\s*-\s*(?:я|ая|ья))?\s+серии$')


def content_key(value):
    # Keep every word and number. A signed number at the start of a token
    # (e.g. "-2 градуса") and the plus sign are not removed.
    value=re.sub(r'(?<=\w)-\s*(?=\d)',' ',value)
    value=re.sub(r'(?<=\w)-(?=\w)',' ',value)
    value=re.sub(r'\s+-\s+',' ',value)
    return ' '.join(re.sub(r'[.,:!?]+',' ',value).split())


def episode_conflict(a,b):
    if a is None or b is None or a==b: return False
    # A range and its first episode may describe a block at different
    # granularity. Other explicit disagreements remain contradictions.
    if isinstance(a,tuple) and isinstance(b,int): return b!=a[0]
    if isinstance(b,tuple) and isinstance(a,int): return a!=b[0]
    return True


@lru_cache(maxsize=16384)
def title_parts(value):
    name=surface_key(value)
    segments=re.split(r'[.,]\s+',name)
    content=[]; season=None; episode=None
    for segment in segments:
        token=segment.strip().rstrip(' .')
        matched=False
        # A provider may append an episode caption after a dash:
        # "7-я серия - Турнир". Preserve the caption as a title component,
        # but parse the numbered episode independently.
        suffix=None
        if ' - ' in token:
            head,tail=token.split(' - ',1)
            if EPISODE.fullmatch(head) and tail.strip():
                token=head
                suffix=tail.strip()
        range_match=EPISODE_RANGE.fullmatch(token)
        if range_match:
            numbers=tuple(int(n) for n in range_match.groups())
            if numbers[0]<=numbers[1]:
                if episode is not None and episode!=numbers: return name,None,None
                episode=numbers
                continue
        for pattern,kind in ((SEASON,'season'),(EPISODE,'episode')):
            m=pattern.fullmatch(token)
            if not m: continue
            number=int(m.group(1) or m.group(2))
            if kind=='season':
                if season is not None and season!=number: return name,None,None
                season=number
            else:
                if episode is not None and episode!=number: return name,None,None
                episode=number
            if suffix: content.append(suffix)
            matched=True
            break
        if not matched: content.append(segment)
    if not content: return name,None,None
    # Normalize delimiters for both parsed and unnumbered titles so that
    # "Ну, погоди! Каникулы" is comparable with its numbered form.
    return '. '.join(v.strip(' .') for v in content if v.strip(' .')),season,episode


def title_key(value):
    base,season,episode=title_parts(value)
    return content_key(base)+(' | сезон '+str(season) if season is not None else '')+(' | серия '+str(episode) if episode is not None else '')


# Explicitly bounded editorial naming variants seen in provider reports.
# They are contextual only; no global synonym dictionary or fuzzy matching.
NUMBERED_VARIANTS={frozenset(('адские перевозки','адские грузоперевозки'))}
CYCLE_VARIANTS={frozenset(('вне зоны доступа','россия вне зоны доступа'))}
CAST_WRAPPER=re.compile(r'^(?P<cast>[^"«»]{8,180}?)\s+в\s+(?:(?:детективном|комедийном|историческом|драматическом|художественном|приключенческом)\s+)?(?:сериале|фильме)\s+(?:"([^"]{2,160})"|«([^»]{2,160})»)\s*[.!]?\s*$',re.I)
SPORTS={'футбол','волейбол','баскетбол','гандбол','хоккей','теннис'}


def cast_title(value):
    m=CAST_WRAPPER.fullmatch(value.strip())
    if not m: return None
    # The prefix must actually resemble a cast list, not a year, season,
    # arbitrary review, or an instruction. Require capitalized name pairs.
    people=re.split(r'\s*,\s*|\s+и\s+',m['cast'])
    if not all(re.fullmatch(r'[А-ЯЁ][а-яё-]+\s+[А-ЯЁ][а-яё-]+',p) for p in people): return None
    return m.group(2) or m.group(3)


def sports_components(value):
    # Preserve league, stage, gender and live/replay metadata, and keep
    # both complete participant names. Only the order of the two teams
    # and of complete descriptive components can differ.
    components=value.split('. ')
    if not 3<=len(components)<=6: return None
    if sum(content_key(v) in SPORTS for v in components)!=1: return None
    matches=[i for i,v in enumerate(components) if v.count(' - ')==1]
    if len(matches)!=1: return None
    index=matches[0]
    teams=tuple(sorted(content_key(v) for v in components[index].split(' - ')))
    if not all(teams) or teams[0]==teams[1]: return None
    return teams,tuple(sorted(content_key(v) for i,v in enumerate(components) if i!=index))


def title_relation(a,b):
    """exact: equivalent explicit identity; detail: missing extra metadata;
    episode: explicit contradiction; None: no evidence of a matching title.
    Additional detail is useful for review, but cannot alone enable auto-merge.
    """
    x,s,e=title_parts(a)
    y,t,f=title_parts(b)
    if not x or not y: return None
    xk,yk=content_key(x),content_key(y)
    if not xk or not yk: return None
    contradiction=(s is not None and t is not None and s!=t) or episode_conflict(e,f)
    if xk==yk:
        if contradiction: return 'episode'
        return 'exact' if (s,e)==(t,f) else 'detail'
    # Compare component prefixes instead of arbitrary lexical prefixes.
    px,py=[content_key(v) for v in x.split('. ')],[content_key(v) for v in y.split('. ')]
    if (len(px)<len(py) and px==py[:len(px)]) or (len(py)<len(px) and py==px[:len(py)]):
        if contradiction: return 'episode'
        if e is not None and e==f and s==t: return 'episode_detail'
        return 'detail'
    # A punctuation separator within a series name can be a dot or a
    # dash. Compare complete component prefixes, keeping episode numbers.
    for short,long,sp,lp in ((xk,yk,px,py),(yk,xk,py,px)):
        if any(' '.join(lp[:n])==short for n in range(1,len(lp))):
            if contradiction: return 'episode'
            if isinstance(e,int) and e==f and s==t: return 'episode_detail'
            return 'detail'
    # Cast-led promotional copy is not the original title. Only extract
    # a single terminal quoted title from a narrowly recognized wrapper.
    for wrapped,plain in ((a,b),(b,a)):
        quoted=cast_title(wrapped)
        if quoted is not None:
            base,season,episode=title_parts(quoted)
            other,os,oe=title_parts(plain)
            if content_key(base)==content_key(other):
                if (season is not None and os is not None and season!=os) or episode_conflict(episode,oe): return 'episode'
                return 'detail'
    # Numbered variants require matching explicit season and episode.
    # A cycle's shortened title may omit a caption, but two distinct
    # explicit captions cannot be treated as equal.
    family=frozenset((px[0],py[0]))
    same_caption=px[1:]==py[1:] or not px[1:] or not py[1:]
    if family in NUMBERED_VARIANTS and same_caption and s is not None and t is not None and isinstance(e,int) and isinstance(f,int):
        return 'episode' if contradiction else 'detail'
    if family in CYCLE_VARIANTS and same_caption:
        return 'episode' if contradiction else 'detail'
    # Structured sports descriptions permit swapped teams only with the
    # same full set of other components, and remain contextual evidence.
    sx,sy=sports_components(x),sports_components(y)
    if sx is not None and sx==sy:
        return 'episode' if contradiction else 'reordered' if (s,e)==(t,f) else 'detail'
    # A suffix "-2" is compatible with an explicit season 2 only if
    # both providers specify the same episode. Do not turn sequel numbers
    # into seasons globally, or erase a contradictory season number.
    for full,season,ep,short,other_season,other_ep in ((px,s,e,y,t,f),(py,t,f,x,s,e)):
        if season is None or other_season is not None or not isinstance(ep,int) or ep!=other_ep: continue
        components=short.split('. ')
        m=re.fullmatch(r'(.+?)-(\d{1,4})',components[0])
        if m and full==[content_key(m[1])]+[content_key(v) for v in components[1:]][:len(full)-1]:
            return 'detail' if int(m[2])==season else 'episode'
    # A reversal/rotation of at most four complete title components is
    # contextual evidence only (not an anchor for strict auto-merge).
    if 2<=len(px)==len(py)<=4 and px!=py and all(px) and any(px[i:]+px[:i]==py for i in range(1,len(px))):
        if contradiction: return 'episode'
        return 'reordered' if (s,e)==(t,f) else 'detail'
    # A reordered wording with the exact same tokens and explicit episode
    # may also explain a title translation/word-order difference.
    if e is not None and e==f and s==t and len(xk.split())>=4 and Counter(xk.split())==Counter(yk.split()):
        return 'reordered'
    return None

def metadata_conflict(a,b):
    # Rows are (start, strict title key, original title, stop, episode, subtitle).
    if title_relation(a[2],b[2])=='episode': return 'episode'
    # Compare a plain numeric episode field against an explicit title number.
    for row,other in ((a,b),(b,a)):
        number=title_parts(row[2])[2]
        field=surface_key(other[4])
        if number is not None and field.isdecimal() and episode_conflict(number,int(field)): return 'episode'
    for i,reason in ((4,'episode'),(5,'subtitle')):
        if a[i] and b[i] and title_key(a[i])!=title_key(b[i]):
            return reason
    return None


def duration(a):
    return a[3]-a[0] if a[3] is not None and a[3]>a[0] else None


def duration_ok(a,b):
    x,y=duration(a),duration(b)
    if x is None or y is None: return None
    # Small shifts of both boundaries may change duration by more than five
    # minutes even when the same broadcast is present in both schedules.
    return (abs(x-y)<=max(120,min(300,0.10*max(x,y))) or
            (abs(a[0]-b[0])<=TOLERANCE and abs(a[3]-b[3])<=TOLERANCE))


def stamp(t):
    return datetime.fromtimestamp(t,timezone.utc).isoformat()


def collapse_episode_blocks(rows,other):
    """Align a contiguous sequence of individual episodes with one range.

    Explicit numbers must be consecutive and match the range exactly.
    Unnumbered repeated rows are weaker contextual evidence; only a block
    whose count, title and external boundaries all agree can explain them.
    This is comparison-only; never rewrite persisted programme records.
    """
    starts=[r[0] for r in other]
    result=[]; removed=0; inferred=0; i=0
    while i<len(rows):
        first=rows[i]
        best=None
        pos=bisect_left(starts,first[0]-TOLERANCE)
        while pos<len(other) and starts[pos]<=first[0]+TOLERANCE:
            block=other[pos];pos+=1
            base,season,ep=title_parts(block[2])
            if not isinstance(ep,tuple) or duration(block) is None: continue
            n=ep[1]-ep[0]+1
            if not 2<=n<=8 or i+n>len(rows): continue
            parts=rows[i:i+n]
            if any(duration(r) is None for r in parts): continue
            if abs(parts[-1][3]-block[3])>TOLERANCE: continue
            if any(abs(u[3]-v[0])>60 for u,v in zip(parts,parts[1:])): continue
            if duration(block)<=duration(first)+TOLERANCE: continue
            if block[4] or block[5] or any(r[4] or r[5] for r in parts): continue
            identities=[title_parts(r[2]) for r in parts]
            if any(content_key(x)!=content_key(base) or s!=season for x,s,e in identities): continue
            numbers=[e for x,s,e in identities]
            explicit=numbers==list(range(ep[0],ep[1]+1))
            weak=all(e is None for e in numbers)
            if not explicit and not weak: continue
            # A competing event at the same start or an overlapping part
            # must not be hidden by choosing an arbitrary block.
            if i+n<len(rows) and rows[i+n][0]<parts[-1][3]-60: continue
            if best is not None:
                best=None
                break
            best=(n,block,weak)
        if best:
            n,block,weak=best
            # Use the range identity for the comparison, not for raw data.
            result.append((first[0],first[1],block[2],rows[i+n-1][3],'',''))
            removed+=n-1
            inferred+=int(weak)
            i+=n
        else:
            result.append(first);i+=1
    return result,removed,inferred


def part_boundary_tolerance(a,b):
    # A five-minute window must not span an entire short programme.
    # This stricter bound is local to collapse decisions, not ordinary matching.
    return min(TOLERANCE,duration(a)/4,duration(b)/4)


def collapse_parts(rows,other):
    """Align a genuine one-to-many interval against an independent single row.

    Preserve aligned individual events (including conflicting metadata).
    Require a unique opposing interval, no competing overlapping records and
    tight outer boundaries relative to the lengths of the edge parts.
    Never use a previously synthesized row as independent confirmation.
    """
    starts=[r[0] for r in other]
    result=[]; removed=0; i=0
    while i<len(rows):
        first=rows[i]; best=i
        if duration(first) is not None:
            pos=bisect_left(starts,first[0]-TOLERANCE)
            opponents=[]; aligned=False
            while pos<len(other) and starts[pos]<=first[0]+TOLERANCE:
                r=other[pos]; k=pos; pos+=1
                if duration(r) is None: continue
                bound=part_boundary_tolerance(first,r)
                if abs(first[0]-r[0])>bound: continue
                # Preserve even a conflicting one-to-one record for comparison.
                if abs(first[3]-r[3])<=bound:
                    aligned=True; break
                if (r[3]<=first[3]+bound or title_relation(first[2],r[2])!='exact'
                        or metadata_conflict(first,r)):
                    continue
                # A single record must cover the interval, without another
                # opposing event starting or extending materially inside it.
                if k and (duration(other[k-1]) is None or other[k-1][3]>r[0]+60):
                    continue
                if k+1<len(other) and other[k+1][0]<r[3]-60: continue
                opponents.append(r)
            if not aligned and len(opponents)==1:
                r=opponents[0]; prev=first; candidates=[]
                # Also reject overlapping records on the split side.
                if i and (duration(rows[i-1]) is None or rows[i-1][3]>first[0]+60):
                    result.append(first); i+=1; continue
                for j in range(i+1,min(i+8,len(rows))):
                    cur=rows[j]
                    if (duration(cur) is None or abs(cur[0]-prev[3])>60 or
                        title_relation(first[2],cur[2])!='exact' or
                        any(surface_key(first[k])!=surface_key(cur[k]) for k in (4,5)) or
                        metadata_conflict(cur,r)):
                        break
                    bound=part_boundary_tolerance(cur,r)
                    if abs(cur[3]-r[3])<=bound and (j+1==len(rows) or rows[j+1][0]>=cur[3]-60):
                        candidates.append(j)
                    if cur[3]>r[3]+bound: break
                    prev=cur
                if len(candidates)==1: best=candidates[0]
        if best>i:
            result.append((*first[:3],rows[best][3],*first[4:]))
            removed+=best-i
        else: result.append(first)
        i=best+1
    return result,removed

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
    pairs=[]
    cursor=0
    for i,row in enumerate(a):
        t=row[0]+offset
        while cursor<len(b) and b[cursor][0]<t-TOLERANCE: cursor+=1
        k=cursor;best=None;rank=None
        while k<len(b) and b[k][0]<=t+TOLERANCE:
            relation=title_relation(row[2],b[k][2])
            if relation:
                score=(metadata_conflict(row,b[k]) is not None,relation not in ('exact','episode_detail'),abs(t-b[k][0]))
                if rank is None or score<rank: best,rank=k,score
            k+=1
        if best is not None:
            pairs.append((i,best))
            cursor=best+1
    return a,b,pairs,end-begin


def contextual_boundary_pairs(a,b,pairs):
    """Recover isolated one-to-one misses, never a global clock offset.

    Only existing ordinary matches can bracket a recovery; recovered rows
    cannot bootstrap the next one. No change to shift detection or raw rows.
    """
    recovered=[]
    for (i,j),(k,l) in zip(pairs,pairs[1:]):
        if k!=i+2 or l!=j+2: continue
        x,y=a[i+1],b[j+1]
        dx,dy=duration(x),duration(y)
        if dx is None or dy is None or min(dx,dy)<1800: continue
        bound=min(600,.15*min(dx,dy))
        if not TOLERANCE<abs(x[0]-y[0])<=bound or abs(x[3]-y[3])>bound: continue
        if abs(dx-dy)>min(600,.10*max(dx,dy)): continue
        if min(x[3],y[3])-max(x[0],y[0])<.85*max(dx,dy): continue
        if title_relation(x[2],y[2]) not in ('exact','episode_detail') or metadata_conflict(x,y): continue
        neighbors=((a[i],b[j]),(a[k],b[l]))
        if any(title_relation(u[2],v[2]) not in ('exact','episode_detail')
               or metadata_conflict(u,v) or duration_ok(u,v) is not True
               or abs(u[0]-v[0])>TOLERANCE for u,v in neighbors): continue
        if any(title_relation(u[2],v[2]) is not None
               for u,v in ((a[i],x),(a[k],x),(b[j],y),(b[l],y))): continue
        if any(abs(rows[p][3]-rows[p+1][0])>60
               for rows,index in ((a,i),(b,j)) for p in (index,index+1)): continue
        recovered.append((i+1,j+1))
    return recovered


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
        good=[(i,j) for i,j in pairs if title_relation(x[i][2],y[j][2])=='exact' and not metadata_conflict(x[i],y[j])]
        if span<24*3600 or len(good)<20: continue
        score=100*len(good)/max(len(x),len(y))
        distinct=len({title_key(x[i][2]) for i,j in good})
        if distinct<8 or score<85 or score<(direct or 0)+15: continue
        # A positive value means the right-hand schedule is later.
        # Neither side is established as the reference to real broadcast time.
        candidate={'minutes':offset//60,'percent':round(score,1),'matched':len(good),
                   'overlap_hours':round(span/3600,1),'distinct':distinct,
                   'examples':[{'left_start':stamp(x[i][0]),'right_start':stamp(y[j][0]),
                                'left':x[i][2],'right':y[j][2]}
                               for i,j in good[:5]]}
        if best is None or candidate['percent']>best['percent']: best=candidate
    return best


def missing_intervals_only(missing,opposing):
    """Distinguish a real gap in cached data from competing programmes.
    Do not infer a gap when either side has unknown duration. A minute of
    boundary overlap is tolerated, but not a substantial competing slot.
    """
    if not missing: return True
    if any(duration(r) is None for r in missing+opposing): return False
    merged=[]
    for r in opposing:
        start,stop=r[0],r[3]
        if merged and start<=merged[-1][1]:
            merged[-1]=(merged[-1][0],max(stop,merged[-1][1]))
        else: merged.append((start,stop))
    ends=[x[1] for x in merged]
    for r in missing:
        start,stop=r[0],r[3]
        pos=bisect_left(ends,start)
        overlap=0
        while pos<len(merged) and merged[pos][0]<stop:
            a,b=merged[pos]
            overlap+=max(0,min(stop,b)-max(start,a))
            if overlap>60: return False
            pos+=1
        # A completely different very short programme is still not a gap.
        if overlap>0.1*(stop-start): return False
    return True


def explained_duration(a,b,i,j,pair_set,left,right,window_end):
    """Classify a known duration disagreement without inventing an end time.

    An exact title/episode identity and a verified observation boundary or
    tightly agreeing adjacent broadcasts are required. Merely being the
    final row is not evidence that a provider truncated its programme.
    """
    x,y=a[i],b[j]
    if (duration(x) is None or duration(y) is None or
            title_relation(x[2],y[2]) not in ('exact','episode_detail') or
            metadata_conflict(x,y)):
        return None
    if (window_end is not None and x==left[-1] and y==right[-1]
            and abs(x[0]-y[0])<=120
            and min(x[3],y[3])==window_end<max(x[3],y[3])
            and window_end-max(x[0],y[0])>=300
            and max(x[3],y[3])-window_end<=10800):
        return 'boundary'
    # Within the comparison, a small discrepancy can be corroborated
    # by the immediate preceding and succeeding broadcasts on BOTH sides.
    if not ((i-1,j-1) in pair_set and (i+1,j+1) in pair_set):
        return None
    before=(a[i-1],b[j-1]); after=(a[i+1],b[j+1])
    for u,v in (before,after):
        if (title_relation(u[2],v[2]) not in ('exact','episode_detail')
                or metadata_conflict(u,v) or duration_ok(u,v) is not True
                or abs(u[0]-v[0])>120):
            return None
    # A single omitted tail can be much longer than a presentation
    # discrepancy. Require the longer record to end at the next broadcast
    # on its own side, a genuine empty interval on the shorter side, and
    # two consecutive independently agreeing broadcasts on either side.
    # This proves agreement of the sequence, not the actual end of the show.
    if abs(x[0]-y[0])<=120 and abs(x[3]-y[3])>600:
        short,long,short_next,long_next=(x,y,after[0],after[1]) if x[3]<y[3] else (y,x,after[1],after[0])
        gap=short_next[0]-short[3]
        if (min(duration(x),duration(y))>=300
                and min(duration(x),duration(y))>=.25*max(duration(x),duration(y))
                and 600<gap<=10800 and abs(x[3]-y[3])<=10800
                and -60<=long_next[0]-long[3]<=120
                and -60<=x[0]-before[0][3]<=120 and -60<=y[0]-before[1][3]<=120
                and (i-2,j-2) in pair_set and (i+2,j+2) in pair_set):
            surrounding=[(a[i+k],b[j+k]) for k in (-2,-1,1,2)]
            if (all(title_relation(u[2],v[2]) in ('exact','episode_detail') and not metadata_conflict(u,v)
                    and duration_ok(u,v) is True and abs(u[0]-v[0])<=120 for u,v in surrounding)
                    and all(-60<=rows[index+1][0]-rows[index][3]<=120
                            for rows,pos in ((a,i),(b,j)) for index in (pos-2,pos+1))):
                return 'tail_gap'
    if (abs(x[0]-y[0])>120 or abs(x[3]-y[3])>600
            or abs(duration(x)-duration(y))>600
            or not -60<=after[0][0]-x[3]<=600
            or not -60<=after[1][0]-y[3]<=600
            or not -60<=x[0]-before[0][3]<=120
            or not -60<=y[0]-before[1][3]<=120):
        return None
    overlap=max(0,min(x[3],y[3])-max(x[0],y[0]))
    return 'adjacent' if overlap>=.85*max(duration(x),duration(y)) else None


def diagnostic_event(row):
    return {'title':row[2],'start':stamp(row[0]),'stop':stamp(row[3]) if duration(row) is not None else None,
            'episode':row[4],'subtitle':row[5]}


def duration_context(rows,index,raw):
    return {'current':diagnostic_event(rows[index]),
            'previous':diagnostic_event(rows[index-1]) if index else None,
            'next':diagnostic_event(rows[index+1]) if index+1<len(rows) else None,
            'last_compared':index==len(rows)-1,'last_available':rows[index]==raw[-1]}


def raw_overlap_context(row,opposing):
    """Bounded diagnostic only; overlapping entries are not proof of identity."""
    examples=[]; count=0
    start=row[0]
    stop=row[3] if duration(row) is not None else None
    for other in opposing:
        if other[0]>max(start+TOLERANCE,stop if stop is not None else start): break
        end=other[3] if duration(other) is not None else None
        if not (abs(start-other[0])<=TOLERANCE or
                (stop is not None and end is not None and start<end and other[0]<stop)):
            continue
        count+=1
        if len(examples)<8: examples.append(diagnostic_event(other))
    return {'count':count,'events':examples,'truncated':count>len(examples)}


def sequence_metrics(a,b,good):
    """Measure an observed common timeline without filling any gaps.

    Count diverse transitions on BOTH providers, using the less informative
    side as a bound. Repeated slots and a uniform hourly cadence alone cannot
    constitute independent contextual evidence.
    """
    close=0; transitions=0; left_changes=set(); right_changes=set()
    bands_left=set(); bands_right=set(); anchor_days=set()
    coverage=0; previous=None; last=None; largest=0
    begin=max(a[0][0],b[0][0]) if a and b else 0
    end=min(a[-1][0],b[-1][0]) if a and b else begin
    for i,j in good:
        x,y=a[i],b[j]
        if duration(x) is None or duration(y) is None:
            previous=None
            continue
        delta=max(abs(x[0]-y[0]),abs(x[3]-y[3]))
        largest=max(largest,delta)
        if delta>60 or duration_ok(x,y) is not True:
            previous=None
            continue
        close+=1
        bands_left.add(round(duration(x)/300))
        bands_right.add(round(duration(y)/300))
        if title_relation(x[2],y[2]) in ('exact','episode_detail'):
            anchor_days.add(datetime.fromtimestamp(max(x[0],y[0]),timezone.utc).date())
        # Union of actual intersecting intervals; clip to the common span.
        lo=max(begin,x[0],y[0]); hi=min(end,x[3],y[3])
        if hi>lo:
            coverage+=max(0,hi-max(lo,last if last is not None else begin))
            last=max(hi,last if last is not None else begin)
        # Compare base programme names rather than counting consecutive
        # episodes of a single repeating cycle as different transitions.
        lx,ry=content_key(title_parts(x[2])[0]),content_key(title_parts(y[2])[0])
        if previous is not None:
            pi,pj,pl,pr=previous
            if (i==pi+1 and j==pj+1
                    and abs(x[0]-a[pi][3])<=120 and abs(y[0]-b[pj][3])<=120):
                transitions+=1
                if pl!=lx: left_changes.add((pl,lx))
                if pr!=ry: right_changes.add((pr,ry))
        previous=(i,j,lx,ry)
    return {'sequence_close_count':close,'sequence_transitions':transitions,
            'sequence_distinct_transitions':min(len(left_changes),len(right_changes)),
            'sequence_duration_bands':min(len(bands_left),len(bands_right)),
            'sequence_coverage_percent':round(100*coverage/(end-begin),3) if end>begin else 0,
            'sequence_max_boundary_delta_seconds':largest,
            'sequence_anchor_days':len(anchor_days)}


def sequence_proof(s,*,fresh=False):
    """An additional initial-merge path for verified SAME channel names.

    Only completely aligned, diverse, uncollapsed sequences qualify. A
    separate shorter but still substantial fresh subwindow is allowed only
    when the full window already passes the stronger test.
    """
    matched=s['matched']
    return (s['status']=='strong' and s['percent']==100
            and not s['shift'] and not s['conflicts'] and not s.get('duration_explained')
            and not s.get('parts_left') and not s.get('parts_right') and not s.get('inferred_blocks')
            and not s.get('contextual_boundary_matches')
            and not s['unmatched_left'] and not s['unmatched_right']
            and s['left_count']==s['right_count']==matched
            and s['duration_known']==s['duration_agree']==matched
            and s['overlap_hours']>=(36 if fresh else 72)
            and matched>=(40 if fresh else 80)
            and s.get('anchor_count',0)>=(6 if fresh else 12)
            and s.get('anchor_distinct',0)>=(4 if fresh else 6)
            and s.get('sequence_anchor_days',0)>=2
            and s.get('sequence_close_count',0)*100>=matched*98
            and s.get('sequence_transitions',0)*100>=(matched-1)*90
            and s.get('sequence_distinct_transitions',0)>=(8 if fresh else 12)
            and s.get('sequence_duration_bands',0)>=6
            and s.get('sequence_coverage_percent',0)>=90
            and s.get('sequence_max_boundary_delta_seconds',float('inf'))<=120)


def analyse(left,right,exact,*,window_end=None):
    raw_left,raw_right=len(left),len(right)
    original_left,original_right=left,right
    # Range alignment precedes generic repeated-title block alignment.
    left,ranges_left,inferred_left=collapse_episode_blocks(left,right)
    right,ranges_right,inferred_right=collapse_episode_blocks(right,left)
    # Each side must use the same pre-collapse evidence, never the other
    # side's newly synthesized intervals.
    before_left,before_right=left,right
    left,parts_left=collapse_parts(before_left,before_right)
    right,parts_right=collapse_parts(before_right,before_left)
    parts_left+=ranges_left;parts_right+=ranges_right
    a,b,pairs,span=matching(left,right)
    wide=set(contextual_boundary_pairs(a,b,pairs))
    pairs=sorted(pairs+list(wide))
    seen_a=set();seen_b=set();good=[];conflicts=[];examples=[];conflict_examples=[];boundary_examples=[]
    format_matches=detail_matches=episode_detail_matches=reordered_matches=duration_known=duration_agree=0
    anchors=set();anchor_count=0
    duration_explained=Counter();pair_set=set(pairs)-wide
    for i,j in pairs:
        x,y=a[i],b[j]
        seen_a.add(i);seen_b.add(j)
        conflict=metadata_conflict(x,y)
        boundary=(i,j) in wide
        d=True if boundary else duration_ok(x,y)
        explanation=explained_duration(a,b,i,j,pair_set,left,right,window_end) if d is False and not conflict else None
        relation=title_relation(x[2],y[2])
        detail=relation in ('detail','reordered')
        if conflict:
            conflicts.append(conflict)
        else:
            good.append((i,j))
            if detail:
                detail_matches+=1
                reordered_matches+=int(relation=='reordered')
            elif relation=='episode_detail': episode_detail_matches+=1
            elif x[1]!=y[1]: format_matches+=1
            if relation in ('exact','episode_detail') and d is True and not boundary:
                anchor_count+=1
                anchors.add(title_key(x[2]))
            if d is not None:
                duration_known+=1
                duration_agree+=int(d)
                if not d:
                    if explanation: duration_explained[explanation]+=1
                    else: conflicts.append('duration')
        if conflict or d is False or boundary or detail or relation=='episode_detail' or x[1]!=y[1]:
            target=conflict_examples if conflict or d is False else boundary_examples if boundary else examples
            if len(target)<12:
                target.append({'left':x[2],'right':y[2],'left_start':stamp(x[0]),'right_start':stamp(y[0]),
                             'left_stop':stamp(x[3]) if duration(x) is not None else None,
                             'right_stop':stamp(y[3]) if duration(y) is not None else None,
                             'duration_delta_seconds':abs(duration(x)-duration(y)) if d is not None else None,
                             'kind':conflict or ('contextual_boundary' if boundary else ('duration_'+explanation if explanation else 'duration') if d is False else relation if relation in ('detail','reordered','episode_detail') else 'format')})
                if d is False:
                    target[-1]['left_context']=duration_context(a,i,left)
                    target[-1]['right_context']=duration_context(b,j,right)
                    target[-1]['raw_left_overlap']=raw_overlap_context(y,original_left)
                    target[-1]['raw_right_overlap']=raw_overlap_context(x,original_right)
    # Always surface real contradictions before harmless presentation variants.
    examples=(conflict_examples+boundary_examples+examples)[:12]
    unmatched_a=[r for i,r in enumerate(a) if i not in seen_a]
    unmatched_b=[r for j,r in enumerate(b) if j not in seen_b]
    for side,rows,opposing in (('left',unmatched_a,original_right),('right',unmatched_b,original_left)):
        for r in rows[:6]:
            if len(examples)>=24: break
            examples.append({'left':r[2] if side=='left' else None,'right':r[2] if side=='right' else None,
                             'left_start':stamp(r[0]) if side=='left' else None,'right_start':stamp(r[0]) if side=='right' else None,
                             'left_stop':stamp(r[3]) if side=='left' and duration(r) is not None else None,
                             'right_stop':stamp(r[3]) if side=='right' and duration(r) is not None else None,
                             'kind':'unmatched','raw_event':diagnostic_event(r),
                             'raw_opposing_overlap':raw_overlap_context(r,opposing)})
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
    offsets=sorted(abs(a[i][0]-b[j][0]) for i,j in good)
    unmatched_durations=[duration(r) for r in unmatched_a+unmatched_b]
    return {**exact,**sequence_metrics(a,b,good),'status':status,'exact_percent':exact['percent'],'percent':percent,
            'matched':len(good),'left_count':len(a),'right_count':len(b),
            'overlap_hours':round(span/3600,1),'distinct':distinct,
            'format_matches':format_matches,'detail_matches':detail_matches,
            'episode_detail_matches':episode_detail_matches,'reordered_matches':reordered_matches,
            'anchor_count':anchor_count,'anchor_distinct':len(anchors),
            'contextual_boundary_matches':len(wide),
            'unmatched_seconds':sum(unmatched_durations) if all(v is not None for v in unmatched_durations) else None,
            'missing_intervals_only':missing_intervals_only(unmatched_a,b) and missing_intervals_only(unmatched_b,a),
            'p95_start_delta_seconds':offsets[(len(offsets)*95+99)//100-1] if offsets else None,
            'parts_left':parts_left,'parts_right':parts_right,'raw_left_count':raw_left,'raw_right_count':raw_right,
            'range_parts_left':ranges_left,'range_parts_right':ranges_right,'inferred_blocks':inferred_left+inferred_right,
            'duration_known':duration_known,
            'duration_agree':duration_agree,'duration_explained':dict(duration_explained),'conflicts':dict(Counter(conflicts)),
            'unmatched_left':len(unmatched_a),'unmatched_right':len(unmatched_b),
            'median_start_delta_seconds':round(median(offsets),1) if offsets else None,
            'shift':shift,'differences':examples,
            'examples':[{'start':stamp(a[i][0]),'other_start':stamp(b[j][0]),'title':a[i][2]} for i,j in good[:3]]}


def auto_evidence(s,*,contextual=False):
    """Classify evidence, not identity. The caller must enforce source,
    channel-name, region, freshness and ambiguity constraints separately.
    Contextual evidence is for initial merging of verified matching names;
    a held group's recovery continues to require strict evidence.
    """
    # Unnumbered episodes can explain the display score but cannot be
    # independent proof of their order or exact identity.
    if s.get('inferred_blocks',0): return 'review'
    explained=sum(s.get('duration_explained',{}).values())
    if not (s['status']=='strong' and s['percent'] is not None and s['percent']>=95
            and s['matched']>=20 and s['distinct']>=8 and s['overlap_hours']>=24
            and not s['shift'] and not s['conflicts']
            and s['duration_known']*5>=s['matched']*4
            and s['duration_agree']+explained==s['duration_known']):
        return 'review'
    left,right=s['unmatched_left'],s['unmatched_right']
    wide=s.get('contextual_boundary_matches',0)
    if wide:
        # This is deliberately separate from strict evidence, history, gaps,
        # sequence proof and the exception for a truncated duration.
        if (contextual and wide<=2 and not explained and not left and not right
                and not s.get('parts_left') and not s.get('parts_right')
                and s['percent']==100 and s['overlap_hours']>=48 and s['matched']>=30
                and s['duration_known']==s['matched']
                and s.get('anchor_count',0)*10>=s['matched']*9
                and s.get('anchor_distinct',0)>=12
                and s.get('median_start_delta_seconds') is not None and s['median_start_delta_seconds']<=60
                and s.get('p95_start_delta_seconds') is not None and s['p95_start_delta_seconds']<=300):
            return 'contextual_boundary'
        return 'review'
    if explained:
        # Never use an explained duration to release a held group. Allow
        # precisely one such discrepancy for otherwise complete, strongly
        # corroborated initial comparisons, not in addition to missing rows.
        if (contextual and explained==1 and not left and not right and s['percent']==100
                and s['overlap_hours']>=48 and s['duration_known']==s['matched']
                and s.get('anchor_count',0)>=20 and s.get('anchor_count',0)*10>=s['matched']*7
                and s.get('anchor_distinct',0)>=8
                and s.get('median_start_delta_seconds') is not None and s['median_start_delta_seconds']<=120
                and s.get('p95_start_delta_seconds') is not None and s['p95_start_delta_seconds']<=300):
            if s.get('duration_explained',{}).get('tail_gap'):
                # A long empty tail is weaker than a known comparison
                # boundary; require a longer period and denser anchors.
                if (s['overlap_hours']<60 or s['matched']<30 or s.get('anchor_distinct',0)<12
                        or s.get('anchor_count',0)*10<(s['matched']-1)*9): return 'review'
                return 'duration_tail_gap'
            return 'duration_boundary'
        return 'review'
    if not s.get('detail_matches',0) and not left and not right: return 'strict'
    if not contextual: return 'review'
    if sequence_proof(s): return 'sequence'
    # Sparse film schedules are unfairly penalized by event counts. Allow
    # one confirmed gap (at most an hour and 2% of the common period) when
    # the remaining records have especially strong independent anchors.
    # This never permits a substituted programme occupying the same slot.
    seconds=s.get('unmatched_seconds')
    if (left+right==1 and s.get('missing_intervals_only') is True
            and seconds is not None and 0<seconds<=min(3600,s['overlap_hours']*3600*.02)
            and s['overlap_hours']>=48 and s.get('anchor_count',0)>=20
            and s.get('anchor_count',0)*10>=s['matched']*7 and s.get('anchor_distinct',0)>=8
            and s['duration_known']==s['matched']
            and s.get('median_start_delta_seconds') is not None and s['median_start_delta_seconds']<=120
            and s.get('p95_start_delta_seconds') is not None and s['p95_start_delta_seconds']<=300):
        return 'gap'
    # A missing complete feature film can exceed an hour. Use coverage,
    # not just the number of records, and require overwhelming exact support.
    if (left+right==1 and s.get('missing_intervals_only') is True
            and seconds is not None and 0<seconds<=min(10800,s['overlap_hours']*3600*.04)
            and s['overlap_hours']>=60 and s['matched']>=30
            and s.get('anchor_count',0)*10>=s['matched']*9 and s.get('anchor_distinct',0)>=12
            and s['duration_known']==s['matched']
            and s.get('median_start_delta_seconds') is not None and s['median_start_delta_seconds']<=120
            and s.get('p95_start_delta_seconds') is not None and s['p95_start_delta_seconds']<=300):
        return 'gap'
    if s['percent']<98: return 'review'
    # Contextual support must come from many independent, exact/episode
    # anchors spanning two days; a generic title prefix by itself is weak.
    if not (s['overlap_hours']>=48 and s['matched']>=50
            and s.get('anchor_count',0)>=20 and s.get('anchor_count',0)*10>=s['matched']*3
            and s.get('anchor_distinct',0)>=8 and s['duration_known']==s['matched']
            and s.get('median_start_delta_seconds') is not None and s['median_start_delta_seconds']<=60
            and s.get('p95_start_delta_seconds') is not None and s['p95_start_delta_seconds']<=180):
        return 'review'
    # At most one short, one-sided missing record; never silently accept
    # different programmes on both sides or an unknown/long missing block.
    if left+right:
        seconds=s.get('unmatched_seconds')
        if (left+right!=1 or s.get('missing_intervals_only') is not True or s['percent']<99 or seconds is None or seconds>900
                or seconds>s['overlap_hours']*3600*.005):
            return 'review'
    return 'contextual'


def safe_for_auto(s,*,contextual=False):
    return auto_evidence(s,contextual=contextual)!='review'
