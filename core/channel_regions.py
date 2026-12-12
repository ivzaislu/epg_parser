"""Explicit regional assignments, never automatic regional probing."""
import json,re
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo
from core.progress import collection_scope

# Common Russian city/region IDs from the official Yandex Webmaster directory:
# https://www.yandex.ru/dev/webmaster/doc/ru/reference/feeds-regions
# IANA timezones are supplied locally. A code is not proof of TV availability.
CITIES=[
    {'name':'Москва','region':'213','timezone':'Europe/Moscow'},
    {'name':'Москва и Московская область','region':'1','timezone':'Europe/Moscow'},
    {'name':'Санкт-Петербург','region':'2','timezone':'Europe/Moscow'},
    {'name':'Архангельск','region':'20','timezone':'Europe/Moscow'},
    {'name':'Астрахань','region':'37','timezone':'Europe/Astrakhan'},
    {'name':'Барнаул','region':'197','timezone':'Asia/Barnaul'},
    {'name':'Белгород','region':'4','timezone':'Europe/Moscow'},
    {'name':'Благовещенск','region':'77','timezone':'Asia/Yakutsk'},
    {'name':'Брянск','region':'191','timezone':'Europe/Moscow'},
    {'name':'Великий Новгород','region':'24','timezone':'Europe/Moscow'},
    {'name':'Владивосток','region':'75','timezone':'Asia/Vladivostok'},
    {'name':'Владикавказ','region':'33','timezone':'Europe/Moscow'},
    {'name':'Владимир','region':'192','timezone':'Europe/Moscow'},
    {'name':'Волгоград','region':'38','timezone':'Europe/Volgograd'},
    {'name':'Вологда','region':'21','timezone':'Europe/Moscow'},
    {'name':'Воронеж','region':'193','timezone':'Europe/Moscow'},
    {'name':'Грозный','region':'1106','timezone':'Europe/Moscow'},
    {'name':'Екатеринбург','region':'54','timezone':'Asia/Yekaterinburg'},
    {'name':'Иваново','region':'5','timezone':'Europe/Moscow'},
    {'name':'Иркутск','region':'63','timezone':'Asia/Irkutsk'},
    {'name':'Йошкар-Ола','region':'41','timezone':'Europe/Moscow'},
    {'name':'Казань','region':'43','timezone':'Europe/Moscow'},
    {'name':'Калининград','region':'22','timezone':'Europe/Kaliningrad'},
    {'name':'Кемерово','region':'64','timezone':'Asia/Novokuznetsk'},
    {'name':'Кострома','region':'7','timezone':'Europe/Moscow'},
    {'name':'Краснодар','region':'35','timezone':'Europe/Moscow'},
    {'name':'Красноярск','region':'62','timezone':'Asia/Krasnoyarsk'},
    {'name':'Курган','region':'53','timezone':'Asia/Yekaterinburg'},
    {'name':'Курск','region':'8','timezone':'Europe/Moscow'},
    {'name':'Липецк','region':'9','timezone':'Europe/Moscow'},
    {'name':'Махачкала','region':'28','timezone':'Europe/Moscow'},
    {'name':'Мурманск','region':'23','timezone':'Europe/Moscow'},
    {'name':'Назрань','region':'1092','timezone':'Europe/Moscow'},
    {'name':'Нальчик','region':'30','timezone':'Europe/Moscow'},
    {'name':'Нижний Новгород','region':'47','timezone':'Europe/Moscow'},
    {'name':'Новосибирск','region':'65','timezone':'Asia/Novosibirsk'},
    {'name':'Омск','region':'66','timezone':'Asia/Omsk'},
    {'name':'Орёл','region':'10','timezone':'Europe/Moscow'},
    {'name':'Оренбург','region':'48','timezone':'Asia/Yekaterinburg'},
    {'name':'Пенза','region':'49','timezone':'Europe/Moscow'},
    {'name':'Пермь','region':'50','timezone':'Asia/Yekaterinburg'},
    {'name':'Псков','region':'25','timezone':'Europe/Moscow'},
    {'name':'Ростов-на-Дону','region':'39','timezone':'Europe/Moscow'},
    {'name':'Рязань','region':'11','timezone':'Europe/Moscow'},
    {'name':'Самара','region':'51','timezone':'Europe/Samara'},
    {'name':'Саранск','region':'42','timezone':'Europe/Moscow'},
    {'name':'Смоленск','region':'12','timezone':'Europe/Moscow'},
    {'name':'Сочи','region':'239','timezone':'Europe/Moscow'},
    {'name':'Ставрополь','region':'36','timezone':'Europe/Moscow'},
    {'name':'Сургут','region':'973','timezone':'Asia/Yekaterinburg'},
    {'name':'Тамбов','region':'13','timezone':'Europe/Moscow'},
    {'name':'Тверь','region':'14','timezone':'Europe/Moscow'},
    {'name':'Томск','region':'67','timezone':'Asia/Tomsk'},
    {'name':'Тула','region':'15','timezone':'Europe/Moscow'},
    {'name':'Ульяновск','region':'195','timezone':'Europe/Ulyanovsk'},
    {'name':'Уфа','region':'172','timezone':'Asia/Yekaterinburg'},
    {'name':'Хабаровск','region':'76','timezone':'Asia/Vladivostok'},
    {'name':'Чебоксары','region':'45','timezone':'Europe/Moscow'},
    {'name':'Челябинск','region':'56','timezone':'Asia/Yekaterinburg'},
    {'name':'Черкесск','region':'1104','timezone':'Europe/Moscow'},
    {'name':'Ярославль','region':'16','timezone':'Europe/Moscow'},
]
PATH=re.compile(r'^/(?:(\d{1,8})/)?channel/([a-zA-Z0-9_-]+)-(\d+)/?$')

def channel_link(url,cid):
    if not isinstance(url,str) or len(url)>1024 or any(ord(c)<33 or c in '\\<>"' for c in url):
        raise ValueError('Некорректная ссылка')
    p=urlsplit(url)
    m=PATH.fullmatch(p.path)
    if p.scheme!='https' or p.netloc!='tv.yandex.ru' or not m or m[3]!=cid:
        raise ValueError('Нужна HTTPS-ссылка Яндекс.Телепрограммы с тем же ID канала')
    return m[1] or '', 'https://tv.yandex.ru/channel/'+m[2]+'-'+cid

def validate(data,cid):
    if not re.fullmatch(r'\d{1,12}',cid): raise ValueError('Invalid channel ID')
    region=str(data.get('region','')).strip()
    zone=data.get('timezone','')
    url=data.get('url','').strip()
    excluded=data.get('excluded',False)
    if type(excluded) is not bool: raise ValueError('Invalid exclusion')
    if url:
        from_url,url=channel_link(url,cid)
        if from_url and region and from_url!=region: raise ValueError('Регион ссылки не совпадает с выбранным')
        region=from_url or region
    if region and not re.fullmatch(r'\d{1,8}',region): raise ValueError('Invalid region')
    if region:
        try: ZoneInfo(zone)
        except (ValueError,TypeError,KeyError): raise ValueError('Укажите часовой пояс региона')
    elif zone: raise ValueError('Укажите регион')
    return {'region':region,'timezone':zone,'url':url,'excluded':excluded}

class Regions:
    def __init__(self,store):
        self.store=store
        with store.db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS channel_regions (channel TEXT PRIMARY KEY, payload TEXT NOT NULL)')
    def all(self):
        with self.store.db() as db:
            return {cid:json.loads(raw) for cid,raw in db.execute('SELECT channel,payload FROM channel_regions')}
    def set(self,cid,data):
        value=validate(data,cid)
        with self.store.db() as db:
            if not any(value.values()): db.execute('DELETE FROM channel_regions WHERE channel=?',(cid,))
            else: db.execute('INSERT OR REPLACE INTO channel_regions VALUES (?,?)',(cid,json.dumps(value)))
        return value

def effective(cfg,assignment):
    if assignment and assignment.get('region'):
        return {**cfg,'region':assignment['region'],'timezone':assignment['timezone']}
    return cfg
