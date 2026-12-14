"""Audit existing confirmed groups against fresh, scoped raw schedules.

This is evidence for review, not a routing or collection decision. No provider
requests, synthetic updates, merges, splits or changes to programme rows.
"""
import json
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from core.channel_duplicates import compare, read_events
from core.schedule_evidence import analyse, safe_for_auto
from core.progress import collection_scope, effective_scope
from core.group_guard import holds, apply_audit
from core.channel_time_versions import shift

INTERVAL_HOURS=6
MAX_PAIRS=1000
OUTDATED_HOURS=24
RANK={'conflict':0,'review':1,'scope':2,'insufficient':3,'disabled':4,
      'unchecked':5,'verified':6}


def assignments(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='channel_regions'").fetchone():
        return {}
    return {cid:json.loads(raw) for cid,raw in db.execute('SELECT channel,payload FROM channel_regions')}


def member_config(member,config,regions):
    source=member['source']
    cfg=config.get('sources',{}).get(source,{})
    a=regions.get(member['id'].split('.',1)[1],{}) if source=='yandex' else {}
    cfg=effective_scope(cfg,a)
    return {'id':member['id'],'source':source,'enabled':bool(cfg.get('enabled')),
            'excluded':bool(a.get('excluded')),'missing':bool(member.get('missing')),
            'timezone':cfg.get('timezone'),'scope':collection_scope(cfg) if cfg.get('timezone') else None,
            'interval_hours':int(cfg.get('interval_hours',48)),'declared_shift_hours':list(shift(member.get('name','')))}


def fresh_days(db,member,now,start,end):
    if not member['scope']: return {}
    cutoff=now-timedelta(hours=member['interval_hours'])
    first=(start.date()-timedelta(days=1)).isoformat()
    last=(end.date()+timedelta(days=1)).isoformat()
    result={}
    for day,stamp in db.execute('''SELECT u.day,u.updated_at FROM schedule_updates u
        WHERE u.channel=? AND u.cache_scope=? AND u.day BETWEEN ? AND ?
        AND EXISTS (SELECT 1 FROM programmes p WHERE p.channel=u.channel AND p.day=u.day)''',
        (member['id'],member['scope'],first,last)):
        try:
            if cutoff<=datetime.fromisoformat(stamp)<=now:
                date.fromisoformat(day)
                result[day]=stamp
        except (ValueError,TypeError):
            continue
    return result


def contiguous(days):
    runs=[]
    for day in sorted(days):
        if not runs or date.fromisoformat(day)!=date.fromisoformat(runs[-1][-1])+timedelta(days=1):
            runs.append([])
        runs[-1].append(day)
    return max(runs,key=lambda r:(len(r),r[-1]),default=[])


def assess(db,left,right,now,start,end,cache):
    result={'primary':left['id'],'reserve':right['id'],'status':'insufficient',
            'reason':'no_common_fresh_days','days':[],'schedule':None}
    def finish(status,reason):
        return {**result,'status':status,'reason':reason}
    if left['missing'] or right['missing']: return finish('insufficient','missing_member')
    if left.get('declared_shift_hours',[])!=right.get('declared_shift_hours',[]) or len(left.get('declared_shift_hours',[]))>1:
        return finish('scope','incompatible_broadcast_version')
    if not left['enabled'] or not right['enabled'] or left['excluded'] or right['excluded']:
        return finish('disabled','source_disabled_or_excluded')
    if (not left['timezone'] or left['timezone']!=right['timezone'] or
        (left['source']==right['source'] and left['scope']!=right['scope'])):
        return finish('scope','incompatible_scope')
    for member in (left,right):
        cid=member['id']
        if cid not in cache: cache[cid]=fresh_days(db,member,now,start,end)
    days=contiguous(set(cache[left['id']])&set(cache[right['id']]))
    if not days: return result
    result['days']=days
    result['evidence']={m['id']:{d:cache[m['id']][d] for d in days} for m in (left,right)}
    def events(member):
        return read_events(db,member['id'],start,end,details=True,days=days)
    a,b=events(left),events(right)
    s=analyse(a,b,compare([r[:3] for r in a],[r[:3] for r in b]),window_end=end.timestamp())
    result['schedule']=s
    if s['percent'] is None: return finish('insufficient','not_enough_events')
    if safe_for_auto(s): return finish('verified','strict_match')
    if s['shift']: return finish('conflict','time_shift')
    if (s['percent']<60 and s['overlap_hours']>=24 and
        min(s['left_count'],s['right_count'])>=20):
        return finish('conflict','different_content')
    # A shorter common period, metadata discrepancy, partial programme day,
    # or other weak evidence is reviewable but not proof of a different feed.
    if s['conflicts']: return finish('review','metadata_conflict')
    if s['unmatched_left'] or s['unmatched_right']: return finish('review','unmatched_events')
    return finish('review','weak_evidence')


def groups_now(channel_groups,config,db):
    regions=assignments(db)
    return [(g,[member_config(m,config,regions) for m in g['members']])
            for g in channel_groups._list(db) if len(g['members'])>1]


def snapshot(channel_groups,config,db,now,cancelled):
    start=(now-timedelta(days=2)).replace(hour=0,minute=0,second=0,microsecond=0)
    end=(now+timedelta(days=2)).replace(hour=0,minute=0,second=0,microsecond=0)
    groups=[]; remaining=MAX_PAIRS; truncated=False; cache={}
    for g,members in groups_now(channel_groups,config,db):
        if cancelled(): return None
        row={'id':g['id'],'name':g['name'],'revision':g['revision'],'members':members,
             'primary':g['primary'],'pairs':[],'status':'unchecked'}
        if len(members)-1>remaining:
            truncated=True
        else:
            remaining-=len(members)-1
            for other in members[1:]:
                if cancelled(): return None
                row['pairs'].append(assess(db,members[0],other,now,start,end,cache))
            row['status']=min((p['status'] for p in row['pairs']),key=RANK.get)
        groups.append(row)
    return {'groups':groups,'truncated':truncated,'window_start':start.isoformat(),
            'window_end':end.isoformat()}


def saved_report(db):
    row=db.execute('SELECT checked_at,payload FROM logical_group_audit WHERE id=1').fetchone()
    return {'checked_at':row[0],**json.loads(row[1])} if row else None


def counts(groups):
    c=Counter(g['status'] for g in groups)
    return {k:c[k] for k in RANK}


def report(channel_groups,config,now=None):
    """Show only still-relevant group revisions and configuration scopes."""
    now=(now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    with channel_groups.store.db() as db:
        db.execute('BEGIN')
        old=saved_report(db)
        previous={g['id']:g for g in old['groups']} if old else {}
        held=holds(db)
        rows=[]
        for g,members in groups_now(channel_groups,config,db):
            row=previous.get(g['id'])
            if row and row['revision']==g['revision'] and row['members']==members:
                rows.append({**row,'name':g['name']})
            else:
                rows.append({'id':g['id'],'name':g['name'],'revision':g['revision'],
                             'members':members,'primary':g['primary'],'pairs':[],'status':'unchecked'})
        for row in rows: row['hold']=held.get(row['id'])
    checked=old['checked_at'] if old else None
    outdated=not checked or now-datetime.fromisoformat(checked)>=timedelta(hours=OUTDATED_HOURS)
    rows.sort(key=lambda g:(RANK[g['status']],g['name'].casefold(),g['id']))
    return {'checked_at':checked,'outdated':outdated,'truncated':bool(old and old['truncated']),
            'window_start':old['window_start'] if old else None,'window_end':old['window_end'] if old else None,
            'groups':rows,'counts':counts(rows),'held_count':sum(bool(row['hold']) for row in rows)}


def run(channel_groups,config,now=None,*,force=False,cancelled=lambda:False):
    """Persist one complete observation; do not hold a write lock during scan."""
    now=(now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    if cancelled(): return {'status':'cancelled'}
    with channel_groups.store.db() as db:
        db.execute('BEGIN')
        old=saved_report(db)
        if not force and old and now<datetime.fromisoformat(old['checked_at'])+timedelta(hours=INTERVAL_HOURS):
            return {'status':'cooldown'}
        if not groups_now(channel_groups,config,db) and not old and not force: return {'status':'empty'}
        data=snapshot(channel_groups,config,db,now,cancelled)
    if data is None or cancelled(): return {'status':'cancelled'}
    with channel_groups.store.db() as db:
        db.execute('BEGIN IMMEDIATE')
        if cancelled(): return {'status':'cancelled'}
        old=saved_report(db)
        if old and datetime.fromisoformat(old['checked_at'])>now:
            return {'status':'superseded'}
        current={g['id']:{'revision':g['revision'],'members':members} for g,members in groups_now(channel_groups,config,db)}
        changes=apply_audit(db,data['groups'],current,now)
        cumulative=dict((old or {}).get('cumulative') or {'since':now.isoformat(),'runs':0,'suspended':0,'resumed':0})
        cumulative['runs']+=1
        for key in ('suspended','resumed'):
            cumulative[key]+=len(changes[key])
        data['cumulative']=cumulative
        db.execute('INSERT INTO logical_group_audit VALUES (1,?,?) ON CONFLICT(id) DO UPDATE SET checked_at=excluded.checked_at,payload=excluded.payload',
                   (now.isoformat(),json.dumps(data,ensure_ascii=False)))
    return {'status':'completed','counts':counts(data['groups']),'truncated':data['truncated'],**changes}
