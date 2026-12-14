"""Explicit ready-made logo bindings, independent of schedule providers."""
import hashlib
import re
import logging
import sqlite3
from pathlib import Path

log=logging.getLogger(__name__)
DIGEST=re.compile(r'[0-9a-f]{64}')


def init_bindings(db):
    db.execute("""CREATE TABLE IF NOT EXISTS picon_bindings(
        channel TEXT PRIMARY KEY,digest TEXT NOT NULL)""")


def bound_path(root,digest):
    if not isinstance(digest,str) or not DIGEST.fullmatch(digest): return None
    return Path(root)/'library'/(digest+'.png')


def bindings(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='picon_bindings'").fetchone(): return {}
    return dict(db.execute('SELECT channel,digest FROM picon_bindings'))


def group_state(group,current):
    return {m['id']:current.get(m['id']) for m in group['members']}


class AssignmentConflict(RuntimeError):
    pass


def change(picons,library,groups,gid,data,*,protect_manual=False):
    from core.group_guard import holds
    from core.channel_time_versions import compatible
    if not isinstance(data,dict) or set(data)!={'digest','revision','expected'}:
        raise ValueError('Invalid assignment')
    digest=data['digest']
    if digest is not None and (not isinstance(digest,str) or not DIGEST.fullmatch(digest)):
        raise ValueError('Invalid digest')
    if type(data['revision']) is not int or data['revision']<0 or not isinstance(data['expected'],dict):
        raise ValueError('Invalid revision or member snapshot')
    # Read and verify the replacement before changing anything.
    raw=None
    if digest is not None:
        _,images,_=library.index()
        if digest not in images: raise KeyError(digest)
        if images[digest]['status']!='transparent':
            raise ValueError('Выберите непустой PNG с прозрачностью')
        raw=library.image(digest)
        if hashlib.sha256(raw).hexdigest()!=digest: raise ValueError('Invalid image digest')
    with picons.local_lock:
        with groups.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            group=next((g for g in groups._list(db) if g['id']==gid),None)
            if group is None: raise KeyError(gid)
            current=group_state(group,bindings(db))
            if group['revision']!=data['revision'] or current!=data['expected']:
                raise AssignmentConflict('Группа или назначение изменились; обновите список')
            if digest is not None:
                if gid in holds(db) or not group['members'] or any(m.get('missing') for m in group['members']) or not compatible(group['members']):
                    raise AssignmentConflict('Группа защищена или содержит несовместимые каналы')
                for cid in current:
                    picons.path(cid,'auto')
                    if protect_manual and picons.path(cid,'manual').exists():
                        raise AssignmentConflict('Существует ручной пикон')
                path=bound_path(picons.root,digest)
                if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest()!=digest:
                    picons.atomic_write(path,raw)
                # The verified original is stored before bindings are visible.
                db.executemany('INSERT OR REPLACE INTO picon_bindings VALUES (?,?)',
                               [(cid,digest) for cid in current])
            else:
                db.executemany('DELETE FROM picon_bindings WHERE channel=?',[(cid,) for cid in current])
                db.executemany('DELETE FROM picon_attempts WHERE channel=?',[(cid,) for cid in current])
        removed=0; warnings=[]
        # Only after commit; previously uploaded manual files are retained.
        if digest is not None:
            for cid in current:
                try:
                    for path in (picons.path(cid,'auto'),picons.original_path(cid,'auto'),picons.layer_path(cid,'auto')):
                        if path.is_file():
                            path.unlink()
                            removed+=1
                    with picons.store.db() as db:
                        db.execute("DELETE FROM picon_processing WHERE channel=? AND kind='auto'",(cid,))
                        db.execute('DELETE FROM picon_attempts WHERE channel=?',(cid,))
                except (OSError,ValueError,sqlite3.DatabaseError) as exc:
                    log.warning('Provider cleanup %s: %s',cid,exc)
                    warnings.append(cid)
        return {'id':gid,'digest':digest,'members':len(current),'removed_files':removed,'cleanup_warnings':warnings}


def batch_change(picons,library,groups,data):
    """Apply explicitly selected, freshly revalidated exact suggestions.

    Each group has its own committed transaction. A stale/failed group
    cannot delete its provider copies. Return per-group outcomes; never
    silently replace an existing binding or manually uploaded image.
    """
    from core.picon_matching import match_rows,MAX_BATCH
    if not isinstance(data,dict) or set(data)!={'items'} or not isinstance(data['items'],list) or not 1<=len(data['items'])<=MAX_BATCH:
        raise ValueError('Select 1–250 exact suggestions')
    items=data['items']; seen=set()
    for item in items:
        if (not isinstance(item,dict) or set(item)!={'id','digest','revision','expected'}
                or not isinstance(item['id'],str) or not 1<=len(item['id'])<=160
                or item['id'] in seen or not isinstance(item['digest'],str)
                or not DIGEST.fullmatch(item['digest'])
                or type(item['revision']) is not int or item['revision']<0
                or not isinstance(item['expected'],dict) or not item['expected']
                or any(not isinstance(k,str) or v is not None for k,v in item['expected'].items())):
            raise ValueError('Invalid bulk selection')
        seen.add(item['id'])
    _,_,rows=match_rows(library,groups,status='suggested',picons=picons)
    eligible={r['id']:r['bulk_candidate'] for r in rows if r['bulk_candidate']}
    results=[]
    for item in items:
        gid=item['id']
        if eligible.get(gid)!=item:
            results.append({'id':gid,'status':'skipped','message':'Предложение изменилось или требует ручной проверки'})
            continue
        try:
            result=change(picons,library,groups,gid,{k:v for k,v in item.items() if k!='id'},protect_manual=True)
        except (AssignmentConflict,KeyError,ValueError) as exc:
            results.append({'id':gid,'status':'skipped','message':str(exc)})
        except (OSError,sqlite3.DatabaseError) as exc:
            log.warning('Bulk picon assignment %s: %s',gid,exc)
            results.append({'id':gid,'status':'error','message':'Ошибка сохранения'})
        else:
            results.append({**result,'status':'assigned'})
    return {'assigned':sum(r['status']=='assigned' for r in results),
            'skipped':sum(r['status']=='skipped' for r in results),
            'errors':sum(r['status']=='error' for r in results),
            'removed_files':sum(r.get('removed_files',0) for r in results),
            'cleanup_warnings':sum(len(r.get('cleanup_warnings',[])) for r in results),
            'items':results}
