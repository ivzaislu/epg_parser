"""Conservative periodic quality promotion for confirmed groups.

Only untouched automatic merges or explicitly enabled groups are eligible.
An observation uses genuine raw saves, never routed output or extra requests.
"""
import json
from datetime import datetime,timedelta,timezone
from zoneinfo import ZoneInfo
from core.group_audit import assignments,member_config,assess
from core.group_guard import holds
from core.group_routing import routing_enabled
from core.schedule_quality import compare_quality
from core.quality_history import record as record_history,trim as trim_history

INTERVAL=timedelta(hours=6)
INDEPENDENCE=timedelta(hours=24)
MAX_AGE=timedelta(days=21)
COOLDOWN=timedelta(days=14)
MIN_MARGIN=5.0
MAX_GROUPS=100


def order_of(group):
    return [m['id'] for m in group['members']]


def policy(db,group):
    order=order_of(group)
    if len(order)<2: return False,{}
    row=db.execute('SELECT enabled,member_order,revision,payload FROM logical_quality_policy WHERE group_id=?',(group['id'],)).fetchone()
    if row:
        if json.loads(row[1])!=order or not row[0]: return False,{}
        state=json.loads(row[3])
        if row[2]!=group['revision']:
            # Alias/metadata edits invalidate evidence, not an explicit
            # policy for the same order. Keep the switching cooldown.
            state={k:v for k,v in state.items() if k=='last_switch'}
        return True,state
    log=db.execute('SELECT revision,mode,undone_at FROM logical_merge_log WHERE group_id=? ORDER BY id DESC LIMIT 1',(group['id'],)).fetchone()
    return bool(log and log[0]==group['revision'] and log[1]=='auto' and not log[2]),{}


def view(db,group):
    enabled,state=policy(db,group)
    return {'auto_quality':enabled,'quality_review':state if enabled else {}}


def save(db,group,state):
    db.execute('''INSERT INTO logical_quality_policy(group_id,enabled,member_order,revision,payload)
        VALUES (?,1,?,?,?) ON CONFLICT(group_id) DO UPDATE SET enabled=1,
        member_order=excluded.member_order,revision=excluded.revision,payload=excluded.payload''',
        (group['id'],json.dumps(order_of(group)),group['revision'],json.dumps(state,ensure_ascii=False)))


def observe(db,group,config,regions,now):
    members=[member_config(m,config,regions) for m in group['members']]
    if any(m['missing'] or not m['enabled'] or m['excluded'] or not m['scope'] for m in members):
        return {'status':'ineligible','reason':'missing_disabled_excluded'}
    if any(m.get('time_offset_minutes') for m in group['members']):
        return {'status':'ineligible','reason':'time_correction'}
    # Match the routing and audit scope rules, including two regional versions
    # of the same provider.
    for a in members:
        for b in members:
            if (a['timezone']!=b['timezone'] or a['declared_shift_hours']!=b['declared_shift_hours']
                    or len(a['declared_shift_hours'])>1
                    or (a['source']==b['source'] and a['scope']!=b['scope'])):
                return {'status':'ineligible','reason':'incompatible_scope'}
    q=compare_quality(db,group['members'],config,now,assignments=regions)
    today=now.astimezone(ZoneInfo(members[0]['timezone'])).date().isoformat()
    if not q['scores'] or len(q['days'])<2 or today not in q['days']:
        return {'status':'insufficient','reason':'no_common_current_days','days':q['days'],'scores':q['scores']}
    scores={r['id']:r for r in q['scores']}
    old=scores[group['primary']]
    best=scores[q['recommended']]
    margin=round(best['score']-old['score'],2)
    result={'status':'comparable','recommended':best['id'],'margin':margin,'days':q['days'],'scores':q['scores']}
    if best['id']==old['id'] or margin<MIN_MARGIN or best['coverage_percent']<old['coverage_percent']:
        reason=('current_preferred' if best['id']==old['id'] else
                'margin_too_small' if margin<MIN_MARGIN else 'coverage_regression')
        return {**result,'reason':reason}
    # Quality is not identity evidence. Recheck all current primary/reserve
    # links on the raw schedules and require the scored days to be verified.
    start=now.replace(hour=0,minute=0,second=0,microsecond=0)-timedelta(days=3)
    end=start+timedelta(days=7)
    cache={}
    # Verify both the existing and proposed main links. For a larger group,
    # do not assume that two reserves independently similar to the old
    # primary are sufficiently similar to each other.
    proposed=next(m for m in members if m['id']==best['id'])
    pairs=[(members[0],m) for m in members[1:]]
    pairs.extend((proposed,m) for m in members[1:] if m['id']!=proposed['id'])
    for left,right in pairs:
        a=assess(db,left,right,now,start,end,cache)
        if a['status']!='verified' or not set(q['days'])<=set(a['days']):
            return {**result,'status':'identity_unverified','reason':a.get('reason') if a['status']!='verified' else 'scored_days_unverified'}
    stamps=[]
    for m in members:
        for day in q['days']:
            row=db.execute('SELECT updated_at FROM schedule_updates WHERE channel=? AND day=? AND cache_scope=?',
                           (m['id'],day,m['scope'])).fetchone()
            if not row: return {'status':'insufficient','reason':'missing_save_stamp'}
            try:
                dt=datetime.fromisoformat(row[0]).astimezone(timezone.utc)
                if not now-timedelta(hours=m['interval_hours'])<=dt<=now:
                    return {'status':'insufficient','reason':'stale_save_stamp'}
            except (TypeError,ValueError): return {'status':'insufficient','reason':'invalid_save_stamp'}
            stamps.append(dt)
    signature=json.dumps(members,sort_keys=True,ensure_ascii=False)
    return {**result,'status':'better','signature':signature,
            'oldest':min(stamps).isoformat(),'newest':max(stamps).isoformat()}


def advance(state,observation,now):
    """Two independent observations, at least a day apart, within 21 days."""
    previous=state.get('pending')
    last=state.get('last_switch')
    result={k:v for k,v in observation.items() if k not in ('signature','oldest','newest')}
    result['checked_at']=now.isoformat()
    if last: result['last_switch']=last
    if observation['status']=='insufficient':
        if previous and now-datetime.fromisoformat(previous['at'])<=MAX_AGE:
            result['pending']=previous
        return result,False
    if observation['status']!='better':
        return result,False
    if last and now-datetime.fromisoformat(last)<COOLDOWN:
        result['status']='cooldown'
        return result,False
    pending={k:observation[k] for k in ('recommended','signature','newest')}
    pending['at']=now.isoformat()
    if (previous and previous['recommended']==pending['recommended']
            and previous['signature']==pending['signature']
            and now-datetime.fromisoformat(previous['at'])<=MAX_AGE):
        if (now-datetime.fromisoformat(previous['at'])>=INDEPENDENCE
                and datetime.fromisoformat(observation['oldest'])>max(datetime.fromisoformat(previous['newest']),datetime.fromisoformat(previous['at']))):
            result['status']='promoted'
            result['last_switch']=now.isoformat()
            return result,True
        pending=previous
    result['status']='awaiting_independent'
    result['pending']=pending
    return result,False


def run(groups,config,now=None,*,cancelled=lambda:False):
    now=(now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    if not routing_enabled(config): return {'status':'disabled','promoted':[]}
    if cancelled(): return {'status':'cancelled','promoted':[]}
    # Bounded local-only scan under the write transaction: manual edits,
    # membership changes and raw updates cannot race a promotion.
    with groups.store.db() as db:
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('BEGIN IMMEDIATE')
        last=db.execute('SELECT checked_at,cursor FROM logical_quality_run WHERE id=1').fetchone()
        if last and now<datetime.fromisoformat(last[0])+INTERVAL:
            return {'status':'cooldown','promoted':[]}
        candidates=[]
        for g in groups._list(db):
            enabled,state=policy(db,g)
            if enabled: candidates.append((g,state))
        if not candidates: return {'status':'empty','promoted':[]}
        candidates.sort(key=lambda x:x[0]['id'])
        cursor=last[1] if last else ''
        candidates=[x for x in candidates if x[0]['id']>cursor]+[x for x in candidates if x[0]['id']<=cursor]
        held=holds(db); regions=assignments(db); promoted=[]
        for g,state in candidates[:MAX_GROUPS]:
            if cancelled():
                db.rollback()
                return {'status':'cancelled','promoted':[]}
            observation={'status':'held','reason':held[g['id']]['reason']} if g['id'] in held else observe(db,g,config,regions,now)
            previous=state
            state,change=advance(state,observation,now)
            after=order_of(g)
            if change:
                after=[observation['recommended'],*[x for x in after if x!=observation['recommended']]]
            reason=({'promoted':'independent_quality_advantage','cooldown':'switch_cooldown',
                     'awaiting_independent':'need_new_independent_saves'}.get(state['status'])
                    or observation.get('reason') or state['status'])
            record_history(db,g,after,state['status'],reason,now,observation=observation,previous=previous)
            if change:
                rid=observation['recommended']
                order=[rid,*[x for x in order_of(g) if x!=rid]]
                # Preserve the logical display name even for an old group
                # whose user cleared custom_name.
                custom=g['custom_name']
                if not custom and next(m['name'] for m in g['members'] if m['id']==rid)!=g['name']:
                    custom=g['name']
                db.execute('UPDATE logical_channels SET primary_member=?,custom_name=?,revision=revision+1 WHERE id=? AND revision=?',
                           (rid,custom,g['id'],g['revision']))
                groups._set_priority(db,g['id'],order)
                g={**g,'primary':rid,'revision':g['revision']+1,
                   'members':sorted(g['members'],key=lambda m:order.index(m['id']))}
                promoted.append(g['id'])
            save(db,g,state)
        if cancelled():
            db.rollback()
            return {'status':'cancelled','promoted':[]}
        trim_history(db)
        cursor=candidates[min(MAX_GROUPS,len(candidates))-1][0]['id']
        db.execute('INSERT INTO logical_quality_run VALUES (1,?,?) ON CONFLICT(id) DO UPDATE SET checked_at=excluded.checked_at,cursor=excluded.cursor',(now.isoformat(),cursor))
        return {'status':'completed','promoted':promoted,'checked':min(MAX_GROUPS,len(candidates))}
