"""Per-channel observations. Never infer a cause from an unverified name."""
def new_result(expected):
    return {'expected':expected,'days':{},'status':'running'}

def mark(result,day,kind,reason=''):
    result['days'][day.isoformat()]={'kind':kind,'reason':str(reason)[:500]}

def partial_reason(result):
    """Distinguish source publication limits from collection errors, using observed days."""
    if result.get('status')!='partial':
        return None
    kinds=[d.get('kind') for d in result.get('days',{}).values()]
    missing=[k for k in kinds if k not in ('saved','cached')]
    if 'error' in missing:
        return 'collection_error'
    if 'region_unavailable' in missing:
        return 'region_unavailable'
    if 'unavailable' in missing:
        return 'unavailable'
    if (missing and all(k=='not_published' for k in missing)
            and len(kinds)==result.get('expected')
            and any(k in ('saved','cached') for k in kinds)):
        return 'not_published'
    return 'unknown'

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
    result['partial_reason']=partial_reason(result)
    return result


def publication_success(stat):
    """A completed run with data and only explicit publication-limit skips.

    Do not equate this with complete coverage or a successful empty page.
    The existing last_success metric retains its full-coverage meaning.
    """
    saved=stat.get('success',0)
    reused=stat.get('reused',0)
    missing=stat.get('missing_schedule_days',0)
    return bool(stat.get('collection_completed') and saved>0
                and not stat.get('errors') and not stat.get('unavailable_schedule_days')
                and stat.get('skipped',0)==missing
                and saved+reused+missing==stat.get('expected',0))
