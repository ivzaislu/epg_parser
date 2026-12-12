"""Per-channel observations. Never infer a cause from an unverified name."""
def new_result(expected):
    return {'expected':expected,'days':{},'status':'running'}

def mark(result,day,kind,reason=''):
    result['days'][day.isoformat()]={'kind':kind,'reason':str(reason)[:500]}

def finish(result,interrupted=False):
    kinds=[x['kind'] for x in result['days'].values()]
    result['saved']=kinds.count('saved')
    result['reused']=kinds.count('cached')
    good=result['saved']+result['reused']
    result['unattempted']=max(0,result['expected']-len(kinds))+kinds.count('not_requested')
    if good==result['expected']:
        status='cached' if not result['saved'] else 'complete'
    elif interrupted or 'stopped' in kinds: status='interrupted'
    elif good: status='partial'
    elif 'region_unavailable' in kinds: status='region_unavailable'
    elif 'error' in kinds: status='error'
    elif kinds and all(k=='not_published' for k in kinds): status='not_published'
    elif 'unavailable' in kinds: status='unavailable'
    else: status='unknown'
    result['status']=status
    return result
