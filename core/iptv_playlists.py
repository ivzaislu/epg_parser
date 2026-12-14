"""Local extended M3U library. URLs and directives are opaque data, never executed."""
import hashlib
import re
import uuid
from collections import Counter
from datetime import datetime, timezone
from core.channel_groups import clean, Conflict
from core.profile_paths import available_path

MAX_BYTES=4*1024*1024
MAX_ENTRIES=10000
MAX_PLAYLISTS=20
MAX_TOTAL_BYTES=40*1024*1024
ATTR=re.compile(r'([A-Za-z0-9_-]+)\s*=\s*(?:"([^"]*)"|([^"\s]+))')
SCHEME=re.compile(r'^([A-Za-z][A-Za-z0-9+.-]*):')
DURATION=re.compile(r'^[+-]?\d+(?:\.\d+)?(?=\s|$)')


def parse_extinf(line,number):
    body=line.split(':',1)[1]
    quoted=False
    comma=None
    for i,c in enumerate(body):
        if c=='"': quoted=not quoted
        elif c==',' and not quoted:
            comma=i
            break
    if comma is None:
        raise ValueError(f'Некорректный EXTINF, строка {number}')
    head,title=body[:comma].strip(),body[comma+1:].strip()
    duration=DURATION.match(head)
    if not duration:
        raise ValueError(f'Некорректная длительность EXTINF, строка {number}')
    attrs={}; rest=head[duration.end():].strip()
    while rest:
        m=ATTR.match(rest)
        if not m:
            raise ValueError(f'Некорректный атрибут EXTINF, строка {number}')
        key=m[1].lower()
        if key in attrs:
            raise ValueError(f'Повтор атрибута EXTINF, строка {number}')
        attrs[key]=m[2] if m[2] is not None else m[3]
        rest=rest[m.end():].strip()
    return {'title':title,'attrs':attrs,'line':number}


def parse(payload):
    if not isinstance(payload,bytes) or not payload or len(payload)>MAX_BYTES:
        raise ValueError('Файл должен быть от 1 байта до 4 МиБ')
    try:
        lines=payload.decode('utf-8-sig').splitlines()
    except UnicodeDecodeError:
        raise ValueError('Ожидается UTF-8 (M3U/M3U8)') from None
    nonempty=[i for i,line in enumerate(lines) if line.strip()]
    if not nonempty or not re.match(r'^#EXTM3U(?:\s|$)',lines[nonempty[0]].strip(),re.I):
        raise ValueError('Ожидается IPTV-плейлист с заголовком #EXTM3U')
    header=lines[nonempty[0]].strip()
    header_shift=next((m[2] if m[2] is not None else m[3] for m in ATTR.finditer(header) if m[1].lower()=='tvg-shift'),'')
    rows=[]; pending=None; group=''; warnings=Counter()
    for i in range(nonempty[0]+1,len(lines)):
        line=lines[i].strip(); number=i+1
        if not line: continue
        if len(line)>65536 or any(ord(c)<32 and c!='\t' for c in line):
            raise ValueError(f'Недопустимая строка {number}')
        upper=line.upper()
        if upper.startswith('#EXT-X-'):
            raise ValueError('Это HLS-манифест потока, а не список IPTV-каналов')
        if upper.startswith('#EXTINF:'):
            if pending is not None:
                raise ValueError(f'Нет адреса потока после EXTINF, строка {pending["line"]}')
            pending=parse_extinf(line,number);group=''
            continue
        if upper.startswith('#EXTGRP:'):
            group=line.split(':',1)[1].strip()
            continue
        if line.startswith('#'): continue
        if len(rows)>=MAX_ENTRIES: raise ValueError('Не более 10000 записей')
        entry=pending or {'title':'','attrs':{},'line':number}
        attrs=entry['attrs']; flags=[]
        def field(value):
            if len(value)>512 or any(not c.isprintable() for c in value):
                if 'invalid_metadata' not in flags: flags.append('invalid_metadata')
                return ''
            return value
        title=field(entry['title'])
        name=field(attrs.get('tvg-name',''))
        tvg_id=field(attrs.get('tvg-id',''))
        category=field(attrs.get('group-title','') or group)
        shift=field(attrs.get('tvg-shift',header_shift))
        scheme=SCHEME.match(line)
        transport=scheme[1].lower() if scheme and len(scheme[1])<=16 else ''
        if not title and not name: flags.append('missing_name')
        if not tvg_id: flags.append('missing_id')
        if not scheme: flags.append('relative_address')
        if any(c.isspace() for c in line): flags.append('address_whitespace')
        warnings.update(flags)
        rows.append({'index':len(rows)+1,'line':entry['line'],'url_line':number,
                     'title':title,'tvg_name':name,'tvg_id':tvg_id,'group':category,
                     'tvg_shift':shift,'has_logo':bool(attrs.get('tvg-logo')),
                     'transport':transport,'warnings':flags})
        pending=None;group=''
    if pending is not None:
        raise ValueError(f'Нет адреса потока после EXTINF, строка {pending["line"]}')
    if not rows: raise ValueError('В плейлисте нет записей')
    return {'token':hashlib.sha256(payload).hexdigest(),'count':len(rows),
            'groups':len({r['group'] for r in rows if r['group']}),
            'warnings':dict(warnings),'entries':rows}


class PlaylistLibrary:
    def __init__(self,store):
        self.store=store
        with store.db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS iptv_playlists(
                id TEXT PRIMARY KEY, name TEXT NOT NULL, created_at TEXT NOT NULL,
                digest TEXT NOT NULL UNIQUE, content BLOB NOT NULL,
                entry_count INTEGER NOT NULL, group_count INTEGER NOT NULL)""")
            db.execute('BEGIN IMMEDIATE')
            db.execute("""CREATE TABLE IF NOT EXISTS iptv_profile_paths(
                path TEXT PRIMARY KEY,profile_id TEXT NOT NULL UNIQUE REFERENCES iptv_playlists(id) ON DELETE CASCADE)""")
            for pid,name in db.execute("""SELECT p.id,p.name FROM iptv_playlists p
                WHERE NOT EXISTS (SELECT 1 FROM iptv_profile_paths a WHERE a.profile_id=p.id)
                ORDER BY p.created_at,p.id""").fetchall():
                db.execute('INSERT INTO iptv_profile_paths VALUES (?,?)',(available_path(db,name),pid))

    @staticmethod
    def resolve_path(db,path):
        row=db.execute('SELECT profile_id FROM iptv_profile_paths WHERE path=?',(path,)).fetchone()
        if not row: raise KeyError('Профиль не найден')
        return row[0]

    def slug(self,pid):
        with self.store.db() as db:
            row=db.execute('SELECT path FROM iptv_profile_paths WHERE profile_id=?',(pid,)).fetchone()
            if not row: raise KeyError('Профиль не найден')
            return row[0]

    def list(self):
        with self.store.db() as db:
            return [dict(id=i,name=n,created_at=d,count=c,groups=g,bytes=b,slug=slug)
                    for i,n,d,c,g,b,slug in db.execute("""SELECT p.id,p.name,p.created_at,p.entry_count,p.group_count,length(p.content),a.path
                        FROM iptv_playlists p JOIN iptv_profile_paths a ON a.profile_id=p.id ORDER BY p.created_at DESC,p.id""")]

    def save(self,name,payload,token):
        name=clean(name,120)
        result=parse(payload)
        if token!=result['token']: raise Conflict('Файл изменился. Повторите проверку.')
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT 1 FROM iptv_playlists WHERE digest=?',(token,)).fetchone():
                raise Conflict('Этот файл уже есть в библиотеке')
            count,total=db.execute('SELECT COUNT(*),COALESCE(SUM(length(content)),0) FROM iptv_playlists').fetchone()
            if count>=MAX_PLAYLISTS or total+len(payload)>MAX_TOTAL_BYTES:
                raise Conflict('Лимит библиотеки: 20 плейлистов и 40 МиБ')
            pid=uuid.uuid4().hex;stamp=datetime.now(timezone.utc).isoformat()
            db.execute('INSERT INTO iptv_playlists VALUES (?,?,?,?,?,?,?)',
                       (pid,name,stamp,token,payload,result['count'],result['groups']))
            slug=available_path(db,name)
            db.execute('INSERT INTO iptv_profile_paths VALUES (?,?)',(slug,pid))
        return {'id':pid,'name':name,'created_at':stamp,'count':result['count'],
                'groups':result['groups'],'bytes':len(payload),'slug':slug}

    def _get(self,pid):
        with self.store.db() as db:
            row=db.execute('SELECT name,created_at,content FROM iptv_playlists WHERE id=?',(pid,)).fetchone()
        if not row: raise KeyError('Плейлист не найден')
        return row

    def detail(self,pid):
        name,stamp,payload=self._get(pid)
        return {'id':pid,'name':name,'created_at':stamp,**parse(payload)}

    def original(self,pid):
        return self._get(pid)[2]

    def delete(self,pid):
        with self.store.db() as db:
            db.execute('PRAGMA foreign_keys=ON')
            db.execute('BEGIN IMMEDIATE')
            if not db.execute('DELETE FROM iptv_playlists WHERE id=?',(pid,)).rowcount:
                raise KeyError('Плейлист не найден')
        return {'deleted':pid}
