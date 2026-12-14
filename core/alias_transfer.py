"""Portable, additive alias library transfer. No channel creation or regrouping."""
import csv
import hashlib
import io
import json
from collections import Counter,defaultdict
from datetime import datetime
from core.channel_groups import clean,key,Conflict
from core.channel_duplicates import normalized
from core.channel_time_versions import compatible
from core.group_guard import holds

MAX_BYTES=4*1024*1024
MAX_ROWS=20000
FIELDS=('group_id','members','kind','status','value','provenance','raw_id','rejected_at')
SCHEMA='modular-epg-aliases-v1'


def dump(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'))


def csv_escape(value):
    # Reversible spreadsheet-safe convention, including literal apostrophes.
    return "'"+value if value.startswith(("'","=","+","-","@","\t","\r","\n")) else value


def csv_unescape(value):
    return value[1:] if value.startswith("'") and csv_escape(value[1:])==value else value


def export(channel_groups,fmt):
    with channel_groups.store.db() as db:
        db.execute('BEGIN')
        groups=channel_groups._list(db)
        refusals=channel_groups._alias_rejections(db)
        rows=[]
        for g in groups:
            gid=g['id']; members=sorted(m['id'] for m in g['members'])
            metadata=channel_groups._alias_metadata(db,gid)
            for kind,values in (('name',g['aliases']),('tvg_id',g['tvg_ids'])):
                for value in values:
                    rows.append(dict(group_id=gid,members=members,kind=kind,status='accepted',value=value,
                                     provenance=metadata[kind][key(value)],raw_id='',rejected_at=None))
            for rid in members:
                for r in refusals.get(rid,[]):
                    rows.append(dict(group_id=gid,members=members,kind=r['kind'],status='rejected',value=r['value'],
                                     provenance=[],raw_id=rid,rejected_at=r['rejected_at']))
    if fmt=='json': return dump({'schema':SCHEMA,'rows':rows})
    if fmt!='csv': raise ValueError('Формат JSON или CSV')
    out=io.StringIO(newline='')
    writer=csv.DictWriter(out,fieldnames=FIELDS);writer.writeheader()
    for r in rows:
        writer.writerow({k:csv_escape(dump(v) if k in ('members','provenance') else v or '') for k,v in r.items()})
    return out.getvalue()


def stamp(value):
    if value is None: return None
    if not isinstance(value,str) or len(value)>64: raise ValueError('Некорректная дата')
    dt=datetime.fromisoformat(value)
    if dt.tzinfo is None or dt.utcoffset() is None: raise ValueError('Дата без часового пояса')
    return value


def id_list(values):
    if not isinstance(values,list) or not 1<=len(values)<=50: raise ValueError('Некорректный состав группы')
    result=sorted(clean(v,512) for v in values)
    if len(set(result))!=len(result): raise ValueError('Повторяющийся ID')
    return result


def parse(payload,fmt):
    if not isinstance(payload,bytes) or len(payload)>MAX_BYTES: raise ValueError('Файл больше 4 МиБ')
    text=payload.decode('utf-8-sig')
    if fmt=='json':
        data=json.loads(text)
        if not isinstance(data,dict) or set(data)!={'schema','rows'} or data['schema']!=SCHEMA:
            raise ValueError('Неизвестный формат библиотеки')
        rows=data['rows']
    elif fmt=='csv':
        reader=csv.DictReader(io.StringIO(text,newline=''),strict=True)
        if reader.fieldnames!=list(FIELDS): raise ValueError('Некорректные столбцы CSV')
        rows=[]
        for row in reader:
            if len(rows)>=MAX_ROWS or set(row)!=set(FIELDS) or any(v is None for v in row.values()):
                raise ValueError('Некорректная строка CSV или превышен лимит')
            row={k:csv_unescape(v) for k,v in row.items()}
            row['members']=json.loads(row['members']);row['provenance']=json.loads(row['provenance'])
            row['rejected_at']=row['rejected_at'] or None
            rows.append(row)
    else: raise ValueError('Формат JSON или CSV')
    if not isinstance(rows,list) or len(rows)>MAX_ROWS: raise ValueError('Не более 20000 записей')
    result=[]
    for r in rows:
        if not isinstance(r,dict) or set(r)!=set(FIELDS): raise ValueError('Некорректная запись')
        gid=clean(r['group_id'],512);members=id_list(r['members']);value=clean(r['value'],160)
        kind=r['kind'];status=r['status'];raw_id=clean(r['raw_id'],512,empty=True)
        if kind not in ('name','tvg_id') or status not in ('accepted','rejected'): raise ValueError('Некорректный тип алиаса')
        provenance=r['provenance'];date=stamp(r['rejected_at'])
        if not isinstance(provenance,list) or len(provenance)>500: raise ValueError('Некорректное происхождение')
        checked=[]
        for p in provenance:
            if not isinstance(p,dict) or set(p)!={'origin','owner','raw_ids','added_at','last_seen_at'}:
                raise ValueError('Некорректное происхождение')
            if p['origin'] not in ('legacy','manual','provider','merge','import','iptv'): raise ValueError('Неизвестное происхождение')
            checked.append(dict(origin=p['origin'],owner=clean(p['owner'],512),
                                raw_ids=id_list(p['raw_ids']) if p['raw_ids']!=[] else [],
                                added_at=stamp(p['added_at']),last_seen_at=stamp(p['last_seen_at'])))
        if status=='rejected':
            if raw_id not in members or checked or date is None: raise ValueError('Некорректный отказ')
        elif raw_id or date is not None: raise ValueError('Некорректный принятый алиас')
        result.append(dict(group_id=gid,members=members,kind=kind,status=status,value=value,
                           provenance=checked,raw_id=raw_id,rejected_at=date))
    return result


def plan(channel_groups,db,rows,reserved_sources):
    raw=channel_groups._raw(db)
    groups={g['id']:g for g in channel_groups._list(db,raw)}
    held=holds(db);refusals=channel_groups._alias_rejections(db)
    names=defaultdict(set);ids=defaultdict(set)
    prefixes={key(s)+'.' for s in reserved_sources}|{key(m['source'])+'.' for m in raw.values()}|{'tv.'}
    internal={key(v) for v in set(raw)|set(groups)}
    for gid,g in groups.items():
        for v in [g['name'],*g['aliases'],*(m['name'] for m in g['members'] if not m.get('missing'))]:
            names[normalized(v)].add(gid)
        for v in g['tvg_ids']: ids[key(v)].add(gid)
    incoming_names=defaultdict(set);incoming_ids=defaultdict(set)
    accepted=set();rejected=set()
    for r in rows:
        gid=r['group_id'];kind=r['kind'];n=key(r['value'])
        g=groups.get(gid)
        if not g or sorted(m['id'] for m in g['members'])!=r['members']: continue
        if r['status']=='accepted':
            accepted.add((gid,kind,n))
            (incoming_names if kind=='name' else incoming_ids)[normalized(r['value']) if kind=='name' else n].add(gid)
        else: rejected.add((gid,kind,n))
    seen=set();decisions=[];pending=defaultdict(list)
    for i,r in enumerate(rows):
        gid=r['group_id'];g=groups.get(gid);kind=r['kind'];value=r['value'];n=key(value)
        identity=(gid,kind,n,r['status'],r['raw_id'])
        decision=dict(row=i+1,group_id=gid,kind=kind,value=value,status=r['status'],revision=g['revision'] if g else None)
        code='new'
        if identity in seen: code='duplicate'
        elif not g: code='unknown_channel'
        elif sorted(m['id'] for m in g['members'])!=r['members']: code='changed_members'
        elif not g['members'] or any(m.get('missing') for m in g['members']): code='missing_member'
        else:
            field='aliases' if kind=='name' else 'tvg_ids'
            existing={key(v) for v in g[field]}
            denied={(x['kind'],x['normalized']) for m in g['members'] for x in refusals.get(m['id'],[])}
            if r['status']=='accepted':
                if n in existing: code='known'
                elif (kind,n) in denied or (gid,kind,n) in rejected: code='rejected'
                elif gid in held or not compatible(g['members']): code='protected_group'
                elif kind=='name' and (names[normalized(value)]|incoming_names[normalized(value)])-{gid}: code='name_conflict'
                elif kind=='tvg_id' and (n in internal or any(n.startswith(p) for p in prefixes)): code='internal_id'
                elif kind=='tvg_id' and (ids[n]|incoming_ids[n])-{gid}: code='id_conflict'
                elif len(existing)>=50: code='limit'
            else:
                if any(x['kind']==kind and x['normalized']==n for x in refusals.get(r['raw_id'],[])): code='known'
                elif n in existing or (gid,kind,n) in accepted: code='accepted_conflict'
        seen.add(identity);decision['result']=code;decisions.append(decision)
        if code=='new' and r['status']=='accepted': pending[(gid,kind)].append(i)
    for (gid,kind),indices in pending.items():
        field='aliases' if kind=='name' else 'tvg_ids'
        if len(groups[gid][field])+len(indices)>50:
            for i in indices: decisions[i]['result']='limit'
    counts=dict(Counter(d['result'] for d in decisions))
    token=hashlib.sha256(dump([rows,decisions]).encode('utf-8')).hexdigest()
    return {'token':token,'counts':counts,'rows':decisions,'total':len(rows),'applicable':counts.get('new',0)}


def transfer(channel_groups,payload,fmt,reserved_sources=(),*,token=None):
    rows=parse(payload,fmt)
    with channel_groups.store.db() as db:
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('BEGIN' if token is None else 'BEGIN IMMEDIATE')
        result=plan(channel_groups,db,rows,reserved_sources)
        if token is None: return result
        if token!=result['token']: raise Conflict('Библиотека изменилась. Повторите предварительную проверку.')
        groups={g['id']:g for g in channel_groups._list(db)}
        changed=set()
        for r,d in zip(rows,result['rows']):
            if d['result']!='new': continue
            gid=r['group_id'];g=groups[gid]
            if gid not in changed:
                if g['revision']==0:
                    db.execute('INSERT INTO logical_channels VALUES (?,?,?,?)',(gid,g['custom_name'],g['primary'],1))
                    db.execute('INSERT INTO logical_members(raw_id,logical_id) VALUES (?,?)',(g['primary'],gid))
                else: db.execute('UPDATE logical_channels SET revision=revision+1 WHERE id=?',(gid,))
                changed.add(gid)
            kind=r['kind'];value=r['value']
            if r['status']=='rejected':
                db.execute('INSERT INTO logical_alias_rejections VALUES (?,?,?,?,?)',
                           (r['raw_id'],kind,key(value),value,r['rejected_at']))
            else:
                provenance=r['provenance']+[channel_groups.alias_provenance('import',gid)]
                channel_groups._write_aliases(db,gid,[value] if kind=='name' else [],
                                              [value] if kind=='tvg_id' else [],
                                              metadata={kind:{key(value):provenance}})
        return {**result,'applied':result['applicable'],'changed_channels':len(changed)}
