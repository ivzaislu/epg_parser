"""Known Yandex regional assignments verified by successful schedule retrieval on Johann.
These are alternatives after a recorded Moscow regional refusal, not probes.
Do not infer assignments for similar names or other channel IDs.
"""
VERIFIED_REGIONS = {
    '24': {'region':'66','timezone':'Asia/Omsk','url':'https://tv.yandex.ru/channel/12-kanal-24'},
    '1551': {'region':'66','timezone':'Asia/Omsk','url':'https://tv.yandex.ru/channel/omsktv-1551'},
    '1481': {'region':'63','timezone':'Asia/Irkutsk','url':'https://tv.yandex.ru/channel/nts-1481'},
    '1464': {'region':'68','timezone':'Asia/Chita','url':'https://tv.yandex.ru/channel/rtk-zabaykale-1464'},
    '1418': {'region':'54','timezone':'Asia/Yekaterinburg','url':'https://tv.yandex.ru/channel/4-kanal-1418'},
    '1413': {'region':'46','timezone':'Europe/Kirov','url':'https://tv.yandex.ru/channel/devyatka-1413'},
    '1412': {'region':'79','timezone':'Asia/Magadan','url':'https://tv.yandex.ru/channel/kolyma-plyus-1412'},
    '1409': {'region':'62','timezone':'Asia/Krasnoyarsk','url':'https://tv.yandex.ru/channel/7-kanal-krasnoyarsk-1409'},
    '1407': {'region':'56','timezone':'Asia/Yekaterinburg','url':'https://tv.yandex.ru/channel/ural1-1407'},
    '1406': {'region':'62','timezone':'Asia/Krasnoyarsk','url':'https://tv.yandex.ru/channel/telekanal-prima-1406'},
    '1393': {'region':'12','timezone':'Europe/Moscow','url':'https://tv.yandex.ru/channel/region-67-1393'},
    '1391': {'region':'76','timezone':'Asia/Vladivostok','url':'https://tv.yandex.ru/channel/habarovsk-1391'},
    '1375': {'region':'50','timezone':'Asia/Yekaterinburg','url':'https://tv.yandex.ru/channel/rifey-tv-1375'},
    # Region confirmed: 3 days saved, 5 explicitly not published (2026-12-12).
    '1390': {'region':'42','timezone':'Europe/Moscow','url':'https://tv.yandex.ru/channel/mordoviya-24-1390'},
    '1371': {'region':'1091','timezone':'Asia/Yekaterinburg','url':'https://tv.yandex.ru/channel/samotlor-1371'},
    # Johann, 2026-12-12: 14 complete, 4 partial with only not_published days.
    '1384': {'region':'11436','timezone':'Asia/Yakutsk','url':'https://tv.yandex.ru/channel/almaznyy-kray-1384'},
    '1376': {'region':'146','timezone':'Europe/Simferopol','url':'https://tv.yandex.ru/channel/krym-24-1376'},
    '1270': {'region':'22','timezone':'Europe/Kaliningrad','url':'https://tv.yandex.ru/channel/kaskad-24-1270'},
    '1249': {'region':'42','timezone':'Europe/Moscow','url':'https://tv.yandex.ru/channel/ntm-narodnoe-televidenie-mordovii-1249'},
    '1236': {'region':'20','timezone':'Europe/Moscow','url':'https://tv.yandex.ru/channel/region-29-1236'},
    '1234': {'region':'49','timezone':'Europe/Moscow','url':'https://tv.yandex.ru/channel/ekspress-1234'},
    '1233': {'region':'47','timezone':'Europe/Moscow','url':'https://tv.yandex.ru/channel/vremya-n-1233'},
    '1190': {'region':'192','timezone':'Europe/Moscow','url':'https://tv.yandex.ru/channel/guberniya-33-1190'},
    '1183': {'region':'195','timezone':'Europe/Ulyanovsk','url':'https://tv.yandex.ru/channel/reporter-73-1183'},
    '1167': {'region':'43','timezone':'Europe/Moscow','url':'https://tv.yandex.ru/channel/efir-1167'},
    '1139': {'region':'172','timezone':'Asia/Yekaterinburg','url':'https://tv.yandex.ru/channel/tamyr-tv-1139'},
    '1138': {'region':'9','timezone':'Europe/Moscow','url':'https://tv.yandex.ru/channel/vot-tv-lipeck-1138'},
    '1170': {'region':'66','timezone':'Asia/Omsk','url':'https://tv.yandex.ru/channel/obkom-1170'},
    '1602': {'region':'163','timezone':'Asia/Almaty','url':'https://tv.yandex.ru/channel/tnt4-international-1602'},
    '1240': {'region':'163','timezone':'Asia/Almaty','url':'https://tv.yandex.ru/channel/tnt-international-1240'},
    '1416': {'region':'163','timezone':'Asia/Almaty','url':'https://tv.yandex.ru/channel/dom-kino-int-1416'},
    '1262': {'region':'10309','timezone':'Asia/Bishkek','url':'https://tv.yandex.ru/channel/pyatnica-international-1262'},
    '1330': {'region':'74','timezone':'Asia/Yakutsk','url':'https://tv.yandex.ru/channel/yakutiya24-1330'},
}
