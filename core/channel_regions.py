"""Explicit regional assignments, never automatic regional probing."""
import json,re
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo
from core.progress import collection_scope

CITIES=[
    {'name':'Москва','region':'213','timezone':'Europe/Moscow'},
    {'name':'Нижний Новгород','region':'47','timezone':'Europe/Moscow'},
    {'name':'Екатеринбург','region':'54','timezone':'Asia/Yekaterinburg'},
    {'name':'Новосибирск','region':'65','timezone':'Asia/Novosibirsk'},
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
