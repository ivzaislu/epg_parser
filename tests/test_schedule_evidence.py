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


    def test_report_punctuation_variants(self):
        from core.schedule_evidence import title_relation
        for a,b in [
            ('Пётр Вельяминов. Тени исчезают…','Пётр Вельяминов. Тени исчезают'),
            ('Финник. Серия 3','Финник (. 3-я серия'),
            ('Такси 5','Такси-5'),
            ('Фиксики: Большой секрет','Фиксики. Большой секрет'),
            ('Доспехи Бога 2: Операция Кондор','Доспехи Бога-2: Операция Кондор'),
            ('Олли: Веселый грузовичок. Серия 39','Олли - весёлый грузовичок. 39-я серия'),
            ('У матросов нет вопросов!','У матросов нет вопросов'),
            ('Мальчик с пальчик','Мальчик-с-пальчик'),
        ]:
            self.assertEqual(title_relation(a,b),'exact',(a,b))
        self.assertEqual(title_relation('Следствие вели... Серия 299','Следствие вели... 299-я серия - "Приговорённые"'),'episode_detail')
        self.assertEqual(title_relation('Ура Бобру!','Ура Бобру! Бутафорский костёр'),'detail')
        self.assertEqual(title_relation('Что будет, если...','Что будет, если... Киборги'),'detail')
        self.assertEqual(title_relation('Сделано в Японии. Нереалити шоу','Нереалити шоу: сделано в Японии'),'reordered')
        self.assertEqual(title_relation('Барби. Приключения в доме мечты. Сезон 1, Серия 18','Приключения Барби в доме мечты. Сезон 1. 18-я серия'),'reordered')
        self.assertNotEqual(title_key('Такси 4'),title_key('Такси-5'))
        self.assertNotEqual(title_key('Температура -2'),title_key('Температура 2'))

    def test_season_suffix_and_episode_ranges(self):
        from core.schedule_evidence import title_relation
        self.assertEqual(title_relation('Двое из ларца. Сезон 2, Серия 9','Двое из ларца-2. 9-я серия - "Миллионер: Часть 1-я"'),'detail')
        self.assertEqual(title_relation('Прииск. Сезон 2, Серия 5','Прииск-3. 5-я серия'),'episode')
        self.assertEqual(title_relation('Гранд отель. Сезон 3, Серия 1','Гранд отель. Сезон 3. 11-я - 14-я серии'),'episode')
        self.assertEqual(title_relation('В поисках утраченного искусства. Сезон 1, Серия 1','В поисках утраченного искусства. Сезон 1. 1-я - 3-я серии'),'detail')

    def test_sparse_schedule_gap_not_replacement(self):
        from core.schedule_evidence import auto_evidence
        a=[(i*7200,normalized(f'Film {i}'),f'Film {i}',i*7200+3000,'','') for i in range(35)]
        b=[r for i,r in enumerate(a) if i!=10]
        s=evidence(a,b)
        self.assertTrue(s['missing_intervals_only'])
        self.assertEqual(auto_evidence(s,contextual=True),'gap')
        self.assertFalse(safe_for_auto(s))
        b.insert(10,(a[10][0],'other','Other',a[10][3],'',''))
        self.assertFalse(evidence(a,b)['missing_intervals_only'])
        self.assertFalse(safe_for_auto(evidence(a,b),contextual=True))
        # Even a matched neighbouring title covering the absent programme
        # is conflicting coverage, not an actual gap.
        b=[r for i,r in enumerate(a) if i!=10]
        r=b[9]
        b[9]=(*r[:3],a[10][3],*r[4:])
        self.assertFalse(evidence(a,b)['missing_intervals_only'])
        self.assertFalse(safe_for_auto(evidence(a,b),contextual=True))


    def test_mixed_script_and_symbols_from_reports(self):
        from core.schedule_evidence import title_relation
        self.assertEqual(title_relation('Смешарики. Пин-код. Серия 19','Смешарики. Пин-Kод. 19-я серия'),'exact')
        self.assertEqual(title_relation('Любовный напиток №9','Любовный напиток № 9'),'exact')
        self.assertEqual(title_relation('Плейлист | ЗИМА','Плейлист. Зима'),'exact')
        self.assertNotEqual(title_key('Температура -2'),title_key('Температура 2'))
        self.assertNotEqual(title_key('Семь дней+'),title_key('Семь дней'))

    def test_duration_conflict_visible_before_formatting(self):
        a,b=rows(),rows(formatting=True)
        b[-1]=(*b[-1][:3],b[-1][3]+3600,*b[-1][4:])
        s=evidence(a,b)
        self.assertEqual(s['percent'],100)
        self.assertEqual(s['differences'][0]['kind'],'duration')
        self.assertFalse(safe_for_auto(s,contextual=True))

    def test_long_confirmed_film_gap(self):
        from core.schedule_evidence import auto_evidence
        a=[(i*7200,normalized(f'Film {i}'),f'Film {i}',i*7200+6540,'','') for i in range(35)]
        b=[r for i,r in enumerate(a) if i!=10]
        s=evidence(a,b)
        self.assertEqual(auto_evidence(s,contextual=True),'gap')
        self.assertFalse(safe_for_auto(s))
        b.insert(10,(a[10][0],'other','Other',a[10][3],'',''))
        self.assertFalse(safe_for_auto(evidence(a,b),contextual=True))


    def test_explicit_comparison_boundary_not_arbitrary_last_row(self):
        from core.schedule_evidence import auto_evidence
        a=[(i*3600,normalized(f'Film {i}'),f'Film {i}',(i+1)*3600,'','') for i in range(72)]
        b=list(a)
        end=a[-1][0]+1200
        b[-1]=(*b[-1][:3],end,*b[-1][4:])
        exact=compare([r[:3] for r in a],[r[:3] for r in b])
        s=analyse(a,b,exact,window_end=end)
        self.assertEqual(s['duration_explained'],{'boundary':1})
        self.assertEqual(s['duration_agree'],71)
        self.assertEqual(s['duration_known'],72)
        self.assertEqual(auto_evidence(s,contextual=True),'duration_boundary')
        self.assertFalse(safe_for_auto(s))
        self.assertFalse(safe_for_auto(analyse(a,b,exact),contextual=True))
        self.assertFalse(safe_for_auto(analyse(a,b,exact,window_end=end+60),contextual=True))

    def test_small_internal_end_difference_requires_both_neighbours(self):
        from core.schedule_evidence import auto_evidence
        a=[(i*3600,normalized(f'Film {i}'),f'Film {i}',(i+1)*3600,'','') for i in range(72)]
        b=list(a)
        b[20]=(*b[20][:3],b[20][3]-480,*b[20][4:])
        s=evidence(a,b)
        self.assertEqual(s['duration_explained'],{'adjacent':1})
        self.assertEqual(auto_evidence(s,contextual=True),'duration_boundary')
        self.assertFalse(safe_for_auto(s))
        b[21]=(b[21][0],'other','Other',b[21][3],'','')
        s=evidence(a,b)
        self.assertFalse(s['duration_explained'])
        self.assertEqual(s['conflicts'],{'duration':1})
        self.assertFalse(safe_for_auto(s,contextual=True))

    def test_multiple_explanations_do_not_auto_merge(self):
        a=[(i*3600,normalized(f'Film {i}'),f'Film {i}',(i+1)*3600,'','') for i in range(72)]
        b=list(a)
        for i in (20,40):
            b[i]=(*b[i][:3],b[i][3]-480,*b[i][4:])
        s=evidence(a,b)
        self.assertEqual(s['duration_explained'],{'adjacent':2})
        self.assertFalse(safe_for_auto(s,contextual=True))


    def test_explicit_ranges_and_unnumbered_blocks(self):
        from core.schedule_evidence import collapse_episode_blocks
        a=[(i*3600,normalized(f'Метод Фрейда. Серия {i+1}'),f'Метод Фрейда. Серия {i+1}',(i+1)*3600,'','') for i in range(4)]
        b=[(0,'метод фрейда','Метод Фрейда. 1-я - 4-я серии',14400,'','')]
        rows2,count,weak=collapse_episode_blocks(a,b)
        self.assertEqual((len(rows2),count,weak),(1,3,0))
        self.assertEqual(title_key(rows2[0][2]),title_key(b[0][2]))
        a2=[(r[0],'метод фрейда','Метод Фрейда',*r[3:]) for r in a]
        self.assertEqual(collapse_episode_blocks(a2,b)[1:],(3,1))
        bad=list(a)
        bad[2]=(bad[2][0],'wrong','Метод Фрейда. Серия 9',*bad[2][3:])
        self.assertEqual(collapse_episode_blocks(bad,b),(bad,0,0))
        bad=list(a)
        bad[1]=(*bad[1][:3],bad[1][3]-300,*bad[1][4:])
        self.assertEqual(collapse_episode_blocks(bad,b),(bad,0,0))

    def test_episode_caption_with_different_separators(self):
        from core.schedule_evidence import title_relation
        self.assertEqual(title_relation('Олли: Веселый грузовичок. Серия 39','Олли - весёлый грузовичок. 39-я серия - "Сервис и суп"'),'episode_detail')
        self.assertEqual(title_relation('Олли: Веселый грузовичок. Серия 39','Олли - весёлый грузовичок. 40-я серия - "Стирка-Мэн"'),'episode')


    def test_shift_direction_and_examples_are_relative(self):
        for offset in (-7200,-3600,3600,7200):
            s=evidence(rows(),rows(offset=offset))
            shift=s['shift']
            self.assertEqual(shift['minutes'],offset//60)
            self.assertEqual(shift['percent'],100)
            self.assertGreaterEqual(shift['overlap_hours'],24)
            self.assertTrue(shift['examples'])
            from datetime import datetime
            for example in shift['examples']:
                delta=datetime.fromisoformat(example['right_start'])-datetime.fromisoformat(example['left_start'])
                self.assertEqual(delta.total_seconds(),offset)
                self.assertEqual(example['left'],example['right'])
            self.assertFalse(safe_for_auto(s,contextual=True))


    def test_long_internal_missing_tail_with_two_neighbours_on_each_side(self):
        from core.schedule_evidence import auto_evidence
        a=[(i*7200,normalized(f'Film {i}'),f'Film {i}',(i+1)*7200,'','') for i in range(40)]
        b=list(a)
        b[20]=(*b[20][:3],b[20][3]-2400,*b[20][4:])
        s=evidence(a,b)
        self.assertEqual(s['percent'],100)
        self.assertEqual(s['duration_explained'],{'tail_gap':1})
        self.assertEqual(s['duration_agree'],39)
        self.assertEqual(auto_evidence(s,contextual=True),'duration_tail_gap')
        self.assertFalse(safe_for_auto(s))
        self.assertEqual(s['differences'][0]['right_context']['next']['title'],'Film 21')
        # A true replacement, multiple discrepancies, missing context or
        # an arbitrarily short remaining record cannot authorize a merge.
        c=list(b)
        c[22]=(c[22][0],'other','Other',*c[22][3:])
        self.assertFalse(safe_for_auto(evidence(a,c),contextual=True))
        c=list(b);c[30]=(*c[30][:3],c[30][3]-2400,*c[30][4:])
        self.assertFalse(safe_for_auto(evidence(a,c),contextual=True))
        c=list(a);c[-1]=(*c[-1][:3],c[-1][3]-2400,*c[-1][4:])
        s=evidence(a,c)
        self.assertEqual(s['conflicts'],{'duration':1})
        self.assertTrue(s['differences'][0]['right_context']['last_available'])
        self.assertFalse(safe_for_auto(s,contextual=True))
        c=list(a);c[20]=(*c[20][:3],c[20][0]+900,*c[20][4:])
        self.assertFalse(safe_for_auto(evidence(a,c),contextual=True))
        self.assertFalse(safe_for_auto(evidence(a[:29],b[:29]),contextual=True))


    def test_promotional_cast_wrapper_preserves_title_and_numbers(self):
        from core.schedule_evidence import title_relation
        promo='Владимир Жеребцов, Леонид Каневский и Мария Берсенева в детективном сериале "Райский. Продолжение".'
        self.assertEqual(title_relation(promo,'Райский. Продолжение'),'detail')
        self.assertIsNone(title_relation(promo,'Райский'))
        self.assertIsNone(title_relation(promo,'Райский. Начало'))
        self.assertIsNone(title_relation('-2026. Анна Ковальчук в детективном сериале "Тайны следствия".','Тайны следствия-26'))
        self.assertEqual(title_relation('Анна Ковальчук в сериале «Тайны следствия. Серия 5»','Тайны следствия. Серия 6'),'episode')

    def test_bounded_editorial_variants(self):
        from core.schedule_evidence import title_relation
        self.assertEqual(title_relation('Адские перевозки. Сезон 6. Серия 13','Адские грузоперевозки. Сезон 6. 13-я серия'),'detail')
        self.assertEqual(title_relation('Адские перевозки. Сезон 6. Серия 13','Адские грузоперевозки. Сезон 6. 14-я серия'),'episode')
        self.assertEqual(title_relation('Адские перевозки. Сезон 6. Серия 13','Адские грузоперевозки. Сезон 5. 13-я серия'),'episode')
        self.assertIsNone(title_relation('Адские перевозки','Адские грузоперевозки'))
        self.assertEqual(title_relation('Вне зоны доступа','Россия вне зоны доступа. Китай. Юньнань: душа Поднебесной'),'detail')
        self.assertIsNone(title_relation('Вне зоны доступа. Байкал','Россия вне зоны доступа. Китай'))
        self.assertIsNone(title_relation('Учитель в законе. Продолжение. Серия 1','Учитель в законе 2. 1-я серия'))

    def test_sports_team_and_component_order_is_contextual(self):
        from core.schedule_evidence import title_relation
        a='Кванджу - Сеул И-Ланд. Футбол. Чемпионат Южной Кореи К-Лига 1. Плей-офф'
        b='Футбол. Чемпионат Южной Кореи К-Лига 1. Плей-офф. Сеул И-Ланд - Кванджу'
        self.assertEqual(title_relation(a,b),'reordered')
        self.assertIsNone(title_relation(a,b.replace('Плей-офф','Финал')))
        self.assertIsNone(title_relation(a,b.replace('Кванджу','Другой клуб')))
        c='Вашаш (Венгрия) - Левалуа Париж (Франция). Волейбол. Лига чемпионов. Женщины. Прямая трансляция'
        d='Волейбол. Лига чемпионов. Женщины. Прямая трансляция. Вашаш (Венгрия) - Левалуа Париж (Франция)'
        self.assertEqual(title_relation(c,d),'reordered')
        self.assertIsNone(title_relation(c,d.replace('Женщины','Мужчины')))
        self.assertIsNone(title_relation(c,d.replace('Прямая трансляция','Повтор')))

    def test_editorial_variants_do_not_create_strict_anchors(self):
        a,b=rows(),rows()
        for i in range(len(a)):
            x=f'Адские перевозки. Сезон 6. Серия {i+1}'
            y=f'Адские грузоперевозки. Сезон 6. {i+1}-я серия'
            a[i]=(a[i][0],normalized(x),x,*a[i][3:])
            b[i]=(b[i][0],normalized(y),y,*b[i][3:])
        s=evidence(a,b)
        self.assertEqual(s['percent'],100)
        self.assertEqual(s['detail_matches'],48)
        self.assertEqual(s['anchor_count'],0)
        self.assertFalse(safe_for_auto(s,contextual=True))


    def test_diverse_aligned_sequence_with_few_exact_anchors(self):
        from core.schedule_evidence import auto_evidence,sequence_proof
        a=[];b=[];start=0
        for i in range(120):
            seconds=[20,25,30,35,40,45,50,55][i%8]*60
            title=f'Цикл передач {i%13}'
            detailed=title if i%8==0 else title+f'. Выпуск о городе {i}'
            a.append((start,normalized(title),title,start+seconds,'',''))
            b.append((start,normalized(detailed),detailed,start+seconds,'',''))
            start+=seconds
        s=evidence(a,b)
        self.assertEqual(s['anchor_count'],15)
        self.assertEqual(s['sequence_distinct_transitions'],13)
        self.assertEqual(s['sequence_duration_bands'],8)
        self.assertEqual(s['sequence_coverage_percent'],100)
        self.assertEqual(auto_evidence(s,contextual=True),'sequence')
        self.assertFalse(safe_for_auto(s))
        self.assertFalse(sequence_proof(evidence(a[:64],b[:64])))
        self.assertTrue(sequence_proof(evidence(a[:64],b[:64]),fresh=True))
        c=list(b);c[60]=(*c[60][:1],'other','Other',*c[60][3:])
        self.assertFalse(sequence_proof(evidence(a,c)))
        c=list(b);c[60]=(*c[60][:3],None,*c[60][4:])
        self.assertFalse(sequence_proof(evidence(a,c)))
        c=list(b);c[60]=(*c[60][:3],c[60][3]-180,*c[60][4:])
        self.assertFalse(sequence_proof(evidence(a,c)))

    def test_uniform_cadence_or_repeated_single_cycle_is_not_sequence_proof(self):
        from core.schedule_evidence import sequence_proof
        a=[];b=[]
        for i in range(100):
            title=f'Цикл {i%13}'
            detailed=title if i%8==0 else title+'. Описание'
            a.append((i*3600,normalized(title),title,(i+1)*3600,'',''))
            b.append((i*3600,normalized(detailed),detailed,(i+1)*3600,'',''))
        self.assertFalse(sequence_proof(evidence(a,b)))
        a=[];b=[];start=0
        for i in range(120):
            seconds=[20,25,30,35,40,45,50,55][i%8]*60
            title='Единственный цикл'
            detailed=title if i%8==0 else title+f'. Выпуск {i}'
            a.append((start,normalized(title),title,start+seconds,'',''))
            b.append((start,normalized(detailed),detailed,start+seconds,'',''))
            start+=seconds
        self.assertFalse(sequence_proof(evidence(a,b)))


    def test_tail_gap_anchor_fraction_excludes_only_the_proven_gap(self):
        from core.schedule_evidence import auto_evidence
        a=[(i*7200,normalized(f'Film {i}'),f'Film {i}',(i+1)*7200,'','') for i in range(55)]
        b=list(a)
        b[20]=(*b[20][:3],b[20][3]-2400,*b[20][4:])
        for i in (0,5,10,30,40):
            title=b[i][2]+'. Дополнение'
            b[i]=(b[i][0],normalized(title),title,*b[i][3:])
        s=evidence(a,b)
        self.assertEqual(s['anchor_count'],49)
        self.assertEqual(s['duration_explained'],{'tail_gap':1})
        self.assertEqual(auto_evidence(s,contextual=True),'duration_tail_gap')
        title=b[45][2]+'. Дополнение'
        b[45]=(b[45][0],normalized(title),title,*b[45][3:])
        self.assertFalse(safe_for_auto(evidence(a,b),contextual=True))

    def test_split_diagnostics_preserve_conflicting_metadata_and_raw_intervals(self):
        a,b=rows(),rows()
        start=a[10][0]; stop=a[10][3]
        title='English-911'
        a[10:11]=[(start,normalized(title),title,start+300,'','Part one'),
                  (start+300,normalized(title),title,stop,'','Part two')]
        b[10]=(start,normalized(title),title,stop,'','')
        s=evidence(a,b)
        self.assertEqual(s['parts_left'],0)
        self.assertFalse(safe_for_auto(s,contextual=True))
        mismatch=next(x for x in s['differences'] if x['kind']=='duration')
        self.assertEqual(mismatch['left_context']['current']['subtitle'],'Part one')
        self.assertEqual([x['subtitle'] for x in mismatch['raw_left_overlap']['events']],
                         ['Part one','Part two'])
        missing=next(x for x in s['differences'] if x['kind']=='unmatched')
        self.assertEqual(missing['raw_event']['subtitle'],'Part two')
        self.assertEqual(missing['raw_opposing_overlap']['events'][0]['title'],title)

    def test_overlap_diagnostics_are_bounded(self):
        from core.schedule_evidence import raw_overlap_context
        event=(0,'','Long',3600,'','')
        short=[(i*60,'','Short',i*60+60,'','') for i in range(60)]
        result=raw_overlap_context(event,short)
        self.assertEqual(result['count'],60)
        self.assertEqual(len(result['events']),8)
        self.assertTrue(result['truncated'])

    def test_short_repeated_english_class_records_preserve_exact_boundaries(self):
        from core.schedule_evidence import collapse_parts
        # Observed English-911 boundaries in the 13 December diagnostic.
        def event(start,stop,title='English-911'):
            return (start,normalized(title),title,stop,'','')
        block=[event(180,480),event(480,780),event(780,1080),
               event(1080,1440),event(1440,1680,'Evolution'),
               event(1680,3600,'Other lesson')]
        self.assertEqual(collapse_parts(block,block),(block,0))
        a,b=rows(),rows()
        for target in (a,b):
            target[10:11]=[event(36000+x[0],36000+x[3],x[2]) for x in block]
        before=(list(a),list(b))
        for left,right in ((a,b),(b,a)):
            s=evidence(left,right)
            self.assertEqual((s['parts_left'],s['parts_right']),(0,0))
            self.assertEqual(s['percent'],100)
            self.assertEqual(s['duration_agree'],s['matched'])
            self.assertEqual(s['conflicts'],{})
            self.assertTrue(safe_for_auto(s))
        self.assertEqual((a,b),before)

    def test_genuine_short_split_matches_symmetrically(self):
        from core.schedule_evidence import collapse_parts
        a=[(0,'','English-911',300,''),
           (300,'','English-911',600,''),
           (600,'','English-911',960,'')]
        a=[(*r,'') for r in a]
        b=[(0,'','English-911',960,'','')]
        self.assertEqual(collapse_parts(a,b),(b,2))
        self.assertEqual(collapse_parts(b,a),(b,0))
        # One real episode or subtitle conflict must remain visible.
        bad=list(a)
        bad[1]=(*bad[1][:4],'2','')
        self.assertEqual(collapse_parts(bad,b),(bad,0))
        # A nearby record cannot serve as confirmation of an earlier part.
        shifted=[(300,'','English-911',960,'','')]
        self.assertEqual(collapse_parts(a,shifted),([a[0],shifted[0]],1))

    def test_collapse_rejects_competing_overlapping_opponent(self):
        from core.schedule_evidence import collapse_parts
        a=[(0,'','Film',1800,'',''),(1800,'','Film',3600,'','')]
        b=[(0,'','Film',3600,'',''),(1800,'','Other',3600,'','')]
        self.assertEqual(collapse_parts(a,b),(a,0))

    def test_isolated_long_boundary_recovery_is_contextual_only(self):
        from core.schedule_evidence import auto_evidence
        a,b=rows(),rows()
        # A long film starts six minutes later; its end is unchanged.
        # The previous programme starts two minutes later and absorbs
        # the boundary difference. Its ordinary duration still agrees.
        i=20
        p=b[i-1]; q=b[i]
        b[i-1]=(p[0]+120,*p[1:3],p[3]+360,*p[4:])
        b[i]=(q[0]+360,*q[1:])
        # Extend the observation beyond 48 hours (48 hourly records span 47h).
        for k in range(48,72):
            t=f'Film {k}'
            row=(k*3600,normalized(t),t,(k+1)*3600,'','')
            a.append(row); b.append(row)
        before=(list(a),list(b))
        for left,right in ((a,b),(b,a)):
            s=evidence(left,right)
            self.assertEqual(s['contextual_boundary_matches'],1)
            self.assertEqual(s['percent'],100)
            self.assertEqual(s['anchor_count'],71)
            self.assertEqual(s['duration_agree'],72)
            self.assertEqual(s['conflicts'],{})
            self.assertEqual(auto_evidence(s,contextual=True),'contextual_boundary')
            self.assertFalse(safe_for_auto(s))
            self.assertEqual(s['differences'][0]['kind'],'contextual_boundary')
        self.assertEqual((a,b),before)
        from core.pair_evidence import strong_content
        self.assertFalse(strong_content(evidence(a,b)))

    def test_boundary_recovery_rejects_conflicts_and_unbracketed_rows(self):
        from core.schedule_evidence import matching,contextual_boundary_pairs
        a,b=rows(),rows()
        i=20
        p=b[i-1]; q=b[i]
        b[i-1]=(p[0]+120,*p[1:3],p[3]+360,*p[4:])
        b[i]=(q[0]+360,*q[1:])
        def recovered(x,y):
            aa,bb,pairs,_=matching(x,y)
            return contextual_boundary_pairs(aa,bb,pairs)
        self.assertEqual(recovered(a,b),[(i,i)])
        c=list(b); c[i]=(*c[i][:4],'2','')
        d=list(a); d[i]=(*d[i][:4],'1','')
        self.assertEqual(recovered(d,c),[])
        c=list(b); c[i]=(*c[i][:1],'replacement','Replacement',*c[i][3:])
        self.assertEqual(recovered(a,c),[])
        c=list(b); c[i-1]=(*c[i-1][:3],c[i-1][3]-180,*c[i-1][4:])
        self.assertEqual(recovered(a,c),[])
        self.assertEqual(recovered(a[:i+1],b[:i+1]),[])
        c=list(b); c[i+1]=(*c[i+1][:1],'replacement','Replacement',*c[i+1][3:])
        self.assertEqual(recovered(a,c),[])

    def test_boundary_recovery_does_not_relax_short_programmes_or_shift_detection(self):
        from core.schedule_evidence import matching,contextual_boundary_pairs
        a=[(i*900,normalized(f'Show {i}'),f'Show {i}',(i+1)*900,'','') for i in range(100)]
        b=list(a)
        p=b[19]; q=b[20]
        b[19]=(*p[:3],p[3]+360,*p[4:])
        b[20]=(q[0]+360,*q[1:])
        aa,bb,pairs,_=matching(a,b)
        self.assertEqual(contextual_boundary_pairs(aa,bb,pairs),[])
        s=evidence(rows(),rows(offset=7200))
        self.assertEqual(s['shift']['minutes'],120)
        self.assertEqual(s['contextual_boundary_matches'],0)
