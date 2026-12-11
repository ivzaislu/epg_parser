from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo
from core.models import Channel, Programme

class Source:
    def __init__(self, config):
        self.zone = ZoneInfo(config['timezone'])
    def channels(self):
        return [Channel('1', 'ДЕМО — Новости'), Channel('2', 'ДЕМО — Кино')]
    def schedule(self, channel, day):
        start = datetime.combine(day, time(), self.zone)
        return [Programme(start+timedelta(hours=h), f'Тестовая передача {h//2+1}', start+timedelta(hours=h+2), 'Синтетические данные, не эфир.') for h in range(0,24,2)]
    def close(self): pass
