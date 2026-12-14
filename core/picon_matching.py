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
from core.channel_time_versions import compatible

COUNTRIES=set('ru by ua kz am ge az uz kg tj md de at ch gb uk us ca fr it es pt pl cz sk hu ro bg rs hr ba si mk me al gr tr il in pk cn jp kr se no dk fi ee lv lt nl be au nz ie ar br mx cl co pe za'.split())
MAX_CANDIDATES=12
MAX_BATCH=250


def variants(filename):
    try: stem=clean(Path(filename).stem,160)
    except ValueError: return []
    out=[(stem,0)]
    value=re.sub(r'\s+orig$','',stem,flags=re.I).strip()
    if value!=stem: out.append((value,1))
    parts=value.rsplit(None,1)
    if len(parts)==2 and parts[1].casefold() in COUNTRIES:
        value=parts[0]
        out.append((value,2))
    base=re.sub(r'\s+(?:fhd|uhd|hd|sd|4k|8k)$','',value,flags=re.I).strip()
    if base and base!=value: out.append((base,3))
    return out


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
    for digest,img in images.items():
        if img['status']!='transparent': continue
        for filename in img['names']:
            for name,penalty in variants(filename):
                cache_key=(name,penalty)
                if cache_key not in lookup_cache:
                    # For exact original filenames alone, check stored IDs.
                    # Names and suffix-derived variants remain suggestions.
                    id_result=index.lookup(tvg_id=name) if penalty==0 else None
                    name_result=index.lookup(name=name)
                    lookup_cache[cache_key]=(id_result,name_result)
                id_result,name_result=lookup_cache[cache_key]
                for result,is_id in ((id_result,True),(name_result,False)):
                    if result is None: continue
                    for c in result['candidates']:
                        # Disallow a filename-derived regional/time-shift
                        # disagreement. Other blockers remain visible.
                        if 'shift_version' in c['blockers']: continue
                        reasons=[r for r in c['reasons'] if r['level']==('id' if is_id else 'exact')]
                        if not reasons: continue
                        verified=any(r['verified'] for r in reasons)
                        rank=0 if is_id else 1+penalty
                        certain=(rank<=1 and verified and not c['blockers'] and
                                 result['candidate_count']==1 and not result['truncated'])
                        candidate={'sha256':digest,'filename':filename,'matched_name':name,
                                   'rank':rank,'verified':verified,'certain':certain,
                                   'blockers':c['blockers'],'width':img['width'],'height':img['height']}
                        old=matches[c['id']].get(digest)
                        order=lambda x:(x['rank'],not x['certain'],not x['verified'],x['filename'].casefold(),x['filename'])
                        if old is None or order(candidate)<order(old):
                            matches[c['id']][digest]=candidate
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
           any(q in normalized(c['filename']) for c in r['candidates']))]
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
