"""End-to-end external service profiles with loopback object servers."""

import importlib.util
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlsplit, parse_qs
from test_storage import Bucket, PASS, PNG, bucket, put, server, ticket
from test_settings import update
from unittest.mock import patch


class Providers(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def add(self, me, **cfg):
        prev = me.call("GET", "/api/settings")[1]
        code, s, _ = update(me, prev, {"new_profile": cfg}, PASS)
        self.assertEqual(code, 200, s.get("error"))
        self.assertNotIn("fixture-private", json.dumps(s))
        return s

    def test_header_names_and_rotation(self):
        calls = []

        def write(handler):
            calls.append((handler.command, handler.headers.get("X-Upload")))
            Bucket.do_PUT_orig(handler)

        def read(handler):
            calls.append((handler.command, handler.headers.get("X-Read")))
            Bucket.do_GET_orig(handler)

        def delete(handler):
            calls.append((handler.command, handler.headers.get("X-Upload")))
            Bucket.do_DELETE_orig(handler)

        with (
            bucket() as srv,
            patch.multiple(
                Bucket,
                create=True,
                do_PUT_orig=Bucket.do_PUT,
                do_GET_orig=Bucket.do_GET,
                do_DELETE_orig=Bucket.do_DELETE,
                do_PUT=write,
                do_GET=read,
                do_DELETE=delete,
            ),
        ):
            media = srv.base + "/web"
            with server(self.root) as (me, env):
                s = self.add(
                    me,
                    type="http",
                    method="PUT",
                    display_name="私有云",
                    upload_url=media,
                    download_base=media,
                    delete_base=media,
                    authorization_name="X-Upload",
                    authorization="fixture-private-1",
                    read_authorization_name="X-Read",
                    read_authorization="fixture-private-2",
                    public="0",
                )
                image = ticket(me)
                self.assertEqual(put(image), 200)
                self.assertEqual(me.call("GET", "/img/" + image["key"])[1], PNG)
                self.assertEqual(calls, [("PUT", "fixture-private-1"), ("GET", "fixture-private-2")])
                new = dict(
                    name=s["values"]["storage"],
                    authorization_name="X-Upload",
                    authorization="fixture-private-3",
                    read_authorization_name="X-Read",
                    read_authorization="fixture-private-4",
                )
                self.assertEqual(update(me, s, {"credentials": new})[0], 403)
                self.assertEqual(
                    update(me, s, {"credentials": dict(new, authorization_name="Host")}, PASS)[0], 400
                )
                code, s, _ = update(me, s, {"credentials": new}, PASS)
                self.assertEqual(code, 200)
                self.assertNotIn("fixture-private", json.dumps(s))
                self.assertEqual(me.call("GET", "/img/" + image["key"])[1], PNG)
                self.assertEqual(calls[-1], ("GET", "fixture-private-4"))
                code, s, _ = update(me, s, {"credentials": dict(new, read_authorization="")}, PASS)
                self.assertEqual(code, 200)
                self.assertEqual(me.call("GET", "/img/" + image["key"])[1], PNG)
                self.assertEqual(calls[-1], ("GET", "fixture-private-4"))
                code, s, _ = update(me, s, {"credentials": {"name": new["name"], "clear": "1"}}, PASS)
                self.assertEqual(code, 200)
                self.assertEqual(me.call("GET", "/img/" + image["key"])[1], PNG)
                self.assertEqual(calls[-1], ("GET", None))
                self.assertEqual(update(me, s, {"credentials": new}, PASS)[0], 200)
            db = sqlite3.connect(self.root / "notebook.db")
            db.execute("UPDATE images SET created_at=1")
            db.execute("DELETE FROM meta WHERE k='last_backup_day'")
            db.commit()
            db.close()
            with server(self.root):
                self.assertIn(("DELETE", "fixture-private-3"), calls)
                self.assertEqual(srv.files, {})

    def test_http_form_and_visibility(self):
        with server(self.root) as (me, _), bucket() as srv:
            self.add(
                me,
                type="http",
                method="POST",
                display_name="图床",
                upload_url=srv.base + "/post",
                file_field="picture",
                url_field="data.src",
                download_base=srv.base + "/media",
                authorization="Bearer test",
                public="1",
            )
            image = ticket(me)
            self.assertEqual(put(image), 200)
            self.assertEqual(me.call("GET", "/img/" + image["key"])[2]["Location"], srv.result)

    def test_qiniu_profile_credentials(self):
        with server(self.root) as (me, _):
            s = self.add(
                me,
                type="qiniu",
                display_name="相册",
                bucket="photos",
                access_key="fake-one",
                secret_key="fixture-private",
                region="cn-east-2",
                upload_url="https://upload-z1.qiniup.com",
            )
            first = ticket(me)
            self.assertTrue(first["token"].startswith("fake-one:"))
            self.assertEqual(first["upload_url"], "https://upload-z1.qiniup.com")
            self.assertIn("photos.s3.cn-east-2.", me.call("GET", "/img/" + first["key"])[2]["Location"])
            ident = s["values"]["storage"]
            vals = dict(name=ident, access_key="fake-two", secret_key="fixture-private-2")
            code, s, _ = update(
                me, s, {"credentials": vals, "domains": {ident: "https://cdn.example.org"}}, PASS
            )
            self.assertEqual(code, 200)
            self.assertNotIn("fixture-private", json.dumps(s))
            self.assertTrue(ticket(me)["token"].startswith("fake-two:"))
            link = me.call("GET", "/img/" + first["key"])[2]["Location"]
            self.assertTrue(link.startswith("https://cdn.example.org/"))
            self.assertIn("token=fake-two:", link)

    @unittest.skipUnless(importlib.util.find_spec("boto3"), "optional boto3")
    def test_s3_profile(self):
        with bucket() as srv, server(self.root) as (me, _):
            s = self.add(
                me,
                type="s3",
                display_name="外部存储",
                bucket="photos",
                access_key="demo",
                secret_key="fixture-private",
                region="us-west-2",
                endpoint=srv.base,
                prefix="team/one",
                addressing_style="path",
                session_token="fixture-session",
            )
            ident = s["values"]["storage"]
            self.assertNotIn("fixture-session", json.dumps(s))
            up = ticket(me)
            self.assertEqual(put(up), 200)
            self.assertEqual(srv.files["/photos/team/one/" + up["key"]], PNG)
            path = "/img/" + up["key"]
            signed = urlsplit(me.call("GET", path)[2]["Location"])
            query = parse_qs(signed.query)
            self.assertIn("us-west-2", query["X-Amz-Credential"][0])
            self.assertEqual(query["X-Amz-Security-Token"], ["fixture-session"])
            new = dict(name=ident, access_key="new", secret_key="fixture-private-2")
            code, s, _ = update(me, s, {"credentials": new}, PASS)
            self.assertEqual(code, 200)
            url = me.call("GET", path)[2]["Location"]
            self.assertNotIn("Security-Token", url)
            self.assertIn("Credential=new", url)
            self.assertEqual(update(me, s, {"domains": {ident: "https://public.example.org"}}, PASS)[0], 200)
            self.assertEqual(
                me.call("GET", path)[2]["Location"], "https://public.example.org/team/one/" + up["key"]
            )


if __name__ == "__main__":
    unittest.main()
