"""Conservative, offline raster processing. No network or AI dependencies."""
import io
from PIL import Image, ImageChops, ImageDraw, ImageOps, UnidentifiedImageError

MAX_BYTES=2*1024*1024
MAX_PIXELS=4_000_000
SIZES={(100,60),(220,132),(400,240),(256,256),(512,512)}
DEFAULT={'width':400,'height':240,'padding':6,'threshold':18,
         'remove_background':True,'crop':True,'upscale':False}

def profile(value=None):
    if value is None: return dict(DEFAULT)
    if not isinstance(value,dict) or set(value)-set(DEFAULT):
        raise ValueError('Invalid processing profile')
    p={**DEFAULT,**value}
    for key in ('width','height','padding','threshold'):
        if type(p[key]) is not int: raise ValueError('Invalid '+key)
    if (p['width'],p['height']) not in SIZES or not 0<=p['padding']<=20 or not 0<=p['threshold']<=50:
        raise ValueError('Invalid dimensions, padding or threshold')
    for key in ('remove_background','crop','upscale'):
        if type(p[key]) is not bool: raise ValueError('Invalid '+key)
    return p

def decode(data):
    if not data or len(data)>MAX_BYTES:
        raise ValueError('Image must be 1–2097152 bytes')
    try:
        with Image.open(io.BytesIO(data),formats=['PNG','JPEG','WEBP']) as img:
            if img.width*img.height>MAX_PIXELS or getattr(img,'n_frames',1)!=1:
                raise ValueError('Image too large or animated')
            img.load()
            return ImageOps.exif_transpose(img).convert('RGBA')
    except (UnidentifiedImageError,OSError,Image.DecompressionBombError) as exc:
        raise ValueError('Invalid PNG, JPEG or WebP') from exc

def encode(img):
    out=io.BytesIO()
    img.save(out,format='PNG',optimize=True)
    return out.getvalue()

def clear_background(img,threshold):
    # Existing transparency is intentional; don't remove opaque logo elements.
    w,h=img.size
    alpha=img.getchannel('A')
    if min(w,h)<3 or alpha.getextrema()!=(255,255): return img,False
    rgb=img.convert('RGB')
    corners=[rgb.getpixel(p) for p in ((0,0),(w-1,0),(0,h-1),(w-1,h-1))]
    color=tuple(sorted(c[i] for c in corners)[1] for i in range(3))
    def near(c): return max(abs(a-b) for a,b in zip(c,color))<=threshold
    if not all(near(c) for c in corners): return img,False
    edges=[rgb.getpixel((x,y)) for x in range(w) for y in (0,h-1)]
    edges += [rgb.getpixel((x,y)) for y in range(1,h-1) for x in (0,w-1)]
    if sum(map(near,edges))*10 < len(edges)*9: return img,False
    diff=ImageChops.difference(rgb,Image.new('RGB',img.size,color))
    r,g,b=diff.split()
    mask=ImageChops.lighter(ImageChops.lighter(r,g),b).point(lambda x:255 if x<=threshold else 0)
    # Flood fill only the candidate pixels connected to the outside.
    padded=Image.new('L',(w+2,h+2),255)
    padded.paste(mask,(1,1))
    ImageDraw.floodfill(padded,(0,0),128)
    new_alpha=padded.crop((1,1,w+1,h+1)).point(lambda x:0 if x==128 else 255)
    # Never erase a solid-color image entirely or nearly entirely.
    if new_alpha.histogram()[255] < max(1,w*h//100): return img,False
    result=img.copy()
    result.putalpha(new_alpha)
    return result,True

def process(data,settings=None,restore=False):
    p=profile(settings)
    img=decode(data)
    if restore:
        return encode(img),{'width':img.width,'height':img.height,'bg_removed':False,
                            'profile':None,'restored':True}
    removed=False
    if p['remove_background']: img,removed=clear_background(img,p['threshold'])
    if p['crop']:
        box=img.getchannel('A').getbbox()
        if box: img=img.crop(box)
    w,h=p['width'],p['height']
    pad_x=round(w*p['padding']/100); pad_y=round(h*p['padding']/100)
    scale=min((w-2*pad_x)/img.width,(h-2*pad_y)/img.height)
    if not p['upscale']: scale=min(scale,1)
    target=(max(1,round(img.width*scale)),max(1,round(img.height*scale)))
    if target!=img.size: img=img.resize(target,Image.Resampling.LANCZOS)
    canvas=Image.new('RGBA',(w,h),(0,0,0,0))
    canvas.paste(img,((w-img.width)//2,(h-img.height)//2))
    return encode(canvas),{'width':w,'height':h,'bg_removed':removed,'profile':p,'restored':False}

def preview_original(data):
    img=decode(data)
    img.thumbnail((512,512),Image.Resampling.LANCZOS)
    return encode(img)
