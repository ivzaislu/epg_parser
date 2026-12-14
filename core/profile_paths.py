"""Shared URL namespace for both kinds of EPG profile."""
import re
import unicodedata

def profile_slug(name):
    """Readable, single URL segment. Reserve the legacy UUID namespace."""
    value=unicodedata.normalize('NFKC',name).casefold()
    value=''.join(c if c.isalnum() else '-' for c in value)
    value=re.sub('-+','-',value).strip('-')[:80].rstrip('-') or 'profile'
    if re.fullmatch('[0-9a-f]{32}',value): value='profile-'+value
    return value



def path_taken(db,path,table):
    # Only internal table names are allowed; on older databases one may not exist yet.
    if table not in ('standalone_epg_paths','iptv_profile_paths'):
        raise ValueError('Unknown profile path table')
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone()
                and db.execute('SELECT 1 FROM '+table+' WHERE path=?',(path,)).fetchone())


def available_path(db,name):
    root=profile_slug(name); path=root; suffix=2
    while any(path_taken(db,path,table) for table in ('standalone_epg_paths','iptv_profile_paths')):
        path=root+'-'+str(suffix);suffix+=1
    return path
