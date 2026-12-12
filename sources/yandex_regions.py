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
}
