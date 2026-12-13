"""Persistent catalogue snapshots, separate from programme storage and quality metrics."""
import json,re
from dataclasses import asdict,replace
from datetime import datetime,timezone
from pathlib import Path
from core.models import Channel
from core.progress import collection_scope
from core.images import image_url

MAX_CHANNELS=10000
MAX_BYTES=2*1024*1024

def validate_rows(rows, normalizer=None, imported=False):
    if not isinstance(rows,list) or not 1<=len(rows)<=MAX_CHANNELS:
        raise ValueError('Каталог должен содержать от 1 до 10000 каналов')
    result={}
    for raw in rows:
        if isinstance(raw,Channel):
            row=raw
        elif isinstance(raw,dict):
            row=Channel(raw.get('id'),raw.get('name'),raw.get('url',''),raw.get('logo',''),raw.get('name_verified',False))
        else:
            raise ValueError('Некорректная запись канала')
        if not isinstance(row.id,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}',row.id):
            raise ValueError('Некорректный ID канала')
        if not isinstance(row.name,str) or not row.name.strip() or len(row.name)>300:
            raise ValueError('Некорректное название канала')
        if not isinstance(row.url,str) or len(row.url)>1024:
            raise ValueError('Некорректная ссылка канала')
        if type(row.name_verified) is not bool:
            raise ValueError('Некорректный признак имени')
        row=replace(row,name=row.name.strip(),logo='' if imported else image_url(row.logo),
                    name_verified=False if imported else row.name_verified)
        if normalizer:
            row=normalizer(row)
        if row.id in result:
            raise ValueError('Повторяющийся ID: '+row.id)
        result[row.id]=row
    return list(result.values())

def bundled_snapshot(module,cfg):
    """Optional source catalogue snapshot shipped with a trusted module."""
    path=Path(module.__file__).with_name('channels.json')
    if not path.is_file():
        return None
    data=json.loads(path.read_text(encoding='utf-8'))
    if data.get('kind')!='catalogue':
        return None
    if data.get('schema')!=1:
        raise ValueError('Unsupported bundled catalogue schema')
    if data.get('scope')!=json.loads(collection_scope(cfg)):
        return None
    return data

def bundled_channels(module,cfg):
    data=bundled_snapshot(module,cfg)
    return data['channels'] if data is not None else None

class Catalogues:
    def __init__(self,store):
        self.store=store
        with store.db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS module_catalogues (
                source TEXT NOT NULL, scope TEXT NOT NULL, updated_at TEXT NOT NULL,
                origin TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(source,scope))""")

    def get(self,name,cfg):
        scope=collection_scope(cfg)
        with self.store.db() as db:
            row=db.execute('SELECT updated_at,origin,payload FROM module_catalogues WHERE source=? AND scope=?',(name,scope)).fetchone()
        return {'schema':1,'source':name,'scope':json.loads(scope),
                'updated_at':row[0] if row else None,'origin':row[1] if row else None,
                'channels':json.loads(row[2]) if row else []}

    def enrich(self,name,rows):
        """Read channel-level metadata already collected by this source.
        Keep catalogue membership and URLs unchanged; match stable IDs, never names.
        This is a read-through view, so collection and picon jobs need no extra writes.
        """
        if not rows: return []
        rows=validate_rows(rows)
        prefix=name+'.'
        with self.store.db() as db:
            known={cid[len(prefix):]:(title,logo,verified)
                   for cid,title,logo,verified in db.execute(
                       'SELECT id,name,logo,name_verified FROM channels WHERE source=?',(name,))
                   if cid.startswith(prefix)}
        result=[]
        for ch in rows:
            meta=known.get(ch.id)
            if meta:
                title,logo,verified=meta
                if verified and isinstance(title,str) and title.strip() and len(title)<=300:
                    ch=replace(ch,name=title.strip(),name_verified=True)
                logo=image_url(logo)
                if logo: ch=replace(ch,logo=logo)
            result.append(ch)
        return result

    def save(self,name,cfg,rows,origin='discovery',normalizer=None,*,merge=False,seed=None):
        # Validate new observations first; empty/invalid responses never replace old data.
        rows=validate_rows(rows,normalizer,imported=origin=='import')
        scope=collection_scope(cfg)
        stamp=datetime.now(timezone.utc).isoformat()
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if merge:
                old=db.execute('SELECT payload FROM module_catalogues WHERE source=? AND scope=?',(name,scope)).fetchone()
                previous=json.loads(old[0]) if old else (seed or [])
                by_id={ch.id:ch for ch in validate_rows(previous,normalizer)} if previous else {}
                for ch in rows:
                    prior=by_id.get(ch.id)
                    if prior:
                        if prior.name_verified and not ch.name_verified:
                            ch=replace(ch,name=prior.name,name_verified=True)
                        if not ch.logo and prior.logo:
                            ch=replace(ch,logo=prior.logo)
                    by_id[ch.id]=ch
                rows=validate_rows(list(by_id.values()),normalizer)
            payload=json.dumps([asdict(ch) for ch in rows],ensure_ascii=False)
            if len(payload.encode('utf-8'))>MAX_BYTES: raise ValueError('Каталог слишком большой')
            db.execute('INSERT OR REPLACE INTO module_catalogues VALUES (?,?,?,?,?)',
                       (name,scope,stamp,origin,payload))
        return rows

    def candidates(self,name,cfg,source,normalizer=None,refresh=False,seed=None):
        if not refresh:
            saved=self.get(name,cfg)
            if saved['channels']:
                rows=validate_rows(saved['channels'],normalizer)
                source.candidate_count=len(rows)
                return rows
            if seed is not None:
                rows=self.save(name,cfg,seed,'bundled',normalizer)
                source.candidate_count=len(rows)
                return rows
        rows=self.save(name,cfg,list(source.collection_candidates()),'discovery',normalizer,merge=True,seed=seed)
        source.candidate_count=len(rows)
        return rows

    def import_snapshot(self,name,cfg,value,normalizer):
        if (not isinstance(value,dict) or value.get('schema')!=1 or value.get('source')!=name
                or value.get('scope')!=json.loads(collection_scope(cfg))):
            raise ValueError('Каталог относится к другому источнику, региону или часовому поясу')
        return self.save(name,cfg,value.get('channels'),'import',normalizer)
