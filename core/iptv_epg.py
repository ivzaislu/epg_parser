"""Independent XMLTV view for an existing IPTV playlist. No M3U edits."""
import json
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from core.channel_groups import key, Conflict
from core.group_routing import GroupRouter, routing_enabled
from core.store import archive_cutoff, serialize_xml

DEFAULT_ARCHIVE=3
DEFAULT_FORWARD=7


def output_id(entry):
    # Preserve the client's ID verbatim. With no ID, try name matching,
    # which is supported by some but not all IPTV clients.
    return entry['tvg_id'] if entry['tvg_id'].strip() else entry['title'] or entry['tvg_name']


class PlaylistEPG:
    def __init__(self,matches):
        self.matches=matches
        self.store=matches.store
        with self.store.db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS iptv_epg_profiles(
                playlist_id TEXT PRIMARY KEY, archive_days INTEGER NOT NULL,
                forward_days INTEGER NOT NULL, revision INTEGER NOT NULL,
                FOREIGN KEY(playlist_id) REFERENCES iptv_playlists(id) ON DELETE CASCADE)""")

    def options(self,db,pid,config):
        row=db.execute('SELECT archive_days,forward_days,revision FROM iptv_epg_profiles WHERE playlist_id=?',(pid,)).fetchone()
        past,future,rev=row or (DEFAULT_ARCHIVE,DEFAULT_FORWARD,0)
        return dict(archive_days=past,forward_days=future,revision=rev,
                    effective_archive_days=min(past,int(config.get('archive_days',7))))

    def update(self,pid,data,config):
        if (not isinstance(data,dict) or set(data)!={'archive_days','forward_days','revision'}
                or any(type(v) is not int for v in data.values())
                or not 0<=data['archive_days']<=30 or not 0<=data['forward_days']<=14):
            raise ValueError('Архив 0–30, вперёд 0–14 дней')
        with self.store.db() as db:
            db.execute('PRAGMA foreign_keys=ON')
            db.execute('BEGIN IMMEDIATE')
            if not db.execute('SELECT 1 FROM iptv_playlists WHERE id=?',(pid,)).fetchone():
                raise KeyError('Плейлист не найден')
            if data['revision']!=self.options(db,pid,config)['revision']:
                raise Conflict('Настройки изменились. Обновите профиль.')
            db.execute('INSERT OR REPLACE INTO iptv_epg_profiles VALUES (?,?,?,?)',
                       (pid,data['archive_days'],data['forward_days'],data['revision']+1))
            return self.options(db,pid,config)

    def plan(self,db,pid,config,known):
        data,index,saved=self.matches._context(db,pid)
        active={s for s in known if config.get('sources',{}).get(s,{}).get('enabled')}
        excluded=set()
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='channel_regions'").fetchone():
            excluded={'yandex.'+cid for cid,payload in db.execute('SELECT channel,payload FROM channel_regions')
                      if json.loads(payload).get('excluded')}
        rows=[]; cache={}; owners=defaultdict(set)
        for e in data['entries']:
            q=self.matches._row(index,e,saved.get(e['index']),cache)
            gid=q['selected'] if q['status'] in ('bound','matched_id') else None
            oid=output_id(e)
            status=q['status'];target=None
            if gid:
                target=next((m['id'] for m in index.groups[gid]['members']
                             if m['source'] in active and m['id'] not in excluded),None)
                status='ready' if target else 'source_disabled'
            if not oid.strip(): status='missing_output_id'
            if oid.strip(): owners[key(oid)].add(gid)
            rows.append(dict(index=e['index'],output_id=oid or None,group_id=gid,source_id=target,
                             name=e['title'] or e['tvg_name'] or oid,
                             names=list(dict.fromkeys(v for v in (e['title'],e['tvg_name']) if v)),
                             name_fallback=not bool(e['tvg_id'].strip()),status=status))
        mapping=defaultdict(list); seen=set();relevant=set()
        for row in rows:
            oid=row['output_id']
            if oid and len(owners[key(oid)])>1:
                row['status']='output_conflict'
            if row['status']!='ready': continue
            gid=row['group_id'];target=row['source_id']
            relevant.update(m['id'] for m in index.groups[gid]['members'])
            # Deduplicate identical output IDs, retaining all matching display names.
            if oid in seen:
                row['status']='duplicate'
                for existing,names in mapping[target]:
                    if existing==oid:
                        names.extend(v for v in row['names'] if v not in names)
                        break
                continue
            seen.add(oid)
            mapping[target].append((oid,row['names'] or [index.groups[gid]['name']]))
        report=dict(options=self.options(db,pid,config),rows=rows,
                    counts=dict(Counter(r['status'] for r in rows)),channels=len(seen),
                    name_fallback=sum(r['status']=='ready' and r['name_fallback'] for r in rows))
        return report,dict(mapping),relevant

    def report(self,pid,config,known):
        with self.store.db() as db:
            db.execute('BEGIN')
            return self.plan(db,pid,config,known)[0]

    def xml(self,pid,config,known,now=None,picon_url=None):
        now=(now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        router=GroupRouter(self.matches.groups,config,known,now) if routing_enabled(config) else None
        context={}
        def select(db,channels):
            report,mapping,relevant=self.plan(db,pid,config,known)
            context.update(report=report,mapping=mapping)
            if router is not None: router.targets=set(mapping)
            return relevant
        channels,rows=self.store.snapshot(int(config.get('archive_days',7)),now,
                                         router=router,corrected=True,on_channels=select)
        options=context['report']['options']
        cutoff=archive_cutoff(options['effective_archive_days'],now)
        until=(datetime.fromisoformat(archive_cutoff(0,now))+timedelta(days=options['forward_days']+1)).isoformat()
        mapping=context['mapping']
        rows=[r for r in rows if r[0] in mapping and r[1]<until and (r[1]>=cutoff or (r[2] and r[2]>cutoff))]
        raw=serialize_xml(channels,rows,mapping,picon_url,False)
        midnight=(datetime.fromisoformat(archive_cutoff(0,now))+timedelta(days=1)).timestamp()
        expiry=min(midnight,router.expires_at) if router and router.expires_at else midnight
        return raw,expiry
