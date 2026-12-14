import hashlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from PIL import Image
from core.picon_bundle import pack
from core.picon_library import PiconLibrary
from core.picon_import import import_images
from core.picon_storage import compact_imports,prune_assignments
from core.overview import directory_bytes
from core.store import Store
from core.picons import Picons


def png(color):
    image=Image.new('RGBA',(10,10),(0,0,0,0))
    image.putpixel((0,0),color)
    out=io.BytesIO()
    image.save(out,format='PNG')
    return out.getvalue()


class StorageTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.bundle=self.root/'bundle'
        self.bundle.mkdir()
        self.imports=self.root/'imports'
        self.library=PiconLibrary(self.bundle,self.imports)
        self.raw=png((255,0,0,255))
        self.digest=hashlib.sha256(self.raw).hexdigest()

    def test_bundle_preserves_names_and_digest(self):
        (self.bundle/'A.png').write_bytes(self.raw)
        (self.bundle/'Б.png').write_bytes(self.raw)
        before=self.library.report()['summary']
        self.assertEqual(pack(self.bundle),1)
        self.assertEqual(len(list(self.bundle.glob('*.png'))),1)
        library=PiconLibrary(self.bundle,self.imports)
        after=library.report()['summary']
        self.assertEqual(before['files_scanned'],after['files_scanned'])
        self.assertEqual(after['duplicate_files'],1)
        self.assertEqual(after['stored_bytes'],len(self.raw))
        self.assertEqual(after['saved_bytes'],len(self.raw))
        self.assertEqual(library.report('Б')['items'][0]['sha256'],self.digest)
        self.assertEqual(library.image(self.digest),self.raw)

    def test_new_and_existing_import_aliases_share_storage(self):
        self.assertEqual(import_images(self.library,'A.png',self.raw)['imported'],1)
        self.assertEqual(import_images(self.library,'B.png',self.raw)['imported'],1)
        directory=self.imports/self.digest
        first=directory/'A.png'
        second=directory/'B.png'
        self.assertTrue(first.samefile(second))
        (directory/'C.png').write_bytes(self.raw)
        (directory/'corrupt.png').write_bytes(b'bad')
        result=compact_imports(self.library)
        self.assertEqual(result['linked'],1)
        self.assertEqual(result['saved_bytes'],len(self.raw))
        self.assertEqual(result['skipped'],1)
        self.assertTrue(first.samefile(directory/'C.png'))
        self.assertEqual((directory/'corrupt.png').read_bytes(),b'bad')
        self.assertEqual(self.library.report()['items'][0]['name_count'],3)
        self.assertEqual(directory_bytes(directory),len(self.raw)+3)
        self.assertEqual(compact_imports(self.library)['linked'],0)

    def test_pruning_protects_active_and_last_copy(self):
        (self.bundle/'A.png').write_bytes(self.raw)
        store=Store(self.root/'store.sqlite')
        picons=Picons(store,self.root/'picons')
        folder=picons.root/'library'
        first=folder/(self.digest+'.png')
        first.write_bytes(self.raw)
        other=png((0,0,255,255))
        other_digest=hashlib.sha256(other).hexdigest()
        last=folder/(other_digest+'.png')
        last.write_bytes(other)
        with store.db() as db:
            db.execute('INSERT INTO picon_bindings VALUES (?,?)',('demo.1',self.digest))
        self.assertEqual(prune_assignments(picons,self.library)['removed'],0)
        self.assertTrue(first.exists())
        with store.db() as db: db.execute('DELETE FROM picon_bindings')
        result=prune_assignments(picons,self.library)
        self.assertEqual(result['removed'],1)
        self.assertFalse(first.exists())
        self.assertTrue(last.exists())
        self.assertEqual(self.library.image(self.digest),self.raw)
        self.assertEqual(prune_assignments(picons,self.library)['removed'],0)
