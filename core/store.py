import sqlite3, gzip
from datetime import timezone, datetime, timedelta
from xml.etree import ElementTree as ET

class Store:
    def __init__(self,path):
        self.path=path
        with self.db() as c:
            c.executescript('''CREATE TABLE IF NOT EXISTS channels(id TEXT PRIMARY KEY, source TEXT, name TEXT);
            CREATE TABLE IF NOT EXISTS programmes(channel TEXT, day TEXT, start TEXT, stop TEXT, title TEXT, description TEXT, category TEXT, PRIMARY KEY(channel,day,start));''')
    def db(self):
        return sqlite3.connect(self.path,timeout=30)
    def put(self,source,channel,day,events):
        if not events: raise ValueError('Empty schedule; preserving previous data')
        cid=f'{source}.{channel.id}'
        def utc(d):
            if d.tzinfo is None: raise ValueError('Naive datetime')
            return d.astimezone(timezone.utc).isoformat()
        rows=[(cid,day.isoformat(),utc(p.start),utc(p.stop) if p.stop else None,p.title,p.description,p.category) for p in events]
        if any(r[3] and r[3]<=r[2] for r in rows): raise ValueError('Invalid stop')
        with self.db() as c:
            c.execute('INSERT OR REPLACE INTO channels VALUES (?,?,?)',(cid,source,channel.name))
            c.execute('DELETE FROM programmes WHERE channel=? AND day=?',(cid,day.isoformat()))
            c.executemany('INSERT INTO programmes VALUES (?,?,?,?,?,?,?)',rows)
    def snapshot(self):
        with self.db() as c:
            c.execute('BEGIN')
            ch=c.execute('SELECT id,source,name FROM channels ORDER BY id').fetchall()
            rows=c.execute('SELECT channel,start,stop,title,description,category FROM programmes WHERE start>=? ORDER BY channel,start,day DESC',((datetime.now(timezone.utc)-timedelta(days=2)).isoformat(),)).fetchall()
        seen=set(); result=[]
        for row in rows:
            key=row[:2]
            if key not in seen: result.append(row); seen.add(key)
        return ch,result
    def prune(self):
        with self.db() as c:
            c.execute('DELETE FROM programmes WHERE start<?',((datetime.now(timezone.utc)-timedelta(days=2)).isoformat(),))
    def xml(self,enabled):
        channels,rows=self.snapshot(); allowed={c[0] for c in channels if c[1] in enabled}
        root=ET.Element('tv',{'generator-info-name':'Modular EPG'})
        for cid,source,name in channels:
            if cid in allowed: ET.SubElement(ET.SubElement(root,'channel',id=cid),'display-name').text=name
        def stamp(s): return datetime.fromisoformat(s).strftime('%Y%m%d%H%M%S +0000')
        rows=[r for r in rows if r[0] in allowed]
        for i,(cid,start,stop,title,desc,cat) in enumerate(rows):
            if i+1<len(rows) and rows[i+1][0]==cid:
                nxt=rows[i+1][1]
                if stop and stop>nxt: stop=nxt
            attrs={'channel':cid,'start':stamp(start)}
            if stop: attrs['stop']=stamp(stop)
            p=ET.SubElement(root,'programme',attrs)
            ET.SubElement(p,'title',lang='ru').text=title
            if desc: ET.SubElement(p,'desc',lang='ru').text=desc
            if cat: ET.SubElement(p,'category',lang='ru').text=cat
        ET.indent(root)
        return ET.tostring(root,encoding='utf-8',xml_declaration=True)
