"""`server.py backup-stream`: everything the notebook holds, as one gzipped tar on stdout, for off-site pullers.

The tar contains notebook.db (a consistent online copy of the database: notes, folders, to-dos, agents, deliveries,
version history), images/<key> (every picture still listed in the database, from all configured profiles)
and manifest.json (row counts, sizes, SHA-256 of each file). Login and storage credentials are not included.
Nothing is written on the server.
"""

import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import tarfile
import time
import urllib.error

from .config import site
from .config import BACKUP_ATTEMPTS, BACKUP_DELAY, DATA_DIR, DB_TIMEOUT, LEGACY_STORAGE
from .util import site_time
from .preferences import initialize
from .external import object_path


def _add(tar, name, data, mtime):
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mtime = int(mtime)
    info.mode = 0o600
    tar.addfile(info, io.BytesIO(data))


def _database_bytes(path):
    src = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=DB_TIMEOUT)
    try:
        mem = sqlite3.connect(":memory:")
        try:
            src.backup(mem)
            if mem.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise RuntimeError("database integrity check failed")
            tables = [r[0] for r in mem.execute("SELECT name FROM sqlite_master WHERE type='table' "
                                                "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
            rows = {t: mem.execute('SELECT COUNT(*) FROM "%s"' % t.replace('"', '""')).fetchone()[0] for t in tables}
            columns = {row[1] for row in mem.execute("PRAGMA table_info(images)")}
            profile = "storage" if "storage" in columns else f"'{LEGACY_STORAGE}'"
            locator = "locator" if "locator" in columns else "''"
            keys = list(mem.execute("SELECT key,%s,%s FROM images ORDER BY key" % (profile, locator))) if columns else []
            return mem.serialize(), rows, keys
        finally:
            mem.close()
    finally:
        src.close()


def _fetch(backend, key, locator):
    """Image bytes, or None when the bucket no longer has the object. Other failures raise."""
    for attempt in range(1, BACKUP_ATTEMPTS + 1):
        try:
            return backend.read(key, locator)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if attempt == BACKUP_ATTEMPTS or e.code < 500:
                raise
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if attempt == BACKUP_ATTEMPTS:
                raise
        time.sleep(BACKUP_DELAY * attempt)


def backup_stream(out):
    t = time.time()
    db, rows, keys = _database_bytes(os.path.join(DATA_DIR, "notebook.db"))
    storage = initialize().storage
    for key, profile, _ in keys:
        object_path(key)
        storage.get(profile)
    manifest = {"format": 1, "created_at": int(t),
                "timezone": site().timezone, "created_local": site_time(t, "%Y-%m-%d %H:%M:%S"),
                # Retain this format-1 field for existing archive consumers.
                "created_bj": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(t + 8 * 3600)),
                "database": {"file": "notebook.db", "bytes": len(db), "sha256": hashlib.sha256(db).hexdigest(), "rows": rows},
                "images": [], "missing_images": []}
    with tarfile.open(fileobj=out, mode="w|gz") as tar:
        _add(tar, "notebook.db", db, t)
        del db
        for key, profile, locator in keys:
            data = _fetch(storage.get(profile), key, locator)
            if data is None:
                manifest["missing_images"].append(key)
                continue
            _add(tar, "images/" + key, data, t)
            manifest["images"].append({"key": key, "storage": profile, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()})
        _add(tar, "manifest.json", json.dumps(manifest, ensure_ascii=False, indent=1).encode("utf-8"), t)
    out.flush()


def main():
    try:
        backup_stream(sys.stdout.buffer)
    except Exception as exc:
        print("notebook backup failed: %s (check database and storage profiles)" % type(exc).__name__, file=sys.stderr)
        sys.exit(70)
