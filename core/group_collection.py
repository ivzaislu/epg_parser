"""Conservative, opt-in collection delegation for confirmed channel groups.

Independent reserves can be omitted even when exported if group routing is
active; otherwise the legacy exclusion rule applies. A higher-priority enabled, non-blocked member must cover the
entire requested horizon in the same timezone, with fresh scoped data.
No synthetic updates, writes, or network calls are made here.
"""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from core.progress import collection_scope, effective_scope
from core.export_selection import included
from core.group_routing import routing_enabled
from core.group_guard import verification_due
from core.channel_time_versions import compatible


def active(config,known_sources):
    return {s for s in known_sources if config.get('sources',{}).get(s,{}).get('enabled')}


class GroupCollection:
    def __init__(self,groups,config,known_sources,selection,held=()):
        self.config=config
        self.enabled=active(config,known_sources)
        self.selection=selection
        self.routing=routing_enabled(config)
        self.higher={}
        for group in groups:
            members=group['members']
            if len(members)<2 or group.get('id') in held or not compatible(members): continue
            for index,member in enumerate(members):
                if index and not member.get('missing'):
                    self.higher[member['id']]=[
                        m for m in members[:index] if not m.get('missing')]

    def order_sources(self,names):
        """Stable ordering of due sources; cycles retain their original order.
        Never add an otherwise unscheduled source or bypass recovery.
        """
        remaining=list(dict.fromkeys(names))
        dependencies={s:set() for s in remaining}
        for reserve,higher in self.higher.items():
            source=reserve.split('.',1)[0]
            if source not in dependencies: continue
            for member in higher:
                other=member['source']
                if other in dependencies and other!=source:
                    dependencies[source].add(other)
        ordered=[]
        while remaining:
            ready=next((s for s in remaining if not dependencies[s].intersection(remaining)),None)
            if ready is None:
                ordered.extend(remaining)
                break
            ordered.append(ready)
            remaining.remove(ready)
        return ordered

    def delegations(self,source,candidates,assignments,recovery,fresh_snapshot,now=None,*,verification_updates=None,protected=()):
        """Return {reserve local ID: covering raw ID}; leave all other candidates.
        Freshness is checked against both configured intervals. Same local date
        does not mean same broadcast window in different timezones.
        """
        now=now or datetime.now(timezone.utc)
        cfg=self.config['sources'][source]
        snapshots={}
        result={}
        self.verification_ids=set()
        for ch in candidates:
            cid=source+'.'+ch.id
            if cid not in self.higher or (not self.routing and (cid in protected or included(cid,source,self.enabled,self.selection))):
                continue
            own_assignment=assignments.get(ch.id,{}) if source=='yandex' else {}
            if own_assignment.get('excluded'): continue
            own=effective_scope(cfg,own_assignment)
            if verification_updates is not None and verification_due(verification_updates,cid,collection_scope(own),now):
                self.verification_ids.add(ch.id)
                continue
            try:
                local_day=now.astimezone(ZoneInfo(own['timezone'])).date()
                days={(local_day+timedelta(days=i)).isoformat() for i in range(-1,int(cfg['days_forward']))}
            except (ValueError,TypeError,KeyError): continue
            if not days: continue
            for member in self.higher[cid]:
                other=member['source']
                if other not in self.enabled or other in recovery: continue
                other_cfg=self.config['sources'][other]
                # Yandex has per-channel regional assignments. Other sources
                # use their configured timezone and collection scope.
                assignment=assignments.get(member['id'].split('.',1)[1],{}) if other=='yandex' else {}
                if assignment.get('excluded'): continue
                local=effective_scope(other_cfg,assignment)
                if local['timezone']!=own['timezone']: continue
                if other==source and collection_scope(local)!=collection_scope(own): continue
                # With read-time routing, the physical source need not be
                # exported under its own ID. Otherwise retain legacy behavior.
                if not self.routing and not included(member['id'],other,self.enabled,self.selection): continue
                cutoff=(now-timedelta(hours=min(int(cfg['interval_hours']),int(other_cfg['interval_hours'])))).isoformat()
                if other not in snapshots:
                    snapshots[other]=fresh_snapshot(other,other_cfg,now=now)
                stamps=snapshots[other].get((member['id'],collection_scope(local)),{})
                if all(day in stamps and cutoff<=stamps[day]<=now.isoformat() for day in days):
                    result[ch.id]=member['id']
                    break
        return result
