"""Read-only M3U suggestions for an existing manual EPG profile.

No original file, stream URL, alias or binding is saved here. The normal
revision-checked profile editor is the only writer of selected entries.
"""
from collections import Counter,defaultdict
from core.channel_groups import clean,key,Conflict
from core.channel_lookup import ChannelIndex
from core.iptv_playlists import parse
from core.iptv_matches import suggest
from core.iptv_epg import output_id
from core.standalone_epg import MAX_CHANNELS,MAX_OUTPUT_IDS,member_ids

SUGGESTIONS={'matched_id','suggested','format_suggested'}


def preview(epg,pid,payload,revision):
    data=parse(payload)
    with epg.store.db() as db:
        db.execute('BEGIN')
        _,_,_,rev,old=epg._get(db,pid)
        if rev!=revision: raise Conflict('Профиль изменился. Обновите список.')
        index=ChannelIndex(epg.matches.groups,db)
        by_group=defaultdict(set); snapshots={}
        for r in old:
            by_group[r['group_id']].add(r['output_id'])
            snapshots[r['group_id']]=r['members']
        by_id={key(r['output_id']):r['group_id'] for r in old}
        cache={}; rows=[]; owners=defaultdict(set)
        for e in data['entries']:
            q=suggest(index,e,cache)
            oid=output_id(e)
            gid=q['selected'] if q['status'] in SUGGESTIONS and not q['truncated'] else None
            status=q['status'] if not q['truncated'] else 'review'
            try:
                # The manual editor normalizes IDs. Do not silently change a
                # client ID whose exact spelling cannot be retained there.
                if clean(oid,200)!=oid: raise ValueError('ID needs normalization')
            except ValueError:
                status='invalid_output_id';gid=None
            if oid.strip(): owners[key(oid)].add((gid,oid))
            g=index.groups.get(gid)
            rows.append({'index':e['index'],'name':e['title'] or e['tvg_name'] or oid,
                         'output_id':oid,'name_fallback':not bool(e['tvg_id'].strip()),
                         'group_id':gid,'group_name':g['name'] if g else None,
                         'revision':g['revision'] if g else None,'status':status,
                         'candidates':[{'id':c['id'],'name':c['name']} for c in q['candidates'][:3]]})
        seen=set(); group_choices=Counter()
        for row in rows:
            gid=row['group_id'];oid=row['output_id'];normalized=key(oid)
            if oid.strip() and len(owners[normalized])>1:
                row['status']='output_conflict'
            elif gid and row['status'] in SUGGESTIONS:
                if oid in by_group.get(gid,set()):
                    row['status']='existing'
                elif normalized in by_id:
                    row['status']='existing_id_conflict'
                elif gid in snapshots and snapshots[gid]!=member_ids(index.groups[gid]):
                    row['status']='stale_group'
                elif (gid,oid) in seen:
                    row['status']='duplicate'
                else:
                    seen.add((gid,oid));group_choices[gid]+=1
            row['selectable']=row['status'] in SUGGESTIONS and gid is not None
        for row in rows:
            row['multiple_ids']=row['selectable'] and (row['group_id'] in snapshots or group_choices[row['group_id']]>1)
            row['preselected']=row['selectable'] and row['status']=='matched_id'
        return {'profile_id':pid,'revision':rev,'total':len(rows),'rows':rows,
                'counts':dict(Counter(r['status'] for r in rows)),
                'remaining':max(0,MAX_OUTPUT_IDS-len(old)),
                'remaining_groups':max(0,MAX_CHANNELS-len(snapshots))}
