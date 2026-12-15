"""Read-only XMLTV aliases of an already selected raw output channel.

Do not change routing or inclusion, create new raw IDs, or construct an
independent schedule for an alias. Resolve ownership in the export snapshot.
"""
from collections import defaultdict
from core.channel_groups import key,clean
from core.channel_time_versions import compatible
from core.group_guard import holds


class AliasExport:
    def __init__(self,groups,known_sources):
        self.groups=groups
        self.known=set(known_sources)

    def __call__(self,db,channels,allowed):
        groups=self.groups._list(db)
        held=holds(db)
        refusals=self.groups._alias_rejections(db)
        internal={key(row[0]) for row in channels}|{key(g['id']) for g in groups}
        internal.update(key(m['id']) for g in groups for m in g['members'])
        prefixes={key(s)+'.' for s in self.known|{row[1] for row in channels}}|{'tv.'}
        owners=defaultdict(set)
        for g in groups:
            for v in g['tvg_ids']: owners[key(v)].add(g['id'])
        result=defaultdict(list)
        for g in groups:
            members=g['members']
            if (not g['tvg_ids'] or not members or g['id'] in held
                    or any(m.get('missing') for m in members) or not compatible(members)
                    or (len(members)>1 and any(m.get('time_offset_minutes') for m in members))):
                continue
            # _list orders the primary first, then the saved reserve order.
            # Only IDs that already pass the regular export filter may back aliases.
            target=next((m['id'] for m in members if m['id'] in allowed),None)
            if target is None: continue
            denied={r['normalized'] for m in members for r in refusals.get(m['id'],[])
                    if r['kind']=='tvg_id'}
            for value in g['tvg_ids']:
                try: value=clean(value,160)
                except ValueError: continue
                n=key(value)
                if (n in denied or n in internal or any(n.startswith(p) for p in prefixes)
                        or owners[n]!={g['id']}):
                    continue
                result[target].append((value,g['name']))
        return dict(result)
