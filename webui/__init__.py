from pathlib import Path
from string import Template
from html import escape

def render_home(version, panels, reserve, config):
    template=Template(Path(__file__).with_name('index.html').read_text(encoding='utf-8'))
    return template.substitute(version=escape(str(version)),panels=panels,reserve=int(reserve),archive_days=int(config['archive_days']),days_forward=int(config['days_forward']),interval_hours=int(config['interval_hours']))
