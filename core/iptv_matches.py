"""Playlist-local EPG assignments. Never edit the original or global aliases."""
import json
from collections import Counter
from datetime import datetime, timezone
from core.channel_groups import Conflict, key
from core.channel_duplicates import normalized
from core.channel_time_versions import shift, compatible
from core.channel_lookup import ChannelIndex
from core.iptv_playlists import parse
from core.iptv_spelling import SpellingIndex,presentation

MAX_CANDIDATES=12


def labels(row):
    return list(dict.fromkeys(v for v in (row['tvg_name'],row['title']) if v))


def blockers(index,row,gid):
    g=index.groups.get(gid)
    if not g: return ['missing_channel']
    members=g['members']; result=[]
    if gid in index.held: result.append('held')
    if not members or any(m.get('missing') for m in members): result.append('missing_member')
    if not compatible(members): result.append('incompatible_version')
    if any(m.get('time_offset_minutes') for m in members): result.append('time_correction')
    if any(len(shift(v))>1 or any(shift(m['name'])!=shift(v) for m in members) for v in labels(row)):
        result.append('shift_version')
    if row['tvg_shift']:
        try: nonzero=float(row['tvg_shift'])!=0
        except ValueError: nonzero=True
        if nonzero: result.append('playlist_shift')
    if 'invalid_metadata' in row['warnings']: result.append('invalid_metadata')
    if any(k=='name' and presentation(v)==presentation(n) for k,v in index.denied[gid] for n in labels(row)):
        result.append('rejected_name')
    if ('tvg_id',key(row['tvg_id'])) in index.denied[gid]: result.append('rejected_id')
    return result


def suggest(index,row,cache):
    names=labels(row) or ['']; tid=row['tvg_id']
    results=[]
    for name in names:
        if not name and not tid: continue
        if len(name)>160 or len(tid)>160: continue
        k=(name,tid)
        if k not in cache:
            try: cache[k]=index.lookup(name,tid)
            except ValueError: cache[k]=None
        if cache[k] is not None: results.append(cache[k])
    candidates={}
    for result in results:
        for c in result['candidates']:
            old=candidates.get(c['id'])
            if old is None or c['rank']<old['rank']:
                candidates[c['id']]={**c,'blockers':blockers(index,row,c['id'])}
    ordered=sorted(candidates.values(),key=lambda c:(c['rank'],bool(c['blockers']),c['id']))
    proposed=None; status='not_found'
    if results:
        selected={r['selected'] for r in results}
        if len(results)==len(names) and len(selected)==1 and None not in selected:
            gid=next(iter(selected))
            if not blockers(index,row,gid):
                proposed=gid
                status='matched_id' if all(r['automatic'] for r in results) else 'suggested'
            else: status='blocked'
        elif any(r['status']=='id_name_conflict' for r in results) or len(selected-{None})>1:
            status='conflict'
        elif any(r['status']=='ambiguous' for r in results): status='ambiguous'
        elif ordered: status='blocked' if all(c['blockers'] for c in ordered) else 'review'
    # Only supplement an unresolved lookup. No fuzzy promotion of an
    # already blocked identity; known ID and every supplied label must agree.
    if proposed is None and status!='blocked':
        if not hasattr(index,'iptv_spelling'): index.iptv_spelling=SpellingIndex(index)
        for level,gid,records,ids,owners in index.iptv_spelling.evidence(index,names,tid):
            for candidate,reasons in records.items():
                if candidate not in candidates:
                    g=index.groups[candidate]
                    candidates[candidate]={'id':candidate,'name':g['name'],'revision':g['revision'],
                        'primary':g['primary'],'rank':4 if level=='presentation' else 5,
                        'reasons':reasons,'blockers':blockers(index,row,candidate)}
            if gid and not blockers(index,row,gid):
                # Exact stored-ID conflicts may only be resolved by a full
                # spelling match, never a quality/family-only hint.
                if level=='variant' and ids: continue
                # Never override a rival from the original full lookup.
                if set(candidates)-{gid} or any(r['truncated'] for r in results): continue
                proposed=gid
                status='format_suggested' if level=='presentation' else 'variant_suggested'
                break
        if proposed is None and status=='not_found' and candidates:
            status='blocked' if all(c['blockers'] for c in candidates.values()) else 'review'
        ordered=sorted(candidates.values(),key=lambda c:(c['rank'],bool(c['blockers']),c['id']))
    return {'status':status,'selected':proposed,'automatic':status=='matched_id',
            'candidates':ordered[:MAX_CANDIDATES],
            'candidate_count':len(ordered),'truncated':len(ordered)>MAX_CANDIDATES or any(r['truncated'] for r in results)}


class PlaylistMatches:
    def __init__(self,groups):
        self.groups=groups
        self.store=groups.store
        with self.store.db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS iptv_matches(
                playlist_id TEXT NOT NULL, entry_index INTEGER NOT NULL,
                group_id TEXT, members TEXT NOT NULL, mode TEXT NOT NULL,
                updated_at TEXT NOT NULL, PRIMARY KEY(playlist_id,entry_index),
                FOREIGN KEY(playlist_id) REFERENCES iptv_playlists(id) ON DELETE CASCADE)""")

    def _context(self,db,pid):
        row=db.execute('SELECT content FROM iptv_playlists WHERE id=?',(pid,)).fetchone()
        if not row: raise KeyError('Плейлист не найден')
        data=parse(row[0]); index=ChannelIndex(self.groups,db)
        saved={i:{'id':gid,'members':json.loads(m),'mode':mode,'updated_at':stamp}
               for i,gid,m,mode,stamp in db.execute(
                   'SELECT entry_index,group_id,members,mode,updated_at FROM iptv_matches WHERE playlist_id=?',(pid,))}
        return data,index,saved

    @staticmethod
    def _members(index,gid):
        return sorted(m['id'] for m in index.groups[gid]['members'])

    def _row(self,index,row,saved,cache):
        result=suggest(index,row,cache)
        result['index']=row['index']
        result['binding']=saved
        if saved:
            result['automatic']=False
            if saved['mode']=='ignored': result['status']='ignored'
            elif (saved['id'] not in index.groups or blockers(index,row,saved['id'])
                  or self._members(index,saved['id'])!=saved['members']):
                result['status']='stale'
            elif saved['mode']=='auto' and not (result['status']=='matched_id' and result['selected']==saved['id']):
                result['status']='stale'
            elif saved['mode']=='name' and not (result['status'] in ('suggested','format_suggested','matched_id')
                                                and result['selected']==saved['id'] and not result['truncated']):
                result['status']='stale'
            else: result['status']='bound'
            result['selected']=saved['id'] if result['status']=='bound' else None
            if saved['id'] in index.groups:
                result['binding']={**saved,'name':index.groups[saved['id']]['name']}
        # The stable logical ID is the planned output tvg-id. Never write it
        # into the original or assign an ID to a stale/unconfirmed binding.
        result['output_id']=result['selected'] if result['status']=='bound' else None
        return result

    def report(self,pid):
        with self.store.db() as db:
            db.execute('BEGIN')
            data,index,saved=self._context(db,pid)
            cache={}
            rows=[self._row(index,r,saved.get(r['index']),cache) for r in data['entries']]
        return {'rows':rows,'counts':dict(Counter(r['status'] for r in rows)),'total':len(rows)}

    def _write(self,db,pid,i,gid,members,mode):
        db.execute('INSERT OR REPLACE INTO iptv_matches VALUES (?,?,?,?,?,?)',
                   (pid,i,gid,json.dumps(members),mode,datetime.now(timezone.utc).isoformat()))

    def automatic(self,pid,*,include_names=False):
        with self.store.db() as db:
            db.execute('PRAGMA foreign_keys=ON')
            db.execute('BEGIN IMMEDIATE')
            data,index,saved=self._context(db,pid);cache={};count=0
            for row in data['entries']:
                i=row['index']
                if i in saved: continue
                q=suggest(index,row,cache)
                if q['automatic'] or (include_names and q['status'] in ('suggested','format_suggested') and not q['truncated']):
                    gid=q['selected']
                    self._write(db,pid,i,gid,self._members(index,gid),'auto' if q['automatic'] else 'name')
                    count+=1
        return {'added':count}

    def edit(self,pid,data):
        if not isinstance(data,dict) or set(data)!={'index','action','group_id','revision','expected'}:
            raise ValueError('Некорректная операция')
        i=data['index'];action=data['action'];gid=data['group_id'];rev=data['revision'];expected=data['expected']
        if type(i) is not int or i<1 or action not in ('bind','ignore','clear'):
            raise ValueError('Некорректная операция')
        with self.store.db() as db:
            db.execute('PRAGMA foreign_keys=ON')
            db.execute('BEGIN IMMEDIATE')
            playlist,index,saved=self._context(db,pid)
            if i>len(playlist['entries']): raise ValueError('Запись не найдена')
            current=saved.get(i)
            if expected!=(current['updated_at'] if current else None):
                raise Conflict('Привязка изменилась. Обновите список.')
            if action=='clear':
                db.execute('DELETE FROM iptv_matches WHERE playlist_id=? AND entry_index=?',(pid,i))
            elif action=='ignore':
                self._write(db,pid,i,None,[],'ignored')
            else:
                if not isinstance(gid,str) or type(rev) is not int: raise ValueError('Выберите канал EPG')
                g=index.groups.get(gid)
                if not g or g['revision']!=rev: raise Conflict('Канал изменился. Обновите список.')
                denied=blockers(index,playlist['entries'][i-1],gid)
                if denied: raise Conflict('Привязка заблокирована: '+', '.join(denied))
                self._write(db,pid,i,gid,self._members(index,gid),'manual')
        return {'index':i,'action':action}
