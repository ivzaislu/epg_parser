"""Read-only reusable channel identity lookup; names suggest, IDs identify.

No fuzzy identity decisions, no network requests and no writes. Build one
index per consistent read transaction and reuse it for playlist rows later.
"""
from collections import defaultdict
from core.channel_groups import key,clean
from core.channel_duplicates import normalized,quality_base,name_family
from core.channel_time_versions import shift,compatible
from core.group_guard import holds

MAX_RESULTS=50


class ChannelIndex:
    def __init__(self,channel_groups,db):
        self.groups={g['id']:g for g in channel_groups._list(db)}
        self.held=holds(db)
        self.ids=defaultdict(list)
        self.names=defaultdict(list)
        self.quality=defaultdict(list)
        self.families=defaultdict(list)
        self.denied={}
        rejected=channel_groups._alias_rejections(db)
        for gid,g in self.groups.items():
            members=g['members']
            self.denied[gid]={ (r['kind'],key(r['value'])) for m in members for r in rejected.get(m['id'],[]) }
            # Preserve exact raw IDs; external tvg-id uses existing library key.
            self.ids[key(gid)].append((gid,'logical_id',gid))
            for m in members:
                self.ids[key(m['id'])].append((gid,'raw_id',m['id']))
            for value in g['tvg_ids']:
                self.ids[key(value)].append((gid,'tvg_id',value))
            primary=next((m for m in members if m['id']==g['primary']),{})
            labels=[(g['name'],'canonical',bool(g['custom_name'] or primary.get('name_verified')))]
            labels.extend((v,'alias',True) for v in g['aliases'])
            labels.extend((m['name'],'provider',bool(m.get('name_verified'))) for m in members if not m.get('missing'))
            for value,kind,verified in labels:
                if not value.strip(): continue
                row=(gid,kind,value,verified)
                n=normalized(value)
                self.names[n].append(row)
                self.quality[quality_base(n)].append(row)
                self.families[name_family(n)].append(row)

    def lookup(self,name='',tvg_id=''):
        name=clean(name,160,empty=True)
        tvg_id=clean(tvg_id,160,empty=True)
        if not name and not tvg_id: raise ValueError('Укажите название или ID')
        found=defaultdict(list)
        id_hits=set()
        for gid,kind,value in self.ids.get(key(tvg_id),[]) if tvg_id else []:
            # Raw and logical IDs must be exact, unlike library tvg-id aliases.
            if kind!='tvg_id' and value!=tvg_id: continue
            id_hits.add(gid)
            found[gid].append({'field':'tvg_id','kind':kind,'value':value,'level':'id','verified':True})
        if name:
            n=normalized(name)
            for level,rows in (('exact',self.names.get(n,[])),
                               ('quality',self.quality.get(quality_base(n),[])),
                               ('family',self.families.get(name_family(n),[]))):
                for gid,kind,value,verified in rows:
                    if level!='exact' and any(r['field']=='name' and r['value']==value and r['kind']==kind for r in found[gid]): continue
                    # A rejected provider name can explain a blocked candidate,
                    # but must never become positive matching evidence.
                    denied=any(k=='name' and normalized(v)==n for k,v in self.denied[gid])
                    row={'field':'name','kind':kind,'value':value,'level':level,'verified':verified and not denied}
                    if row not in found[gid]: found[gid].append(row)
        candidates=[]
        requested_shift=shift(name) if name else None
        for gid,reasons in found.items():
            g=self.groups[gid]
            members=g['members']
            blockers=[]
            if gid in self.held: blockers.append('held')
            if not members or any(m.get('missing') for m in members): blockers.append('missing_member')
            if not compatible(members): blockers.append('incompatible_version')
            if any(m.get('time_offset_minutes') for m in members): blockers.append('time_correction')
            if requested_shift is not None and (len(requested_shift)>1 or any(shift(m['name'])!=requested_shift for m in members)):
                blockers.append('shift_version')
            if name and any(k=='name' and normalized(v)==normalized(name) for k,v in self.denied[gid]):
                blockers.append('rejected_name')
            if tvg_id and ('tvg_id',key(tvg_id)) in self.denied[gid]: blockers.append('rejected_id')
            rank=min({'id':0,'exact':1,'quality':2,'family':3}[r['level']] for r in reasons)
            candidates.append({'id':gid,'name':g['name'],'revision':g['revision'],'primary':g['primary'],
                               'rank':rank,'reasons':reasons,'blockers':blockers})
        candidates.sort(key=lambda c:(c['rank'],bool(c['blockers']),c['id']))
        exact={c['id'] for c in candidates if any(r['level']=='exact' and r['field']=='name' for r in c['reasons'])}
        verified={c['id'] for c in candidates if any(r['level']=='exact' and r['verified'] for r in c['reasons'])}
        status='not_found'; selected=None
        if id_hits:
            if len(id_hits)!=1: status='ambiguous'
            else:
                gid=next(iter(id_hits)); c=next(c for c in candidates if c['id']==gid)
                # If an explicit name exists, require independent compatible
                # evidence in that same group; never ignore disagreement.
                if name and (gid not in exact or exact-{gid}): status='id_name_conflict'
                elif c['blockers']: status='blocked'
                elif name and gid not in verified: status='review'
                else: status='matched_id'; selected=gid
        elif candidates:
            viable=[c for c in candidates if not c['blockers']]
            if not viable: status='blocked'
            elif len(candidates)>1: status='ambiguous'
            elif viable[0]['id'] in verified: status='suggested'; selected=viable[0]['id']
            else: status='review'
        # Only an uncontradicted stored ID permits automatic assignment.
        # Unique name suggestions require confirmation, even with no rivals.
        return {'name':name,'tvg_id':tvg_id,'status':status,'selected':selected,
                'automatic':status=='matched_id','candidate_count':len(candidates),
                'truncated':len(candidates)>MAX_RESULTS,'candidates':candidates[:MAX_RESULTS]}


def lookup(channel_groups,name='',tvg_id=''):
    with channel_groups.store.db() as db:
        db.execute('BEGIN')
        return ChannelIndex(channel_groups,db).lookup(name,tvg_id)
