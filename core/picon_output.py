"""One persistent output canvas for all public channel PNGs.

Resize only the approved/prepared image, never run background removal.
Cache bounded by total bytes and number of entries, keyed by file identity
and output size; no derivative files or per-channel settings on disk.
"""
import io
import os
from collections import OrderedDict
from pathlib import Path
from threading import RLock
from PIL import Image,UnidentifiedImageError
from core.picon_processing import SIZES,MAX_PIXELS,encode

DEFAULT_SIZE=(256,256)
MAX_CACHE_BYTES=32*1024*1024
MAX_CACHE_ITEMS=512
# Local prepared PNGs may be larger than the original upload limit,
# notably when a compressed JPEG was restored as a full-size PNG.
MAX_LOCAL_BYTES=20*1024*1024


def validate_size(width,height):
    if type(width) is not int or type(height) is not int or (width,height) not in SIZES:
        raise ValueError('Unsupported picon dimensions')
    return width,height


def fit_png(raw,width,height):
    validate_size(width,height)
    try:
        with Image.open(io.BytesIO(raw),formats=['PNG']) as source:
            if source.width*source.height>MAX_PIXELS or getattr(source,'n_frames',1)!=1:
                raise ValueError('Invalid local PNG')
            source.load()
            if source.size==(width,height): return raw
            img=source.convert('RGBA')
    except (UnidentifiedImageError,OSError,Image.DecompressionBombError) as exc:
        raise ValueError('Invalid local PNG') from exc
    scale=min(width/img.width,height/img.height)
    target=(max(1,round(img.width*scale)),max(1,round(img.height*scale)))
    if target!=img.size: img=img.resize(target,Image.Resampling.LANCZOS)
    canvas=Image.new('RGBA',(width,height),(0,0,0,0))
    canvas.paste(img,((width-img.width)//2,(height-img.height)//2))
    return encode(canvas)


class PiconOutput:
    def __init__(self,store,*,max_bytes=MAX_CACHE_BYTES,max_items=MAX_CACHE_ITEMS):
        self.store=store
        self.lock=RLock()
        self.entries=OrderedDict()
        self.cached_bytes=0
        self.max_bytes=max_bytes
        self.max_items=max_items
        with store.db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS picon_output_size(
                id INTEGER PRIMARY KEY CHECK(id=1),width INTEGER NOT NULL,height INTEGER NOT NULL)""")
            db.execute('INSERT OR IGNORE INTO picon_output_size VALUES (1,?,?)',DEFAULT_SIZE)

    def size(self):
        with self.store.db() as db:
            return tuple(db.execute('SELECT width,height FROM picon_output_size WHERE id=1').fetchone())

    def report(self):
        w,h=self.size()
        return {'width':w,'height':h}

    def set(self,value):
        if not isinstance(value,dict) or set(value)!={'width','height'}:
            raise ValueError('Expected width and height')
        size=validate_size(value['width'],value['height'])
        with self.lock:
            with self.store.db() as db:
                db.execute('UPDATE picon_output_size SET width=?,height=? WHERE id=1 AND (width<>? OR height<>?)',(*size,*size))
            self.entries.clear()
            self.cached_bytes=0
        return {'width':size[0],'height':size[1]}

    def render(self,path):
        with self.lock:
            size=self.size()
            # Atomic replacements are read through a single file handle,
            # so the cache key describes exactly the bytes being rendered.
            with Path(path).open('rb') as stream:
                st=os.fstat(stream.fileno())
                key=(str(path),st.st_dev,st.st_ino,st.st_mtime_ns,st.st_ctime_ns,st.st_size,*size)
                if key in self.entries:
                    self.entries.move_to_end(key)
                    return self.entries[key]
                if not 0<st.st_size<=MAX_LOCAL_BYTES:
                    raise ValueError('Invalid local PNG size')
                raw=stream.read(MAX_LOCAL_BYTES+1)
            if len(raw)>MAX_LOCAL_BYTES: raise ValueError('Invalid local PNG size')
            output=fit_png(raw,*size)
            if self.max_items>0 and len(output)<=self.max_bytes:
                while self.entries and (len(self.entries)>=self.max_items or self.cached_bytes+len(output)>self.max_bytes):
                    _,old=self.entries.popitem(last=False)
                    self.cached_bytes-=len(old)
                self.entries[key]=output
                self.cached_bytes+=len(output)
            return output
