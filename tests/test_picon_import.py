import hashlib
import io
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from PIL import Image
from core.picon_library import PiconLibrary
from core.picon_import import import_images


def png(color='red',transparent=True):
    img=Image.new('RGBA',(10,10),(0,0,0,0) if transparent else (0,0,0,255))
    img.putpixel((1,1),Image.new('RGBA',(1,1),color).getpixel((0,0)))
    out=io.BytesIO()
    img.save(out,format='PNG')
    return out.getvalue()


def zipped(items):
    out=io.BytesIO()
    with zipfile.ZipFile(out,'w',zipfile.ZIP_DEFLATED) as archive:
        for name,data in items: archive.writestr(name,data)
    return out.getvalue()


class ImportTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)/'bundled'
        self.root.mkdir()
        self.uploads=Path(temp.name)/'imports'
        self.library=PiconLibrary(self.root,self.uploads)

    def test_persistent_import_and_aliases(self):
        raw=png()
        digest=hashlib.sha256(raw).hexdigest()
        (self.root/'TV.png').write_bytes(raw)
        self.assertEqual(self.library.report()['summary']['unique_images'],1)
        self.assertEqual(import_images(self.library,'TV.png',raw)['skipped'],1)
        self.assertEqual(import_images(self.library,'Канал.png',raw)['imported'],1)
        self.assertEqual(import_images(self.library,'Канал.png',raw)['skipped'],1)
        self.assertEqual(import_images(self.library,'TV.png',png('blue'))['imported'],1)
        reloaded=PiconLibrary(self.root,self.uploads)
        self.assertEqual(reloaded.report()['summary']['unique_images'],2)
        self.assertEqual(reloaded.report('Канал')['items'][0]['sha256'],digest)
        self.assertEqual(reloaded.image(digest),raw)
        self.assertEqual((self.root/'TV.png').read_bytes(),raw)
        self.assertEqual((self.uploads/digest/'Канал.png').read_bytes(),raw)

    def test_zip_nested_and_invalid(self):
        raw=png()
        result=import_images(self.library,'logos.zip',zipped([
            ('folder/TV.png',raw),('other/TV.png',raw),('../escape.png',raw),
            ('/absolute.png',raw),('bad.png',b'bad'),('opaque.png',png(transparent=False)),
            ('readme.txt',b'info')]))
        self.assertEqual((result['imported'],result['skipped'],result['rejected'],result['ignored']),(1,1,4,1))
        self.assertEqual(self.library.report()['summary']['unique_images'],1)
        self.assertFalse((self.uploads.parent/'escape.png').exists())

    def test_limits_and_invalid_archive(self):
        with patch('core.picon_import.MAX_ENTRIES',1):
            with self.assertRaises(ValueError):
                import_images(self.library,'logos.zip',zipped([('A.png',png()),('B.png',png())]))
        with self.assertRaises(ValueError):
            import_images(self.library,'bad.zip',b'not ZIP')
        with self.assertRaises(ValueError):
            import_images(self.library,'../bad.png',png())
        self.assertEqual(self.library.report()['summary']['unique_images'],0)

    def test_storage_failure_invalidates_index(self):
        raw=png()
        orig=self.library.save_import
        def fail_second(digest,name,data):
            if name=='B.png': raise OSError('disk')
            return orig(digest,name,data)
        with patch.object(self.library,'save_import',side_effect=fail_second):
            with self.assertRaises(OSError):
                import_images(self.library,'logos.zip',zipped([('A.png',raw),('B.png',raw)]))
        self.assertEqual(self.library.report()['summary']['unique_images'],1)
