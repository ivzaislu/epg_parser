"""Persistent protection for groups with contradictory source schedules.

A hold preserves identity, aliases and priorities, but prevents cross-ID
routing and collection delegation. Never force a source request or clear
source recovery. Release only after a strict audit using new scoped data.
"""
from datetime import datetime,timedelta,timezone

VERIFY_HOURS=168


def holds(db):
    return {gid:{'held_at':stamp,'reason':reason}
            for gid,stamp,reason in db.execute('SELECT group_id,held_at,reason FROM logical_group_holds')}


def latest_updates(store,source):
    """Last genuine successful save per raw ID and scope; no freshness synthesis."""
    with store.db() as db:
        return {(cid,scope):stamp for cid,scope,stamp in db.execute('''
            SELECT u.channel,u.cache_scope,MAX(u.updated_at)
            FROM schedule_updates u JOIN channels c ON c.id=u.channel
            WHERE c.source=? AND u.cache_scope IS NOT NULL
            AND EXISTS (SELECT 1 FROM programmes p WHERE p.channel=u.channel AND p.day=u.day)
            GROUP BY u.channel,u.cache_scope''',(source,))}


def verification_due(updates,cid,scope,now):
    stamp=updates.get((cid,scope))
    if not stamp: return True
    try:
        dt=datetime.fromisoformat(stamp)
        return not now-timedelta(hours=VERIFY_HOURS)<dt<=now
    except (ValueError,TypeError):
        return True


def all_new_evidence(row,held_at,now):
    """Every compared day on both sides must have been saved after the hold."""
    try:
        cutoff=datetime.fromisoformat(held_at)
        if not row['pairs']: return False
        for p in row['pairs']:
            if p['status']!='verified' or not p['days']: return False
            for cid in (p['primary'],p['reserve']):
                stamps=p.get('evidence',{}).get(cid,{})
                for day in p['days']:
                    if not cutoff<datetime.fromisoformat(stamps[day])<=now: return False
        return True
    except (KeyError,ValueError,TypeError):
        return False


def apply_audit(db,rows,current,now):
    """Called in the same write transaction as the completed audit report."""
    previous=holds(db)
    suspended=[]; resumed=[]
    for row in rows:
        gid=row['id']
        live=current.get(gid)
        if not live or live['revision']!=row['revision'] or live['members']!=row['members']:
            continue
        if row['status'] in ('conflict','scope'):
            if gid not in previous:
                db.execute('INSERT INTO logical_group_holds VALUES (?,?,?)',
                           (gid,now.isoformat(),row['status']))
                suspended.append(gid)
        elif row['status']=='verified' and gid in previous and all_new_evidence(row,previous[gid]['held_at'],now):
            db.execute('DELETE FROM logical_group_holds WHERE group_id=?',(gid,))
            resumed.append(gid)
    return {'suspended':suspended,'resumed':resumed}
