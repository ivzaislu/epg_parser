"""Explicit local coverage and integrity audit; restore only exact originals."""
import hashlib
from collections import Counter,defaultdict
from datetime import datetime,timezone
from PIL import Image,UnidentifiedImageError
from core.picon_assignments import bindings,bound_path
from core.picon_library import read_png,inspect_png
from core.picons import ID

STATES=('library','broken','manual','provider','missing')
GROUP_STATES=('complete','partial','broken','conflict','unassigned')
MAX_DETAILS=100


def snapshot(picons,groups,allowed):
    with picons.store.db() as db:
        db.execute('BEGIN')
        raw=groups._raw(db)
        logical=groups._list(db,raw)
        assigned=bindings(db)
    return {cid:c for cid,c in raw.items() if c['source'] in allowed},logical,assigned,raw


def health(picons,digest):
    path=bound_path(picons.root,digest)
    if path is None or path.parent.is_symlink(): return 'invalid'
    if path.is_symlink(): return 'invalid'
    if not path.exists(): return 'missing'
    try:
        raw=read_png(path)
        if hashlib.sha256(raw).hexdigest()!=digest or inspect_png(raw)['status']!='transparent':
            return 'invalid'
    except (ValueError,OSError,UnidentifiedImageError,Image.DecompressionBombError):
        return 'invalid'
    return 'ok'


def audit(picons,groups,allowed):
    """Count enabled raw channels separately from enabled logical groups."""
    with picons.local_lock:
        raw,logical,assigned,all_raw=snapshot(picons,groups,allowed)
        checks={digest:health(picons,digest) for digest in set(assigned[cid] for cid in raw if cid in assigned)}
        counts=Counter({k:0 for k in STATES})
        sources=defaultdict(Counter)
        problems=[]
        channel_state={}
        for cid,c in raw.items():
            digest=assigned.get(cid)
            if cid in assigned:
                state='library' if checks[digest]=='ok' else 'broken'
                if state=='broken':
                    problems.append({'id':cid,'name':c['name'],'source':c['source'],'digest':digest,'problem':checks[digest]})
            elif ID.fullmatch(cid) and picons.path(cid,'manual').is_file(): state='manual'
            elif ID.fullmatch(cid) and picons.path(cid,'auto').is_file(): state='provider'
            else: state='missing'
            counts[state]+=1
            sources[c['source']][state]+=1
            channel_state[cid]=state
        group_counts=Counter({k:0 for k in GROUP_STATES})
        group_problems=[]
        for group in logical:
            members=[m['id'] for m in group['members'] if m['id'] in raw]
            if not members: continue
            owned=[assigned[cid] for cid in members if cid in assigned]
            if not owned: state='unassigned'
            elif len(set(owned))>1: state='conflict'
            elif any(channel_state[cid]=='broken' for cid in members): state='broken'
            elif len(owned)!=len(members): state='partial'
            else: state='complete'
            group_counts[state]+=1
            if state in ('conflict','broken','partial'):
                group_problems.append({'id':group['id'],'name':group['name'],'state':state,
                                       'assigned_members':len(owned),'members':len(members)})
        total=len(raw)
        complete=counts['library']
        return {'total':total,'channels':dict(counts),
                'coverage_percent':round(100*complete/total,1) if total else 0,
                'group_total':sum(group_counts.values()),'groups':dict(group_counts),
                'sources':[{'source':name,'total':sum(c.values()),**{k:c[k] for k in STATES}}
                           for name,c in sorted(sources.items())],
                'problems':problems[:MAX_DETAILS],'problem_count':len(problems),
                'group_problems':group_problems[:MAX_DETAILS],'group_problem_count':len(group_problems),
                'orphan_bindings':sum(cid not in all_raw for cid in assigned),
                'disabled_bindings':sum(cid in all_raw and cid not in raw for cid in assigned),
                'checked_digests':len(checks),'checked_at':datetime.now(timezone.utc).isoformat()}


def restore(picons,library,groups,allowed):
    """Recreate missing/damaged assigned files from their exact digest only.

    Do not change any binding, invent a match, download or delete provider
    data. Each digest is restored at most once.
    """
    result={'restored':0,'restored_channels':0,'unavailable':0,'errors':0}
    with picons.local_lock:
        raw,_,assigned,_=snapshot(picons,groups,allowed)
        affected=Counter(assigned[cid] for cid in raw if cid in assigned)
        for digest,count in affected.items():
            if health(picons,digest)=='ok': continue
            path=bound_path(picons.root,digest)
            if path is None or path.parent.is_symlink():
                result['errors']+=1
                continue
            try:
                data=library.image(digest)
                if hashlib.sha256(data).hexdigest()!=digest or inspect_png(data)['status']!='transparent':
                    raise ValueError('Original does not match')
            except (KeyError,ValueError,OSError,UnidentifiedImageError,Image.DecompressionBombError):
                result['unavailable']+=1
                continue
            try:
                picons.atomic_write(path,data)
                result['restored']+=1
                result['restored_channels']+=count
            except OSError:
                result['errors']+=1
    return result
