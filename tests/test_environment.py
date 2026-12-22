"""Deployment settings tested via a real listening service, jobs, API and signed URLs."""

import base64
import contextlib
import json
import http.client
import io
import tarfile
from unittest.mock import patch
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.parse import urlsplit, parse_qs
from urllib.request import ProxyHandler, build_opener
from test_storage import PASS, PNG, ROOT, Bucket, Client, bucket, free_port, put, start_server, ticket, util
from test_settings import update


@contextlib.contextmanager
def running(root, values, **env):
    profile = root / "site.env"
    value = lambda v: json.dumps(v, ensure_ascii=False) if isinstance(v, (list, dict)) else str(v)
    profile.write_text("".join("NOTEBOOK_%s=%s\n" % (k, value(v)) for k, v in values.items()), encoding="utf8")
    options = dict(os.environ, NOTEBOOK_CONFIG_FILE=str(profile), **env)
    host = values["HOST"]
    address = "http://%s:%s" % (("[" + host + "]") if ":" in host else host, values["PORT"])
    opener = build_opener(ProxyHandler({}))
    with (root / "log").open("wb") as log:
        proc = start_server(options, log)
        try:
            for _ in range(120):
                if proc.poll() is not None:
                    raise AssertionError("isolated service exited before ready")
                try:
                    with opener.open(address + "/healthz", timeout=1) as r:
                        if r.read() == b"ok":
                            break
                except OSError:
                    time.sleep(0.05)
            else:
                raise AssertionError("health timeout")
            yield Client(address), options
        finally:
            proc.stdin.close()
            proc.wait(timeout=8)


class Environment(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="settings #")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.data = self.root / "custom"
        self.auth = self.root / "sign-in.json"
        self.auth.write_text(json.dumps({"username": "owner", "password_hash": util.hash_password(PASS, 1000)}))
        self.values = dict(
            DATA_DIR=self.data,
            AUTH_FILE=self.auth,
            PORT=free_port(),
            HOST="127.0.0.1",
            PUBLIC_URL="https://site.example.org",
            COOKIE_SECURE=0,
        )
        self.creds = {"username": "owner", "password": PASS}

    def enter(self, me):
        status, _, h = me.call("POST", "/api/login", self.creds)
        self.assertEqual(status, 200)
        return h["Set-Cookie"]

    def test_profile_size_and_static_cache(self):
        changes = {"source_labels": {str(i): "x" * 40 for i in range(32)}}
        for size, age, status in [(1, 97, 413), (2, 0, 200)]:
            self.values.update(SETTINGS_KIB=size, STATIC_CACHE_SECONDS=age)
            with running(self.root, self.values) as (me, _):
                self.enter(me)
                current = me.call("GET", "/api/settings")[1]
                self.assertEqual(update(me, current, changes, PASS)[0], status)
                self.assertEqual(me.call("GET", "/static/app.js")[2]["Cache-Control"], "no-cache")
                cache = me.call("GET", "/static/app.js?v=fixture")[2]["Cache-Control"]
                self.assertEqual(cache, "public, max-age=97, immutable" if age else "no-cache")
                self.assertEqual(me.call("GET", "/static/manifest.webmanifest?v=x")[2]["Cache-Control"], "no-store")
                self.assertEqual(me.call("POST", "/api/notes", {"content": "x" * 4096})[0], 200)

    def test_image_host_reply_limit(self):
        def upload(req):
            req.rfile.read(int(req.headers["Content-Length"]))
            payload = json.dumps({"data": {"url": req.server.result}}).encode()
            req.answer(payload.ljust(req.server.size))

        with bucket() as srv, patch.object(Bucket, "do_POST", upload):
            path = self.root / "hosts.json"
            cfg = dict(type="http", method="POST", upload_url=srv.base,
                       download_base=srv.base + "/media", public=True)
            path.write_text(json.dumps({"photo": cfg}))
            self.values.update(STORAGE_FILE=path, IMAGE_STORAGE="photo", PUBLIC_URL="http://127.0.0.1:%d" % self.values["PORT"])
            for kib in (1, 80):
                self.values["IMAGE_REPLY_KIB"] = kib
                with running(self.root, self.values) as (me, _):
                    self.enter(me)
                    for extra, response in ((0, 200), (1, 502)):
                        srv.size = kib * 1024 + extra
                        image = ticket(me)
                        self.assertEqual(put(image), response)
                        if response == 200:
                            self.assertEqual(me.call("GET", "/img/" + image["key"])[2]["Location"], srv.result)

    def test_operations_timing(self):
        self.values.update(
            GZIP_MIN_BYTES=1,
            AGENT_ACTIVITY_SECONDS=1,
            SHARE_GRACE_SECONDS=5,
            MAINTENANCE_SECONDS=1,
            UPLOAD_TIMEOUT_SECONDS=1,
            DB_TIMEOUT_SECONDS=7,
        )
        with running(self.root, self.values) as (me, env):
            self.enter(me)
            response = me.call("GET", "/api/me", headers={"Accept-Encoding": "gzip"})
            self.assertEqual(response[2]["Content-Encoding"], "gzip")
            share = me.call("POST", "/api/shares", {"doc_ids": []})[1]
            cred = me.call("POST", "/api/agent/connect", {"code": share["code"]})[1]
            other = me.call("POST", "/api/shares", {"doc_ids": []})[1]
            with contextlib.closing(sqlite3.connect(self.data / "notebook.db", isolation_level=None)) as db:
                old = time.time() - 3
                db.execute("UPDATE connections SET last_used_at=?", (old,))
                db.execute("UPDATE shares SET expires_at=? WHERE id=?", (time.time() - 15, other["id"]))
                self.assertEqual(Client(me.base, cred["token"]).call("GET", "/api/agent/me")[0], 200)
                self.assertGreater(db.execute("SELECT last_used_at FROM connections").fetchone()[0], old)
                token = ticket(me)
                with contextlib.closing(
                    http.client.HTTPConnection("127.0.0.1", self.values["PORT"], timeout=4)
                ) as req:
                    req.putrequest("PUT", token["upload_path"])
                    req.putheader("Content-Length", str(len(PNG)))
                    req.putheader("Content-Type", "image/png")
                    req.putheader("X-Upload-Token", token["token"])
                    req.endheaders()
                    t = time.monotonic()
                    res = req.getresponse()
                    self.assertEqual(res.status, 408)
                    self.assertGreaterEqual(time.monotonic() - t, 0.8)
                    res.read()
                for _ in range(25):
                    if not db.execute("SELECT id FROM shares WHERE id=?", (other["id"],)).fetchone():
                        break
                    time.sleep(0.1)
                else:
                    self.fail("expired share survived configured cleanup grace")
            probe = "from app.db import Store; db=Store(':memory:'); print(db.conn.execute('PRAGMA busy_timeout').fetchone()[0])"
            self.assertEqual(
                subprocess.check_output([sys.executable, "-B", "-c", probe], env=env, cwd=ROOT).strip(), b"7000"
            )

    def test_backup_attempts_and_delay(self):
        times = []

        def flaky(handler):
            times.append(time.monotonic())
            if len(times) < 2:
                return handler.answer(status=503)
            return handler.answer(PNG)

        with bucket() as srv, patch.object(Bucket, "do_GET", flaky):
            path = self.root / "cloud.json"
            path.write_text(
                json.dumps(
                    {
                        "bucket": "photos",
                        "secret_key": "demo",
                        "access_key": "sample",
                        "download_base": srv.base + "/legacy",
                    }
                )
            )
            self.values.update(QINIU_FILE=path, BACKUP_ATTEMPTS=2, BACKUP_RETRY_SECONDS=1)
            with running(self.root, self.values) as (me, env):
                self.enter(me)
                image = ticket(me)
            args = [sys.executable, "-I", "-B", "server.py", "backup-stream"]
            data = subprocess.check_output(args, env=env, cwd=ROOT)
            self.assertEqual(len(times), 2)
            self.assertGreaterEqual(times[1] - times[0], 0.9)
            with tarfile.open(fileobj=io.BytesIO(data)) as archive:
                self.assertEqual(archive.extractfile("images/" + image["key"]).read(), PNG)
            times.clear()
            env["NOTEBOOK_BACKUP_ATTEMPTS"] = "1"
            r = subprocess.run(args, env=env, cwd=ROOT, capture_output=True)
            self.assertNotEqual(r.returncode, 0)
            self.assertEqual(len(times), 1)

    def test_object_and_delete_timeout(self):
        def slow(handler):
            time.sleep(1.8)
            with contextlib.suppress(OSError):
                handler.answer(PNG)

        with bucket() as srv, patch.object(Bucket, "do_GET", slow), patch.object(Bucket, "do_DELETE", slow):
            self.values.update(OBJECT_TIMEOUT_SECONDS=1, DELETE_TIMEOUT_SECONDS=1)
            with running(self.root, self.values) as (me, env):
                probe = """from app.external import HttpStorage
import sys, time
url=sys.argv[1]
h=HttpStorage(dict(upload_url=url,download_base=url,delete_base=url))
for op in (h.read,h.delete):
    t=time.monotonic()
    try:op('file.png','')
    except TimeoutError:assert .8 <= time.monotonic()-t < 1.8
    else:raise AssertionError('timeout not applied')
"""
                subprocess.run(
                    [sys.executable, "-B", "-c", probe, srv.base], env=env, cwd=ROOT, timeout=10, check=True
                )

    def test_ipv6_if_available(self):
        try:
            with socket.socket(socket.AF_INET6) as probe:
                probe.bind(("::1", 0))
                self.values.update(HOST="::1", PORT=probe.getsockname()[1])
        except OSError:
            self.skipTest("IPv6 loopback unavailable")
        self.values.pop("PUBLIC_URL")
        with running(self.root, self.values) as (me, env):
            health = subprocess.check_output(
                [sys.executable, "-I", "-B", "server.py", "check-config"], cwd=ROOT, env=env
            )
            self.assertEqual(health.decode().strip(), me.base + "/healthz")
            with build_opener(ProxyHandler({})).open(me.base + "/agent.md") as res:
                self.assertIn(me.base.encode(), res.read())

    def test_registry_matches_deployment_example(self):
        import re
        from app.settings import PROFILE_KEYS

        keys = set()
        for file in (Path(ROOT) / "app").glob("*.py"):
            keys.update(re.findall(r"NOTEBOOK_[A-Z0-9_]+", file.read_text(encoding="utf8")))
        keys.discard("NOTEBOOK_CONFIG_FILE")
        for purpose in ("LOGIN", "CONNECT"):
            keys.update(
                "NOTEBOOK_" + purpose + "_" + suffix for suffix in ("PER_IP", "TOTAL", "WINDOW_SECONDS")
            )
        self.assertEqual(keys, PROFILE_KEYS)
        example = (Path(ROOT) / "deploy/notebook.env.example").read_text(encoding="utf8")
        documented = set(re.findall(r"(NOTEBOOK_[A-Z0-9_]+)=", example))
        self.assertEqual(documented, PROFILE_KEYS - {"NOTEBOOK_QINIU_JSON"})

    def test_invalid_environment_stops_preflight(self):
        for key, value in {
            "REQUEST_MIB": "0",
            "SESSION_RENEW_SECONDS": "-2",
            "IMAGE_GC": "typo",
            "COOKIE_SECURE": "typo",
            "HOST": "bad/host",
            "PORT": "65536",
        }.items():
            env = dict(os.environ, NOTEBOOK_AUTH_FILE=str(self.auth), NOTEBOOK_DATA_DIR=str(self.data))
            env["NOTEBOOK_" + key] = value
            proc = subprocess.run(
                [sys.executable, "-I", "-B", "server.py", "check-config"],
                cwd=ROOT,
                env=env,
                capture_output=True,
            )
            self.assertNotEqual(proc.returncode, 0, key)
        self.assertFalse(self.data.exists())

    def test_identity_storage_and_public_metadata(self):
        images = self.root / "other-images"
        self.values.update(
            TITLE="演练站点",
            OWNER_NAME="OwnerTest",
            MAIL_FOLDER="Incoming",
            IMAGE_STORAGE="local",
            IMAGE_DIR=images,
            STORAGE_LABELS={"local": "主目录"},
            IMAGE_SOURCES="https://external.example.org",
            IMAGE_BASE_URL="https://proxy.example.org",
            SOURCE_LABELS={"voice": "听写"},
            TIMEZONE="America/Chicago",
            ALLDAY_TIME="12:10",
            QUICK_DAYS=[0, 2, 8],
            WORKDAYS=["TU", "SA"],
            DAY_ALERTS=[2, 4],
            TIMED_ALERTS=[7, 29],
            DELIVERY_DAYS=[9, 19],
            RULES={"trash_days": 5},
            CDN_ROUTES={
                "local": {
                    "selected": 0,
                    "routes": [{"label": "edge", "base": "https://media.example.org", "mode": "proxy"}],
                }
            },
        )
        with running(self.root, self.values) as (me, env):
            self.assertNotIn("Secure", self.enter(me))
            self.assertTrue((self.data / "notebook.db").exists())
            info = me.call("GET", "/api/me")[1]
            self.assertEqual(info["source_labels"]["voice"], "听写")
            self.assertEqual(info["title"], "演练站点")
            for key in ("timed_alerts", "day_alerts", "delivery_days", "quick_days", "workdays"):
                self.assertEqual(info[key], self.values[key.upper()])
            self.assertEqual(me.call("GET", "/api/trash")[1]["keep_days"], 5)
            csp = me.call("GET", "/")[2]["Content-Security-Policy"]
            self.assertTrue(
                all(x in csp for x in ("media.example.org", "external.example.org", "proxy.example.org"))
            )
            settings = me.call("GET", "/api/settings")[1]
            self.assertEqual(settings["profiles"][0]["display_name"], "主目录")
            up = ticket(me)
            self.assertTrue(up["upload_url"].startswith(self.values["PUBLIC_URL"]))
            self.assertEqual(put(dict(up, upload_url=me.base + up["upload_path"])), 200)
            self.assertEqual((images / up["key"]).read_bytes(), PNG)
            url = "/img/" + up["key"]
            self.assertTrue(me.call("GET", url)[2]["Location"].startswith("https://media.example.org/"))
            self.assertEqual(
                update(me, settings, {"delivery": {"local": {"selected": None, "routes": []}}}, PASS)[0], 200
            )
            self.assertTrue(me.call("GET", url)[2]["Location"].startswith("https://proxy.example.org/"))
            t = me.call("POST", "/api/todos", {"title": "check", "due_date": "2030-01-01"})[1]
            self.assertEqual(t["remind_at"], "2030-01-01T12:10:00-06:00")
            self.assertEqual(t["editor_name"], "OwnerTest")
            s = me.call("POST", "/api/shares", {"doc_ids": ["pad"]})[1]
            c = me.call("POST", "/api/agent/connect", {"code": s["code"]})[1]
            self.assertEqual(c["guide"], self.values["PUBLIC_URL"] + "/api/agent/guide")
            a = Client(me.base, c["token"])
            n = a.call("POST", "/api/agent/notebook", {"content": "note"})[1]
            msg = a.call("POST", "/api/agent/notebook/" + n["id"] + "/send", {"to": ["me"]})[1]
            self.assertEqual(
                me.call("POST", "/api/inbox/" + msg["id"] + "/reply", {"content": "thanks"})[0], 200
            )
            self.assertIn("Incoming", [x["name"] for x in me.call("GET", "/api/tree")[1]["folders"]])

    def test_maintenance_renewal_and_body_size(self):
        self.values.update(MAINTENANCE_SECONDS=1, SESSION_RENEW_SECONDS=2, REQUEST_MIB=1)
        with running(self.root, self.values) as (me, env):
            self.enter(me)
            self.assertNotIn("Set-Cookie", me.call("GET", "/api/me")[2])
            with contextlib.closing(sqlite3.connect(self.data / "notebook.db", isolation_level=None)) as db:
                db.execute("UPDATE sessions SET last_seen=last_seen-4")
                self.assertIn("Set-Cookie", me.call("GET", "/api/me")[2])
                self.assertEqual(me.call("POST", "/api/notes", {"content": "n" * (1024 * 1024)})[0], 413)
                note = me.call("POST", "/api/notes", {"content": "kept"})[1]
                db.execute("UPDATE docs SET deleted_at=1 WHERE id=?", (note["id"],))
                for _ in range(50):
                    if not db.execute("SELECT 1 FROM docs WHERE id=?", (note["id"],)).fetchone():
                        break
                    time.sleep(0.1)
                else:
                    self.fail("maintenance did not run on schedule")
        self.values["COOKIE_SECURE"] = 1
        with running(self.root, self.values) as (me, _):
            c = self.enter(me)
            self.assertIn("Secure", c)
            self.assertIn("__Host-", c)

    def test_trusted_proxy_and_limits(self):
        self.values.update(
            TRUSTED_PROXIES="127.0.0.1/32",
            CLIENT_IP_HEADER="X-Test-IP,X-Other-IP",
            LOGIN_PER_IP=1,
            LOGIN_TOTAL=2,
            LOGIN_WINDOW_SECONDS=2,
            CONNECT_PER_IP=1,
            CONNECT_TOTAL=2,
            CONNECT_WINDOW_SECONDS=2,
        )
        with running(self.root, self.values) as (me, _):

            def bad(path, i):
                return me.call(
                    "POST",
                    "/api/" + path,
                    {},
                    headers={"X-Test-IP": "192.0.2." + str(i), "X-Other-IP": "192.0.2.99"},
                )[0]

            for op, initial in [("login", 401), ("agent/connect", 400)]:
                self.assertEqual([bad(op, i) for i in (1, 1, 2, 3)], [initial, 429, initial, 429])
            time.sleep(2.1)
            self.assertEqual(bad("login", 1), 401)
            self.assertEqual(bad("agent/connect", 1), 400)

    def test_qiniu_defaults_and_precedence(self):
        path = self.root / "bucket.json"
        cfg = dict(bucket="fixture", access_key="test-key", secret_key="test-only")
        path.write_text(json.dumps(cfg))
        self.values.update(
            QINIU_FILE=path,
            QINIU_REGION="test-region",
            QINIU_UPLOAD_URL="https://upload.example.org",
            QINIU_UPLOAD_HOSTS="upload.example.org",
            S3_REGION="somewhere-1",
            RULES={"upload_minutes": 7, "download_minutes": 21, "image_mib": 4},
        )
        with running(self.root, self.values) as (me, _):
            self.enter(me)
            s = me.call("GET", "/api/settings")[1]
            self.assertEqual(next(p for p in s["protocols"] if p["id"] == "s3")["region"], "somewhere-1")
            up = ticket(me)
            self.assertEqual(up["upload_url"], "https://upload.example.org")
            policy = json.loads(base64.urlsafe_b64decode(up["token"].split(":")[-1]))
            self.assertEqual(policy["fsizeLimit"], 4 * 1024 * 1024)
            self.assertAlmostEqual(policy["deadline"] - time.time(), 420, delta=3)
            signed = urlsplit(me.call("GET", "/img/" + up["key"])[2]["Location"])
            self.assertEqual(signed.hostname, "fixture.s3.test-region.qiniucs.com")
            self.assertEqual(parse_qs(signed.query)["X-Amz-Expires"], ["1260"])
            new = dict(
                cfg, display_name="移植", type="qiniu", region="z", upload_url="https://other.example.org"
            )
            self.assertEqual(update(me, s, {"new_profile": new}, PASS)[0], 400)
            new["upload_url"] = "https://upload.example.org"
            self.assertEqual(update(me, s, {"new_profile": new}, PASS)[0], 200)
        other = Path(self.root / "another")
        self.values["DATA_DIR"] = other
        with running(self.root, self.values, NOTEBOOK_QINIU_JSON=json.dumps(dict(cfg, bucket="alternate"))) as (
            me,
            _,
        ):
            self.enter(me)
            self.assertIn("alternate.s3.", me.call("GET", "/img/" + ticket(me)["key"])[2]["Location"])

    def test_legacy_storage_on_migration(self):
        self.data.mkdir()
        key = "n/2027/01/" + "5" * 32 + ".png"
        with contextlib.closing(sqlite3.connect(self.data / "notebook.db", isolation_level=None)) as db:
            db.execute(
                "CREATE TABLE images(key TEXT PRIMARY KEY, created_at REAL, mime TEXT, size INTEGER, uploader TEXT)"
            )
            db.execute("INSERT INTO images(key,created_at) VALUES (?,?)", (key, time.time()))
        cfg = self.root / "origins.json"
        cfg.write_text(
            json.dumps(
                {
                    "archive": dict(
                        type="http",
                        method="PUT",
                        upload_url="https://upload.example.org",
                        download_base="https://reader.example.org",
                        public=True,
                        display_name="Old Storage",
                    )
                }
            )
        )
        self.values.update(LEGACY_IMAGE_STORAGE="archive", STORAGE_FILE=cfg, IMAGE_STORAGE="local", IMAGE_GC=0)
        with running(self.root, self.values) as (me, _):
            self.enter(me)
            self.assertEqual(me.call("GET", "/img/" + key)[2]["Location"], "https://reader.example.org/" + key)
            self.assertEqual(ticket(me)["method"], "PUT")
            self.assertFalse(me.call("GET", "/api/settings")[1]["values"]["image_gc"])


if __name__ == "__main__":
    unittest.main()
