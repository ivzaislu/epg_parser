from pathlib import Path
from string import Template
from html import escape

def render_home(version, panels, reserve):
    template=Template(Path(__file__).with_name('index.html').read_text(encoding='utf-8'))
    return template.substitute(version=escape(str(version)),panels=panels,reserve=int(reserve))
