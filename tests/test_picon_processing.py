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

    def test_matte_recovers_edge_colour_on_three_backgrounds(self):
        from core.picon_processing import clear_background
        # Exact synthetic compositing: a 25% / 50% / 75% edge around
        # a flat glyph, not a photograph or a model prediction.
        fg=(210,40,95)
        for bg in ((255,255,255),(0,0,0),(30,155,220)):
            with self.subTest(background=bg):
                img=Image.new('RGBA',(40,24),(*bg,255))
                draw=ImageDraw.Draw(img)
                draw.rectangle((12,4,27,19),fill=(*fg,255))
                for x,a in ((9,0.07),(10,0.5),(11,0.75),(28,0.75),(29,0.5),(30,0.07)):
                    c=tuple(round(b+(v-b)*a) for b,v in zip(bg,fg))
                    draw.line((x,4,x,19),fill=(*c,255))
                out,removed=clear_background(img,18)
                self.assertTrue(removed)
                self.assertEqual(out.getpixel((0,0))[3],0)
                self.assertEqual(out.getpixel((15,12)),(*fg,255))
                for x,a in ((9,0.07),(10,0.5),(11,0.75),(28,0.75),(29,0.5),(30,0.07)):
                    actual=out.getpixel((x,12))
                    self.assertEqual(actual[:3],fg)
                    self.assertLessEqual(abs(actual[3]-round(a*255)),2)

    def test_matte_preserves_sharp_thin_strokes_and_white_detail(self):
        from core.picon_processing import clear_background
        img=Image.new('RGBA',(40,30),'white')
        draw=ImageDraw.Draw(img)
        draw.rectangle((10,6,29,23),fill='blue')
        draw.rectangle((16,12,23,17),fill='white')
        draw.line((5,8,5,21),fill='black')
        out,removed=clear_background(img,18)
        self.assertTrue(removed)
        self.assertEqual(out.getpixel((5,12)),(0,0,0,255))
        self.assertEqual(out.getpixel((10,12)),(0,0,255,255))
        self.assertEqual(out.getpixel((19,15)),(255,255,255,255))

    def test_existing_alpha_remains_unmodified(self):
        from core.picon_processing import clear_background
        img=Image.new('RGBA',(20,20),(0,0,0,0))
        ImageDraw.Draw(img).rectangle((5,5,14,14),fill=(255,255,255,180))
        out,removed=clear_background(img,18)
        self.assertFalse(removed)
        self.assertEqual(out.tobytes(),img.tobytes())

    def test_processing_version_marks_old_outputs_without_rewriting(self):
        from core.picon_processing import is_current,PROCESSING_VERSION
        settings=profile()
        self.assertFalse(is_current({'profile':settings},settings))
        _,meta=process(png(Image.new('RGB',(20,20),'white')),settings)
        self.assertEqual(meta['algorithm_version'],PROCESSING_VERSION)
        self.assertTrue(is_current(meta,settings))
        self.assertFalse(is_current(meta,{**settings,'threshold':20}))
