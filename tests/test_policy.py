"""Behavior checks for site-level limits, defaults and read compatibility."""
import io
import json
import os
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from dataclasses import replace

from test_settings import update
from app import config, db, maintenance, policy
from app.storage import Storage
from test_storage import Client, PASS, PNG, ROOT, put, server


class SitePolicy(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="policy-test-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_browser_rules_are_published(self):
        import re
        from app.human_api import EDITOR_RULES
        js = (Path(ROOT) / "static" / "app.js").read_text(encoding="utf8")
        self.assertEqual(set(re.findall(r"App\.rules\.(\w+)", js)), set(EDITOR_RULES))

    def test_every_control_and_invalid_ranges(self):
        for k, (default, lo, hi, *_) in policy.RULES.items():
            self.assertEqual(getattr(policy.DEFAULTS,k),default)
            for value in (lo, hi):
                self.assertEqual(getattr(policy.apply(policy.DEFAULTS,{k:value}),k),value)
            for bad in (False, None, lo-1, hi+1, "10"):
                with self.assertRaises(ValueError):
                    policy.apply(policy.DEFAULTS, {k:bad})

    def test_real_policy_and_title(self):
        with server(self.root, NOTEBOOK_RULES='{"backup_keep":11}') as (me, env):
            s = me.call("GET", "/api/settings")[1]
            self.assertEqual(s["values"]["rules"]["backup_keep"],11)
            title="工作 & 生活 <记事本>"
            rules={"session_days":3,"share_minutes":12,"versions":4,"trash_days":15,
                   "todo_chars":6,"title_chars":7,"batch_items":2,"due_days":8,"calendar_refresh":18}
            changes={"title":title,"rules":rules}
            self.assertEqual(update(me,s,changes)[0],403)
            self.assertEqual(update(me,s,{"rules":{"versions":0}},PASS)[0],400)
            status, saved, _=update(me,s,changes,PASS)
            self.assertEqual(status,200)
            self.assertEqual(saved["values"]["rules"]["backup_keep"],11)
            self.assertIn("工作 &amp; 生活 &lt;记事本&gt;",me.call("GET","/")[1].decode())
            self.assertEqual(json.loads(me.call("GET","/static/manifest.webmanifest")[1])["name"],title)
            status, _, headers=Client(me.base).call("POST","/api/login",{"username":"tester","password":PASS})
            self.assertIn("Max-Age=259200",headers["Set-Cookie"])
            share=me.call("POST","/api/shares",{"doc_ids":["pad","todos"]})[1]
            self.assertAlmostEqual(share["expires_at"]-time.time(),720,delta=4)
            self.assertIn(title,share["text"])
            self.assertIn("15 天",share["text"])
            self.assertIn("4 个",share["text"])
            guide=me.call("GET","/agent.md")[1].decode()
            for part in (title,"12 分钟","15 天","4 个","8 天","最多 2 个"):
                self.assertIn(part,guide)
            self.assertEqual(me.call("GET","/api/trash")[1]["keep_days"],15)
            self.assertEqual(me.call("POST","/api/notes",{"title":"12345678"})[0],400)
            self.assertEqual(me.call("POST","/api/notes",{"title":"1234567"})[0],200)
            self.assertEqual(me.call("POST","/api/todos",{"title":"1234567"})[0],400)
            self.assertEqual(me.call("POST","/api/todos",{"items":["a","b","c"]})[0],400)
            self.assertEqual(me.call("POST","/api/todos",{"items":["a","b"]})[0],200)
            path=me.call("POST","/api/todos/calendar",{})[1]["url"][len(me.base):]
            self.assertIn(b"PT18M",me.call("GET",path)[1])
        with server(self.root,NOTEBOOK_RULES='{"backup_keep":12}') as (me,_):
            values=me.call("GET","/api/settings")[1]["values"]
            self.assertEqual(values["rules"]["backup_keep"],12)
            self.assertEqual(values["rules"]["trash_days"],15)
            self.assertEqual(values["title"],title)

    def test_old_image_larger_than_new_limit(self):
        data=PNG+b"x"*(1024*1024)
        with server(self.root) as (me,env):
            body={"mime":"image/png","size":len(data)}
            upload=me.call("POST","/api/images/upload-token",body)[1]
            self.assertEqual(put(upload,data),200)
            s=me.call("GET","/api/settings")[1]
            self.assertEqual(update(me,s,{"rules":{"image_mib":1}},PASS)[0],200)
            self.assertEqual(me.call("POST","/api/images/upload-token",body)[0],413)
            self.assertEqual(me.call("GET","/img/"+upload["key"])[1],data)
        raw=subprocess.check_output([sys.executable,"-I","-B","server.py","backup-stream"],env=env,cwd=ROOT)
        with tarfile.open(fileobj=io.BytesIO(raw)) as t:
            self.assertEqual(t.extractfile("images/"+upload["key"]).read(),data)

    def test_rotation_does_not_touch_manual_backups(self):
        with patch.object(maintenance,"DATA_DIR",str(self.root)), patch.object(config, "_current",
                replace(config.DEFAULT_SITE,storage=Storage(),rules=policy.apply(policy.DEFAULTS,{"backup_keep":1}))):
            store=db.Store(str(self.root/"notebook.db"))
            self.addCleanup(store.conn.close)
            folder=self.root/"backups"
            folder.mkdir()
            old=folder/"notebook-20200101.db"
            manual=folder/"notebook-predeploy-release.db"
            old.touch()
            manual.touch()
            maintenance.maintenance_once(store)
            self.assertFalse(old.exists())
            self.assertTrue(manual.exists())
            self.assertEqual(len(list(folder.glob("*.db"))),2)


if __name__ == "__main__":
    unittest.main()
