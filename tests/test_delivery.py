"""Exercise image URLs, not just settings labels, with isolated origins."""
import json
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlsplit

from test_settings import update
from test_storage import Client, PASS, PNG, bucket, put, server, ticket


class Delivery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_switch_relay_and_rename(self):
        routes = [{"label": "东区", "base": "https://east.example.org", "mode": "proxy"},
                  {"label": "备用边缘", "base": "https://west.example.org", "mode": "proxy"}]
        with server(self.root) as (me, _):
            s = me.call("GET", "/api/settings")[1]
            up = ticket(me)
            self.assertEqual(put(up), 200)
            path = "/img/" + up["key"]
            share = me.call("POST", "/api/shares", {"doc_ids": []})[1]
            cred = Client(me.base).call("POST", "/api/agent/connect", {"code":share["code"]})[1]
            agent = Client(me.base, cred["token"])
            note = agent.call("POST", "/api/agent/notebook", {"content":up["markdown"]})[1]
            def save(index):
                return {"delivery":{"local":{"selected":index,"routes":routes}}}
            self.assertEqual(update(me, s, save(0))[0],403)
            for i in [0,1]:
                patch = dict(save(i),aliases={"local": "本地 相册 " + str(i)})
                code,s,_ = update(me,s,patch,PASS)
                self.assertEqual(code, 200)
                self.assertEqual(s["profiles"][0]["display_name"],patch["aliases"]["local"])
                self.assertEqual(s["values"]["storage"], "local")
                status,_,hdr = me.call("GET",path)
                self.assertEqual(status,302)
                url = hdr["Location"]
                base = routes[i]["base"]
                self.assertTrue(url.startswith(base + "/api/images/file/"))
                self.assertEqual(Client(me.base).call("GET",url[len(base):])[1],PNG)
                self.assertEqual(Client(me.base).call("GET",urlsplit(url).path)[0],403)
                full = agent.call("GET","/api/agent/notes/"+note["id"])[1]
                self.assertTrue(full["images"][up["key"]].startswith(base+"/"))
                csp = me.call("GET","/")[2]["Content-Security-Policy"]
                self.assertIn(base, csp)
                self.assertNotIn(routes[1-i]["base"], csp)
        with server(self.root) as (me, _):
            s = me.call("GET", "/api/settings")[1]
            self.assertEqual(s["profiles"][0]["display_name"], "本地 相册 1")
            self.assertEqual(s["delivery"]["local"]["selected"], 1)
            self.assertEqual(update(me,s,save(None),PASS)[0],200)
            self.assertEqual(me.call("GET",path)[1],PNG)

    def test_external_origin_distinct_from_delivery(self):
        with bucket() as srv,server(self.root) as (me,_):
            s = me.call("GET", "/api/settings")[1]
            cfg = dict(display_name="自建云 / 相册", type="http", method="PUT", upload_url=srv.base+"/media",
                       download_base=srv.base+"/media")
            code,s,_ = update(me,s,{"new_profile":cfg},PASS)
            self.assertEqual(code,200)
            key = s["values"]["storage"]
            self.assertNotEqual(key,cfg["display_name"])
            up=ticket(me)
            self.assertEqual(put(up),200)
            path="/img/"+up["key"]
            public={"label":"静态分发","mode":"public","base":"https://cdn.example.org/album"}
            proxy={"label":"私有云","mode":"proxy","base":"https://cloud.example.org"}
            def route(i):
                return {"delivery":{key:{"selected":i,"routes":[public,proxy]}}}
            code,s,_=update(me,s,dict(route(0),aliases={key:"我的主图床"}),PASS)
            self.assertEqual(code,200)
            self.assertEqual(me.call("GET",path)[2]["Location"],public["base"]+"/"+up["key"])
            code,s,_=update(me,s,route(1),PASS)
            self.assertEqual(code,200)
            url=me.call("GET",path)[2]["Location"]
            self.assertTrue(url.startswith(proxy["base"]+"/"))
            self.assertEqual(Client(me.base).call("GET",url[len(proxy["base"]):])[1],PNG)
            self.assertEqual(update(me,s,{"storage":"local"})[0],200)
            self.assertTrue(me.call("GET",path)[2]["Location"].startswith(proxy["base"]+"/"))
            self.assertIn("/media/"+up["key"],srv.files)

    def test_qiniu_origin_does_not_sign_generic_cdn(self):
        with bucket() as srv:
            cfg=dict(access_key="fake-access",secret_key="fake-secret",bucket="private",download_base=srv.base+"/legacy")
            (self.root / "qiniu.json").write_text(json.dumps(cfg))
            with server(self.root) as (me,_):
                s=me.call("GET","/api/settings")[1]
                key=ticket(me)["key"]
                path="/img/"+key
                self.assertTrue(me.call("GET",path)[2]["Location"].startswith(srv.base+"/legacy/"))
                route=dict(label="跨云加速",mode="proxy",base="https://custom.example.org")
                code,s,_=update(me,s,{"aliases":{"qiniu":"主图库"},"delivery":{"qiniu":{"routes":[route],"selected":0}}},PASS)
                self.assertEqual(code,200)
                url=me.call("GET",path)[2]["Location"]
                self.assertTrue(url.startswith(route["base"]+"/api/images/file/"))
                self.assertNotIn("fake-access",url)
                self.assertNotIn("token=",url)
                self.assertEqual(Client(me.base).call("GET",url[len(route["base"]):])[1],PNG)
                self.assertEqual(json.loads((self.root/"qiniu.json").read_text()),cfg)

    def test_reject_unsafe_and_ambiguous_settings(self):
        with server(self.root) as (me,_):
            s=me.call("GET","/api/settings")[1]
            good=dict(label="CDN",mode="proxy",base="https://img.example.org")
            for routes,selected in [([good],2),([good,dict(good,label="cdn")],0),([dict(good,mode="public")],0),
                                    ([dict(good,base="https://x.example.org/../test")],0),
                                    ([dict(good,base="http://x.example.org")],0),([dict(good,label=" ")],0)]:
                changes={"delivery":{"local":{"routes":routes,"selected":selected}}}
                self.assertEqual(update(me,s,changes,PASS)[0],400)
            for aliases in ({"local":" "},{"bad":"test"},{"local":"bad\nname"}):
                self.assertEqual(update(me,s,{"aliases":aliases})[0],400)
            self.assertEqual(s, me.call("GET","/api/settings")[1])


if __name__ == "__main__":
    unittest.main()
