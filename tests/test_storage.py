"""Exercise real requests, a pre-profile database and loopback object stores."""
import base64
import contextlib
import importlib.util
import io
import json
import os
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from test_api import ROOT, Client, PASS, free_port, start_server, util
from app import config, db, maintenance
from app.external import HttpStorage, S3Storage
from app.storage import LocalStorage, Storage

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")
KEY = "n/2025/11/" + "e" * 32 + ".png"


@contextlib.contextmanager
def server(directory, **opts):
    port = free_port()
    base = "http://127.0.0.1:%d" % port
    env = dict(os.environ, NOTEBOOK_DATA_DIR=str(directory), NOTEBOOK_PORT=str(port), **opts)
    auth = directory / "auth.json"
    if not auth.exists():
        auth.write_text(json.dumps({"username": "tester", "password_hash": util.hash_password(PASS, 1000)}))
    with (directory / "log").open("wb") as output:
        proc = start_server(env, output)
        try:
            for _ in range(100):
                if proc.poll() is not None:
                    raise RuntimeError((directory / "log").read_text(errors="replace")[-600:])
                try:
                    with urllib.request.urlopen(base + "/healthz", timeout=1):
                        break
                except OSError:
                    time.sleep(0.05)
            me = Client(base)
            assert me.call("POST", "/api/login", {"username": "tester", "password": PASS})[0] == 200
            yield me, env
        finally:
            proc.stdin.close()
            proc.wait(timeout=10)


def put(ticket, data=PNG):
    req = urllib.request.Request(ticket["upload_url"], data=data, method="PUT",
                                 headers={"X-Upload-Token": ticket["token"], "Content-Type": "image/png"})
    try:
        with urllib.request.urlopen(req, timeout=5) as res:
            return res.status
    except urllib.error.HTTPError as e:
        return e.code


def ticket(client, agent=False):
    status, up, _ = client.call("POST", "/api/" + ("agent/" if agent else "") + "images/upload-token",
                                {"mime": "image/png", "size": len(PNG)})
    assert status == 200, up
    return up


class Bucket(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def answer(self, data=b"", status=200):
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = urlsplit(self.path).path
        if path.startswith("/legacy/"):
            return self.answer(PNG)
        if path not in self.server.files:
            return self.answer(status=404)
        self.answer(self.server.files[path])

    def do_PUT(self):
        self.server.files[self.path] = self.rfile.read(int(self.headers["Content-Length"]))
        self.answer()

    def do_POST(self):
        data = self.rfile.read(int(self.headers["Content-Length"]))
        if self.headers.get("Authorization") != "Bearer test" or b'name="picture"' not in data or PNG not in data:
            return self.answer(status=400)
        self.server.files["/media/file.png"] = PNG
        self.answer(json.dumps({"data": {"src": self.server.result}}).encode())

    def do_DELETE(self):
        self.server.files.pop(self.path, None)
        self.answer(status=204)


@contextlib.contextmanager
def bucket():
    with ThreadingHTTPServer(("127.0.0.1", 0), Bucket) as srv:
        srv.files = {}
        srv.base = "http://127.0.0.1:%d" % srv.server_port
        srv.result = srv.base + "/media/file.png"
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        try:
            yield srv
        finally:
            srv.shutdown()
            thread.join()


class ImageFlows(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="nb images #")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_default_human_and_agent(self):
        with server(self.root) as (me, env):
            up = ticket(me)
            self.assertEqual(up["method"], "PUT")
            self.assertEqual(put(dict(up, token="invalid")), 403)
            self.assertEqual(put(up, b"<" * len(PNG)), 400)
            self.assertEqual(put(up, b"truncated"), 400)
            self.assertEqual(put(up), 200)
            self.assertEqual(put(up), 409)
            self.assertEqual((self.root / "images" / up["key"]).read_bytes(), PNG)
            path = "/img/" + up["key"]
            self.assertEqual(me.call("GET", path)[1], PNG)
            self.assertEqual(Client(me.base).call("GET", path)[0], 401)
            _, sh, _ = me.call("POST", "/api/shares", {"doc_ids": []})
            _, c, _ = Client(me.base).call("POST", "/api/agent/connect", {"code": sh["code"], "agent_name": "writer"})
            agent = Client(me.base, c["token"])
            second = ticket(agent, True)
            self.assertEqual(put(second), 200)
            _, note, _ = agent.call("POST", "/api/agent/notebook", {"content": second["markdown"]})
            status, doc, _ = agent.call("GET", "/api/agent/notes/" + note["id"])
            self.assertEqual(status, 200)
            url = doc["images"][second["key"]]
            with urllib.request.urlopen(url) as f:
                self.assertEqual(f.read(), PNG)
            with self.assertRaises(urllib.error.HTTPError) as bad:
                urllib.request.urlopen(url.replace(second["key"], up["key"]))
            self.assertEqual(bad.exception.code, 403)
            self.assertEqual(me.call("POST", "/api/images/upload-token", {"mime": "image/png", "size": 20971521})[0], 413)
        with server(self.root, NOTEBOOK_IMAGE_STORAGE="disabled") as (me, env):
            self.assertFalse(me.call("GET", "/api/me")[1]["images"])
            self.assertEqual(me.call("POST", "/api/images/upload-token", {})[0], 503)
            self.assertEqual(me.call("GET", path)[1], PNG)

    def test_cdn(self):
        origin = "https://cdn.example.org"
        with server(self.root, NOTEBOOK_IMAGE_BASE_URL=origin) as (me, _):
            up = ticket(me)
            self.assertEqual(put(up), 200)
            status, _, headers = me.call("GET", "/img/" + up["key"])
            self.assertEqual(status, 302)
            signed = headers["Location"]
            self.assertTrue(signed.startswith(origin + "/api/images/file/"))
            anonymous = Client(me.base)
            self.assertEqual(anonymous.call("GET", signed[len(origin):])[1], PNG)
            self.assertEqual(anonymous.call("GET", urlsplit(signed).path)[0], 403)

    def test_legacy_switch_and_backup(self):
        with bucket() as srv:
            conn = sqlite3.connect(self.root / "notebook.db")
            conn.execute("CREATE TABLE images(key TEXT PRIMARY KEY,created_at REAL,mime TEXT,size INTEGER,uploader TEXT)")
            conn.execute("INSERT INTO images(key,created_at) VALUES (?,?)", (KEY, time.time()))
            conn.commit()
            conn.close()
            env = dict(os.environ, NOTEBOOK_DATA_DIR=str(self.root), NOTEBOOK_IMAGE_STORAGE="local")
            missing = subprocess.run([sys.executable, "-B", "server.py", "check-config"], env=env,
                                     cwd=ROOT, capture_output=True)
            self.assertNotEqual(missing.returncode, 0)
            self.assertIn(b"qiniu", missing.stderr)
            cfg = {"access_key": "fake", "secret_key": "unused", "bucket": "example", "download_base": srv.base + "/legacy"}
            (self.root / "qiniu.json").write_text(json.dumps(cfg))
            with server(self.root) as (me, _):
                self.assertEqual(ticket(me)["method"], "POST")
            with server(self.root, NOTEBOOK_IMAGE_STORAGE="local") as (me, env):
                self.assertTrue(me.call("GET", "/img/" + KEY)[2]["Location"].startswith(srv.base + "/legacy/"))
                up = ticket(me)
                self.assertEqual(put(up), 200)
            data = subprocess.check_output([sys.executable, "-B", "server.py", "backup-stream"], cwd=ROOT, env=env)
            with tarfile.open(fileobj=io.BytesIO(data)) as tar:
                self.assertEqual(tar.extractfile("images/" + KEY).read(), PNG)
                self.assertEqual(tar.extractfile("images/" + up["key"]).read(), PNG)
                manifest = json.load(tar.extractfile("manifest.json"))
                self.assertEqual({x["storage"] for x in manifest["images"]}, {"local", "qiniu"})
            with server(self.root, NOTEBOOK_IMAGE_STORAGE="qiniu") as (me, _):
                self.assertEqual(me.call("GET", "/img/" + up["key"])[1], PNG)

    def test_local_cleanup(self):
        with patch.dict(os.environ, NOTEBOOK_IMAGE_DIR=str(self.root / "store")), patch.object(config, "_current", config.Site(storage=Storage())):
            backend = config.site().storage.writer
            conn = db.Store(str(self.root / "notebook.db"))
            self.addCleanup(conn.conn.close)
            backend.write(KEY, PNG, "image/png")
            conn.conn.execute("INSERT INTO images(key,created_at,storage) VALUES (?,0,'local')", (KEY,))
            conn.conn.execute("UPDATE docs SET content=?", ("![](nbimg:%s)" % KEY,))
            maintenance.collect_images(conn)
            self.assertEqual(backend.read(KEY, ""), PNG)
            conn.conn.execute("UPDATE docs SET content=''")
            maintenance.collect_images(conn)
            self.assertIsNone(backend.read(KEY, ""))
            with self.assertRaises(ValueError):
                LocalStorage(self.root).read("../auth.json", "")

    def test_http_stores(self):
        with bucket() as srv:
            base = srv.base + "/media"
            cfg = {"type": "http", "upload_url": base, "download_base": base, "delete_base": base}
            backend = HttpStorage(cfg)
            backend.write(KEY, PNG, "image/png")
            self.assertEqual(backend.read(KEY, ""), PNG)
            self.assertTrue(backend.delete(KEY, ""))
            self.assertIsNone(backend.read(KEY, ""))
            cfg.update(method="POST", file_field="picture", headers={"Authorization": "Bearer test"}, url_field="data.src")
            path = self.root / "storage.json"
            path.write_text(json.dumps({"photos": cfg}))
            with server(self.root, NOTEBOOK_IMAGE_STORAGE="photos", NOTEBOOK_STORAGE_FILE=str(path)) as (me, env):
                up = ticket(me)
                self.assertEqual(put(up), 200)
                self.assertEqual(me.call("GET", "/img/" + up["key"])[1], PNG)
                srv.result = "http://unexpected.invalid/file.png"
                self.assertEqual(put(ticket(me)), 502)
                srv.result = base + "/../bad"
                self.assertEqual(put(ticket(me)), 502)
            backend = HttpStorage(dict(cfg, public=True))
            self.assertEqual(backend.download_url(KEY, "file.png"), base + "/file.png")

    @unittest.skipUnless(importlib.util.find_spec("boto3"), "optional boto3")
    def test_s3(self):
        with bucket() as srv:
            cfg = dict(endpoint=srv.base, access_key="test", secret_key="test", region="us-east-1",
                       bucket="example", prefix="tenant", addressing_style="path")
            backend = S3Storage(cfg)
            backend.write(KEY, PNG, "image/png")
            self.assertEqual(backend.read(KEY, ""), PNG)
            url = backend.download_url(KEY, "")
            self.assertIn("X-Amz-Signature", url)
            self.assertTrue(url.startswith(srv.base + "/example/tenant/" + KEY))
            self.assertTrue(backend.delete(KEY, ""))
            self.assertIsNone(backend.read(KEY, ""))
            public = S3Storage(dict(cfg, public_base="https://cdn.example.org"))
            self.assertEqual(public.download_url(KEY, ""), "https://cdn.example.org/tenant/" + KEY)


if __name__ == "__main__":
    unittest.main()
