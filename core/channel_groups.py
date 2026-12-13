"""Independent user-owned channel identities. Raw schedules and IDs are untouched.

Unconfigured channels are virtual singletons. Only explicit edits write rows.
The schema supports multiple members; membership editing and routing are later
stages. This release intentionally does not alter collection or XMLTV output.
"""
import unicodedata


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
                ON logical_aliases(normalized) WHERE kind='tvg_id';''')

    @staticmethod
    def _raw(db):
        return {r[0]:{'id':r[0],'source':r[1],'name':r[2],
                      'logo':r[3],'name_verified':bool(r[4])}
                for r in db.execute('SELECT id,source,name,logo,name_verified FROM channels ORDER BY id')}

    @staticmethod
    def _view(group_id,custom,primary,revision,members,aliases):
        original=next((m for m in members if m['id']==primary),None)
        return {'id':group_id,'custom_name':custom,
                'name':custom or (original['name'] if original else primary),
                'primary':primary,'revision':revision,'members':members,
                'aliases':aliases.get('name',[]),'tvg_ids':aliases.get('tvg_id',[])}

    def _list(self,db,raw=None):
        if raw is None: raw=self._raw(db)
        grouped={}; assigned=set()
        for rid,gid in db.execute('SELECT raw_id,logical_id FROM logical_members ORDER BY raw_id'):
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
        if not isinstance(data,dict) or set(data)!={'name','aliases','tvg_ids','revision'}:
            raise ValueError('Некорректные поля редактора')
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
                db.execute('INSERT INTO logical_members VALUES (?,?)',(group['primary'],group_id))
            else:
                db.execute('UPDATE logical_channels SET custom_name=?,revision=revision+1 WHERE id=?',(name,group_id))
            db.execute('DELETE FROM logical_aliases WHERE logical_id=?',(group_id,))
            db.executemany('INSERT INTO logical_aliases VALUES (?,?,?,?)',
                           [(group_id,kind,value,key(value)) for kind,values in
                            (('name',aliases),('tvg_id',tvg_ids)) for value in values])
            return next(r for r in self._list(db,raw) if r['id']==group_id)
