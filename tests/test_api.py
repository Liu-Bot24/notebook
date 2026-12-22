"""End-to-end API tests: starts server.py on a temp data dir and exercises human + agent flows.

Run: python tests/test_api.py
"""
import http.cookiejar
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Subprocesses must never inherit a development or production configuration.
for name in list(os.environ):
    if name.startswith("NOTEBOOK_"):
        del os.environ[name]
sys.path.insert(0, ROOT)
from app import config, dates, todo_api, todo_text, util  # noqa: E402
from app import db as app_db  # noqa: E402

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
                if r.headers.get("Content-Encoding") == "gzip":
                    import gzip
                    raw = gzip.decompress(raw)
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


def start_server(env, log):
    # A Windows venv may spawn an interpreter behind a launcher. Closing stdin
    # shuts down the actual test interpreter before releasing the temp directory.
    code = """import os, runpy, sys, threading
def watch():
    sys.stdin.buffer.read()
    os._exit(0)
threading.Thread(target=watch, daemon=True).start()
runpy.run_path('server.py', run_name='__main__')
"""
    return subprocess.Popen([sys.executable, "-B", "-c", code], cwd=ROOT, env=env,
                            stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT)


def main():
    tmp = tempfile.mkdtemp(prefix="nbtest #-")
    with open(os.path.join(tmp, "auth.json"), "w", encoding="utf-8") as fh:
        json.dump({"username": "tester", "password_hash": util.hash_password(PASS, 1000)}, fh)
    port = free_port()
    env = dict(os.environ, NOTEBOOK_DATA_DIR=tmp, NOTEBOOK_PORT=str(port), NOTEBOOK_COOKIE_SECURE="0",
               NOTEBOOK_PUBLIC_URL="http://127.0.0.1:%d" % port,
               NOTEBOOK_QINIU_JSON=json.dumps({"access_key": "AKtest", "secret_key": "SKtest", "bucket": "b-test"}))
    logf = open(os.path.join(tmp, "server.log"), "w+b")
    proc = start_server(env, logf)
    base = "http://127.0.0.1:%d" % port
    try:
        for _ in range(50):
            try:
                urllib.request.urlopen(base + "/healthz", timeout=1)
                break
            except Exception:
                time.sleep(0.1)
        run(base)
        units()
        structured(base, tmp, env)
        mail(base, tmp)
        caching(base)
        properties(base, tmp)
        purge(base, tmp)
        notebook_only(base)
        backup(tmp, env)
        print("ALL PASSED")
    finally:
        proc.stdin.close()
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
    check(st == 200 and config.IMAGE_KEY_RE.match(up["key"]) and up["token"].startswith("AKtest:"), "agent upload token")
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


def units():
    print("todo units")
    import datetime as dt
    p = todo_text.parse_date_text
    ref = dt.date(2026, 11, 29)
    r = p("11月30日（周一）交物业费", ref)
    check(r == {"due_date": "2026-11-30", "due_time": None, "title": "交物业费", "review_note": None}, "parse date + weekday")
    check(p("11月30日（周二）交物业费", ref).get("reason") == "星期和日期对不上", "weekday mismatch left alone")
    r = p("1月3日 下午3点半 看牙", ref)
    check(r["due_date"] == "2027-01-03" and r["due_time"] == "15:30" and r["title"] == "看牙", "year rolls forward, 下午3点半")
    r = p("12月3日 3点开会", ref)
    check(r["due_time"] is None and r["title"] == "3点开会" and r["review_note"], "ambiguous hour not set, flagged")
    check(p("2026-12-05 19:00 聚餐", ref)["due_time"] == "19:00", "ISO date + 24h time")
    check("相对日期" in p("明天买菜", ref)["reason"], "relative dates untouched")
    check(p("11月30日和12月1日都要去", ref)["reason"] == "有不止一个日期", "two dates untouched")
    check(p("提醒我11月30日交物业费", ref)["title"] == "提醒我 交物业费", "date in the middle")
    rule = dates.make_rule("MONTHLY", 1)
    occ = list(dates.occurrences(dt.date(2026, 1, 31), rule, dt.date(2026, 6, 30)))
    check([d.isoformat() for d in occ] == ["2026-01-31", "2026-03-31", "2026-05-31"], "monthly on 31st skips short months (RFC 5545)")
    rule = dates.parse_rrule("FREQ=WEEKLY;INTERVAL=2;BYDAY=WE,MO")
    check(dates.rrule_text(rule) == "FREQ=WEEKLY;INTERVAL=2;BYDAY=MO,WE" and dates.rule_label(rule) == "每2周的周一、三", "rrule normalised + label")
    occ = list(dates.occurrences(dt.date(2026, 12, 2), rule, dt.date(2026, 12, 31)))
    check([d.isoformat() for d in occ] == ["2026-12-02", "2026-12-14", "2026-12-16", "2026-12-28", "2026-12-30"], "biweekly BYDAY expansion")
    check(dates.next_occurrence(dt.date(2026, 11, 1), dates.make_rule("DAILY"), dt.date(2026, 11, 29)) == dt.date(2026, 11, 29), "missed days skipped")
    D = dt.date
    check(dates.next_occurrence(D(1970, 1, 1), dates.make_rule("DAILY"), D(2060, 1, 1)) == D(2060, 1, 1)
          and dates.next_occurrence(D(1990, 1, 3), dates.parse_rrule("FREQ=WEEKLY;INTERVAL=2;BYDAY=MO,WE"), D(2070, 6, 1))
          == next(x for x in dates.occurrences(D(1990, 1, 3), dates.parse_rrule("FREQ=WEEKLY;INTERVAL=2;BYDAY=MO,WE"), D(2071, 1, 1))
                  if x >= D(2070, 6, 1))
          and dates.next_occurrence(D(1980, 1, 31), dates.make_rule("MONTHLY"), D(2090, 2, 1)) == D(2090, 3, 31)
          and dates.next_occurrence(D(1960, 2, 29), dates.make_rule("YEARLY"), D(2097, 1, 1)) == D(2104, 2, 29),
          "series begun decades ago still find their next date")

    def rejects(fn, *a):
        try:
            fn(*a)
        except util.ApiError as e:
            return e.status == 400
        return False
    check(rejects(dates.make_rule, "DAILY", 1.5) and dates.make_rule("DAILY", 2.0)["interval"] == 2, "fractional interval rejected")
    check(rejects(dates.to_hm, "٣:00") and rejects(dates.to_date, "２０２６-12-01") and dates.to_hm("9:05") == "09:05", "only ASCII digits in dates and times")
    line = todo_api.ics_fold("SUMMARY:" + "交物业费" * 20)
    check(all(len(x.encode()) <= 75 for x in line.split("\r\n")), "ics folding by octets")
    check(todo_api.ics_duration(-30) == "-PT30M" and todo_api.ics_duration(540) == "PT9H" and todo_api.ics_duration(-900) == "-PT15H", "ics durations")


def structured(base, tmp, env):
    import datetime as dt
    import sqlite3
    me = Client(base)
    me.call("POST", "/api/login", {"username": "tester", "password": PASS})
    today = dates.site_now().date()
    tomorrow = today + dt.timedelta(days=1)

    def T(d):
        return d.isoformat()

    print("structured todos")
    st, a, _ = me.call("POST", "/api/todos", {"title": "开会", "notes": "带电脑\n第二行", "due_date": T(tomorrow),
                                               "due_time": "15:00", "alert_minutes": 30, "source_text": "明天下午三点开会"})
    check(st == 200 and a["due_at"] == T(tomorrow) + "T15:00:00+08:00" and a["remind_at"] == T(tomorrow) + "T14:30:00+08:00"
          and not a["all_day"] and a["source"] == "web" and a["version"] == 1 and a["notes"] == "带电脑\n第二行", "create with date/time/alert")
    st, b, _ = me.call("POST", "/api/todos", {"title": "交物业费", "due_date": T(tomorrow)})
    check(b["all_day"] and b["alert_minutes"] == 0 and b["remind_at"] == T(tomorrow) + "T09:00:00+08:00", "all-day defaults to 09:00 reminder")
    st, c, _ = me.call("POST", "/api/todos", {"title": "跑步", "due": "2026-12-01T07:00:00Z"})
    check(c["due_date"] == "2026-12-01" and c["due_time"] == "15:00", "due ISO converted to Beijing")
    for bad, why in (({"title": "x", "rrule": "FREQ=DAILY"}, "rrule without date"), ({"title": "x", "due_date": "2026-02-30"}, "invalid date"),
                     ({"title": "x", "due_date": T(today), "rrule": "FREQ=HOURLY"}, "bad freq"),
                     ({"title": "x", "due_date": T(today), "rrule": "FREQ=MONTHLY;BYDAY=MO"}, "BYDAY only weekly"),
                     ({"title": "x", "due_time": "15:00"}, "time without date"), ({"title": "x", "alert_minutes": -5}, "negative alert")):
        st, r, _ = me.call("POST", "/api/todos", bad)
        check(st == 400, "rejects " + why)
    tue = today + dt.timedelta(days=(1 - today.weekday()) % 7 + 7)
    st, w, _ = me.call("POST", "/api/todos", {"title": "健身", "due_date": T(tue), "repeat": {"freq": "weekly", "byday": ["MO", "WE"]}})
    check(w["due_date"] == T(tue + dt.timedelta(days=1)) and w["repeat_label"] == "每周一、三" and w["rrule"] == "FREQ=WEEKLY;INTERVAL=1;BYDAY=MO,WE", "weekly BYDAY aligns start")

    print("legacy text API")
    st, lg, _ = me.call("POST", "/api/todos", {"text": "11月30日（周一）交物业费"})
    check(st == 200 and lg["text"] == lg["title"] == "11月30日（周一）交物业费" and lg["due_date"] is None, "text-only create unchanged")
    st, lg2, _ = me.call("PATCH", "/api/todos/" + lg["id"], {"text": "改过的文字"})
    check(st == 200 and lg2["title"] == "改过的文字" and lg2["version"] == 2, "text-only patch")
    d5 = today + dt.timedelta(days=5)
    wd = "一二三四五六日"[d5.weekday()]
    txt = "%d月%d日（周%s）下午3点 看牙" % (d5.month, d5.day, wd)
    st, pd, _ = me.call("POST", "/api/todos", {"text": txt, "parse_date": True, "source": "xiaoai"})
    check(pd["title"] == "看牙" and pd["due_date"] == T(d5) and pd["due_time"] == "15:00" and pd["source_text"] == txt
          and pd["source"] == "xiaoai", "parse_date splits text into fields")

    print("version + recurrence")
    st, r, _ = me.call("PATCH", "/api/todos/" + a["id"], {"title": "开周会", "version": 1})
    check(st == 200 and r["version"] == 2, "patch with matching version")
    st, r, _ = me.call("PATCH", "/api/todos/" + a["id"], {"title": "旧内容覆盖", "version": 1})
    check(st == 409 and r["item"]["title"] == "开周会" and r["current_version"] == 2, "stale version → 409 with current item")
    st, r, _ = me.call("DELETE", "/api/todos/" + a["id"], {"version": 1})
    check(st == 409, "stale delete → 409")
    st, d, _ = me.call("POST", "/api/todos", {"title": "吃药", "due_date": T(today - dt.timedelta(days=3)), "due_time": "08:00", "rrule": "FREQ=DAILY"})
    st, r, _ = me.call("PATCH", "/api/todos/" + d["id"], {"done": True})
    occ = r.get("completed_occurrence") or {}
    check(st == 200 and not r["done"] and r["id"] == d["id"] and r["due_date"] == T(today)
          and occ.get("done") and occ.get("series_id") == d["id"] and occ.get("due_date") == T(today - dt.timedelta(days=3)),
          "recurring completion advances, records occurrence")
    st, e, _ = me.call("POST", "/api/todos", {"title": "试用期", "due_date": T(today), "rrule": "FREQ=DAILY;UNTIL=" + today.strftime("%Y%m%d")})
    st, r, _ = me.call("PATCH", "/api/todos/" + e["id"], {"done": True})
    check(r["done"] and "completed_occurrence" not in r, "series past UNTIL completes for good")

    print("batch + revert + history")
    st, cur, _ = me.call("GET", "/api/todos/" + b["id"])
    st, res, _ = me.call("POST", "/api/todos/batch", {"ops": [
        {"op": "create", "title": "新建一条", "due_date": T(tomorrow), "ref": "n1"},
        {"op": "update", "id": b["id"], "version": cur["version"], "title": "交物业费（12月）", "needs_review": True, "review_note": "金额未知"},
        {"op": "update", "id": a["id"], "version": 1, "title": "不该写入"},
        {"op": "delete", "id": lg["id"]},
        {"op": "restore", "id": c["id"]},
        {"op": "fly"}]})
    stat = [x["status"] for x in res["results"]]
    check(st == 200 and stat == [200, 200, 409, 200, 404, 400] and res["ok_count"] == 3 and res["results"][0]["ref"] == "n1", "batch per-op results")
    st, a_now, _ = me.call("GET", "/api/todos/" + a["id"])
    check(a_now["title"] == "开周会", "failed op left item untouched")
    st, lst, _ = me.call("GET", "/api/todos")
    check(lst["needs_review_count"] == 1, "needs_review counted")
    st, hist, _ = me.call("GET", "/api/todos/%s/history" % b["id"])
    check(hist["items"][0]["changes"]["title"] == {"from": "交物业费", "to": "交物业费（12月）"} and hist["items"][0]["group_id"] == res["group_id"],
          "history keeps before/after")
    st, rv, _ = me.call("POST", "/api/todos/revert", {"group_id": res["group_id"]})
    check(st == 200 and all(x["ok"] for x in rv["results"]) and len(rv["results"]) == 3, "revert whole batch")
    st, b2, _ = me.call("GET", "/api/todos/" + b["id"])
    st, n1, _ = me.call("GET", "/api/todos/" + res["results"][0]["id"])
    st, lg3, _ = me.call("GET", "/api/todos/" + lg["id"])
    check(b2["title"] == "交物业费" and not b2["needs_review"] and n1["deleted"] and not lg3["deleted"], "revert restores old values, removes created, undeletes")
    me.call("PATCH", "/api/todos/" + b["id"], {"notes": "人改的"})
    st, rv2, _ = me.call("POST", "/api/todos/revert", {"group_id": rv["group_id"]})
    by = {x["id"]: x for x in rv2["results"]}
    check(by[b["id"]]["status"] == 409 and by[lg["id"]]["ok"], "revert refuses to clobber a later edit, reverts the rest")

    print("external ids + agent")
    me.call("PATCH", "/api/todos/" + b["id"], {"external_ids": {"feishu": "fs_1"}})
    st, r, _ = me.call("PATCH", "/api/todos/" + b["id"], {"external_ids": {"other": "o"}})
    check(r["external_ids"] == {"feishu": "fs_1", "other": "o"}, "external_ids merge")
    st, lk, _ = me.call("GET", "/api/todos/lookup?system=feishu&external_id=fs_1")
    check([x["id"] for x in lk["items"]] == [b["id"]], "lookup by external id")
    st, r, _ = me.call("PATCH", "/api/todos/" + b["id"], {"external_ids": {"feishu": None}})
    check(r["external_ids"] == {"other": "o"}, "external id removed with null")
    anon = Client(base)
    st, sh, _ = me.call("POST", "/api/shares", {"doc_ids": ["todos"]})
    st, cn, _ = anon.call("POST", "/api/agent/connect", {"code": sh["code"], "agent_name": "Codex"})
    ag = Client(base, bearer=cn["token"])
    st, cur, _ = ag.call("GET", "/api/agent/todos/" + c["id"])
    st, r, _ = ag.call("POST", "/api/agent/todos/batch", {"ops": [{"op": "update", "id": c["id"], "version": cur["version"], "title": "晨跑"}]})
    check(r["ok_count"] == 1 and r["results"][0]["item"]["editor_name"] == "Codex", "agent batch update")
    st, hh, _ = me.call("GET", "/api/todos/history?editor=agent")
    check(hh["items"] and all(x["editor_is_agent"] for x in hh["items"]) and hh["items"][0]["todo_id"] == c["id"], "history filter by agent")
    st, r, _ = ag.call("GET", "/api/todos/calendar")
    check(st == 401, "calendar settings are human-only")

    print("change feed")
    st, f0, _ = me.call("GET", "/api/todos/changes?since=0")
    cursor = f0["cursor"]
    check(st == 200 and not f0["has_more"] and len(f0["items"]) >= 10, "full feed from 0")
    st, page, _ = me.call("GET", "/api/todos/changes?since=0&limit=3")
    check(len(page["items"]) == 3 and page["has_more"] and page["cursor"] == page["items"][-1]["seq"], "feed paginates")
    me.call("PATCH", "/api/todos/" + c["id"], {"title": "夜跑"})
    me.call("DELETE", "/api/todos/" + e["id"])
    st, f1, _ = me.call("GET", "/api/todos/changes?since=%d" % cursor)
    got = {x["id"]: x for x in f1["items"]}
    check(set(got) == {c["id"], e["id"]} and got[e["id"]]["deleted"] and f1["cursor"] > cursor, "feed returns edits and tombstones")
    st, f2, _ = me.call("GET", "/api/todos/changes?since=%d" % f1["cursor"])
    check(f2["items"] == [] and f2["cursor"] == f1["cursor"], "feed empty at head")
    db = sqlite3.connect(os.path.join(tmp, "notebook.db"))
    db.execute("INSERT OR REPLACE INTO meta(k, v) VALUES('todo_purged_seq', ?)", (str(cursor),))
    db.commit()
    st, r, _ = me.call("GET", "/api/todos/changes?since=%d" % (cursor - 1))
    check(st == 410 and r["full_resync"], "stale cursor → 410 full_resync")
    db.execute("DELETE FROM meta WHERE k='todo_purged_seq'")
    db.commit()

    print("due window")
    q = "/api/todos/due?from=%sT14:00:00%%2B08:00&to=%sT15:00:00%%2B08:00" % (T(tomorrow), T(tomorrow))
    st, du, _ = me.call("GET", q)
    check(st == 200 and [x["todo_id"] for x in du["items"]] == [a["id"]] and du["items"][0]["remind_at"].endswith("T14:30:00+08:00"), "remind window")
    st, du, _ = me.call("GET", "/api/todos/due?from=%s&to=%s" % (T(today), T(today + dt.timedelta(days=3))))
    keys = [x["key"] for x in du["items"] if x["todo_id"] == d["id"]]
    check(keys == ["%s@%s" % (d["id"], T(today + dt.timedelta(days=i))) for i in range(3)], "recurring item expands per occurrence")
    me.call("PATCH", "/api/todos/" + b["id"], {"alert_minutes": None})
    st, du, _ = me.call("GET", "/api/todos/due?from=%s&to=%s" % (T(tomorrow), T(tomorrow + dt.timedelta(days=1))))
    st, dd, _ = me.call("GET", "/api/todos/due?field=due&from=%s&to=%s" % (T(tomorrow), T(tomorrow + dt.timedelta(days=1))))
    check(b["id"] not in [x["todo_id"] for x in du["items"]] and b["id"] in [x["todo_id"] for x in dd["items"]], "no-alert items only in field=due")
    st, r, _ = me.call("GET", "/api/todos/due?from=%s&to=%s" % (T(today), T(today + dt.timedelta(days=90))))
    check(st == 400, "window limited to 62 days")

    print("calendar feed")
    st, ci, _ = me.call("GET", "/api/todos/calendar")
    check(ci == {"enabled": False}, "calendar off by default")
    st, ci, _ = me.call("POST", "/api/todos/calendar")
    path = ci["url"][len(base):]
    check(ci["enabled"] and ci["webcal"].startswith("webcal://"), "calendar url generated")
    st, ics, hdr = anon.call("GET", path)
    text = ics.decode("utf-8")
    lines = text.split("\r\n")
    check(st == 200 and hdr.get_content_type() == "text/calendar" and "no-store" in hdr.get("Cache-Control", ""), "ics served uncached")
    check(text.startswith("BEGIN:VCALENDAR\r\n") and text.endswith("END:VCALENDAR\r\n") and all(len(x.encode()) <= 75 for x in lines), "ics framing and folding")
    check("RRULE:FREQ=DAILY;INTERVAL=1" in text and "TRIGGER:-PT30M" in text and "DTSTART;TZID=Asia/Shanghai:" in text, "timed + recurring + alarm")
    check("DTSTART;VALUE=DATE:" + tomorrow.strftime("%Y%m%d") in text and "带电脑\\n第二行" in text, "all-day + escaped notes")
    check("SUMMARY:✓ 吃药" in text, "completed occurrence shown with ✓")
    st, ci2, _ = me.call("POST", "/api/todos/calendar")
    st, _, _ = anon.call("GET", path)
    st2, _, _ = anon.call("GET", ci2["url"][len(base):])
    check(st == 404 and st2 == 200, "reset invalidates old url")
    me.call("DELETE", "/api/todos/calendar")
    st, _, _ = anon.call("GET", ci2["url"][len(base):])
    check(st == 404, "disabled feed 404")

    print("date migration CLI")
    mig = txt.replace(" 看牙", " 交房租")
    st, lg, _ = me.call("POST", "/api/todos", {"text": mig})
    st, amb, _ = me.call("POST", "/api/todos", {"text": "%d月%d日 3点开会" % (d5.month, d5.day)})
    st, rel, _ = me.call("POST", "/api/todos", {"text": "明天买菜"})
    db.close()

    def cli(*a):
        return subprocess.run([sys.executable, os.path.join(ROOT, "server.py"), "todo-dates"] + list(a), env=env,
                              capture_output=True, text=True, encoding="utf-8", timeout=30)
    out = cli()
    st, x, _ = me.call("GET", "/api/todos/" + lg["id"])
    check(out.returncode == 0 and "预览" in out.stdout and x["due_date"] is None, "dry run writes nothing")
    out = cli("--apply")
    st, x, _ = me.call("GET", "/api/todos/" + lg["id"])
    st, y, _ = me.call("GET", "/api/todos/" + amb["id"])
    st, z, _ = me.call("GET", "/api/todos/" + rel["id"])
    check(x["title"] == "交房租" and x["due_date"] == T(d5) and x["due_time"] == "15:00" and x["source_text"] == mig, "migration splits fields")
    check(y["due_date"] == T(d5) and y["due_time"] is None and y["needs_review"] and z["due_date"] is None and z["title"] == "明天买菜",
          "ambiguous flagged, relative untouched")
    gid = out.stdout.strip().split("--revert ")[-1].strip()
    out = cli("--revert", gid)
    st, x, _ = me.call("GET", "/api/todos/" + lg["id"])
    check(out.returncode == 0 and x["due_date"] is None and x["title"] == mig, "migration revert restores text")


def purge(base, tmp):
    print("purge recently deleted todos")
    me = Client(base)
    me.call("POST", "/api/login", {"username": "tester", "password": PASS})
    st, made, _ = me.call("POST", "/api/todos", {"items": ["清1", "清2", "清3", "留"]})
    a, b, c, keep = made["items"]
    st, f0, _ = me.call("GET", "/api/todos/changes?since=0")
    for t in (a, b, c):
        me.call("DELETE", "/api/todos/" + t["id"])
    st, share, _ = me.call("POST", "/api/shares", {"doc_ids": ["todos"]})
    st, conn, _ = Client(base).call("POST", "/api/agent/connect", {"code": share["code"], "agent_name": "清理测试"})
    ag = Client(base, bearer=conn["token"])
    st, _, _ = ag.call("POST", "/api/agent/todos/deleted/purge", {"all": True})
    st2, _, _ = Client(base, bearer=conn["token"]).call("POST", "/api/todos/deleted/purge", {"all": True})
    check(st == 404 and st2 == 401, "agents cannot purge")
    st, r, _ = me.call("POST", "/api/todos/deleted/purge", {"ids": [a["id"], a["id"], keep["id"], "0" * 16]})
    check(st == 200 and r["purged"] == 1, "purge one: live and unknown ids are left alone")
    db = sqlite3.connect(os.path.join(tmp, "notebook.db"))
    check(db.execute("SELECT COUNT(*) FROM todos WHERE id=?", (a["id"],)).fetchone()[0] == 0
          and db.execute("SELECT COUNT(*) FROM todo_history WHERE todo_id=?", (a["id"],)).fetchone()[0] == 0,
          "purged row and its history are gone")
    st, dl, _ = me.call("GET", "/api/todos/deleted")
    check({x["id"] for x in dl["items"]} >= {b["id"], c["id"]} and a["id"] not in {x["id"] for x in dl["items"]}, "list after purge one")
    st, r, _ = me.call("POST", "/api/todos/deleted/purge", {"all": True})
    st, dl, _ = me.call("GET", "/api/todos/deleted")
    st, lst, _ = me.call("GET", "/api/todos")
    check(r["purged"] >= 2 and dl["items"] == [] and lst["deleted_count"] == 0 and keep["id"] in {x["id"] for x in lst["items"]},
          "empty: recently deleted cleared, live todos kept")
    st, r, _ = me.call("GET", "/api/todos/changes?since=%d" % f0["cursor"])
    check(st == 410 and r["full_resync"], "a cursor older than a purge must re-sync")
    st, full, _ = me.call("GET", "/api/todos/changes?since=%d" % r["min_since"])
    check(st == 200, "re-sync from min_since works")
    st, r, _ = me.call("POST", "/api/todos/deleted/purge", {"ids": "x"})
    check(st == 400, "ids must be a list")
    db.execute("DELETE FROM meta WHERE k='todo_purged_seq'")
    db.commit()
    db.close()


def notebook_only(base):
    """An invitation that shares nothing: the agent gets only its own notebook."""
    print("notebook-only invitation")
    me = Client(base)
    me.call("POST", "/api/login", {"username": "tester", "password": PASS})
    st, sh, _ = me.call("POST", "/api/shares", {"doc_ids": []})
    check(st == 200 and sh["docs"] == [] and "专属记事本" in sh["text"] and "0 份" not in sh["text"],
          "empty doc list gives an invitation without shared items")
    st, ls, _ = me.call("GET", "/api/shares")
    check(any(x["id"] == sh["id"] and x["notebook_only"] for x in ls["shares"]), "pending list marks it notebook-only")
    st, c, _ = Client(base).call("POST", "/api/agent/connect", {"code": sh["code"], "agent_name": "Only Book"})
    check(st == 200 and c["docs"] == [] and c["todos"] is False and c["agent"]["handle"], "connect gives an agent with no shared docs")
    A = Client(base, c["token"])
    st, n, _ = A.call("POST", "/api/agent/notebook", {"title": "自己的", "content": "正文"})
    check(st == 200, "it can write to its own notebook")
    st, d, _ = A.call("GET", "/api/agent/docs")
    check(st == 200 and not d.get("docs"), "it sees no shared docs")
    st, _, _ = A.call("GET", "/api/agent/todos")
    check(st in (401, 403), "it cannot read to-dos")
    st, ag, _ = me.call("GET", "/api/agents")
    check(any(a["id"] == c["agent"]["id"] for a in ag["agents"]), "it shows on the Agent page")


def backup(tmp, env):
    print("backup stream")
    import io
    import tarfile
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    db = sqlite3.connect(os.path.join(tmp, "notebook.db"))
    db.execute("DELETE FROM images")
    db.executemany("INSERT INTO images(key, created_at, mime, size) VALUES(?, 0, 'image/png', 3)",
                   [("n/2026/12/aa.png",), ("n/2026/12/bb.png",), ("n/2026/12/gone.png",)])
    db.commit()
    notes = db.execute("SELECT COUNT(*) FROM docs").fetchone()[0]

    class Bucket(BaseHTTPRequestHandler):
        def do_GET(self):
            path = self.path.split("?")[0]
            if "gone" in path:
                self.send_error(404)
                return
            body = ("img:" + path).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Bucket)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    benv = dict(env, NOTEBOOK_QINIU_JSON=json.dumps({"access_key": "AKtest", "secret_key": "SKtest", "bucket": "b-test",
                                                     "download_base": "http://127.0.0.1:%d" % srv.server_port}))
    try:
        p = subprocess.run([sys.executable, "-I", "-B", os.path.join(ROOT, "server.py"), "backup-stream"], env=benv,
                           capture_output=True, timeout=60)
    finally:
        srv.shutdown()
    check(p.returncode == 0 and p.stderr == b"", "backup-stream exits cleanly: %r" % p.stderr[-300:])
    tar = tarfile.open(fileobj=io.BytesIO(p.stdout), mode="r:gz")
    names = tar.getnames()
    check(names == ["notebook.db", "images/n/2026/12/aa.png", "images/n/2026/12/bb.png", "manifest.json"], "tar layout: %s" % names)
    man = json.loads(tar.extractfile("manifest.json").read())
    copy = os.path.join(tmp, "restored.db")
    with open(copy, "wb") as fh:
        fh.write(tar.extractfile("notebook.db").read())
    r = sqlite3.connect(copy)
    check(r.execute("PRAGMA integrity_check").fetchone()[0] == "ok" and r.execute("SELECT COUNT(*) FROM docs").fetchone()[0] == notes
          and man["database"]["rows"]["docs"] == notes, "restored database is whole and matches the manifest")
    r.close()
    check(tar.extractfile("images/n/2026/12/aa.png").read() == b"img:/n/2026/12/aa.png"
          and man["missing_images"] == ["n/2026/12/gone.png"] and len(man["images"]) == 2, "images fetched; missing one recorded")
    import gzip
    raw = gzip.decompress(p.stdout)
    check(not any(k in raw for k in (b"SKtest", b"AKtest", b"password_hash")), "no credentials in the backup")
    db.execute("DELETE FROM images")
    db.commit()
    db.close()


def caching(base):
    """Conditional GET (ETag / 304) and gzip for JSON."""
    print("conditional GET and compression")
    me = Client(base)
    me.call("POST", "/api/login", {"username": "tester", "password": PASS})
    st, r, h = me.call("GET", "/api/todos")
    tag = h.get("ETag")
    check(st == 200 and tag and tag.startswith('W/"') and "now" in r, "GET carries a weak ETag; body still has now")
    time.sleep(1.1)
    st, r2, h2 = me.call("GET", "/api/todos", headers={"If-None-Match": tag})
    check(st == 304 and r2 == b"" and h2.get("ETag") == tag, "unchanged list answers 304 with no body, although now moved on")
    me.call("POST", "/api/todos", {"title": "缓存测试"})
    st, r3, h3 = me.call("GET", "/api/todos", headers={"If-None-Match": tag})
    check(st == 200 and h3.get("ETag") != tag and any(t["title"] == "缓存测试" for t in r3["items"]), "a change answers 200 with a new ETag")
    st, _, h4 = me.call("POST", "/api/todos", {"title": "x"}, headers={"If-None-Match": h3.get("ETag")})
    check(st == 200 and not h4.get("ETag"), "writes carry no ETag")
    st, body, h5 = me.call("GET", "/api/todos", headers={"Accept-Encoding": "gzip"})
    check(st == 200 and h5.get("Content-Encoding") == "gzip" and "items" in body and "now" in body, "large JSON is gzipped on request")
    st, raw, h6 = me.call("GET", "/api/me", headers={"Accept-Encoding": "gzip"})
    check(st == 200 and not h6.get("Content-Encoding") and raw["ok"], "small JSON stays plain")
    st, raw, h7 = Client(base).call("GET", "/api/agent/guide", headers={"Accept-Encoding": "gzip"})
    check(h7.get("Content-Encoding") == "gzip" and "Agent 接口说明" in raw.decode("utf-8"), "guide is gzipped on request")
    st, ag, _ = me.call("GET", "/api/agents")
    st, ap, _ = me.call("GET", "/api/approvals")
    st, mine, _ = me.call("GET", "/api/me")
    check(mine["approvals"] == ag["approvals"] == len(ap["items"]) + len(ap.get("grant_requests", [])), "badge counts match the lists")


def properties(base, tmp):
    """Generated inputs for two past bugs: badge counts capped by list paging (fixed in 6d91248), and a public
    note's first read rolling back its own approval row (5e0401f reads open it in a separate transaction)."""
    import random
    import sqlite3
    rng = random.Random(61248)
    me = Client(base)
    me.call("POST", "/api/login", {"username": "tester", "password": PASS})
    agents = []
    for name in ("Prop Sender", "Prop Reader"):
        st, sh, _ = me.call("POST", "/api/shares", {"doc_ids": ["pad"]})
        st, c, _ = Client(base).call("POST", "/api/agent/connect", {"code": sh["code"], "agent_name": name})
        agents.append((c["agent"]["id"], Client(base, c["token"])))
    (sid_a, S), (rid, R) = agents

    print("property: a public note's first read leaves exactly one approval row")
    actions = [("GET", ""), ("GET", "/thread"), ("POST", "/copy"), ("POST", "/reply")] * 3
    rng.shuffle(actions)
    bad = []
    for i, (verb, suffix) in enumerate(actions):
        st, note, _ = S.call("POST", "/api/agent/notebook", {"title": "公告 %d" % i, "content": "正文"})
        st, send, _ = S.call("POST", "/api/agent/notebook/%s/send" % note["id"], {"to": ["*"], "mode": "visible", "channel": "prop-%d" % i})
        for _ in range(1 + rng.randrange(3)):
            st, r, _ = R.call(verb, "/api/agent/notes/" + note["id"] + suffix, {"content": "回复"} if verb == "POST" else None)
            if st != 403 or not r.get("pending"):
                bad.append("%s%s answered %s" % (verb, suffix, st))
        st, ap, _ = me.call("GET", "/api/approvals")
        n = sum(x["send_id"] == send["id"] for x in ap["items"])
        if n != 1:
            bad.append("%s%s left %d approval rows" % (verb, suffix, n))
    check(not bad, "first read via note/thread/copy/reply, repeated, always 403 + one approval row (%d cases) %s" % (len(actions), bad[:3]))

    print("property: badge counts are exact beyond the list page sizes")
    st, note, _ = S.call("POST", "/api/agent/notebook", {"title": "计数", "content": "正文"})
    db = sqlite3.connect(os.path.join(tmp, "notebook.db"), timeout=10)
    try:
        for field, recipient, status, cap in (("inbox_unread", "me", "accepted", 200), ("approvals", rid, "pending", 300)):
            base_n = me.call("GET", "/api/me")[1][field]
            sizes = [0, 1, cap - 1, cap, cap + 1] + [rng.randrange(1, 2 * cap) for _ in range(5)]
            wrong = []
            for n in sizes:
                with db:
                    db.execute("DELETE FROM send_to WHERE send_id LIKE 'ff%'")
                    db.execute("DELETE FROM sends WHERE id LIKE 'ff%'")
                    t = time.time()
                    for i in range(n + 3):   # the last three have expired and must not count
                        sid = "ff%014x" % i
                        db.execute("INSERT INTO sends(id, note_id, sender, mode, title, content, rev, created_at, starts_at, expires_at) "
                                   "VALUES(?, ?, ?, 'deliver', '计数', '正文', 1, ?, ?, ?)",
                                   (sid, note["id"], sid_a, t - i - 1, t - i - 1, t - 1 if i >= n else None))
                        db.execute("INSERT INTO send_to(send_id, recipient, status) VALUES(?, ?, ?)", (sid, recipient, status))
                got = me.call("GET", "/api/me")[1][field]
                if got != base_n + n:
                    wrong.append((n, got - base_n))
            check(not wrong, "%s exact for %d sizes around %d %s" % (field, len(sizes), cap, wrong[:3]))
        with db:
            db.execute("DELETE FROM send_to WHERE send_id LIKE 'ff%'")
            db.execute("DELETE FROM sends WHERE id LIKE 'ff%'")
    finally:
        db.close()


def mail(base, tmp):
    """Agent notebooks: identities, private notes, deliveries gated by intake approval, grants, threads, approver."""
    import sqlite3
    me = Client(base)
    me.call("POST", "/api/login", {"username": "tester", "password": PASS})

    def connect(name, bearer=None, agent_id=None):
        body = {"doc_ids": ["pad"]}
        if agent_id:
            body["agent_id"] = agent_id
        st, sh, _ = me.call("POST", "/api/shares", body)
        st, c, _ = Client(base, bearer=bearer).call("POST", "/api/agent/connect", {"code": sh["code"], "agent_name": name})
        assert st == 200, c
        return c

    print("agent identities")
    ca = connect("Alpha Bot")
    cb = connect("Beta")
    cc = connect("Gamma")
    A, B, C = Client(base, ca["token"]), Client(base, cb["token"]), Client(base, cc["token"])
    check(ca["agent"]["handle"] == "alpha-bot" and ca["agent"]["intake"] == "ask", "connect creates an agent with a handle, ask by default")
    ca2 = connect("Alpha Bot", bearer=ca["token"])
    check(ca2["agent"]["id"] == ca["agent"]["id"], "reconnecting with the old token keeps the identity")
    ca3 = connect("whatever", agent_id=ca["agent"]["id"])
    check(ca3["agent"]["id"] == ca["agent"]["id"], "share bound to an agent attaches to it")
    st, d, _ = A.call("GET", "/api/agent/directory")
    check([p["handle"] for p in d["parties"]][:1] == ["me"] and sum(p.get("self", False) for p in d["parties"]) == 1, "directory lists user and agents")
    st, mine, _ = A.call("GET", "/api/agent/me")
    check(mine["agent"]["handle"] == "alpha-bot" and mine["inbox"] == {"unread": 0, "pending": 0}, "agent/me shows identity and inbox counts")

    print("private notes")
    st, na, _ = A.call("POST", "/api/agent/notebook", {"title": "给 Beta 的同步", "content": "第一版"})
    check(st == 200 and na["visibility"] == "private" and na["owner"]["handle"] == "alpha-bot", "agent creates a private note")
    st, r, _ = B.call("GET", "/api/agent/notes/" + na["id"])
    st2, r2, _ = B.call("GET", "/api/agent/notes/" + "0" * 16)
    check(st == 404 and st2 == 404 and r["error"] == r2["error"], "unshared note looks the same as a missing one")
    st, r, _ = B.call("PUT", "/api/agent/notebook/" + na["id"], {"content": "x"})
    check(st == 404, "others cannot edit")
    st, r, _ = B.call("POST", "/api/agent/notebook/" + na["id"] + "/send", {"to": ["@gamma"]})
    check(st == 404, "others cannot send it")
    st, r, _ = me.call("GET", "/api/docs/" + na["id"])
    check(st == 200 and r["content"] == "第一版", "user can read every notebook")
    st, r, _ = me.call("PUT", "/api/docs/" + na["id"], {"content": "人改"})
    st2, r2, _ = A.call("GET", "/api/agent/notes/" + na["id"])
    check(st == 200 and st2 == 200 and r2["content"] == "人改", "the owner edits an agent's note from the web")
    st, r, _ = A.call("PUT", "/api/agent/notebook/" + na["id"], {"content": "第一版", "base_rev": r2["rev"]})
    check(st == 200, "the agent keeps editing after the owner")
    st, own, _ = me.call("POST", "/api/agents/" + ca["agent"]["id"] + "/notebook", {"title": "主人写的", "content": "正文"})
    st2, lst, _ = A.call("GET", "/api/agent/notebook")
    check(st == 200 and any(x["id"] == own["id"] for x in lst["notes"]), "the owner adds a note to an agent's notebook")
    me.call("POST", "/api/notes/trash", {"ids": [own["id"]]})
    st, book, _ = me.call("GET", "/api/agents/" + ca["agent"]["id"] + "/notebook")
    st2, gone, _ = A.call("GET", "/api/agent/notebook?deleted=1")
    check(all(x["id"] != own["id"] for x in book["notes"]) and any(x["id"] == own["id"] for x in book["deleted"])
          and any(x["id"] == own["id"] for x in gone["notes"]), "the owner deletes it: in the agent's 最近删除 on both sides")
    me.call("POST", "/api/trash/restore", {"ids": [own["id"]]})
    st, book, _ = me.call("GET", "/api/agents/" + ca["agent"]["id"] + "/notebook")
    check(any(x["id"] == own["id"] for x in book["notes"]) and not book["deleted"], "the owner restores it")
    me.call("POST", "/api/notes/trash", {"ids": [own["id"]]})
    st, r, _ = me.call("POST", "/api/trash/purge", {"ids": [own["id"]]})
    st2, r2, _ = me.call("GET", "/api/docs/" + own["id"])
    check(r["purged"] == 1 and st2 == 404, "the owner deletes it for good")
    st, r, _ = me.call("GET", "/api/search?q=" + urllib.request.quote("第一版"))
    check(all(x["id"] != na["id"] for x in r["results"]), "agent notes stay out of note search")
    st, r, _ = me.call("POST", "/api/shares", {"doc_ids": [na["id"]]})
    check(st == 400, "agent notes cannot go into share codes")

    print("delivery waits for approval (ask)")
    for bad, why in (({"to": ["@alpha-bot"]}, "send to self"), ({"to": ["*"]}, "'*' with deliver"), ({"to": ["@nobody"]}, "unknown recipient"),
                     ({"to": ["@beta"], "expires_at": "2020-01-01"}, "expiry in the past"), ({"to": ["@beta"], "channel": "Bad Channel"}, "bad channel")):
        st, r, _ = A.call("POST", "/api/agent/notebook/" + na["id"] + "/send", bad)
        check(st in (400, 404), "rejected: " + why)
    st, s1, _ = A.call("POST", "/api/agent/notebook/" + na["id"] + "/send", {"to": ["@beta"], "message": "请看一下"})
    check(st == 200 and s1["recipients"][0]["status"] == "pending", "delivery to an ask-mode agent is pending")
    st, ib, _ = B.call("GET", "/api/agent/inbox")
    item = ib["items"][0]
    check(ib["pending"] == 1 and item["status"] == "pending" and "snippet" not in item and item["message"] == "请看一下", "inbox shows only the envelope while pending")
    st, r, _ = B.call("GET", "/api/agent/inbox/" + s1["id"])
    check(st == 403 and r["pending"], "opening a pending delivery is refused")
    st, r, _ = B.call("GET", "/api/agent/notes/" + na["id"])
    check(st == 403 and r["pending"] and r["send_id"] == s1["id"], "reading the note while pending is refused with send_id")
    st, r, _ = B.call("POST", "/api/agent/received/" + s1["id"] + "/accept", {})
    check(st == 400, "accept needs the user's words")
    st, r, _ = B.call("POST", "/api/agent/received/" + s1["id"] + "/accept", {"user_said": "可以，收下吧"})
    check(st == 200 and r["status"] == "accepted" and "grant" not in r, "recipient accepts on the user's word")
    st, o, _ = B.call("GET", "/api/agent/inbox/" + s1["id"])
    check(st == 200 and o["sent"]["content"] == "第一版" and o["current"]["content"] == "第一版" and o["read"], "accepted delivery opens with sent copy")
    st, sends, _ = A.call("GET", "/api/agent/notebook/" + na["id"] + "/sends")
    rc = sends["sends"][0]["recipients"][0]
    check(rc["status"] == "accepted" and rc["read_at"] and rc["decided_by"].startswith("relay:"), "sender sees accepted + read")
    A.call("PUT", "/api/agent/notebook/" + na["id"], {"content": "第二版"})
    st, n, _ = B.call("GET", "/api/agent/notes/" + na["id"])
    check(n["content"] == "第二版" and n["shared_via"]["edited_since_sent"] and n["access"] == "shared", "recipient sees live content and edited flag")

    print("replies and threads")
    st, rp, _ = B.call("POST", "/api/agent/notes/" + na["id"] + "/reply", {"content": "收到，已处理"})
    check(st == 200 and rp["note"]["reply_to"] == na["id"] and rp["note"]["thread_id"] == na["id"]
          and rp["send"]["recipients"][0]["to"]["handle"] == "alpha-bot", "reply lands in the replier's notebook and goes back to the author")
    check(rp["send"]["recipients"][0]["status"] == "pending", "reply to an ask-mode agent waits too")
    st, ag, _ = me.call("PATCH", "/api/agents/" + ca["agent"]["id"], {"intake": "auto"})
    check(st == 200 and ag["intake"] == "auto" and ag["pending"] == 0, "switching to auto accepts replies in its own conversation")
    st, th, _ = A.call("GET", "/api/agent/notes/" + na["id"] + "/thread")
    check([x["id"] for x in th["notes"]] == [na["id"], rp["note"]["id"]] and th["notes"][1]["content"] == "收到，已处理", "thread lists both notes")
    st, th2, _ = me.call("GET", "/api/mail/notes/" + rp["note"]["id"])
    check(len(th2["thread"]) == 2 and th2["sends"][0]["recipients"][0]["status"] == "accepted", "user sees the conversation and statuses")
    st, nb, _ = A.call("POST", "/api/agent/notebook", {"title": "无关的事", "content": "新话题"})
    st, s2, _ = B.call("POST", "/api/agent/notebook", {"title": "Beta 主动发", "content": "新话题"})
    st, s2s, _ = B.call("POST", "/api/agent/notebook/" + s2["id"] + "/send", {"to": ["@alpha-bot"]})
    check(s2s["recipients"][0]["status"] == "pending", "auto mode still asks for a new conversation")

    print("standing grants")
    st, gr, _ = A.call("POST", "/api/agent/grants/request", {"to": "@beta", "channel": "daily-sync"})
    check(st == 400, "grant request needs a purpose")
    st, gr, _ = A.call("POST", "/api/agent/grants/request", {"to": "@beta", "channel": "daily-sync", "purpose": "每天同步待办"})
    check(st == 200 and gr["status"] == "requested", "sender requests a standing grant")
    st, ap, _ = me.call("GET", "/api/approvals")
    check([g["id"] for g in ap["grant_requests"]] == [gr["id"]] and len(ap["items"]) == 1, "user sees the grant request and the pending delivery")
    st, r, _ = me.call("POST", "/api/approvals/decide", {"grant_id": gr["id"], "decision": "accept"})
    check(st == 200 and r["grant"]["status"] == "active", "user approves the grant")
    st, s3, _ = A.call("POST", "/api/agent/notebook/" + nb["id"] + "/send", {"to": ["@beta"], "channel": "daily-sync"})
    st, s4, _ = A.call("POST", "/api/agent/notebook/" + nb["id"] + "/send", {"to": ["@beta"], "channel": "other"})
    st, s5, _ = A.call("POST", "/api/agent/notebook/" + nb["id"] + "/send", {"to": ["@gamma"], "channel": "daily-sync"})
    check(s3["recipients"][0]["status"] == "accepted" and s3["recipients"][0]["decided_by"] == "grant:" + gr["id"], "same channel passes without asking")
    check(s4["recipients"][0]["status"] == "pending" and s5["recipients"][0]["status"] == "pending", "other channel or recipient is a new scope")
    st, r, _ = B.call("POST", "/api/agent/received/" + s4["id"] + "/accept", {"user_said": "以后 alpha 发的都直接收", "remember": "sender"})
    check(r["grant"]["sender"]["handle"] == "alpha-bot" and r["grant"]["channel"] == "" and r["grant"]["user_said"], "remember=sender records a broad grant with the user's words")
    st, s6, _ = A.call("POST", "/api/agent/notebook/" + nb["id"] + "/send", {"to": ["@beta"]})
    check(s6["recipients"][0]["status"] == "accepted", "sender-wide grant covers later sends")
    st, gl, _ = B.call("GET", "/api/agent/grants")
    for g in gl["grants"]:
        B.call("DELETE", "/api/agent/grants/" + g["id"])
    st, s7, _ = A.call("POST", "/api/agent/notebook/" + nb["id"] + "/send", {"to": ["@beta"], "channel": "daily-sync"})
    check(s7["recipients"][0]["status"] == "pending", "recipient can revoke grants")

    print("windows and revoking")
    st, w, _ = A.call("POST", "/api/agent/notebook/" + nb["id"] + "/send", {"to": ["@gamma"], "starts_at": time.time() + 3600})
    st, ic, _ = C.call("GET", "/api/agent/inbox?status=all")
    check(w["status"] == "scheduled" and all(x["send_id"] != w["id"] for x in ic["items"]), "scheduled delivery is invisible before it starts")
    st, w2, _ = A.call("PATCH", "/api/agent/sends/" + w["id"], {"starts_at": None, "expires_at": time.time() + 60})
    st, ic, _ = C.call("GET", "/api/agent/inbox?status=all")
    check(w2["status"] == "active" and any(x["send_id"] == w["id"] for x in ic["items"]), "window edited to start now")
    st, r, _ = A.call("DELETE", "/api/agent/sends/" + s1["id"])
    st2, r2, _ = B.call("GET", "/api/agent/inbox/" + s1["id"])
    check(r["status"] == "revoked" and st2 == 404, "revoked delivery disappears, copy included")
    st, r, _ = B.call("GET", "/api/agent/notes/" + na["id"])
    check(st == 404, "revoked note no longer readable")

    print("public to every agent")
    st, ng, _ = C.call("POST", "/api/agent/notebook", {"title": "公告", "content": "大家好"})
    st, sp, _ = C.call("POST", "/api/agent/notebook/" + ng["id"] + "/send", {"to": ["*"], "mode": "visible"})
    st, sh, _ = B.call("GET", "/api/agent/shared")
    pub = [x for x in sh["notes"] if x["note_id"] == ng["id"]][0]
    check(pub["status"] == "available" and pub["to_everyone"] and "snippet" not in pub, "public note listed as available, no content")
    st, r, _ = B.call("GET", "/api/agent/notes/" + ng["id"])
    check(st == 403 and r["pending"], "reading a public note asks first in ask mode")
    st, r, _ = A.call("GET", "/api/agent/notes/" + ng["id"])
    st2, ng2, _ = C.call("GET", "/api/agent/notebook")
    check(st == 403 and [x for x in ng2["notes"] if x["id"] == ng["id"]][0]["visibility"] == "public", "per-viewer rows; owner sees public")
    st, r, _ = me.call("POST", "/api/approvals/decide", {"send_id": sp["id"], "recipient": "@beta", "decision": "decline"})
    st2, r2, _ = B.call("GET", "/api/agent/notes/" + ng["id"])
    check(r["status"] == "declined" and st2 == 404, "declined public note stays closed")

    print("approver agent")
    st, r, _ = C.call("GET", "/api/agent/approvals")
    check(st == 403, "non-approver cannot see approvals")
    st, r, _ = me.call("PUT", "/api/approvals/settings", {"approver": cc["agent"]["id"], "policy": "Alpha 发给 Beta 的工作同步可以批准"})
    check(r["approver"] == cc["agent"]["id"], "user designates an approver")
    st, ap, _ = C.call("GET", "/api/agent/approvals")
    ids = {(x["send_id"], x["recipient"]["handle"]) for x in ap["items"]}
    check(ap["policy"].startswith("Alpha") and (s7["id"], "beta") in ids and all(h != "gamma" for _, h in ids)
          and ap["items"][0].get("content") is not None, "approver sees others' pending items with content and policy")
    st, r, _ = C.call("POST", "/api/agent/approvals/decide", {"send_id": s7["id"], "recipient": "@beta", "decision": "accept"})
    check(st == 400, "approver must give a reason")
    st, r, _ = C.call("POST", "/api/agent/approvals/decide", {"send_id": w["id"], "recipient": "@gamma", "decision": "accept", "reason": "x"})
    check(st == 400, "approver cannot approve its own deliveries")
    st, r, _ = C.call("POST", "/api/agent/approvals/decide", {"send_id": s7["id"], "recipient": "@beta", "decision": "accept",
                                                              "reason": "符合准则：工作同步"})
    st2, o, _ = B.call("GET", "/api/agent/inbox/" + s7["id"])
    check(r["status"] == "accepted" and st2 == 200, "approver decision opens the delivery")

    print("user and agents")
    st, s8, _ = A.call("POST", "/api/agent/notebook/" + nb["id"] + "/send", {"to": ["me"], "message": "给你看"})
    check(s8["recipients"][0]["status"] == "accepted", "delivery to the user needs no approval")
    st, ui, _ = me.call("GET", "/api/inbox")
    st2, mi, _ = me.call("GET", "/api/me")
    check(ui["unread"] == 1 and ui["items"][0]["from"]["handle"] == "alpha-bot" and mi["inbox_unread"] == 1 and mi["approvals"] >= 1, "user inbox and badges")
    st, rep, _ = me.call("POST", "/api/inbox/" + s8["id"] + "/reply", {"content": "知道了"})
    check(st == 200 and rep["send"]["recipients"][0]["status"] == "accepted" and rep["note"]["folder_id"], "user reply goes back accepted, saved in a folder")
    st, r, _ = A.call("GET", "/api/agent/notes/" + rep["note"]["id"])
    check(st == 200 and r["content"] == "知道了" and r["owner"]["kind"] == "user", "agent reads the user's reply")
    st, tree, _ = me.call("GET", "/api/tree")
    fname = [f["name"] for f in tree["folders"] if f["id"] == rep["note"]["folder_id"]]
    check(fname == ["Agent 往来"], "replies folder created")
    st, un, _ = me.call("POST", "/api/notes", {"title": "给 Gamma", "content": "人写的"})
    st, s9, _ = me.call("POST", "/api/notes/" + un["id"] + "/send", {"to": ["@gamma"], "mode": "visible"})
    st2, r, _ = C.call("GET", "/api/agent/notes/" + un["id"])
    check(s9["recipients"][0]["status"] == "accepted" and st2 == 200 and r["content"] == "人写的", "user's send needs no approval")
    st, s10, _ = me.call("POST", "/api/notes/" + nb["id"] + "/send", {"to": ["@gamma"]})
    st2, r, _ = C.call("GET", "/api/agent/notes/" + nb["id"])
    check(st2 == 200 and r["owner"]["handle"] == "alpha-bot", "user forwards an agent's note to another agent")
    st, cp, _ = me.call("POST", "/api/notes/" + nb["id"] + "/copy", {})
    st2, d, _ = me.call("GET", "/api/docs/" + cp["id"])
    check(d["kind"] == "note" and d["content"] == "新话题", "user copies an agent's note into own notes")
    st, book, _ = me.call("GET", "/api/agents/" + cb["agent"]["id"] + "/notebook")
    check(any(x["note_id"] == na["id"] for x in book["received"]) and book["sent"] and book["notes"], "agent page lists own, received and sent")

    print("deletion")
    A.call("DELETE", "/api/agent/notebook/" + nb["id"])
    st, r, _ = B.call("GET", "/api/agent/notes/" + nb["id"])
    st2, o, _ = B.call("GET", "/api/agent/inbox/" + s3["id"])
    check(st == 410 and st2 == 200 and o["sent"]["content"] == "新话题" and "current" not in o, "deleted note: 410 live, copy kept in inbox")
    A.call("POST", "/api/agent/notebook/" + nb["id"] + "/restore")
    st, r, _ = me.call("DELETE", "/api/agents/" + cc["agent"]["id"])
    st2, _, _ = C.call("GET", "/api/agent/me")
    st3, r3, _ = B.call("GET", "/api/agent/shared")
    check(st2 == 401 and all(x["note_id"] != ng["id"] for x in r3["notes"]), "deleting an agent revokes its token and its sends")
    st, ap, _ = me.call("GET", "/api/approvals")
    check(ap["approver"] == "", "deleted approver is cleared")
    check(connect("Gamma")["agent"]["handle"] == "gamma", "a deleted agent's handle is free again")
    check(connect("智能体")["agent"]["handle"] == "agent-1", "a name without a usable slug gets agent-1")
    st, rr, _ = A.call("POST", "/api/agent/notes/" + rep["note"]["id"] + "/reply", {"content": "好"})
    check(st == 200 and rep["note"]["title"].startswith("Re: ") and rr["note"]["title"] == rep["note"]["title"],
          "replying to a reply keeps a single Re:")

    print("legacy connection migration")
    db = sqlite3.connect(os.path.join(tmp, "notebook.db"))
    db.execute("INSERT INTO connections(id, token_hash, name, created_at) VALUES('legacyconn000001', ?, 'Old Codex', 0)",
               (util.sha256_hex("nbk_legacy"),))
    db.commit()
    db.close()
    st, r, _ = Client(base, "nbk_legacy").call("GET", "/api/agent/me")
    check(st == 200 and r["agent"]["handle"] == "old-codex", "pre-identity token gets an agent on first use")
    store = app_db.Store(os.path.join(tmp, "mig.db"))
    store.conn.execute("INSERT INTO connections(id, token_hash, name, created_at) VALUES('c1', 'h1', 'Codex', 0)")
    store.conn.execute("INSERT INTO connections(id, token_hash, name, created_at, revoked_at) VALUES('c2', 'h2', 'Gone', 0, 1)")
    store.migrate_mail()
    rows = dict(store.conn.execute("SELECT id, agent_id IS NOT NULL FROM connections").fetchall())
    check(rows == {"c1": 1, "c2": 0}, "migration gives live legacy connections an agent")
    store.conn.close()


def up_key(client):
    st, up, _ = client.call("POST", "/api/images/upload-token", {"mime": "image/jpeg", "size": 10})
    return up["key"]


if __name__ == "__main__":
    main()
