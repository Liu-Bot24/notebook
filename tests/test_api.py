"""End-to-end API tests: starts server.py on a temp data dir and exercises human + agent flows.

Run: python tests/test_api.py
"""
import http.cookiejar
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import server  # noqa: E402

PASS = "test-only-password"


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class Client:
    def __init__(self, base, bearer=None):
        self.base = base
        self.bearer = bearer
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar),
                                                  NoRedirect())

    def call(self, method, path, body=None, headers=None):
        data = None if body is None else json.dumps(body).encode()
        h = {"Content-Type": "application/json"} if body is not None else {}
        if method != "GET" and not self.bearer:
            h["X-Notebook"] = "1"
        if self.bearer:
            h["Authorization"] = "Bearer " + self.bearer
        h.update(headers or {})
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=h)
        try:
            with self.opener.open(req, timeout=10) as r:
                raw = r.read()
                return r.status, (json.loads(raw) if raw and r.headers.get_content_type() == "application/json" else raw), r.headers
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                return e.code, json.loads(raw), e.headers
            except ValueError:
                return e.code, raw, e.headers


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)
    print("  ok -", msg)


def main():
    tmp = tempfile.mkdtemp(prefix="nbtest-")
    with open(os.path.join(tmp, "auth.json"), "w", encoding="utf-8") as fh:
        json.dump({"username": "tester", "password_hash": server.hash_password(PASS, 1000)}, fh)
    port = free_port()
    env = dict(os.environ, NOTEBOOK_DATA_DIR=tmp, NOTEBOOK_PORT=str(port), NOTEBOOK_COOKIE_SECURE="0",
               NOTEBOOK_PUBLIC_URL="http://127.0.0.1:%d" % port,
               NOTEBOOK_QINIU_JSON=json.dumps({"access_key": "AKtest", "secret_key": "SKtest", "bucket": "b-test"}))
    logf = open(os.path.join(tmp, "server.log"), "w+b")
    proc = subprocess.Popen([sys.executable, os.path.join(ROOT, "server.py")], env=env,
                            stdout=logf, stderr=subprocess.STDOUT)
    base = "http://127.0.0.1:%d" % port
    try:
        for _ in range(50):
            try:
                urllib.request.urlopen(base + "/healthz", timeout=1)
                break
            except Exception:
                time.sleep(0.1)
        run(base)
        print("ALL PASSED")
    finally:
        proc.terminate()
        proc.wait(timeout=5)
        logf.seek(0)
        out = logf.read().decode(errors="replace")
        if "Traceback" in out:
            print(out)
            raise SystemExit("server logged a traceback")


def run(base):
    me = Client(base)
    print("auth")
    st, _, _ = me.call("GET", "/api/tree")
    check(st == 401, "tree requires login")
    st, _, _ = me.call("POST", "/api/login", {"username": "tester", "password": "wrong"})
    check(st == 401, "wrong password rejected")
    st, _, hdr = me.call("POST", "/api/login", {"username": "tester", "password": PASS})
    check(st == 200 and "Max-Age=15552000" in hdr.get("Set-Cookie", ""), "login sets 180-day cookie")
    st, _, _ = me.call("PUT", "/api/docs/pad", {"content": "x"}, headers={"X-Notebook": ""})
    check(st == 403, "state change without X-Notebook header rejected")

    print("pad + versions")
    st, pad, _ = me.call("GET", "/api/docs/pad")
    check(st == 200 and pad["kind"] == "pad" and pad["rev"] == 0, "pad exists")
    st, r, _ = me.call("PUT", "/api/docs/pad", {"content": "hello", "base_rev": 0})
    check(st == 200 and r["rev"] == 1 and r["snapshot_id"] is None, "small human save, no snapshot")
    st, r, _ = me.call("PUT", "/api/docs/pad", {"content": "hello world", "base_rev": 0})
    check(st == 409 and r["doc"]["rev"] == 1, "stale base_rev -> 409 with current doc")
    big = "A" * 800
    st, r, _ = me.call("PUT", "/api/docs/pad", {"content": "hello\n" + big, "base_rev": 1})
    check(st == 200 and r["snapshot_id"], "large change snapshots previous content")
    st, vs, _ = me.call("GET", "/api/docs/pad/versions")
    check(len(vs["versions"]) == 1 and vs["versions"][0]["length"] == 5, "version holds pre-change content")

    print("notes + folders")
    st, f1, _ = me.call("POST", "/api/folders", {"name": "工作"})
    st, f2, _ = me.call("POST", "/api/folders", {"name": "子", "parent_id": f1["id"]})
    check(f2["parent_id"] == f1["id"], "nested folder")
    st, r, _ = me.call("PATCH", "/api/folders/" + f1["id"], {"parent_id": f2["id"]})
    check(st == 400, "folder cycle rejected")
    st, n1, _ = me.call("POST", "/api/notes", {"title": "第一篇", "content": "内容一", "folder_id": f1["id"]})
    st, n2, _ = me.call("POST", "/api/notes", {"title": "第二篇", "content": "内容二"})
    st, n3, _ = me.call("POST", "/api/notes", {"title": "第三篇", "content": "内容三 ![图片](nbimg:n/2026/11/" + "a" * 32 + ".png)"})
    st, tree, _ = me.call("GET", "/api/tree")
    ids = [n["id"] for n in tree["notes"]]
    check(ids == [n3["id"], n2["id"], n1["id"]], "new notes on top")
    check("[图片]" in tree["notes"][0]["snippet"], "snippet replaces image token")
    me.call("POST", "/api/notes/reorder", {"ids": [n1["id"], n3["id"], n2["id"]]})
    st, tree, _ = me.call("GET", "/api/tree")
    check([n["id"] for n in tree["notes"]] == [n1["id"], n3["id"], n2["id"]], "reorder")
    me.call("POST", "/api/notes/move", {"ids": [n2["id"]], "folder_id": f2["id"]})
    st, tree, _ = me.call("GET", "/api/tree")
    check([n for n in tree["notes"] if n["id"] == n2["id"]][0]["folder_id"] == f2["id"], "move note")
    st, s, _ = me.call("GET", "/api/search?q=" + urllib.request.quote("内容二"))
    check([x["id"] for x in s["results"]] == [n2["id"]], "search")

    print("share + agent")
    st, share, _ = me.call("POST", "/api/shares", {"doc_ids": ["pad", n1["id"], n3["id"]]})
    check(st == 200 and share["code"].startswith("NB-") and share["code"] in share["text"], "share created with text")
    check("/api/agent/connect" in share["text"] and "/api/agent/guide" in share["text"], "share text has prompt")
    anon = Client(base)
    st, r, _ = anon.call("POST", "/api/agent/connect", {"code": "NB-AAAA-AAAA", "agent_name": "x"})
    check(st == 400, "bad code rejected")
    st, conn, _ = anon.call("POST", "/api/agent/connect", {"code": share["code"].lower().replace("-", " "), "agent_name": "Claude Code"})
    check(st == 200 and conn["token"].startswith("nbk_") and len(conn["docs"]) == 3, "connect with normalized code")
    st, r, _ = anon.call("POST", "/api/agent/connect", {"code": share["code"], "agent_name": "again"})
    check(st == 400, "code is single-use")
    ag = Client(base, bearer=conn["token"])
    st, lst, _ = ag.call("GET", "/api/agent/docs")
    check(st == 200 and len(lst["docs"]) == 3 and lst["docs"][0]["kind"] == "pad", "agent lists shared docs")
    check([d for d in lst["docs"] if d["id"] == n1["id"]][0]["folder"] == "工作", "agent sees folder path")
    st, r, _ = ag.call("GET", "/api/agent/docs/" + n2["id"])
    check(st == 403, "agent cannot read unshared note")
    st, d3, _ = ag.call("GET", "/api/agent/docs/" + n3["id"])
    check("images" in d3 and len(d3["images"]) == 1 and "X-Amz-Signature" in list(d3["images"].values())[0], "agent gets signed image urls")
    st, d1, _ = ag.call("GET", "/api/agent/docs/" + n1["id"])
    st, r, _ = ag.call("PUT", "/api/agent/docs/" + n1["id"], {"content": "内容一（整理后）", "base_rev": d1["rev"]})
    check(st == 200 and r["snapshot_id"], "agent write after human snapshots (editor switch)")
    st, vs, _ = me.call("GET", "/api/docs/%s/versions" % n1["id"])
    check(vs["versions"][0]["editor_name"] == "我" and "我 → Claude Code" in vs["versions"][0]["reason"], "version attributes human content")
    st, r, _ = ag.call("POST", "/api/agent/docs/%s/append" % n1["id"], {"text": "新的一行"})
    check(st == 200 and r["snapshot_id"] is None, "same agent append, no snapshot")
    st, d1, _ = ag.call("GET", "/api/agent/docs/" + n1["id"])
    check(d1["content"] == "内容一（整理后）\n新的一行", "append adds newline")
    st, r, _ = ag.call("PUT", "/api/agent/docs/" + n1["id"], {"content": "x", "base_rev": 1})
    check(st == 409 and r["doc"]["content"] == d1["content"], "agent conflict returns latest doc")
    st, created, _ = ag.call("POST", "/api/agent/docs", {"title": "Agent 新建", "content": "abc"})
    check(st == 200 and created["folder"] == "工作", "agent create lands in shared note's folder")
    st, lst, _ = ag.call("GET", "/api/agent/docs")
    check(len(lst["docs"]) == 4, "created note joins scope")
    st, tree, _ = me.call("GET", "/api/tree")
    agent_note = [n for n in tree["notes"] if n["id"] == created["id"]][0]
    check(agent_note["editor_is_agent"] and agent_note["editor_name"] == "Claude Code", "human sees agent as editor")
    # human edits again -> snapshot of agent content
    st, cur, _ = me.call("GET", "/api/docs/" + n1["id"])
    st, r, _ = me.call("PUT", "/api/docs/" + n1["id"], {"content": cur["content"] + "!", "base_rev": cur["rev"]})
    check(r["snapshot_id"], "human after agent snapshots agent content")
    st, vs, _ = ag.call("GET", "/api/agent/docs/%s/versions" % n1["id"])
    vid = vs["versions"][-1]["id"]
    st, v, _ = ag.call("GET", "/api/agent/docs/%s/versions/%d" % (n1["id"], vid))
    check(v["content"] == "内容一", "agent reads oldest version")
    st, r, _ = ag.call("POST", "/api/agent/docs/%s/versions/%d/restore" % (n1["id"], vid))
    check(st == 200 and r["content"] == "内容一", "agent restores version")
    st, vs2, _ = me.call("GET", "/api/docs/%s/versions" % n1["id"])
    check(len(vs2["versions"]) == len(vs["versions"]) + 1, "restore backs up current first")
    st, up, _ = ag.call("POST", "/api/agent/images/upload-token", {"mime": "image/png", "size": 100})
    check(st == 200 and server.IMAGE_KEY_RE.match(up["key"]) and up["token"].startswith("AKtest:"), "agent upload token")
    st, up, _ = me.call("POST", "/api/images/upload-token", {"mime": "text/html", "size": 100})
    check(st == 400, "non-image mime rejected")
    st, _, hdr = me.call("GET", "/img/" + up_key(me))
    check(st == 302 and "qiniucs.com" in hdr["Location"], "image redirect for logged-in user")
    st, _, _ = anon.call("GET", "/img/n/2026/11/" + "b" * 32 + ".png")
    check(st == 401, "image redirect requires login")

    print("todos")
    st, r, _ = ag.call("GET", "/api/agent/todos")
    check(st == 403, "agent without todo scope cannot read todos")
    st, me_info, _ = ag.call("GET", "/api/agent/me")
    check(me_info["todos"] is False, "agent/me reports no todo scope")
    st, t1, _ = me.call("POST", "/api/todos", {"text": "  买牛奶\n明天  "})
    check(st == 200 and t1["text"] == "买牛奶 明天" and not t1["done"], "create todo, whitespace collapsed")
    st, t2, _ = me.call("POST", "/api/todos", {"text": "交电费"})
    st, r, _ = me.call("POST", "/api/todos", {"text": "   "})
    check(st == 400, "empty todo rejected")
    st, lst, _ = me.call("GET", "/api/todos")
    check([x["id"] for x in lst["items"]] == [t2["id"], t1["id"]] and lst["open_count"] == 2, "new todo on top")
    st, info, _ = me.call("GET", "/api/me")
    check(info["todo_open"] == 2, "me reports open todo count")
    st, r, _ = me.call("PATCH", "/api/todos/" + t1["id"], {"archived": True})
    check(st == 400, "cannot archive unfinished todo")
    st, r, _ = me.call("PATCH", "/api/todos/" + t1["id"], {"done": True, "text": "买牛奶"})
    check(st == 200 and r["done"] and r["done_at"] and r["text"] == "买牛奶", "complete + edit")
    st, lst, _ = me.call("GET", "/api/todos")
    check([x["id"] for x in lst["items"]] == [t2["id"], t1["id"]] and lst["done_count"] == 1, "done items after open items")
    st, r, _ = me.call("POST", "/api/todos/archive-done")
    check(r["archived"] == 1, "archive all done")
    st, lst, _ = me.call("GET", "/api/todos")
    st, arch, _ = me.call("GET", "/api/todos/archived")
    check([x["id"] for x in lst["items"]] == [t2["id"]] and [x["id"] for x in arch["items"]] == [t1["id"]], "archived leaves the list")
    st, r, _ = me.call("PATCH", "/api/todos/" + t1["id"], {"done": False})
    check(not r["done"] and not r["archived"], "un-completing also un-archives")
    me.call("DELETE", "/api/todos/" + t2["id"])
    st, lst, _ = me.call("GET", "/api/todos")
    st, dl, _ = me.call("GET", "/api/todos/deleted")
    check([x["id"] for x in lst["items"]] == [t1["id"]] and [x["id"] for x in dl["items"]] == [t2["id"]] and lst["deleted_count"] == 1,
          "delete moves to recently deleted")
    st, r, _ = me.call("PATCH", "/api/todos/" + t2["id"], {"done": True})
    check(st == 404, "deleted todo cannot be edited")
    st, r, _ = me.call("POST", "/api/todos/%s/restore" % t2["id"])
    check(st == 200 and "deleted_at" not in r, "restore deleted todo")
    me.call("POST", "/api/todos/reorder", {"ids": [t1["id"], t2["id"]]})
    st, lst, _ = me.call("GET", "/api/todos")
    check([x["id"] for x in lst["items"]] == [t1["id"], t2["id"]], "reorder todos")

    st, share2, _ = me.call("POST", "/api/shares", {"doc_ids": ["todos"]})
    check(st == 200 and share2["docs"][0]["kind"] == "todos" and "/api/agent/todos" in share2["text"]
          and "/api/agent/docs/<id>/append" not in share2["text"], "todo-only share text")
    st, conn2, _ = anon.call("POST", "/api/agent/connect", {"code": share2["code"], "agent_name": "Codex"})
    check(st == 200 and conn2["todos"] is True and conn2["docs"] == [], "connect with todo scope")
    ag2 = Client(base, bearer=conn2["token"])
    st, r, _ = ag2.call("GET", "/api/agent/docs/" + n1["id"])
    check(st == 403, "todo-only agent cannot read notes")
    st, lst, _ = ag2.call("GET", "/api/agent/todos")
    check(st == 200 and len(lst["items"]) == 2, "agent lists todos")
    st, r, _ = ag2.call("POST", "/api/agent/todos", {"items": ["一", "二", "三"]})
    check(st == 200 and [x["text"] for x in r["items"]] == ["一", "二", "三"] and r["items"][0]["created_by"] == "Codex", "agent batch create")
    st, lst, _ = me.call("GET", "/api/todos")
    check([x["text"] for x in lst["items"][:3]] == ["一", "二", "三"] and lst["items"][0]["editor_is_agent"], "batch keeps order on top")
    a_id = r["items"][0]["id"]
    st, r, _ = ag2.call("PATCH", "/api/agent/todos/" + a_id, {"done": True})
    st, r, _ = ag2.call("PATCH", "/api/agent/todos/" + a_id, {"archived": True})
    check(st == 200 and r["archived"] and r["editor_name"] == "Codex", "agent completes + archives")
    ag2.call("DELETE", "/api/agent/todos/" + a_id)
    st, dl, _ = ag2.call("GET", "/api/agent/todos/deleted")
    check(a_id in [x["id"] for x in dl["items"]], "agent deletes to recently deleted")
    st, r, _ = ag2.call("POST", "/api/agent/todos/%s/restore" % a_id)
    check(st == 200 and r["archived"], "agent restores (stays archived)")
    st, r, _ = ag2.call("POST", "/api/agent/todos/archive-done")
    check(st == 200 and r["archived"] == 0, "agent archive-done")
    st, cl, _ = me.call("GET", "/api/connections")
    c2 = [c for c in cl["connections"] if c["id"] == conn2["connection_id"]][0]
    check([d["title"] for d in c2["docs"]] == ["提醒"], "connection lists 提醒 scope")
    me.call("DELETE", "/api/connections/" + conn2["connection_id"])
    st, _, _ = ag2.call("GET", "/api/agent/todos")
    check(st == 401, "revoked todo agent rejected")

    print("version cap")
    for i in range(40):
        st, cur, _ = me.call("GET", "/api/docs/" + n3["id"])
        me.call("PUT", "/api/docs/" + n3["id"], {"content": ("v%d " % i) * 300, "base_rev": cur["rev"]})
    st, vs, _ = me.call("GET", "/api/docs/%s/versions" % n3["id"])
    check(len(vs["versions"]) == 30, "versions capped at 30")

    print("revoke + trash")
    st, cl, _ = me.call("GET", "/api/connections")
    check(len(cl["connections"]) == 1 and len(cl["connections"][0]["docs"]) == 4, "connection listed")
    st, guide, _ = anon.call("GET", "/api/agent/guide")
    check(b"/api/agent/todos/archive-done" in guide, "guide documents todo API")
    me.call("DELETE", "/api/connections/" + conn["connection_id"])
    st, _, _ = ag.call("GET", "/api/agent/docs")
    check(st == 401, "revoked token rejected")
    me.call("DELETE", "/api/folders/" + f1["id"])
    st, tree, _ = me.call("GET", "/api/tree")
    check(tree["folders"] == [] and tree["trash_count"] == 3, "folder delete trashes contained notes recursively")
    st, tr, _ = me.call("GET", "/api/trash")
    me.call("POST", "/api/trash/restore", {"ids": [n1["id"]]})
    st, tree, _ = me.call("GET", "/api/tree")
    check(any(n["id"] == n1["id"] and n["folder_id"] is None for n in tree["notes"]), "restore to root when folder gone")
    me.call("POST", "/api/trash/purge", {"all": True})
    st, tree, _ = me.call("GET", "/api/tree")
    check(tree["trash_count"] == 0, "purge")
    st, body, _ = anon.call("GET", "/api/agent/guide")
    check(st == 200 and b"/api/agent/connect" in body, "guide is public")
    st, _, hdr = me.call("POST", "/api/logout")
    st, _, _ = me.call("GET", "/api/tree")
    check(st == 401, "logout ends session")


def up_key(client):
    st, up, _ = client.call("POST", "/api/images/upload-token", {"mime": "image/jpeg", "size": 10})
    return up["key"]


if __name__ == "__main__":
    main()
