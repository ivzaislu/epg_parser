from pathlib import Path
from string import Template
from html import escape

def render_home(version, panels, reserve, config, modules):
    template=Template(Path(__file__).with_name('index.html').read_text(encoding='utf-8'))
    # All registered modules, including disabled ones, are visible before any API call.
    chosen='yandex' if any(name=='yandex' for name,_,_ in modules) else (modules[0][0] if modules else '')
    buttons=[]
    options=[]
    for name,title,cfg in modules:
        key=escape(name)
        label=escape(title)
        selected=name==chosen
        summary=('Включён' if cfg.get('enabled') else 'Выключен')+' · '+str(cfg['interval_hours'])+' ч · '+('общий интервал' if cfg.get('inherit_interval') else 'свой интервал')+' · '+str(cfg['days_forward'])+' дн. вперёд'
        buttons.append(f'<button type="button" class="secondary module-button" data-module="{key}" aria-pressed="{str(selected).lower()}"><span>{label}</span><small>{escape(summary)}</small></button>')
        options.append(f'<option value="{key}"{" selected" if selected else ""}>{label}</option>')
    return template.substitute(version=escape(str(version)),panels=panels,reserve=int(reserve),
        archive_days=int(config['archive_days']),days_forward=int(config['days_forward']),interval_hours=int(config['interval_hours']),
        group_collection_checked='checked' if config.get('group_collection') is True else '',
        group_routing_checked='checked' if config.get('group_routing',True) is True else '',
        auto_channel_merge_checked='checked' if config.get('auto_channel_merge') is True else '',
        auto_channel_aliases_checked='checked' if config.get('auto_channel_aliases') is True else '',
        module_buttons=''.join(buttons),module_options=''.join(options))
