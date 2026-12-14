"""Conservative playlist spelling hints, isolated from EPG identity merging."""
import re
from collections import defaultdict
from core.channel_duplicates import normalized, name_family
from core.channel_groups import key

# Only separators between letters and bracketed terminal quality markers.
# Never erase numbers, regional words, signed offsets or quality markers.
def presentation(value):
    value=normalized(value)
    value=re.sub(r'(?<=[^\W\d_])\s*[-_.–—]\s*(?=[^\W\d_])',' ',value)
    value=re.sub(r'\s*(?:\[\s*(hd|sd|uhd|4k)\s*\]|\(\s*(hd|sd|uhd|4k)\s*\))$',
                 lambda m:' '+(m[1] or m[2]),value)
    return ' '.join(value.split())


class SpellingIndex:
    def __init__(self,index):
        self.forms=defaultdict(list)
        self.variants=defaultdict(list)
        for entries in index.names.values():
            for record in entries:
                form=presentation(record[2])
                if form:
                    self.forms[form].append(record)
                    self.variants[name_family(form)].append(record)

    def evidence(self,index,names,tid):
        """Return full owner sets before limiting candidates, never rank
        away a competing owner. All supplied labels must agree."""
        ids={gid for gid,kind,value in index.ids.get(key(tid),[])
             if tid and (kind=='tvg_id' or value==tid)}
        if not names or any(not v or len(v)>160 for v in names) or len(tid)>160:
            return []
        levels=[]
        for level,table,transform in (
                ('presentation',self.forms,presentation),
                ('variant',self.variants,lambda v:name_family(presentation(v)))):
            owners=[]; records=defaultdict(list)
            for name in names:
                hits=table.get(transform(name),[])
                owners.append({r[0] for r in hits})
                for gid,kind,value,verified in hits:
                    reason={'field':'name','kind':kind,'value':value,'verified':verified,'level':level}
                    if reason not in records[gid]: records[gid].append(reason)
            # Even a single unverified competing label prevents a proposal.
            common=set.intersection(*owners)
            union=set.union(*owners)
            selected=next(iter(common)) if len(common)==1 and common==union else None
            if selected and (ids and ids!={selected} or
                    not all(any(r[0]==selected and r[3] for r in table.get(transform(n),[])) for n in names)):
                selected=None
            levels.append((level,selected,records,ids,union))
        return levels
