import tempfile
import unittest
from pathlib import Path
from datetime import datetime,timezone
from PIL import Image
from core.store import Store
from core.models import Channel,Programme
from core.channel_groups import ChannelGroups
from core.picons import Picons
from core.picon_library import PiconLibrary
from core.picon_assignments import change,AssignmentConflict
from core.picon_output import PiconOutput
from core.picon_matching import report
import io


class AssignmentTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.store=Store(self.root/'db.sqlite')
        self.groups=ChannelGroups(self.store)
        self.picons=Picons(self.store,self.root/'picons')
        folder=self.root/'collection';folder.mkdir()
        img=Image.new('RGBA',(220,132),(0,0,0,0))
        img.putpixel((10,10),(255,255,255,255))
        img.save(folder/'News.png')
        self.raw=(folder/'News.png').read_bytes()
        self.lib=PiconLibrary(folder)
        self.digest=self.lib.report()['items'][0]['sha256']
        now=datetime.now(timezone.utc)
        for cid in ('1','2'):
            self.store.put('yandex',Channel(cid,'News'),now.date(),[Programme(now,'Test')])
            self.picons.save('yandex.'+cid,self.raw,'auto')

    def request(self,cid='yandex.1',digest='default'):
        row=next(r for r in report(self.lib,self.groups)['items'] if r['id']==cid)
        return {'digest':self.digest if digest=='default' else digest,'revision':row['revision'],'expected':row['expected']}

    def test_assignment_deletes_only_provider_copies_and_blocks_download(self):
        self.picons.save('yandex.1',self.raw,'manual')
        result=change(self.picons,self.lib,self.groups,'yandex.1',self.request())
        self.assertEqual(result['removed_files'],3)
        path,kind=self.picons.get('yandex.1')
        self.assertEqual(kind,'library')
        self.assertEqual(path.read_bytes(),self.raw)
        self.assertTrue(self.picons.path('yandex.1','manual').exists())
        self.assertFalse(self.picons.path('yandex.1','auto').exists())
        self.assertFalse(self.picons.original_path('yandex.1','auto').exists())
        self.assertFalse(self.picons.layer_path('yandex.1','auto').exists())
        self.assertEqual(self.picons.select(['yandex.1'],'scope',24,10),[])
        with self.assertRaises(ValueError): self.picons.save('yandex.1',self.raw,'auto')
        output=PiconOutput(self.store)
        self.assertEqual(Image.open(io.BytesIO(output.render(path))).size,(256,256))
        self.assertEqual(self.picons.preview('yandex.1',{'width':96,'height':96}),self.raw)
        change(self.picons,self.lib,self.groups,'yandex.1',self.request(digest=None))
        self.assertEqual(self.picons.get('yandex.1')[1],'manual')

    def test_shared_blob_and_stale_request(self):
        first=self.request()
        change(self.picons,self.lib,self.groups,'yandex.1',first)
        with self.assertRaises(AssignmentConflict): change(self.picons,self.lib,self.groups,'yandex.1',first)
        change(self.picons,self.lib,self.groups,'yandex.2',self.request('yandex.2'))
        self.assertEqual(self.picons.get('yandex.1')[0],self.picons.get('yandex.2')[0])
        self.assertEqual(len(list((self.picons.root/'library').glob('*.png'))),1)
        change(self.picons,self.lib,self.groups,'yandex.1',self.request(digest=None))
        self.assertEqual(self.picons.get('yandex.1'),(None,None))
        self.assertEqual(self.picons.select(['yandex.1'],'scope',24,10),['yandex.1'])
        self.assertEqual(self.picons.get('yandex.2')[1],'library')

    def test_failed_assignment_retains_provider(self):
        data=self.request();data['digest']='0'*64
        with self.assertRaises(KeyError): change(self.picons,self.lib,self.groups,'yandex.1',data)
        self.assertEqual(self.picons.get('yandex.1')[1],'auto')
        self.assertTrue(self.picons.original_path('yandex.1','auto').exists())

    def test_group_assignment_and_membership_change(self):
        group=self.groups.merge({'groups':[{'id':'yandex.1','revision':0},{'id':'yandex.2','revision':0}],
                                'keep':'yandex.1','priority':['yandex.1','yandex.2']})
        data=self.request()
        self.assertEqual(data['expected'],{'yandex.1':None,'yandex.2':None})
        result=change(self.picons,self.lib,self.groups,'yandex.1',data)
        self.assertEqual(result['members'],2)
        self.assertEqual(result['removed_files'],6)
        self.assertEqual(self.picons.get('yandex.1'),self.picons.get('yandex.2'))
        self.assertEqual(self.picons.select(['yandex.1','yandex.2'],'scope',24,10),[])
        row=next(r for r in report(self.lib,self.groups)['items'] if r['id']=='yandex.1')
        self.assertEqual(row['status'],'assigned')
        self.groups.split('yandex.1',{'revision':group['revision']})
        with self.assertRaises(AssignmentConflict):
            change(self.picons,self.lib,self.groups,'yandex.1',{'digest':None,'revision':row['revision'],'expected':row['expected']})
        self.assertEqual(self.picons.get('yandex.1')[1],'library')
        self.assertEqual(self.picons.get('yandex.2')[1],'library')

    def test_provider_previews_disappear_only_after_approval(self):
        rows=report(self.lib,self.groups,picons=self.picons)['items']
        row=next(r for r in rows if r['id']=='yandex.1')
        self.assertEqual([p['id'] for p in row['provider_picons']],['yandex.1'])
        self.picons.save('yandex.1',self.raw,'manual')
        self.assertEqual(self.picons.get('yandex.1')[1],'manual')
        row=next(r for r in report(self.lib,self.groups,picons=self.picons)['items'] if r['id']=='yandex.1')
        self.assertEqual(len(row['provider_picons']),1)
        change(self.picons,self.lib,self.groups,'yandex.1',self.request())
        rows=report(self.lib,self.groups,picons=self.picons)['items']
        row=next(r for r in rows if r['id']=='yandex.1')
        self.assertEqual(row['provider_picons'],[])
        self.assertEqual(row['status'],'assigned')
        self.assertEqual(len(next(r for r in rows if r['id']=='yandex.2')['provider_picons']),1)

    def test_bulk_exact_selection_rechecks_and_protects_manual(self):
        from core.picon_assignments import batch_change
        from core.picon_matching import bulk_preview
        # Existing News image matches two channels; not eligible in bulk.
        self.assertEqual(bulk_preview(self.lib,self.groups,self.picons)['items'],[])
        # Introduce two unique verified ID filenames.
        folder=self.lib.root
        for cid,colour in (('1',(100,0,0,255)),('2',(0,100,0,255))):
            img=Image.new('RGBA',(10,10));img.putpixel((3,3),colour)
            img.save(folder/('yandex.'+cid+'.png'))
        (folder/'News.png').unlink()
        lib=PiconLibrary(folder)
        preview=bulk_preview(lib,self.groups,self.picons)
        self.assertEqual(preview['total'],2)
        self.picons.save('yandex.2',self.raw,'manual')
        result=batch_change(self.picons,lib,self.groups,{'items':preview['items']})
        self.assertEqual((result['assigned'],result['skipped'],result['errors']), (1,1,0))
        self.assertEqual(result['removed_files'],3)
        self.assertEqual(self.picons.get('yandex.1')[1],'library')
        self.assertEqual(self.picons.get('yandex.2')[1],'manual')
        self.assertTrue(self.picons.path('yandex.2','auto').exists())
        self.assertEqual(batch_change(self.picons,lib,self.groups,{'items':preview['items']})['assigned'],0)
        with self.assertRaises(ValueError): batch_change(self.picons,lib,self.groups,{'items':[preview['items'][0]]*2})

    def test_missing_approved_image_does_not_reenable_provider_collection(self):
        change(self.picons,self.lib,self.groups,'yandex.1',self.request())
        path,_=self.picons.get('yandex.1')
        path.unlink()
        self.assertEqual(self.picons.get('yandex.1'),(None,'library'))
        self.assertTrue(self.picons.covered('yandex.1'))
        self.assertEqual(self.picons.select(['yandex.1'],'scope',24,10),[])
        with self.assertRaises(ValueError): self.picons.save('yandex.1',self.raw,'auto')
        with self.assertRaises(ValueError): self.picons.preview('yandex.1',original=True)
        self.assertEqual(self.picons.describe('yandex.1')['picon'],'')
        self.assertEqual(self.picons.describe('yandex.1')['picon_kind'],'library')

    def test_retry_cleanup_after_interruption(self):
        from unittest.mock import patch
        with patch.object(self.picons,'retire_provider',side_effect=OSError('interrupted')):
            result=change(self.picons,self.lib,self.groups,'yandex.1',self.request())
        self.assertEqual(result['cleanup_warnings'],['yandex.1'])
        self.assertTrue(self.picons.path('yandex.1','auto').exists())
        self.assertEqual(self.picons.get('yandex.1')[1],'library')
        self.assertEqual(self.picons.cleanup_assigned(),3)
        self.assertFalse(self.picons.path('yandex.1','auto').exists())
        self.assertTrue(self.picons.path('yandex.2','auto').exists())
        self.assertEqual(self.picons.cleanup_assigned(),0)


    def test_health_and_exact_restore(self):
        from core.picon_health import audit,restore
        change(self.picons,self.lib,self.groups,'yandex.1',self.request())
        path,_=self.picons.get('yandex.1')
        first=audit(self.picons,self.groups,{'yandex'})
        self.assertEqual(first['channels'],{'library':1,'broken':0,'manual':0,'provider':1,'missing':0})
        self.assertEqual(first['coverage_percent'],50)
        self.assertEqual(first['groups']['complete'],1)
        self.assertEqual(first['checked_digests'],1)
        path.write_bytes(b'wrong')
        broken=audit(self.picons,self.groups,{'yandex'})
        self.assertEqual(broken['channels']['broken'],1)
        self.assertEqual(broken['problems'][0]['problem'],'invalid')
        self.assertEqual(broken['groups']['broken'],1)
        self.assertEqual(restore(self.picons,self.lib,self.groups,{'yandex'})['restored'],1)
        self.assertEqual(path.read_bytes(),self.raw)
        path.unlink()
        self.assertEqual(audit(self.picons,self.groups,{'yandex'})['problems'][0]['problem'],'missing')
        self.assertEqual(self.picons.select(['yandex.1'],'scope',24,10),[])
        self.assertEqual(restore(self.picons,self.lib,self.groups,{'yandex'})['restored_channels'],1)
        self.assertEqual(restore(self.picons,self.lib,self.groups,{'yandex'})['restored'],0)
        self.assertEqual(audit(self.picons,self.groups,set())['disabled_bindings'],1)
        path.unlink()
        (self.lib.root/'News.png').unlink()
        self.assertEqual(restore(self.picons,self.lib,self.groups,{'yandex'})['unavailable'],1)
        self.assertFalse(path.exists())
        self.assertTrue(self.picons.covered('yandex.1'))

    def test_health_partial_group_and_shared_digest(self):
        from core.picon_health import audit,restore
        change(self.picons,self.lib,self.groups,'yandex.1',self.request())
        # Construct a second member without changing the existing binding.
        group=self.groups.merge({'groups':[{'id':'yandex.1','revision':0},{'id':'yandex.2','revision':0}],
                                 'keep':'yandex.1','priority':['yandex.1','yandex.2']})
        partial=audit(self.picons,self.groups,{'yandex'})
        self.assertEqual(partial['group_total'],1)
        self.assertEqual(partial['groups']['partial'],1)
        self.assertEqual(partial['group_problems'][0]['members'],2)
        change(self.picons,self.lib,self.groups,'yandex.1',self.request())
        path,_=self.picons.get('yandex.1')
        path.unlink()
        broken=audit(self.picons,self.groups,{'yandex'})
        self.assertEqual(broken['checked_digests'],1)
        self.assertEqual(broken['channels']['broken'],2)
        self.assertEqual(restore(self.picons,self.lib,self.groups,{'yandex'})['restored_channels'],2)
        self.assertEqual(audit(self.picons,self.groups,{'yandex'})['groups']['complete'],1)
