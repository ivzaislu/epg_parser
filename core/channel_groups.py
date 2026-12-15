"""Independent user-owned channel identities. Raw schedules and IDs are untouched.

Unconfigured channels are virtual singletons. Only explicit edits write rows.
Membership and priorities are user-managed. Collection and XMLTV routing
are intentionally unchanged.
"""
import unicodedata
import json
from datetime import datetime, timezone
from itertools import combinations
from core.channel_time_versions import compatible


class Conflict(ValueError):
    """Stale revision or conflicting playlist alias."""


def key(value):
    return unicodedata.normalize('NFKC',value).casefold()


def clean(value,limit,empty=False):
    if not isinstance(value,str):
        raise ValueError('Ожидается текст')
    value=unicodedata.normalize('NFC',value.strip())
    if (not value and not empty) or len(value)>limit or any(not c.isprintable() for c in value):
        raise ValueError('Недопустимый текст или длина')
    return value


def clean_list(values):
    if not isinstance(values,list) or len(values)>50:
        raise ValueError('Не более 50 алиасов каждого типа')
    result=[]; seen=set()
    for value in values:
        value=clean(value,160)
        normalized=key(value)
        if normalized in seen:
            raise ValueError('Повторяющийся алиас: '+value)
        seen.add(normalized)
        result.append(value)
    return result


class ChannelGroups:
    def __init__(self,store):
        self.store=store
        with store.db() as db:
            db.executescript('''CREATE TABLE IF NOT EXISTS logical_channels (
                id TEXT PRIMARY KEY, custom_name TEXT NOT NULL DEFAULT '',
                primary_member TEXT NOT NULL, revision INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS logical_members (
                raw_id TEXT PRIMARY KEY, logical_id TEXT NOT NULL REFERENCES logical_channels(id) ON DELETE CASCADE);
            CREATE INDEX IF NOT EXISTS logical_members_group ON logical_members(logical_id);
            CREATE TABLE IF NOT EXISTS logical_aliases (
                logical_id TEXT NOT NULL REFERENCES logical_channels(id) ON DELETE CASCADE,
                kind TEXT NOT NULL CHECK(kind IN ('name','tvg_id')),
                value TEXT NOT NULL, normalized TEXT NOT NULL,
                PRIMARY KEY(logical_id,kind,normalized));
            CREATE UNIQUE INDEX IF NOT EXISTS logical_tvg_alias_unique
                ON logical_aliases(normalized) WHERE kind='tvg_id';
            CREATE TABLE IF NOT EXISTS logical_alias_rejections (
                raw_id TEXT NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('name','tvg_id')),
                normalized TEXT NOT NULL, value TEXT NOT NULL, rejected_at TEXT NOT NULL,
                PRIMARY KEY(raw_id,kind,normalized));
            CREATE TABLE IF NOT EXISTS logical_member_profiles (
                raw_id TEXT PRIMARY KEY, logical_id TEXT NOT NULL REFERENCES logical_channels(id) ON DELETE CASCADE,
                custom_name TEXT NOT NULL, aliases TEXT NOT NULL, tvg_ids TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS logical_merge_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT, group_id TEXT NOT NULL, revision INTEGER NOT NULL,
                mode TEXT NOT NULL, members TEXT NOT NULL, created_at TEXT NOT NULL, undone_at TEXT);
            CREATE TABLE IF NOT EXISTS logical_merge_exclusions (
                left_id TEXT NOT NULL, right_id TEXT NOT NULL, PRIMARY KEY(left_id,right_id));
            CREATE TABLE IF NOT EXISTS logical_auto_run (
                id INTEGER PRIMARY KEY CHECK(id=1), finished_at TEXT NOT NULL, payload TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS logical_auto_attempt (
                id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS logical_pair_evidence (
                left_id TEXT NOT NULL,right_id TEXT NOT NULL,signature TEXT NOT NULL,
                payload TEXT NOT NULL,updated_at TEXT NOT NULL,PRIMARY KEY(left_id,right_id));
            CREATE TABLE IF NOT EXISTS logical_group_audit (
                id INTEGER PRIMARY KEY CHECK(id=1), checked_at TEXT NOT NULL, payload TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS logical_group_holds (
                group_id TEXT PRIMARY KEY, held_at TEXT NOT NULL, reason TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS logical_quality_policy (
                group_id TEXT PRIMARY KEY REFERENCES logical_channels(id) ON DELETE CASCADE,
                enabled INTEGER NOT NULL, member_order TEXT NOT NULL, revision INTEGER NOT NULL, payload TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS logical_quality_run (
                id INTEGER PRIMARY KEY CHECK(id=1), checked_at TEXT NOT NULL, cursor TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS logical_quality_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT, group_id TEXT NOT NULL, checked_at TEXT NOT NULL,
                kind TEXT NOT NULL, status TEXT NOT NULL, reason TEXT NOT NULL, payload TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS logical_quality_history_group ON logical_quality_history(group_id,id);
            CREATE INDEX IF NOT EXISTS logical_quality_history_kind ON logical_quality_history(kind,id);
            CREATE TABLE IF NOT EXISTS logical_quality_totals (
                status TEXT PRIMARY KEY, count INTEGER NOT NULL, first_at TEXT NOT NULL, last_at TEXT NOT NULL);''')
            db.execute('BEGIN IMMEDIATE')
            if 'priority' not in {r[1] for r in db.execute('PRAGMA table_info(logical_members)')}:
                db.execute('ALTER TABLE logical_members ADD COLUMN priority INTEGER NOT NULL DEFAULT 0')
            if 'previous' not in {r[1] for r in db.execute('PRAGMA table_info(logical_merge_log)')}:
                db.execute('ALTER TABLE logical_merge_log ADD COLUMN previous TEXT')
            if 'generated_aliases' not in {r[1] for r in db.execute('PRAGMA table_info(logical_member_profiles)')}:
                db.execute("ALTER TABLE logical_member_profiles ADD COLUMN generated_aliases TEXT NOT NULL DEFAULT '[]'")

            if 'provenance' not in {r[1] for r in db.execute('PRAGMA table_info(logical_aliases)')}:
                db.execute("ALTER TABLE logical_aliases ADD COLUMN provenance TEXT NOT NULL DEFAULT '[]'")

    @staticmethod
    def _raw(db):
        return {r[0]:{'id':r[0],'source':r[1],'name':r[2],
                      'logo':r[3],'name_verified':bool(r[4]),**({'time_offset_minutes':r[5]} if r[5] else {})}
                for r in db.execute('SELECT c.id,c.source,c.name,c.logo,c.name_verified,o.minutes FROM channels c LEFT JOIN channel_time_offsets o ON o.channel=c.id ORDER BY c.id')}

    @staticmethod
    def _view(group_id,custom,primary,revision,members,aliases):
        members=sorted(members,key=lambda m:m['id']!=primary)
        original=next((m for m in members if m['id']==primary),None)
        return {'id':group_id,'custom_name':custom,
                'name':custom or (original['name'] if original else primary),
                'primary':primary,'revision':revision,'members':members,
                'aliases':aliases.get('name',[]),'tvg_ids':aliases.get('tvg_id',[])}

    def _list(self,db,raw=None):
        if raw is None: raw=self._raw(db)
        grouped={}; assigned=set()
        for rid,gid in db.execute('SELECT raw_id,logical_id FROM logical_members ORDER BY priority,raw_id'):
            assigned.add(rid)
            member=raw.get(rid,{'id':rid,'source':rid.split('.')[0],
                                'name':rid,'logo':'','name_verified':False,'missing':True})
            grouped.setdefault(gid,[]).append(member)
        aliases={}
        for gid,kind,value in db.execute('SELECT logical_id,kind,value FROM logical_aliases ORDER BY normalized'):
            aliases.setdefault(gid,{}).setdefault(kind,[]).append(value)
        result=[self._view(gid,name,primary,revision,grouped.get(gid,[]),aliases.get(gid,{}))
                for gid,name,primary,revision in db.execute(
                    'SELECT id,custom_name,primary_member,revision FROM logical_channels ORDER BY id')]
        result.extend(self._view(rid,'',rid,0,[member],{})
                      for rid,member in raw.items() if rid not in assigned)
        return result

    def all(self):
        with self.store.db() as db:
            db.execute('BEGIN')
            return self._list(db)

    def update(self,group_id,data,reserved_sources=()):
        required={'name','aliases','tvg_ids','revision'}
        if not isinstance(data,dict) or not required<=set(data) or set(data)-required-{'priority','time_offset_minutes','auto_quality'}:
            raise ValueError('Некорректные поля редактора')
        if 'auto_quality' in data and type(data['auto_quality']) is not bool:
            raise ValueError('Некорректный режим качества')
        offset=data.get('time_offset_minutes',0)
        if type(offset) is not int or not -720<=offset<=720:
            raise ValueError('Поправка времени: целое число минут от -720 до +720')
        revision=data['revision']
        if type(revision) is not int or revision<0:
            raise ValueError('Некорректная версия записи')
        name=clean(data['name'],160,empty=True)
        aliases=clean_list(data['aliases'])
        tvg_ids=clean_list(data['tvg_ids'])
        with self.store.db() as db:
            db.execute('PRAGMA foreign_keys=ON')
            db.execute('BEGIN IMMEDIATE')
            raw=self._raw(db)
            rows=self._list(db,raw)
            group=next((r for r in rows if r['id']==group_id),None)
            if group is None:
                raise KeyError(group_id)
            if revision!=group['revision']:
                raise Conflict('Запись уже изменилась. Откройте редактор заново.')
            if 'time_offset_minutes' in data:
                if (len(group['members'])!=1 or group['members'][0]['id']!=group_id
                        or group['members'][0].get('missing') or group['members'][0]['source'] not in ('yandex','tricolor')):
                    raise ValueError('Поправка доступна только для отдельного исходного канала')
                previous=group['members'][0].get('time_offset_minutes',0)
                if previous!=offset:
                    if offset:
                        db.execute('INSERT INTO channel_time_offsets VALUES (?,?) ON CONFLICT(channel) DO UPDATE SET minutes=excluded.minutes',(group_id,offset))
                    else:
                        db.execute('DELETE FROM channel_time_offsets WHERE channel=?',(group_id,))
                    db.execute('DELETE FROM logical_pair_evidence WHERE left_id=? OR right_id=?',(group_id,group_id))
            previous_order=[m['id'] for m in group['members']]
            priority=self._priority(data.get('priority',previous_order),group['members'])
            if data.get('auto_quality') and len(priority)<2:
                raise ValueError('Автоматическое качество доступно только для группы')
            prefixes={key(s)+'.' for s in reserved_sources}|{key(m['source'])+'.' for m in raw.values()}|{'tv.'}
            existing={key(rid) for rid in raw}|{key(r['id']) for r in rows}
            for alias in tvg_ids:
                normalized=key(alias)
                if normalized in existing or any(normalized.startswith(p) for p in prefixes):
                    raise Conflict('Алиас tvg-id пересекается с внутренним ID: '+alias)
                if db.execute("SELECT 1 FROM logical_aliases WHERE kind='tvg_id' AND normalized=? AND logical_id<>?",(normalized,group_id)).fetchone():
                    raise Conflict('Алиас tvg-id уже принадлежит другому каналу: '+alias)
            if revision==0:
                db.execute('INSERT INTO logical_channels VALUES (?,?,?,?)',(group_id,name,group['primary'],1))
                db.execute('INSERT INTO logical_members(raw_id,logical_id) VALUES (?,?)',(group['primary'],group_id))
            else:
                db.execute('UPDATE logical_channels SET custom_name=?,revision=revision+1 WHERE id=?',(name,group_id))
            db.execute('UPDATE logical_channels SET primary_member=? WHERE id=?',(priority[0],group_id))
            self._set_priority(db,group_id,priority)
            if len(priority)>1 and ('auto_quality' in data or priority!=previous_order):
                # Any explicit manual priority change locks the group unless
                # the user deliberately enables automatic quality again.
                from core.group_quality import policy
                enabled,state=policy(db,group)
                chosen=data.get('auto_quality',False)
                if priority!=previous_order or chosen!=enabled:
                    state={}
                else:
                    state={k:v for k,v in state.items() if k=='last_switch'}
                db.execute('''INSERT INTO logical_quality_policy(group_id,enabled,member_order,revision,payload)
                    VALUES (?,?,?,?,?) ON CONFLICT(group_id) DO UPDATE SET enabled=excluded.enabled,
                    member_order=excluded.member_order,revision=excluded.revision,payload=excluded.payload''',
                    (group_id,int(chosen),json.dumps(priority),revision+1,json.dumps(state)))
            self._replace_aliases(db,group,aliases,tvg_ids)
            if priority!=previous_order:
                from core.quality_history import record,trim
                record(db,group,priority,'manual_switch' if priority[0]!=previous_order[0] else 'manual_order',
                       'manual_priority',datetime.now(timezone.utc))
                trim(db)
            # Re-read raw member metadata after writing the offset in this transaction.
            return next(r for r in self._list(db) if r['id']==group_id)

    def _replace_aliases(self,db,group,aliases,tvg_ids):
        """Shared manual replacement; caller validates and owns transaction."""
        group_id=group['id']
        metadata=self._alias_metadata(db,group_id)
        ids=[m['id'] for m in group['members']]
        for kind,old,new in (('name',group['aliases'],aliases),('tvg_id',group['tvg_ids'],tvg_ids)):
            before={key(v):v for v in old}; after={key(v):v for v in new}
            self._set_alias_rejections(db,ids,kind,[before[k] for k in before.keys()-after.keys()],True)
            self._set_alias_rejections(db,ids,kind,[after[k] for k in after.keys()-before.keys()],False)
        db.execute('DELETE FROM logical_aliases WHERE logical_id=?',(group_id,))
        self._write_aliases(db,group_id,aliases,tvg_ids,metadata=metadata,origin='manual')

    @staticmethod
    def _priority(order,members):
        expected={m['id'] for m in members}
        if (not isinstance(order,list) or not order or
            any(not isinstance(x,str) for x in order) or
            len(order)!=len(expected) or set(order)!=expected):
            raise ValueError('Укажите порядок всех участников ровно один раз')
        return order

    @staticmethod
    def _set_priority(db,gid,order):
        db.executemany('UPDATE logical_members SET priority=? WHERE logical_id=? AND raw_id=?',
                       [(i,gid,rid) for i,rid in enumerate(order)])

    @staticmethod
    def _set_alias_rejections(db,ids,kind,values,rejected):
        if rejected:
            stamp=datetime.now(timezone.utc).isoformat()
            db.executemany('INSERT OR IGNORE INTO logical_alias_rejections VALUES (?,?,?,?,?)',
                           [(rid,kind,key(v),v,stamp) for rid in ids for v in values])
        else:
            db.executemany('DELETE FROM logical_alias_rejections WHERE raw_id=? AND kind=? AND normalized=?',
                           [(rid,kind,key(v)) for rid in ids for v in values])

    @staticmethod
    def _alias_rejections(db):
        result={}
        for rid,kind,norm,value,stamp in db.execute(
                'SELECT raw_id,kind,normalized,value,rejected_at FROM logical_alias_rejections ORDER BY raw_id,kind,normalized'):
            result.setdefault(rid,[]).append({'kind':kind,'normalized':norm,'value':value,'rejected_at':stamp,'raw_id':rid})
        return result

    @staticmethod
    def alias_provenance(origin,owner,raw_ids=()):
        # Existing records predate provenance tracking. Never invent dates.
        stamp=None if origin=='legacy' else datetime.now(timezone.utc).isoformat()
        return {'origin':origin,'owner':owner,'raw_ids':sorted(set(raw_ids)),
                'added_at':stamp,'last_seen_at':stamp if origin=='provider' else None}

    @classmethod
    def _alias_metadata(cls,db,gid):
        result={'name':{},'tvg_id':{}}
        for kind,norm,payload in db.execute(
                'SELECT kind,normalized,provenance FROM logical_aliases WHERE logical_id=?',(gid,)):
            result[kind][norm]=json.loads(payload) or [cls.alias_provenance('legacy',gid)]
        return result

    @classmethod
    def _write_aliases(cls,db,gid,aliases,tvg_ids,*,metadata=None,origin='legacy'):
        metadata=metadata or {}
        db.executemany('INSERT INTO logical_aliases(logical_id,kind,value,normalized,provenance) VALUES (?,?,?,?,?)',
                       [(gid,kind,value,key(value),json.dumps(
                           metadata.get(kind,{}).get(key(value)) or [cls.alias_provenance(origin,gid)],
                           ensure_ascii=False)) for kind,values in
                        (('name',aliases),('tvg_id',tvg_ids)) for value in values])

    @classmethod
    def _merged_metadata(cls,db,groups,generated):
        result={'name':{},'tvg_id':{}}
        for g in groups:
            gid=g['id']
            for kind,entries in cls._alias_metadata(db,gid).items():
                for norm,records in entries.items():
                    target=result[kind].setdefault(norm,[])
                    for record in records:
                        if record not in target: target.append(record)
            for value in generated.get(gid,[]):
                ids=[m['id'] for m in g['members'] if m.get('name_verified') and key(m['name'])==key(value)]
                result['name'].setdefault(key(value),[]).append(cls.alias_provenance('merge',gid,ids))
        return result

    @staticmethod
    def _split_metadata(metadata,rid):
        # Only transfer provenance belonging to the restored identity.
        # Old group-level provenance cannot establish an unknown raw owner.
        return {kind:{norm:[r for r in records if r['owner']==rid]
                      for norm,records in entries.items()}
                for kind,entries in metadata.items()}

    @staticmethod
    def _union(groups,field):
        values={}
        for g in groups:
            for value in g[field]:
                values.setdefault(key(value),value)
        return clean_list(list(values.values()))

    @classmethod
    def _merged_aliases(cls,groups,db=None):
        """Keep all explicit aliases plus distinct names of absorbed channels.
        Track generated names separately so split never invents manual aliases.
        The current group name and previously removed names are not re-added.
        """
        values={key(v):v for v in cls._union(groups,'aliases')}
        canonical=key(groups[0]['name'])
        rejected=set()
        if db is not None:
            rows=cls._alias_rejections(db)
            rejected={r['normalized'] for g in groups for m in g['members']
                      for r in rows.get(m['id'],[]) if r['kind']=='name'}
        generated={}
        for i,g in enumerate(groups):
            if i==0 and len(g['members'])>1: continue
            # Do not recreate raw aliases deliberately removed from an established group.
            names=[g['name']]+([m['name'] for m in g['members']] if len(g['members'])==1 else [])
            for name in names:
                if not name or key(name)==canonical or key(name) in values or key(name) in rejected: continue
                try: name=clean(name,160)
                except ValueError: continue
                values[key(name)]=name
                generated.setdefault(g['id'],[]).append(name)
        return clean_list(list(values.values())),generated

    def merge(self,data):
        """Merge explicitly confirmed channels/groups, preserving an anchor ID."""
        with self.store.db() as db:
            db.execute('PRAGMA foreign_keys=ON')
            db.execute('BEGIN IMMEDIATE')
            return self._merge(db,data,'manual')

    def _merge(self,db,data,mode):
        """Caller owns the write transaction, including any batch validation."""
        if not isinstance(data,dict) or set(data)!={'groups','keep','priority'}:
            raise ValueError('Некорректные поля объединения')
        selected=data['groups']; keep=data['keep']
        if not isinstance(selected,list) or not 2<=len(selected)<=50 or not isinstance(keep,str):
            raise ValueError('Выберите от 2 до 50 каналов или групп')
        if any(not isinstance(x,dict) or set(x)!={'id','revision'} or
               not isinstance(x['id'],str) or type(x['revision']) is not int or x['revision']<0
               for x in selected):
            raise ValueError('Некорректные версии каналов')
        requested={x['id']:x['revision'] for x in selected}
        if len(requested)!=len(selected) or keep not in requested:
            raise ValueError('Выберите сохраняемый ID из списка')
        raw=self._raw(db)
        rows={g['id']:g for g in self._list(db,raw)}
        if any(gid not in rows or rows[gid]['revision']!=rev for gid,rev in requested.items()):
            raise Conflict('Состав или версии каналов изменились. Обновите список.')
        groups=[rows[keep]]+[rows[gid] for gid in requested if gid!=keep]
        if not compatible([m for g in groups for m in g['members']]):
            raise Conflict('Разные обозначенные часовые версии нельзя объединить.')
        if any(m.get('time_offset_minutes') for g in groups for m in g['members']):
            raise Conflict('Канал с индивидуальной поправкой времени нельзя объединить. Сначала сбросьте поправку.')
        if any(len(g['members'])>1 for g in groups):
            if len(groups[0]['members'])<2:
                raise ValueError('При объединении групп сохраняйте ID существующей группы')
            if len(groups)==2 and len(groups[1]['members'])==1:
                return self._extend(db,groups[0],groups[1],data['priority'],mode,raw)
            return self._combine_groups(db,groups,data['priority'],mode,raw)
        if any(len(g['members'])!=1 or g['id']!=g['members'][0]['id'] or
               g['members'][0].get('missing') for g in groups):
            raise ValueError('Выберите одиночные каналы; существующую группу сначала разъедините')
        members=[g['members'][0] for g in groups]
        if any(m['source']=='demo' for m in members) and not all(m['source']=='demo' for m in members):
            raise ValueError('Демонстрационные и реальные каналы нельзя объединять')
        order=self._priority(data['priority'],members)
        aliases,generated=self._merged_aliases(groups,db)
        tvg_ids=self._union(groups,'tvg_ids')
        revision=max(requested.values())+1
        anchor=groups[0]
        metadata=self._merged_metadata(db,groups,generated)
        db.executemany('DELETE FROM logical_channels WHERE id=?',[(g['id'],) for g in groups])
        db.execute('INSERT INTO logical_channels VALUES (?,?,?,?)',(keep,anchor['name'],order[0],revision))
        db.executemany('INSERT INTO logical_members(raw_id,logical_id,priority) VALUES (?,?,?)',
                       [(rid,keep,i) for i,rid in enumerate(order)])
        db.executemany('INSERT INTO logical_member_profiles(raw_id,logical_id,custom_name,aliases,tvg_ids,generated_aliases) VALUES (?,?,?,?,?,?)',
                       [(g['id'],keep,g['custom_name'],json.dumps(g['aliases'],ensure_ascii=False),
                         json.dumps(g['tvg_ids'],ensure_ascii=False),json.dumps(generated.get(g['id'],[]),ensure_ascii=False)) for g in groups])
        self._write_aliases(db,keep,aliases,tvg_ids,metadata=metadata)
        db.execute('INSERT INTO logical_merge_log(group_id,revision,mode,members,created_at) VALUES (?,?,?,?,?)',
                   (keep,revision,mode,json.dumps(order),datetime.now(timezone.utc).isoformat()))
        return next(g for g in self._list(db,raw) if g['id']==keep)

    def _extend(self,db,group,new,order,mode,raw):
        """Append one independent member, preserving all prior group metadata."""
        gid=group['id']; rid=new['id']
        if db.execute('SELECT 1 FROM logical_group_holds WHERE group_id=?',(gid,)).fetchone():
            raise Conflict('Объединение приостановлено контролем качества')
        old_order=[m['id'] for m in group['members']]
        if (len(old_order)>=50 or len(new['members'])!=1 or
            new['members'][0]['id']!=rid or any(m.get('missing') for m in group['members']+new['members'])):
            raise ValueError('Можно добавить только один существующий одиночный канал; максимум 50 участников')
        if order!=old_order+[rid]:
            raise ValueError('При расширении сохраняется порядок существующих участников')
        members=group['members']+new['members']
        if any(m['source']=='demo' for m in members) and not all(m['source']=='demo' for m in members):
            raise ValueError('Демонстрационные и реальные каналы нельзя объединять')
        if mode!='manual' and any(tuple(sorted((m,rid))) in set(self.exclusions(db)) for m in old_order):
            raise Conflict('Пара исключена из объединения')
        aliases,generated=self._merged_aliases([group,new],db)
        tvg_ids=self._union([group,new],'tvg_ids')
        previous={'group_aliases':group['aliases'],'group_tvg_ids':group['tvg_ids'],
                  'group_metadata':self._alias_metadata(db,gid),
                  'new':{**{k:new[k] for k in ('id','custom_name','aliases','tvg_ids')},
                         'alias_metadata':self._alias_metadata(db,rid)}}
        metadata=self._merged_metadata(db,[group,new],generated)
        revision=max(group['revision'],new['revision'])+1
        db.execute('DELETE FROM logical_channels WHERE id=?',(rid,))
        db.execute('UPDATE logical_channels SET revision=? WHERE id=?',(revision,gid))
        db.execute('INSERT INTO logical_members(raw_id,logical_id,priority) VALUES (?,?,?)',
                   (rid,gid,len(old_order)))
        db.execute('INSERT INTO logical_member_profiles(raw_id,logical_id,custom_name,aliases,tvg_ids,generated_aliases) VALUES (?,?,?,?,?,?)',
                   (rid,gid,new['custom_name'],json.dumps(new['aliases'],ensure_ascii=False),
                    json.dumps(new['tvg_ids'],ensure_ascii=False),json.dumps(generated.get(rid,[]),ensure_ascii=False)))
        db.execute('DELETE FROM logical_aliases WHERE logical_id=?',(gid,))
        self._write_aliases(db,gid,aliases,tvg_ids,metadata=metadata)
        db.execute('INSERT INTO logical_merge_log(group_id,revision,mode,members,created_at,previous) VALUES (?,?,?,?,?,?)',
                   (gid,revision,'extend_'+mode,json.dumps(order),datetime.now(timezone.utc).isoformat(),
                    json.dumps(previous,ensure_ascii=False)))
        return next(g for g in self._list(db,raw) if g['id']==gid)

    def _combine_groups(self,db,groups,order,mode,raw):
        """Join established identities without flattening their undo history."""
        anchor=groups[0];gid=anchor['id']
        members=[m for g in groups for m in g['members']]
        expected=[m['id'] for m in members]
        if (len(members)>50 or any(not g['members'] or g['id'] not in {m['id'] for m in g['members']} for g in groups)
                or any(m.get('missing') for m in members)):
            raise ValueError('Нужны существующие каналы; максимум 50 участников')
        if order!=expected:
            raise ValueError('Сохраните порядок основной группы и порядок участников присоединяемых групп')
        if any(m['source']=='demo' for m in members) and not all(m['source']=='demo' for m in members):
            raise ValueError('Демонстрационные и реальные каналы нельзя объединять')
        if any(db.execute('SELECT 1 FROM logical_group_holds WHERE group_id=?',(g['id'],)).fetchone() for g in groups):
            raise Conflict('Объединение приостановлено контролем качества')
        cross={tuple(sorted((x['id'],y['id']))) for u,v in combinations(groups,2) for x in u['members'] for y in v['members']}
        if mode!='manual' and cross&set(self.exclusions(db)):
            raise Conflict('Пара исключена из объединения')
        aliases,generated=self._merged_aliases(groups,db)
        tvg_ids=self._union(groups,'tvg_ids')
        saved=[]; profiles={}
        for g in groups:
            old=[list(r) for r in db.execute('''SELECT raw_id,custom_name,aliases,tvg_ids,generated_aliases
                FROM logical_member_profiles WHERE logical_id=? ORDER BY raw_id''',(g['id'],))]
            saved.append({'id':g['id'],'custom_name':g['custom_name'],'primary':g['primary'],
                          'members':[m['id'] for m in g['members']],'aliases':g['aliases'],
                          'tvg_ids':g['tvg_ids'],'profiles':old,
                          'alias_metadata':self._alias_metadata(db,g['id'])})
            local={r[0]:[r[1],json.loads(r[2]),json.loads(r[3]),json.loads(r[4])] for r in old}
            for m in g['members']:
                local.setdefault(m['id'],['',[],[],[]])
            p=local[g['id']]
            if len(g['members'])==1:
                p[:3]=[g['custom_name'],list(g['aliases']),list(g['tvg_ids'])]
            elif g is not anchor and g['custom_name'] and g['custom_name']!=raw[g['id']]['name']:
                p[0]=g['custom_name']
            # Retain provenance for explicit aliases added after a previous
            # merge. Do not turn old generated aliases into manual ones.
            for field,index in (('aliases',1),('tvg_ids',2)):
                known={key(v) for entry in local.values() for v in entry[index]}
                if field=='aliases': known.update(key(v) for entry in local.values() for v in entry[3])
                p[index].extend(v for v in g[field] if key(v) not in known)
            known_generated={key(v) for v in p[3]}
            p[3].extend(v for v in generated.get(g['id'],[]) if key(v) not in known_generated)
            profiles.update(local)
        revision=max(g['revision'] for g in groups)+1
        metadata=self._merged_metadata(db,groups,generated)
        db.executemany('DELETE FROM logical_channels WHERE id=?',[(g['id'],) for g in groups])
        db.execute('INSERT INTO logical_channels VALUES (?,?,?,?)',(gid,anchor['name'],anchor['primary'],revision))
        db.executemany('INSERT INTO logical_members(raw_id,logical_id,priority) VALUES (?,?,?)',
                       [(rid,gid,i) for i,rid in enumerate(order)])
        db.executemany('INSERT INTO logical_member_profiles(raw_id,logical_id,custom_name,aliases,tvg_ids,generated_aliases) VALUES (?,?,?,?,?,?)',
                       [(rid,gid,p[0],*(json.dumps(v,ensure_ascii=False) for v in p[1:])) for rid,p in profiles.items()])
        self._write_aliases(db,gid,aliases,tvg_ids,metadata=metadata)
        db.execute('INSERT INTO logical_merge_log(group_id,revision,mode,members,created_at,previous) VALUES (?,?,?,?,?,?)',
                   (gid,revision,'combine_'+mode,json.dumps(order),datetime.now(timezone.utc).isoformat(),
                    json.dumps({'groups':saved},ensure_ascii=False)))
        return next(g for g in self._list(db,raw) if g['id']==gid)

    def _undo_combination(self,oid):
        with self.store.db() as db:
            db.execute('PRAGMA foreign_keys=ON')
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT group_id,revision,undone_at,previous FROM logical_merge_log WHERE id=?',(oid,)).fetchone()
            if row is None: raise KeyError(oid)
            gid,rev,undone,previous=row
            group=next((g for g in self._list(db) if g['id']==gid),None)
            if undone or not previous or not group or group['revision']!=rev:
                raise Conflict('Группа изменилась. Используйте редактор.')
            saved=json.loads(previous)['groups']
            expected=[rid for g in saved for rid in g['members']]
            if expected!=[m['id'] for m in group['members']]:
                raise Conflict('Состав группы изменился')
            hold=db.execute('SELECT held_at,reason FROM logical_group_holds WHERE group_id=?',(gid,)).fetchone()
            db.execute('DELETE FROM logical_group_holds WHERE group_id=?',(gid,))
            db.execute('DELETE FROM logical_channels WHERE id=?',(gid,))
            for g in saved:
                old=g['id']
                db.execute('INSERT INTO logical_channels VALUES (?,?,?,?)',(old,g['custom_name'],g['primary'],rev+1))
                db.executemany('INSERT INTO logical_members(raw_id,logical_id,priority) VALUES (?,?,?)',
                               [(rid,old,i) for i,rid in enumerate(g['members'])])
                db.executemany('INSERT INTO logical_member_profiles(raw_id,logical_id,custom_name,aliases,tvg_ids,generated_aliases) VALUES (?,?,?,?,?,?)',
                               [(p[0],old,*p[1:]) for p in g['profiles']])
                self._write_aliases(db,old,g['aliases'],g['tvg_ids'],metadata=g.get('alias_metadata'))
                if hold and len(g['members'])>1:
                    db.execute('INSERT INTO logical_group_holds VALUES (?,?,?)',(old,*hold))
            db.execute('UPDATE logical_merge_log SET undone_at=? WHERE id=?',(datetime.now(timezone.utc).isoformat(),oid))
            db.executemany('INSERT OR IGNORE INTO logical_merge_exclusions VALUES (?,?)',
                           {tuple(sorted((x,y))) for u,v in combinations(saved,2) for x in u['members'] for y in v['members']})
            return [g for g in self._list(db) if g['id'] in {v['id'] for v in saved}]

    def _undo_extension(self,oid):
        with self.store.db() as db:
            db.execute('PRAGMA foreign_keys=ON')
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT group_id,revision,undone_at,previous FROM logical_merge_log WHERE id=?',(oid,)).fetchone()
            if row is None: raise KeyError(oid)
            gid,rev,undone,previous=row
            group=next((g for g in self._list(db) if g['id']==gid),None)
            if undone or not previous or not group or group['revision']!=rev:
                raise Conflict('Группа изменилась. Используйте редактор.')
            saved=json.loads(previous); new=saved['new']; rid=new['id']
            if len(group['members'])<3 or group['members'][-1]['id']!=rid:
                raise Conflict('Состав группы изменился')
            revision=rev+1
            db.execute('DELETE FROM logical_aliases WHERE logical_id=?',(gid,))
            db.execute('DELETE FROM logical_member_profiles WHERE raw_id=? AND logical_id=?',(rid,gid))
            db.execute('DELETE FROM logical_members WHERE raw_id=? AND logical_id=?',(rid,gid))
            db.execute('UPDATE logical_channels SET revision=? WHERE id=?',(revision,gid))
            self._write_aliases(db,gid,saved['group_aliases'],saved['group_tvg_ids'],metadata=saved.get('group_metadata'))
            db.execute('INSERT INTO logical_channels VALUES (?,?,?,?)',(rid,new['custom_name'],rid,revision))
            db.execute('INSERT INTO logical_members(raw_id,logical_id) VALUES (?,?)',(rid,rid))
            self._write_aliases(db,rid,new['aliases'],new['tvg_ids'],metadata=new.get('alias_metadata'))
            db.execute('UPDATE logical_merge_log SET undone_at=? WHERE id=?',(datetime.now(timezone.utc).isoformat(),oid))
            # An explicitly undone extension must not be immediately re-applied.
            db.executemany('INSERT OR IGNORE INTO logical_merge_exclusions VALUES (?,?)',
                           [tuple(sorted((m['id'],rid))) for m in group['members'] if m['id']!=rid])
            return [g for g in self._list(db) if g['id'] in (gid,rid)]

    def split(self,gid,data):
        """Restore separate IDs; existing aliases return to their original owners.
        New aliases and the current group name remain with the retained ID.
        Removed aliases are not resurrected.
        """
        if not isinstance(data,dict) or set(data)!={'revision'} or type(data['revision']) is not int:
            raise ValueError('Некорректная версия записи')
        with self.store.db() as db:
            db.execute('PRAGMA foreign_keys=ON')
            db.execute('BEGIN IMMEDIATE')
            raw=self._raw(db)
            group=next((g for g in self._list(db,raw) if g['id']==gid),None)
            if group is None: raise KeyError(gid)
            if group['revision']!=data['revision']:
                raise Conflict('Группа изменилась. Обновите список.')
            ids=[m['id'] for m in group['members']]
            if len(ids)<2 or gid not in ids:
                raise ValueError('Нет группы для разъединения')
            profiles={rid:(name,json.loads(aliases),json.loads(tvg_ids))
                      for rid,name,aliases,tvg_ids in db.execute(
                          'SELECT raw_id,custom_name,aliases,tvg_ids FROM logical_member_profiles WHERE logical_id=?',(gid,))}
            generated={key(v) for row in db.execute('SELECT generated_aliases FROM logical_member_profiles WHERE logical_id=?',(gid,)) for v in json.loads(row[0])}
            allocation={rid:{'aliases':[],'tvg_ids':[]} for rid in ids}
            for field,index in [('aliases',1),('tvg_ids',2)]:
                for value in group[field]:
                    owners=[rid for rid in ids if key(value) in {key(v) for v in profiles.get(rid,('',[],[]))[index]}]
                    if not owners and field=='aliases' and key(value) in generated: continue
                    for rid in owners or [gid]:
                        allocation[rid][field].append(value)
            revision=group['revision']+1
            metadata=self._alias_metadata(db,gid)
            db.execute('DELETE FROM logical_channels WHERE id=?',(gid,))
            for rid in ids:
                original=profiles.get(rid,('',[],[]))[0]
                # Restore the original automatic-name setting when the group
                # label was not changed after merging.
                name=original
                if rid==gid:
                    merged_name=original or raw.get(rid,{}).get('name',rid)
                    name=group['custom_name']
                    if not original and name==merged_name: name=''
                db.execute('INSERT INTO logical_channels VALUES (?,?,?,?)',(rid,name,rid,revision))
                db.execute('INSERT INTO logical_members(raw_id,logical_id) VALUES (?,?)',(rid,rid))
                self._write_aliases(db,rid,allocation[rid]['aliases'],allocation[rid]['tvg_ids'],
                                    metadata=self._split_metadata(metadata,rid))
            db.execute('UPDATE logical_merge_log SET undone_at=? WHERE group_id=? AND undone_at IS NULL',
                       (datetime.now(timezone.utc).isoformat(),gid))
            db.executemany('INSERT OR IGNORE INTO logical_merge_exclusions VALUES (?,?)',combinations(sorted(ids),2))
            db.execute('DELETE FROM logical_group_holds WHERE group_id=?',(gid,))
            return [g for g in self._list(db,raw) if g['id'] in ids]

    def exclusions(self,db=None):
        if db is None:
            with self.store.db() as conn: return self.exclusions(conn)
        return [tuple(row) for row in db.execute('SELECT left_id,right_id FROM logical_merge_exclusions ORDER BY left_id,right_id')]

    def exclude(self,data):
        if not isinstance(data,dict) or set(data)!={'ids','excluded'} or type(data['excluded']) is not bool:
            raise ValueError('Некорректное исключение')
        ids=data['ids']
        if not isinstance(ids,list) or len(ids)!=2 or any(not isinstance(i,str) for i in ids) or ids[0]==ids[1]:
            raise ValueError('Укажите два исходных ID')
        a,b=sorted(ids)
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if data['excluded']:
                raw=self._raw(db)
                if a not in raw or b not in raw: raise ValueError('Исходные каналы не найдены')
                db.execute('INSERT OR IGNORE INTO logical_merge_exclusions VALUES (?,?)',(a,b))
                db.execute('DELETE FROM logical_pair_evidence WHERE left_id=? AND right_id=?',(a,b))
            else:
                db.execute('DELETE FROM logical_merge_exclusions WHERE left_id=? AND right_id=?',(a,b))
            return self.exclusions(db)

    def merge_history(self):
        with self.store.db() as db:
            db.execute('BEGIN')
            groups={g['id']:g for g in self._list(db)}
            result=[]
            for oid,gid,rev,mode,raw,created,undone in db.execute(
                'SELECT id,group_id,revision,mode,members,created_at,undone_at FROM logical_merge_log ORDER BY id DESC LIMIT 200'):
                g=groups.get(gid)
                result.append({'id':oid,'group_id':gid,'revision':rev,'mode':mode,'members':json.loads(raw),
                               'created_at':created,'undone_at':undone,
                               'can_undo':not undone and g is not None and g['revision']==rev and len(g['members'])>1})
            return result

    def undo_merge(self,oid):
        with self.store.db() as db:
            row=db.execute('SELECT group_id,revision,undone_at,previous FROM logical_merge_log WHERE id=?',(oid,)).fetchone()
        if row is None: raise KeyError(oid)
        if row[2]: raise Conflict('Объединение уже отменено')
        if row[3]:
            if 'groups' in json.loads(row[3]): return self._undo_combination(oid)
            return self._undo_extension(oid)
        # split checks the recorded revision under its own write transaction.
        return self.split(row[0],{'revision':row[1]})
