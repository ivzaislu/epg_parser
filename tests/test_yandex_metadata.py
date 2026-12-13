import json
import tempfile
import unittest
from pathlib import Path
from datetime import date,datetime,timezone
from zoneinfo import ZoneInfo
from xml.etree import ElementTree as ET
from unittest.mock import Mock
from core.models import Channel
from core.store import Store
from sources.yandex import Source,parse_schedule

DAY=date(2026,12,13)
ZONE=ZoneInfo('Europe/Moscow')
CH=Channel('29','Test','https://tv.yandex.ru/channel/test-29')

def fixture():
    return {'channel':{'channel':{'familyId':29},
        'schedule':{'events':[
            {'id':101,'channelFamilyId':29,'program':{'id':201,'title':'Same title','description':'General & info','type':{'name':'досуг'}},
             'episode':{'id':301,'description':'Episode one'},'start':'2026-12-13T04:25:00+03:00','finish':'2026-12-13T05:10:00+03:00'},
            {'id':102,'channelFamilyId':29,'program':{'id':201,'title':'Same title','description':'General & info'},
             'episode':{'id':302,'description':'Episode two'},'start':'2026-12-13T05:10:00+03:00','finish':'2026-12-13T05:55:00+03:00'}
        ]}}}

def html(state):
    rows=''.join(f'<li class="channel-schedule__event"><a class="channel-schedule__link" href="/213/program/test-201?eventId={eid}"></a><time>{clock}</time><h3>Same title</h3></li>'
                 for eid,clock in [(101,'04:25'),(102,'05:10')])
    script='<script>window.__EXPERIMENTS__ = {};\nwindow.__INITIAL_STATE__ = '+json.dumps(state,ensure_ascii=False)+';</script>' if state is not None else ''
    return rows+script

class MetadataTests(unittest.TestCase):
    def parse(self,state):
        return parse_schedule(html(state),DAY,ZONE,channel_id='29',region='213')

    def test_description_category_and_last_stop(self):
        events=self.parse(fixture())
        self.assertEqual(events[0].description,'General & info\n\nEpisode one')
        self.assertEqual(events[1].description,'General & info\n\nEpisode two')
        self.assertEqual(events[0].category,'досуг')
        self.assertEqual(events[-1].stop,datetime(2026,12,13,5,55,tzinfo=ZONE))
        with tempfile.TemporaryDirectory() as tmp:
            store=Store(Path(tmp)/'db')
            store.put('yandex',CH,DAY,events)
            xml=ET.fromstring(store.xml({'yandex'},now=datetime(2026,12,13,tzinfo=timezone.utc)))
            self.assertEqual(xml.findall('programme')[0].findtext('desc'),events[0].description)
            self.assertEqual(xml.findall('programme')[1].findtext('desc'),events[1].description)

    def test_wrong_identity_or_time_not_used(self):
        for key,value in [('channelFamilyId',30),('start','2026-12-14T04:25:00+03:00'),('id',999)]:
            data=fixture()
            data['channel']['schedule']['events'][0][key]=value
            self.assertEqual(self.parse(data)[0].description,'')
        data=fixture()
        data['channel']['schedule']['events'][0]['program']['id']=202
        self.assertEqual(self.parse(data)[0].description,'')
        data=fixture()
        data['channel']['channel']['familyId']=30
        self.assertTrue(all(not p.description for p in self.parse(data)))
        data=fixture()
        data['channel']['schedule']['events'].append(data['channel']['schedule']['events'][0])
        self.assertEqual(self.parse(data)[0].description,'')

    def test_fallback_and_invalid_finish(self):
        events=self.parse(None)
        self.assertEqual(len(events),2)
        self.assertIsNone(events[-1].stop)
        data=fixture()
        data['channel']['schedule']['events'][0]['finish']='2026-12-13T05:30:00+03:00'
        data['channel']['schedule']['events'][1]['finish']='2026-12-13T05:00:00+03:00'
        events=self.parse(data)
        self.assertEqual(events[0].stop,events[1].start)
        self.assertIsNone(events[1].stop)
        data=fixture()
        data['channel']['schedule']['events'][0]['episode']['description']='General & info'
        self.assertEqual(self.parse(data)[0].description,'General & info')
        broken=html(None)+'<script>window.__INITIAL_STATE__ = {broken;</script>'
        self.assertEqual(len(parse_schedule(broken,DAY,ZONE,channel_id='29',region='213')),2)

    def carry_in(self,cid,clock_rows):
        state={'channel':{'channel':{'familyId':cid},'schedule':{'events':[]}}}
        rows=[]
        for i,(clock,start,finish) in enumerate(clock_rows):
            state['channel']['schedule']['events'].append({
                'id':101+i,'channelFamilyId':cid,
                'program':{'id':201+i,'description':'Description '+str(i)},
                'start':start,'finish':finish})
            rows.append(f'<li class="channel-schedule__event"><a class="channel-schedule__link" href="/213/program/test-{201+i}?eventId={101+i}"></a><time>{clock}</time><h3>Test {i}</h3></li>')
        return state,''.join(rows)

    def test_carry_in_uses_observed_dates(self):
        for cid,clocks in [
            (1374,[('22:00','2026-12-12T22:00:00+03:00','2026-12-13T09:00:00+03:00'),
                   ('09:00','2026-12-13T09:00:00+03:00','2026-12-13T20:30:00+03:00'),
                   ('20:30','2026-12-13T20:30:00+03:00','2026-12-14T07:00:00+03:00')]),
            (66,[('23:45','2026-12-12T23:45:00+03:00','2026-12-13T08:00:00+03:00'),
                 ('08:00','2026-12-13T08:00:00+03:00','2026-12-13T08:30:00+03:00'),
                 ('08:30','2026-12-13T08:30:00+03:00','2026-12-13T23:30:00+03:00'),
                 ('23:30','2026-12-13T23:30:00+03:00','2026-12-14T08:00:00+03:00')])
        ]:
            with self.subTest(cid=cid):
                state,rows=self.carry_in(cid,clocks)
                def parse(data):
                    return parse_schedule(rows+'<script>window.__INITIAL_STATE__ = '+json.dumps(data)+';</script>',DAY,ZONE,channel_id=str(cid),region='213')
                events=parse(state)
                self.assertEqual(len(events),len(clocks))
                for event,(_,start,finish) in zip(events,clocks):
                    self.assertEqual(event.start,datetime.fromisoformat(start))
                    self.assertEqual(event.stop,datetime.fromisoformat(finish))
                    self.assertTrue(event.description)
                with self.assertRaises(ValueError):
                    parse_schedule(rows,DAY,ZONE,channel_id=str(cid),region='213')
                state['channel']['schedule']['events'][0]['finish']='2026-12-12T23:59:00+03:00'
                with self.assertRaises(ValueError):
                    parse(state)
                state,rows=self.carry_in(cid,clocks)
                state['channel']['schedule']['events'][1]['channelFamilyId']=999
                with self.assertRaises(ValueError):
                    parse(state)
                state,rows=self.carry_in(cid,clocks)
                state['channel']['schedule']['events'][0]['start']='2026-12-10T'+clocks[0][0]+':00+03:00'
                with self.assertRaises(ValueError):
                    parse(state)
                state,rows=self.carry_in(cid,clocks)
                state['channel']['schedule']['events'][0]['start']=clocks[0][1].replace(clocks[0][0],'21:59')
                with self.assertRaises(ValueError):
                    parse(state)

    def test_no_extra_requests(self):
        source=Source({'authorized':True,'region':'213','timezone':'Europe/Moscow'})
        self.addCleanup(source.close)
        source._get=Mock(return_value=html(fixture()))
        events=source.schedule(CH,DAY)
        self.assertTrue(all(p.description for p in events))
        source._get.assert_called_once_with('https://tv.yandex.ru/213/channel/test-29?date=2026-12-13')
