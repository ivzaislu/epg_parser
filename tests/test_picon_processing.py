import io
import tempfile
import unittest
from pathlib import Path
from PIL import Image, ImageDraw
from core.store import Store
from core.picons import Picons
from core.picon_processing import process, profile

def png(img):
    out=io.BytesIO()
    img.save(out,format='PNG')
    return out.getvalue()

class ProcessingTests(unittest.TestCase):
    def test_connected_background_and_internal_white(self):
        img=Image.new('RGB',(100,60),'white')
        draw=ImageDraw.Draw(img)
        draw.rectangle((20,10,79,49),fill='blue')
        draw.rectangle((40,20,59,39),fill='white')
        result,meta=process(png(img),{'width':100,'height':60,'padding':0})
        out=Image.open(io.BytesIO(result))
        self.assertEqual(out.size,(100,60))
        self.assertEqual(out.getpixel((0,0))[3],0)
        self.assertEqual(out.getpixel((50,30)),(255,255,255,255))
        self.assertTrue(meta['bg_removed'])
        self.assertEqual(out.getchannel('A').getbbox(),(20,10,80,50))

    def test_solid_transparent_and_multicolor_preserved(self):
        for img in (Image.new('RGB',(20,20),'white'),Image.new('RGBA',(20,20),(255,255,255,128))):
            result,meta=process(png(img))
            self.assertFalse(meta['bg_removed'])
            self.assertIsNotNone(Image.open(io.BytesIO(result)).getchannel('A').getbbox())
        img=Image.new('RGB',(20,20),'white')
        ImageDraw.Draw(img).rectangle((10,0,19,19),fill='black')
        self.assertFalse(process(png(img))[1]['bg_removed'])

    def test_proportions_and_no_upscale(self):
        img=Image.new('RGBA',(20,10),(0,0,255,255))
        result,_=process(png(img),{'remove_background':False})
        out=Image.open(io.BytesIO(result))
        self.assertEqual(out.size,(400,240))
        self.assertEqual(out.getchannel('A').getbbox(),(190,115,210,125))
        result,_=process(png(img),{'remove_background':False,'upscale':True})
        out=Image.open(io.BytesIO(result))
        self.assertEqual(out.getchannel('A').getbbox()[2]-out.getchannel('A').getbbox()[0],352)

    def test_profile_validation(self):
        for p in ({'width':0},{'threshold':51},{'crop':'false'},{'padding':True},{'unknown':1}):
            with self.assertRaises(ValueError): profile(p)

    def test_original_and_legacy_reprocessing(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=Store(Path(tmp)/'db.sqlite')
            p=Picons(store,Path(tmp)/'picons')
            original=png(Image.new('RGBA',(80,40),(20,30,40,255)))
            p.save('demo.1',original,'manual')
            self.assertEqual(p.original_path('demo.1','manual').read_bytes(),original)
            p.set_profile({'width':100,'height':60})
            p.reprocess('demo.1','manual',p.profile())
            self.assertEqual(Image.open(p.path('demo.1','manual')).size,(100,60))
            self.assertEqual(p.original_path('demo.1','manual').read_bytes(),original)
            p.reprocess('demo.1','manual',restore=True)
            self.assertEqual(Image.open(p.path('demo.1','manual')).size,(80,40))
            p.path('demo.2','auto').write_bytes(original)
            p.reprocess('demo.2','auto')
            self.assertTrue(p.metadata()[('demo.2','auto')]['legacy_original'])
            self.assertEqual(p.original_path('demo.2','auto').read_bytes(),original)
            p.reprocess('demo.2','auto')
            self.assertTrue(p.metadata()[('demo.2','auto')]['legacy_original'])
            p.remove('demo.1')
            self.assertFalse(p.original_path('demo.1','manual').exists())

    def test_default_profile_upgrade_only_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=Store(Path(tmp)/'db.sqlite')
            p=Picons(store,Path(tmp)/'picons')
            old={'width':220,'height':132,'padding':8,'threshold':18,
                 'remove_background':True,'crop':True,'upscale':False}
            p.set_profile(old)
            with store.db() as db:
                db.execute("DELETE FROM picon_migrations WHERE id='default-profile-v27'")
            p=Picons(store,p.root)
            self.assertEqual(p.profile()['width'],400)
            self.assertEqual(p.profile()['padding'],6)
            p.set_profile(old)
            self.assertEqual(Picons(store,p.root).profile(),old)
            custom={**old,'threshold':25}
            p.set_profile(custom)
            with store.db() as db:
                db.execute("DELETE FROM picon_migrations WHERE id='default-profile-v27'")
            self.assertEqual(Picons(store,p.root).profile(),custom)
