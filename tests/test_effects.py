"""Non-default settings exercised at real HTTP, SQLite and image boundaries."""

import contextlib
import sqlite3
import tempfile
import time
import unittest
import urllib.parse
from pathlib import Path

from test_settings import update
from test_storage import Client, PASS, server, put, ticket


class Effects(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.service = self.stack.enter_context(contextlib.ExitStack())
        self.owner, self.env = self.service.enter_context(server(self.root))

    def call(self, method, path, body=None, expected=200, who=None):
        status, result, _ = (who or self.owner).call(method, "/api/" + path, body)
        self.assertEqual(
            status, expected, (method, path, status, result.get("error") if isinstance(result, dict) else None)
        )
        return result

    def change(self, **changes):
        old = self.call("GET", "settings")
        code, current, _ = update(self.owner, old, changes, PASS)
        self.assertEqual(code, 200, current.get("error"))
        return current

    def agent(self, name="writer"):
        s = self.call("POST", "shares", {"doc_ids": ["todos"]})
        a = self.call("POST", "agent/connect", {"code": s["code"], "agent_name": name})
        return Client(self.owner.base, a["token"]), a["agent"]

    def sql(self):
        db = sqlite3.connect(self.root / "notebook.db", isolation_level=None)
        self.addCleanup(db.close)
        return db

    def test_lowering_limits_keeps_old_data_editable(self):
        n = self.call("POST", "notes", dict(title="1234567", content="abcdefg"))
        t = self.call(
            "POST", "todos", dict(title="1234567", notes="abcdefg", due_date="2028-04-01", alert_minutes=40)
        )
        self.change(rules=dict(title_chars=3, content_chars=4, todo_chars=4, notes_chars=5, max_alert=30))
        path = "docs/" + n["id"]
        self.call("PUT", path, dict(title="1234567", content="abc"))
        self.call("PUT", path, dict(title="123456", content="abc"))
        self.call("PUT", path, dict(title="1234567"), 400)
        self.call(
            "PATCH", "todos/" + t["id"], dict(notes="abcdef", title="1234567", alert_minutes=40, done=True)
        )
        self.assertEqual(self.call("GET", "todos/" + t["id"])["notes"], "abcdef")

    def test_agent_quota_restore(self):
        self.change(rules={"agent_notes": 1})
        client, _ = self.agent()
        old = self.call("POST", "agent/notebook", dict(content="1"), who=client)
        path = "agent/notebook/" + old["id"]
        self.call("DELETE", path, who=client)
        current = self.call("POST", "agent/notebook", dict(content="2"), who=client)
        self.call("POST", "agent/notebook", dict(content="3"), 429, client)
        self.call("POST", path + "/restore", {}, 429, client)
        self.call("POST", "trash/restore", {"ids": [old["id"]]}, 429)
        self.call("DELETE", "agent/notebook/" + current["id"], who=client)
        self.call("POST", path + "/restore", {}, who=client)

    def test_text_search_share_and_version_limits(self):
        self.change(
            rules=dict(
                folder_chars=4, title_chars=6, content_chars=9, share_items=2, versions=2, search_results=2
            )
        )
        self.assertEqual(self.call("POST", "folders", dict(name="ABCDE"))["name"], "ABCD")
        notes = [self.call("POST", "notes", dict(title="shared", content="abc123456")) for i in range(3)]
        self.call("POST", "notes", dict(title="sharedx"), 400)
        self.call("POST", "notes", dict(content="abc1234567"), 413)
        self.assertEqual(len(self.call("GET", "search?q=shared")["results"]), 2)
        self.call("POST", "shares", dict(doc_ids=[n["id"] for n in notes]), 400)
        self.call("POST", "shares", dict(doc_ids=[n["id"] for n in notes[:2]]))
        for i in range(4):
            self.call("PUT", "docs/pad", dict(content=str(i)))
            self.call("POST", "docs/pad/snapshot", {})
        versions = self.call("GET", "docs/pad/versions")["versions"]
        self.assertEqual([r["preview"] for r in versions], ["3", "2"])

    def test_reminder_limits_and_query_windows(self):
        self.change(
            rules=dict(
                todo_chars=4,
                notes_chars=6,
                source_chars=5,
                max_alert=100,
                batch_items=2,
                due_days=3,
                changes_page=2,
                history_page=2,
                calendar_days=1,
                calendar_refresh=23,
            )
        )
        item = dict(title="1234", notes="ABCDEF", source_text="hello", due_date="2031-01-03", alert_minutes=100)
        t = self.call("POST", "todos", item)
        for name, value in dict(
            title="12345", notes="ABCDEFG", source_text="hello!", alert_minutes=101
        ).items():
            self.call("POST", "todos", {**item, name: value}, 400)
        self.call("POST", "todos", {"items": ["1", "2", "3"]}, 400)
        self.call("POST", "todos", {"items": ["1", "2"]})
        self.call("GET", "todos/due?from=2031-01-01&to=2031-01-04")
        self.call("GET", "todos/due?from=2031-01-01&to=2031-01-05", expected=400)
        self.assertEqual(len(self.call("GET", "todos/changes?since=0")["items"]), 2)
        for title in ("new", "done"):
            self.call("PATCH", "todos/" + t["id"], dict(title=title))
        self.assertEqual(len(self.call("GET", "todos/history")["items"]), 2)
        self.assertEqual(len(self.call("GET", "todos/" + t["id"] + "/history")["items"]), 2)
        calendar = urllib.parse.urlsplit(self.call("POST", "todos/calendar", {})["url"]).path
        sql = self.sql()
        for age, visible in ((3600, True), (3 * 86400, False)):
            sql.execute("UPDATE todos SET done_at=? WHERE id=?", (time.time() - age, t["id"]))
            feed = self.owner.call("GET", calendar)[1]
            self.assertIn(b"PT23M", feed)
            self.assertEqual(t["id"].encode() in feed, visible)

    def test_delivery_window_and_identifiers(self):
        self.change(rules=dict(send_hours=2, sends=1, channel_chars=6, handle_chars=10))
        a, info = self.agent("writer-long-name")
        _, other = self.agent("writer-long-name")
        self.assertNotEqual(info["handle"], other["handle"])
        for agent in (info, other):
            self.assertLessEqual(len(agent["handle"]), 10)
        path = "agents/" + info["id"]
        self.call("PATCH", path, {"handle": "abcdefghijk"}, 400)
        self.call("PATCH", path, {"handle": "abcdefghij"})
        self.call("POST", "grants", dict(sender=info["id"], recipient=other["id"], channel="channel"), 400)
        self.call("POST", "grants", dict(sender=info["id"], recipient=other["id"], channel="custom"))
        n = self.call("POST", "agent/notebook", dict(content="test"), who=a)
        send = "agent/notebook/" + n["id"] + "/send"
        self.call("POST", send, dict(to=["me"], channel="toolong"), 400, a)
        self.call("POST", send, dict(to=["me"], channel="custom"), who=a)
        db = self.sql()
        db.execute("UPDATE sends SET created_at=?", (time.time() - 5400,))
        self.assertIn("2 小时", self.call("POST", send, dict(to=["me"]), 429, a)["error"])
        self.change(rules=dict(send_hours=1, channel_chars=48, handle_chars=50))
        self.call("POST", send, dict(to=["me"], channel="ch" * 24), who=a)
        self.call("PATCH", path, {"handle": "a" * 50})
        guide = self.call("GET", "agent/guide", who=a).decode()
        for word in ("1 小时内最多发送 1 次", "最多 48 个字符", "最长 50 个字符"):
            self.assertIn(word, guide)
        self.change(rules=dict(handle_chars=8, channel_chars=3))
        self.assertEqual(self.call("GET", "agent/me", who=a)["agent"]["handle"], "a" * 50)

    def test_external_system_edit_and_lookup(self):
        self.change(rules=dict(external_system_chars=40, external_id_chars=9))
        key = "k" * 40
        self.call("POST", "todos", dict(title="a", external_ids={key + "x": "1"}), 400)
        item = self.call("POST", "todos", dict(title="b", external_ids={key: "123456789"}))
        path = "todos/" + item["id"]
        self.change(rules=dict(external_system_chars=4, external_id_chars=3))
        lookup = "todos/lookup?system=" + key + "&external_id=123456789"
        self.assertEqual(self.call("GET", lookup)["items"][0]["id"], item["id"])
        self.call("PATCH", path, {"external_ids": {"short": "123"}}, 400)
        self.call("PATCH", path, {"external_ids": {"abcd": "123", key: "23456789"}})
        self.call("PATCH", path, {"external_ids": {key: "345678901"}}, 400)
        self.call("PATCH", path, {"external_ids": {key: None}})
        self.assertEqual(self.call("GET", path)["external_ids"], {"abcd": "123"})

    def test_settings_capacity_and_read_compatibility(self):
        def invalid(**changes):
            prev = self.call("GET", "settings")
            code, _, _ = update(self.owner, prev, changes, PASS)
            self.assertEqual(code, 400, list(changes))
            self.assertEqual(self.call("GET", "settings")["version"], prev["version"])

        self.change(rules=dict(display_chars=8, source_labels_count=2, source_label_chars=4,
                               image_source_count=1, storage_profiles=1, preset_items=2))
        images = ["https://a.example.org", "https://b.example.org"]
        names = {"radio": "节目来源", "mail": "邮件"}
        self.change(source_labels=names, aliases={"local": "12345678"}, day_alerts=[1, 2],
                    image_sources=images[:1], title="12345678")
        invalid(source_labels={**names, "other": "其它"})
        invalid(source_labels={"radio": "节目来源1"})
        invalid(image_sources=images)
        for field in ("day_alerts", "timed_alerts", "delivery_days"):
            self.change(**{field: [1, 2]})
            invalid(**{field: [1, 2, 3]})
        for field in ("title", "owner_name", "mail_folder"):
            invalid(**{field: "123456789"})
        invalid(aliases={"local": "123456789"})
        route = dict(label="123456789", mode="proxy", base=images[0])
        invalid(delivery={"local": dict(selected=0, routes=[route])})
        profile = dict(display_name="other", type="http", upload_url=images[0],
                       download_base=images[1], method="PUT")
        invalid(new_profile={**profile, "display_name": "123456789"})
        self.change(new_profile=profile)
        invalid(new_profile={**profile, "display_name": "second"})
        self.change(rules=dict(display_chars=100, source_labels_count=60, source_label_chars=70,
                               image_source_count=40, storage_profiles=2, preset_items=70))
        self.change(title="n" * 90, new_profile={**profile, "display_name": "second"},
                    source_labels={str(i): "s" * 60 for i in range(54)},
                    image_sources=["https://x%d.example.org" % i for i in range(35)],
                    timed_alerts=list(range(1, 68)), delivery={"local": dict(selected=0, routes=[route])})
        self.change(rules=dict(display_chars=8, source_labels_count=1, source_label_chars=5,
                               image_source_count=1, storage_profiles=1, preset_items=2))
        self.change(owner_name="owner")
        self.service.close()
        with server(self.root) as (me, _):
            s = me.call("GET", "/api/settings")[1]
            self.assertEqual(s["values"]["title"], "n" * 90)
            self.assertEqual(len(s["profiles"]), 3)
            self.assertEqual(len(s["values"]["source_labels"]), 54)
            self.assertEqual(len(s["values"]["image_sources"]), 35)
            self.assertEqual(len(s["values"]["timed_alerts"]), 67)
            self.assertEqual(s["delivery"]["local"]["routes"][0]["label"], route["label"])

    def test_site_schedule_defaults(self):
        self.change(rules={"timed_default": 17, "day_default": 2, "due_default_days": 3, "repeat_interval": 1},
                    workdays=["SU", "WE", "MO"], quick_days=[3, 0])
        me = self.call("GET", "me")
        self.assertEqual((me["quick_days"], me["workdays"]), ([0, 3], ["MO", "WE", "SU"]))
        client, _ = self.agent()
        record = dict(title="morning", due_date="2031-02-01")
        a = self.call("POST", "agent/todos", {**record, "due_time": "09:00"}, who=client)
        self.assertEqual(a["alert_minutes"], 17)
        b = self.call("POST", "todos", record)
        self.assertEqual(b["alert_minutes"], 2880)
        self.assertEqual(self.call("POST", "todos", {**record, "alert_minutes": 0})["alert_minutes"], 0)
        self.assertIsNone(self.call("POST", "todos", {**record, "alert_minutes": None})["remind_at"])
        feed = self.call("GET", "agent/todos/due?from=2031-01-29", who=client)
        self.assertTrue(feed["to"].startswith("2031-02-01"))
        self.assertIn(b["id"], [r["item"]["id"] for r in feed["items"]])
        weekly = self.call("POST", "todos", dict(record, repeat={"freq": "weekly", "byday": me["workdays"]}))
        self.assertEqual(weekly["repeat_label"], "工作日")
        old = self.call("GET", "settings")
        for changes in (dict(workdays=["ZZ"]), dict(quick_days=[-1]), dict(rules={"max_alert": 100}),
                        dict(rules={"due_days": 2})):
            self.assertEqual(update(self.owner, old, changes, PASS)[0], 400, changes)
        self.change(rules={"timed_default": -1, "day_default": -1}, workdays=[], quick_days=[])
        self.assertIsNone(self.call("POST", "todos", record)["alert_minutes"])
        self.assertIsNone(self.call("POST", "todos", dict(record, due_time="08:15"))["alert_minutes"])
        self.assertEqual(self.call("GET", "todos/" + a["id"])["alert_minutes"], 17)
        old = self.call("GET", "todos/" + weekly["id"])
        self.assertNotEqual(old["repeat_label"], "工作日")
        self.assertEqual(old["rrule"], weekly["rrule"])

    def test_selection_is_independent_of_creation_and_sharing(self):
        self.change(rules=dict(selection_items=2, batch_items=3, share_items=3))
        notes = [self.call("POST", "notes", dict(title=str(i)))["id"] for i in range(3)]
        todos = self.call("POST", "todos", dict(items=["one", "two", "three"]))["items"]
        ids = [x["id"] for x in todos]
        self.call("POST", "shares", {"doc_ids": notes})
        for endpoint in ("notes/move", "notes/trash", "notes/reorder", "trash/restore", "trash/purge"):
            self.assertIn("2", self.call("POST", endpoint, {"ids": notes}, 400)["error"])
        self.assertFalse(self.call("GET", "trash")["notes"])
        for endpoint in ("todos/reorder", "todos/deleted/purge"):
            self.call("POST", endpoint, {"ids": ids}, 400)
        self.call("POST", "todos/reorder", {"ids": ids[:2][::-1]})
        self.call("POST", "notes/trash", {"ids": notes[:2]})
        self.assertEqual(len(self.call("GET", "trash")["notes"]), 2)
        self.call("POST", "trash/restore", {"ids": notes[:2]})
        self.assertFalse(self.call("GET", "trash")["notes"])
        self.change(rules=dict(selection_items=1001))
        self.call("POST", "notes/move", {"ids": [notes[0]] * 1001})
        self.call("POST", "notes/move", {"ids": [notes[0]] * 1002}, 400)

    def test_snapshot_thresholds_change_independently(self):
        # Keep the same edit and move just one threshold over its boundary.
        for key, boundary in (("snapshot_chars", 10), ("snapshot_min", 10), ("snapshot_base", 20),
                              ("snapshot_percent", 50), ("drift_chars", 10), ("drift_min", 10),
                              ("drift_percent", 50)):
            for delta in (0, 1):
                values = dict(snapshot_chars=100, snapshot_min=100, snapshot_base=1, snapshot_percent=1,
                              drift_chars=100, drift_min=100, drift_percent=1)
                if key in ("snapshot_min", "snapshot_base", "snapshot_percent"):
                    values["snapshot_min"] = 1
                if key in ("drift_min", "drift_percent"):
                    values["drift_min"] = 1
                values[key] = boundary + delta
                self.change(rules=values)
                n = self.call("POST", "notes", dict(content="a" * 19))
                path = "docs/" + n["id"]
                if key.startswith("drift_"):
                    self.call("POST", path + "/snapshot", {})
                    self.call("PUT", path, dict(content="b" + "a" * 18))
                changed = self.call("PUT", path, dict(content="b" * 10 + "a" * 9))
                self.assertEqual(changed["snapshot_id"] is not None, delta == 0, (key, delta))

    def test_agent_rules(self):
        self.change(
            rules=dict(
                agent_chars=5,
                recipients=1,
                sends=2,
                message_chars=6,
                policy_chars=7,
                thread_page=1,
                mail_page=1,
            )
        )
        a, info = self.agent("alice-extra")
        b, binfo = self.agent("bravo")
        self.assertEqual(info["name"], "alice")
        self.call("PUT", "approvals/settings", dict(approver=binfo["id"], policy="12345678"), 400)
        self.call("PUT", "approvals/settings", dict(approver=binfo["id"], policy="1234567"))
        n = self.call("POST", "agent/notebook", dict(content="text"), who=a)
        path = "agent/notebook/" + n["id"] + "/send"
        self.call("POST", path, dict(to=["me", binfo["id"]]), 400, a)
        self.call("POST", path, dict(to=[binfo["id"]], message="1234567"), 400, a)
        for i in range(2):
            self.call("POST", path, dict(to=[binfo["id"]], message="123456"), who=a)
        self.call("POST", path, dict(to=["me"]), 429, a)
        self.assertEqual(len(self.call("GET", "agent/sent", who=a)["sends"]), 1)
        self.assertEqual(len(self.call("GET", "agent/pending", who=b)["items"]), 1)

    def test_image_and_share_lifetimes(self):
        self.change(
            rules=dict(upload_minutes=6, download_minutes=7, image_mib=1, share_minutes=9, session_days=4)
        )
        a, _ = self.agent()
        before = time.time()
        up = ticket(a, True)
        self.assertAlmostEqual(int(up["token"].split(".")[0]) - before, 360, delta=4)
        self.assertEqual(put(up), 200)
        n = self.call("POST", "agent/notebook", dict(content=up["markdown"]), who=a)
        link = n["images"][up["key"]]
        expiry = int(urllib.parse.parse_qs(urllib.parse.urlsplit(link).query)["t"][0].split(".")[0])
        self.assertAlmostEqual(expiry - before, 420, delta=4)
        self.call("POST", "images/upload-token", dict(mime="image/png", size=1048577), 413)
        self.assertAlmostEqual(
            self.call("POST", "shares", dict(doc_ids=[]))["expires_at"] - time.time(), 540, delta=2
        )
        session = Client(self.owner.base)
        self.call("POST", "login", dict(username="tester", password=PASS), who=session)
        self.assertAlmostEqual(next(iter(session.jar)).expires - time.time(), 4 * 86400, delta=3)
        self.assertTrue((self.root / "images" / up["key"]).exists())

    def test_snapshots_and_previews(self):
        self.change(
            rules=dict(
                snapshot_chars=10,
                snapshot_min=3,
                snapshot_base=9,
                snapshot_percent=60,
                drift_chars=50,
                drift_min=50,
                drift_percent=90,
                reason_chars=4,
                agent_reason_chars=5,
                snippet_chars=6,
                version_preview=8,
                search_before=2,
                inbox_preview=3,
            )
        )

        def changed(old, new):
            doc = self.call("POST", "notes", {"content": old})
            result = self.call("PUT", "docs/" + doc["id"], {"content": new})
            return result["snapshot_id"] is not None

        self.assertFalse(changed("a", "a" + "b" * 9))
        self.assertTrue(changed("a", "a" + "b" * 10))
        self.assertFalse(changed("a" * 7, "b" * 7))  # title separator counts towards original length
        self.assertTrue(changed("a" * 8, "b" * 8))
        self.assertFalse(changed("a" * 9, "b" * 5 + "a" * 4))
        self.assertTrue(changed("a" * 9, "b" * 6 + "a" * 3))
        self.change(
            rules=dict(snapshot_chars=100, snapshot_min=100, drift_chars=10, drift_min=7, drift_percent=50)
        )
        self.assertFalse(changed("aaaaa", "bbbbbb"))
        self.assertTrue(changed("aaaaa", "bbbbbbb"))

        def drift(n):
            d = self.call("POST", "notes", dict(content="a" * 19))
            path = "docs/" + d["id"]
            self.call("POST", path + "/snapshot", {})
            self.call("PUT", path, dict(content="b" + "a" * 18))
            return self.call("PUT", path, dict(content="b" * n + "a" * (19 - n)))["snapshot_id"] is not None

        self.change(rules=dict(drift_chars=12))
        self.assertFalse(drift(9))
        self.assertTrue(drift(10))
        self.change(rules=dict(drift_percent=100))
        self.assertFalse(drift(11))
        self.assertTrue(drift(12))
        note = self.call("POST", "notes", dict(content="ABCDEFGHuniqueX12345"))
        path = "docs/" + note["id"]
        self.call("POST", path + "/snapshot", dict(reason="manual reason"))
        version = self.call("GET", path + "/versions")["versions"][0]
        self.assertEqual((version["reason"], version["preview"]), ("manu", "ABCDEFGH"))
        tree = self.call("GET", "tree")["notes"]
        self.assertEqual(next(x for x in tree if x["id"] == note["id"])["snippet"], "ABCDEF")
        self.assertEqual(self.call("GET", "search?q=unique")["results"][0]["snippet"], "…GHunique")
        self.call("PUT", path, dict(content="ABCDEFGHuniqueX123456"))
        sh = self.call("POST", "shares", dict(doc_ids=[note["id"]]))
        a = Client(
            self.owner.base, self.call("POST", "agent/connect", dict(code=sh["code"], agent_name="a"))["token"]
        )
        self.call("POST", "agent/" + path + "/snapshot", dict(reason="backup"), who=a)
        self.assertEqual(len(self.call("GET", path + "/versions")["versions"][0]["reason"]), 5)
        _, other = self.agent("second")
        n = self.call("POST", "agent/notebook", dict(content="01234567"), who=a)
        self.call("POST", "agent/notebook/" + n["id"] + "/send", dict(to=[other["id"]]), who=a)
        self.assertEqual(self.call("GET", "approvals")["items"][0]["snippet"], "012")

    def test_source_label_matches_normalized_write(self):
        self.change(source_labels={"Bad key": "From calendar"})
        todo = self.call("POST", "todos", dict(title="test", source=" Bad   key "))
        self.assertEqual(todo["source"], "Bad key")
        self.assertEqual(self.call("GET", "me")["source_labels"][todo["source"]], "From calendar")

    def test_identity_overrides_and_presets(self):
        custom_source = "来自我的语音助手 " + "x" * 42
        self.change(
            owner_name="My Name",
            mail_folder="Replies",
            source_labels={custom_source: "个人助理"},
            rules=dict(source_name_chars=64, max_alert=3000),
        )
        agent, _ = self.agent()
        directory = self.call("GET", "agent/directory", who=agent)["parties"]
        self.assertEqual(next(x for x in directory if x["kind"] == "user")["name"], "My Name")
        item = self.call("POST", "todos", dict(title="test", source=custom_source))
        self.assertEqual(item["editor_name"], "My Name")
        self.assertEqual(self.call("GET", "me")["source_labels"][item["source"]], "个人助理")
        doc = self.call("POST", "agent/notebook", dict(title="letter"), who=agent)
        sent = self.call("POST", "agent/notebook/" + doc["id"] + "/send", dict(to=["me"]), who=agent)
        self.call("POST", "inbox/" + sent["id"] + "/reply", dict(content="first"))
        self.assertIn("Replies", [f["name"] for f in self.call("GET", "tree")["folders"]])
        s = self.call("GET", "settings")
        self.assertEqual(update(self.owner, s, {"day_alerts": [3]})[0], 400)
        self.assertEqual(update(self.owner, s, {"timed_alerts": [3001]})[0], 400)
        self.assertEqual(update(self.owner, s, {"day_alerts": [2], "timed_alerts": [3000]})[0], 200)

    def test_repeat_and_source_fields(self):
        self.change(rules=dict(repeat_interval=140, source_name_chars=5, review_chars=8, external_id_chars=9))
        item = dict(
            title="date",
            due_date="2031-03-01",
            source="voice",
            review_note="12345678",
            external_ids={"demo": "123456789"},
            repeat=dict(freq="daily", interval=140),
        )
        self.call("POST", "todos", item)
        for field, value in (
            ("source", "voices"),
            ("review_note", "123456789"),
            ("external_ids", {"demo": "1234567890"}),
            ("repeat", dict(freq="daily", interval=141)),
        ):
            self.call("POST", "todos", {**item, field: value}, 400)
        self.change(rules=dict(repeat_interval=3, source_chars=4))
        self.assertEqual(self.call("GET", "todos")["items"][0]["repeat"]["interval"], 140)
        self.call("POST", "todos", dict(title="2031-03-01 meeting", parse_date=True), 400)
        from app import todo_text, config, policy
        from unittest.mock import patch
        from dataclasses import replace
        from datetime import date

        for days, year in [(2, 2032), (7, 2031)]:
            with patch.object(
                config,
                "_current",
                replace(config.DEFAULT_SITE, rules=policy.apply(policy.DEFAULTS, {"date_lookback": days})),
            ):
                self.assertEqual(
                    todo_text.parse_date_text("3月1日 开会", date(2031, 3, 6))["due_date"], str(year) + "-03-01"
                )

    def test_retention_and_gc_after_restart(self):
        self.change(rules=dict(trash_days=4, history_days=3, orphan_days=5, backup_keep=2), image_gc=False)
        db = self.sql()
        past = lambda days: time.time() - days * 86400
        keys = []
        for i in range(2):
            doc = self.call("POST", "notes", dict(title="n" + str(i)))
            self.call("POST", "notes/trash", dict(ids=[doc["id"]]))
            db.execute("UPDATE docs SET deleted_at=? WHERE id=?", (past(5 - 2 * i), doc["id"]))
            todo = self.call("POST", "todos", dict(title="t" + str(i)))
            db.execute("UPDATE todo_history SET at=? WHERE todo_id=?", (past(4 - 2 * i), todo["id"]))
            up = ticket(self.owner)
            self.assertEqual(put(up), 200)
            db.execute("UPDATE images SET created_at=? WHERE key=?", (past(6 - 2 * i), up["key"]))
            keys.append(self.root / "images" / up["key"])
        folder = self.root / "backups"
        for day in ["20200101", "20200102"]:
            (folder / ("notebook-" + day + ".db")).touch()
        db.execute("DELETE FROM meta WHERE k='last_backup_day'")
        self.service.close()
        with server(self.root) as (me, _):
            self.owner = me
            self.assertEqual([x["title"] for x in self.call("GET", "trash")["notes"]], ["n1"])
            self.assertEqual(len(self.call("GET", "todos/history")["items"]), 1)
            self.assertEqual(len(list(folder.glob("*.db"))), 2)
            self.assertTrue(all(p.exists() for p in keys))
            self.change(image_gc=True)
            db.execute("DELETE FROM meta WHERE k='last_backup_day'")
        with server(self.root):
            self.assertFalse(keys[0].exists())
            self.assertTrue(keys[1].exists())


if __name__ == "__main__":
    unittest.main()
