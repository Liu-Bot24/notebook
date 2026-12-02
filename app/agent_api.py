"""Agent API: guide, connect, shared docs."""

import json
import re
import secrets

from .config import MAX_VERSIONS, PUBLIC_URL, TODO_SCOPE
from .util import ApiError, new_id, now, sha256_hex
from .agents import INTAKE_LABEL, create_agent
from . import state
from .docs import (
    clean_content, create_note, doc_public, doc_row, folder_path, image_keys_in,
    restore_version, snapshot, version_public, versions_of, write_doc)
from .shares import CODE_LIMIT, normalize_code
from .guide import agent_guide
from .web import route
from .todos import has_todo_scope
from .mail import agent_by_id, approver_id, inbox_rows, pending_rows
from .images import issue_upload


# ---------------------------------------------------------------- agent API

@route("GET", "/api/agent/guide", auth=None)
def r_guide(req, body):
    req.send_bytes(200, agent_guide().encode("utf-8"), "text/markdown; charset=utf-8", [("Cache-Control", "no-store")], compress=True)


@route("POST", "/api/agent/connect", auth=None)
def r_connect(req, body):
    ip = req.client_ip()
    if CODE_LIMIT.blocked(ip):
        raise ApiError(429, "尝试次数过多，请稍后再试")
    raw = normalize_code(body.get("code"))
    name = re.sub(r"\s+", " ", str(body.get("agent_name") or "")).strip()[:40] or "Agent"
    t = now()
    with state.STORE.tx() as db:
        s = db.execute("SELECT * FROM shares WHERE code_hash=?", (sha256_hex(raw),)).fetchone() if len(raw) == 8 else None
        if not s or s["used_at"] or s["expires_at"] < t:
            CODE_LIMIT.fail(ip)
            raise ApiError(400, "分享码无效、已过期或已被使用，请让用户重新生成")
        agent = None
        if s["agent_id"]:
            agent = db.execute("SELECT * FROM agents WHERE id=? AND deleted_at IS NULL", (s["agent_id"],)).fetchone()
        if agent is None:   # an agent that already holds a token keeps its identity and notebook
            m = re.match(r"^\s*Bearer\s+(\S+)\s*$", req.headers.get("Authorization") or "")
            if m:
                old = db.execute("SELECT agent_id FROM connections WHERE token_hash=? AND revoked_at IS NULL",
                                 (sha256_hex(m.group(1)),)).fetchone()
                if old and old["agent_id"]:
                    agent = db.execute("SELECT * FROM agents WHERE id=? AND deleted_at IS NULL", (old["agent_id"],)).fetchone()
        if agent is None:
            agent = create_agent(db, name)
        token = "nbk_" + secrets.token_urlsafe(32)
        cid = new_id()
        db.execute("INSERT INTO connections(id, token_hash, name, created_at, last_used_at, share_id, agent_id) VALUES(?,?,?,?,?,?,?)",
                   (cid, sha256_hex(token), name, t, t, s["id"], agent["id"]))
        docs = []
        todos = False
        for did in json.loads(s["doc_ids"]):
            if did == TODO_SCOPE:
                db.execute("INSERT OR IGNORE INTO connection_docs(connection_id, doc_id) VALUES(?,?)", (cid, did))
                todos = True
                continue
            r = db.execute("SELECT * FROM docs WHERE id=? AND deleted_at IS NULL", (did,)).fetchone()
            if r:
                db.execute("INSERT OR IGNORE INTO connection_docs(connection_id, doc_id) VALUES(?,?)", (cid, did))
                docs.append(agent_doc_meta(db, r))
        db.execute("UPDATE shares SET used_at=?, connection_id=? WHERE id=?", (t, cid, s["id"]))
        me = {"id": agent["id"], "handle": agent["handle"], "name": agent["name"], "intake": agent["intake"]}
    return {"token": token, "connection_id": cid, "name": name, "docs": docs, "todos": todos, "agent": me,
            "notebook": PUBLIC_URL + "/api/agent/notebook",
            "guide": PUBLIC_URL + "/api/agent/guide",
            "note": "token 长期有效，请保存在私有位置；之后请求带 Authorization: Bearer <token>。"
                    "你另有一个专属记事本（handle @%s），用法见接口说明第 4 节。" % agent["handle"]}


def agent_doc_meta(db, r):
    d = doc_public(r, full=False)
    d["folder"] = folder_path(db, r["folder_id"]) if r["folder_id"] else ""
    for k in ("position", "editor_is_agent"):
        d.pop(k, None)
    return d


def agent_doc(db, agent, doc_id):
    if not db.execute("SELECT 1 FROM connection_docs WHERE connection_id=? AND doc_id=?", (agent["id"], doc_id)).fetchone():
        raise ApiError(403, "这份内容不在本次分享范围内")
    return doc_row(db, doc_id)


def agent_doc_full(db, r):
    d = agent_doc_meta(db, r)
    d.pop("snippet", None)
    d["content"] = r["content"]
    keys = sorted(image_keys_in(r["content"]))
    if keys and state.QINIU is not None:
        d["images"] = {k: state.QINIU.download_url(k) for k in keys}
    return d


@route("GET", "/api/agent/me", auth="agent")
def r_agent_me(req, body):
    me = req.agent["agent_id"]
    with state.STORE.tx() as db:
        todos = has_todo_scope(db, req.agent["id"])
        a = agent_by_id(db, me)
        return {"connection_id": req.agent["id"], "name": a["name"], "todos": todos,
                "agent": {"id": me, "handle": a["handle"], "name": a["name"], "intake": a["intake"],
                          "intake_label": INTAKE_LABEL.get(a["intake"], a["intake"]), "approver": approver_id(db) == me},
                "inbox": {"unread": inbox_rows(db, me, "unread", count=True), "pending": pending_rows(db, recipient=me, count=True)}}


@route("GET", "/api/agent/docs", auth="agent")
def r_agent_list(req, body):
    with state.STORE.tx() as db:
        rows = db.execute("SELECT d.* FROM connection_docs cd JOIN docs d ON d.id=cd.doc_id "
                          "WHERE cd.connection_id=? AND d.deleted_at IS NULL ORDER BY d.kind='pad' DESC, d.position",
                          (req.agent["id"],)).fetchall()
        return {"docs": [agent_doc_meta(db, r) for r in rows], "todos": has_todo_scope(db, req.agent["id"])}


@route("POST", "/api/agent/docs", auth="agent")
def r_agent_create(req, body):
    with state.STORE.tx() as db:
        first = db.execute("SELECT d.folder_id FROM connection_docs cd JOIN docs d ON d.id=cd.doc_id "
                           "WHERE cd.connection_id=? AND d.kind='note' AND d.deleted_at IS NULL ORDER BY d.position LIMIT 1",
                           (req.agent["id"],)).fetchone()
        r = create_note(db, body.get("title", ""), body.get("content", ""), first["folder_id"] if first else None,
                        req.agent["editor"], req.agent["name"])
        db.execute("INSERT INTO connection_docs(connection_id, doc_id) VALUES(?,?)", (req.agent["id"], r["id"]))
        return agent_doc_full(db, r)


@route("GET", "/api/agent/docs/(?P<doc_id>[A-Za-z0-9_-]+)", auth="agent")
def r_agent_get(req, body, doc_id):
    with state.STORE.tx() as db:
        return agent_doc_full(db, agent_doc(db, req.agent, doc_id))


@route("PUT", "/api/agent/docs/(?P<doc_id>[A-Za-z0-9_-]+)", auth="agent")
def r_agent_put(req, body, doc_id):
    with state.STORE.tx() as db:
        r = agent_doc(db, req.agent, doc_id)
        try:
            r, vid = write_doc(db, r, body.get("title"), body.get("content"), req.agent["editor"], req.agent["name"], body.get("base_rev"))
        except ApiError as e:
            if e.status == 409:
                e.extra = {"doc": agent_doc_full(db, r)}
            raise
        d = agent_doc_meta(db, r)
        d["snapshot_id"] = vid
        return d


@route("POST", "/api/agent/docs/(?P<doc_id>[A-Za-z0-9_-]+)/append", auth="agent")
def r_agent_append(req, body, doc_id):
    text = clean_content(body.get("text"))
    if not text:
        raise ApiError(400, "text 不能为空")
    with state.STORE.tx() as db:
        r = agent_doc(db, req.agent, doc_id)
        content = r["content"]
        if content and not content.endswith("\n"):
            content += "\n"
        r, vid = write_doc(db, r, None, content + text, req.agent["editor"], req.agent["name"])
        d = agent_doc_meta(db, r)
        d["snapshot_id"] = vid
        return d


@route("POST", "/api/agent/docs/(?P<doc_id>[A-Za-z0-9_-]+)/snapshot", auth="agent")
def r_agent_snapshot(req, body, doc_id):
    with state.STORE.tx() as db:
        r = agent_doc(db, req.agent, doc_id)
        return {"snapshot_id": snapshot(db, r, ("%s：%s" % (req.agent["name"], str(body.get("reason") or "手动备份")))[:80])}


@route("GET", "/api/agent/docs/(?P<doc_id>[A-Za-z0-9_-]+)/versions", auth="agent")
def r_agent_versions(req, body, doc_id):
    with state.STORE.tx() as db:
        agent_doc(db, req.agent, doc_id)
        return {"versions": versions_of(db, doc_id), "max": MAX_VERSIONS}


@route("GET", "/api/agent/docs/(?P<doc_id>[A-Za-z0-9_-]+)/versions/(?P<vid>[0-9]+)", auth="agent")
def r_agent_version(req, body, doc_id, vid):
    with state.STORE.tx() as db:
        agent_doc(db, req.agent, doc_id)
        v = db.execute("SELECT * FROM versions WHERE id=? AND doc_id=?", (int(vid), doc_id)).fetchone()
        if not v:
            raise ApiError(404, "历史版本不存在")
        return version_public(v, full=True)


@route("POST", "/api/agent/docs/(?P<doc_id>[A-Za-z0-9_-]+)/versions/(?P<vid>[0-9]+)/restore", auth="agent")
def r_agent_restore(req, body, doc_id, vid):
    with state.STORE.tx() as db:
        r = agent_doc(db, req.agent, doc_id)
        return agent_doc_full(db, restore_version(db, r, int(vid), req.agent["editor"], req.agent["name"]))


@route("POST", "/api/agent/images/upload-token", auth="agent")
def r_agent_upload(req, body):
    return issue_upload(body, req.agent["editor"])
