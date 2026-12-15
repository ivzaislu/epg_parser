"""Preview and atomic batch application of disjoint duplicate pairs.

Explicit and scheduled batches are recomputed under the same SQLite write
transaction before mutation.
"""
import json
from collections import Counter
from itertools import combinations
from datetime import datetime,timedelta,timezone
from core.channel_duplicates import scan,normalized,shift,quality_base,read_events,compare,name_family
from core.schedule_evidence import safe_for_auto, auto_evidence, analyse, sequence_proof
from core.group_audit import contiguous
from zoneinfo import ZoneInfo
from core.channel_groups import Conflict
from core.group_guard import holds
from core.progress import collection_scope
from core import pair_evidence
from core.merge_competition import classify_edges
from core.schedule_quality import compare_quality

MAX_BATCH=50
MAX_COMPONENT=8


def pair_id(item):
    return tuple(sorted((item['left']['id'],item['right']['id'])))


def identity_blocker(item,groups,config,assignments,*,extension=False):
    a,b=(groups[i] for i in pair_id(item))
    ma,mb=a['members'][0],b['members'][0]
    if ma.get('time_offset_minutes') or mb.get('time_offset_minutes'): return 'time_correction'
    sources={ma['source'],mb['source']}
    if not sources or not sources<={'yandex','tricolor'} or (not extension and len(sources)!=2): return 'source_pair'
    if not ma['name_verified'] or not mb['name_verified']: return 'unverified_name'
    na,nb=normalized(ma['name']),normalized(mb['name'])
    sa,sb=shift(ma['name']),shift(mb['name'])
    if not quality_base(na) or not quality_base(nb) or sa!=sb or len(sa)>1: return 'name_or_shift'
    if sa and (abs(sa[0])>12 or name_family(na)!=name_family(nb)): return 'name_or_shift'
    if extension and name_family(na)!=name_family(nb): return 'name_or_shift'
    # Custom names/aliases are intentional decisions; require manual review.
    if any(g['custom_name'] or g['aliases'] or g['tvg_ids'] for g in (a,b)): return 'custom_metadata'
    ca=config.get('sources',{}).get(ma['source'],{})
    cb=config.get('sources',{}).get(mb['source'],{})
    if not ca.get('enabled') or not cb.get('enabled') or ca.get('timezone')!=cb.get('timezone'): return 'source_scope'
    # No automatic merge for individually assigned regional variants.
    for member in (ma,mb):
        if member['source']=='yandex' and (assignments.get(member['id'].split('.',1)[1]) or
                str(config['sources']['yandex'].get('region'))!='213'): return 'region'
    return None


def names_relation(ma,mb):
    a,b=(quality_base(normalized(m['name'])) for m in (ma,mb))
    if a==b: return 'same'
    return 'variant' if name_family(a)==name_family(b) else 'different'


def variant_proof(s):
    # A recognized naming variant gets no automatic privilege unless
    # essentially the entire independently collected schedule agrees.
    return (safe_for_auto(s) and s['percent']==100 and s['overlap_hours']>=48
            and s['duration_known']==s['duration_agree']==s['matched']
            and s.get('anchor_count',0)>=20 and s.get('anchor_distinct',0)>=8
            and s.get('median_start_delta_seconds') is not None and s['median_start_delta_seconds']<=60
            and s.get('p95_start_delta_seconds') is not None and s['p95_start_delta_seconds']<=180)


def group_sequence_proof(s,*,fresh=False):
    """Stronger than the initial singleton sequence rule; never a hold release."""
    return (sequence_proof(s,fresh=fresh)
            and s['overlap_hours']>=(48 if fresh else 72)
            and s['matched']>=(50 if fresh else 80)
            and s.get('anchor_count',0)>=(12 if fresh else 20)
            and s.get('anchor_distinct',0)>=(8 if fresh else 12)
            and s.get('sequence_coverage_percent',0)>=95
            and s.get('sequence_max_boundary_delta_seconds',float('inf'))<=60)


def renamed_proof(s,observations):
    # Unrelated names can share a syndicated schedule temporarily. Require
    # independent observations AND stronger current evidence than for
    # same-name contextual matching.
    return len(observations)>=pair_evidence.REQUIRED and variant_proof(s)


def auto_blocker(item,groups,config,assignments,db,now,*,extension=False,group_sequence=False):
    blocked=identity_blocker(item,groups,config,assignments,extension=extension)
    if blocked: return blocked
    a,b=(groups[i] for i in pair_id(item))
    ma,mb=a['members'][0],b['members'][0]
    ca,cb=(config['sources'][m['source']] for m in (ma,mb))
    observations=[] if extension else pair_evidence.read(db,(a,b),config,now)
    s=item['schedule']
    relation=names_relation(ma,mb)
    if group_sequence and (not extension or relation!='same' or shift(ma['name'])
                           or not group_sequence_proof(s)):
        return 'group_sequence'
    def qualifies(s):
        if shift(ma['name']): return variant_proof(s)
        if relation=='variant': return variant_proof(s) or (not extension and renamed_proof(s,observations))
        if relation=='different': return not extension and renamed_proof(s,observations)
        kind=auto_evidence(s,contextual=True)
        return (kind!='review' and (not extension or kind not in ('sequence','contextual_boundary'))) or pair_evidence.supported(s,observations)
    if not group_sequence and not qualifies(s):
        if shift(ma['name']): return 'shift_version_schedule'
        if relation=='different': return 'renamed_pending' if variant_proof(s) else 'renamed_schedule'
        if relation=='variant': return 'variant_schedule'
        return 'history_pending' if not extension and pair_evidence.strong_content(s) else 'schedule'
    # Historical programmes are no longer refreshed by the normal queue.
    # Require the correct scope for every contributing day; a stale past
    # day may corroborate identity only if a separate fresh subwindow also
    # passes the full evidence test. Never waive current/future freshness.
    fresh=[]; archive=False
    for member,cfg in ((ma,ca),(mb,cb)):
        cutoff=now-timedelta(hours=int(cfg['interval_hours']))
        start=(now-timedelta(days=2)).replace(hour=0,minute=0,second=0,microsecond=0)
        end=(now+timedelta(days=2)).replace(hour=0,minute=0,second=0,microsecond=0)
        rows=db.execute('''SELECT DISTINCT p.day,u.updated_at,u.cache_scope FROM programmes p
            LEFT JOIN schedule_updates u ON u.channel=p.channel AND u.day=p.day
            WHERE p.channel=? AND p.day BETWEEN ? AND ? AND p.start>=? AND p.start<?''',
            (member['id'],(start.date()-timedelta(days=1)).isoformat(),
             (end.date()+timedelta(days=1)).isoformat(),start.isoformat(),end.isoformat())).fetchall()
        if len(rows)<2: return 'few_days'
        days=set()
        try:
            local_today=now.astimezone(ZoneInfo(cfg['timezone'])).date().isoformat()
        except (KeyError,ValueError): return 'source_scope'
        for day,stamp,scope in rows:
            if scope!=collection_scope(cfg) or not stamp: return 'stale_scope'
            try:
                dt=datetime.fromisoformat(stamp)
                if dt>now: return 'invalid_stamp'
                if dt>=cutoff: days.add(day)
                elif day>=local_today: return 'stale_data'
                else: archive=True
            except (TypeError,ValueError): return 'invalid_stamp'
        if len(days)<2: return 'stale_data'
        fresh.append(days)
    days=contiguous(fresh[0]&fresh[1])
    if len(days)<2: return 'fresh_overlap'
    sequence=relation=='same' and not extension and auto_evidence(s,contextual=True)=='sequence'
    if archive or sequence or group_sequence:
        x,y=(read_events(db,m['id'],start,end,details=True,days=days) for m in (ma,mb))
        proof=analyse(x,y,compare([r[:3] for r in x],[r[:3] for r in y]),window_end=end.timestamp())
        if group_sequence:
            if not group_sequence_proof(proof,fresh=True): return 'fresh_overlap'
        elif not (qualifies(proof) or (sequence and sequence_proof(proof,fresh=True))): return 'fresh_overlap'
    return None



def strict_eligible(item,groups,config,assignments,db,now,*,extension=False):
    return auto_blocker(item,groups,config,assignments,db,now,extension=extension) is None

def duplicate_diagnostics(channel_groups,config,query='',now=None):
    """Explain pair-local criteria in the ordinary duplicate list.

    The global batch additionally checks competition from established groups
    and complete search coverage; do not call a local pass an approved plan.
    """
    now=(now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    with channel_groups.store.db() as db:
        db.execute('BEGIN')
        report=scan(channel_groups,query,now,db=db)
        groups={g['id']:g for g in channel_groups._list(db)}
        assignments={i:json.loads(raw) for i,raw in db.execute('SELECT channel,payload FROM channel_regions')} if db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='channel_regions'").fetchone() else {}
        for item in report['items']:
            item['auto_blocker']=auto_blocker(item,groups,config,assignments,db,now)
            item['evidence']=auto_evidence(item['schedule'],contextual=True)
            if not identity_blocker(item,groups,config,assignments):
                obs=pair_evidence.read(db,tuple(groups[i] for i in pair_id(item)),config,now)
                item['history']=pair_evidence.view(obs)
                relation=names_relation(*(groups[i]['members'][0] for i in pair_id(item)))
                if relation!='same' and item['auto_blocker'] is None: item['evidence']='renamed_history' if relation=='different' else 'name_variant'
                elif item['evidence']=='review' and pair_evidence.supported(item['schedule'],obs): item['evidence']='history'
        return report


def components(neighbors):
    """Connected components of the complete, non-refuted candidate graph."""
    remaining=set(neighbors)
    while remaining:
        pending=[min(remaining)]; seen=set()
        while pending:
            i=pending.pop()
            if i in seen: continue
            seen.add(i);pending.extend(neighbors[i]-seen)
        remaining-=seen
        yield tuple(sorted(seen))


def component_plan(ids,edges,groups,config,assignments,db,now,held,excluded,ignored,channel_groups,*,diagnostics=None,allow_extension=False):
    def fail(reason,pair=(),schedule=None):
        if diagnostics is not None:
            diagnostics.update({'reason':reason,'raw_ids':list(pair),'percent':schedule.get('percent') if schedule else None,
                                'diagnostic':diagnostic_metrics(schedule) if schedule else None})
        return None
    if not 2<=len(ids)<=MAX_COMPONENT: return fail('component_size')
    if any(i in held for i in ids): return fail('held')
    selected=[groups[i] for i in ids]
    established=[g for g in selected if len(g['members'])>1]
    if len(ids)==2 and len(established)<2 and not (allow_extension and established):
        return fail('pair_only')
    members=[m for g in selected for m in g['members']]
    if len(members)>MAX_COMPONENT: return fail('component_size')
    if (any(not g['members'] or g['id'] not in {m['id'] for m in g['members']} for g in selected)
            or any(m.get('missing') for m in members)): return fail('missing_member')
    if {m['source'] for m in members}!={'tricolor','yandex'}: return fail('source_pair')
    pairs=list(combinations(ids,2))
    for p in pairs:
        if p not in edges: return fail('missing_link',p)
    items=[]
    start=(now-timedelta(days=2)).replace(hour=0,minute=0,second=0,microsecond=0)
    end=(now+timedelta(days=2)).replace(hour=0,minute=0,second=0,microsecond=0)
    events={}; contextual_pairs=[]
    def raw_group(g,m):
        if len(g['members'])==1: return g
        return {'id':m['id'],'members':[m],'custom_name':'','aliases':[],'tvg_ids':[]}
    def validate(u,x,v,y,item=None):
        p=tuple(sorted((x['id'],y['id'])))
        if p in excluded:
            fail('excluded_link',p)
            return False
        if item is None:
            # Previously confirmed group members are omitted by the scan;
            # verify their current raw schedules independently as well.
            for rid in p:
                if rid not in events: events[rid]=read_events(db,rid,start,end,details=True)
            left,right=(events[rid] for rid in p)
            s=analyse(left,right,compare([r[:3] for r in left],[r[:3] for r in right]),window_end=end.timestamp())
            item={'left':{'id':p[0]},'right':{'id':p[1]},'schedule':s}
        s=item['schedule']
        strict=safe_for_auto(s)
        # Existing internal links must stay strict. Only new cross-group
        # links may use sequence evidence, and only in an established component.
        contextual=(not strict and bool(established) and u['id']!=v['id']
                    and names_relation(x,y)=='same' and not shift(x['name']) and not shift(y['name'])
                    and group_sequence_proof(s))
        if not strict and not contextual:
            fail('schedule',p,s)
            return False
        virtual={x['id']:raw_group(u,x),y['id']:raw_group(v,y)}
        blocked=auto_blocker(item,virtual,config,assignments,db,now,extension=True,group_sequence=contextual)
        if blocked: fail(blocked,p,s)
        elif contextual: contextual_pairs.append(list(p))
        return blocked is None
    for p in pairs:
        u,v=(groups[i] for i in p)
        for x in u['members']:
            for y in v['members']:
                raw_pair=tuple(sorted((x['id'],y['id'])))
                item=edges[p].get(raw_pair)
                if not item: return fail('excluded_link' if raw_pair in excluded else 'missing_link',raw_pair)
                if not validate(u,x,v,y,item): return None
                items.append(item)
    for u in established:
        for x,y in combinations(u['members'],2):
            if not validate(u,x,u,y): return None
    # Retain existing identities and saved priorities; compare quality
    # only to choose the primary of a newly formed component.
    if established:
        keep=min(established,key=lambda g:(g['members'][0]['source']!='tricolor',g['id']))['id']
        group_order=[keep]+[i for i in ids if i!=keep]
        order=[m['id'] for i in group_order for m in groups[i]['members']]
    else:
        group_order=sorted(ids,key=lambda i:(groups[i]['members'][0]['source']!='tricolor',i))
        keep=group_order[0];order=group_order
    quality=compare_quality(db,[next(m for m in members if m['id']==rid) for rid in order],config,now,assignments)
    if not established: order=quality['order']
    quality['applied']=not established and quality['reason']=='better_quality'
    try:
        channel_groups._merged_aliases([groups[i] for i in group_order],db)
        channel_groups._union([groups[i] for i in group_order],'tvg_ids')
    except ValueError: return fail('alias_limit')
    # Show the weakest pair, not the most favourable result.
    item=min(items,key=lambda i:(i['schedule']['percent'],i['schedule']['matched'],pair_id(i)))
    s=item['schedule']
    return {'ids':list(ids),'groups':[{'id':i,'revision':groups[i]['revision']} for i in ids],
            'keep':keep,'priority':order,'name':groups[keep]['name'],'schedule_quality':quality,
            'percent':s['percent'],'matched':s['matched'],'exact_percent':s['exact_percent'],
            'format_matches':s['format_matches'],'detail_matches':s.get('detail_matches',0),
            'episode_detail_matches':s.get('episode_detail_matches',0),
            'duration_explained':s.get('duration_explained',{}),'evidence':'group_sequence' if contextual_pairs else 'component',
            'group_sequence_pairs':contextual_pairs,
            'history':pair_evidence.view([]),'parts_left':s.get('parts_left',0),'parts_right':s.get('parts_right',0),
            'reason':item['reason'],'fingerprint':item.get('fingerprint'),'extension':bool(established),'combination':bool(established),
            'auto':True,'auto_blocker':None,'refuted_alternatives':sum(ignored[i] for i in ids),
            'pair_count':len(members)*(len(members)-1)//2,'member_count':len(members),
            'diagnostic':diagnostic_metrics(s)}


def diagnostic_metrics(s):
    """Bounded raw evidence in the JSON report; no source credentials."""
    fields=('left_count','right_count','duration_known','duration_agree','duration_explained',
            'conflicts','unmatched_left','unmatched_right','unmatched_seconds','missing_intervals_only',
            'anchor_count','anchor_distinct','distinct','median_start_delta_seconds','p95_start_delta_seconds','contextual_boundary_matches',
            'inferred_blocks','raw_left_count','raw_right_count',
            'sequence_close_count','sequence_transitions','sequence_distinct_transitions',
            'sequence_duration_bands','sequence_coverage_percent','sequence_max_boundary_delta_seconds','sequence_anchor_days')
    return {**{k:s.get(k) for k in fields},
            'differences':s.get('differences',[])[:24]}


def preview(channel_groups,config,now=None,*,db=None,record=False):
    now=(now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    if db is None:
        if record: raise ValueError('Observation recording requires a write transaction')
        with channel_groups.store.db() as conn:
            conn.execute('BEGIN')
            return preview(channel_groups,config,now,db=conn)
    report=scan(channel_groups,now=now,db=db,include_members=True)
    groups={g['id']:g for g in channel_groups._list(db)}
    assignments={i:json.loads(raw) for i,raw in db.execute('SELECT channel,payload FROM channel_regions')} if db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='channel_regions'").fetchone() else {}
    # Collapse raw evidence into logical edges. Multiple matches to the same
    # established group are corroboration, not competing identities.
    owners={m['id']:g['id'] for g in groups.values() for m in g['members']}
    edges={}
    for item in report['items']:
        x,y=pair_id(item)
        ids=tuple(sorted((owners[x],owners[y])))
        if ids[0]==ids[1]: continue
        edges.setdefault(ids,{})[(x,y)]=item
    excluded=set(channel_groups.exclusions(db))
    held=holds(db)
    rejected,shifted=(set(),set()) if report['truncated'] else classify_edges(edges,groups,config,assignments,db,now,held)
    # Explicitly corrected channels are independent by user choice; raw
    # comparisons stay visible but cannot compete for a merge.
    corrected={g['id'] for g in groups.values() if any(m.get('time_offset_minutes') for m in g['members'])}
    corrected_edges={ids for ids in edges if corrected.intersection(ids)}
    nonblocking=rejected|shifted|corrected_edges
    active=[ids for ids in edges if ids not in nonblocking]
    degree=Counter(i for ids in active for i in ids)
    ignored=Counter(i for ids in nonblocking for i in ids)
    neighbors={}
    for x,y in active:
        neighbors.setdefault(x,set()).add(y)
        neighbors.setdefault(y,set()).add(x)
    plans=[]
    new_observations=0
    if record:
        db.execute('DELETE FROM logical_pair_evidence WHERE updated_at<?',((now-timedelta(days=pair_evidence.RETENTION)).isoformat(),))
        # Do not keep history from a pair that has been excluded or merged.
        db.execute('''DELETE FROM logical_pair_evidence WHERE EXISTS
            (SELECT 1 FROM logical_merge_exclusions e WHERE e.left_id=logical_pair_evidence.left_id AND e.right_id=logical_pair_evidence.right_id)
            OR EXISTS (SELECT 1 FROM logical_members m WHERE m.raw_id IN (logical_pair_evidence.left_id,logical_pair_evidence.right_id)
            AND (SELECT COUNT(*) FROM logical_members n WHERE n.logical_id=m.logical_id)>1)''')
        if not report['truncated']:
            for ids,items in edges.items():
                if ids in nonblocking or any(degree[i]!=1 or i in held for i in ids): continue
                a,b=(groups[i] for i in ids)
                if len(a['members'])!=1 or len(b['members'])!=1: continue
                item=next(iter(items.values()))
                if identity_blocker(item,groups,config,assignments): continue
                # Observe even when current content weakens. observe() itself
                # only records a strongly confirmed day and must be able to
                # invalidate earlier support when a fresh day contradicts it.
                obs,added=pair_evidence.observe(db,(a,b),config,now)
                new_observations+=int(added)
    if not report['truncated']:
        for ids,items in edges.items():
            if ids in nonblocking or any(degree[i]!=1 or i in held for i in ids): continue
            a,b=(groups[i] for i in ids)
            if len(a['members'])>1 and len(b['members'])>1: continue
            extension=len(a['members'])>1 or len(b['members'])>1
            blocker=None; observations=[]; member_blocker=None; group_sequence_pairs=[]
            if extension:
                group,new=(a,b) if len(a['members'])>1 else (b,a)
                if len(group['members'])>=50 or len(new['members'])!=1: continue
                rid=new['id']
                if any(m.get('missing') or tuple(sorted((m['id'],rid))) in excluded for m in group['members']): continue
                item=items.get(tuple(sorted((group['primary'],rid))))
                if not item or item['schedule']['status']!='strong': continue
                # A known competing schedule anywhere in the group blocks
                # expansion, even when the primary alone looks identical.
                if any(i['schedule']['status']=='different' or i['schedule']['conflicts'] or i['schedule']['shift']
                       for i in items.values()): continue
                keep=group['id']; order=[m['id'] for m in group['members']]+[rid]
                auto=True
                for m in group['members']:
                    evidence=items.get(tuple(sorted((m['id'],rid))))
                    virtual={'id':m['id'],'members':[m],'custom_name':'','aliases':[],'tvg_ids':[]}
                    if not evidence or not strict_eligible(evidence,{m['id']:virtual,rid:new},
                                                            config,assignments,db,now,extension=True):
                        auto=False
                        blocker='member_evidence' if not evidence else auto_blocker(evidence,{m['id']:virtual,rid:new},config,assignments,db,now,extension=True)
                        member_blocker={'reason':blocker,'raw_ids':sorted((m['id'],rid)),
                                        'diagnostic':diagnostic_metrics(evidence['schedule']) if evidence else None}
                        break
                if not auto and blocker=='schedule':
                    detail={}
                    proof=component_plan(ids,edges,groups,config,assignments,db,now,held,excluded,ignored,channel_groups,
                                         diagnostics=detail,allow_extension=True)
                    if proof and proof['group_sequence_pairs']:
                        auto=True; blocker=None; member_blocker=None
                        group_sequence_pairs=proof['group_sequence_pairs']
                    elif detail:
                        member_blocker=detail
            else:
                item=next(iter(items.values()))
                if item['schedule']['status']!='strong': continue
                order=sorted(ids,key=lambda i:(groups[i]['members'][0]['source']!='tricolor',i))
                keep=next((i for i in ids if groups[i]['custom_name'] or groups[i]['tvg_ids'] or groups[i]['aliases']),order[0])
                blocker=auto_blocker(item,groups,config,assignments,db,now)
                auto=blocker is None
                if not identity_blocker(item,groups,config,assignments):
                    observations=pair_evidence.read(db,(a,b),config,now)
            members={m['id']:m for g in (a,b) for m in g['members']}
            quality=compare_quality(db,[members[rid] for rid in order],config,now,assignments)
            if not extension: order=quality['order']
            quality['applied']=not extension and quality['reason']=='better_quality'
            try:
                channel_groups._merged_aliases([groups[keep],b if keep==a['id'] else a],db)
                channel_groups._union([groups[keep],b if keep==a['id'] else a],'tvg_ids')
            except ValueError: continue
            s=item['schedule']
            evidence_kind='group_sequence' if group_sequence_pairs else auto_evidence(s,contextual=True)
            if auto and not extension and names_relation(a['members'][0],b['members'][0])!='same':
                evidence_kind='renamed_history' if names_relation(a['members'][0],b['members'][0])=='different' else 'name_variant'
            elif evidence_kind=='review' and pair_evidence.supported(s,observations): evidence_kind='history'
            plans.append({'ids':list(ids),'groups':[{'id':i,'revision':groups[i]['revision']} for i in ids],
                          'keep':keep,'priority':order,'name':groups[keep]['name'],'schedule_quality':quality,
                          'percent':s['percent'],'matched':s['matched'],'exact_percent':s['exact_percent'],
                          'format_matches':s['format_matches'],'detail_matches':s.get('detail_matches',0),
                          'episode_detail_matches':s.get('episode_detail_matches',0),'duration_explained':s.get('duration_explained',{}),'evidence':evidence_kind,'history':pair_evidence.view(observations),'parts_left':s.get('parts_left',0),'parts_right':s.get('parts_right',0),'reason':item['reason'],'fingerprint':item.get('fingerprint'),
                          'extension':extension,'auto':auto,'auto_blocker':blocker,
                          'member_blocker':member_blocker,'group_sequence_pairs':group_sequence_pairs,
                          'diagnostic':diagnostic_metrics(s),'refuted_alternatives':sum(ignored[i] for i in ids)})
    component_failures={}
    if not report['truncated']:
        for ids in components(neighbors):
            if len(ids)<2: continue
            detail={}
            plan=component_plan(ids,edges,groups,config,assignments,db,now,held,excluded,ignored,channel_groups,diagnostics=detail)
            if plan: plans.append(plan)
            elif detail and detail['reason']!='pair_only':
                for i in ids: component_failures[i]=detail
    plans.sort(key=lambda p:(not p['auto'],-p['percent'],p['keep']))
    selected=plans[:MAX_BATCH]
    # A multi-channel operation represents every internal pair, not only
    # its complete ID tuple. Do not list those pairs again in review.
    planned={pair for p in selected for pair in combinations(p['ids'],2)}
    eligible_ids={pair for p in plans for pair in combinations(p['ids'],2)}
    ranks={'strong':0,'uncertain':1,'insufficient':2,'different':3}
    review=[]
    for ids,items in edges.items():
        if ids in planned: continue
        a,b=(groups[i] for i in ids)
        item=min(items.values(),key=lambda i:(ranks[i['schedule']['status']],-(i['schedule']['percent'] or 0)))
        s=item['schedule']
        if report['truncated']: reason='scan_limit'
        elif ids in eligible_ids: reason='batch_limit'
        elif any(i in held for i in ids): reason='held'
        elif ids in corrected_edges: reason='time_correction'
        elif ids in rejected: reason='refuted_competitor'
        elif ids in shifted: reason='shifted_competitor'
        elif any(degree[i]!=1 for i in ids): reason='ambiguous'
        elif len(a['members'])>1 or len(b['members'])>1: reason='group_review'
        elif s['status']!='strong': reason=s['status']
        else: reason='alias_limit'
        rivals=sorted(set().union(*(neighbors.get(i,set()) for i in ids))-set(ids)) if reason=='ambiguous' else []
        review.append({'ids':list(ids),'groups':[{'id':g['id'],'name':g['name'],'revision':g['revision']} for g in (a,b)],
                       'raw_ids':list(pair_id(item)), 'reason':reason,'match_reason':item['reason'],
                       'competitors':[{'id':i,'name':groups[i]['name']} for i in rivals[:12]],'competitor_count':len(rivals),
                       'component_blocker':component_failures.get(ids[0]) if reason in ('ambiguous','group_review') else None,
                       'status':s['status'],'percent':s['percent'],'matched':s['matched'],'overlap_hours':s['overlap_hours'],
                       'diagnostic':diagnostic_metrics(s),'shift':s['shift'],'shift_left':item['left'],'shift_right':item['right'],
                       'manual':all(g['members'] and all(not m.get('missing') for m in g['members']) for g in (a,b))
                                and sum(len(g['members']) for g in (a,b))<=50
                                and ids not in corrected_edges and not any(i in held for i in ids) and s['status']!='different'
                                and not any(i['schedule']['shift'] or i['schedule']['status']=='different' or i['schedule']['conflicts'] for i in items.values())})
    review.sort(key=lambda r:(r['match_reason']!='name',ranks[r['status']],-(r['percent'] or 0),r['ids']))
    blockers=Counter(p['auto_blocker'] for p in plans if not p['auto'])
    blockers.update(r['reason'] for r in review)
    return {'plans':selected,'total':len(plans),'new_observations':new_observations,'blockers':dict(blockers),'truncated':report['truncated'] or len(plans)>MAX_BATCH,
            'scan_truncated':report['truncated'],'review':review,'candidate_count':len(edges),
            'refuted_competitors':len(rejected),'shifted_competitors':len(shifted),'corrected_competitors':len(corrected_edges),'component_plans':sum(len(p['ids'])>2 for p in selected),'combination_plans':sum(bool(p.get('combination')) for p in selected),
            'exclusions':[list(x) for x in channel_groups.exclusions(db)]}


def apply(channel_groups,config,data,now=None):
    if not isinstance(data,dict) or set(data)!={'mode','plans'} or data['mode'] not in ('batch','auto'):
        raise ValueError('Некорректная операция')
    requested=data['plans']
    if not isinstance(requested,list) or not 1<=len(requested)<=MAX_BATCH:
        raise ValueError('Выберите от 1 до 50 операций')
    if any(not isinstance(x,dict) or set(x)!={'ids','groups','keep','priority'} or
           not isinstance(x['ids'],list) or not 2<=len(x['ids'])<=MAX_COMPONENT or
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


AUTO_INTERVAL_HOURS=6


def periodic_status(channel_groups,db=None):
    if db is None:
        with channel_groups.store.db() as conn: return periodic_status(channel_groups,conn)
    row=db.execute('SELECT finished_at,payload FROM logical_auto_run WHERE id=1').fetchone()
    return {'finished_at':row[0],**json.loads(row[1])} if row else None


def periodic_attempt(channel_groups):
    with channel_groups.store.db() as db:
        row=db.execute('SELECT payload FROM logical_auto_attempt WHERE id=1').fetchone()
        return json.loads(row[0]) if row else None


def record_periodic_attempt(channel_groups,attempt):
    with channel_groups.store.db() as db:
        db.execute('INSERT INTO logical_auto_attempt VALUES (1,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload',
                   (json.dumps(attempt),))


def idle_readiness(channel_groups,config,now=None):
    """Cheap preflight, not identity evidence: avoid empty idle scans and
    preserve the durable six-hour cooldown. Preview still validates every pair.
    """
    if config.get('auto_channel_merge') is not True: return 'disabled'
    now=(now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    sources=config.get('sources',{})
    if not all(sources.get(s,{}).get('enabled') for s in ('yandex','tricolor')):
        return 'source_scope'
    with channel_groups.store.db() as db:
        previous=periodic_status(channel_groups,db)
        if previous and now<datetime.fromisoformat(previous['finished_at'])+timedelta(hours=AUTO_INTERVAL_HOURS):
            return 'cooldown'
        for source in ('yandex','tricolor'):
            cfg=sources[source]
            cutoff=(now-timedelta(hours=int(cfg['interval_hours']))).isoformat()
            found=db.execute("""SELECT 1 FROM schedule_updates u JOIN channels c ON c.id=u.channel
                WHERE c.source=? AND u.cache_scope=? AND u.updated_at BETWEEN ? AND ?
                AND u.day BETWEEN ? AND ? GROUP BY u.channel HAVING COUNT(*)>=2 LIMIT 1""",
                (source,collection_scope(cfg),cutoff,now.isoformat(),
                 (now.date()-timedelta(days=3)).isoformat(),(now.date()+timedelta(days=2)).isoformat())).fetchone()
            if not found: return 'no_fresh_data'
    return 'ready'


class PeriodicCancelled(Exception):
    pass


def run_periodic(channel_groups,config,now=None,*,cancelled=lambda:False):
    """One bounded batch per six hours, after collection or from idle scheduler.
    No source requests; no batch writes if disabled, too soon or cancelled.
    All decisions and the durable last-run marker share one transaction.
    """
    if config.get('auto_channel_merge') is not True: return {'status':'disabled'}
    if cancelled(): return {'status':'cancelled'}
    now=(now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    try:
        with channel_groups.store.db() as db:
            db.execute('PRAGMA foreign_keys=ON')
            db.execute('BEGIN IMMEDIATE')
            previous=periodic_status(channel_groups,db)
            if previous and now<datetime.fromisoformat(previous['finished_at'])+timedelta(hours=AUTO_INTERVAL_HOURS):
                return {'status':'cooldown'}
            report=preview(channel_groups,config,now,db=db,record=True)
            selected=[p for p in report['plans'] if p['auto']]
            for p in selected:
                if cancelled(): raise PeriodicCancelled()
                channel_groups._merge(db,{k:p[k] for k in ('groups','keep','priority')},'auto')
            if cancelled(): raise PeriodicCancelled()
            result={'status':'completed','merged':len(selected),
                    'extensions':sum(p['extension'] for p in selected),
                    'review':sum(not p['auto'] for p in report['plans'])+len(report['review']),
                    'truncated':report['truncated'],'new_observations':report['new_observations'],'blockers':report['blockers']}
            cumulative=dict((previous or {}).get('cumulative') or {'since':now.isoformat(),'runs':0,'merged':0,'extensions':0,'new_observations':0})
            cumulative['runs']+=1
            for key in ('merged','extensions','new_observations'):
                cumulative[key]+=result[key]
            result['cumulative']=cumulative
            db.execute('INSERT INTO logical_auto_run VALUES (1,?,?) ON CONFLICT(id) DO UPDATE SET finished_at=excluded.finished_at,payload=excluded.payload',
                       (now.isoformat(),json.dumps(result)))
            return result
    except PeriodicCancelled:
        return {'status':'cancelled'}
