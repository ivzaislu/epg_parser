"""Reviewed learning from playlist-local manual decisions.

Output identifiers are derived from valid bindings, not persisted as a second
identity. Learning is additive, opt-in and checked against the global library.
"""
import hashlib
from collections import defaultdict, Counter
from core.channel_groups import clean, key, Conflict
from core.channel_duplicates import normalized
from core.iptv_matches import labels
from core.alias_transfer import plan as alias_plan, dump


def learning_plan(matches,db,pid,reserved_sources):
    data,index,saved=matches._context(db,pid)
    cache={}; rows=[]; decisions=[]; observed=defaultdict(set); proposed={}
    # A name or ID used on an unconfirmed row is not evidence that it is
    # globally unique. Do not silently learn across conflicting entries.
    for entry in data['entries']:
        i=entry['index']; binding=saved.get(i)
        q=matches._row(index,entry,binding,cache)
        gid=q['selected'] if q['status']=='bound' else None
        values=[('name',v) for v in labels(entry)]+[('tvg_id',entry['tvg_id'])]
        for kind,value in values:
            if value:
                norm=normalized(value) if kind=='name' else key(value)
                observed[(kind,norm)].add(gid)
        rows.append((entry,binding,q,gid,values))
    for entry,binding,q,gid,values in rows:
        if not gid or binding['mode']!='manual': continue
        g=index.groups[gid]
        for kind,value in values:
            if not value: continue
            try: value=clean(value,160)
            except ValueError: continue
            n=normalized(value) if kind=='name' else key(value)
            identity=(gid,kind,n)
            if identity in proposed: continue
            proposed[identity]=dict(group_id=gid,members=matches._members(index,gid),kind=kind,
                status='accepted',value=value,provenance=[],raw_id='',rejected_at=None)
            known=([g['name'],*g['aliases'],*(m['name'] for m in g['members'] if not m.get('missing'))]
                   if kind=='name' else [gid,*g['tvg_ids'],*(m['id'] for m in g['members'])])
            norm_fn=normalized if kind=='name' else key
            if any(norm_fn(v)==n for v in known): code='known'
            elif observed[(kind,n)]!={gid}: code='playlist_conflict'
            elif any(k==kind and norm_fn(v)==n for k,v in index.denied[gid]): code='rejected'
            else: code=None
            decisions.append(dict(group_id=gid,kind=kind,value=value,revision=g['revision'],
                                  result=code,entry=entry['index']))
    candidates=[r for r,d in zip(proposed.values(),decisions) if d['result'] is None]
    checked=alias_plan(matches.groups,db,candidates,reserved_sources)
    iterator=iter(checked['rows'])
    for d in decisions:
        if d['result'] is None: d['result']=next(iterator)['result']
    # Include the binding revisions and playlist identity in the token.
    # An edited or newly stale binding cannot authorize an old plan.
    assignments=[dict(index=e['index'],output_id=gid,status=q['status'],
                      expected=b['updated_at'] if b else None)
                 for e,b,q,gid,_ in rows]
    counts=dict(Counter(d['result'] for d in decisions))
    token=hashlib.sha256(dump([pid,data['token'],assignments,decisions]).encode()).hexdigest()
    return dict(token=token,rows=decisions,counts=counts,applicable=counts.get('new',0),
                assigned=sum(a['output_id'] is not None for a in assignments))


def learn(matches,pid,reserved_sources=(),*,token=None):
    with matches.store.db() as db:
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('BEGIN' if token is None else 'BEGIN IMMEDIATE')
        result=learning_plan(matches,db,pid,reserved_sources)
        if token is None: return result
        if result['token']!=token: raise Conflict('Сопоставления или библиотека изменились. Повторите проверку.')
        groups={g['id']:g for g in matches.groups._list(db)}
        changed=set()
        for d in result['rows']:
            if d['result']!='new': continue
            gid=d['group_id'];g=groups[gid];kind=d['kind'];value=d['value']
            if gid not in changed:
                if g['revision']==0:
                    db.execute('INSERT INTO logical_channels VALUES (?,?,?,?)',(gid,g['custom_name'],g['primary'],1))
                    db.execute('INSERT INTO logical_members(raw_id,logical_id) VALUES (?,?)',(g['primary'],gid))
                else: db.execute('UPDATE logical_channels SET revision=revision+1 WHERE id=?',(gid,))
                changed.add(gid)
            provenance=matches.groups.alias_provenance('iptv',gid)
            matches.groups._write_aliases(db,gid,[value] if kind=='name' else [],
                [value] if kind=='tvg_id' else [],metadata={kind:{key(value):[provenance]}})
        return {**result,'applied':result['applicable'],'changed_channels':len(changed)}
