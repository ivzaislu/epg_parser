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


    def test_real_provider_episode_formats(self):
        for a,b in [
            ('Физрук. Сезон 2, Серия 1','Физрук. Сезон 2. 1-я серия'),
            ('Экстремальный вызов. Серия 1','Экстремальный вызов. 1-я серия'),
            ('61-я серия. Утренняя гимнастика','Утренняя гимнастика. 61-я серия'),
            ('4-я серия. Летние Экстремальные игры X Games-2025','Летние Экстремальные игры X Games-2025. 4-я серия'),
        ]:
            self.assertEqual(title_key(a),title_key(b))
        self.assertNotEqual(title_key('Физрук. Сезон 2, Серия 1'),title_key('Физрук. Сезон 3, Серия 1'))
        a,b=rows(),rows()
        for i in range(48):
            x=f'Физрук. Сезон 2, Серия {i+1}'
            y=f'Физрук. Сезон 2. {i+1}-я серия'
            a[i]=(a[i][0],normalized(x),x,*a[i][3:])
            b[i]=(b[i][0],normalized(y),y,*b[i][3:])
        s=evidence(a,b)
        self.assertEqual(s['percent'],100)
        self.assertEqual(s['format_matches'],48)
        self.assertTrue(safe_for_auto(s))

    def test_extra_details_and_explicit_episode_contradiction(self):
        a,b=rows(),rows()
        for i,x,y in [(10,'Экстремальная кухня','Экстремальная кухня. Айван'),
                      (11,'20-ка','20-ка. "Марокко", 7-я серия'),
                      (12,'Физрук. Сезон 2, Серия 1','Физрук. Сезон 2. 2-я серия')]:
            a[i]=(a[i][0],normalized(x),x,*a[i][3:])
            b[i]=(b[i][0],normalized(y),y,*b[i][3:])
        s=evidence(a,b)
        self.assertEqual(s['detail_matches'],2)
        self.assertEqual(s['conflicts'],{'episode':1})
        self.assertFalse(safe_for_auto(s))

    def test_split_films_and_small_boundary_differences(self):
        a,b=rows(),rows()
        split=[]
        for r in a:
            t=r[0]
            split.extend([(*r[:3],t+1800,*r[4:]),(t+1800,*r[1:])])
        s=evidence(split,b)
        self.assertEqual(s['parts_left'],48)
        self.assertEqual(s['percent'],100)
        self.assertEqual(s['unmatched_left'],0)
        self.assertTrue(safe_for_auto(s))
        # The beginning and ending can move in opposite directions by 4 min.
        a,b=rows(),rows()
        r=b[10]
        b[10]=(r[0]+240,*r[1:3],r[3]-240,*r[4:])
        s=evidence(a,b)
        self.assertEqual(s['duration_agree'],48)
        self.assertTrue(safe_for_auto(s))

    def test_different_episodes_never_collapsed(self):
        from core.schedule_evidence import collapse_parts
        a=[(0,'','Физрук. 1-я серия',1800,'',''),
           (1800,'','Физрук. 2-я серия',3600,'','')]
        b=[(0,'','Физрук. 1-я серия',3600,'','')]
        self.assertEqual(collapse_parts(a,b),(a,0))


    def test_episode_caption_and_internal_quotes(self):
        from core.schedule_evidence import title_relation
        self.assertEqual(title_relation('Гормити. Серия 6','Гормити. 6-я серия - "Ветер перемен"'),'episode_detail')
        self.assertEqual(title_relation('Гормити. Серия 6','Гормити. 7-я серия - "Турнир"'),'episode')
        self.assertIsNone(title_relation('Гормити. 6-я серия - Ветер','Гормити. 6-я серия - Турнир'))
        self.assertEqual(title_key('Тайна волчьей пасти'),title_key('Тайна "Волчьей пасти"'))
        self.assertEqual(title_relation('Путь от боксера до тренера. Один на один','Один на один. Путь от боксера до тренера'),'reordered')

    def test_contextual_evidence_requires_anchors_and_matching_boundaries(self):
        from core.schedule_evidence import auto_evidence
        a=[(i*3600,normalized(f'Show {i}'),f'Show {i}',(i+1)*3600,'','') for i in range(72)]
        b=list(a)
        for i in range(42):
            x=b[i]
            name=x[2]+'. Дополнительное описание'
            b[i]=(x[0],normalized(name),name,*x[3:])
        s=evidence(a,b)
        self.assertEqual(s['percent'],100)
        self.assertEqual(s['anchor_count'],30)
        self.assertEqual(auto_evidence(s,contextual=True),'contextual')
        self.assertFalse(safe_for_auto(s))
        self.assertTrue(safe_for_auto(s,contextual=True))
        self.assertFalse(safe_for_auto(evidence(a[:48],b[:48]),contextual=True))
        b[50]=(b[50][0],'different','Different',*b[50][3:])
        self.assertFalse(safe_for_auto(evidence(a,b),contextual=True))

    def test_single_short_missing_entry_can_be_contextual(self):
        a=[(i*600,normalized(f'Гормити. Серия {i}'),f'Гормити. Серия {i}',(i+1)*600,'','') for i in range(420)]
        b=[]
        for i,x in enumerate(a):
            if i==200: continue
            name=f'Гормити. {i}-я серия - "Подзаголовок {i}"'
            b.append((x[0]+30,normalized(name),name,x[3]+30,'',''))
        s=evidence(a,b)
        self.assertEqual(s['unmatched_left'],1)
        self.assertEqual(s['episode_detail_matches'],419)
        self.assertTrue(safe_for_auto(s,contextual=True))
        self.assertFalse(safe_for_auto(s))
        # One replaced programme on both sides must still block automation.
        b.insert(200,(a[200][0],'regional news','Regional news',a[200][3],'',''))
        self.assertFalse(safe_for_auto(evidence(a,b),contextual=True))
