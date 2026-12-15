"""Quality metrics are observations, not proof of source completeness."""
import json
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from collections import defaultdict

def utcnow():
    return datetime.now(timezone.utc)

def scope(cfg):
    # A config change invalidates catalogue coverage until rediscovery.
    return json.dumps({k:v for k,v in cfg.items() if k not in
        ('enabled','days_forward','interval_hours','delay','authorized','auto_picons','picons_authorized','module','inherit_days_forward','inherit_interval')},
        sort_keys=True, ensure_ascii=False)

class Quality:
    def __init__(self, store):
        self.store=store

    def catalogue(self, name, cfg, channels):
        ids=sorted({f'{name}.{ch.id}' for ch in channels})
        if not ids:
            raise ValueError('Empty catalogue; preserving previous catalogue')
        with self.store.db() as c:
            c.execute('INSERT OR REPLACE INTO source_catalogues VALUES (?,?,?,?)',
                      (name,utcnow().isoformat(),scope(cfg),json.dumps(ids)))

    def finish(self, name, stat):
        with self.store.db() as c:
            c.execute('INSERT INTO source_runs(source,finished_at,payload) VALUES (?,?,?)',
                      (name,stat['last_run'],json.dumps(stat,ensure_ascii=False)))
            c.execute('DELETE FROM source_runs WHERE source=? AND id NOT IN (SELECT id FROM source_runs WHERE source=? ORDER BY id DESC LIMIT 200)',(name,name))

    def history(self, name, limit=20):
        with self.store.db() as c:
            return [json.loads(row[0]) for row in c.execute(
                'SELECT payload FROM source_runs WHERE source=? ORDER BY id DESC LIMIT ?',
                (name,max(1,min(200,limit))))]

    def latest(self, names):
        result={}
        for name in names:
            recent=self.history(name,1)
            if recent:
                result[name]=recent[0]
                result[name]['running']=False
        return result

    def report(self, name, cfg, now=None):
        now=now or utcnow()
        today=now.astimezone(ZoneInfo(cfg['timezone'])).date()
        days=[(today+timedelta(days=i)).isoformat() for i in range(cfg['days_forward'])]
        with self.store.db() as c:
            c.execute('BEGIN')
            catalogue=c.execute('SELECT discovered_at,scope,ids FROM source_catalogues WHERE source=?',(name,)).fetchone()
            expected=set(json.loads(catalogue[2])) if catalogue and catalogue[1]==scope(cfg) else None
            raw=c.execute('''SELECT p.channel,p.day,p.start,p.stop FROM programmes p
                JOIN channels ch ON ch.id=p.channel WHERE ch.source=? AND p.day BETWEEN ? AND ?
                ORDER BY p.channel,p.day,p.start''',(name,days[0],days[-1])).fetchall()
            updates=dict(((cid,day),stamp) for cid,day,stamp in c.execute('''
                SELECT u.channel,u.day,u.updated_at FROM schedule_updates u
                JOIN channels ch ON ch.id=u.channel WHERE ch.source=? AND u.day BETWEEN ? AND ?''',
                (name,days[0],days[-1])))
        groups=defaultdict(list)
        for cid,day,start,stop in raw:
            if expected is None or cid in expected:
                groups[(cid,day)].append((datetime.fromisoformat(start),datetime.fromisoformat(stop) if stop else None))
        ids=expected if expected is not None else {cid for cid,day in groups}
        total=len(ids)*len(days)
        missing=sum((cid,day) not in groups for cid in ids for day in days)
        channels_today=sum((cid,days[0]) in groups for cid in ids)
        full=sum(all((cid,day) in groups for day in days) for cid in ids)
        unknown_stops=gaps=overlaps=unknown_freshness=stale=0
        cutoff=now-timedelta(hours=2*cfg['interval_hours'])
        for key,events in groups.items():
            stamp=updates.get(key)
            if not stamp:
                unknown_freshness+=1
            elif datetime.fromisoformat(stamp)<cutoff:
                stale+=1
            unknown_stops+=sum(stop is None for start,stop in events)
            # Within a single raw broadcast day only. Export may clip overlaps.
            end=None
            for start,stop in events:
                if end is not None:
                    if end>start: overlaps+=1
                    elif start-end>timedelta(minutes=5): gaps+=1
                end=max(end,stop) if end is not None and stop is not None else stop
        recent=self.history(name,1)
        return {'catalogue_known':expected is not None,'catalogue_at':catalogue[0] if expected is not None else None,
            'catalogue_channels':len(expected) if expected is not None else None,
            'observed_channels':len(ids),'channels_today':channels_today,'channels_all_days':full,
            'days':days,'expected_channel_days':total if expected is not None else None,
            'covered_channel_days':len(groups),'missing_channel_days':missing if expected is not None else None,
            'coverage_percent':round(100*len(groups)/total,1) if expected is not None and total else None,
            'gaps_over_5min':gaps,'overlaps':overlaps,'unknown_stops':unknown_stops,
            'stale_channel_days':stale,'unknown_freshness_channel_days':unknown_freshness,
            'last_run':recent[0]['last_run'] if recent else None,
            'last_success':recent[0].get('last_success') if recent else None,
            'last_publication_success':recent[0].get('last_publication_success') if recent else None}
