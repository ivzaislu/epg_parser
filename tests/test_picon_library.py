import hashlib
import tempfile
import unittest
from pathlib import Path
from PIL import Image
from core.picon_library import PiconLibrary


class LibraryTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.library=PiconLibrary(self.root)

    def test_exact_duplicates_and_actual_transparency(self):
        img=Image.new('RGBA',(220,132),(0,0,0,0))
        img.putpixel((10,10),(255,255,255,255))
        img.save(self.root/'Канал HD.png')
        raw=(self.root/'Канал HD.png').read_bytes()
        (self.root/'Канал orig.png').write_bytes(raw)
        Image.new('RGBA',(220,132),(0,0,0,255)).save(self.root/'opaque.png')
        Image.new('RGBA',(220,132),(0,0,0,0)).save(self.root/'empty.png')
        (self.root/'invalid.png').write_bytes(b'bad image')
        (self.root/'ignore.txt').write_text('not a PNG')
        report=self.library.report()
        s=report['summary']
        self.assertEqual((s['files_scanned'],s['valid_files'],s['invalid_files']), (5,4,1))
        self.assertEqual((s['unique_images'],s['duplicate_files']), (3,1))
        self.assertEqual((s['transparent'],s['opaque'],s['empty']), (1,1,1))
        row=self.library.report('КАНАЛ','duplicates')['items'][0]
        self.assertEqual(set(row['names']),{'Канал HD.png','Канал orig.png'})
        self.assertEqual(row['name_count'],2)
        digest=hashlib.sha256(raw).hexdigest()
        self.assertEqual(row['sha256'],digest)
        self.assertEqual(self.library.image(digest),raw)
        self.assertEqual(self.library.report(status='invalid')['items'][0]['names'],['invalid.png'])
        self.assertEqual((self.root/'Канал HD.png').read_bytes(),raw)

    def test_palette_alpha_and_missing_library(self):
        image=Image.new('P',(10,10),0)
        image.putpalette([0,0,0,255,255,255]+[0]*762)
        image.putpixel((3,3),1)
        image.save(self.root/'#TV.png',transparency=0)
        self.assertEqual(self.library.report('#tv')['items'][0]['status'],'transparent')
        absent=PiconLibrary(self.root/'missing').report()
        self.assertFalse(absent['summary']['available'])
        self.assertEqual(absent['items'],[])

    def test_pagination_validation_and_no_symlink(self):
        for i in range(3):
            Image.new('RGB',(5,5),(i,0,0)).save(self.root/f'{i}.png')
        (self.root/'link.png').symlink_to(self.root/'0.png')
        r=self.library.report(page=999,limit=2)
        self.assertEqual((r['page'],r['pages'],len(r['items'])),(2,2,1))
        self.assertEqual(r['summary']['invalid_files'],1)
        for opts in ({'page':0},{'limit':101},{'status':'other'},{'query':'a'*201}):
            with self.assertRaises(ValueError): self.library.report(**opts)
        for value in ('../0','0'*64):
            with self.assertRaises(KeyError): self.library.image(value)

    def test_cached_index_and_changed_file_rejected(self):
        path=self.root/'TV.png'
        Image.new('RGB',(5,5),'white').save(path)
        row=self.library.report()['items'][0]
        path.write_bytes(b'changed')
        self.assertEqual(self.library.report()['summary']['unique_images'],1)
        with self.assertRaises(KeyError): self.library.image(row['sha256'])

    def test_resize_keeps_original_and_aspect_ratio(self):
        import io
        image=Image.new('RGBA',(220,132),(200,20,30,128))
        image.save(self.root/'TV.png')
        raw=(self.root/'TV.png').read_bytes()
        digest=hashlib.sha256(raw).hexdigest()
        self.assertEqual(self.library.resized(digest,220,132),raw)
        out=Image.open(io.BytesIO(self.library.resized(digest,256,256)))
        self.assertEqual(out.size,(256,256))
        self.assertEqual(out.getchannel('A').getbbox(),(0,51,256,205))
        self.assertEqual(out.getpixel((128,128))[3],128)
        self.assertEqual(self.library.image(digest),raw)
        with self.assertRaises(ValueError): self.library.resized(digest,9999,9999)
