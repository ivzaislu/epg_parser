"""Manual logical-channel profiles, independent of uploaded playlists.

Reuse the playlist EPG snapshot, routing, coverage and serializer; keep
selection and external IDs private to each profile, never invent a M3U.
"""
import json
import uuid
import re
import unicodedata
from collections import Counter,defaultdict
from core.channel_groups import clean,key,Conflict
from core.channel_time_versions import compatible
from core.group_guard import holds
from core.iptv_epg import PlaylistEPG,DEFAULT_ARCHIVE,DEFAULT_FORWARD

MAX_PROFILES=20
MAX_CHANNELS=500
MAX_PATH_ALIASES=50


def profile_slug(name):
    """Readable, single URL segment. Reserve the legacy UUID namespace."""
    value=unicodedata.normalize('NFKC',name).casefold()
    value=''.join(c if c.isalnum() else '-' for c in value)
    value=re.sub('-+','-',value).strip('-')[:80].rstrip('-') or 'profile'
    if re.fullmatch('[0-9a-f]{32}',value): value='profile-'+value
    return value


def safe_group(g,held):
    return bool(g and g['id'] not in held and g['members']
                and not any(m.get('missing') or m.get('time_offset_minutes') for m in g['members'])
                and compatible(g['members']))


def member_ids(g):
    return sorted(m['id'] for m in g['members'])


class StandaloneEPG(PlaylistEPG):
    def __init__(self,matches):
        self.matches=matches
        self.store=matches.store
        with self.store.db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS standalone_epg_profiles(
                id TEXT PRIMARY KEY,name TEXT NOT NULL,archive_days INTEGER NOT NULL,
                forward_days INTEGER NOT NULL,revision INTEGER NOT NULL,entries TEXT NOT NULL)""")
            db.execute('BEGIN IMMEDIATE')
            db.execute("""CREATE TABLE IF NOT EXISTS standalone_epg_paths(
                path TEXT PRIMARY KEY,profile_id TEXT NOT NULL REFERENCES standalone_epg_profiles(id) ON DELETE CASCADE,
                current INTEGER NOT NULL CHECK(current IN (0,1)))""")
            db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS standalone_epg_current_path
                ON standalone_epg_paths(profile_id) WHERE current=1""")
            # Existing profiles may have identical display names. Assign
            # deterministic suffixes once, without touching UUIDs or selections.
            for pid,name in db.execute("""SELECT p.id,p.name FROM standalone_epg_profiles p
                WHERE NOT EXISTS (SELECT 1 FROM standalone_epg_paths a WHERE a.profile_id=p.id AND a.current=1)
                ORDER BY p.id""").fetchall():
                root=profile_slug(name); path=root; suffix=2
                while db.execute('SELECT 1 FROM standalone_epg_paths WHERE path=?',(path,)).fetchone():
                    path=root+'-'+str(suffix);suffix+=1
                self._claim_path(db,pid,path)

    @staticmethod
    def _claim_path(db,pid,path):
        owner=db.execute('SELECT profile_id FROM standalone_epg_paths WHERE path=?',(path,)).fetchone()
        if owner and owner[0]!=pid:
            raise Conflict('Адрес профиля уже занят: '+path)
        if not owner and db.execute('SELECT COUNT(*) FROM standalone_epg_paths WHERE profile_id=?',(pid,)).fetchone()[0]>=MAX_PATH_ALIASES:
            raise ValueError('Достигнут предел сохранённых адресов профиля')
        db.execute('UPDATE standalone_epg_paths SET current=0 WHERE profile_id=?',(pid,))
        db.execute("""INSERT INTO standalone_epg_paths(path,profile_id,current) VALUES (?,?,1)
            ON CONFLICT(path) DO UPDATE SET current=1""",(path,pid))

    @staticmethod
    def _slug(db,pid):
        row=db.execute('SELECT path FROM standalone_epg_paths WHERE profile_id=? AND current=1',(pid,)).fetchone()
        if not row: raise KeyError('Профиль не найден')
        return row[0]

    @staticmethod
    def _resolve(db,value):
        if db.execute('SELECT 1 FROM standalone_epg_profiles WHERE id=?',(value,)).fetchone():
            return value
        row=db.execute('SELECT profile_id FROM standalone_epg_paths WHERE path=?',(value,)).fetchone()
        if not row: raise KeyError('Профиль не найден')
        return row[0]

    def list(self):
        with self.store.db() as db:
            return [{'id':pid,'name':name,'revision':rev,'channels':len(json.loads(entries)),'slug':slug}
                    for pid,name,rev,entries,slug in db.execute("""SELECT p.id,p.name,p.revision,p.entries,a.path
                        FROM standalone_epg_profiles p JOIN standalone_epg_paths a ON a.profile_id=p.id AND a.current=1
                        ORDER BY p.name,p.id""")]

    def _get(self,db,pid):
        row=db.execute('SELECT name,archive_days,forward_days,revision,entries FROM standalone_epg_profiles WHERE id=?',(pid,)).fetchone()
        if not row: raise KeyError('Профиль не найден')
        return row[0],row[1],row[2],row[3],json.loads(row[4])

    def options(self,db,pid,config):
        _,past,future,rev,_=self._get(db,pid)
        return dict(archive_days=past,forward_days=future,revision=rev,
                    effective_archive_days=min(past,int(config.get('archive_days',7))))

    def create(self,name):
        name=clean(name,120)
        pid=uuid.uuid4().hex
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT COUNT(*) FROM standalone_epg_profiles').fetchone()[0]>=MAX_PROFILES:
                raise ValueError('Не более 20 самостоятельных профилей')
            db.execute('INSERT INTO standalone_epg_profiles VALUES (?,?,?,?,?,?)',
                       (pid,name,DEFAULT_ARCHIVE,DEFAULT_FORWARD,1,'[]'))
            slug=profile_slug(name)
            self._claim_path(db,pid,slug)
        return {'id':pid,'name':name,'revision':1,'slug':slug}

    def update(self,pid,data,config):
        if (not isinstance(data,dict) or set(data)!={'name','archive_days','forward_days','revision','entries'}
                or any(type(data[k]) is not int for k in ('archive_days','forward_days','revision'))
                or not 0<=data['archive_days']<=30 or not 0<=data['forward_days']<=14
                or not isinstance(data['entries'],list) or len(data['entries'])>MAX_CHANNELS):
            raise ValueError('Архив 0–30, вперёд 0–14 дней, до 500 каналов')
        name=clean(data['name'],120)
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            old_name,_,_,rev,old=self._get(db,pid)
            if rev!=data['revision']: raise Conflict('Профиль изменился. Обновите список.')
            groups={g['id']:g for g in self.matches.groups._list(db)}
            held=holds(db); previous={r['group_id']:r for r in old}; entries=[]; gids=set(); ids=set()
            for item in data['entries']:
                if (not isinstance(item,dict) or set(item)!={'group_id','output_id','revision'}
                        or not isinstance(item['group_id'],str) or not item['group_id']
                        or (item['revision'] is not None and type(item['revision']) is not int)):
                    raise ValueError('Некорректная запись профиля')
                gid=item['group_id']; oid=clean(item['output_id'],200)
                if gid in gids or key(oid) in ids: raise ValueError('Повтор канала или выходного ID')
                g=groups.get(gid)
                if item['revision'] is None:
                    if gid not in previous: raise Conflict('Новый канал требует подтверждения')
                    saved=previous[gid]
                    members=saved['members']; label=saved['name']
                else:
                    if not safe_group(g,held) or g['revision']!=item['revision']:
                        raise Conflict('Канал изменился или под защитой: '+gid)
                    members=member_ids(g); label=g['name']
                entries.append({'group_id':gid,'output_id':oid,'members':members,'name':label})
                gids.add(gid);ids.add(key(oid))
            if profile_slug(old_name)!=profile_slug(name):
                self._claim_path(db,pid,profile_slug(name))
            slug=self._slug(db,pid)
            db.execute('UPDATE standalone_epg_profiles SET name=?,archive_days=?,forward_days=?,revision=?,entries=? WHERE id=?',
                       (name,data['archive_days'],data['forward_days'],rev+1,json.dumps(entries,ensure_ascii=False),pid))
        return {'id':pid,'revision':rev+1,'slug':slug}

    def delete(self,pid,revision):
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if self._get(db,pid)[3]!=revision: raise Conflict('Профиль изменился. Обновите список.')
            db.execute('DELETE FROM standalone_epg_paths WHERE profile_id=?',(pid,))
            db.execute('DELETE FROM standalone_epg_profiles WHERE id=?',(pid,))
        return {'deleted':True}

    def plan(self,db,pid,config,known):
        pid=self._resolve(db,pid)
        name,_,_,_,entries=self._get(db,pid)
        groups={g['id']:g for g in self.matches.groups._list(db)}
        held=holds(db)
        active={s for s in known if config.get('sources',{}).get(s,{}).get('enabled')}
        excluded=set()
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='channel_regions'").fetchone():
            excluded={'yandex.'+cid for cid,payload in db.execute('SELECT channel,payload FROM channel_regions')
                      if json.loads(payload).get('excluded')}
        rows=[]; mapping=defaultdict(list); relevant=set()
        for i,e in enumerate(entries,1):
            gid=e['group_id']; g=groups.get(gid); target=None; status='stale'
            label=g['name'] if g else e['name']
            if g and gid in held: status='held'
            elif safe_group(g,held) and member_ids(g)==e['members']:
                target=next((m['id'] for m in g['members'] if m['source'] in active and m['id'] not in excluded),None)
                status='ready' if target else 'source_disabled'
            if status=='ready':
                relevant.update(member_ids(g))
                mapping[target].append((e['output_id'],[label]))
            rows.append(dict(index=i,group_id=gid,output_id=e['output_id'],source_id=target,
                             primary_id=g['primary'] if g else None,name=label,names=[label],name_fallback=False,
                             status=status,group_revision=g['revision'] if g else None))
        report=dict(id=pid,name=name,slug=self._slug(db,pid),options=self.options(db,pid,config),rows=rows,
                    counts=dict(Counter(r['status'] for r in rows)),
                    channels=sum(r['status']=='ready' for r in rows),name_fallback=0)
        return report,dict(mapping),relevant
