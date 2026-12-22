"""Scheduled maintenance: expiry, trash purge, daily backup, image GC."""

import glob
import os
import time
import traceback

from .config import site, snapshot
from .config import DATA_DIR, MAINTENANCE_SECONDS, SHARE_GRACE
from .util import site_time, log, now
from .docs import image_keys_in, purge_docs
from .todos import todo_purge


# ---------------------------------------------------------------- maintenance

@snapshot()
def maintenance_once(store):
    t = now()
    with store.tx() as db:
        db.execute("DELETE FROM sessions WHERE expires_at < ?", (t,))
        db.execute("DELETE FROM shares WHERE used_at IS NULL AND expires_at < ?", (t - SHARE_GRACE,))
        old = [r["id"] for r in db.execute("SELECT id FROM docs WHERE kind IN ('note', 'agent') AND deleted_at IS NOT NULL "
                                           "AND deleted_at < ?", (t - site().rules.trash_days * 86400,))]
        purge_docs(db, old)
        todo_purge(db, db.execute("SELECT id, seq FROM todos WHERE deleted_at IS NOT NULL AND deleted_at < ?",
                                  (t - site().rules.trash_days * 86400,)).fetchall())
        db.execute("DELETE FROM todo_history WHERE at < ?", (t - site().rules.history_days * 86400,))
        last = db.execute("SELECT v FROM meta WHERE k='last_backup_day'").fetchone()
    day = site_time(t, "%Y%m%d")
    if not last or last["v"] != day:
        backup_dir = os.path.join(DATA_DIR, "backups")
        os.makedirs(backup_dir, exist_ok=True)
        target = os.path.join(backup_dir, "notebook-%s.db" % day)
        with store.lock:
            if not os.path.exists(target):
                store.conn.execute("VACUUM INTO ?", (target,))
            store.conn.execute("INSERT OR REPLACE INTO meta(k, v) VALUES('last_backup_day', ?)", (day,))
        for old_file in sorted(glob.glob(os.path.join(backup_dir, "notebook-" + "[0-9]" * 8 + ".db")))[:-site().rules.backup_keep]:
            os.remove(old_file)
        collect_images(store)


def collect_images(store):
    """Delete stored objects that no doc, trashed doc, backup version or sent copy references any more after the configured grace period."""
    if not site().image_gc or site().storage is None or site().storage.active == "disabled":
        return
    t = now()
    with store.tx() as db:
        candidates = db.execute("SELECT key,storage,locator FROM images WHERE created_at < ?", (t - site().rules.orphan_days * 86400,)).fetchall()
        if not candidates:
            return
        used = set()
        for r in db.execute("SELECT content FROM docs WHERE content LIKE '%nbimg:%'"):
            used |= image_keys_in(r["content"])
        for r in db.execute("SELECT content FROM versions WHERE content LIKE '%nbimg:%'"):
            used |= image_keys_in(r["content"])
        for r in db.execute("SELECT content FROM sends WHERE content LIKE '%nbimg:%'"):
            used |= image_keys_in(r["content"])
    orphans = [row for row in candidates if row["key"] not in used]
    for row in orphans:
        key = row["key"]
        try:
            backend = site().storage.get(row["storage"])
            # Multipart hosts may deduplicate different keys to one remote file.
            shared = False
            if row["locator"]:
                with store.tx() as db:
                    shared = db.execute("SELECT 1 FROM images WHERE storage=? AND locator=? AND key<>? LIMIT 1",
                                        (row["storage"], row["locator"], key)).fetchone() is not None
            if shared or backend.delete(key, row["locator"]):
                with store.tx() as db:
                    db.execute("DELETE FROM images WHERE key=?", (key,))
        except Exception as exc:
            log.warning("image cleanup deferred: %s", type(exc).__name__)
    if orphans:
        log.info("image gc: %d orphan(s) checked", len(orphans))


def maintenance_loop(store):
    while True:
        try:
            maintenance_once(store)
        except Exception:
            log.error("maintenance failed\n%s", traceback.format_exc())
        time.sleep(MAINTENANCE_SECONDS)
