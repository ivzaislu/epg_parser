import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from PIL import Image
from core.store import Store
from core.picons import Picons
from core.picon_output import PiconOutput,fit_png


def png(size,colour):
    out=io.BytesIO()
    Image.new('RGBA',size,colour).save(out,format='PNG')
    return out.getvalue()


def read(raw):
    return Image.open(io.BytesIO(raw))


class OutputTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.store=Store(self.root/'epg.sqlite')
        self.picons=Picons(self.store,self.root/'picons')
        self.output=PiconOutput(self.store)

    def test_global_size_for_manual_auto_and_restored_files(self):
        raw=png((220,132),(200,20,30,128))
        self.picons.save('demo.1',raw,'manual')
        self.picons.save('demo.2',raw,'auto')
        self.picons.reprocess('demo.2','auto',restore=True)
        paths=[self.picons.get(cid)[0] for cid in ('demo.1','demo.2')]
        before=[p.read_bytes() for p in paths]
        self.assertEqual(self.output.report(),{'width':256,'height':256})
        self.assertTrue(all(read(self.output.render(p)).size==(256,256) for p in paths))
        self.output.set({'width':96,'height':96})
        self.assertTrue(all(read(self.output.render(p)).size==(96,96) for p in paths))
        self.assertEqual([p.read_bytes() for p in paths],before)
        self.assertEqual(self.picons.original_path('demo.1','manual').read_bytes(),raw)
        self.assertEqual(PiconOutput(self.store).size(),(96,96))
        self.assertEqual(read(self.output.render(paths[1])).getchannel('A').getbbox(),(0,19,96,77))

    def test_proportions_alpha_and_original_size_passthrough(self):
        raw=png((220,132),(200,20,30,128))
        self.assertEqual(fit_png(raw,220,132),raw)
        out=read(fit_png(raw,96,96))
        self.assertEqual(out.size,(96,96))
        self.assertEqual(out.getchannel('A').getbbox(),(0,19,96,77))
        self.assertEqual(out.getpixel((48,48))[3],128)
        self.assertEqual(out.getpixel((48,0))[3],0)

    def test_cache_hit_and_file_replacement(self):
        p=self.picons.path('demo.1','manual')
        self.picons.atomic_write(p,png((220,132),(200,20,30,255)))
        with patch('core.picon_output.fit_png',wraps=fit_png) as resize:
            first=self.output.render(p)
            self.assertEqual(self.output.render(p),first)
            self.assertEqual(resize.call_count,1)
            self.picons.atomic_write(p,png((220,132),(0,200,30,255)))
            self.assertNotEqual(self.output.render(p),first)
            self.assertEqual(resize.call_count,2)
            self.output.set({'width':96,'height':96})
            self.assertEqual(read(self.output.render(p)).size,(96,96))
            self.assertEqual(resize.call_count,3)
        self.assertLessEqual(self.output.cached_bytes,self.output.max_bytes)

    def test_bounded_cache_and_invalid_size(self):
        out=PiconOutput(self.store,max_items=1,max_bytes=1024*1024)
        for i in ('1','2'):
            p=self.picons.path('demo.'+i,'auto')
            self.picons.atomic_write(p,png((100,60),(0,10,20,255)))
            out.render(p)
        self.assertEqual(len(out.entries),1)
        self.assertEqual(out.cached_bytes,sum(map(len,out.entries.values())))
        for value in ({'width':96},{'width':True,'height':96},{'width':95,'height':95},
                      {'width':96,'height':96,'channel':'demo.1'}):
            with self.assertRaises(ValueError): out.set(value)
        self.assertEqual(out.size(),(256,256))
