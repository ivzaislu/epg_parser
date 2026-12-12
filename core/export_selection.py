"""Independent, persistent XMLTV inclusion policy.

Default behaviour is backward compatible: follow the collection-enabled flag.
Explicit source modes and per-channel decisions never mutate collection data.
"""
import re

MODES={'follow','all','none'}
SOURCE_ID=re.compile(r'[a-z][a-z0-9_]*')
CHANNEL_ID=re.compile(r'[a-z][a-z0-9_]*\.[A-Za-z0-9_-]{1,100}')
MAX_OVERRIDES=10000

def validate_selection(data,known_sources):
    if not isinstance(data,dict): raise ValueError('Invalid export selection')
    result={}; count=0
    for name,value in data.items():
        if name not in known_sources or not SOURCE_ID.fullmatch(name):
            raise ValueError('Unknown export source')
        if not isinstance(value,dict) or set(value)-{'mode','channels'}:
            raise ValueError('Invalid source selection')
        mode=value.get('mode','follow')
        if not isinstance(mode,str) or mode not in MODES: raise ValueError('Invalid export mode')
        channels=value.get('channels',{})
        if not isinstance(channels,dict): raise ValueError('Invalid channel selection')
        count+=len(channels)
        if count>MAX_OVERRIDES: raise ValueError('Too many channel overrides')
        cleaned={}
        for cid,flag in channels.items():
            if not isinstance(cid,str) or not CHANNEL_ID.fullmatch(cid) or not cid.startswith(name+'.') or type(flag) is not bool:
                raise ValueError('Invalid channel override')
            # Redundant overrides in explicit modes need not be persisted.
            if mode=='follow' or flag!=(mode=='all'): cleaned[cid]=flag
        if mode!='follow' or cleaned: result[name]={'mode':mode,'channels':cleaned}
    return result

def current_selection(config,known_sources):
    # A removed plugin must not make all other sources' exports fail.
    raw=config.get('export_selection',{})
    if not isinstance(raw,dict): raise ValueError('Invalid persisted export selection')
    return validate_selection({name:value for name,value in raw.items() if name in known_sources},known_sources)

def included(cid,source,enabled,selection):
    policy=selection.get(source,{})
    overrides=policy.get('channels',{})
    if cid in overrides: return overrides[cid]
    mode=policy.get('mode','follow')
    return source in enabled if mode=='follow' else mode=='all'
