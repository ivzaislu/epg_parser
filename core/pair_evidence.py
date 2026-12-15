"""Independent, bounded observations of completed UTC days.

A preview never writes observations. Only the opt-in periodic collection
workflow records them, in its existing transaction. A re-scan or a new
day covered by the same collection timestamps cannot manufacture evidence.
"""
import json
from datetime import datetime,timedelta
from core.channel_duplicates import read_events,compare
from core.schedule_evidence import analyse,duration
from core.progress import collection_scope

REQUIRED=3
RETENTION=14


def signature(groups,config):
    return json.dumps([(g['id'],g['revision'],g['members'][0]['name'],
                        collection_scope(config['sources'][g['members'][0]['source']]))
                       for g in groups],ensure_ascii=False,separators=(',',':'))


def read(db,groups,config,now):
    ids=tuple(g['id'] for g in groups)
    row=db.execute('SELECT signature,payload FROM logical_pair_evidence WHERE left_id=? AND right_id=?',ids).fetchone()
    if not row or row[0]!=signature(groups,config): return []
    cutoff=(now.date()-timedelta(days=RETENTION)).isoformat()
    return [v for v in json.loads(row[1]) if cutoff<=v['day']<now.date().isoformat()]


def view(observations):
    return {'count':len(observations),'required':REQUIRED,'days':[v['day'] for v in observations]}


def strong_content(s,*,daily=False):
    """History cannot excuse explicit contradictions or competing content."""
    if not (s['status']=='strong' and s['percent'] is not None and s['percent']>=98
            and not s['shift'] and not s['conflicts'] and not s.get('inferred_blocks')
            and not s.get('duration_explained') and not s.get('contextual_boundary_matches')
            and s['duration_known']==s['duration_agree']==s['matched']
            and s['matched']>=(8 if daily else 20) and s['distinct']>=8
            and s['overlap_hours']>=(18 if daily else 24)
            and s.get('anchor_count',0)>=4 and s.get('anchor_distinct',0)>=4
            and s['anchor_count']*5>=s['matched']
            and s.get('median_start_delta_seconds') is not None and s['median_start_delta_seconds']<=120
            and s.get('p95_start_delta_seconds') is not None and s['p95_start_delta_seconds']<=300):
        return False
    missing=s['unmatched_left']+s['unmatched_right']
    if not missing: return s['percent']==100
    seconds=s.get('unmatched_seconds')
    return (not daily and missing==1 and s.get('missing_intervals_only') is True
            and seconds is not None and 0<seconds<=min(10800,s['overlap_hours']*3600*.04))


def supported(s,observations):
    return len(observations)>=REQUIRED and strong_content(s)


def daily_rows(db,member,cfg,start,end,now):
    cid=member['id']
    rows=read_events(db,cid,start,end,details=True)
    if len(rows)<8 or any(duration(r) is None for r in rows): return None
    begin,finish=start.timestamp(),end.timestamp()
    if rows[0][0]>begin+3600 or rows[-1][3]<finish-3600: return None
    # Require >=90% coverage of the completed UTC day, not merely two
    # matching events at its edges. No inferred fill of empty intervals.
    coverage=0; last=begin
    for r in rows:
        a,b=max(begin,r[0]),min(finish,r[3])
        coverage+=max(0,b-max(a,last))
        last=max(last,b)
    if coverage<.9*(finish-begin): return None
    # The exact underlying broadcast days may differ between providers.
    dates=db.execute('''SELECT DISTINCT p.day,u.updated_at,u.cache_scope FROM programmes p
        LEFT JOIN schedule_updates u ON u.channel=p.channel AND u.day=p.day
        WHERE p.channel=? AND p.start>=? AND p.start<?''',(cid,start.isoformat(),end.isoformat())).fetchall()
    stamps=[]
    cutoff=now-timedelta(hours=int(cfg['interval_hours']))
    for _,stamp,scope in dates:
        if scope!=collection_scope(cfg) or not stamp: return None
        try:
            t=datetime.fromisoformat(stamp)
            if not cutoff<=t<=now: return None
        except (ValueError,TypeError): return None
        stamps.append(t)
    if not stamps: return None
    return rows,min(stamps),max(stamps)


def observe(db,groups,config,now):
    ids=tuple(g['id'] for g in groups)
    observations=read(db,groups,config,now)
    end=now.replace(hour=0,minute=0,second=0,microsecond=0)
    start=end-timedelta(days=1)
    day=start.date().isoformat()
    inputs=[daily_rows(db,g['members'][0],config['sources'][g['members'][0]['source']],start,end,now) for g in groups]
    if any(v is None for v in inputs): return observations,False
    a,b=(v[0] for v in inputs)
    s=analyse(a,b,compare([r[:3] for r in a],[r[:3] for r in b]),window_end=end.timestamp())
    if not strong_content(s,daily=True):
        # A complete, independently collected contrary day invalidates the
        # accumulated support. Missing/incomplete collection is not proof.
        if s['percent'] is not None and (s['shift'] or s['conflicts'] or
                s['unmatched_left'] or s['unmatched_right'] or s['percent']<98):
            db.execute('DELETE FROM logical_pair_evidence WHERE left_id=? AND right_id=?',ids)
            return [],False
        return observations,False
    if observations:
        last=observations[-1]
        if day<=last['day'] or any(v[1]<=datetime.fromisoformat(t) for v,t in zip(inputs,last['stamps'])):
            return observations,False
    observations=(observations+[{'day':day,'stamps':[v[2].isoformat() for v in inputs]}])[-REQUIRED:]
    db.execute('''INSERT INTO logical_pair_evidence VALUES (?,?,?,?,?)
        ON CONFLICT(left_id,right_id) DO UPDATE SET signature=excluded.signature,
        payload=excluded.payload,updated_at=excluded.updated_at''',
        (*ids,signature(groups,config),json.dumps(observations),now.isoformat()))
    return observations,True
