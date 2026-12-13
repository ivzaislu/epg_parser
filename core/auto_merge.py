"""Preview and atomic batch application of disjoint duplicate pairs.

Automatic mode is explicitly invoked, not a background task. Every batch is
recomputed under the same SQLite write transaction before mutation.
"""
import json
from collections import Counter
from datetime import datetime,timedelta,timezone
from core.channel_duplicates import scan,normalized,shift,quality_base
from core.schedule_evidence import safe_for_auto
from core.channel_groups import Conflict
from core.progress import collection_scope

MAX_BATCH=50


def pair_id(item):
    return tuple(sorted((item['left']['id'],item['right']['id'])))


def strict_eligible(item,groups,config,assignments,db,now):
    a,b=(groups[i] for i in pair_id(item))
    ma,mb=a['members'][0],b['members'][0]
    if {ma['source'],mb['source']}!={'yandex','tricolor'}: return False
    if not ma['name_verified'] or not mb['name_verified']: return False
    na,nb=normalized(ma['name']),normalized(mb['name'])
    if not quality_base(na) or quality_base(na)!=quality_base(nb) or shift(ma['name']) or shift(mb['name']): return False
    # Custom names/aliases are intentional decisions; require manual review.
    if any(g['custom_name'] or g['aliases'] or g['tvg_ids'] for g in (a,b)): return False
    ca=config.get('sources',{}).get(ma['source'],{})
    cb=config.get('sources',{}).get(mb['source'],{})
    if not ca.get('enabled') or not cb.get('enabled') or ca.get('timezone')!=cb.get('timezone'): return False
    y=ma if ma['source']=='yandex' else mb
    # No automatic merge for any individually assigned regional variant.
    if assignments.get(y['id'].split('.',1)[1]): return False
    if str(config['sources']['yandex'].get('region'))!='213': return False
    s=item['schedule']
    if not safe_for_auto(s): return False
    # Require scoped, fresh evidence for every broadcast day contributing
    # to the comparison window, not simply the latest update of a channel.
    for member,cfg in ((ma,ca),(mb,cb)):
        cutoff=now-timedelta(hours=int(cfg['interval_hours']))
        start=(now-timedelta(days=2)).replace(hour=0,minute=0,second=0,microsecond=0)
        end=(now+timedelta(days=2)).replace(hour=0,minute=0,second=0,microsecond=0)
        rows=db.execute('''SELECT DISTINCT p.day,u.updated_at,u.cache_scope FROM programmes p
            LEFT JOIN schedule_updates u ON u.channel=p.channel AND u.day=p.day
            WHERE p.channel=? AND p.day BETWEEN ? AND ? AND p.start>=? AND p.start<?''',
            (member['id'],(start.date()-timedelta(days=1)).isoformat(),
             (end.date()+timedelta(days=1)).isoformat(),start.isoformat(),end.isoformat())).fetchall()
        if len(rows)<2: return False
        for _,stamp,scope in rows:
            if scope!=collection_scope(cfg) or not stamp: return False
            try:
                dt=datetime.fromisoformat(stamp)
                if not cutoff<=dt<=now: return False
            except (TypeError,ValueError): return False
    return True


def preview(channel_groups,config,now=None,*,db=None):
    now=(now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    if db is None:
        with channel_groups.store.db() as conn:
            conn.execute('BEGIN')
            return preview(channel_groups,config,now,db=conn)
    report=scan(channel_groups,now=now,db=db)
    groups={g['id']:g for g in channel_groups._list(db)}
    assignments={i:json.loads(raw) for i,raw in db.execute('SELECT channel,payload FROM channel_regions')} if db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='channel_regions'").fetchone() else {}
    # Count ALL remaining candidate edges, even weak ones. No transitive
    # chain or ambiguous candidate can enter a batch.
    degree=Counter(i for item in report['items'] for i in pair_id(item))
    plans=[]
    if not report['truncated']:
        for item in report['items']:
            ids=pair_id(item)
            if any(degree[i]!=1 for i in ids) or item['schedule']['status']!='strong': continue
            a,b=(groups[i] for i in ids)
            try:
                channel_groups._union([a,b],'aliases')
                channel_groups._union([a,b],'tvg_ids')
            except ValueError: continue
            # Keep an existing customized identity if present; favor grouped
            # Tricolor collection as primary, otherwise deterministic ID.
            order=sorted(ids,key=lambda i:(groups[i]['members'][0]['source']!='tricolor',i))
            keep=next((i for i in ids if groups[i]['custom_name'] or groups[i]['tvg_ids'] or groups[i]['aliases']),order[0])
            plans.append({'ids':list(ids),'groups':[{'id':i,'revision':groups[i]['revision']} for i in ids],
                          'keep':keep,'priority':order,'name':groups[keep]['name'],
                          'percent':item['schedule']['percent'],
                          'matched':item['schedule']['matched'],
                          'exact_percent':item['schedule']['exact_percent'],
                          'format_matches':item['schedule']['format_matches'],
                          'reason':item['reason'],
                          'fingerprint':item.get('fingerprint'),
                          'auto':strict_eligible(item,groups,config,assignments,db,now)})
    plans.sort(key=lambda p:(not p['auto'],-p['percent'],p['keep']))
    return {'plans':plans[:MAX_BATCH],'total':len(plans),'truncated':report['truncated'] or len(plans)>MAX_BATCH,
            'exclusions':[list(x) for x in channel_groups.exclusions(db)]}


def apply(channel_groups,config,data,now=None):
    if not isinstance(data,dict) or set(data)!={'mode','plans'} or data['mode'] not in ('batch','auto'):
        raise ValueError('Некорректная операция')
    requested=data['plans']
    if not isinstance(requested,list) or not 1<=len(requested)<=MAX_BATCH:
        raise ValueError('Выберите от 1 до 50 пар')
    if any(not isinstance(x,dict) or set(x)!={'ids','groups','keep','priority'} or
           not isinstance(x['ids'],list) or len(x['ids'])!=2 or
           any(not isinstance(i,str) for i in x['ids']) for x in requested):
        raise ValueError('Некорректный план')
    with channel_groups.store.db() as db:
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('BEGIN IMMEDIATE')
        plans={tuple(p['ids']):p for p in preview(channel_groups,config,now,db=db)['plans']}
        seen=set(); validated=[]
        for req in requested:
            ids=tuple(req['ids'])
            p=plans.get(ids)
            if not p or any(i in seen for i in ids) or (data['mode']=='auto' and not p['auto']):
                raise Conflict('План изменился или пара больше не подходит. Повторите проверку.')
            if any(req[k]!=p[k] for k in ('groups','keep','priority')):
                raise Conflict('Версии или приоритеты изменились. Повторите проверку.')
            seen.update(ids)
            validated.append(p)
        return [channel_groups._merge(db,{k:p[k] for k in ('groups','keep','priority')},data['mode']) for p in validated]
