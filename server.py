#!/usr/bin/env python3
"""快捷记事本：单进程 Web 应用，只依赖 Python 标准库（3.8+）。

数据保存在 SQLite；图片直接从浏览器上传到七牛私有空间，服务器只签发上传凭证和限时下载链接。
"""

import base64
import contextlib
import datetime
import glob
import hashlib
import hmac
import json
import logging
import mimetypes
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")
DATA_DIR = os.environ.get("NOTEBOOK_DATA_DIR", os.path.join(BASE_DIR, "data"))
AUTH_FILE = os.environ.get("NOTEBOOK_AUTH_FILE", os.path.join(DATA_DIR, "auth.json"))
QINIU_FILE = os.environ.get("NOTEBOOK_QINIU_FILE", os.path.join(DATA_DIR, "qiniu.json"))
LISTEN_HOST = os.environ.get("NOTEBOOK_HOST", "127.0.0.1")
LISTEN_PORT = int(os.environ.get("NOTEBOOK_PORT", "4327"))
PUBLIC_URL = os.environ.get("NOTEBOOK_PUBLIC_URL", "http://127.0.0.1:%d" % LISTEN_PORT).rstrip("/")
COOKIE_SECURE = os.environ.get("NOTEBOOK_COOKIE_SECURE", "1") == "1"
COOKIE_NAME = "__Host-nb_session" if COOKIE_SECURE else "nb_session"

SESSION_TTL = 180 * 86400
SESSION_RENEW_AFTER = 86400
SHARE_TTL = 30 * 60
MAX_VERSIONS = 30
TRASH_TTL = 30 * 86400
BACKUP_KEEP = 7
MAX_BODY = 8 * 1024 * 1024
MAX_CONTENT = 2 * 1024 * 1024
MAX_TITLE = 300
MAX_IMAGE_BYTES = 20 * 1024 * 1024
IMAGE_URL_TTL = 2 * 3600
PAD_ID = "pad"
TODO_SCOPE = "todos"  # pseudo doc id that grants a connection access to the to-do list
MAX_TODO_TEXT = 500
HUMAN = "human"
HUMAN_NAME = "我"
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
BJ_OFFSET = 8 * 3600
IMAGE_TYPES = {
    "image/png": "png", "image/jpeg": "jpg", "image/gif": "gif", "image/webp": "webp",
    "image/heic": "heic", "image/heif": "heif", "image/avif": "avif", "image/bmp": "bmp",
}
IMAGE_TOKEN_RE = re.compile(r"!\[[^\]\n]*\]\(nbimg:([A-Za-z0-9/._-]+)\)")
IMAGE_KEY_RE = re.compile(r"^n/\d{4}/\d{2}/[0-9a-f]{32}\.[a-z0-9]{2,5}$")

log = logging.getLogger("notebook")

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
CREATE TABLE IF NOT EXISTS images(
  key TEXT PRIMARY KEY, created_at REAL NOT NULL, mime TEXT, size INTEGER, uploader TEXT);
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
"""


class ApiError(Exception):
    def __init__(self, status, message, extra=None):
        Exception.__init__(self, message)
        self.status = status
        self.message = message
        self.extra = extra or {}


def now():
    return time.time()


def sha256_hex(s):
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def new_id():
    return uuid.uuid4().hex[:16]


def bj_time(ts, fmt="%Y-%m-%d %H:%M"):
    return time.strftime(fmt, time.gmtime(ts + BJ_OFFSET))


def b64u(data):
    return base64.urlsafe_b64encode(data).decode("ascii")


# ---------------------------------------------------------------- passwords

def hash_password(password, iterations=600000):
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return "pbkdf2_sha256$%d$%s$%s" % (iterations, b64u(salt), b64u(dk))


def verify_password(password, stored):
    try:
        algo, iterations, salt, expected = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                                 base64.urlsafe_b64decode(salt), int(iterations))
        return hmac.compare_digest(b64u(dk), expected)
    except Exception:
        return False


def load_json_file(path):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


# ---------------------------------------------------------------- change metrics

def _common_prefix(a, b):
    lo, hi = 0, min(len(a), len(b))
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if a[:mid] == b[:mid]:
            lo = mid
        else:
            hi = mid - 1
    return lo


def _common_suffix(a, b, limit):
    lo, hi = 0, limit
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if a[len(a) - mid:] == b[len(b) - mid:]:
            lo = mid
        else:
            hi = mid - 1
    return lo


def change_size(a, b):
    """Size of the single changed region between two texts (cheap upper bound of edit size)."""
    if a == b:
        return 0
    p = _common_prefix(a, b)
    s = _common_suffix(a, b, min(len(a), len(b)) - p)
    return max(len(a) - p - s, len(b) - p - s)


def is_large_change(old, new):
    c = change_size(old, new)
    return c >= 500 or (c >= 50 and len(old) >= 100 and c >= 0.4 * len(old))


def is_drift(base, new):
    c = change_size(base, new)
    return c >= 1500 or (c >= 200 and c >= 0.5 * max(len(base), 1))


# ---------------------------------------------------------------- Qiniu

class Qiniu:
    """七牛私有空间：浏览器表单直传；下载用 S3 兼容预签名链接，或绑定的自定义域名 + 私有下载凭证。"""

    def __init__(self, cfg):
        self.ak = cfg["access_key"]
        self.sk = cfg["secret_key"].encode("utf-8")
        self.bucket = cfg["bucket"]
        self.upload_url = cfg.get("upload_url", "https://upload-z0.qiniup.com")
        self.region = cfg.get("s3_region", "cn-east-1")
        self.s3_host = cfg.get("s3_host", "%s.s3.%s.qiniucs.com" % (self.bucket, self.region))
        self.download_base = (cfg.get("download_base") or "").rstrip("/")
        self.rs_host = cfg.get("rs_host", "rs.qiniuapi.com")

    def upload_token(self, key, expires=900):
        policy = {
            "scope": "%s:%s" % (self.bucket, key),
            "deadline": int(now()) + expires,
            "insertOnly": 1,
            "fsizeLimit": MAX_IMAGE_BYTES,
            "mimeLimit": "image/*",
        }
        enc = b64u(json.dumps(policy, separators=(",", ":")).encode("utf-8"))
        sign = b64u(hmac.new(self.sk, enc.encode("ascii"), hashlib.sha1).digest())
        return "%s:%s:%s" % (self.ak, sign, enc)

    def download_url(self, key, expires=IMAGE_URL_TTL):
        if self.download_base:
            deadline = int(now()) + expires
            base = "%s/%s?e=%d" % (self.download_base, urllib.parse.quote(key), deadline)
            sign = b64u(hmac.new(self.sk, base.encode("utf-8"), hashlib.sha1).digest())
            return "%s&token=%s:%s" % (base, self.ak, sign)
        return self._s3_presign(key, expires)

    def _s3_presign(self, key, expires):
        service = "s3"
        t = datetime.datetime.now(datetime.timezone.utc)
        amz = t.strftime("%Y%m%dT%H%M%SZ")
        day = t.strftime("%Y%m%d")
        scope = "%s/%s/%s/aws4_request" % (day, self.region, service)
        q = {
            "X-Amz-Algorithm": "AWS4-HMAC-SHA256",
            "X-Amz-Credential": self.ak + "/" + scope,
            "X-Amz-Date": amz,
            "X-Amz-Expires": str(expires),
            "X-Amz-SignedHeaders": "host",
        }
        cq = "&".join("%s=%s" % (urllib.parse.quote(k, safe=""), urllib.parse.quote(v, safe=""))
                      for k, v in sorted(q.items()))
        path = "/" + urllib.parse.quote(key)
        creq = "\n".join(["GET", path, cq, "host:" + self.s3_host + "\n", "host", "UNSIGNED-PAYLOAD"])
        sts = "\n".join(["AWS4-HMAC-SHA256", amz, scope, hashlib.sha256(creq.encode()).hexdigest()])
        k = ("AWS4" + self.sk.decode("utf-8")).encode("utf-8")
        for part in (day, self.region, service, "aws4_request"):
            k = hmac.new(k, part.encode("utf-8"), hashlib.sha256).digest()
        sig = hmac.new(k, sts.encode("utf-8"), hashlib.sha256).hexdigest()
        return "https://%s%s?%s&X-Amz-Signature=%s" % (self.s3_host, path, cq, sig)

    def delete(self, key):
        path = "/delete/" + b64u(("%s:%s" % (self.bucket, key)).encode("utf-8"))
        date = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        ctype = "application/x-www-form-urlencoded"
        signed = ("POST %s\nHost: %s\nContent-Type: %s\nX-Qiniu-Date: %s\n\n" % (path, self.rs_host, ctype, date)).encode()
        auth = "Qiniu %s:%s" % (self.ak, b64u(hmac.new(self.sk, signed, hashlib.sha1).digest()))
        req = urllib.request.Request("https://" + self.rs_host + path, data=b"", method="POST",
                                     headers={"Authorization": auth, "Content-Type": ctype, "X-Qiniu-Date": date})
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return resp.status == 200
        except urllib.error.HTTPError as e:
            return e.code == 612  # 已不存在
        except Exception:
            return False


def load_qiniu():
    try:
        env = os.environ.pop("NOTEBOOK_QINIU_JSON", None)
        return Qiniu(json.loads(env) if env else load_json_file(QINIU_FILE))
    except FileNotFoundError:
        return None
    except Exception:
        log.exception("七牛配置读取失败")
        return None


# ---------------------------------------------------------------- store

class Store:
    def __init__(self, path):
        self.path = path
        self.conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA synchronous=NORMAL")
            self.conn.executescript(SCHEMA)
            if not self.conn.execute("SELECT 1 FROM docs WHERE id=?", (PAD_ID,)).fetchone():
                t = now()
                self.conn.execute(
                    "INSERT INTO docs(id, kind, title, content, rev, position, created_at, updated_at) "
                    "VALUES(?, 'pad', '速记', '', 0, 0, ?, ?)", (PAD_ID, t, t))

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


# ---------------------------------------------------------------- doc helpers

def snippet(text, n=90):
    text = IMAGE_TOKEN_RE.sub("[图片]", text or "")
    return re.sub(r"\s+", " ", text).strip()[:n]


def doc_row(c, doc_id, include_deleted=False):
    r = c.execute("SELECT * FROM docs WHERE id=?", (doc_id,)).fetchone()
    if not r or (r["deleted_at"] and not include_deleted):
        raise ApiError(404, "笔记不存在或已删除")
    return r


def folder_path(c, folder_id):
    names = []
    seen = set()
    while folder_id and folder_id not in seen:
        seen.add(folder_id)
        f = c.execute("SELECT id, parent_id, name FROM folders WHERE id=?", (folder_id,)).fetchone()
        if not f:
            break
        names.append(f["name"])
        folder_id = f["parent_id"]
    return "/".join(reversed(names))


def doc_public(r, full=True):
    d = {
        "id": r["id"], "kind": r["kind"], "title": r["title"], "folder_id": r["folder_id"],
        "rev": r["rev"], "position": r["position"], "created_at": r["created_at"],
        "updated_at": r["updated_at"], "editor_name": r["editor_name"] or "",
        "editor_is_agent": bool(r["editor"] and r["editor"] != HUMAN),
        "length": len(r["content"]),
    }
    if r["deleted_at"]:
        d["deleted_at"] = r["deleted_at"]
    if full:
        d["content"] = r["content"]
    else:
        d["snippet"] = snippet(r["content"])
    return d


def latest_version(c, doc_id):
    return c.execute("SELECT * FROM versions WHERE doc_id=? ORDER BY id DESC LIMIT 1", (doc_id,)).fetchone()


def snapshot(c, r, reason):
    """Back up the doc's current state. Returns version id or None when there is nothing new to keep."""
    if not r["content"] and (r["kind"] == "pad" or not r["title"]):
        return None
    last = latest_version(c, r["id"])
    if last and last["title"] == r["title"] and last["content"] == r["content"]:
        return None
    cur = c.execute(
        "INSERT INTO versions(doc_id, title, content, created_at, reason, editor, editor_name, doc_rev) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (r["id"], r["title"], r["content"], now(), reason, r["editor"], r["editor_name"], r["rev"]))
    c.execute("DELETE FROM versions WHERE doc_id=? AND id NOT IN "
              "(SELECT id FROM versions WHERE doc_id=? ORDER BY id DESC LIMIT ?)",
              (r["id"], r["id"], MAX_VERSIONS))
    return cur.lastrowid


def clean_title(t):
    if t is None:
        return None
    if not isinstance(t, str):
        raise ApiError(400, "title 必须是字符串")
    t = t.replace("\r", "").replace("\n", " ")
    if len(t) > MAX_TITLE:
        raise ApiError(400, "标题过长（最多 %d 字）" % MAX_TITLE)
    return t


def clean_content(t):
    if t is None:
        return None
    if not isinstance(t, str):
        raise ApiError(400, "content 必须是字符串")
    t = t.replace("\r\n", "\n").replace("\r", "\n")
    if len(t) > MAX_CONTENT:
        raise ApiError(413, "内容过长（最多 %d 字符）" % MAX_CONTENT)
    return t


def write_doc(c, r, title, content, editor, editor_name, base_rev=None):
    if base_rev is not None:
        try:
            base_rev = int(base_rev)
        except (TypeError, ValueError):
            raise ApiError(400, "base_rev 必须是整数")
        if base_rev != r["rev"]:
            raise ApiError(409, "内容已被其他人修改，请基于最新版本重试", {"doc": doc_public(r)})
    title = clean_title(title)
    content = clean_content(content)
    if title is None or r["kind"] == "pad":
        title = r["title"]
    if content is None:
        content = r["content"]
    if title == r["title"] and content == r["content"]:
        return r, None
    old_text = r["title"] + "\n" + r["content"]
    new_text = title + "\n" + content
    reason = None
    if r["editor"] and r["editor"] != editor:
        reason = "编辑者切换：%s → %s" % (r["editor_name"] or "?", editor_name)
    elif is_large_change(old_text, new_text):
        reason = "大范围修改前备份"
    else:
        last = latest_version(c, r["id"])
        if last:
            base = last["title"] + "\n" + last["content"]
        else:
            base = (r["title"] if r["kind"] == "pad" else "") + "\n"
        if is_drift(base, new_text):
            reason = "累计修改备份"
    vid = snapshot(c, r, reason) if reason else None
    c.execute("UPDATE docs SET title=?, content=?, rev=rev+1, updated_at=?, editor=?, editor_name=? WHERE id=?",
              (title, content, now(), editor, editor_name, r["id"]))
    return doc_row(c, r["id"]), vid


def restore_version(c, r, vid, editor, editor_name):
    v = c.execute("SELECT * FROM versions WHERE id=? AND doc_id=?", (vid, r["id"])).fetchone()
    if not v:
        raise ApiError(404, "历史版本不存在")
    snapshot(c, r, "恢复历史版本前备份")
    title = r["title"] if r["kind"] == "pad" else v["title"]
    c.execute("UPDATE docs SET title=?, content=?, rev=rev+1, updated_at=?, editor=?, editor_name=? WHERE id=?",
              (title, v["content"], now(), editor, editor_name, r["id"]))
    return doc_row(c, r["id"])


def version_public(v, full=False):
    d = {
        "id": v["id"], "created_at": v["created_at"], "reason": v["reason"] or "",
        "editor_name": v["editor_name"] or "", "title": v["title"], "length": len(v["content"]),
        "preview": snippet(v["content"], 120), "doc_rev": v["doc_rev"],
    }
    if full:
        d["content"] = v["content"]
    return d


def new_position(c):
    r = c.execute("SELECT MIN(position) AS p FROM docs WHERE kind='note'").fetchone()
    return (r["p"] if r["p"] is not None else 0) - 1


def create_note(c, title, content, folder_id, editor, editor_name):
    title = clean_title(title) or ""
    content = clean_content(content) or ""
    if folder_id and not c.execute("SELECT 1 FROM folders WHERE id=?", (folder_id,)).fetchone():
        raise ApiError(400, "文件夹不存在")
    t = now()
    nid = new_id()
    c.execute("INSERT INTO docs(id, kind, folder_id, title, content, rev, position, created_at, updated_at, editor, editor_name) "
              "VALUES(?, 'note', ?, ?, ?, 1, ?, ?, ?, ?, ?)",
              (nid, folder_id or None, title, content, new_position(c), t, t, editor, editor_name))
    return doc_row(c, nid)


def folder_descendants(c, folder_id):
    out = [folder_id]
    i = 0
    while i < len(out):
        for r in c.execute("SELECT id FROM folders WHERE parent_id=?", (out[i],)):
            if r["id"] not in out:
                out.append(r["id"])
        i += 1
    return out


def purge_docs(c, ids):
    for did in ids:
        c.execute("DELETE FROM versions WHERE doc_id=?", (did,))
        c.execute("DELETE FROM connection_docs WHERE doc_id=?", (did,))
        c.execute("DELETE FROM docs WHERE id=? AND kind='note'", (did,))


def image_keys_in(text):
    return set(IMAGE_TOKEN_RE.findall(text or ""))


# ---------------------------------------------------------------- share codes

def format_code(raw):
    return "NB-%s-%s" % (raw[:4], raw[4:])


def normalize_code(code):
    s = re.sub(r"[^A-Za-z0-9]", "", str(code or "")).upper()
    if len(s) == 10 and s.startswith("NB"):
        s = s[2:]
    return s


class RateLimiter:
    def __init__(self, per_key, global_limit, window):
        self.per_key = per_key
        self.global_limit = global_limit
        self.window = window
        self.hits = {}
        self.all = []
        self.lock = threading.Lock()

    def _trim(self, t):
        self.all = [x for x in self.all if x > t - self.window]
        for k in list(self.hits):
            self.hits[k] = [x for x in self.hits[k] if x > t - self.window]
            if not self.hits[k]:
                del self.hits[k]

    def blocked(self, key):
        with self.lock:
            t = now()
            self._trim(t)
            return len(self.hits.get(key, [])) >= self.per_key or len(self.all) >= self.global_limit

    def fail(self, key):
        with self.lock:
            t = now()
            self.hits.setdefault(key, []).append(t)
            self.all.append(t)


LOGIN_LIMIT = RateLimiter(8, 40, 900)
CODE_LIMIT = RateLimiter(15, 60, 900)


# ---------------------------------------------------------------- texts for agents

def share_label(d):
    if d["kind"] == "pad":
        return "速记（通用速记板）"
    if d["kind"] == TODO_SCOPE:
        return "提醒（待办清单）"
    return "《%s》" % (d["title"] or "无标题")


def share_text(code, expires_at, docs):
    items = "\n".join("- %s（id: %s）" % (share_label(d), d["id"]) for d in docs)
    has_docs = any(d["kind"] != TODO_SCOPE for d in docs)
    has_todos = any(d["kind"] == TODO_SCOPE for d in docs)
    usage = ""
    if has_docs:
        usage += ("   笔记：GET %(u)s/api/agent/docs 列出可访问内容；GET /api/agent/docs/<id> 读取；"
                  "PUT /api/agent/docs/<id> 改写（带 base_rev）；POST /api/agent/docs/<id>/append 追加；"
                  "GET /api/agent/docs/<id>/versions 查看历史版本，POST .../versions/<vid>/restore 恢复。\n")
    if has_todos:
        usage += ("   提醒：GET %(u)s/api/agent/todos 列出待办；POST /api/agent/todos 新建；"
                  "PATCH /api/agent/todos/<id> 改文字、完成（done）或归档（archived）；"
                  "DELETE /api/agent/todos/<id> 删除（30 天内可恢复）。\n")
    notes = ""
    if has_docs:
        notes += ("笔记内容是纯文本，图片以 ![图片](nbimg:<key>) 的形式嵌在正文里，改写时请原样保留这些标记。"
                  "你改动时服务器会自动保留备份（每份最多 30 个），我也可以随时在网页上恢复。")
    if has_todos:
        notes += "待办是一条一条的事项，可以新建、修改、完成、归档和删除；删除的待办 30 天内可以恢复。"
    u = PUBLIC_URL
    usage = usage % {"u": u}
    return (
        "【快捷记事本 · Agent 接入邀请】\n"
        "这是我的私人笔记服务「快捷记事本」（%(u)s）。我把下面 %(n)d 份内容交给你，授权你长期读取和修改：\n"
        "%(items)s\n\n"
        "分享码：%(code)s\n"
        "（北京时间 %(exp)s 前有效，只能兑换一次）\n\n"
        "请这样接入：\n"
        "1. 用分享码换取长期访问令牌（把 agent_name 换成你的名字，例如 Claude Code、Codex）：\n"
        "   curl -sS -X POST %(u)s/api/agent/connect -H 'Content-Type: application/json' "
        "-d '{\"code\":\"%(code)s\",\"agent_name\":\"<你的名字>\"}'\n"
        "2. 返回的 token 长期有效，直到我在记事本里断开这个连接。请把 token 保存在你的持久记忆或本地私有配置里，"
        "以后每次请求都带请求头 Authorization: Bearer <token>。不要把 token 写进公开位置或对外输出。\n"
        "3. 开始操作前先读完整接口说明：GET %(u)s/api/agent/guide\n"
        "%(usage)s\n"
        "说明：%(notes)s"
        "除非我另有要求，请保持原有结构和措辞，只做我让你做的事。\n"
    ) % {"u": u, "n": len(docs), "items": items, "code": code, "exp": bj_time(expires_at, "%m-%d %H:%M"),
         "usage": usage, "notes": notes}


def agent_guide():
    u = PUBLIC_URL
    return """# 快捷记事本 · Agent 接口说明

服务地址：%(u)s 。所有接口收发 JSON（UTF-8），时间是 Unix 秒。

## 1. 接入

用户在网页上生成分享码（形如 `NB-XXXX-XXXX`，30 分钟内有效，只能兑换一次）。用分享码换取长期令牌：

```
POST %(u)s/api/agent/connect
{"code": "NB-XXXX-XXXX", "agent_name": "Claude Code"}
→ {"token": "nbk_...", "connection_id": "...", "name": "...", "docs": [{"id", "kind", "title", "rev", ...}]}
```

之后每个请求带 `Authorization: Bearer <token>`。令牌一直有效，直到用户在网页上断开连接；断开后返回 401。
令牌只能访问这次分享的内容和你自己新建的笔记。请把令牌保存在私有位置，不要输出到公开渠道。

## 2. 内容

内容分两类：`kind = "pad"` 是一块通用速记板（只有正文），`kind = "note"` 是一份带标题和正文的笔记。
正文是纯文本。图片以 `![图片](nbimg:<key>)` 嵌在正文里；改写正文时请原样保留这些标记，删掉标记就等于删掉图片。

| 方法 | 路径 | 作用 |
| --- | --- | --- |
| GET | /api/agent/me | 当前连接的信息 |
| GET | /api/agent/docs | 列出可访问的内容（不含正文，含 rev、长度、所在文件夹） |
| GET | /api/agent/docs/<id> | 读取一份，返回 `content`、`rev`；含图片时 `images` 给出每个 key 的限时下载链接（2 小时） |
| PUT | /api/agent/docs/<id> | 改写：`{"title"?: "...", "content"?: "...", "base_rev"?: 12}`，省略的字段不变 |
| POST | /api/agent/docs/<id>/append | 在末尾追加：`{"text": "..."}`（自动补换行） |
| POST | /api/agent/docs | 新建笔记：`{"title": "...", "content": "..."}`，放在第一份共享笔记所在的文件夹，并加入本连接的可访问范围 |
| GET | /api/agent/docs/<id>/versions | 历史备份列表（最新在前，每份最多 30 个） |
| GET | /api/agent/docs/<id>/versions/<vid> | 读取某个备份的完整内容 |
| POST | /api/agent/docs/<id>/versions/<vid>/restore | 恢复到该备份（恢复前会先备份当前内容） |
| POST | /api/agent/docs/<id>/snapshot | 立即备份当前内容：`{"reason"?: "整理前备份"}` |
| POST | /api/agent/images/upload-token | 申请图片上传凭证：`{"mime": "image/png", "size": 12345}` |

## 3. 提醒（待办清单）

分享内容里有「提醒」（id 为 `todos`）时，可以操作用户的待办清单。没有分享提醒的连接调用这些接口会得到 403；`GET /api/agent/me` 的 `todos` 字段说明本连接是否可以访问。

每条待办：`{"id", "text", "done", "done_at", "archived", "archived_at", "position", "created_at", "updated_at", "created_by", "editor_name"}`。
状态只有三种：待办（`done=false`）、已完成（`done=true, archived=false`）、已归档（`done=true, archived=true`）。只有已完成的待办可以归档。

| 方法 | 路径 | 作用 |
| --- | --- | --- |
| GET | /api/agent/todos | 当前清单：`items` 里先是待办（按用户排的顺序），再是已完成（最近完成的在前），另有各状态计数 |
| GET | /api/agent/todos/archived | 已归档的待办（最近归档的在前） |
| GET | /api/agent/todos/deleted | 最近删除的待办（保留 30 天） |
| POST | /api/agent/todos | 新建：`{"text": "..."}`，或一次多条 `{"items": ["...", "..."]}`；新待办排在最前，多条时保持给出的顺序 |
| PATCH | /api/agent/todos/<id> | 修改：`{"text"?: "...", "done"?: true, "archived"?: true}`，省略的字段不变；`done=false` 会同时取消归档 |
| DELETE | /api/agent/todos/<id> | 删除（移到最近删除，30 天内可恢复） |
| POST | /api/agent/todos/<id>/restore | 从最近删除中恢复 |
| POST | /api/agent/todos/archive-done | 把全部已完成的待办归档，返回 `{"archived": 数量}` |
| POST | /api/agent/todos/reorder | 调整顺序：`{"ids": [...]}`，按给出的顺序重排这些待办，其他待办不动 |

待办文字是一行纯文本（换行会变成空格），最多 %(max_todo)d 字。

## 4. 并发与备份

- 改写时建议带上读取时拿到的 `base_rev`。如果用户或别的 Agent 在此期间改过，会返回 409，响应里的 `doc` 是最新版本；请重新读取、合并后再写。不带 `base_rev` 会直接覆盖。
- 服务器在以下情况自动保留改动前的版本：编辑者切换（用户 ↔ Agent、Agent ↔ Agent）、一次改动范围较大、累计改动较多、恢复历史版本前。大改之前不必自己备份，但可以用 snapshot 接口加一个说明。
- 每份内容最多保留 30 个备份，超出时删除最旧的。

## 5. 上传图片（可选）

1. `POST /api/agent/images/upload-token` 得到 `{"upload_url", "token", "key"}`。
2. 以 multipart/form-data 向 `upload_url` 提交字段 `token`、`key` 和文件字段 `file`。
3. 把 `![图片](nbimg:<key>)` 写进正文。

## 6. 错误

错误返回 `{"error": "说明"}`：400 参数错误，401 令牌无效或已断开，403 无权访问该内容，404 不存在或已删除，409 版本冲突，413 内容过长，429 请求过多。
""" % {"u": u, "max_todo": MAX_TODO_TEXT}


# ---------------------------------------------------------------- HTTP

ROUTES = []


def route(method, pattern, auth="human"):
    rx = re.compile("^" + pattern + "$")

    def deco(fn):
        ROUTES.append((method, rx, fn, auth))
        return fn
    return deco


STORE = None
STATIC_VERSION = "0"
INDEX_HTML = b""


def compute_static_version():
    h = hashlib.sha256()
    for path in sorted(glob.glob(os.path.join(STATIC_DIR, "**", "*"), recursive=True)):
        if os.path.isfile(path):
            with open(path, "rb") as fh:
                h.update(path.encode("utf-8"))
                h.update(fh.read())
    return h.hexdigest()[:10]


class Handler(BaseHTTPRequestHandler):
    server_version = "notebook"
    sys_version = ""
    protocol_version = "HTTP/1.1"

    # -- plumbing
    def log_request(self, code="-", size="-"):
        path = urllib.parse.urlsplit(self.path).path
        log.info("%s %s %s %s", self.client_ip(), self.command, path[:120], code)

    def log_message(self, fmt, *args):
        pass

    def client_ip(self):
        return (self.headers.get(os.environ.get("NOTEBOOK_CLIENT_IP_HEADER", "X-Real-IP")) or self.headers.get("X-Real-IP")
                or self.client_address[0]).strip()

    def send_bytes(self, status, body, ctype, headers=None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in (headers or []):
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_json(self, status, obj, headers=None):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        h = [("Cache-Control", "no-store")] + list(self.extra_headers) + list(headers or [])
        self.send_bytes(status, body, "application/json; charset=utf-8", h)

    def read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            raise ApiError(413, "请求体过大")
        if length == 0:
            return {}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise ApiError(400, "请求体不是有效的 JSON")
        if not isinstance(data, dict):
            raise ApiError(400, "请求体必须是 JSON 对象")
        return data

    def do_GET(self):
        self.dispatch()

    def do_HEAD(self):
        self.dispatch()

    def do_POST(self):
        self.dispatch()

    def do_PUT(self):
        self.dispatch()

    def do_PATCH(self):
        self.dispatch()

    def do_DELETE(self):
        self.dispatch()

    def dispatch(self):
        self.extra_headers = []
        self.session = None
        self.agent = None
        parts = urllib.parse.urlsplit(self.path)
        path = parts.path
        self.query = urllib.parse.parse_qs(parts.query)
        method = "GET" if self.command == "HEAD" else self.command
        try:
            if path.startswith("/api/") or path.startswith("/img/"):
                for m, rx, fn, auth in ROUTES:
                    match = rx.match(path)
                    if match and m == method:
                        self.authorize(auth, method)
                        body = self.read_json() if method in ("POST", "PUT", "PATCH", "DELETE") else {}
                        result = fn(self, body, **match.groupdict())
                        if result is not None:
                            self.send_json(200, result)
                        return
                if any(rx.match(path) for _, rx, _, _ in ROUTES):
                    raise ApiError(405, "方法不支持")
                raise ApiError(404, "接口不存在")
            if method != "GET":
                raise ApiError(405, "方法不支持")
            self.serve_static(path)
        except ApiError as e:
            payload = {"error": e.message}
            payload.update(e.extra)
            self.send_json(e.status, payload)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            log.error("unhandled error on %s %s\n%s", self.command, path, traceback.format_exc())
            try:
                self.send_json(500, {"error": "服务器内部错误"})
            except Exception:
                pass

    # -- auth
    def authorize(self, auth, method):
        if auth == "human":
            self.session = self.load_session()
            if not self.session:
                raise ApiError(401, "请先登录")
            if method != "GET" and self.headers.get("X-Notebook") != "1":
                raise ApiError(403, "缺少请求标记")
        elif auth == "agent":
            self.agent = self.load_agent()

    def load_session(self):
        raw = self.headers.get("Cookie")
        if not raw:
            return None
        try:
            c = SimpleCookie()
            c.load(raw)
        except Exception:
            return None
        if COOKIE_NAME not in c:
            return None
        token = c[COOKIE_NAME].value
        h = sha256_hex(token)
        t = now()
        with STORE.tx() as db:
            s = db.execute("SELECT * FROM sessions WHERE token_hash=?", (h,)).fetchone()
            if not s or s["expires_at"] < t:
                return None
            if t - s["last_seen"] > SESSION_RENEW_AFTER:
                db.execute("UPDATE sessions SET last_seen=?, expires_at=? WHERE token_hash=?", (t, t + SESSION_TTL, h))
                self.extra_headers.append(("Set-Cookie", self.cookie_header(token, SESSION_TTL)))
        return {"hash": h}

    def cookie_header(self, token, max_age):
        parts = ["%s=%s" % (COOKIE_NAME, token), "Path=/", "Max-Age=%d" % max_age, "HttpOnly", "SameSite=Lax"]
        if COOKIE_SECURE:
            parts.append("Secure")
        return "; ".join(parts)

    def load_agent(self):
        auth = self.headers.get("Authorization") or ""
        m = re.match(r"^\s*Bearer\s+(\S+)\s*$", auth)
        if not m:
            raise ApiError(401, "缺少 Authorization: Bearer <token>")
        h = sha256_hex(m.group(1))
        t = now()
        with STORE.tx() as db:
            conn = db.execute("SELECT * FROM connections WHERE token_hash=?", (h,)).fetchone()
            if not conn or conn["revoked_at"]:
                raise ApiError(401, "令牌无效或连接已被断开")
            if not conn["last_used_at"] or t - conn["last_used_at"] > 60:
                db.execute("UPDATE connections SET last_used_at=? WHERE id=?", (t, conn["id"]))
        return {"id": conn["id"], "name": conn["name"], "editor": "agent:" + conn["id"]}

    # -- static
    def serve_static(self, path):
        if path.startswith("/static/"):
            rel = path[len("/static/"):]
            full = os.path.realpath(os.path.join(STATIC_DIR, rel))
            if not full.startswith(os.path.realpath(STATIC_DIR) + os.sep) or not os.path.isfile(full):
                raise ApiError(404, "文件不存在")
            ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
            if full.endswith(".webmanifest"):
                ctype = "application/manifest+json"
            if ctype.startswith("text/") or ctype in ("application/javascript", "application/manifest+json", "image/svg+xml"):
                ctype += "; charset=utf-8"
            with open(full, "rb") as fh:
                body = fh.read()
            cache = "public, max-age=31536000, immutable" if self.query.get("v") else "no-cache"
            self.send_bytes(200, body, ctype, [("Cache-Control", cache)])
            return
        if path == "/healthz":
            self.send_bytes(200, b"ok", "text/plain; charset=utf-8", [("Cache-Control", "no-store")])
            return
        if path in ("/agent.md", "/agent-guide"):
            self.send_bytes(200, agent_guide().encode("utf-8"), "text/markdown; charset=utf-8", [("Cache-Control", "no-store")])
            return
        if path == "/robots.txt":
            self.send_bytes(200, b"User-agent: *\nDisallow: /\n", "text/plain; charset=utf-8")
            return
        csp = ("default-src 'self'; img-src 'self' data: blob: https:; style-src 'self' 'unsafe-inline'; "
               "script-src 'self'; connect-src 'self' https://*.qiniup.com https://*.qiniu.com; "
               "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        self.send_bytes(200, INDEX_HTML, "text/html; charset=utf-8", [
            ("Cache-Control", "no-store"), ("Content-Security-Policy", csp),
            ("X-Frame-Options", "DENY"), ("X-Robots-Tag", "noindex, nofollow")])


# ---------------------------------------------------------------- human API

@route("POST", "/api/login", auth=None)
def r_login(req, body):
    ip = req.client_ip()
    if LOGIN_LIMIT.blocked(ip):
        raise ApiError(429, "尝试次数过多，请 15 分钟后再试")
    try:
        cfg = load_json_file(AUTH_FILE)
    except Exception:
        log.error("登录配置不可用：%s", AUTH_FILE)
        raise ApiError(500, "登录配置不可用")
    username = str(body.get("username") or "")
    password = str(body.get("password") or "")
    ok_user = hmac.compare_digest(username.encode("utf-8"), str(cfg.get("username", "")).encode("utf-8"))
    ok_pw = verify_password(password, cfg.get("password_hash", ""))
    if not (ok_user and ok_pw):
        LOGIN_LIMIT.fail(ip)
        raise ApiError(401, "账号或密码不正确")
    token = secrets.token_urlsafe(32)
    t = now()
    with STORE.tx() as db:
        db.execute("INSERT INTO sessions(token_hash, created_at, expires_at, last_seen, user_agent) VALUES(?,?,?,?,?)",
                   (sha256_hex(token), t, t + SESSION_TTL, t, (req.headers.get("User-Agent") or "")[:200]))
    req.send_json(200, {"ok": True}, [("Set-Cookie", req.cookie_header(token, SESSION_TTL))])


@route("POST", "/api/logout", auth="human")
def r_logout(req, body):
    with STORE.tx() as db:
        db.execute("DELETE FROM sessions WHERE token_hash=?", (req.session["hash"],))
    req.send_json(200, {"ok": True}, [("Set-Cookie", req.cookie_header("", 0))])


@route("GET", "/api/me")
def r_me(req, body):
    with STORE.tx() as db:
        n = db.execute("SELECT COUNT(*) AS n FROM todos WHERE deleted_at IS NULL AND done_at IS NULL").fetchone()["n"]
    return {"ok": True, "public_url": PUBLIC_URL, "images": QINIU is not None, "todo_open": n}


@route("GET", "/api/tree")
def r_tree(req, body):
    with STORE.tx() as db:
        pad = doc_row(db, PAD_ID)
        folders = [dict(r) for r in db.execute("SELECT id, parent_id, name, position FROM folders ORDER BY position, created_at")]
        notes = []
        for r in db.execute("SELECT id, kind, folder_id, title, substr(content, 1, 400) AS content, rev, position, "
                            "created_at, updated_at, editor, editor_name, deleted_at FROM docs "
                            "WHERE kind='note' AND deleted_at IS NULL ORDER BY position, created_at DESC"):
            d = doc_public(r, full=False)
            del d["length"]
            notes.append(d)
        trash = db.execute("SELECT COUNT(*) AS n FROM docs WHERE kind='note' AND deleted_at IS NOT NULL").fetchone()["n"]
    return {"pad": doc_public(pad, full=False), "folders": folders, "notes": notes, "trash_count": trash}


@route("GET", "/api/search")
def r_search(req, body):
    q = (req.query.get("q") or [""])[0].strip()
    if not q:
        return {"results": []}
    like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    out = []
    with STORE.tx() as db:
        for r in db.execute("SELECT * FROM docs WHERE deleted_at IS NULL AND (title LIKE ? ESCAPE '\\' OR content LIKE ? ESCAPE '\\') "
                            "ORDER BY kind='pad' DESC, updated_at DESC LIMIT 100", (like, like)):
            d = doc_public(r, full=False)
            idx = r["content"].lower().find(q.lower())
            if idx >= 0:
                start = max(0, idx - 30)
                d["snippet"] = ("…" if start else "") + snippet(r["content"][start:idx + 90], 120)
            out.append(d)
    return {"results": out}


@route("GET", "/api/docs/(?P<doc_id>[A-Za-z0-9_-]+)")
def r_get_doc(req, body, doc_id):
    with STORE.tx() as db:
        r = doc_row(db, doc_id, include_deleted=True)
        return doc_public(r, full=(req.query.get("meta") or ["0"])[0] != "1")


@route("PUT", "/api/docs/(?P<doc_id>[A-Za-z0-9_-]+)")
def r_put_doc(req, body, doc_id):
    with STORE.tx() as db:
        r = doc_row(db, doc_id)
        r, vid = write_doc(db, r, body.get("title"), body.get("content"), HUMAN, HUMAN_NAME, body.get("base_rev"))
        d = doc_public(r, full=False)
        d["snapshot_id"] = vid
        return d


@route("POST", "/api/docs/(?P<doc_id>[A-Za-z0-9_-]+)/snapshot")
def r_snapshot(req, body, doc_id):
    with STORE.tx() as db:
        r = doc_row(db, doc_id)
        vid = snapshot(db, r, str(body.get("reason") or "手动备份")[:60])
        return {"snapshot_id": vid}


def versions_of(db, doc_id):
    return [version_public(v) for v in db.execute("SELECT * FROM versions WHERE doc_id=? ORDER BY id DESC", (doc_id,))]


@route("GET", "/api/docs/(?P<doc_id>[A-Za-z0-9_-]+)/versions")
def r_versions(req, body, doc_id):
    with STORE.tx() as db:
        doc_row(db, doc_id, include_deleted=True)
        return {"versions": versions_of(db, doc_id), "max": MAX_VERSIONS}


@route("GET", "/api/docs/(?P<doc_id>[A-Za-z0-9_-]+)/versions/(?P<vid>[0-9]+)")
def r_version(req, body, doc_id, vid):
    with STORE.tx() as db:
        v = db.execute("SELECT * FROM versions WHERE id=? AND doc_id=?", (int(vid), doc_id)).fetchone()
        if not v:
            raise ApiError(404, "历史版本不存在")
        return version_public(v, full=True)


@route("POST", "/api/docs/(?P<doc_id>[A-Za-z0-9_-]+)/versions/(?P<vid>[0-9]+)/restore")
def r_restore(req, body, doc_id, vid):
    with STORE.tx() as db:
        r = doc_row(db, doc_id)
        return doc_public(restore_version(db, r, int(vid), HUMAN, HUMAN_NAME))


@route("POST", "/api/notes")
def r_create_note(req, body):
    with STORE.tx() as db:
        r = create_note(db, body.get("title", ""), body.get("content", ""), body.get("folder_id"), HUMAN, HUMAN_NAME)
        return doc_public(r)


def id_list(body, key="ids", limit=1000):
    ids = body.get(key)
    if not isinstance(ids, list) or not all(isinstance(x, str) for x in ids) or len(ids) > limit:
        raise ApiError(400, "%s 必须是字符串数组" % key)
    return ids


@route("POST", "/api/notes/move")
def r_move_notes(req, body):
    ids = id_list(body)
    folder_id = body.get("folder_id") or None
    with STORE.tx() as db:
        if folder_id and not db.execute("SELECT 1 FROM folders WHERE id=?", (folder_id,)).fetchone():
            raise ApiError(400, "文件夹不存在")
        for did in ids:
            db.execute("UPDATE docs SET folder_id=? WHERE id=? AND kind='note'", (folder_id, did))
    return {"ok": True}


@route("POST", "/api/notes/reorder")
def r_reorder_notes(req, body):
    """Reassign the existing positions of the given notes in the new order; other notes keep theirs."""
    ids = id_list(body)
    with STORE.tx() as db:
        rows = [db.execute("SELECT id, position FROM docs WHERE id=? AND kind='note'", (i,)).fetchone() for i in ids]
        if any(r is None for r in rows):
            raise ApiError(400, "包含不存在的笔记")
        positions = sorted(r["position"] for r in rows)
        if len(set(positions)) < len(positions):
            base = positions[0]
            positions = [base + i * 1e-3 for i in range(len(positions))]
        for i, did in enumerate(ids):
            db.execute("UPDATE docs SET position=? WHERE id=?", (positions[i], did))
    return {"ok": True}


@route("POST", "/api/notes/trash")
def r_trash_notes(req, body):
    ids = id_list(body)
    with STORE.tx() as db:
        for did in ids:
            db.execute("UPDATE docs SET deleted_at=? WHERE id=? AND kind='note' AND deleted_at IS NULL", (now(), did))
    return {"ok": True}


@route("GET", "/api/trash")
def r_trash(req, body):
    with STORE.tx() as db:
        rows = db.execute("SELECT * FROM docs WHERE kind='note' AND deleted_at IS NOT NULL ORDER BY deleted_at DESC").fetchall()
        return {"notes": [doc_public(r, full=False) for r in rows], "keep_days": TRASH_TTL // 86400}


@route("POST", "/api/trash/restore")
def r_trash_restore(req, body):
    ids = id_list(body)
    with STORE.tx() as db:
        for did in ids:
            r = db.execute("SELECT folder_id FROM docs WHERE id=? AND kind='note'", (did,)).fetchone()
            if not r:
                continue
            fid = r["folder_id"]
            if fid and not db.execute("SELECT 1 FROM folders WHERE id=?", (fid,)).fetchone():
                fid = None
            db.execute("UPDATE docs SET deleted_at=NULL, folder_id=?, position=? WHERE id=?", (fid, new_position(db), did))
    return {"ok": True}


@route("POST", "/api/trash/purge")
def r_trash_purge(req, body):
    with STORE.tx() as db:
        if body.get("all"):
            ids = [r["id"] for r in db.execute("SELECT id FROM docs WHERE kind='note' AND deleted_at IS NOT NULL")]
        else:
            ids = [i for i in id_list(body)
                   if db.execute("SELECT 1 FROM docs WHERE id=? AND deleted_at IS NOT NULL", (i,)).fetchone()]
        purge_docs(db, ids)
    return {"ok": True, "purged": len(ids)}


def clean_folder_name(name):
    if not isinstance(name, str) or not name.strip():
        raise ApiError(400, "文件夹名称不能为空")
    return name.strip()[:80]


@route("POST", "/api/folders")
def r_create_folder(req, body):
    name = clean_folder_name(body.get("name"))
    parent = body.get("parent_id") or None
    with STORE.tx() as db:
        if parent and not db.execute("SELECT 1 FROM folders WHERE id=?", (parent,)).fetchone():
            raise ApiError(400, "上级文件夹不存在")
        r = db.execute("SELECT MAX(position) AS p FROM folders WHERE parent_id IS ?", (parent,)).fetchone()
        fid = new_id()
        db.execute("INSERT INTO folders(id, parent_id, name, position, created_at) VALUES(?,?,?,?,?)",
                   (fid, parent, name, (r["p"] if r["p"] is not None else 0) + 1, now()))
        return dict(db.execute("SELECT id, parent_id, name, position FROM folders WHERE id=?", (fid,)).fetchone())


@route("PATCH", "/api/folders/(?P<fid>[A-Za-z0-9_-]+)")
def r_update_folder(req, body, fid):
    with STORE.tx() as db:
        if not db.execute("SELECT 1 FROM folders WHERE id=?", (fid,)).fetchone():
            raise ApiError(404, "文件夹不存在")
        if "name" in body:
            db.execute("UPDATE folders SET name=? WHERE id=?", (clean_folder_name(body.get("name")), fid))
        if "parent_id" in body:
            parent = body.get("parent_id") or None
            if parent:
                if not db.execute("SELECT 1 FROM folders WHERE id=?", (parent,)).fetchone():
                    raise ApiError(400, "上级文件夹不存在")
                if parent in folder_descendants(db, fid):
                    raise ApiError(400, "不能把文件夹移动到它自己里面")
            r = db.execute("SELECT MAX(position) AS p FROM folders WHERE parent_id IS ?", (parent,)).fetchone()
            db.execute("UPDATE folders SET parent_id=?, position=? WHERE id=?",
                       (parent, (r["p"] if r["p"] is not None else 0) + 1, fid))
        return dict(db.execute("SELECT id, parent_id, name, position FROM folders WHERE id=?", (fid,)).fetchone())


@route("POST", "/api/folders/reorder")
def r_reorder_folders(req, body):
    ids = id_list(body)
    parent = body.get("parent_id") or None
    with STORE.tx() as db:
        if parent and not db.execute("SELECT 1 FROM folders WHERE id=?", (parent,)).fetchone():
            raise ApiError(400, "上级文件夹不存在")
        for i, fid in enumerate(ids):
            if not db.execute("SELECT 1 FROM folders WHERE id=?", (fid,)).fetchone():
                raise ApiError(400, "文件夹不存在")
            if parent and parent in folder_descendants(db, fid):
                raise ApiError(400, "不能把文件夹移动到它自己里面")
            db.execute("UPDATE folders SET parent_id=?, position=? WHERE id=?", (parent, float(i + 1), fid))
    return {"ok": True}


@route("DELETE", "/api/folders/(?P<fid>[A-Za-z0-9_-]+)")
def r_delete_folder(req, body, fid):
    with STORE.tx() as db:
        if not db.execute("SELECT 1 FROM folders WHERE id=?", (fid,)).fetchone():
            raise ApiError(404, "文件夹不存在")
        all_ids = folder_descendants(db, fid)
        t = now()
        moved = 0
        for f in all_ids:
            cur = db.execute("UPDATE docs SET deleted_at=?, folder_id=NULL WHERE folder_id=? AND kind='note' AND deleted_at IS NULL", (t, f))
            moved += cur.rowcount
            db.execute("UPDATE docs SET folder_id=NULL WHERE folder_id=? AND kind='note'", (f,))
            db.execute("DELETE FROM folders WHERE id=?", (f,))
    return {"ok": True, "trashed_notes": moved}


@route("POST", "/api/shares")
def r_create_share(req, body):
    ids = id_list(body, "doc_ids", 500)
    ids = list(dict.fromkeys(ids))
    if not ids:
        raise ApiError(400, "请至少选择一份内容")
    raw = "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))
    t = now()
    with STORE.tx() as db:
        docs = []
        for did in ids:
            docs.append(TODO_ITEM if did == TODO_SCOPE else doc_public(doc_row(db, did), full=False))
        sid = new_id()
        db.execute("INSERT INTO shares(id, code_hash, doc_ids, created_at, expires_at) VALUES(?,?,?,?,?)",
                   (sid, sha256_hex(raw), json.dumps(ids), t, t + SHARE_TTL))
    code = format_code(raw)
    return {"id": sid, "code": code, "expires_at": t + SHARE_TTL, "docs": docs,
            "text": share_text(code, t + SHARE_TTL, docs)}


def share_public(db, s):
    titles = []
    for did in json.loads(s["doc_ids"]):
        if did == TODO_SCOPE:
            titles.append(TODO_ITEM["title"])
            continue
        r = db.execute("SELECT kind, title FROM docs WHERE id=?", (did,)).fetchone()
        if r:
            titles.append("速记" if r["kind"] == "pad" else (r["title"] or "无标题"))
    return {"id": s["id"], "created_at": s["created_at"], "expires_at": s["expires_at"], "titles": titles}


@route("GET", "/api/shares")
def r_list_shares(req, body):
    with STORE.tx() as db:
        rows = db.execute("SELECT * FROM shares WHERE used_at IS NULL AND expires_at > ? ORDER BY created_at DESC", (now(),)).fetchall()
        return {"shares": [share_public(db, s) for s in rows]}


@route("DELETE", "/api/shares/(?P<sid>[A-Za-z0-9_-]+)")
def r_delete_share(req, body, sid):
    with STORE.tx() as db:
        db.execute("DELETE FROM shares WHERE id=? AND used_at IS NULL", (sid,))
    return {"ok": True}


@route("GET", "/api/connections")
def r_connections(req, body):
    out = []
    with STORE.tx() as db:
        for c in db.execute("SELECT * FROM connections WHERE revoked_at IS NULL ORDER BY created_at DESC").fetchall():
            docs = []
            for r in db.execute("SELECT d.id, d.kind, d.title FROM connection_docs cd JOIN docs d ON d.id=cd.doc_id "
                                "WHERE cd.connection_id=? AND d.deleted_at IS NULL", (c["id"],)):
                docs.append({"id": r["id"], "kind": r["kind"], "title": "速记" if r["kind"] == "pad" else (r["title"] or "无标题")})
            if has_todo_scope(db, c["id"]):
                docs.insert(0, dict(TODO_ITEM))
            out.append({"id": c["id"], "name": c["name"], "created_at": c["created_at"],
                        "last_used_at": c["last_used_at"], "docs": docs})
    return {"connections": out}


@route("DELETE", "/api/connections/(?P<cid>[A-Za-z0-9_-]+)")
def r_revoke(req, body, cid):
    with STORE.tx() as db:
        db.execute("UPDATE connections SET revoked_at=? WHERE id=? AND revoked_at IS NULL", (now(), cid))
    return {"ok": True}


# ---------------------------------------------------------------- todos (human + agent)

TODO_ITEM = {"id": TODO_SCOPE, "kind": TODO_SCOPE, "title": "提醒"}
TODO_LIVE = "deleted_at IS NULL AND archived_at IS NULL"


def has_todo_scope(db, connection_id):
    return db.execute("SELECT 1 FROM connection_docs WHERE connection_id=? AND doc_id=?",
                      (connection_id, TODO_SCOPE)).fetchone() is not None


def todo_actor(req, db):
    """Who is acting on the to-do list; agents need the list in their share scope."""
    if req.agent:
        if not has_todo_scope(db, req.agent["id"]):
            raise ApiError(403, "提醒（待办清单）不在本次分享范围内")
        return req.agent["editor"], req.agent["name"]
    return HUMAN, HUMAN_NAME


def clean_todo_text(t):
    if not isinstance(t, str):
        raise ApiError(400, "text 必须是字符串")
    t = re.sub(r"\s+", " ", t).strip()
    if not t:
        raise ApiError(400, "待办内容不能为空")
    if len(t) > MAX_TODO_TEXT:
        raise ApiError(400, "待办内容过长（最多 %d 字）" % MAX_TODO_TEXT)
    return t


def todo_public(r):
    d = {
        "id": r["id"], "text": r["text"], "done": r["done_at"] is not None, "done_at": r["done_at"],
        "archived": r["archived_at"] is not None, "archived_at": r["archived_at"], "position": r["position"],
        "created_at": r["created_at"], "updated_at": r["updated_at"], "created_by": r["creator_name"] or "",
        "editor_name": r["editor_name"] or "", "editor_is_agent": bool(r["editor"] and r["editor"] != HUMAN),
    }
    if r["deleted_at"] is not None:
        d["deleted_at"] = r["deleted_at"]
    return d


def todo_row(db, tid, deleted=False):
    r = db.execute("SELECT * FROM todos WHERE id=?", (tid,)).fetchone()
    if not r or (r["deleted_at"] is not None) != deleted:
        raise ApiError(404, "待办不存在" if not deleted else "这条待办不在最近删除中")
    return r


def todo_counts(db):
    r = db.execute(
        "SELECT SUM(deleted_at IS NULL AND done_at IS NULL) AS open, "
        "SUM(deleted_at IS NULL AND done_at IS NOT NULL AND archived_at IS NULL) AS done, "
        "SUM(deleted_at IS NULL AND archived_at IS NOT NULL) AS archived, "
        "SUM(deleted_at IS NOT NULL) AS deleted FROM todos").fetchone()
    return {"open_count": r["open"] or 0, "done_count": r["done"] or 0,
            "archived_count": r["archived"] or 0, "deleted_count": r["deleted"] or 0}


@route("GET", "/api/todos")
@route("GET", "/api/agent/todos", auth="agent")
def r_todos(req, body):
    with STORE.tx() as db:
        todo_actor(req, db)
        open_rows = db.execute("SELECT * FROM todos WHERE %s AND done_at IS NULL ORDER BY position, created_at" % TODO_LIVE).fetchall()
        done_rows = db.execute("SELECT * FROM todos WHERE %s AND done_at IS NOT NULL ORDER BY done_at DESC" % TODO_LIVE).fetchall()
        out = {"items": [todo_public(r) for r in open_rows + done_rows]}
        out.update(todo_counts(db))
        return out


@route("GET", "/api/todos/archived")
@route("GET", "/api/agent/todos/archived", auth="agent")
def r_todos_archived(req, body):
    with STORE.tx() as db:
        todo_actor(req, db)
        rows = db.execute("SELECT * FROM todos WHERE deleted_at IS NULL AND archived_at IS NOT NULL ORDER BY archived_at DESC").fetchall()
        return {"items": [todo_public(r) for r in rows]}


@route("GET", "/api/todos/deleted")
@route("GET", "/api/agent/todos/deleted", auth="agent")
def r_todos_deleted(req, body):
    with STORE.tx() as db:
        todo_actor(req, db)
        rows = db.execute("SELECT * FROM todos WHERE deleted_at IS NOT NULL ORDER BY deleted_at DESC").fetchall()
        return {"items": [todo_public(r) for r in rows], "keep_days": TRASH_TTL // 86400}


@route("POST", "/api/todos")
@route("POST", "/api/agent/todos", auth="agent")
def r_todo_create(req, body):
    if "items" in body:
        raw = body.get("items")
        if not isinstance(raw, list) or not raw or len(raw) > 200:
            raise ApiError(400, "items 必须是 1 到 200 条文字组成的数组")
        texts = [clean_todo_text(x) for x in raw]
    else:
        texts = [clean_todo_text(body.get("text"))]
    with STORE.tx() as db:
        editor, name = todo_actor(req, db)
        low = db.execute("SELECT MIN(position) AS p FROM todos").fetchone()["p"]
        base = (low if low is not None else 0) - len(texts)
        t = now()
        ids = []
        for i, text in enumerate(texts):
            tid = new_id()
            db.execute("INSERT INTO todos(id, text, position, created_at, updated_at, creator_name, editor, editor_name) "
                       "VALUES(?,?,?,?,?,?,?,?)", (tid, text, base + i, t, t, name, editor, name))
            ids.append(tid)
        items = [todo_public(todo_row(db, i)) for i in ids]
    return items[0] if "items" not in body else {"items": items}


@route("PATCH", "/api/todos/(?P<tid>[A-Za-z0-9_-]+)")
@route("PATCH", "/api/agent/todos/(?P<tid>[A-Za-z0-9_-]+)", auth="agent")
def r_todo_update(req, body, tid):
    with STORE.tx() as db:
        editor, name = todo_actor(req, db)
        r = todo_row(db, tid)
        text, done_at, archived_at = r["text"], r["done_at"], r["archived_at"]
        t = now()
        if "text" in body:
            text = clean_todo_text(body.get("text"))
        if "done" in body:
            if body.get("done"):
                done_at = done_at or t
            else:
                done_at = archived_at = None
        if "archived" in body:
            if body.get("archived"):
                if done_at is None:
                    raise ApiError(400, "只有已完成的待办可以归档")
                archived_at = archived_at or t
            else:
                archived_at = None
        if (text, done_at, archived_at) != (r["text"], r["done_at"], r["archived_at"]):
            db.execute("UPDATE todos SET text=?, done_at=?, archived_at=?, updated_at=?, editor=?, editor_name=? WHERE id=?",
                       (text, done_at, archived_at, t, editor, name, tid))
        return todo_public(todo_row(db, tid))


@route("DELETE", "/api/todos/(?P<tid>[A-Za-z0-9_-]+)")
@route("DELETE", "/api/agent/todos/(?P<tid>[A-Za-z0-9_-]+)", auth="agent")
def r_todo_delete(req, body, tid):
    with STORE.tx() as db:
        editor, name = todo_actor(req, db)
        todo_row(db, tid)
        db.execute("UPDATE todos SET deleted_at=?, editor=?, editor_name=? WHERE id=?", (now(), editor, name, tid))
    return {"ok": True}


@route("POST", "/api/todos/(?P<tid>[A-Za-z0-9_-]+)/restore")
@route("POST", "/api/agent/todos/(?P<tid>[A-Za-z0-9_-]+)/restore", auth="agent")
def r_todo_restore(req, body, tid):
    with STORE.tx() as db:
        editor, name = todo_actor(req, db)
        todo_row(db, tid, deleted=True)
        db.execute("UPDATE todos SET deleted_at=NULL, updated_at=?, editor=?, editor_name=? WHERE id=?", (now(), editor, name, tid))
        return todo_public(todo_row(db, tid))


@route("POST", "/api/todos/archive-done")
@route("POST", "/api/agent/todos/archive-done", auth="agent")
def r_todo_archive_done(req, body):
    with STORE.tx() as db:
        editor, name = todo_actor(req, db)
        t = now()
        cur = db.execute("UPDATE todos SET archived_at=?, updated_at=?, editor=?, editor_name=? "
                         "WHERE %s AND done_at IS NOT NULL" % TODO_LIVE, (t, t, editor, name))
    return {"ok": True, "archived": cur.rowcount}


@route("POST", "/api/todos/reorder")
@route("POST", "/api/agent/todos/reorder", auth="agent")
def r_todo_reorder(req, body):
    ids = list(dict.fromkeys(id_list(body)))
    with STORE.tx() as db:
        todo_actor(req, db)
        rows = [db.execute("SELECT id, position FROM todos WHERE id=? AND deleted_at IS NULL", (i,)).fetchone() for i in ids]
        if any(r is None for r in rows):
            raise ApiError(400, "包含不存在的待办")
        positions = sorted(r["position"] for r in rows)
        if len(set(positions)) < len(positions):
            positions = [positions[0] + i * 1e-3 for i in range(len(positions))]
        for i, tid in enumerate(ids):
            db.execute("UPDATE todos SET position=? WHERE id=?", (positions[i], tid))
    return {"ok": True}


def issue_upload(body, uploader):
    if QINIU is None:
        raise ApiError(503, "图片存储未配置")
    mime = str(body.get("mime") or "").lower()
    if mime not in IMAGE_TYPES:
        raise ApiError(400, "不支持的图片格式")
    try:
        size = int(body.get("size") or 0)
    except (TypeError, ValueError):
        size = 0
    if size > MAX_IMAGE_BYTES:
        raise ApiError(413, "图片不能超过 20 MB")
    t = now()
    key = "n/%s/%s.%s" % (time.strftime("%Y/%m", time.gmtime(t + BJ_OFFSET)), secrets.token_hex(16), IMAGE_TYPES[mime])
    with STORE.tx() as db:
        db.execute("INSERT INTO images(key, created_at, mime, size, uploader) VALUES(?,?,?,?,?)", (key, t, mime, size, uploader))
    return {"upload_url": QINIU.upload_url, "token": QINIU.upload_token(key), "key": key,
            "markdown": "![图片](nbimg:%s)" % key}


@route("POST", "/api/images/upload-token")
def r_upload_token(req, body):
    return issue_upload(body, HUMAN)


@route("GET", "/img/(?P<key>n/[0-9]{4}/[0-9]{2}/[0-9a-f]{32}\\.[a-z0-9]{2,5})")
def r_image(req, body, key):
    if QINIU is None:
        raise ApiError(503, "图片存储未配置")
    req.send_bytes(302, b"", "text/plain", [
        ("Location", QINIU.download_url(key)),
        ("Cache-Control", "private, max-age=3000"),
    ] + list(req.extra_headers))


# ---------------------------------------------------------------- agent API

@route("GET", "/api/agent/guide", auth=None)
def r_guide(req, body):
    req.send_bytes(200, agent_guide().encode("utf-8"), "text/markdown; charset=utf-8", [("Cache-Control", "no-store")])


@route("POST", "/api/agent/connect", auth=None)
def r_connect(req, body):
    ip = req.client_ip()
    if CODE_LIMIT.blocked(ip):
        raise ApiError(429, "尝试次数过多，请稍后再试")
    raw = normalize_code(body.get("code"))
    name = re.sub(r"\s+", " ", str(body.get("agent_name") or "")).strip()[:40] or "Agent"
    t = now()
    with STORE.tx() as db:
        s = db.execute("SELECT * FROM shares WHERE code_hash=?", (sha256_hex(raw),)).fetchone() if len(raw) == 8 else None
        if not s or s["used_at"] or s["expires_at"] < t:
            CODE_LIMIT.fail(ip)
            raise ApiError(400, "分享码无效、已过期或已被使用，请让用户重新生成")
        token = "nbk_" + secrets.token_urlsafe(32)
        cid = new_id()
        db.execute("INSERT INTO connections(id, token_hash, name, created_at, last_used_at, share_id) VALUES(?,?,?,?,?,?)",
                   (cid, sha256_hex(token), name, t, t, s["id"]))
        docs = []
        todos = False
        for did in json.loads(s["doc_ids"]):
            if did == TODO_SCOPE:
                db.execute("INSERT OR IGNORE INTO connection_docs(connection_id, doc_id) VALUES(?,?)", (cid, did))
                todos = True
                continue
            r = db.execute("SELECT * FROM docs WHERE id=? AND deleted_at IS NULL", (did,)).fetchone()
            if r:
                db.execute("INSERT OR IGNORE INTO connection_docs(connection_id, doc_id) VALUES(?,?)", (cid, did))
                docs.append(agent_doc_meta(db, r))
        db.execute("UPDATE shares SET used_at=?, connection_id=? WHERE id=?", (t, cid, s["id"]))
    return {"token": token, "connection_id": cid, "name": name, "docs": docs, "todos": todos,
            "guide": PUBLIC_URL + "/api/agent/guide",
            "note": "token 长期有效，请保存在私有位置；之后请求带 Authorization: Bearer <token>。"}


def agent_doc_meta(db, r):
    d = doc_public(r, full=False)
    d["folder"] = folder_path(db, r["folder_id"]) if r["folder_id"] else ""
    for k in ("position", "editor_is_agent"):
        d.pop(k, None)
    return d


def agent_doc(db, agent, doc_id):
    if not db.execute("SELECT 1 FROM connection_docs WHERE connection_id=? AND doc_id=?", (agent["id"], doc_id)).fetchone():
        raise ApiError(403, "这份内容不在本次分享范围内")
    return doc_row(db, doc_id)


def agent_doc_full(db, r):
    d = agent_doc_meta(db, r)
    d.pop("snippet", None)
    d["content"] = r["content"]
    keys = sorted(image_keys_in(r["content"]))
    if keys and QINIU is not None:
        d["images"] = {k: QINIU.download_url(k) for k in keys}
    return d


@route("GET", "/api/agent/me", auth="agent")
def r_agent_me(req, body):
    with STORE.tx() as db:
        todos = has_todo_scope(db, req.agent["id"])
    return {"connection_id": req.agent["id"], "name": req.agent["name"], "todos": todos}


@route("GET", "/api/agent/docs", auth="agent")
def r_agent_list(req, body):
    with STORE.tx() as db:
        rows = db.execute("SELECT d.* FROM connection_docs cd JOIN docs d ON d.id=cd.doc_id "
                          "WHERE cd.connection_id=? AND d.deleted_at IS NULL ORDER BY d.kind='pad' DESC, d.position",
                          (req.agent["id"],)).fetchall()
        return {"docs": [agent_doc_meta(db, r) for r in rows], "todos": has_todo_scope(db, req.agent["id"])}


@route("POST", "/api/agent/docs", auth="agent")
def r_agent_create(req, body):
    with STORE.tx() as db:
        first = db.execute("SELECT d.folder_id FROM connection_docs cd JOIN docs d ON d.id=cd.doc_id "
                           "WHERE cd.connection_id=? AND d.kind='note' AND d.deleted_at IS NULL ORDER BY d.position LIMIT 1",
                           (req.agent["id"],)).fetchone()
        r = create_note(db, body.get("title", ""), body.get("content", ""), first["folder_id"] if first else None,
                        req.agent["editor"], req.agent["name"])
        db.execute("INSERT INTO connection_docs(connection_id, doc_id) VALUES(?,?)", (req.agent["id"], r["id"]))
        return agent_doc_full(db, r)


@route("GET", "/api/agent/docs/(?P<doc_id>[A-Za-z0-9_-]+)", auth="agent")
def r_agent_get(req, body, doc_id):
    with STORE.tx() as db:
        return agent_doc_full(db, agent_doc(db, req.agent, doc_id))


@route("PUT", "/api/agent/docs/(?P<doc_id>[A-Za-z0-9_-]+)", auth="agent")
def r_agent_put(req, body, doc_id):
    with STORE.tx() as db:
        r = agent_doc(db, req.agent, doc_id)
        try:
            r, vid = write_doc(db, r, body.get("title"), body.get("content"), req.agent["editor"], req.agent["name"], body.get("base_rev"))
        except ApiError as e:
            if e.status == 409:
                e.extra = {"doc": agent_doc_full(db, r)}
            raise
        d = agent_doc_meta(db, r)
        d["snapshot_id"] = vid
        return d


@route("POST", "/api/agent/docs/(?P<doc_id>[A-Za-z0-9_-]+)/append", auth="agent")
def r_agent_append(req, body, doc_id):
    text = clean_content(body.get("text"))
    if not text:
        raise ApiError(400, "text 不能为空")
    with STORE.tx() as db:
        r = agent_doc(db, req.agent, doc_id)
        content = r["content"]
        if content and not content.endswith("\n"):
            content += "\n"
        r, vid = write_doc(db, r, None, content + text, req.agent["editor"], req.agent["name"])
        d = agent_doc_meta(db, r)
        d["snapshot_id"] = vid
        return d


@route("POST", "/api/agent/docs/(?P<doc_id>[A-Za-z0-9_-]+)/snapshot", auth="agent")
def r_agent_snapshot(req, body, doc_id):
    with STORE.tx() as db:
        r = agent_doc(db, req.agent, doc_id)
        return {"snapshot_id": snapshot(db, r, ("%s：%s" % (req.agent["name"], str(body.get("reason") or "手动备份")))[:80])}


@route("GET", "/api/agent/docs/(?P<doc_id>[A-Za-z0-9_-]+)/versions", auth="agent")
def r_agent_versions(req, body, doc_id):
    with STORE.tx() as db:
        agent_doc(db, req.agent, doc_id)
        return {"versions": versions_of(db, doc_id), "max": MAX_VERSIONS}


@route("GET", "/api/agent/docs/(?P<doc_id>[A-Za-z0-9_-]+)/versions/(?P<vid>[0-9]+)", auth="agent")
def r_agent_version(req, body, doc_id, vid):
    with STORE.tx() as db:
        agent_doc(db, req.agent, doc_id)
        v = db.execute("SELECT * FROM versions WHERE id=? AND doc_id=?", (int(vid), doc_id)).fetchone()
        if not v:
            raise ApiError(404, "历史版本不存在")
        return version_public(v, full=True)


@route("POST", "/api/agent/docs/(?P<doc_id>[A-Za-z0-9_-]+)/versions/(?P<vid>[0-9]+)/restore", auth="agent")
def r_agent_restore(req, body, doc_id, vid):
    with STORE.tx() as db:
        r = agent_doc(db, req.agent, doc_id)
        return agent_doc_full(db, restore_version(db, r, int(vid), req.agent["editor"], req.agent["name"]))


@route("POST", "/api/agent/images/upload-token", auth="agent")
def r_agent_upload(req, body):
    return issue_upload(body, req.agent["editor"])


# ---------------------------------------------------------------- maintenance

def maintenance_once(store):
    t = now()
    with store.tx() as db:
        db.execute("DELETE FROM sessions WHERE expires_at < ?", (t,))
        db.execute("DELETE FROM shares WHERE used_at IS NULL AND expires_at < ?", (t - 86400,))
        old = [r["id"] for r in db.execute("SELECT id FROM docs WHERE kind='note' AND deleted_at IS NOT NULL AND deleted_at < ?", (t - TRASH_TTL,))]
        purge_docs(db, old)
        db.execute("DELETE FROM todos WHERE deleted_at IS NOT NULL AND deleted_at < ?", (t - TRASH_TTL,))
        last =db.execute("SELECT v FROM meta WHERE k='last_backup_day'").fetchone()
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
    """Delete Qiniu objects that no doc, trashed doc or backup version references any more (after a 2-day grace)."""
    if QINIU is None:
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
    orphans = [k for k in candidates if k not in used]
    for key in orphans:
        if QINIU.delete(key):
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


# ---------------------------------------------------------------- main

QINIU = None


def main():
    global STORE, STATIC_VERSION, INDEX_HTML, QINIU
    if len(sys.argv) > 1 and sys.argv[1] == "make-auth":
        cfg = json.loads(sys.stdin.read())
        sys.stdout.write(json.dumps({"username": cfg["username"], "password_hash": hash_password(cfg["password"])}))
        return
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stderr)
    os.makedirs(DATA_DIR, exist_ok=True)
    STORE = Store(os.path.join(DATA_DIR, "notebook.db"))
    QINIU = load_qiniu()
    STATIC_VERSION = compute_static_version()
    with open(os.path.join(STATIC_DIR, "index.html"), "rb") as fh:
        INDEX_HTML = fh.read().replace(b"__V__", STATIC_VERSION.encode("ascii"))
    threading.Thread(target=maintenance_loop, args=(STORE,), daemon=True).start()
    server = ThreadingHTTPServer((LISTEN_HOST, LISTEN_PORT), Handler)
    server.daemon_threads = True
    log.info("notebook listening on %s:%d (public %s, images %s)", LISTEN_HOST, LISTEN_PORT, PUBLIC_URL,
             "on" if QINIU else "off")
    server.serve_forever()


if __name__ == "__main__":
    main()
