"""Human API: login, tree, notes, folders, shares, connections."""

import hmac
import json
import secrets

from .config import site
from .config import AUTH_FILE, CODE_ALPHABET, HUMAN, PAD_ID, TODO_ITEM, TODO_SCOPE
from .util import ApiError, id_list, load_json_file, log, new_id, now, sha256_hex, verify_password
from .agents import ME
from . import state
from .docs import (
    create_note, doc_public, doc_row, folder_descendants, new_position, purge_docs,
    restore_version, snapshot, snippet, version_public, version_row, versions_of, write_doc)
from .shares import LOGIN_LIMIT, format_code
from .guide import share_text
from .web import route
from .todos import has_todo_scope
from .mail import check_agent_capacity, agent_by_id, grant_requests, inbox_rows, party, pending_rows


# ---------------------------------------------------------------- human API

@route("POST", "/api/login", auth=None)
def r_login(req, body):
    ip = req.client_ip()
    if LOGIN_LIMIT.blocked(ip):
        raise ApiError(429, "尝试次数过多，请稍后再试")
    try:
        cfg = load_json_file(AUTH_FILE)
    except Exception:
        log.error("登录配置不可用：%s", AUTH_FILE)
        raise ApiError(500, "登录配置不可用")
    username = str(body.get("username") or "")
    password = str(body.get("password") or "")
    ok_user = hmac.compare_digest(username.encode("utf-8"), str(cfg.get("username", "")).encode("utf-8"))
    ok_pw = verify_password(password, cfg.get("password_hash", ""))
    if not (ok_user and ok_pw):
        LOGIN_LIMIT.fail(ip)
        raise ApiError(401, "账号或密码不正确")
    token = secrets.token_urlsafe(32)
    t = now()
    with state.STORE.tx() as db:
        db.execute("INSERT INTO sessions(token_hash, created_at, expires_at, last_seen, user_agent) VALUES(?,?,?,?,?)",
                   (sha256_hex(token), t, t + site().rules.session_days * 86400, t, (req.headers.get("User-Agent") or "")[:200]))
    req.send_json(200, {"ok": True}, [("Set-Cookie", req.cookie_header(token, site().rules.session_days * 86400))])


@route("POST", "/api/logout", auth="human")
def r_logout(req, body):
    with state.STORE.tx() as db:
        db.execute("DELETE FROM sessions WHERE token_hash=?", (req.session["hash"],))
    req.send_json(200, {"ok": True}, [("Set-Cookie", req.cookie_header("", 0))])


# Keep the frequently polled session summary small. The settings dialog loads
# the complete schema on demand, including server-only retention policies.
EDITOR_RULES = ("cache_entries", "toast_ms", "error_ms", "timed_default", "day_default",
                "handle_chars", "channel_chars", "agent_chars", "badge_seconds", "folder_chars", "image_mib", "max_alert",
                "message_chars", "notes_chars", "policy_chars", "poll_seconds", "save_ms",
                "share_minutes", "title_chars", "todo_chars", "trash_days", "tree_seconds",
                "snippet_chars", "search_ms", "retry_ms", "pending_ms", "upcoming_days", "repeat_interval")


@route("GET", "/api/me")
def r_me(req, body):
    with state.STORE.tx() as db:
        n = db.execute("SELECT COUNT(*) AS n FROM todos WHERE deleted_at IS NULL AND done_at IS NULL").fetchone()["n"]
        approvals = pending_rows(db, count=True) + len(grant_requests(db))
        unread = inbox_rows(db, ME, "unread", count=True)
    return {"ok": True, "title": site().title, "rules": {k: getattr(site().rules, k) for k in EDITOR_RULES},
            "workdays": site().workdays, "quick_days": site().quick_days,
            "timed_alerts": site().timed_alerts, "day_alerts": site().day_alerts, "delivery_days": site().delivery_days,
            "public_url": site().public_url, "source_labels": dict(site().source_labels),
            "timezone": site().timezone, "allday_time": site().allday_time, "image_sources": site().image_sources,
            "images": site().storage.writer is not None, "todo_open": n,
            "approvals": approvals, "inbox_unread": unread}


@route("GET", "/api/tree")
def r_tree(req, body):
    with state.STORE.tx() as db:
        pad = doc_row(db, PAD_ID)
        folders = [dict(r) for r in db.execute("SELECT id, parent_id, name, position FROM folders ORDER BY position, created_at")]
        notes = []
        for r in db.execute("SELECT id, kind, folder_id, title, substr(content, 1, ?) AS content, rev, position, "
                            "created_at, updated_at, editor, editor_name, deleted_at FROM docs "
                            "WHERE kind='note' AND deleted_at IS NULL ORDER BY position, created_at DESC",
                            (max(400, site().rules.snippet_chars * 2),)):
            d = doc_public(r, full=False)
            del d["length"]
            notes.append(d)
        trash = db.execute("SELECT COUNT(*) AS n FROM docs WHERE kind='note' AND deleted_at IS NOT NULL").fetchone()["n"]
    return {"pad": doc_public(pad, full=False), "folders": folders, "notes": notes, "trash_count": trash}


@route("GET", "/api/search")
def r_search(req, body):
    q = (req.query.get("q") or [""])[0].strip()
    if not q:
        return {"results": []}
    like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    out = []
    with state.STORE.tx() as db:
        for r in db.execute("SELECT * FROM docs WHERE deleted_at IS NULL AND kind<>'agent' AND (title LIKE ? ESCAPE '\\' OR content LIKE ? ESCAPE '\\') "
                            "ORDER BY kind='pad' DESC, updated_at DESC LIMIT ?", (like, like, site().rules.search_results)):
            d = doc_public(r, full=False)
            idx = r["content"].lower().find(q.lower())
            if idx >= 0:
                start = max(0, idx - site().rules.search_before)
                d["snippet"] = ("…" if start else "") + snippet(r["content"][start:idx + site().rules.snippet_chars],
                                                                       site().rules.search_before + site().rules.snippet_chars)
            out.append(d)
    return {"results": out}


@route("GET", "/api/docs/(?P<doc_id>[A-Za-z0-9_-]+)")
def r_get_doc(req, body, doc_id):
    with state.STORE.tx() as db:
        r = doc_row(db, doc_id, include_deleted=True)
        return doc_public(r, full=(req.query.get("meta") or ["0"])[0] != "1")


@route("PUT", "/api/docs/(?P<doc_id>[A-Za-z0-9_-]+)")
def r_put_doc(req, body, doc_id):
    with state.STORE.tx() as db:
        r = doc_row(db, doc_id)
        r, vid = write_doc(db, r, body.get("title"), body.get("content"), HUMAN, site().owner_name, body.get("base_rev"))
        d = doc_public(r, full=False)
        d["snapshot_id"] = vid
        return d


@route("POST", "/api/docs/(?P<doc_id>[A-Za-z0-9_-]+)/snapshot")
def r_snapshot(req, body, doc_id):
    with state.STORE.tx() as db:
        r = doc_row(db, doc_id)
        vid = snapshot(db, r, str(body.get("reason") or "手动备份")[:site().rules.reason_chars])
        return {"snapshot_id": vid}


@route("GET", "/api/docs/(?P<doc_id>[A-Za-z0-9_-]+)/versions")
def r_versions(req, body, doc_id):
    with state.STORE.tx() as db:
        doc_row(db, doc_id, include_deleted=True)
        return {"versions": versions_of(db, doc_id), "max": site().rules.versions}


@route("GET", "/api/docs/(?P<doc_id>[A-Za-z0-9_-]+)/versions/(?P<vid>[0-9]+)")
def r_version(req, body, doc_id, vid):
    with state.STORE.tx() as db:
        return version_public(version_row(db, doc_id, vid), full=True)


@route("POST", "/api/docs/(?P<doc_id>[A-Za-z0-9_-]+)/versions/(?P<vid>[0-9]+)/restore")
def r_restore(req, body, doc_id, vid):
    with state.STORE.tx() as db:
        r = doc_row(db, doc_id)
        return doc_public(restore_version(db, r, int(vid), HUMAN, site().owner_name))


@route("POST", "/api/notes")
def r_create_note(req, body):
    with state.STORE.tx() as db:
        r = create_note(db, body.get("title", ""), body.get("content", ""), body.get("folder_id"), HUMAN, site().owner_name)
        return doc_public(r)


@route("POST", "/api/notes/move")
def r_move_notes(req, body):
    ids = id_list(body)
    folder_id = body.get("folder_id") or None
    with state.STORE.tx() as db:
        if folder_id and not db.execute("SELECT 1 FROM folders WHERE id=?", (folder_id,)).fetchone():
            raise ApiError(400, "文件夹不存在")
        for did in ids:
            db.execute("UPDATE docs SET folder_id=? WHERE id=? AND kind='note'", (folder_id, did))
    return {"ok": True}


@route("POST", "/api/notes/reorder")
def r_reorder_notes(req, body):
    """Reassign the existing positions of the given notes in the new order; other notes keep theirs."""
    ids = id_list(body)
    with state.STORE.tx() as db:
        rows = [db.execute("SELECT id, position FROM docs WHERE id=? AND kind='note'", (i,)).fetchone() for i in ids]
        if any(r is None for r in rows):
            raise ApiError(400, "包含不存在的笔记")
        positions = sorted(r["position"] for r in rows)
        if len(set(positions)) < len(positions):
            base = positions[0]
            positions = [base + i * 1e-3 for i in range(len(positions))]
        for i, did in enumerate(ids):
            db.execute("UPDATE docs SET position=? WHERE id=?", (positions[i], did))
    return {"ok": True}


@route("POST", "/api/notes/trash")
def r_trash_notes(req, body):
    ids = id_list(body)
    with state.STORE.tx() as db:
        for did in ids:
            # the owner may delete any note, an agent's included (it goes to that agent's 最近删除)
            db.execute("UPDATE docs SET deleted_at=? WHERE id=? AND kind IN ('note', 'agent') AND deleted_at IS NULL", (now(), did))
    return {"ok": True}


@route("GET", "/api/trash")
def r_trash(req, body):
    with state.STORE.tx() as db:
        rows = db.execute("SELECT * FROM docs WHERE kind='note' AND deleted_at IS NOT NULL ORDER BY deleted_at DESC").fetchall()
        return {"notes": [doc_public(r, full=False) for r in rows], "keep_days": site().rules.trash_days}


@route("POST", "/api/trash/restore")
def r_trash_restore(req, body):
    ids = id_list(body)
    with state.STORE.tx() as db:
        for did in ids:
            r = db.execute("SELECT kind, folder_id, owner_agent, deleted_at FROM docs WHERE id=? AND kind IN ('note', 'agent')", (did,)).fetchone()
            if not r:
                continue
            if r["kind"] == "agent":
                if r["deleted_at"] is not None:
                    check_agent_capacity(db, r["owner_agent"])
                db.execute("UPDATE docs SET deleted_at=NULL WHERE id=?", (did,))
                continue
            fid = r["folder_id"]
            if fid and not db.execute("SELECT 1 FROM folders WHERE id=?", (fid,)).fetchone():
                fid = None
            db.execute("UPDATE docs SET deleted_at=NULL, folder_id=?, position=? WHERE id=?", (fid, new_position(db), did))
    return {"ok": True}


@route("POST", "/api/trash/purge")
def r_trash_purge(req, body):
    with state.STORE.tx() as db:
        if body.get("all"):
            ids = [r["id"] for r in db.execute("SELECT id FROM docs WHERE kind='note' AND deleted_at IS NOT NULL")]
        else:
            ids = [i for i in id_list(body)
                   if db.execute("SELECT 1 FROM docs WHERE id=? AND deleted_at IS NOT NULL", (i,)).fetchone()]
        purge_docs(db, ids)
    return {"ok": True, "purged": len(ids)}


def clean_folder_name(name):
    if not isinstance(name, str) or not name.strip():
        raise ApiError(400, "文件夹名称不能为空")
    return name.strip()[:site().rules.folder_chars]


@route("POST", "/api/folders")
def r_create_folder(req, body):
    name = clean_folder_name(body.get("name"))
    parent = body.get("parent_id") or None
    with state.STORE.tx() as db:
        if parent and not db.execute("SELECT 1 FROM folders WHERE id=?", (parent,)).fetchone():
            raise ApiError(400, "上级文件夹不存在")
        r = db.execute("SELECT MAX(position) AS p FROM folders WHERE parent_id IS ?", (parent,)).fetchone()
        fid = new_id()
        db.execute("INSERT INTO folders(id, parent_id, name, position, created_at) VALUES(?,?,?,?,?)",
                   (fid, parent, name, (r["p"] if r["p"] is not None else 0) + 1, now()))
        return dict(db.execute("SELECT id, parent_id, name, position FROM folders WHERE id=?", (fid,)).fetchone())


@route("PATCH", "/api/folders/(?P<fid>[A-Za-z0-9_-]+)")
def r_update_folder(req, body, fid):
    with state.STORE.tx() as db:
        if not db.execute("SELECT 1 FROM folders WHERE id=?", (fid,)).fetchone():
            raise ApiError(404, "文件夹不存在")
        if "name" in body:
            db.execute("UPDATE folders SET name=? WHERE id=?", (clean_folder_name(body.get("name")), fid))
        if "parent_id" in body:
            parent = body.get("parent_id") or None
            if parent:
                if not db.execute("SELECT 1 FROM folders WHERE id=?", (parent,)).fetchone():
                    raise ApiError(400, "上级文件夹不存在")
                if parent in folder_descendants(db, fid):
                    raise ApiError(400, "不能把文件夹移动到它自己里面")
            r = db.execute("SELECT MAX(position) AS p FROM folders WHERE parent_id IS ?", (parent,)).fetchone()
            db.execute("UPDATE folders SET parent_id=?, position=? WHERE id=?",
                       (parent, (r["p"] if r["p"] is not None else 0) + 1, fid))
        return dict(db.execute("SELECT id, parent_id, name, position FROM folders WHERE id=?", (fid,)).fetchone())


@route("POST", "/api/folders/reorder")
def r_reorder_folders(req, body):
    ids = id_list(body)
    parent = body.get("parent_id") or None
    with state.STORE.tx() as db:
        if parent and not db.execute("SELECT 1 FROM folders WHERE id=?", (parent,)).fetchone():
            raise ApiError(400, "上级文件夹不存在")
        for i, fid in enumerate(ids):
            if not db.execute("SELECT 1 FROM folders WHERE id=?", (fid,)).fetchone():
                raise ApiError(400, "文件夹不存在")
            if parent and parent in folder_descendants(db, fid):
                raise ApiError(400, "不能把文件夹移动到它自己里面")
            db.execute("UPDATE folders SET parent_id=?, position=? WHERE id=?", (parent, float(i + 1), fid))
    return {"ok": True}


@route("DELETE", "/api/folders/(?P<fid>[A-Za-z0-9_-]+)")
def r_delete_folder(req, body, fid):
    with state.STORE.tx() as db:
        if not db.execute("SELECT 1 FROM folders WHERE id=?", (fid,)).fetchone():
            raise ApiError(404, "文件夹不存在")
        all_ids = folder_descendants(db, fid)
        t = now()
        moved = 0
        for f in all_ids:
            cur = db.execute("UPDATE docs SET deleted_at=?, folder_id=NULL WHERE folder_id=? AND kind='note' AND deleted_at IS NULL", (t, f))
            moved += cur.rowcount
            db.execute("UPDATE docs SET folder_id=NULL WHERE folder_id=? AND kind='note'", (f,))
            db.execute("DELETE FROM folders WHERE id=?", (f,))
    return {"ok": True, "trashed_notes": moved}


@route("POST", "/api/shares")
def r_create_share(req, body):
    ids = id_list(body, "doc_ids", site().rules.share_items)
    ids = list(dict.fromkeys(ids))   # may be empty: the agent then gets only its own notebook
    raw = "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))
    t = now()
    with state.STORE.tx() as db:
        docs = []
        for did in ids:
            if did == TODO_SCOPE:
                docs.append(TODO_ITEM)
                continue
            r = doc_row(db, did)
            if r["kind"] == "agent":
                raise ApiError(400, "Agent 记事本里的笔记不能放进分享码；可以在 Agent 页把它发给别的 Agent")
            docs.append(doc_public(r, full=False))
        aid = body.get("agent_id") or None
        if aid:
            agent_by_id(db, aid)
        sid = new_id()
        db.execute("INSERT INTO shares(id, code_hash, doc_ids, created_at, expires_at, agent_id) VALUES(?,?,?,?,?,?)",
                   (sid, sha256_hex(raw), json.dumps(ids), t, t + site().rules.share_minutes * 60, aid))
    code = format_code(raw)
    return {"id": sid, "code": code, "expires_at": t + site().rules.share_minutes * 60, "docs": docs,
            "text": share_text(code, t + site().rules.share_minutes * 60, docs)}


def share_public(db, s):
    titles = []
    ids = json.loads(s["doc_ids"])
    for did in ids:
        if did == TODO_SCOPE:
            titles.append(TODO_ITEM["title"])
            continue
        r = db.execute("SELECT kind, title FROM docs WHERE id=?", (did,)).fetchone()
        if r:
            titles.append("速记" if r["kind"] == "pad" else (r["title"] or "无标题"))
    return {"id": s["id"], "created_at": s["created_at"], "expires_at": s["expires_at"], "titles": titles,
            "notebook_only": not ids}


@route("GET", "/api/shares")
def r_list_shares(req, body):
    with state.STORE.tx() as db:
        rows = db.execute("SELECT * FROM shares WHERE used_at IS NULL AND expires_at > ? ORDER BY created_at DESC", (now(),)).fetchall()
        return {"shares": [share_public(db, s) for s in rows]}


@route("DELETE", "/api/shares/(?P<sid>[A-Za-z0-9_-]+)")
def r_delete_share(req, body, sid):
    with state.STORE.tx() as db:
        db.execute("DELETE FROM shares WHERE id=? AND used_at IS NULL", (sid,))
    return {"ok": True}


@route("GET", "/api/connections")
def r_connections(req, body):
    out = []
    with state.STORE.tx() as db:
        for c in db.execute("SELECT * FROM connections WHERE revoked_at IS NULL ORDER BY created_at DESC").fetchall():
            docs = []
            for r in db.execute("SELECT d.id, d.kind, d.title FROM connection_docs cd JOIN docs d ON d.id=cd.doc_id "
                                "WHERE cd.connection_id=? AND d.deleted_at IS NULL", (c["id"],)):
                docs.append({"id": r["id"], "kind": r["kind"], "title": "速记" if r["kind"] == "pad" else (r["title"] or "无标题")})
            if has_todo_scope(db, c["id"]):
                docs.insert(0, dict(TODO_ITEM))
            out.append({"id": c["id"], "name": c["name"], "created_at": c["created_at"],
                        "last_used_at": c["last_used_at"], "docs": docs,
                        "agent": party(db, c["agent_id"]) if c["agent_id"] else None})
    return {"connections": out}


@route("DELETE", "/api/connections/(?P<cid>[A-Za-z0-9_-]+)")
def r_revoke(req, body, cid):
    with state.STORE.tx() as db:
        db.execute("UPDATE connections SET revoked_at=? WHERE id=? AND revoked_at IS NULL", (now(), cid))
    return {"ok": True}
