"""Read-only filename suggestions for logical channels.

Exact stored IDs and verified names rank first. Filename suffixes are
suggestion hints only. Never assign, merge, or learn aliases from them.
"""
from collections import defaultdict,Counter
from pathlib import Path
import re
from core.channel_lookup import ChannelIndex
from core.channel_duplicates import normalized
from core.channel_groups import clean
from core.picon_assignments import bindings,group_state
from core.channel_time_versions import compatible,shift,variant_key

COUNTRIES=set('ru by ua kz am ge az uz kg tj md de at ch gb uk us ca fr it es pt pl cz sk hu ro bg rs hr ba si mk me al gr tr il in pk cn jp kr se no dk fi ee lv lt nl be au nz ie ar br mx cl co pe za'.split())
MAX_CANDIDATES=12
MAX_BATCH=250
MAX_PRESENTATION_LABELS=50
MAX_VARIANTS=12


def presentation_key(value):
    """Formatting hints only. Keep words, digits, punctuation and regions.

    Underscores, spacing around percent/parentheses, Unicode dash typography
    and terminal signed offsets can differ between a filename and a channel.
    Never strip a signed offset, and never merge groups on this key.
    """
    value=normalized(value).replace('_',' ').translate(str.maketrans('‐‑‒–—','-----'))
    value=re.sub(r'\s*%\s*','%',value)
    value=re.sub(r'\(\s*','(',value)
    value=re.sub(r'\s*\)',')',value)
    return variant_key(' '.join(value.split()))


def suffix(value,pattern):
    # A complete trailing token or bracketed token, never an arbitrary word
    # ending, so e.g. 1HD and HD Life remain intact.
    return re.sub(r'(?:\s+(?:'+pattern+r')|\s*\((?:'+pattern+r')\)|\s*\[(?:'+pattern+r')\])$','',value,flags=re.I).strip()


def variants(filename):
    try: stem=clean(Path(filename).stem,160)
    except ValueError: return []
    country='|'.join(sorted(COUNTRIES))
    patterns=(('orig',1),(country,2),('fhd|uhd|hd|sd|4k|8k',3))
    # Try suffixes in any order, including bracketed tokens. The maximum
    # penalty retains the old ranking for "HD RU orig". No regional name
    # or unmarked number is removed.
    seen={stem:0}; queue=[stem]
    while queue and len(seen)<MAX_VARIANTS:
        value=queue.pop(0)
        for pattern,penalty in patterns:
            base=suffix(value,pattern)
            if not base or base==value: continue
            rank=max(seen[value],penalty)
            if base not in seen:
                seen[base]=rank
                queue.append(base)
                if len(seen)>=MAX_VARIANTS: break
            elif rank<seen[base]:
                seen[base]=rank
    return list(seen.items())


def provider_previews(picons,group):
    """Describe only existing provider files, not effective/manual/library icons."""
    result=[]
    for cid in group['expected']:
        try:
            path=picons.path(cid,'auto')
            stat=path.stat()
            if not path.is_file(): continue
        except (ValueError,OSError): continue
        result.append({'id':cid,'source':cid.split('.',1)[0],
                       'revision':str(stat.st_mtime_ns)+'-'+str(stat.st_size)})
    return result


def match_rows(library,groups,query='',status='all',*,picons=None):
    if not isinstance(query,str) or len(query)>200 or status not in ('all','suggested','review','ambiguous','blocked','not_found','assigned','partial'):
        raise ValueError('Invalid search or filter')
    summary,images,_=library.index()
    with groups.store.db() as db:
        db.execute('BEGIN')
        index=ChannelIndex(groups,db)
        assigned=bindings(db)
    matches=defaultdict(dict)
    lookup_cache={}
    presentation=defaultdict(set)
    for name in index.names:
        k=presentation_key(name)
        if k: presentation[k].add(name)
    uncertain=set()

    def lookup(name,is_id=False):
        cache_key=(name,is_id)
        if cache_key not in lookup_cache:
            lookup_cache[cache_key]=index.lookup(tvg_id=name) if is_id else index.lookup(name=name)
        return lookup_cache[cache_key]

    def remember(digest,img,filename,name,c,result,level,rank,reason,extra_blockers=()):
        if 'shift_version' in c['blockers']: return
        reasons=[r for r in c['reasons'] if r['level']==level]
        if not reasons: return
        blockers=list(dict.fromkeys([*c['blockers'],*extra_blockers]))
        verified=any(r['verified'] for r in reasons) and 'rejected_name' not in blockers
        certain=(rank<=1 and verified and not blockers and
                 result['candidate_count']==1 and not result['truncated'])
        candidate={'sha256':digest,'filename':filename,'matched_name':name,
                   'rank':rank,'verified':verified,'certain':certain,'reason':reason,
                   'blockers':blockers,'width':img['width'],'height':img['height']}
        old=matches[c['id']].get(digest)
        order=lambda x:(x['rank'],bool(x['blockers']),not x['certain'],not x['verified'],x['filename'].casefold(),x['filename'])
        if old is None or order(candidate)<order(old):
            matches[c['id']][digest]=candidate

    for digest,img in images.items():
        if img['status']!='transparent': continue
        for filename in img['names']:
            for name,penalty in variants(filename):
                # Exact stored IDs and verified names retain their old
                # ranking. Suffix-derived and other hints never qualify.
                if penalty==0:
                    result=lookup(name,True)
                    if result['truncated']: uncertain.add(digest)
                    for c in result['candidates']:
                        remember(digest,img,filename,name,c,result,'id',0,'id')
                result=lookup(name)
                if result['truncated']: uncertain.add(digest)
                for c in result['candidates']:
                    remember(digest,img,filename,name,c,result,'exact',1+penalty,
                             {0:'exact',1:'orig',2:'country',3:'quality_suffix'}[penalty])
                    remember(digest,img,filename,name,c,result,'quality',6,'quality')
                    remember(digest,img,filename,name,c,result,'family',7,'family')
                # Match presentation changes symmetrically using existing
                # stored labels, without treating a constructed name as ID.
                k=presentation_key(name)
                labels=presentation.get(k,())
                if len(labels)>MAX_PRESENTATION_LABELS:
                    uncertain.add(digest)
                    continue
                for label in sorted(labels):
                    if label==normalized(name): continue
                    if len(label)>160 or any(not c.isprintable() for c in label):
                        uncertain.add(digest)
                        continue
                    alternate=lookup(label)
                    if alternate['truncated']: uncertain.add(digest)
                    for c in alternate['candidates']:
                        members=index.groups[c['id']]['members']
                        requested=shift(name)
                        if len(requested)>1 or any(shift(m['name'])!=requested for m in members): continue
                        denied=any(kind=='name' and presentation_key(value)==k
                                   for kind,value in index.denied[c['id']])
                        remember(digest,img,filename,label,c,alternate,'exact',5,'presentation',
                                 ('rejected_name',) if denied else ())
    # If candidate enumeration was incomplete for a bitmap, never make
    # any of its visible matches eligible for bulk assignment.
    for candidates in matches.values():
        for digest,candidate in candidates.items():
            if digest in uncertain: candidate['certain']=False
    # A single bitmap can be shared by different channels. Do not treat
    # a collision as evidence that these channels are identical.
    owners=Counter(digest for candidates in matches.values() for digest in candidates)
    rows=[]; counts=Counter()
    for gid,g in index.groups.items():
        candidates=sorted(matches[gid].values(),key=lambda x:(x['rank'],not x['verified'],x['sha256']))
        for c in candidates: c['group_count']=owners[c['sha256']]
        best=[c for c in candidates if c['rank']==candidates[0]['rank']] if candidates else []
        if gid in index.held or not g['members'] or any(m.get('missing') for m in g['members']):
            state='blocked'
        elif not candidates: state='not_found'
        elif all(c['blockers'] for c in candidates): state='blocked'
        elif len(best)>1: state='ambiguous'
        elif best[0]['certain'] and best[0]['group_count']==1: state='suggested'
        else: state='review'
        expected=group_state(g,assigned)
        own={d for d in expected.values() if d}
        assigned_digest=next(iter(own)) if len(own)==1 and all(expected.values()) else None
        can_assign=gid not in index.held and bool(g['members']) and not any(m.get('missing') for m in g['members']) and compatible(g['members'])
        if assigned_digest: state='assigned'
        elif own: state='partial'
        counts[state]+=1
        bulk=None
        # A weaker alternative is still an alternative: bulk is stricter
        # than the ordinary suggested label. Never hide a manual upload.
        if (state=='suggested' and can_assign and len(candidates)==1 and
                not summary['truncated'] and picons is not None):
            try:
                if not any(picons.path(cid,'manual').exists() for cid in expected):
                    bulk={'id':gid,'digest':candidates[0]['sha256'],'revision':g['revision'],'expected':expected}
            except (ValueError,OSError): pass
        rows.append({'id':gid,'name':g['name'],'revision':g['revision'],'status':state,
                     'expected':expected,'assigned_digest':assigned_digest,'can_assign':can_assign,
                     'bulk_candidate':bulk,'candidate_count':len(candidates),'candidates':candidates[:MAX_CANDIDATES]})
    q=normalized(query)
    rows.sort(key=lambda r:(normalized(r['name']),r['id']))
    rows=[r for r in rows if (status=='all' or status==r['status']) and
          (not q or q in normalized(r['name']) or q in normalized(r['id']) or
           any(q in normalized(v) for v in [*index.groups[r['id']]['aliases'],
               *index.groups[r['id']]['tvg_ids'],*(m['name'] for m in index.groups[r['id']]['members']),
               *(m['id'] for m in index.groups[r['id']]['members'])]) or
           any(q in normalized(name) for digest in matches[r['id']] for name in images[digest]['names']))]
    return summary,dict(counts),rows


def report(library,groups,query='',status='all',page=1,limit=25,*,picons=None):
    if type(page) is not int or page<1 or type(limit) is not int or not 1<=limit<=50:
        raise ValueError('Invalid pagination')
    summary,counts,rows=match_rows(library,groups,query,status,picons=picons)
    total=len(rows);pages=max(1,(total+limit-1)//limit);page=min(page,pages)
    visible=rows[(page-1)*limit:page*limit]
    if picons is not None:
        for row in visible: row['provider_picons']=provider_previews(picons,row)
    return {'library':summary,'counts':dict(counts),'total':total,'page':page,'pages':pages,
            'items':visible}


def bulk_preview(library,groups,picons,query='',status='all'):
    _,_,rows=match_rows(library,groups,query,status,picons=picons)
    items=[r['bulk_candidate'] for r in rows if r['bulk_candidate']]
    return {'total':len(items),'limit':MAX_BATCH,'items':items[:MAX_BATCH]}
