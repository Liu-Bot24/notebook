"""Entry point: CLI commands and the server loop."""

import datetime
import getpass
import json
import logging
import os
import sys
import socket
import threading
from http.server import ThreadingHTTPServer

from .config import site
from .config import AUTH_FILE, DATA_DIR, LISTEN_HOST, LISTEN_PORT, STATIC_DIR, SYSTEM_ACTOR
from .util import hash_password, load_json_file, log
from .db import Store
from . import state
from .preferences import initialize
from .web import Handler, compute_static_version
from .dates import site_now
from .todo_text import parse_date_text
from .todos import todo_group, todo_revert, todo_set
from .maintenance import maintenance_loop
from . import settings_api, human_api, todo_api, images, agent_api, mail_api  # noqa: F401  (registers routes, in this order)


def cli_todo_dates(store, args):
    """python server.py todo-dates [--apply] | --revert <group_id>"""
    if "--revert" in args:
        gid = args[args.index("--revert") + 1] if args.index("--revert") + 1 < len(args) else ""
        with store.tx() as db:
            entries = db.execute("SELECT * FROM todo_history WHERE group_id=? ORDER BY id", (gid,)).fetchall()
            if not entries:
                print("没有这个迁移批次：%s" % gid)
                return 1
            results = todo_revert(db, SYSTEM_ACTOR, entries, todo_group())
        for x in results:
            print(json.dumps({k: x[k] for k in ("id", "ok", "status", "error") if k in x}, ensure_ascii=False))
        return 0
    apply = "--apply" in args
    group = "migrate-" + site_now().strftime("%Y%m%d%H%M%S")
    n_set = n_skip = 0
    with store.tx() as db:
        for r in db.execute("SELECT * FROM todos WHERE deleted_at IS NULL AND due_date IS NULL ORDER BY position").fetchall():
            p = parse_date_text(r["text"], datetime.datetime.fromtimestamp(r["created_at"], site().zone).date())
            out = {"id": r["id"], "text": r["text"]}
            if not p.get("due_date"):
                n_skip += 1
                out.update(action="skip", reason=p["reason"])
            else:
                n_set += 1
                out.update(action="set", title=p["title"], due_date=p["due_date"], due_time=p["due_time"],
                           review_note=p["review_note"])
                if apply:
                    changes = {"text": p["title"], "due_date": p["due_date"], "due_time": p["due_time"],
                               "alert_minutes": site().default_alert(p["due_time"]), "source_text": r["source_text"] or r["text"]}
                    if p["review_note"]:
                        changes.update(needs_review=1, review_note=p["review_note"])
                    todo_set(db, r, changes, SYSTEM_ACTOR, "migrate", group)
            print(json.dumps(out, ensure_ascii=False))
    print("%s：拆出日期 %d 条，未动 %d 条%s" % ("已执行" if apply else "预览（未写入）", n_set, n_skip,
          "；回退：python server.py todo-dates --revert %s" % group if apply and n_set else ""))
    return 0


# ---------------------------------------------------------------- main



def init_account():
    if os.path.exists(AUTH_FILE):
        sys.exit("登录配置已存在，未覆盖")
    user = input("用户名：").strip()
    password = getpass.getpass("密码（至少 12 个字符）：")
    if not user or len(password) < 12 or password != getpass.getpass("再次输入密码："):
        sys.exit("用户名为空、密码过短或两次输入不一致")
    os.makedirs(os.path.dirname(os.path.abspath(AUTH_FILE)), mode=0o700, exist_ok=True)
    with os.fdopen(os.open(AUTH_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
        json.dump({"username": user, "password_hash": hash_password(password)}, f)
    print("登录配置已创建")


def health_url():
    host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(LISTEN_HOST, LISTEN_HOST)
    return "http://%s:%d/healthz" % ("[" + host + "]" if ":" in host else host, LISTEN_PORT)


class NotebookServer(ThreadingHTTPServer):
    address_family = socket.AF_INET6 if ":" in LISTEN_HOST else socket.AF_INET


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "install-paths":
        if not os.getenv("NOTEBOOK_DATA_DIR"):
            sys.exit("服务配置文件需要指定 NOTEBOOK_DATA_DIR")
        print(DATA_DIR, os.getenv("NOTEBOOK_IMAGE_DIR") or os.path.join(DATA_DIR, "images"), AUTH_FILE, sep="\n")
        return
    if len(sys.argv) > 1 and sys.argv[1] == "init":
        return init_account()
    if len(sys.argv) > 1 and sys.argv[1] == "check-config":
        initialize().storage.check_existing()
        auth = load_json_file(AUTH_FILE)
        if not auth.get("username") or not auth.get("password_hash", "").startswith("pbkdf2_sha256$"):
            sys.exit("登录配置无效")
        print(health_url())
        return
    if len(sys.argv) > 1 and sys.argv[1] == "make-auth":
        cfg = json.loads(sys.stdin.read())
        sys.stdout.write(json.dumps({"username": cfg["username"], "password_hash": hash_password(cfg["password"])}))
        return
    if len(sys.argv) > 1 and sys.argv[1] == "backup-stream":
        from .backup import main as backup_main
        backup_main()
        return
    if len(sys.argv) > 1 and sys.argv[1] == "todo-dates":
        initialize()
        state.STORE = Store(os.path.join(DATA_DIR, "notebook.db"))
        sys.exit(cli_todo_dates(state.STORE, sys.argv[2:]))
    if len(sys.argv) > 1:
        sys.exit("用法: python server.py [init|make-auth|check-config|todo-dates|backup-stream]")
    if not os.path.isfile(AUTH_FILE):
        sys.exit("缺少登录配置，请先执行 python server.py init")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stderr)
    initialize()
    os.makedirs(DATA_DIR, mode=0o700, exist_ok=True)
    state.STORE = Store(os.path.join(DATA_DIR, "notebook.db"))
    state.STATIC_VERSION = compute_static_version()
    with open(os.path.join(STATIC_DIR, "index.html"), "rb") as fh:
        state.INDEX_HTML = fh.read().replace(b"__V__", state.STATIC_VERSION.encode("ascii"))
    server = NotebookServer((LISTEN_HOST, LISTEN_PORT), Handler)
    threading.Thread(target=maintenance_loop, args=(state.STORE,), daemon=True).start()
    server.daemon_threads = True
    log.info("notebook listening on %s:%d (public %s, images %s)", LISTEN_HOST, LISTEN_PORT, site().public_url,
             site().storage.active)
    server.serve_forever()


if __name__ == "__main__":
    main()
