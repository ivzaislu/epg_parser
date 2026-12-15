"""Bounded local history of group quality decisions, separate from merge logs.

Counts describe committed checks/actions, not independent samples or savings.
Retain change events separately from routine checks; cumulative counts survive
retention and group deletion. Call writers in the caller's write transaction.
"""
import json
from datetime import datetime,timezone

CHECK_LIMIT=10000
CHANGE_LIMIT=2000
PAGE_LIMIT=100


def record(db,group,after_order,status,reason,now,*,observation=None,previous=None):
    before=[m['id'] for m in group['members']]
    changed=before!=after_order
    primary_changed=before[0]!=after_order[0]
    kind='change' if changed else 'check'
    o=observation or {}
    pending=(previous or {}).get('pending') or {}
    # Do not keep full programme rows or redundant scope signatures.
    payload={'name':group['name'],'revision':group['revision'],
             'before':before,'after':after_order,'recommended':o.get('recommended'),
             'margin':o.get('margin'),'days':o.get('days',[]),'scores':o.get('scores',[]),
             'oldest_save':o.get('oldest'),'newest_save':o.get('newest'),
             'previous_confirmation':pending.get('at'),
             'primary_changed':primary_changed}
    stamp=now.astimezone(timezone.utc).isoformat()
    db.execute('INSERT INTO logical_quality_history(group_id,checked_at,kind,status,reason,payload) VALUES (?,?,?,?,?,?)',
               (group['id'],stamp,kind,status,reason,json.dumps(payload,ensure_ascii=False)))
    db.execute('''INSERT INTO logical_quality_totals(status,count,first_at,last_at) VALUES (?,1,?,?)
        ON CONFLICT(status) DO UPDATE SET count=count+1,first_at=MIN(first_at,excluded.first_at),
        last_at=MAX(last_at,excluded.last_at)''',(status,stamp,stamp))


def trim(db):
    for kind,limit in [('check',CHECK_LIMIT),('change',CHANGE_LIMIT)]:
        row=db.execute('SELECT id FROM logical_quality_history WHERE kind=? ORDER BY id DESC LIMIT 1 OFFSET ?',
                       (kind,limit-1)).fetchone()
        if row:
            db.execute('DELETE FROM logical_quality_history WHERE kind=? AND id<?',(kind,row[0]))


def totals(db):
    rows=db.execute('SELECT status,count,first_at,last_at FROM logical_quality_totals').fetchall()
    counts={status:n for status,n,_,_ in rows}
    return {'since':min((r[2] for r in rows),default=None),
            'last_at':max((r[3] for r in rows),default=None),
            'checks':sum(n for status,n in counts.items() if not status.startswith('manual_')),
            'automatic_switches':counts.get('promoted',0),
            'manual_switches':counts.get('manual_switch',0),
            'manual_reorders':counts.get('manual_order',0),
            'statuses':counts,
            'retained':{kind:n for kind,n in db.execute('SELECT kind,COUNT(*) FROM logical_quality_history GROUP BY kind')}}


def report(groups,group_id=None,*,changes_only=False,before=None,limit=50):
    if (group_id is not None and (not isinstance(group_id,str) or not 1<=len(group_id)<=512)
            or type(limit) is not int or not 1<=limit<=PAGE_LIMIT
            or before is not None and (type(before) is not int or before<1)):
        raise ValueError('Некорректный фильтр истории качества')
    conditions=[];params=[]
    if group_id is not None:
        conditions.append('group_id=?');params.append(group_id)
    if changes_only: conditions.append("kind='change'")
    if before is not None:
        conditions.append('id<?');params.append(before)
    where=' WHERE '+' AND '.join(conditions) if conditions else ''
    with groups.store.db() as db:
        db.execute('BEGIN')
        rows=db.execute('SELECT id,group_id,checked_at,kind,status,reason,payload FROM logical_quality_history'+
                        where+' ORDER BY id DESC LIMIT ?',(*params,limit+1)).fetchall()
        items=[{'id':i,'group_id':gid,'checked_at':stamp,'kind':kind,'status':status,'reason':reason,
                **json.loads(payload)} for i,gid,stamp,kind,status,reason,payload in rows[:limit]]
        return {'items':items,'next_before':items[-1]['id'] if len(rows)>limit else None,
                'totals':totals(db),'retention':{'checks':CHECK_LIMIT,'changes':CHANGE_LIMIT}}
