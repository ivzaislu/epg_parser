"""Retire only the known synthetic demo namespace from production storage."""
import logging
from core.picons import ID

def remove_demo_data(store,picons):
    with store.db() as db:
        db.execute('BEGIN IMMEDIATE')
        ids={r[0] for r in db.execute("SELECT id FROM channels WHERE source='demo' AND id LIKE 'demo.%'")}
        # Include orphan demo artifacts, but never touch real source IDs.
        for table in ('programmes','schedule_updates','picon_attempts','picon_processing'):
            ids.update(r[0] for r in db.execute(f"SELECT DISTINCT channel FROM {table} WHERE channel LIKE 'demo.%'"))
        for table in ('programmes','schedule_updates','picon_attempts','picon_processing'):
            db.execute(f"DELETE FROM {table} WHERE channel LIKE 'demo.%'")
        db.execute("DELETE FROM channels WHERE source='demo' AND id LIKE 'demo.%'")
        db.execute("DELETE FROM source_catalogues WHERE source='demo'")
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='module_catalogues'").fetchone():
            db.execute("DELETE FROM module_catalogues WHERE source='demo'")
        db.execute("DELETE FROM source_runs WHERE source='demo'")
        db.execute("DELETE FROM channel_attempts WHERE source='demo'")
        db.execute("DELETE FROM channel_diagnostics WHERE source='demo'")
        db.execute("DELETE FROM picon_backgrounds WHERE channel LIKE 'demo.%'")
    for kind in ('manual','auto'):
        for folder,suffix in ((picons.root/kind,'.png'),(picons.root/'originals'/kind,'.bin'),(picons.root/'layers'/kind,'.png')):
            for path in folder.glob('demo.*'+suffix):
                cid=path.stem
                if ID.fullmatch(cid): path.unlink(missing_ok=True)
    if ids:
        logging.getLogger(__name__).info('Removed synthetic demo data for %d IDs',len(ids))
