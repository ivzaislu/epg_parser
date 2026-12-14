"""Build-time packing of a disposable copy of the bundled PNG collection.

Only exact byte duplicates are collapsed; every filename survives in the
manifest. Never run this against the user's persistent library.
"""
import hashlib
import json
import sys
from pathlib import Path

MANIFEST='aliases.json'


def pack(root):
    root=Path(root)
    manifest=root/MANIFEST
    if manifest.exists(): raise ValueError('Bundle already packed')
    seen={}
    aliases={}
    for path in sorted(root.iterdir(),key=lambda p:p.name):
        if path.suffix.casefold()!='.png': continue
        if path.is_symlink() or not path.is_file(): raise ValueError('Unsafe bundle file')
        raw=path.read_bytes()
        digest=hashlib.sha256(raw).hexdigest()
        canonical=seen.setdefault(digest,path)
        if canonical!=path:
            if canonical.read_bytes()!=raw: raise ValueError('Hash collision')
            aliases[path.name]=canonical.name
    manifest.write_text(json.dumps(aliases,ensure_ascii=False,sort_keys=True),encoding='utf-8')
    for name in aliases: (root/name).unlink()
    return len(aliases)


if __name__=='__main__':
    print('Packed duplicate names:',pack(sys.argv[1]))
