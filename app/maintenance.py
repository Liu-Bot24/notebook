"""Hourly maintenance: expiry, trash purge, daily backup, image GC."""

import glob
import os
import time
import traceback

from .config import BACKUP_KEEP, DATA_DIR, HISTORY_TTL, TRASH_TTL
from .util import bj_time, log, now
from .db import meta_get
from . import state
from .docs import image_keys_in, purge_docs


# ---------------------------------------------------------------- maintenance

def maintenance_once(store):
    t = now()
    with store.tx() as db:
        db.execute("DELETE FROM sessions WHERE expires_at < ?", (t,))
        db.execute("DELETE FROM shares WHERE used_at IS NULL AND expires_at < ?", (t - 86400,))
        old = [r["id"] for r in db.execute("SELECT id FROM docs WHERE kind IN ('note', 'agent') AND deleted_at IS NOT NULL "
                                           "AND deleted_at < ?", (t - TRASH_TTL,))]
        purge_docs(db, old)
        gone = db.execute("SELECT id, seq FROM todos WHERE deleted_at IS NOT NULL AND deleted_at < ?", (t - TRASH_TTL,)).fetchall()
        if gone:
            purged = max([r["seq"] for r in gone] + [int(meta_get(db, "todo_purged_seq") or 0)])
            db.execute("INSERT OR REPLACE INTO meta(k, v) VALUES('todo_purged_seq', ?)", (str(purged),))
            for r in gone:
                db.execute("DELETE FROM todos WHERE id=?", (r["id"],))
                db.execute("DELETE FROM todo_history WHERE todo_id=?", (r["id"],))
        db.execute("DELETE FROM todo_history WHERE at < ?", (t - HISTORY_TTL,))
        last = db.execute("SELECT v FROM meta WHERE k='last_backup_day'").fetchone()
    day = bj_time(t, "%Y%m%d")
    if not last or last["v"] != day:
        backup_dir = os.path.join(DATA_DIR, "backups")
        os.makedirs(backup_dir, exist_ok=True)
        target = os.path.join(backup_dir, "notebook-%s.db" % day)
        with store.lock:
            if not os.path.exists(target):
                store.conn.execute("VACUUM INTO ?", (target,))
            store.conn.execute("INSERT OR REPLACE INTO meta(k, v) VALUES('last_backup_day', ?)", (day,))
        for old_file in sorted(glob.glob(os.path.join(backup_dir, "notebook-*.db")))[:-BACKUP_KEEP]:
            os.remove(old_file)
        collect_images(store)


def collect_images(store):
    """Delete Qiniu objects that no doc, trashed doc, backup version or sent copy references any more (after a 2-day grace)."""
    if state.QINIU is None:
        return
    t = now()
    with store.tx() as db:
        candidates = [r["key"] for r in db.execute("SELECT key FROM images WHERE created_at < ?", (t - 2 * 86400,))]
        if not candidates:
            return
        used = set()
        for r in db.execute("SELECT content FROM docs WHERE content LIKE '%nbimg:%'"):
            used |= image_keys_in(r["content"])
        for r in db.execute("SELECT content FROM versions WHERE content LIKE '%nbimg:%'"):
            used |= image_keys_in(r["content"])
        for r in db.execute("SELECT content FROM sends WHERE content LIKE '%nbimg:%'"):
            used |= image_keys_in(r["content"])
    orphans = [k for k in candidates if k not in used]
    for key in orphans:
        if state.QINIU.delete(key):
            with store.tx() as db:
                db.execute("DELETE FROM images WHERE key=?", (key,))
    if orphans:
        log.info("image gc: %d orphan(s) checked", len(orphans))


def maintenance_loop(store):
    while True:
        try:
            maintenance_once(store)
        except Exception:
            log.error("maintenance failed\n%s", traceback.format_exc())
        time.sleep(3600)
