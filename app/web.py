"""HTTP plumbing: route table, request handler, auth, static files."""

import glob
import gzip
import hashlib
import html
import json
import mimetypes
import os
import re
import socket
import time
import traceback
import urllib.parse
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler

from .settings import client_ip
from .config import AGENT_ACTIVITY, GZIP_MIN, SETTINGS_BYTES, STATIC_CACHE_SECONDS, site, snapshot
from .config import CLIENT_IP_HEADER, TRUSTED_PROXIES, COOKIE_NAME, COOKIE_SECURE, MAX_BODY, SESSION_RENEW_AFTER, STATIC_DIR
from .util import ApiError, log, now, sha256_hex
from .agents import create_agent
from . import state
from .guide import agent_guide


# ---------------------------------------------------------------- HTTP

ROUTES = []


def route(method, pattern, auth="human", raw=False):
    rx = re.compile("^" + pattern + "$")

    def deco(fn):
        ROUTES.append((method, rx, fn, auth, raw))
        return fn
    return deco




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
        log.info("%s %s %s %s", self.client_ip(), self.command, "/api/calendar/[redacted]" if path.startswith("/api/calendar/") else path[:120], code)

    def log_message(self, fmt, *args):
        pass

    def client_ip(self):
        return client_ip(self.client_address[0], self.headers, TRUSTED_PROXIES, CLIENT_IP_HEADER)

    def send_bytes(self, status, body, ctype, headers=None, compress=False):
        headers = list(headers or [])
        if compress and len(body) >= GZIP_MIN and "gzip" in (self.headers.get("Accept-Encoding") or ""):
            body = gzip.compress(body, 6)
            headers += [("Content-Encoding", "gzip"), ("Vary", "Accept-Encoding")]
        self.send_response(status)
        if self.close_connection:
            self.send_header("Connection", "close")
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_json(self, status, obj, headers=None):
        """A successful GET carries an ETag; when the request's If-None-Match matches, the answer is 304 with no body
        (the web client keeps the copy it already has). A top-level "now" (the server clock in to-do lists) is kept
        out of the ETag so that an unchanged list still matches; it is appended to the body afterwards."""
        h = [("Cache-Control", "no-store")] + list(self.extra_headers) + list(headers or [])
        clock = None
        if isinstance(obj, dict) and "now" in obj:
            obj = dict(obj)
            clock = obj.pop("now")
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        if status == 200 and self.command in ("GET", "HEAD"):
            tag = 'W/"%s"' % hashlib.sha1(body).hexdigest()[:20]
            h.append(("ETag", tag))
            if tag in [t.strip() for t in (self.headers.get("If-None-Match") or "").split(",")]:
                self.send_response(304)
                for k, v in h:
                    self.send_header(k, v)
                self.end_headers()
                return
        if clock is not None:
            body = body[:-1] + (b", " if len(body) > 2 else b"") + b'"now": ' + json.dumps(clock).encode("utf-8") + b"}"
        self.send_bytes(status, body, "application/json; charset=utf-8", h, compress=True)

    def read_json(self):
        lengths = self.headers.get_all("Content-Length", ["0"])
        if (self.headers.get("Transfer-Encoding") or len(lengths) != 1 or
                not re.fullmatch(r"[0-9]{1,12}", lengths[0])):
            raise ApiError(400, "请求长度无效")
        length = int(lengths[0])
        if length > MAX_BODY or (self.path.split("?", 1)[0] == "/api/settings" and length > SETTINGS_BYTES):
            raise ApiError(413, "请求体过大")
        raw = self.rfile.read(length)
        self.body_pending = False
        if length == 0:
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise ApiError(400, "请求体不是有效的 JSON")
        if not isinstance(data, dict):
            raise ApiError(400, "请求体必须是 JSON 对象")
        return data

    def finish_rejection(self):
        # Signal the completed error response before discarding in-flight bytes.
        # Closing with unread data can reset the connection on Windows.
        try:
            self.wfile.flush()
            self.connection.shutdown(socket.SHUT_WR)
            self.connection.settimeout(0.25)
            until = time.monotonic() + 1
            while time.monotonic() < until and self.rfile.read1(65536):
                pass
        except OSError:
            pass

    def do_GET(self):
        self.dispatch()

    do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = do_GET

    @snapshot()
    def dispatch(self):
        self.body_pending = self.command in ("POST", "PUT", "PATCH", "DELETE")
        self.extra_headers = []
        self.session = None
        self.agent = None
        parts = urllib.parse.urlsplit(self.path)
        path = parts.path
        self.query = urllib.parse.parse_qs(parts.query)
        method = "GET" if self.command == "HEAD" else self.command
        try:
            if path.startswith("/api/") or path.startswith("/img/"):
                for m, rx, fn, auth, raw in ROUTES:
                    match = rx.match(path)
                    if match and m == method:
                        self.authorize(auth, method)
                        body = self.read_json() if not raw and method in ("POST", "PUT", "PATCH", "DELETE") else {}
                        result = fn(self, body, **match.groupdict())
                        if result is not None:
                            self.send_json(200, result)
                        return
                if any(rx.match(path) for _, rx, _, _, _ in ROUTES):
                    raise ApiError(405, "方法不支持")
                raise ApiError(404, "接口不存在")
            if method != "GET":
                raise ApiError(405, "方法不支持")
            self.serve_static(path)
        except ApiError as e:
            payload = {"error": e.message}
            payload.update(e.extra)
            if self.body_pending:
                self.close_connection = True
            self.send_json(e.status, payload)
            if self.body_pending:
                self.finish_rejection()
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
        with state.STORE.tx() as db:
            s = db.execute("SELECT * FROM sessions WHERE token_hash=?", (h,)).fetchone()
            if not s or s["expires_at"] < t:
                return None
            if t - s["last_seen"] > min(SESSION_RENEW_AFTER, site().rules.session_days * 43200):
                db.execute("UPDATE sessions SET last_seen=?, expires_at=? WHERE token_hash=?", (t, t + site().rules.session_days * 86400, h))
                self.extra_headers.append(("Set-Cookie", self.cookie_header(token, site().rules.session_days * 86400)))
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
        with state.STORE.tx() as db:
            conn = db.execute("SELECT * FROM connections WHERE token_hash=?", (h,)).fetchone()
            if not conn or conn["revoked_at"]:
                raise ApiError(401, "令牌无效或连接已被断开")
            a = db.execute("SELECT * FROM agents WHERE id=?", (conn["agent_id"],)).fetchone() if conn["agent_id"] else None
            if a is None:
                a = create_agent(db, conn["name"])
                db.execute("UPDATE connections SET agent_id=? WHERE id=?", (a["id"], conn["id"]))
            elif a["deleted_at"]:
                raise ApiError(401, "令牌无效或连接已被断开")
            if not conn["last_used_at"] or t - conn["last_used_at"] > AGENT_ACTIVITY:
                db.execute("UPDATE connections SET last_used_at=? WHERE id=?", (t, conn["id"]))
        return {"id": conn["id"], "name": a["name"], "editor": "agent:" + conn["id"],
                "agent_id": a["id"], "handle": a["handle"]}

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
            if rel == "manifest.webmanifest":
                manifest = json.loads(body)
                manifest.update(name=site().title, short_name=site().title)
                body = json.dumps(manifest, ensure_ascii=False).encode()
                cache = "no-store"
            else:
                cache = "no-cache"
                if self.query.get("v") and STATIC_CACHE_SECONDS:
                    cache = "public, max-age=%d, immutable" % STATIC_CACHE_SECONDS
            self.send_bytes(200, body, ctype, [("Cache-Control", cache)])
            return
        if path == "/healthz":
            self.send_bytes(200, b"ok", "text/plain; charset=utf-8", [("Cache-Control", "no-store")])
            return
        if path in ("/agent.md", "/agent-guide"):
            self.send_bytes(200, agent_guide().encode("utf-8"), "text/markdown; charset=utf-8", [("Cache-Control", "no-store")], compress=True)
            return
        if path == "/robots.txt":
            self.send_bytes(200, b"User-agent: *\nDisallow: /\n", "text/plain; charset=utf-8")
            return
        csp = ("default-src 'self'; img-src 'self' data: blob: " + site().storage.image_origins + "; "
               "style-src 'self' 'unsafe-inline'; "
               "script-src 'self'; connect-src 'self' " + site().storage.upload_origin + "; "
               "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        page = state.INDEX_HTML.replace(b"__SESSION_DAYS__", str(site().rules.session_days).encode())
        page = page.replace(b"__SITE_TITLE__", html.escape(site().title).encode())
        self.send_bytes(200, page, "text/html; charset=utf-8", [
            ("Cache-Control", "no-store"), ("Content-Security-Policy", csp),
            ("X-Frame-Options", "DENY"), ("X-Robots-Tag", "noindex, nofollow")])
