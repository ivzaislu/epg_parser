"""Conservative compaction of imported aliases and unused assigned copies."""
import errno
import hashlib
import os
import tempfile
from pathlib import Path
from core.picon_library import DIGEST,read_png
from core.picon_assignments import bindings

LINK_UNSUPPORTED={errno.EXDEV,errno.EPERM,errno.EOPNOTSUPP,errno.ENOSYS,errno.EMLINK,errno.EACCES}


def link_alias(source,target):
    try:
        os.link(source,target)
        return True
    except OSError as exc:
        if exc.errno not in LINK_UNSUPPORTED: raise
        return False


def compact_imports(library):
    result={'linked':0,'saved_bytes':0,'skipped':0,'errors':0}
    with library.lock:
        canonical={}
        try:
            for path in sorted(library.import_paths()):
                if path.suffix.casefold()!='.png': continue
                try:
                    raw=read_png(path)
                    digest=hashlib.sha256(raw).hexdigest()
                    if digest!=path.parent.name:
                        result['skipped']+=1
                        continue
                    first=canonical.setdefault(digest,path)
                    if first==path or first.samefile(path): continue
                    if read_png(first)!=raw:
                        result['skipped']+=1
                        continue
                    # An interrupted operation cannot leave the destination missing.
                    before=path.stat()
                    with tempfile.TemporaryDirectory(prefix='.compact-',dir=path.parent) as tmp:
                        link=Path(tmp)/'alias'
                        if not link_alias(first,link):
                            result['skipped']+=1
                            continue
                        os.replace(link,path)
                    result['linked']+=1
                    if before.st_nlink==1: result['saved_bytes']+=before.st_size
                except (ValueError,OSError):
                    result['errors']+=1
        finally:
            library._index=None
    return result


def prune_assignments(picons,library):
    """Remove only unbound copies whose exact bytes are still in the library.

    Active digests, unknown files, and the last known copy are never removed.
    """
    result={'removed':0,'saved_bytes':0,'retained':0,'errors':0}
    with picons.local_lock,library.lock,picons.store.db() as db:
        db.execute('BEGIN IMMEDIATE')
        active=set(bindings(db).values())
        directory=picons.root/'library'
        if directory.is_symlink(): raise OSError('Unsafe library directory')
        for path in directory.glob('*.png'):
            digest=path.stem
            if digest in active or not DIGEST.fullmatch(digest) or path.is_symlink():
                result['retained']+=1
                continue
            try:
                raw=read_png(path)
                if hashlib.sha256(raw).hexdigest()!=digest or library.image(digest)!=raw:
                    result['retained']+=1
                    continue
                before=path.stat()
                path.unlink()
                result['removed']+=1
                if before.st_nlink==1: result['saved_bytes']+=before.st_size
            except (KeyError,ValueError):
                result['retained']+=1
            except OSError:
                result['errors']+=1
    return result


def optimize(picons,library):
    return {'imports':compact_imports(library),'assignments':prune_assignments(picons,library)}
