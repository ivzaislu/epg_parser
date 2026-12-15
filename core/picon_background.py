"""Locally generated backgrounds, no remote assets."""
from PIL import Image,ImageDraw,ImageOps
from core.picon_processing import decode

PRESETS={
    'transparent':None,
    'graphite':('#515c6b','#111722'),
    'silver':('#f9fafb','#aeb8c6'),
    'blue':('#377cc4','#102b50'),
    'glass':('#363a42','#06080c'),
    'matte':('#ffffff','#edf0f4'),
}
DEFAULT_STYLE={'preset':'transparent','radius':16}
def style(value=None):
    if value is None: return dict(DEFAULT_STYLE)
    if not isinstance(value,dict) or set(value)-set(DEFAULT_STYLE): raise ValueError('Invalid background style')
    s={**DEFAULT_STYLE,**value}
    if not isinstance(s['preset'],str) or s['preset'] not in (*PRESETS,'custom'): raise ValueError('Unknown background')
    if type(s['radius']) is not int or not 0<=s['radius']<=40: raise ValueError('Radius must be 0–40')
    return s

def compose(logo,settings=None,custom=None):
    s=style(settings)
    if s['preset']=='transparent': return logo
    w,h=logo.size
    if s['preset']=='custom':
        if custom is None: raise ValueError('Upload a custom background first')
        bg=ImageOps.fit(decode(custom),(w,h),method=Image.Resampling.LANCZOS)
    else:
        a,b=PRESETS[s['preset']]
        def rgb(v): return tuple(int(v[i:i+2],16) for i in (1,3,5))
        a,b=rgb(a),rgb(b)
        bg=Image.new('RGBA',(w,h))
        draw=ImageDraw.Draw(bg)
        for y in range(h):
            t=y/max(1,h-1)
            draw.line((0,y,w-1,y),fill=tuple(round(x+(z-x)*t) for x,z in zip(a,b))+(255,))
        if s['preset'] in ('graphite','blue','glass'):
            draw.line((0,0,w-1,0),fill=(150,160,175,255))
    if s['radius']:
        # Render the corner mask at 3x to avoid jagged edges.
        mask=Image.new('L',(w*3,h*3))
        radius=min(s['radius'],w//2,h//2)*3
        ImageDraw.Draw(mask).rounded_rectangle((0,0,w*3-1,h*3-1),radius=radius,fill=255)
        from PIL import ImageChops
        bg.putalpha(ImageChops.multiply(bg.getchannel('A'),mask.resize((w,h),Image.Resampling.LANCZOS)))
    return Image.alpha_composite(bg,logo)
