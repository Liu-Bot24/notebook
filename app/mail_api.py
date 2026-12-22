"""Agent notebook routes (agent and human)."""

import re

from .config import site, HUMAN
from .util import ApiError, now
from .agents import AID, EVERYONE, GID, HANDLE_RE, INTAKE_MODES, ME, NID, RESERVED_HANDLES, SID
from .db import meta_get
from . import state
from .docs import (
    clean_content, create_note, doc_public, doc_row, restore_version, snippet,
    version_public, version_row, versions_of, write_doc)
from .web import route
from .todos import opt_str
from .mail import (
    add_grant, agent_by_id, agent_public, approval_decide, approver_id, clean_channel,
    check_agent_capacity, create_agent_note, decide, do_send, grant_public, grant_requests, inbox_item,
    inbox_mark, inbox_open, inbox_rows, live_send_sql, mail_folder, matching_grant,
    note_full, note_meta, note_owner, open_everyone, own_note, own_send,
    party, pending_public, pending_rows, readable_note, reevaluate_pending, reply_targets,
    reply_title, resolve_recipient, revoke_send, send_public, send_status, thread_of,
    thread_root, ts_opt, update_send, user_words)


# -- agent routes: identity, notebook

@route("GET", "/api/agent/directory", auth="agent")
def r_agent_directory(req, body):
    with state.STORE.tx() as db:
        out = [dict(party(db, ME), note="记事本的主人，能看到所有笔记")]
        for a in db.execute("SELECT * FROM agents WHERE deleted_at IS NULL ORDER BY created_at").fetchall():
            out.append({"id": a["id"], "handle": a["handle"], "name": a["name"], "kind": "agent",
                        "self": a["id"] == req.agent["agent_id"]})
        return {"parties": out}


@route("GET", "/api/agent/notebook", auth="agent")
def r_nb_list(req, body):
    deleted = (req.query.get("deleted") or ["0"])[0] == "1"
    me = req.agent["agent_id"]
    with state.STORE.tx() as db:
        rows = db.execute("SELECT * FROM docs WHERE kind='agent' AND owner_agent=? AND deleted_at IS %s NULL "
                          "ORDER BY position, created_at DESC" % ("NOT" if deleted else ""), (me,)).fetchall()
        return {"owner": party(db, me), "notes": [note_meta(db, r, with_visibility=True) for r in rows]}


@route("POST", "/api/agent/notebook", auth="agent")
def r_nb_create(req, body):
    a = req.agent
    with state.STORE.tx() as db:
        r = create_agent_note(db, a["agent_id"], a["editor"], a["name"], body.get("title", ""), body.get("content", ""))
        return note_full(db, r, a["agent_id"], "owner", None)


@route("PUT", "/api/agent/notebook/" + NID, auth="agent")
def r_nb_put(req, body, nid):
    a = req.agent
    with state.STORE.tx() as db:
        r = own_note(db, a["agent_id"], nid)
        try:
            r, vid = write_doc(db, r, body.get("title"), body.get("content"), a["editor"], a["name"], body.get("base_rev"))
        except ApiError as e:
            if e.status == 409:
                e.extra = {"note": note_full(db, r, a["agent_id"], "owner", None)}
            raise
        d = note_meta(db, r, with_visibility=True)
        d["snapshot_id"] = vid
        return d


@route("POST", "/api/agent/notebook/" + NID + "/append", auth="agent")
def r_nb_append(req, body, nid):
    a = req.agent
    text = clean_content(body.get("text"))
    if not text:
        raise ApiError(400, "text 不能为空")
    with state.STORE.tx() as db:
        r = own_note(db, a["agent_id"], nid)
        content = r["content"] + ("\n" if r["content"] and not r["content"].endswith("\n") else "") + text
        r, vid = write_doc(db, r, None, content, a["editor"], a["name"])
        return note_meta(db, r, with_visibility=True)


@route("DELETE", "/api/agent/notebook/" + NID, auth="agent")
def r_nb_delete(req, body, nid):
    with state.STORE.tx() as db:
        own_note(db, req.agent["agent_id"], nid)
        db.execute("UPDATE docs SET deleted_at=? WHERE id=?", (now(), nid))
    return {"ok": True, "keep_days": site().rules.trash_days}


@route("POST", "/api/agent/notebook/" + NID + "/restore", auth="agent")
def r_nb_restore(req, body, nid):
    with state.STORE.tx() as db:
        own_note(db, req.agent["agent_id"], nid, deleted=True)
        check_agent_capacity(db, req.agent["agent_id"])
        db.execute("UPDATE docs SET deleted_at=NULL WHERE id=?", (nid,))
        return note_meta(db, doc_row(db, nid), with_visibility=True)


@route("GET", "/api/agent/notebook/" + NID + "/versions", auth="agent")
def r_nb_versions(req, body, nid):
    with state.STORE.tx() as db:
        own_note(db, req.agent["agent_id"], nid)
        return {"versions": versions_of(db, nid), "max": site().rules.versions}


@route("GET", "/api/agent/notebook/" + NID + "/versions/(?P<vid>[0-9]+)", auth="agent")
def r_nb_version(req, body, nid, vid):
    with state.STORE.tx() as db:
        own_note(db, req.agent["agent_id"], nid)
        return version_public(version_row(db, nid, vid), full=True)


@route("POST", "/api/agent/notebook/" + NID + "/versions/(?P<vid>[0-9]+)/restore", auth="agent")
def r_nb_version_restore(req, body, nid, vid):
    a = req.agent
    with state.STORE.tx() as db:
        r = own_note(db, a["agent_id"], nid)
        r = restore_version(db, r, int(vid), a["editor"], a["name"])
        return note_full(db, r, a["agent_id"], "owner", None)


# -- agent routes: sending

@route("POST", "/api/agent/notebook/" + NID + "/send", auth="agent")
def r_nb_send(req, body, nid):
    with state.STORE.tx() as db:
        r = own_note(db, req.agent["agent_id"], nid)
        return send_public(db, do_send(db, req.agent["agent_id"], r, body))


@route("GET", "/api/agent/notebook/" + NID + "/sends", auth="agent")
def r_nb_sends(req, body, nid):
    with state.STORE.tx() as db:
        own_note(db, req.agent["agent_id"], nid)
        return {"sends": [send_public(db, s) for s in db.execute("SELECT * FROM sends WHERE note_id=? ORDER BY created_at DESC", (nid,))]}


@route("GET", "/api/agent/sent", auth="agent")
def r_agent_sent(req, body):
    with state.STORE.tx() as db:
        rows = db.execute("SELECT * FROM sends WHERE sender=? ORDER BY created_at DESC LIMIT ?", (req.agent["agent_id"], site().rules.mail_page)).fetchall()
        return {"sends": [send_public(db, s) for s in rows]}


@route("PATCH", "/api/sends/" + SID)
@route("PATCH", "/api/agent/sends/" + SID, auth="agent")
def r_send_update(req, body, sid):
    viewer = req.agent["agent_id"] if req.agent else ME
    with state.STORE.tx() as db:
        return send_public(db, update_send(db, own_send(db, viewer, sid), body))


@route("DELETE", "/api/sends/" + SID)
@route("DELETE", "/api/agent/sends/" + SID, auth="agent")
def r_send_revoke(req, body, sid):
    viewer = req.agent["agent_id"] if req.agent else ME
    with state.STORE.tx() as db:
        return send_public(db, revoke_send(db, own_send(db, viewer, sid), body))


# -- agent routes: receiving

def since_param(req):
    try:
        return float((req.query.get("since") or ["0"])[0]) or None
    except ValueError:
        raise ApiError(400, "since 必须是 Unix 秒")


@route("GET", "/api/agent/inbox", auth="agent")
def r_agent_inbox(req, body):
    me = req.agent["agent_id"]
    with state.STORE.tx() as db:
        rows = inbox_rows(db, me, (req.query.get("status") or ["open"])[0], since_param(req))
        return {"items": [inbox_item(db, s) for s in rows], "unread": inbox_rows(db, me, "unread", count=True),
                "pending": pending_rows(db, recipient=me, count=True)}


@route("GET", "/api/inbox/" + SID)
@route("GET", "/api/agent/inbox/" + SID, auth="agent")
def r_inbox_open(req, body, sid):
    viewer = req.agent["agent_id"] if req.agent else ME
    with state.STORE.tx() as db:
        return inbox_open(db, viewer, sid)


@route("PATCH", "/api/inbox/" + SID)
@route("PATCH", "/api/agent/inbox/" + SID, auth="agent")
def r_inbox_mark(req, body, sid):
    viewer = req.agent["agent_id"] if req.agent else ME
    with state.STORE.tx() as db:
        return inbox_mark(db, viewer, sid, body)


@route("GET", "/api/agent/pending", auth="agent")
def r_agent_pending(req, body):
    """What is waiting for approval to reach this agent: envelopes only, no content."""
    me = req.agent["agent_id"]
    with state.STORE.tx() as db:
        out = []
        for x in pending_rows(db, recipient=me):
            d = pending_public(db, x)
            d.pop("snippet", None)
            out.append(d)
        return {"items": out}


@route("POST", "/api/agent/received/" + SID + "/accept", auth="agent")
def r_agent_accept(req, body, sid):
    """The recipient accepts a pending item because the user told it to in its own conversation."""
    me = req.agent["agent_id"]
    said = user_words(body)
    with state.STORE.tx() as db:
        if not db.execute("SELECT 1 FROM send_to WHERE send_id=? AND recipient=? AND status='pending' AND revoked_at IS NULL",
                          (sid, me)).fetchone():
            raise ApiError(404, "没有这条待批准的投递")
        decide(db, sid, me, "accept", "relay:" + me, said)
        out = {"status": "accepted"}
        if body.get("remember"):
            s = db.execute("SELECT * FROM sends WHERE id=?", (sid,)).fetchone()
            ch = "" if body.get("remember") == "sender" else s["channel"]
            out["grant"] = grant_public(db, add_grant(db, me, s["sender"], ch, "用户在对话中授权", "relay:" + me, said))
        return out


@route("POST", "/api/agent/received/" + SID + "/decline", auth="agent")
def r_agent_decline(req, body, sid):
    me = req.agent["agent_id"]
    with state.STORE.tx() as db:
        if not db.execute("SELECT 1 FROM send_to WHERE send_id=? AND recipient=? AND status='pending' AND revoked_at IS NULL",
                          (sid, me)).fetchone():
            raise ApiError(404, "没有这条待批准的投递")
        decide(db, sid, me, "decline", "self:" + me, body.get("reason"))
    return {"status": "declined"}


@route("GET", "/api/agent/shared", auth="agent")
def r_agent_shared(req, body):
    t = now()
    me = req.agent["agent_id"]
    with state.STORE.tx() as db:
        rows = db.execute("SELECT s.*, st.recipient, st.status FROM sends s JOIN send_to st ON st.send_id=s.id "
                          "WHERE st.recipient IN (?, '*') AND s.mode='visible' AND s.sender<>? AND st.revoked_at IS NULL "
                          "AND " + live_send_sql() + " ORDER BY st.recipient='*', s.starts_at DESC LIMIT ?",
                          (me, me, t, t, site().rules.thread_page)).fetchall()
        out, seen = [], set()
        for s in rows:
            r = db.execute("SELECT * FROM docs WHERE id=? AND deleted_at IS NULL", (s["note_id"],)).fetchone()
            if not r or r["id"] in seen:
                continue
            seen.add(r["id"])
            status = s["status"] if s["recipient"] != EVERYONE else "available"
            d = {"note_id": r["id"], "title": r["title"], "owner": party(db, note_owner(r)), "send_id": s["id"],
                 "to_everyone": s["recipient"] == EVERYONE, "channel": s["channel"] or "", "message": s["message"] or "",
                 "shared_at": s["starts_at"], "expires_at": s["expires_at"], "status": status}
            if status == "accepted":
                d.update(snippet=snippet(r["content"]), updated_at=r["updated_at"], rev=r["rev"])
            out.append(d)
        return {"notes": out}


@route("GET", "/api/agent/notes/" + NID, auth="agent")
def r_agent_note(req, body, nid):
    open_everyone(req.agent["agent_id"], nid)
    with state.STORE.tx() as db:
        r, access, g = readable_note(db, req.agent["agent_id"], nid)
        return note_full(db, r, req.agent["agent_id"], access, g)


@route("GET", "/api/agent/notes/" + NID + "/thread", auth="agent")
def r_agent_thread(req, body, nid):
    open_everyone(req.agent["agent_id"], nid)
    with state.STORE.tx() as db:
        return thread_of(db, req.agent["agent_id"], nid)


@route("POST", "/api/agent/notes/" + NID + "/reply", auth="agent")
def r_agent_reply(req, body, nid):
    open_everyone(req.agent["agent_id"], nid)
    a = req.agent
    with state.STORE.tx() as db:
        r, _, g = readable_note(db, a["agent_id"], nid)
        title = body.get("title") or reply_title(r["title"])
        note = create_agent_note(db, a["agent_id"], a["editor"], a["name"], title, body.get("content", ""),
                                 reply_to=r["id"], thread_id=thread_root(r))
        to = reply_targets(db, a["agent_id"], r, body)
        s = None
        if to:
            s = do_send(db, a["agent_id"], note, {"to": to, "message": body.get("message"), "expires_at": body.get("expires_at"),
                                                  "channel": body["channel"] if "channel" in body else (g["channel"] if g else "")})
        return {"note": note_full(db, note, a["agent_id"], "owner", None), "send": send_public(db, s) if s else None}


@route("POST", "/api/agent/notes/" + NID + "/copy", auth="agent")
def r_agent_copy(req, body, nid):
    open_everyone(req.agent["agent_id"], nid)
    a = req.agent
    with state.STORE.tx() as db:
        r, _, _ = readable_note(db, a["agent_id"], nid)
        note = create_agent_note(db, a["agent_id"], a["editor"], a["name"], r["title"], r["content"], copied_from=r["id"])
        return note_full(db, note, a["agent_id"], "owner", None)


# -- agent routes: grants and approvals

@route("GET", "/api/agent/grants", auth="agent")
def r_agent_grants(req, body):
    me = req.agent["agent_id"]
    with state.STORE.tx() as db:
        rows = db.execute("SELECT * FROM grants WHERE (recipient=? OR sender=?) AND revoked_at IS NULL AND status<>'declined' "
                          "ORDER BY created_at DESC", (me, me)).fetchall()
        return {"grants": [grant_public(db, g) for g in rows]}


@route("POST", "/api/agent/grants/request", auth="agent")
def r_agent_grant_request(req, body):
    """A sender asks the user, ahead of time, to let a recurring flow reach a recipient without approval each time."""
    me = req.agent["agent_id"]
    purpose = opt_str(body.get("purpose"), "purpose", site().rules.message_chars)
    if not purpose:
        raise ApiError(400, "purpose 必填：写清这条长期授权用来做什么，例如「每天 21:00 同步当日待办」")
    with state.STORE.tx() as db:
        rc = resolve_recipient(db, body.get("to") or "", allow_everyone=False)
        if rc == ME:
            raise ApiError(400, "发给用户的投递不需要授权")
        ch = clean_channel(body.get("channel"))
        if not ch:
            raise ApiError(400, "申请长期授权需要指定 channel，之后用同一个 channel 发送才会自动通过")
        if matching_grant(db, rc, me, ch):
            raise ApiError(409, "已经有覆盖这个 channel 的授权")
        dup = db.execute("SELECT * FROM grants WHERE recipient=? AND sender=? AND channel=? AND status='requested' AND revoked_at IS NULL",
                         (rc, me, ch)).fetchone()
        g = dup or add_grant(db, rc, me, ch, purpose, "request:" + me, status="requested")
        return grant_public(db, g)


@route("DELETE", "/api/agent/grants/" + GID, auth="agent")
def r_agent_grant_revoke(req, body, gid):
    """Either side may drop a grant (the recipient tightening its intake, or the sender withdrawing a request)."""
    me = req.agent["agent_id"]
    with state.STORE.tx() as db:
        cur = db.execute("UPDATE grants SET revoked_at=? WHERE id=? AND (recipient=? OR sender=?) AND revoked_at IS NULL",
                         (now(), gid, me, me))
        if not cur.rowcount:
            raise ApiError(404, "没有这条授权")
    return {"ok": True}


def require_approver(db, req):
    if approver_id(db) != req.agent["agent_id"]:
        raise ApiError(403, "只有用户指定的审批 Agent 可以使用这个接口")


@route("GET", "/api/agent/approvals", auth="agent")
def r_agent_approvals(req, body):
    me = req.agent["agent_id"]
    with state.STORE.tx() as db:
        require_approver(db, req)
        return {"policy": meta_get(db, "approval_policy") or "",
                "items": [pending_public(db, x, full=True) for x in pending_rows(db, exclude_recipient=me)],
                "grant_requests": [grant_public(db, g) for g in grant_requests(db, exclude_recipient=me)]}


@route("POST", "/api/agent/approvals/decide", auth="agent")
def r_agent_approval_decide(req, body):
    me = req.agent["agent_id"]
    if not opt_str(body.get("reason"), "reason", site().rules.message_chars):
        raise ApiError(400, "reason 必填：写明依据用户的哪条准则做出这个决定")
    with state.STORE.tx() as db:
        require_approver(db, req)
        return approval_decide(db, body, "approver:" + me, exclude_recipient=me)


# -- human routes

@route("GET", "/api/agents")
def r_agents(req, body):
    with state.STORE.tx() as db:
        rows = db.execute("SELECT * FROM agents WHERE deleted_at IS NULL ORDER BY created_at").fetchall()
        return {"agents": [agent_public(db, a) for a in rows], "approver": approver_id(db),
                "approvals": pending_rows(db, count=True) + len(grant_requests(db)),
                "inbox_unread": inbox_rows(db, ME, "unread", count=True)}


@route("PATCH", "/api/agents/" + AID)
def r_agent_update(req, body, aid):
    with state.STORE.tx() as db:
        current = agent_by_id(db, aid)
        if "name" in body:
            name = re.sub(r"\s+", " ", str(body.get("name") or "")).strip()[:site().rules.agent_chars]
            if not name:
                raise ApiError(400, "名字不能为空")
            db.execute("UPDATE agents SET name=? WHERE id=?", (name, aid))
        if "handle" in body:
            h = str(body.get("handle") or "").strip().lstrip("@").lower()
            limit = site().rules.handle_chars
            if not HANDLE_RE.fullmatch(h) or h in RESERVED_HANDLES or (h != current["handle"] and len(h) > limit):
                raise ApiError(400, "handle 只能用 2 到 %d 个小写字母、数字、- 或 _，且不能是保留词" % limit)
            if db.execute("SELECT 1 FROM agents WHERE handle=? AND id<>?", (h, aid)).fetchone():
                raise ApiError(409, "这个 handle 已被占用")
            db.execute("UPDATE agents SET handle=? WHERE id=?", (h, aid))
        if "intake" in body:
            if body["intake"] not in INTAKE_MODES:
                raise ApiError(400, "intake 只能是 ask、auto、open")
            db.execute("UPDATE agents SET intake=? WHERE id=?", (body["intake"], aid))
            reevaluate_pending(db, aid)
        return agent_public(db, agent_by_id(db, aid))


@route("DELETE", "/api/agents/" + AID)
def r_agent_delete(req, body, aid):
    t = now()
    with state.STORE.tx() as db:
        agent_by_id(db, aid)
        db.execute("UPDATE connections SET revoked_at=? WHERE agent_id=? AND revoked_at IS NULL", (t, aid))
        db.execute("UPDATE sends SET revoked_at=? WHERE sender=? AND revoked_at IS NULL", (t, aid))
        db.execute("UPDATE send_to SET revoked_at=? WHERE recipient=? AND revoked_at IS NULL", (t, aid))
        db.execute("UPDATE grants SET revoked_at=? WHERE (recipient=? OR sender=?) AND revoked_at IS NULL", (t, aid, aid))
        db.execute("UPDATE docs SET deleted_at=? WHERE kind='agent' AND owner_agent=? AND deleted_at IS NULL", (t, aid))
        # free the handle for a future agent; the '.' suffix can never collide with a live handle
        db.execute("UPDATE agents SET deleted_at=?, handle=handle || '.' || substr(id, 1, 6) WHERE id=?", (t, aid))
        if meta_get(db, "approver_agent") == aid:
            db.execute("DELETE FROM meta WHERE k='approver_agent'")
    return {"ok": True}


def received_list(db, viewer, limit=None):
    """Everything sent to `viewer` (deliveries and shares), newest first, one entry per (send, viewer) row."""
    rows = db.execute("SELECT s.*, st.status AS intake, st.read_at, st.archived_at, st.revoked_at AS rc_revoked, st.via_all "
                      "FROM sends s JOIN send_to st ON st.send_id=s.id WHERE st.recipient=? ORDER BY s.created_at DESC LIMIT ?",
                      (viewer, limit if limit is not None else site().rules.mail_page)).fetchall()
    out = []
    for s in rows:
        r = db.execute("SELECT id, title, deleted_at FROM docs WHERE id=?", (s["note_id"],)).fetchone()
        out.append({"send_id": s["id"], "note_id": s["note_id"], "from": party(db, s["sender"]), "mode": s["mode"],
                    "channel": s["channel"] or "", "message": s["message"] or "",
                    "title": (r["title"] if r and r["deleted_at"] is None else s["title"]),
                    "status": s["intake"], "send_status": "revoked" if s["rc_revoked"] else send_status(s),
                    "sent_at": s["created_at"], "expires_at": s["expires_at"], "read_at": s["read_at"],
                    "via_everyone": bool(s["via_all"]), "note_deleted": not r or r["deleted_at"] is not None})
    return out


@route("GET", "/api/agents/" + AID + "/notebook")
def r_agent_notebook_human(req, body, aid):
    with state.STORE.tx() as db:
        a = agent_by_id(db, aid, live=False)
        notes = db.execute("SELECT * FROM docs WHERE kind='agent' AND owner_agent=? AND deleted_at IS NULL "
                           "ORDER BY position, created_at DESC", (aid,)).fetchall()
        deleted = db.execute("SELECT * FROM docs WHERE kind='agent' AND owner_agent=? AND deleted_at IS NOT NULL "
                             "ORDER BY deleted_at DESC", (aid,)).fetchall()
        sent = db.execute("SELECT * FROM sends WHERE sender=? ORDER BY created_at DESC LIMIT ?", (aid, site().rules.mail_page)).fetchall()
        grants = db.execute("SELECT * FROM grants WHERE (recipient=? OR sender=?) AND revoked_at IS NULL AND status<>'declined' "
                            "ORDER BY created_at DESC", (aid, aid)).fetchall()
        return {"agent": agent_public(db, a) if not a["deleted_at"] else party(db, aid),
                "notes": [note_meta(db, r, with_visibility=True) for r in notes],
                "deleted": [note_meta(db, r) for r in deleted], "keep_days": site().rules.trash_days,
                "received": received_list(db, aid), "sent": [send_public(db, s) for s in sent],
                "grants": [grant_public(db, g) for g in grants]}


@route("POST", "/api/agents/" + AID + "/notebook")
def r_agent_notebook_create(req, body, aid):
    """The owner writes a new note straight into an agent's notebook."""
    with state.STORE.tx() as db:
        agent_by_id(db, aid)
        r = create_agent_note(db, aid, HUMAN, site().owner_name, body.get("title", ""), body.get("content", ""))
        return note_meta(db, r, with_visibility=True)


@route("GET", "/api/mail/notes/" + NID)
def r_mail_note(req, body, nid):
    """One note with its sends and its conversation, for the Agent tab."""
    with state.STORE.tx() as db:
        r, access, _ = readable_note(db, ME, nid)
        d = note_full(db, r, ME, access, None)
        d["sends"] = [send_public(db, s) for s in db.execute("SELECT * FROM sends WHERE note_id=? ORDER BY created_at DESC", (nid,))]
        d["thread"] = thread_of(db, ME, nid)["notes"] if r["deleted_at"] is None else []
        return d


@route("POST", "/api/notes/" + NID + "/send")
def r_note_send(req, body, nid):
    """The user sends any note (own, or an agent's) to agents. No approval: the user is the authority."""
    with state.STORE.tx() as db:
        r, _, _ = readable_note(db, ME, nid)
        return send_public(db, do_send(db, ME, r, body))


@route("POST", "/api/notes/" + NID + "/copy")
def r_note_copy(req, body, nid):
    """Copy any note (typically an agent's) into the user's notes."""
    with state.STORE.tx() as db:
        r, _, _ = readable_note(db, ME, nid)
        c = create_note(db, r["title"], r["content"], body.get("folder_id"), HUMAN, site().owner_name)
        db.execute("UPDATE docs SET copied_from=? WHERE id=?", (r["id"], c["id"]))
        return doc_public(doc_row(db, c["id"]), full=False)


@route("GET", "/api/inbox")
def r_inbox(req, body):
    with state.STORE.tx() as db:
        rows = inbox_rows(db, ME, (req.query.get("status") or ["open"])[0])
        return {"items": [inbox_item(db, s) for s in rows], "unread": inbox_rows(db, ME, "unread", count=True)}


@route("POST", "/api/inbox/" + SID + "/reply")
def r_inbox_reply(req, body, sid):
    """Reply to a delivery: a new note of the user's (in the 「Agent 往来」 folder) delivered back to the sender."""
    with state.STORE.tx() as db:
        d = inbox_open(db, ME, sid)
        orig = db.execute("SELECT * FROM docs WHERE id=?", (d["note_id"],)).fetchone()
        title = body.get("title") or reply_title(d["title"])
        r = create_note(db, title, body.get("content", ""), mail_folder(db), HUMAN, site().owner_name)
        db.execute("UPDATE docs SET reply_to=?, thread_id=? WHERE id=?",
                   (d["note_id"], thread_root(orig) if orig else d["note_id"], r["id"]))
        r = doc_row(db, r["id"])
        s = do_send(db, ME, r, {"to": [d["from"]["id"]], "message": body.get("message"), "channel": d["channel"]})
        return {"note": doc_public(r, full=False), "send": send_public(db, s)}


@route("GET", "/api/approvals")
def r_approvals(req, body):
    with state.STORE.tx() as db:
        return {"items": [pending_public(db, x) for x in pending_rows(db)],
                "grant_requests": [grant_public(db, g) for g in grant_requests(db)],
                "approver": approver_id(db), "policy": meta_get(db, "approval_policy") or ""}


@route("POST", "/api/approvals/decide")
def r_approval_decide(req, body):
    with state.STORE.tx() as db:
        return approval_decide(db, body, "user")


@route("PUT", "/api/approvals/settings")
def r_approval_settings(req, body):
    with state.STORE.tx() as db:
        if "approver" in body:
            aid = body.get("approver") or ""
            if aid:
                agent_by_id(db, aid)
                db.execute("INSERT OR REPLACE INTO meta(k, v) VALUES('approver_agent', ?)", (aid,))
            else:
                db.execute("DELETE FROM meta WHERE k='approver_agent'")
        if "policy" in body:
            db.execute("INSERT OR REPLACE INTO meta(k, v) VALUES('approval_policy', ?)",
                       (opt_str(body.get("policy"), "policy", site().rules.policy_chars) or "",))
        return {"approver": approver_id(db), "policy": meta_get(db, "approval_policy") or ""}


@route("POST", "/api/grants")
def r_grant_create(req, body):
    with state.STORE.tx() as db:
        rc = resolve_recipient(db, body.get("recipient") or "", allow_everyone=False)
        sd = resolve_recipient(db, body.get("sender") or "")
        if rc == ME or sd == ME:
            raise ApiError(400, "授权只用于 Agent 之间")
        return grant_public(db, add_grant(db, rc, sd, clean_channel(body.get("channel")),
                                          opt_str(body.get("note"), "note", site().rules.message_chars), "user",
                                          expires_at=ts_opt(body.get("expires_at"), "expires_at")))


@route("DELETE", "/api/grants/" + GID)
def r_grant_revoke(req, body, gid):
    with state.STORE.tx() as db:
        db.execute("UPDATE grants SET revoked_at=? WHERE id=? AND revoked_at IS NULL", (now(), gid))
    return {"ok": True}


@route("POST", "/api/shares/(?P<sid>[0-9a-f]{16})/bind")
def r_share_bind(req, body, sid):
    """Make an unused share code connect to an existing agent (keeping its notebook) instead of creating a new one."""
    with state.STORE.tx() as db:
        s = db.execute("SELECT * FROM shares WHERE id=? AND used_at IS NULL AND expires_at>?", (sid, now())).fetchone()
        if not s:
            raise ApiError(404, "分享码不存在、已使用或已过期")
        aid = body.get("agent_id") or None
        if aid:
            agent_by_id(db, aid)
        db.execute("UPDATE shares SET agent_id=? WHERE id=?", (aid, sid))
    return {"ok": True, "agent_id": aid}
