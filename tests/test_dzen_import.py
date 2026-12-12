import json,unittest,copy
from datetime import date
from sources.dzen_import import complete_catalogue,inspect_har,summary
from test_dzen import fixture,html,DAY

def page(start,count,total=2):
    g=fixture(channel=False)
    template=g['index']['channels'][0]
    rows=[]
    for i in range(start,start+count):
        row=copy.deepcopy(template)
        row.update(id=str(i),url_part='test-'+str(i),url='/tv/moscow/channel/test-'+str(i))
        rows.append(row)
    g['index']={'channels':rows,'page_count':total}
    return g

def entry(url,body,mime='text/html',status=200):
    return {'request':{'method':'GET','url':url,'headers':[{'name':'Cookie','value':'SECRET'}]},
            'response':{'status':status,'content':{'mimeType':mime,'text':body}}}

class ImportTests(unittest.TestCase):
    def test_complete_pages_and_empty_terminal(self):
        pages={1:page(1,24),2:page(25,2),3:page(27,0)}
        d,rows,n=complete_catalogue(pages)
        self.assertEqual((d,len(rows),n),(DAY,26,2))
        with self.assertRaises(ValueError): complete_catalogue({1:pages[1]})
        with self.assertRaises(ValueError): complete_catalogue({1:pages[1],2:page(24,2)})
        with self.assertRaises(ValueError): complete_catalogue({**pages,3:page(27,1)})

    def test_har_import_only_detail_schedules(self):
        g=fixture()
        g['channel'].update(id='1',url_part='test-1',url='/tv/moscow/channel/test-1')
        entries=[entry('https://dzen.ru/tv/moscow/',html(page(1,24))),
                 entry('https://dzen.ru/api/web/v1/tv-guide/more?page=2&city=moscow&date='+DAY.isoformat(),json.dumps(page(25,2)),'application/json'),
                 entry('https://dzen.ru/tv/moscow/channel/test-1',html(g)),
                 entry('https://example.org/tv/moscow/channel/test-1',html(g))]
        result=inspect_har({'log':{'entries':entries}})
        self.assertEqual(summary(result)['channels'],26)
        self.assertEqual(summary(result)['full_channel_days'],1)
        self.assertEqual(summary(result)['programmes'],1)
        self.assertNotIn('SECRET',repr(result))
        self.assertEqual(summary(inspect_har({'log':{'entries':entries[:2]}}))['full_channel_days'],0)
        with self.assertRaises(ValueError): inspect_har({'log':{'entries':entries[:1]}})
