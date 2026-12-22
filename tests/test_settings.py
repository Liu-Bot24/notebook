"""Owner settings use disposable credentials, data and loopback servers."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_storage import Client, PASS, ROOT, server, put, ticket
from app import config, preferences
from app.util import ApiError


def update(me, settings, changes, password=None):
    return me.call("PUT", "/api/settings", {"version": settings["version"], "changes": changes, "password": password})


class Preferences(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="nb-settings-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_owner_permissions_and_invalid_updates(self):
        with server(self.root) as (me, _):
            anon = Client(me.base)
            share = me.call("POST", "/api/shares", {"doc_ids": ["pad", "todos"]})[1]
            agent = Client(me.base, anon.call("POST", "/api/agent/connect", {"code": share["code"]})[1]["token"])
            for client in (anon, agent):
                self.assertEqual(client.call("GET", "/api/settings")[0], 401)
                self.assertEqual(client.call("PUT", "/api/settings", {})[0], 401)
            current = me.call("GET", "/api/settings")[1]
            self.assertEqual(current["values"]["storage"], "local")
            self.assertEqual(me.call("PUT", "/api/settings", {}, {"X-Notebook": ""})[0], 403)
            for fields in ({"storage": "unknown"}, {"timezone": "Invalid/Time"}, {"allday_time": "25:00"},
                           {"image_sources": ["http://insecure.example.org"]}, {"image_gc": "no"},
                           {"source_labels": {"Bad  key": "a"}}, {"source_labels":{" ":"a"}},
                           {"source_labels":{"invalid\nkey":"a"}}, {"auth_file": "/tmp/test"},
                           {"public_url": "https://host/path"}, {"public_url": "https://me@host"},
                           {"domains": {"local": "https://images.example.org"}}):
                self.assertEqual(update(me, current, fields, PASS)[0], 400, fields)
            self.assertEqual(update(me, current, {"public_url": "https://test.example.org"}, "wrong")[0], 403)
            self.assertEqual(me.call("GET", "/api/settings")[1], current)
            self.assertFalse((self.root / "web-settings.json").exists())

    def test_live_settings_and_restart(self):
        with server(self.root) as (me, env):
            original = me.call("GET", "/api/settings")[1]
            url = "https://notes.example.org"
            data = {"timezone":"America/New_York", "allday_time":"07:25", "source_labels":{"voice":"语音"},
                    "image_sources":["https://external.example.org"], "image_gc":False, "public_url":url}
            status, changed, _ = update(me, original, data, PASS)
            self.assertEqual(status, 200)
            self.assertEqual(update(me, original, {"allday_time":"06:00"})[0], 409)
            self.assertEqual(me.call("GET", "/api/me")[1]["source_labels"], data["source_labels"])
            self.assertIn(url, me.call("POST", "/api/shares", {"doc_ids":[]})[1]["text"])
            self.assertIn("07:25", me.call("GET", "/agent.md")[1].decode())
            self.assertIn("https://external.example.org", me.call("GET", "/")[2]["Content-Security-Policy"])
            todo = me.call("POST", "/api/todos", {"title": "sample", "due_date": "2027-06-01"})[1]
            self.assertEqual(todo["remind_at"], "2027-06-01T07:25:00-04:00")
            calendar = me.call("POST", "/api/todos/calendar", {})[1]["url"]
            self.assertTrue(calendar.startswith(url))
            path = calendar[len(url):]
            self.assertIn(b"TZID:America/New_York", me.call("GET", path)[1])
            self.assertEqual(update(me, changed, {"timezone":"UTC"})[0], 200)
            self.assertIn(b"TZID:UTC", me.call("GET", path)[1])
        with server(self.root) as (me, _):
            current = me.call("GET", "/api/settings")[1]
            self.assertEqual(current["values"]["timezone"], "UTC")
            self.assertEqual(me.call("GET", "/api/todos")[1]["items"][0]["remind_at"], "2027-06-01T07:25:00+00:00")
            self.assertEqual(update(me, current, {"timezone":None})[1]["values"]["timezone"], "Asia/Shanghai")

    def test_return_to_deployment_defaults(self):
        with server(self.root, NOTEBOOK_SOURCE_LABELS='{"voice":"Voice"}') as (me, _):
            initial = me.call("GET", "/api/settings")[1]
            labels = initial["values"]["source_labels"]
            changed = update(me, initial, {"source_labels":dict(labels, demo="Temporary")})[1]
            self.assertIn("demo", changed["values"]["source_labels"])
            restored = update(me, changed, {"source_labels":labels})[1]
            self.assertEqual(initial["values"], restored["values"])
            self.assertEqual(json.loads((self.root / "web-settings.json").read_text())["fields"], {})

    def test_profiles_preserve_credentials_and_history(self):
        q = {"bucket":"private-fixture","access_key":"test-access-only","secret_key":"test-secret-only"}
        cfg = self.root / "qiniu.json"
        cfg.write_text(json.dumps(q))
        with server(self.root) as (me, env):
            current = me.call("GET", "/api/settings")[1]
            self.assertEqual(current["values"]["storage"], "qiniu")
            self.assertNotIn(q["access_key"], json.dumps(current))
            self.assertNotIn(q["secret_key"], json.dumps(current))
            key = ticket(me)["key"]
            status, local, _ = update(me, current, {"storage":"local"})
            self.assertEqual(status, 200)
            pending = ticket(me)
            up = ticket(me)
            self.assertEqual(put(up), 200)
            domain = "https://img.example.org"
            new = dict(q, name="second", type="qiniu", bucket="second-bucket", region="cn-east-1",
                       upload_url="https://upload-z0.qiniup.com")
            self.assertEqual(update(me, local, {"new_profile":new})[0], 403)
            status, other, _ = update(me, local, {"new_profile":new,"domains":{"qiniu": domain}}, PASS)
            self.assertEqual(status, 200)
            self.assertEqual(put(pending), 403)
            self.assertEqual(other["values"]["storage"], "second")
            self.assertNotIn(q["secret_key"], json.dumps(other))
            self.assertTrue(me.call("GET", "/img/"+key)[2]["Location"].startswith(domain+"/"))
            self.assertEqual(me.call("GET", "/img/"+up["key"])[0], 200)
            self.assertEqual(ticket(me)["method"], "POST")
            self.assertEqual(update(me, other, {"storage":"disabled"})[0], 200)
            self.assertEqual(me.call("POST", "/api/images/upload-token", {"mime":"image/png"})[0], 503)
            self.assertEqual(json.loads(cfg.read_text()), q)
        with server(self.root) as (me, env):
            self.assertFalse(me.call("GET", "/api/me")[1]["images"])
            self.assertEqual(len(me.call("GET", "/api/settings")[1]["profiles"]),3)
            subprocess.check_output([sys.executable, "-B", "server.py", "check-config"], cwd=ROOT, env=env)
        if os.name != "nt":
            self.assertEqual((self.root / "web-settings.json").stat().st_mode & 0o777, 0o600)

    def test_atomic_failure(self):
        with patch.object(preferences, "FILE", self.root / "web-settings.json"), patch.object(config, "_current", config.DEFAULT_SITE):
            preferences.initialize()
            first = preferences.update(preferences.public()["version"], {"allday_time":"08:00"})
            before = preferences.FILE.read_bytes()
            with patch("os.replace", side_effect=OSError("disk")):
                with self.assertRaises(ApiError):
                    preferences.update(first["version"], {"allday_time":"08:15"})
            self.assertEqual(preferences.public(),first)
            self.assertEqual(preferences.FILE.read_bytes(),before)
            with config.snapshot():
                preferences.update(first["version"], {"allday_time":"08:30"})
                self.assertEqual(config.site().allday_time,"08:00")
            self.assertEqual(config.site().allday_time,"08:30")


if __name__ == "__main__":
    unittest.main()
