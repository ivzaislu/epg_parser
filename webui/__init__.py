from pathlib import Path
from string import Template
from html import escape

SINGLE_TAB='__single__'


def render_home(version, panels, reserve, config, modules, *, single_ids=()):
    template=Template(Path(__file__).with_name('index.html').read_text(encoding='utf-8'))
    # All registered modules, including disabled ones, are visible before any API call.
    single_ids=set(single_ids)
    modules=sorted(modules,key=lambda row:({'yandex':0,'tricolor':1}.get(row[0],2),row[0]))
    chosen=next((name for name,_,_ in modules if name not in single_ids),SINGLE_TAB)
    buttons=[]; single_buttons=[]; options=[]
    for name,title,cfg in modules:
        key=escape(name)
        label=escape(title)
        selected=name==chosen
        summary=('Включён' if cfg.get('enabled') else 'Выключен')+' · '+str(cfg['interval_hours'])+' ч · '+('общий интервал' if cfg.get('inherit_interval') else 'свой интервал')+' · '+str(cfg['days_forward'])+' дн. вперёд'
        target=single_buttons if name in single_ids else buttons
        target.append(f'<button type="button" class="secondary module-button" data-module="{key}" aria-pressed="{str(selected).lower()}"><span>{label}</span><small>{escape(summary)}</small></button>')
        options.append(f'<option value="{key}"{" selected" if selected else ""}>{label}</option>')
    buttons.append(f'<button type="button" class="secondary module-button" data-module="{SINGLE_TAB}" aria-pressed="{str(chosen==SINGLE_TAB).lower()}"><span>Одиночные</span><small>Источников: {len(single_buttons)}</small></button>')
    options.append(f'<option value="{SINGLE_TAB}"{" selected" if chosen==SINGLE_TAB else ""}>Одиночные</option>')
    return template.substitute(version=escape(str(version)),panels=panels,reserve=int(reserve),
        archive_days=int(config['archive_days']),days_forward=int(config['days_forward']),interval_hours=int(config['interval_hours']),
        group_collection_checked='checked' if config.get('group_collection') is True else '',
        group_routing_checked='checked' if config.get('group_routing',True) is True else '',
        auto_channel_merge_checked='checked' if config.get('auto_channel_merge') is True else '',
        auto_channel_aliases_checked='checked' if config.get('auto_channel_aliases') is True else '',
        module_buttons=''.join(buttons),module_options=''.join(options),
        single_buttons=''.join(single_buttons) or '<p class="muted">Одиночные модули ещё не установлены.</p>')
