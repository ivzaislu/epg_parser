"""Read-only index of the bundled, already prepared PNG collection.

No background removal, database writes, provider requests or
automatic channel assignments. The packaged directory is immutable for
the lifetime of a server process; one lazy scan is shared by all requests.
"""
import hashlib
import io
import re
import unicodedata
from pathlib import Path
from threading import RLock
from PIL import Image,UnidentifiedImageError
from core.picon_processing import MAX_BYTES,MAX_PIXELS,SIZES,encode

MAX_FILES=20000
MAX_TOTAL_BYTES=512*1024*1024
DIGEST=re.compile(r'[0-9a-f]{64}')


def name_key(value):
    return unicodedata.normalize('NFKC',value).casefold()


def read_png(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError('Not a regular PNG file')
    with path.open('rb') as stream:
        raw=stream.read(MAX_BYTES+1)
    if not raw or len(raw)>MAX_BYTES:
        raise ValueError('Invalid file size')
    return raw


def inspect_png(raw):
    with Image.open(io.BytesIO(raw),formats=['PNG']) as img:
        if img.width*img.height>MAX_PIXELS or getattr(img,'n_frames',1)!=1:
            raise ValueError('Too large or animated')
        img.load()
        low,high=img.convert('RGBA').getchannel('A').getextrema()
        status='empty' if high==0 else 'opaque' if low==255 else 'transparent'
        return {'width':img.width,'height':img.height,'status':status}


class PiconLibrary:
    def __init__(self,root):
        self.root=Path(root)
        self.lock=RLock()
        self._index=None

    def index(self):
        with self.lock:
            if self._index is not None: return self._index
            entries={}; rejected=[]; files=0; total=0; truncated=False
            available=self.root.is_dir() and not self.root.is_symlink()
            if available:
                # The bundled collection is flat. Never recurse or follow
                # links; unusual names, including leading dots, are valid.
                paths=[]
                for path in self.root.iterdir():
                    if path.suffix.casefold()!='.png': continue
                    if len(paths)>=MAX_FILES:
                        truncated=True;break
                    paths.append(path)
                for path in sorted(paths,key=lambda p:(name_key(p.name),p.name)):
                    files+=1
                    try:
                        raw=read_png(path)
                        if total+len(raw)>MAX_TOTAL_BYTES:
                            files-=1;truncated=True;break
                        total+=len(raw)
                        digest=hashlib.sha256(raw).hexdigest()
                        if digest not in entries:
                            details=inspect_png(raw)
                            entries[digest]={'sha256':digest,'names':[],'bytes':len(raw),**details}
                        entries[digest]['names'].append(path.name)
                    except (ValueError,OSError,UnidentifiedImageError,Image.DecompressionBombError):
                        rejected.append(path.name)
            valid=sum(len(e['names']) for e in entries.values())
            counts={status:sum(e['status']==status for e in entries.values())
                    for status in ('transparent','opaque','empty')}
            summary={'available':available,'files_scanned':files,'valid_files':valid,
                     'invalid_files':len(rejected),'unique_images':len(entries),
                     'duplicate_files':valid-len(entries),'bytes_scanned':total,
                     'unique_bytes':sum(e['bytes'] for e in entries.values()),
                     'truncated':truncated,**counts}
            self._index=(summary,entries,rejected)
            return self._index

    def report(self,query='',status='all',page=1,limit=50):
        if not isinstance(query,str) or len(query)>200:
            raise ValueError('Invalid search')
        if status not in ('all','transparent','opaque','empty','duplicates','invalid'):
            raise ValueError('Invalid filter')
        if type(page) is not int or page<1 or type(limit) is not int or not 1<=limit<=100:
            raise ValueError('Invalid pagination')
        summary,entries,rejected=self.index()
        q=name_key(query.strip())
        if status=='invalid':
            rows=[{'names':[name],'name_count':1,'status':'invalid'} for name in rejected if q in name_key(name)]
        else:
            rows=[e for e in entries.values()
                  if (status=='all' or status==e['status'] or (status=='duplicates' and len(e['names'])>1))
                  and (not q or any(q in name_key(n) for n in e['names']))]
        count=len(rows); pages=max(1,(count+limit-1)//limit); page=min(page,pages)
        visible=[]
        for e in rows[(page-1)*limit:page*limit]:
            names=e['names']
            matching=[n for n in names if q in name_key(n)] if q else names
            visible.append({**e,'names':(matching or names)[:12],'name_count':len(names)})
        return {'summary':summary,'total':count,'page':page,'pages':pages,'limit':limit,'items':visible}

    def image(self,digest):
        if not isinstance(digest,str) or not DIGEST.fullmatch(digest): raise KeyError(digest)
        _,entries,_=self.index()
        entry=entries.get(digest)
        if entry is None: raise KeyError(digest)
        for name in entry['names']:
            try:
                raw=read_png(self.root/name)
                if hashlib.sha256(raw).hexdigest()==digest: return raw
            except (ValueError,OSError): continue
        raise KeyError(digest)

    def resized(self,digest,width,height):
        if (width,height) not in SIZES: raise ValueError('Unsupported picon dimensions')
        raw=self.image(digest)
        with Image.open(io.BytesIO(raw),formats=['PNG']) as source:
            if source.size==(width,height): return raw
            img=source.convert('RGBA')
        scale=min(width/img.width,height/img.height)
        size=(max(1,round(img.width*scale)),max(1,round(img.height*scale)))
        # Pillow resamples RGBA in premultiplied space; no matte,
        # threshold, crop or colour correction is applied.
        if size!=img.size: img=img.resize(size,Image.Resampling.LANCZOS)
        canvas=Image.new('RGBA',(width,height))
        canvas.paste(img,((width-img.width)//2,(height-img.height)//2))
        return encode(canvas)
