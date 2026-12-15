"""Bounded in-memory index of programme sequences and UTC start times.

Fingerprints nominate candidates only. A complete schedule comparison is
still mandatory. No source requests, persisted fingerprints or new SQL writes.
"""
from collections import defaultdict
from itertools import combinations
from core.schedule_evidence import title_key,TOLERANCE

MAX_CHANNELS=2000
MAX_BUCKET_CHANNELS=12
MAX_BUCKET_RECORDS=48
MIN_SEQUENCES=5
MIN_SPAN=6*3600
MAX_GAP=3*3600


def fingerprints(rows):
    names=[title_key(r[2]) for r in rows]
    for i in range(len(rows)-2):
        seq=tuple(names[i:i+3])
        if not all(seq) or len(set(seq))!=3: continue
        t,u,v=(rows[j][0] for j in range(i,i+3))
        if not (0<u-t<=MAX_GAP and 0<v-u<=MAX_GAP): continue
        # Two staggered 10-minute grids ensure that a five-minute tolerance
        # can survive a bucket boundary. Actual starts are checked again.
        for grid in (0,TOLERANCE):
            yield (seq,grid,int((t+grid)//(2*TOLERANCE))), (t,u,v)


def content_pairs(groups,events,query='',excluded=()):
    """Return pairs with independent sequence votes, not a probability.
    Only cross-source pairs are nominated; repeated crowded keys are ignored.
    """
    lookup={g['id']:g for g in groups}
    sources={g['id']:g['members'][0]['source'] for g in groups}
    searchable={g['id']:' '.join([g['id'],g['name'],g['members'][0]['name'],*g['aliases']]).casefold()
                for g in groups}
    q=query.casefold()
    ids=sorted(cid for cid in lookup if sources[cid]!='demo')
    incomplete=len(ids)>MAX_CHANNELS
    ids=ids[:MAX_CHANNELS]
    # Overflowed keys retain only a sentinel instead of unbounded records.
    index={}
    for cid in ids:
        for key,times in fingerprints(events.get(cid,[])):
            if key not in index: index[key]=[]
            bucket=index[key]
            if bucket is None: continue
            if len(bucket)>=MAX_BUCKET_RECORDS:
                index[key]=None
            else:
                bucket.append((cid,times))
    votes=defaultdict(dict)
    crowded=0
    excluded=set(excluded)
    for (seq,_,_),bucket in index.items():
        if bucket is None or len({cid for cid,_ in bucket})>MAX_BUCKET_CHANNELS:
            crowded+=1
            continue
        for (a,ta),(b,tb) in combinations(bucket,2):
            if a==b or sources[a]==sources[b]: continue
            pair=tuple(sorted((a,b)))
            if pair in excluded: continue
            if q and q not in searchable[a] and q not in searchable[b]: continue
            if any(abs(x-y)>TOLERANCE for x,y in zip(ta,tb)): continue
            # One vote per distinct title sequence, even across staggered
            # grids or repeats. Retain its earliest/last occurrence.
            t=min(ta[0],tb[0])
            first,last=votes[pair].get(seq,(t,t))
            votes[pair][seq]=(min(first,t),max(last,t))
    result={}
    for pair,seqs in votes.items():
        if len(seqs)<MIN_SEQUENCES: continue
        first=min(v[0] for v in seqs.values())
        last=max(v[1] for v in seqs.values())
        if last-first<MIN_SPAN: continue
        result[pair]={'sequences':len(seqs),'span_hours':round((last-first)/3600,1)}
    return result,{'fingerprint_channels':len(ids),'fingerprint_keys':len(index),
                   'fingerprint_crowded_keys':crowded,'fingerprint_incomplete':incomplete}
