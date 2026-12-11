"""Discover trusted, locally installed source modules. No imports from user input."""
import importlib
import pkgutil
import re
from zoneinfo import ZoneInfo
import sources

def discover_modules(include_test=False):
    result = {}
    for entry in pkgutil.iter_modules(sources.__path__):
        if not re.fullmatch(r'[a-z][a-z0-9_]*', entry.name):
            continue
        module = importlib.import_module(f'sources.{entry.name}')
        meta = getattr(module, 'SOURCE_META', None)
        if isinstance(meta, dict) and callable(getattr(module, 'Source', None)):
            if meta.get('test_only') and not include_test: continue
            result[entry.name] = (module, meta)
    return result

def merged_config(raw, registry):
    result = dict(raw)
    result.setdefault('days_forward', 7)
    result.setdefault('interval_hours', 6)
    saved = raw.get('sources', {})
    result['sources'] = dict(saved)
    for name, (_, meta) in registry.items():
        cfg = {'enabled': False, 'timezone': 'UTC',
               'days_forward': result['days_forward'],
               'interval_hours': result['interval_hours']}
        cfg.update(meta.get('defaults', {}))
        previous=saved.get(name,{})
        cfg.update(previous)
        # In 0.0.1.23 auto_picons explicitly included image-rights confirmation.
        # Do not infer consent from general EPG authorization or a local file.
        if name=='yandex' and 'picons_authorized' not in previous and previous.get('auto_picons') is True:
            cfg['picons_authorized']=True
        cfg['module'] = f'sources.{name}'
        if meta.get('requires_authorization') and cfg.get('authorized') is not True:
            cfg['enabled'] = False
        result['sources'][name] = cfg
    return result

def fields_for(meta):
    return {
        'enabled': {'label': 'Включён', 'type': 'bool'},
        'timezone': {'label': 'Часовой пояс', 'type': 'zone'},
        'days_forward': {'label': 'Дней вперёд (включая сегодня)', 'type': 'int', 'min': 1, 'max': 14},
        'interval_hours': {'label': 'Интервал, часов', 'type': 'int', 'min': 1, 'max': 168},
        **meta.get('fields', {}),
    }

def apply_form(cfg, meta, form):
    result = dict(cfg)
    for key, spec in fields_for(meta).items():
        typ = spec['type']
        if typ == 'bool':
            result[key] = key in form
            continue
        if key not in form or len(form[key]) != 1:
            raise ValueError(f'Missing or repeated field: {key}')
        value = form[key][0].strip()
        if typ == 'int':
            value = int(value)
            if not spec['min'] <= value <= spec['max']:
                raise ValueError(f'Out of range: {key}')
        elif typ == 'zone':
            ZoneInfo(value)
        elif typ == 'region':
            if not re.fullmatch(r'[0-9]{1,8}', value):
                raise ValueError('Invalid region')
        elif typ == 'text':
            if len(value) > 1024:
                raise ValueError('Text too long')
        else:
            raise ValueError(f'Unsupported field: {key}')
        result[key] = value
    if meta.get('requires_authorization') and result['enabled'] and result.get('authorized') is not True:
        raise ValueError('Authorization confirmation required')
    return result

def due_sources(config, registry, stats, now):
    from datetime import datetime
    names = []
    for name in registry:
        cfg = config['sources'][name]
        if not cfg.get('enabled'):
            continue
        last = stats.get(name, {}).get('last_run')
        if not last or (now - datetime.fromisoformat(last)).total_seconds() >= cfg['interval_hours'] * 3600:
            names.append(name)
    return names
