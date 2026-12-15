"""Bounded import of ready-made transparent PNGs; never extract ZIP paths."""
import hashlib
import io
import stat
import zipfile
from pathlib import PurePosixPath
from PIL import Image,UnidentifiedImageError
from core.picon_library import inspect_png,MAX_FILES,MAX_TOTAL_BYTES
from core.picon_processing import MAX_BYTES

MAX_UPLOAD=64*1024*1024
MAX_UNPACKED=128*1024*1024
MAX_ENTRIES=2000


def safe_name(name):
    if (not isinstance(name,str) or not name or len(name.encode('utf-8'))>240
            or name in ('.','..') or any(ord(c)<32 or ord(c)==127 or c in '/\\:' for c in name)
            or not name.lower().endswith('.png')):
        raise ValueError('Недопустимое имя PNG')
    return name


def archive_name(info):
    path=PurePosixPath(info.filename)
    if (path.is_absolute() or '..' in path.parts or '\\' in info.filename or ':' in info.filename
            or stat.S_ISLNK(info.external_attr>>16)):
        raise ValueError('Недопустимый путь ZIP')
    return safe_name(path.name)


def import_images(library,filename,raw):
    if not raw or len(raw)>MAX_UPLOAD: raise ValueError('Пустой файл или превышен лимит загрузки')
    is_zip=filename.lower().endswith('.zip')
    if not is_zip: safe_name(filename)
    archive=None
    if is_zip:
        try:
            archive=zipfile.ZipFile(io.BytesIO(raw))
            infos=archive.infolist()
            if len(infos)>MAX_ENTRIES or sum(i.file_size for i in infos)>MAX_UNPACKED:
                raise ValueError('Превышен лимит ZIP: 2000 записей или 128 МиБ')
        except (zipfile.BadZipFile,ValueError) as exc:
            if archive is not None: archive.close()
            raise ValueError(str(exc)) from exc
    result={'imported':0,'skipped':0,'rejected':0,'ignored':0,'errors':[]}
    def reject(name,reason):
        result['rejected']+=1
        if len(result['errors'])<30:
            result['errors'].append({'name':name[:240],'reason':str(reason)})
    try:
        with library.lock:
            summary,entries,_=library.index()
            if summary['truncated']: raise ValueError('Достигнут лимит индекса библиотеки')
            count=summary['files_scanned']; total=summary['bytes_scanned']
            # Snapshot of already indexed names, including aliases from the bundle.
            seen={(digest,name) for digest,entry in entries.items() for name in entry['names']}
            items=infos if archive is not None else [None]
            try:
                for info in items:
                    label=info.filename if info is not None else filename
                    if info is not None and (info.is_dir() or not label.lower().endswith('.png')):
                        result['ignored']+=1
                        continue
                    try:
                        name=archive_name(info) if info is not None else safe_name(filename)
                        if info is not None:
                            if info.file_size>MAX_BYTES: raise ValueError('PNG больше 2 МиБ')
                            with archive.open(info) as stream: data=stream.read(MAX_BYTES+1)
                        else: data=raw
                        if not data or len(data)>MAX_BYTES: raise ValueError('PNG пустой или больше 2 МиБ')
                        digest=hashlib.sha256(data).hexdigest()
                        if (digest,name) in seen:
                            result['skipped']+=1
                            continue
                        if inspect_png(data)['status']!='transparent':
                            raise ValueError('Нужен непустой PNG с прозрачностью')
                        if count>=MAX_FILES or total+len(data)>MAX_TOTAL_BYTES:
                            raise ValueError('Достигнут лимит библиотеки')
                    except (ValueError,OSError,RuntimeError,NotImplementedError,zipfile.BadZipFile,Image.DecompressionBombError,UnidentifiedImageError,UnicodeError) as exc:
                        reject(label,exc)
                        continue
                    if library.save_import(digest,name,data):
                        result['imported']+=1
                        count+=1; total+=len(data)
                    else: result['skipped']+=1
                    seen.add((digest,name))
            finally:
                # Also invalidate after partial writes interrupted by storage failure.
                library._index=None
    finally:
        if archive is not None: archive.close()
    return result
