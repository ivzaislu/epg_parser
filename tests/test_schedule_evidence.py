import unittest
from core.schedule_evidence import title_key,analyse,safe_for_auto
from core.channel_duplicates import compare,normalized


def rows(offset=0,formatting=False):
    return [(i*3600+offset,normalized(title),title,(i+1)*3600+offset,'','')
            for i in range(48) for title in [f'Х/ф «Фильм {i}»' if formatting else f'Фильм {i}']]


def evidence(a,b):
    return analyse(a,b,compare([r[:3] for r in a],[r[:3] for r in b]))


class ScheduleEvidenceTests(unittest.TestCase):
    def test_title_format_only(self):
        self.assertEqual(title_key('Х/ф «Брат»'),'брат')
        self.assertEqual(title_key('Т/с "Кухня"'),'кухня')
        self.assertNotEqual(title_key('След. 15-я серия'),title_key('След. 16-я серия'))
        self.assertNotEqual(title_key('Фильм 2025'),title_key('Фильм 2026'))
        a,b=rows(),rows(formatting=True)
        s=evidence(a,b)
        self.assertEqual(s['exact_percent'],0)
        self.assertEqual(s['percent'],100)
        self.assertEqual(s['format_matches'],48)
        self.assertTrue(safe_for_auto(s))

    def test_real_differences_not_ignored(self):
        a,b=rows(),rows()
        b[10]=(*b[10][:1],'regional news','Regional news',*b[10][3:])
        s=evidence(a,b)
        self.assertGreater(s['percent'],95)
        self.assertEqual(s['unmatched_left'],1)
        self.assertEqual(s['unmatched_right'],1)
        self.assertFalse(safe_for_auto(s))

    def test_episode_and_duration_conflicts(self):
        a,b=rows(),rows()
        a[10]=(*a[10][:4],'15','')
        b[10]=(*b[10][:4],'16','')
        b[12]=(*b[12][:3],b[12][0]+900,'','')
        s=evidence(a,b)
        self.assertEqual(s['conflicts'],{'episode':1,'duration':1})
        self.assertFalse(safe_for_auto(s))

    def test_missing_duration_and_time_shift(self):
        a,b=rows(),rows()
        b=[(*r[:3],None,*r[4:]) for r in b]
        self.assertFalse(safe_for_auto(evidence(a,b)))
        s=evidence(a,rows(offset=7200))
        self.assertEqual(s['shift']['minutes'],120)
        self.assertEqual(s['status'],'different')
        self.assertFalse(safe_for_auto(s))

    def test_small_boundary_delta(self):
        s=evidence(rows(),rows(offset=60))
        self.assertEqual(s['percent'],100)
        self.assertTrue(safe_for_auto(s))
