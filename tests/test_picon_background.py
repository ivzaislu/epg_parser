import io,tempfile,unittest
from pathlib import Path
from PIL import Image
from core.store import Store
from core.picons import Picons
from core.picon_background import compose,style

class BackgroundTests(unittest.TestCase):
    def test_presets_keep_logo_and_alpha(self):
        logo=Image.new('RGBA',(400,240))
        logo.putpixel((200,120),(255,0,0,255))
        self.assertEqual(compose(logo,{'preset':'transparent'}).tobytes(),logo.tobytes())
        for preset in ('graphite','silver','blue','glass','matte'):
            result=compose(logo,{'preset':preset,'radius':16})
            self.assertEqual(result.getpixel((200,120)),(255,0,0,255))
            self.assertEqual(result.getpixel((0,0))[3],0)
            self.assertEqual(result.getpixel((200,20))[3],255)

    def test_background_roundtrip_and_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Picons(Store(Path(tmp)/'db'),Path(tmp)/'picons')
            b=io.BytesIO()
            Image.new('RGBA',(40,20),(255,0,0,255)).save(b,format='PNG')
            original=b.getvalue()
            p.save('demo.1',original)
            layer=p.layer_path('demo.1','manual').read_bytes()
            p.set_background('',{'preset':'blue'})
            p.restyle('demo.1','manual')
            self.assertNotEqual(p.path('demo.1','manual').read_bytes(),layer)
            p.set_background('demo.1',{'preset':'transparent'})
            p.restyle('demo.1','manual')
            self.assertEqual(Image.open(p.path('demo.1','manual')).tobytes(),Image.open(io.BytesIO(layer)).tobytes())
            self.assertEqual(p.original_path('demo.1','manual').read_bytes(),original)
            p.upload_background(original)
            p.set_background('demo.1',{'preset':'custom'})
            p.restyle('demo.1','manual')
            self.assertEqual(p.layer_path('demo.1','manual').read_bytes(),layer)
