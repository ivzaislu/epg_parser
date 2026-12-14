"""Central name/playlist-ID review and atomic application of source-name aliases.

A name is a search hint, never a unique playlist ID. Suggested names are
verified provider names only; conflicting owners and held groups are excluded.
No changes to raw schedules or export.
"""
import json
from collections import defaultdict
from core.channel_groups import key,clean,clean_list,Conflict
from core.group_guard import holds

MAX_BATCH=100


def inspect(channel_groups,db):
    groups=channel_groups._list(db)
    held=holds(db)
    owners=defaultdict(set)
    labels=defaultdict(set)
    for g in groups:
        for name in [g['name'],*g['aliases'],*(m['name'] for m in g['members'] if not m.get('missing'))]:
            if name:
                owners[key(name)].add(g['id'])
                labels[key(name)].add(name)
    rows=[]
    for g in groups:
        gid=g['id']
        known={key(v) for v in [g['name'],*g['aliases']]}
        proposals={}
        for m in g['members']:
            if m.get('missing') or not m.get('name_verified'): continue
            try: value=clean(m['name'],160)
            except ValueError: continue
            k=key(value)
            if k in known: continue
            if k not in proposals:
                proposals[k]={'value':value,'raw_ids':[],'conflicts':sorted(owners[k]-{gid})}
            proposals[k]['raw_ids'].append(m['id'])
        safe=[p for p in proposals.values() if not p['conflicts'] and gid not in held]
        # Never offer a batch that exceeds the existing per-channel limit.
        capacity=max(0,50-len(g['aliases']))
        safe=safe[:capacity]
        metadata=channel_groups._alias_metadata(db,gid)
        records=[{'kind':kind,'value':value,'status':'accepted','scope':'global',
                  'provenance':metadata[kind][key(value)]}
                 for kind,values in (('name',g['aliases']),('tvg_id',g['tvg_ids'])) for value in values]
        rows.append({'id':gid,'name':g['name'],'revision':g['revision'],'alias_records':records,
                     'aliases':g['aliases'],'tvg_ids':g['tvg_ids'],'held':gid in held,
                     'members':[{'id':m['id'],'name':m['name'],'verified':m['name_verified']} for m in g['members']],
                     'suggestions':safe,
                     'blocked':[p for p in proposals.values() if p not in safe],
                     'conflicts':[{'value':v,'owners':sorted(owners[key(v)]-{gid})}
                                  for v in g['aliases'] if owners[key(v)]-{gid}]})
    conflicts=[{'value':sorted(labels[k])[0],'names':sorted(labels[k]),'owners':sorted(ids)}
               for k,ids in owners.items() if len(ids)>1]
    conflicts.sort(key=lambda c:(key(c['value']),c['owners']))
    rows.sort(key=lambda r:(not bool(r['suggestions']),not bool(r['conflicts']),key(r['name']),r['id']))
    return {'channels':rows,'conflicts':conflicts,'counts':{
        'channels':len(rows),'names':sum(len(r['aliases']) for r in rows),
        'tvg_ids':sum(len(r['tvg_ids']) for r in rows),
        'suggestions':sum(len(r['suggestions']) for r in rows),
        'suggestion_channels':sum(bool(r['suggestions']) for r in rows),
        'conflicts':len(conflicts)}}


def report(channel_groups):
    with channel_groups.store.db() as db:
        db.execute('BEGIN')
        return inspect(channel_groups,db)


def apply(channel_groups,data):
    if not isinstance(data,dict) or set(data)!={'channels'}:
        raise ValueError('Некорректный пакет алиасов')
    requested=data['channels']
    if not isinstance(requested,list) or not 1<=len(requested)<=MAX_BATCH:
        raise ValueError('Выберите от 1 до 100 телеканалов')
    ids=set()
    for r in requested:
        if (not isinstance(r,dict) or set(r)!={'id','revision','names'} or
            not isinstance(r['id'],str) or type(r['revision']) is not int or r['revision']<0):
            raise ValueError('Некорректная запись')
        if r['id'] in ids: raise ValueError('Повторяющийся телеканал')
        ids.add(r['id'])
        if not clean_list(r['names']): raise ValueError('Нет выбранных имён')
    with channel_groups.store.db() as db:
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('BEGIN IMMEDIATE')
        rows={r['id']:r for r in inspect(channel_groups,db)['channels']}
        groups={g['id']:g for g in channel_groups._list(db)}
        validated=[]
        for r in requested:
            row=rows.get(r['id'])
            if not row or row['revision']!=r['revision']:
                raise Conflict('Список изменился. Обновите предложения.')
            by_name={p['value']:p for p in row['suggestions']}
            if any(v not in by_name for v in r['names']):
                raise Conflict('Предложение изменилось или конфликтует. Обновите список.')
            validated.append((groups[r['id']],[by_name[v] for v in r['names']]))
        total=0
        for g,proposals in validated:
            gid=g['id']
            if g['revision']==0:
                db.execute('INSERT INTO logical_channels VALUES (?,?,?,?)',(gid,g['custom_name'],g['primary'],1))
                db.execute('INSERT INTO logical_members(raw_id,logical_id) VALUES (?,?)',(g['primary'],gid))
            else:
                db.execute('UPDATE logical_channels SET revision=revision+1 WHERE id=?',(gid,))
            metadata={'name':{key(p['value']):[channel_groups.alias_provenance('provider',gid,p['raw_ids'])]
                              for p in proposals}}
            channel_groups._write_aliases(db,gid,[p['value'] for p in proposals],[],metadata=metadata)
            # For old groups use existing member provenance so a later split
            # does not turn restored provider names into unrelated aliases.
            if len(g['members'])>1:
                for p in proposals:
                    rid=p['raw_ids'][0]
                    profile=db.execute('SELECT generated_aliases FROM logical_member_profiles WHERE logical_id=? AND raw_id=?',(gid,rid)).fetchone()
                    if profile:
                        generated=json.loads(profile[0])
                        if key(p['value']) not in {key(v) for v in generated}:
                            generated.append(p['value'])
                            db.execute('UPDATE logical_member_profiles SET generated_aliases=? WHERE logical_id=? AND raw_id=?',
                                       (json.dumps(generated,ensure_ascii=False),gid,rid))
            total+=len(proposals)
        return {'channels':len(validated),'added':total}
