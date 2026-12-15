from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo
from core.models import Channel, Programme

SOURCE_META = {'title': 'Демо (синтетические данные)', 'test_only': True, 'defaults': {'enabled': True, 'timezone': 'Europe/Moscow'}, 'fields': {}}

class Source:
    def __init__(self, config):
        self.zone = ZoneInfo(config['timezone'])
    def channels(self):
        return [Channel('1', 'ДЕМО — Новости'), Channel('2', 'ДЕМО — Кино')]
    def schedule(self, channel, day):
        start = datetime.combine(day, time(), self.zone)
        return [Programme(start+timedelta(hours=h), f'Тестовая передача {h//2+1}', start+timedelta(hours=h+2), 'Синтетические данные, не эфир.', category='Демо', subtitle='Тестовый выпуск', episode=str(h//2+1), rating='0+') for h in range(0,24,2)]
    def close(self): pass
