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
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='logical_channels'").fetchone():
            demo_groups=[r[0] for r in db.execute("SELECT id FROM logical_channels WHERE primary_member LIKE 'demo.%' AND NOT EXISTS (SELECT 1 FROM logical_members m WHERE m.logical_id=logical_channels.id AND m.raw_id NOT LIKE 'demo.%')")]
            for gid in demo_groups:
                db.execute('DELETE FROM logical_member_profiles WHERE logical_id=?',(gid,))
                db.execute('DELETE FROM logical_aliases WHERE logical_id=?',(gid,))
                db.execute('DELETE FROM logical_members WHERE logical_id=?',(gid,))
                db.execute('DELETE FROM logical_channels WHERE id=?',(gid,))
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='logical_merge_log'").fetchone():
            db.execute("DELETE FROM logical_merge_log WHERE group_id LIKE 'demo.%'")
            db.execute("DELETE FROM logical_merge_exclusions WHERE left_id LIKE 'demo.%' OR right_id LIKE 'demo.%'")
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='logical_group_audit'").fetchone():
            # A report with synthetic data is not production evidence.
            db.execute("DELETE FROM logical_group_audit WHERE instr(payload,'demo.')>0")
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='logical_group_holds'").fetchone():
            db.execute("DELETE FROM logical_group_holds WHERE group_id LIKE 'demo.%'")
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='logical_alias_rejections'").fetchone():
            db.execute("DELETE FROM logical_alias_rejections WHERE raw_id LIKE 'demo.%'")
        db.execute("DELETE FROM channels WHERE source='demo' AND id LIKE 'demo.%'")
        db.execute("DELETE FROM source_catalogues WHERE source='demo'")
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='module_catalogues'").fetchone():
            db.execute("DELETE FROM module_catalogues WHERE source='demo'")
        db.execute("DELETE FROM source_runs WHERE source='demo'")
        db.execute("DELETE FROM channel_attempts WHERE source='demo'")
        db.execute("DELETE FROM channel_diagnostics WHERE source='demo'")
        db.execute("DELETE FROM picon_backgrounds WHERE channel LIKE 'demo.%'")
        db.execute("DELETE FROM picon_bindings WHERE channel LIKE 'demo.%'")
    for kind in ('manual','auto'):
        for folder,suffix in ((picons.root/kind,'.png'),(picons.root/'originals'/kind,'.bin'),(picons.root/'layers'/kind,'.png')):
            for path in folder.glob('demo.*'+suffix):
                cid=path.stem
                if ID.fullmatch(cid): path.unlink(missing_ok=True)
    if ids:
        logging.getLogger(__name__).info('Removed synthetic demo data for %d IDs',len(ids))
