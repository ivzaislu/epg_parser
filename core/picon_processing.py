"""Conservative, offline raster processing. No network or AI dependencies."""
import io
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps, UnidentifiedImageError

MAX_BYTES=2*1024*1024
MAX_PIXELS=4_000_000
PROCESSING_VERSION=3
SIZES={(100,60),(220,132),(400,240),(256,256),(512,512)}
DEFAULT={'width':400,'height':240,'padding':6,'threshold':18,
         'remove_background':True,'remove_inner_background':False,'crop':True,'upscale':False}

def profile(value=None):
    if value is None: return dict(DEFAULT)
    if not isinstance(value,dict) or set(value)-set(DEFAULT):
        raise ValueError('Invalid processing profile')
    p={**DEFAULT,**value}
    for key in ('width','height','padding','threshold'):
        if type(p[key]) is not int: raise ValueError('Invalid '+key)
    if (p['width'],p['height']) not in SIZES or not 0<=p['padding']<=20 or not 0<=p['threshold']<=50:
        raise ValueError('Invalid dimensions, padding or threshold')
    for key in ('remove_background','remove_inner_background','crop','upscale'):
        if type(p[key]) is not bool: raise ValueError('Invalid '+key)
    return p

def is_current(meta,settings):
    stored=meta.get('profile')
    if not isinstance(stored,dict): return False
    try:
        if profile(stored)!=profile(settings): return False
    except ValueError: return False
    version=meta.get('algorithm_version')
    # Version 2 produced exactly the same exterior matte when inner
    # cleaning was off. Do not mark the entire collection obsolete again.
    return version==PROCESSING_VERSION or (version==2 and not settings.get('remove_inner_background',False))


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

_DIRECTIONS=((1,0),(-1,0),(0,1),(0,-1),(1,1),(1,-1),(-1,1),(-1,-1))


def refine_edges(rgb,alpha,background,threshold):
    """Estimate a local matte in a narrow band around the exterior mask.

    C = alpha*F + (1-alpha)*B, where B is the measured flat background
    and F is estimated from two consistent foreground samples inward.
    Reject unreliable estimates instead of shrinking/blur-filtering the
    whole mask. Do not invent a matte for flat foreground colours.
    """
    w,h=rgb.size
    outside=ImageChops.invert(alpha)
    band=ImageChops.multiply(alpha.filter(ImageFilter.MaxFilter(7)),
                             outside.filter(ImageFilter.MaxFilter(7)))
    raw=rgb.load(); mask=alpha.load()
    result=rgb.convert('RGBA'); result.putalpha(alpha); out=result.load()
    noise=max(1,threshold//5)
    tolerance=max(3,threshold//4)
    for i,enabled in enumerate(band.tobytes()):
        if not enabled: continue
        x,y=i%w,i//w
        c=raw[x,y]
        delta=tuple(c[k]-background[k] for k in range(3))
        contrast=max(map(abs,delta))
        if contrast<=noise: continue
        best=None
        for dx,dy in _DIRECTIONS:
            # At least one nearby exterior sample along the opposite ray.
            exterior=False
            for distance in (1,2,3):
                bx,by=x-dx*distance,y-dy*distance
                if not (0<=bx<w and 0<=by<h): break
                if mask[bx,by]==0:
                    exterior=True;break
                if max(abs(raw[bx,by][k]-background[k]) for k in range(3))>contrast+tolerance: break
            if not exterior: continue
            for step in (1,2,3,4):
                fx,fy=x+dx*step,y+dy*step
                nx,ny=fx+dx,fy+dy
                if not (0<=fx<w and 0<=fy<h and 0<=nx<w and 0<=ny<h): break
                if mask[fx,fy]!=255 or mask[nx,ny]!=255: continue
                fg=raw[fx,fy]; following=raw[nx,ny]
                if max(abs(u-v) for u,v in zip(fg,following))>tolerance: continue
                vec=tuple(fg[k]-background[k] for k in range(3))
                fg_contrast=max(map(abs,vec))
                if fg_contrast<max(32,threshold+12) or fg_contrast<=contrast+max(3,tolerance): continue
                denom=sum(v*v for v in vec)
                amount=sum(u*v for u,v in zip(delta,vec))/denom
                if not 0.02<=amount<0.98: continue
                error=max(abs(u-amount*v) for u,v in zip(delta,vec))
                if error>tolerance: continue
                # Prefer colour consistency, then local samples. Keep
                # deterministic ties across equally plausible directions.
                rank=(error,step)
                if best is None or rank<best[0]: best=(rank,fg,round(255*amount))
                break
        if best is not None:
            _,fg,a=best
            out[x,y]=(*fg,a)
    return result


def clear_background(img,threshold,*,remove_inner_background=False):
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
    distance=ImageChops.lighter(ImageChops.lighter(r,g),b)
    mask=distance.point(lambda x:255 if x<=threshold else 0)
    # Flood fill only the candidate pixels connected to the outside.
    padded=Image.new('L',(w+2,h+2),255)
    padded.paste(mask,(1,1))
    ImageDraw.floodfill(padded,(0,0),128)
    new_alpha=padded.crop((1,1,w+1,h+1)).point(lambda x:0 if x==128 else 255)
    # Never erase a solid-color image entirely or nearly entirely.
    minimum=max(1,w*h//100)
    if new_alpha.histogram()[255] < minimum: return img,False
    if remove_inner_background:
        # A hole must match the measured background. Use a stricter
        # tolerance than the exterior so pale foreground colours are
        # less likely to disappear. This is intentionally opt-in: pixels
        # alone cannot distinguish a white hole from a white design.
        inner=distance.point(lambda x:255 if x<=min(threshold,8) else 0)
        candidate=ImageChops.subtract(new_alpha,inner)
        if candidate.histogram()[255]>=minimum:
            new_alpha=candidate
    return refine_edges(rgb,new_alpha,color,threshold),True

def process(data,settings=None,restore=False):
    p=profile(settings)
    img=decode(data)
    if restore:
        return encode(img),{'width':img.width,'height':img.height,'bg_removed':False,
                            'profile':None,'restored':True,'algorithm_version':PROCESSING_VERSION}
    removed=False
    if p['remove_background']:
        img,removed=clear_background(img,p['threshold'],remove_inner_background=p['remove_inner_background'])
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
    return encode(canvas),{'width':w,'height':h,'bg_removed':removed,'profile':p,'restored':False,'algorithm_version':PROCESSING_VERSION}

def preview_original(data):
    img=decode(data)
    img.thumbnail((512,512),Image.Resampling.LANCZOS)
    return encode(img)
