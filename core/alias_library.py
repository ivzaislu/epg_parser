"""Central name/playlist-ID review and atomic application of source-name aliases.

A name is a search hint, never a unique playlist ID. Suggested names are
verified provider names only; conflicting owners and held groups are excluded.
No changes to raw schedules or export.
"""
import json
from collections import defaultdict
from core.channel_groups import key,clean,clean_list,Conflict
from core.group_guard import holds
from core.channel_time_versions import compatible
from core.channel_duplicates import normalized

MAX_BATCH=100


def inspect(channel_groups,db):
    groups=channel_groups._list(db)
    held=holds(db)
    rejected=channel_groups._alias_rejections(db)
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
        refusals=[r for m in g['members'] for r in rejected.get(m['id'],[])]
        denied={r['normalized'] for r in refusals if r['kind']=='name'}
        incompatible=not compatible(g['members']) or any(m.get('missing') for m in g['members'])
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
        for k,p in proposals.items():
            p['rejected']=k in denied
        safe=[p for p in proposals.values() if not p['conflicts'] and not p['rejected']
              and gid not in held and not incompatible]
        # Never offer a batch that exceeds the existing per-channel limit.
        capacity=max(0,50-len(g['aliases']))
        safe=safe[:capacity]
        metadata=channel_groups._alias_metadata(db,gid)
        records=[{'kind':kind,'value':value,'status':'accepted','scope':'global',
                  'provenance':metadata[kind][key(value)]}
                 for kind,values in (('name',g['aliases']),('tvg_id',g['tvg_ids'])) for value in values]
        rows.append({'id':gid,'name':g['name'],'revision':g['revision'],'alias_records':records,
                     'aliases':g['aliases'],'tvg_ids':g['tvg_ids'],'held':gid in held,
                     'incompatible':incompatible,'rejected':refusals,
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
        'conflicts':len(conflicts),'rejected':sum(len({(v['kind'],v['normalized']) for v in r['rejected']}) for r in rows)}}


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
        return _apply_validated(channel_groups,db,validated)


def _apply_validated(channel_groups,db,validated):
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

def accumulate(channel_groups,config,*,cancelled=lambda:False):
    """Opt-in, bounded local enrichment of established groups only."""
    empty={'channels':0,'added':0}
    if config.get('auto_channel_aliases') is not True or cancelled(): return empty
    # Avoid a write transaction on idle checks with no eligible proposals.
    def eligible(row):
        return len(row['members'])>1 and row['suggestions'] and all(
            m['id'].split('.',1)[0] in ('yandex','tricolor') for m in row['members'])
    with channel_groups.store.db() as db:
        db.execute('BEGIN')
        if not any(eligible(r) for r in inspect(channel_groups,db)['channels']): return empty
    with channel_groups.store.db() as db:
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('BEGIN IMMEDIATE')
        if cancelled(): return empty
        rows=[r for r in inspect(channel_groups,db)['channels'] if eligible(r)][:MAX_BATCH]
        groups={g['id']:g for g in channel_groups._list(db)}
        result=_apply_validated(channel_groups,db,[(groups[r['id']],r['suggestions']) for r in rows])
        if cancelled():
            db.rollback()
            return empty
        return result


def reject(channel_groups,data):
    if (not isinstance(data,dict) or set(data)!={'id','revision','value','kind','rejected'}
            or not isinstance(data['id'],str) or type(data['revision']) is not int
            or data['kind'] not in ('name','tvg_id') or type(data['rejected']) is not bool):
        raise ValueError('Некорректное отклонение алиаса')
    value=clean(data['value'],160)
    norm=key(value); gid=data['id']; kind=data['kind']
    with channel_groups.store.db() as db:
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('BEGIN IMMEDIATE')
        row=next((r for r in inspect(channel_groups,db)['channels'] if r['id']==gid),None)
        if not row or row['revision']!=data['revision']:
            raise Conflict('Список изменился. Обновите предложения.')
        if data['rejected']:
            if kind!='name' or norm not in {key(p['value']) for p in row['suggestions']+row['blocked']}:
                raise Conflict('Можно отклонить только текущее предложение; принятые имена удаляются в редакторе.')
        elif not any(r['kind']==kind and r['normalized']==norm for r in row['rejected']):
            raise Conflict('Отклонение уже изменилось.')
        ids=[m['id'] for m in row['members']]
        channel_groups._set_alias_rejections(db,ids,kind,[value],data['rejected'])
        if row['revision']==0:
            db.execute('INSERT INTO logical_channels VALUES (?,?,?,?)',(gid,'',gid,1))
            db.execute('INSERT INTO logical_members(raw_id,logical_id) VALUES (?,?)',(gid,gid))
        else:
            db.execute('UPDATE logical_channels SET revision=revision+1 WHERE id=?',(gid,))
        return {'id':gid,'rejected':data['rejected']}


def edit_batch(channel_groups,data,reserved_sources=(),*,preview=False):
    """Atomic alias-only edits. Existing ambiguous names can be retained or
    removed; new ambiguous names and implicit transfers are not accepted."""
    if not isinstance(data,dict) or set(data)!={'channels'}:
        raise ValueError('Некорректный пакет редактирования')
    requested=data['channels']
    if not isinstance(requested,list) or not 1<=len(requested)<=MAX_BATCH:
        raise ValueError('Выберите от 1 до 100 телеканалов')
    changes={}
    for row in requested:
        if (not isinstance(row,dict) or set(row)!={'id','revision','aliases','tvg_ids'}
                or not isinstance(row['id'],str) or type(row['revision']) is not int or row['revision']<0
                or row['id'] in changes):
            raise ValueError('Некорректная запись или повторяющийся ID')
        changes[row['id']]={'revision':row['revision'],'aliases':clean_list(row['aliases']),
                            'tvg_ids':clean_list(row['tvg_ids'])}
    with channel_groups.store.db() as db:
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('BEGIN' if preview else 'BEGIN IMMEDIATE')
        raw=channel_groups._raw(db)
        groups={g['id']:g for g in channel_groups._list(db,raw)}
        held=holds(db)
        prefixes={key(s)+'.' for s in reserved_sources}|{key(m['source'])+'.' for m in raw.values()}|{'tv.'}
        internal={key(v) for v in set(raw)|set(groups)}
        names=defaultdict(set); tvg=defaultdict(set)
        old_tvg=defaultdict(set)
        for gid,g in groups.items():
            final=changes.get(gid,g)
            for value in [g['name'],*final['aliases'],*(m['name'] for m in g['members'] if not m.get('missing'))]:
                if value.strip(): names[normalized(value)].add(gid)
            for value in final['tvg_ids']: tvg[key(value)].add(gid)
            for value in g['tvg_ids']: old_tvg[key(value)].add(gid)
        rows=[]
        for gid,row in changes.items():
            g=groups.get(gid)
            if not g or g['revision']!=row['revision']:
                raise Conflict('Запись изменилась: '+gid+'. Обновите библиотеку.')
            additions={}; removals={}
            for field in ('aliases','tvg_ids'):
                before={key(v):v for v in g[field]}; after={key(v):v for v in row[field]}
                additions[field]=[v for k,v in after.items() if k not in before]
                removals[field]=[v for k,v in before.items() if k not in after]
            if any(additions.values()) and (gid in held or not compatible(g['members']) or any(m.get('missing') for m in g['members'])):
                raise Conflict('Нельзя добавлять алиасы в защищённую или неполную группу: '+gid)
            for value in additions['aliases']:
                rivals=names[normalized(value)]-{gid}
                if rivals: raise Conflict('Имя «'+value+'» используется: '+', '.join(sorted(rivals)))
            for value in additions['tvg_ids']:
                n=key(value)
                if n in internal or any(n.startswith(p) for p in prefixes):
                    raise Conflict('Алиас tvg-id пересекается с внутренним ID: '+value)
                rivals=(tvg[n]|old_tvg[n])-{gid}
                if rivals: raise Conflict('Алиас tvg-id уже принадлежит: '+', '.join(sorted(rivals)))
            changed=any(row[f]!=g[f] for f in ('aliases','tvg_ids'))
            rows.append({'id':gid,'name':g['name'],'revision':g['revision'],'added':additions,'removed':removals,'changed':changed})
        if not preview:
            for summary in rows:
                if not summary['changed']: continue
                gid=summary['id']; g=groups[gid]; row=changes[gid]
                if g['revision']==0:
                    db.execute('INSERT INTO logical_channels VALUES (?,?,?,?)',(gid,g['custom_name'],g['primary'],1))
                    db.execute('INSERT INTO logical_members(raw_id,logical_id) VALUES (?,?)',(g['primary'],gid))
                else:
                    db.execute('UPDATE logical_channels SET revision=revision+1 WHERE id=?',(gid,))
                channel_groups._replace_aliases(db,g,row['aliases'],row['tvg_ids'])
        return {'preview':preview,'channels':rows,'changed':sum(r['changed'] for r in rows),
                'added':sum(len(v) for r in rows for v in r['added'].values()),
                'removed':sum(len(v) for r in rows for v in r['removed'].values())}
