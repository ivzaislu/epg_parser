"""Read-only measured merge benefits; never equate queue entries to HTTP calls."""
from datetime import datetime,timedelta,timezone
from core.auto_merge import periodic_status
from core.group_audit import saved_report
from core.group_guard import holds
from core.group_routing import GroupRouter,routing_enabled
from core.export_selection import current_selection,included
from core.quality_history import totals as quality_totals


def report(groups,config,known_sources,now=None):
    now=(now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    known=set(known_sources)
    enabled={s for s in known if config.get('sources',{}).get(s,{}).get('enabled')}
    selection=current_selection(config,known)
    with groups.store.db() as db:
        db.execute('BEGIN')
        logical=[g for g in groups._list(db) if len(g['members'])>1]
        held=holds(db)
        history={mode:{'operations':n,'undone':undone} for mode,n,undone in db.execute(
            'SELECT mode,COUNT(*),COUNT(undone_at) FROM logical_merge_log GROUP BY mode')}
        collection={}
        for source,n,first,last,dn,dtotal,ln,ltotal,cn,ctotal in db.execute("""
            SELECT source,COUNT(*),MIN(finished_at),MAX(finished_at),
            COUNT(json_extract(payload,'$.delegated_channels')),SUM(json_extract(payload,'$.delegated_channels')),
            COUNT(json_extract(payload,'$.delegated_within_limit')),SUM(json_extract(payload,'$.delegated_within_limit')),
            COUNT(json_extract(payload,'$.schedule_calls')),SUM(json_extract(payload,'$.schedule_calls'))
            FROM source_runs GROUP BY source"""):
            collection[source]={'retained_runs':n,'first_run':first,'last_run':last,
                                'delegation_recorded_runs':dn,'delegated_candidates':dtotal,
                                'limit_recorded_runs':ln,'delegated_within_limit':ltotal,
                                'call_recorded_runs':cn,'schedule_calls':ctotal}
        last=periodic_status(groups,db)
        audit=saved_report(db)
        quality=quality_totals(db)
        routing={'enabled':routing_enabled(config),'sample':'today_and_tomorrow_local',
                 'channel_days':0,'from_other_id':0,'from_reserve':0,'own_unverified':0}
        if routing['enabled'] and logical:
            channels=db.execute('SELECT id,source,name,logo FROM channels ORDER BY id').fetchall()
            group_ids={m['id'] for g in logical for m in g['members']}
            targets={cid for cid,source,_,_ in channels if cid in group_ids and source in known
                     and included(cid,source,enabled,selection)}
            if targets:
                # The router only needs ID, start and broadcast day for selection.
                # Include adjacent local dates to avoid clipping either timezone.
                rows=db.execute("""SELECT p.channel,p.start,p.stop,'','','',p.day,'','','',''
                    FROM programmes p JOIN logical_members m ON m.raw_id=p.channel
                    WHERE p.day BETWEEN ? AND ? ORDER BY p.channel,p.start,p.day DESC""",
                    ((now.date()-timedelta(days=1)).isoformat(),(now.date()+timedelta(days=2)).isoformat())).fetchall()
                router=GroupRouter(groups,config,known,now,targets,measure=True)
                router(db,channels,rows)
                routing.update(router.metrics)
    return {'sampled_at':now.isoformat(),'groups':len(logical),
            'group_members':sum(len(g['members']) for g in logical),
            'held_groups':sum(g['id'] in held for g in logical),
            'merge_history':history,'collection':collection,
            'periodic_cumulative':(last or {}).get('cumulative'),
            'audit_cumulative':(audit or {}).get('cumulative'),
            'quality_history':quality,'routing':routing}
