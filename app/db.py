"""SQLite schema, migrations and the transaction wrapper."""

import contextlib
import sqlite3
import threading

from .config import DB_TIMEOUT, LEGACY_STORAGE, PAD_ID
from .util import now
from .agents import create_agent


SCHEMA = """
CREATE TABLE IF NOT EXISTS folders(
  id TEXT PRIMARY KEY, parent_id TEXT, name TEXT NOT NULL,
  position REAL NOT NULL DEFAULT 0, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS docs(
  id TEXT PRIMARY KEY, kind TEXT NOT NULL, folder_id TEXT,
  title TEXT NOT NULL DEFAULT '', content TEXT NOT NULL DEFAULT '',
  rev INTEGER NOT NULL DEFAULT 0, position REAL NOT NULL DEFAULT 0,
  created_at REAL NOT NULL, updated_at REAL NOT NULL,
  editor TEXT, editor_name TEXT, deleted_at REAL);
CREATE INDEX IF NOT EXISTS docs_kind ON docs(kind, deleted_at, position);
CREATE TABLE IF NOT EXISTS versions(
  id INTEGER PRIMARY KEY AUTOINCREMENT, doc_id TEXT NOT NULL,
  title TEXT NOT NULL, content TEXT NOT NULL, created_at REAL NOT NULL,
  reason TEXT, editor TEXT, editor_name TEXT, doc_rev INTEGER);
CREATE INDEX IF NOT EXISTS versions_doc ON versions(doc_id, id);
CREATE TABLE IF NOT EXISTS sessions(
  token_hash TEXT PRIMARY KEY, created_at REAL NOT NULL, expires_at REAL NOT NULL,
  last_seen REAL NOT NULL, user_agent TEXT);
CREATE TABLE IF NOT EXISTS shares(
  id TEXT PRIMARY KEY, code_hash TEXT UNIQUE NOT NULL, doc_ids TEXT NOT NULL,
  created_at REAL NOT NULL, expires_at REAL NOT NULL, used_at REAL, connection_id TEXT);
CREATE TABLE IF NOT EXISTS connections(
  id TEXT PRIMARY KEY, token_hash TEXT UNIQUE NOT NULL, name TEXT NOT NULL,
  created_at REAL NOT NULL, last_used_at REAL, revoked_at REAL, share_id TEXT);
CREATE TABLE IF NOT EXISTS connection_docs(
  connection_id TEXT NOT NULL, doc_id TEXT NOT NULL, PRIMARY KEY(connection_id, doc_id));
CREATE TABLE IF NOT EXISTS todos(
  id TEXT PRIMARY KEY, text TEXT NOT NULL, position REAL NOT NULL DEFAULT 0,
  created_at REAL NOT NULL, updated_at REAL NOT NULL, done_at REAL, archived_at REAL, deleted_at REAL,
  creator_name TEXT, editor TEXT, editor_name TEXT);
CREATE INDEX IF NOT EXISTS todos_state ON todos(deleted_at, archived_at, position);
CREATE TABLE IF NOT EXISTS todo_history(
  id INTEGER PRIMARY KEY AUTOINCREMENT, todo_id TEXT NOT NULL, at REAL NOT NULL, action TEXT NOT NULL,
  editor TEXT, editor_name TEXT, version_before INTEGER, version_after INTEGER,
  before TEXT, after TEXT, group_id TEXT);
CREATE INDEX IF NOT EXISTS todo_history_todo ON todo_history(todo_id, id);
CREATE INDEX IF NOT EXISTS todo_history_group ON todo_history(group_id);
CREATE TABLE IF NOT EXISTS images(
  key TEXT PRIMARY KEY, created_at REAL NOT NULL, mime TEXT, size INTEGER, uploader TEXT);
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS agents(
  id TEXT PRIMARY KEY, handle TEXT UNIQUE NOT NULL, name TEXT NOT NULL,
  created_at REAL NOT NULL, deleted_at REAL, intake TEXT NOT NULL DEFAULT 'ask');
CREATE TABLE IF NOT EXISTS sends(
  id TEXT PRIMARY KEY, note_id TEXT NOT NULL, sender TEXT NOT NULL, mode TEXT NOT NULL,
  channel TEXT NOT NULL DEFAULT '', message TEXT, title TEXT NOT NULL DEFAULT '', content TEXT NOT NULL DEFAULT '',
  rev INTEGER, created_at REAL NOT NULL, starts_at REAL NOT NULL, expires_at REAL, revoked_at REAL);
CREATE INDEX IF NOT EXISTS sends_note ON sends(note_id, created_at);
CREATE INDEX IF NOT EXISTS sends_sender ON sends(sender, created_at);
CREATE TABLE IF NOT EXISTS send_to(
  send_id TEXT NOT NULL, recipient TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
  decided_by TEXT, decided_at REAL, decision_note TEXT, read_at REAL, archived_at REAL, revoked_at REAL,
  via_all INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(send_id, recipient));
CREATE INDEX IF NOT EXISTS send_to_recipient ON send_to(recipient, status);
CREATE TABLE IF NOT EXISTS grants(
  id TEXT PRIMARY KEY, recipient TEXT NOT NULL, sender TEXT NOT NULL, channel TEXT NOT NULL DEFAULT '',
  note TEXT, status TEXT NOT NULL DEFAULT 'active', created_at REAL NOT NULL, created_by TEXT, user_said TEXT,
  decided_by TEXT, decided_at REAL, expires_at REAL, revoked_at REAL);
CREATE INDEX IF NOT EXISTS grants_recipient ON grants(recipient, status);
"""

# columns added to todos after the first release (applied in place by Store.migrate_todos)
TODO_COLUMNS = (
    ("notes", "TEXT NOT NULL DEFAULT ''"), ("due_date", "TEXT"), ("due_time", "TEXT"), ("rrule", "TEXT"),
    ("alert_minutes", "INTEGER"), ("version", "INTEGER NOT NULL DEFAULT 1"), ("seq", "INTEGER NOT NULL DEFAULT 0"),
    ("source", "TEXT"), ("source_text", "TEXT"), ("needs_review", "INTEGER NOT NULL DEFAULT 0"),
    ("review_note", "TEXT"), ("external_ids", "TEXT NOT NULL DEFAULT '{}'"), ("series_id", "TEXT"),
)
# columns added for agent notebooks (applied in place by Store.migrate_mail)
MAIL_COLUMNS = {
    "docs": (("owner_agent", "TEXT"), ("reply_to", "TEXT"), ("thread_id", "TEXT"), ("copied_from", "TEXT")),
    "connections": (("agent_id", "TEXT"),),
    "shares": (("agent_id", "TEXT"),),
}


# ---------------------------------------------------------------- store

class Store:
    def __init__(self, path):
        self.path = path
        self.conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None, timeout=DB_TIMEOUT)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA synchronous=NORMAL")
            self.conn.executescript(SCHEMA)
            # Older records used Qiniu exclusively, including uploads from old clients.
            cols = {r[1] for r in self.conn.execute("PRAGMA table_info(images)")}
            if "storage" not in cols:
                self.conn.execute(f"ALTER TABLE images ADD COLUMN storage TEXT NOT NULL DEFAULT '{LEGACY_STORAGE}'")
            if "locator" not in cols:
                self.conn.execute("ALTER TABLE images ADD COLUMN locator TEXT NOT NULL DEFAULT ''")
            self.migrate_todos()
            self.migrate_mail()
            if not self.conn.execute("SELECT 1 FROM docs WHERE id=?", (PAD_ID,)).fetchone():
                t = now()
                self.conn.execute(
                    "INSERT INTO docs(id, kind, title, content, rev, position, created_at, updated_at) "
                    "VALUES(?, 'pad', '速记', '', 0, 0, ?, ?)", (PAD_ID, t, t))

    def migrate_todos(self):
        with self.tx() as c:
            have = {r[1] for r in c.execute("PRAGMA table_info(todos)")}
            for name, decl in TODO_COLUMNS:
                if name not in have:
                    c.execute("ALTER TABLE todos ADD COLUMN %s %s" % (name, decl))
            c.execute("CREATE INDEX IF NOT EXISTS todos_seq ON todos(seq)")
            if "seq" not in have:  # give existing rows a place in the change feed
                r = c.execute("SELECT v FROM meta WHERE k='todo_seq'").fetchone()
                n = int(r[0]) if r else 0
                for (tid,) in c.execute("SELECT id FROM todos ORDER BY updated_at, id").fetchall():
                    n += 1
                    c.execute("UPDATE todos SET seq=? WHERE id=?", (n, tid))
                c.execute("INSERT OR REPLACE INTO meta(k, v) VALUES('todo_seq', ?)", (str(n),))

    def migrate_mail(self):
        """Add agent-notebook columns; give every live connection made before agent identities its own agent."""
        with self.tx() as c:
            for table, cols in MAIL_COLUMNS.items():
                have = {r[1] for r in c.execute("PRAGMA table_info(%s)" % table)}
                for name, decl in cols:
                    if name not in have:
                        c.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, name, decl))
            c.execute("CREATE INDEX IF NOT EXISTS docs_owner ON docs(owner_agent, deleted_at)")
            c.execute("CREATE INDEX IF NOT EXISTS docs_thread ON docs(thread_id)")
            c.execute("CREATE INDEX IF NOT EXISTS connections_agent ON connections(agent_id)")
            for conn in c.execute("SELECT id, name FROM connections WHERE agent_id IS NULL AND revoked_at IS NULL "
                                  "ORDER BY created_at").fetchall():
                a = create_agent(c, conn["name"])
                c.execute("UPDATE connections SET agent_id=? WHERE id=?", (a["id"], conn["id"]))

    @contextlib.contextmanager
    def tx(self):
        with self.lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                yield self.conn
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise
            else:
                self.conn.execute("COMMIT")


def meta_get(db, k):
    r = db.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
    return r["v"] if r else None
