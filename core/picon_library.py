"""Index packaged and persistent user PNGs without altering originals.

Imports invalidate the shared index. No background removal, provider
requests or automatic channel assignments are performed here.
"""
import hashlib
import io
import os
import tempfile
from itertools import chain
import re
import unicodedata
from pathlib import Path
from threading import RLock
from PIL import Image,UnidentifiedImageError
from core.picon_processing import MAX_BYTES,MAX_PIXELS
from core.picon_output import fit_png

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
    def __init__(self,root,import_root=None):
        self.root=Path(root)
        self.import_root=Path(import_root) if import_root is not None else None
        self.lock=RLock()
        self._index=None

    def index(self):
        with self.lock:
            if self._index is not None: return self._index
            entries={}; rejected=[]; files=0; total=0; truncated=False
            bundled=self.root.is_dir() and not self.root.is_symlink()
            imported=self.import_root is not None and self.import_root.is_dir() and not self.import_root.is_symlink()
            available=bundled or imported
            if available:
                # Bundled names are flat; uploaded names live in digest directories.
                paths=[]
                for path in chain(self.root.iterdir() if bundled else (),self.import_paths()):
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
                        if path.parent!=self.root and path.parent.name!=digest:
                            raise ValueError('Imported PNG digest mismatch')
                        if digest not in entries:
                            details=inspect_png(raw)
                            entries[digest]={'sha256':digest,'names':[],'bytes':len(raw),**details}
                        if path.name not in entries[digest]['names']:
                            entries[digest]['names'].append(path.name)
                        else:
                            # Same alias and bytes in both roots count once in
                            # the logical index, but retain physical scan totals.
                            pass
                    except (ValueError,OSError,UnidentifiedImageError,Image.DecompressionBombError):
                        rejected.append(path.name)
            valid=files-len(rejected)
            counts={status:sum(e['status']==status for e in entries.values())
                    for status in ('transparent','opaque','empty')}
            summary={'available':available,'files_scanned':files,'valid_files':valid,
                     'invalid_files':len(rejected),'unique_images':len(entries),
                     'duplicate_files':valid-len(entries),'bytes_scanned':total,
                     'unique_bytes':sum(e['bytes'] for e in entries.values()),
                     'truncated':truncated,**counts}
            self._index=(summary,entries,rejected)
            return self._index

    def import_paths(self):
        root=self.import_root
        if root is None or root.is_symlink() or not root.is_dir(): return
        for directory in root.iterdir():
            if not DIGEST.fullmatch(directory.name) or directory.is_symlink() or not directory.is_dir():
                continue
            yield from directory.iterdir()

    def save_import(self,digest,name,raw):
        """Caller holds the library lock and validates digest/name/PNG."""
        root=self.import_root
        if root is None: raise ValueError('Импорт не настроен')
        root.mkdir(parents=True,exist_ok=True)
        if root.is_symlink(): raise OSError('Unsafe import directory')
        directory=root/digest
        directory.mkdir(exist_ok=True)
        if directory.is_symlink(): raise OSError('Unsafe digest directory')
        target=directory/name
        if target.exists() or target.is_symlink():
            if read_png(target)==raw: return False
            raise OSError('Existing import does not match')
        tmp=None
        try:
            with tempfile.NamedTemporaryFile(dir=directory,prefix='.import-',delete=False) as stream:
                tmp=Path(stream.name)
                stream.write(raw)
            os.replace(tmp,target)
        finally:
            if tmp is not None: tmp.unlink(missing_ok=True)
        return True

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
            paths=[self.root/name]
            root=self.import_root
            if root is not None and not root.is_symlink() and not (root/digest).is_symlink():
                paths.append(root/digest/name)
            for path in paths:
                try:
                    raw=read_png(path)
                    if hashlib.sha256(raw).hexdigest()==digest: return raw
                except (ValueError,OSError): continue
        raise KeyError(digest)

    def resized(self,digest,width,height):
        return fit_png(self.image(digest),width,height)
