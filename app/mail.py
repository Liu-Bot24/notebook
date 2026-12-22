"""Agent notebooks, deliveries and intake approval: model and views."""

from .config import site
from .util import ApiError, new_id, now
from .agents import CHANNEL_RE, EVERYONE, INTAKE_LABEL, ME
from .db import meta_get
from . import state
from .images import image_urls
from .docs import clean_content, clean_title, doc_row, image_keys_in, snippet
from .dates import to_instant
from .todos import opt_str


def agent_by_id(db, aid, live=True):
    a = db.execute("SELECT * FROM agents WHERE id=?", (aid,)).fetchone()
    if not a or (live and a["deleted_at"]):
        raise ApiError(404, "Agent 不存在")
    return a


def party(db, pid):
    """Public description of an owner / sender / recipient."""
    if pid == ME:
        return {"id": ME, "handle": ME, "name": site().owner_name, "kind": "user"}
    if pid == EVERYONE:
        return {"id": EVERYONE, "handle": EVERYONE, "name": "所有 Agent", "kind": "everyone"}
    a = db.execute("SELECT * FROM agents WHERE id=?", (pid,)).fetchone()
    if not a:
        return {"id": pid, "handle": "", "name": "（已删除的 Agent）", "kind": "agent", "deleted": True}
    d = {"id": a["id"], "handle": a["handle"], "name": a["name"], "kind": "agent"}
    if a["deleted_at"]:
        d["deleted"] = True
    return d


def approver_id(db):
    aid = meta_get(db, "approver_agent") or ""
    if aid and not db.execute("SELECT 1 FROM agents WHERE id=? AND deleted_at IS NULL", (aid,)).fetchone():
        return ""
    return aid


def live_send_sql(alias="s"):
    return ("%(a)s.revoked_at IS NULL AND %(a)s.starts_at<=? AND (%(a)s.expires_at IS NULL OR %(a)s.expires_at>?)"
            % {"a": alias})


def pending_rows(db, recipient=None, exclude_recipient=None, count=False):
    """Pending (send, recipient) rows, oldest first; with count=True only their number."""
    t = now()
    sql = ("SELECT " + ("COUNT(*)" if count else "s.*, st.recipient, st.via_all") +
           " FROM send_to st JOIN sends s ON s.id=st.send_id WHERE st.status='pending' "
           "AND st.revoked_at IS NULL AND " + live_send_sql())
    args = [t, t]
    if recipient:
        sql += " AND st.recipient=?"
        args.append(recipient)
    if exclude_recipient:
        sql += " AND st.recipient<>?"
        args.append(exclude_recipient)
    if count:
        return db.execute(sql, args).fetchone()[0]
    return db.execute(sql + " ORDER BY s.created_at LIMIT ?", [*args, site().rules.thread_page]).fetchall()


def agent_public(db, a):
    conns = db.execute("SELECT COUNT(*) AS n, MAX(last_used_at) AS last FROM connections WHERE agent_id=? AND revoked_at IS NULL",
                       (a["id"],)).fetchone()
    notes = db.execute("SELECT COUNT(*) AS n FROM docs WHERE kind='agent' AND owner_agent=? AND deleted_at IS NULL",
                       (a["id"],)).fetchone()["n"]
    return {"id": a["id"], "handle": a["handle"], "name": a["name"], "created_at": a["created_at"],
            "intake": a["intake"], "intake_label": INTAKE_LABEL.get(a["intake"], a["intake"]),
            "approver": approver_id(db) == a["id"], "connections": conns["n"], "last_used_at": conns["last"],
            "notes": notes, "pending": pending_rows(db, recipient=a["id"], count=True),
            "unread": inbox_rows(db, a["id"], "unread", count=True)}


def resolve_recipient(db, raw, allow_everyone=True):
    if not isinstance(raw, str) or not raw.strip():
        raise ApiError(400, "收件人必须是 handle 字符串，例如 \"@codex\" 或 \"me\"")
    s = raw.strip().lstrip("@")
    if s.lower() in ("me", "user"):
        return ME
    if s == EVERYONE and allow_everyone:
        return EVERYONE
    a = db.execute("SELECT id FROM agents WHERE (handle=? OR id=?) AND deleted_at IS NULL", (s.lower(), s)).fetchone()
    if not a:
        raise ApiError(404, "收件人「%s」不存在，可用 GET /api/agent/directory 查看" % raw)
    return a["id"]


def clean_channel(v):
    if v in (None, ""):
        return ""
    name = v.strip().lower() if isinstance(v, str) else ""
    limit = site().rules.channel_chars
    if len(name) > limit or not CHANNEL_RE.fullmatch(name):
        raise ApiError(400, "channel 只能用 1 到 %d 个小写字母、数字、. _ -" % limit)
    return name


def note_owner(r):
    return r["owner_agent"] if r["kind"] == "agent" else ME


def thread_root(r):
    return r["thread_id"] or r["id"]


# -- intake decisions

def matching_grant(db, recipient, sender, channel):
    t = now()
    return db.execute("SELECT * FROM grants WHERE recipient=? AND sender IN (?, '*') AND status='active' AND revoked_at IS NULL "
                      "AND (expires_at IS NULL OR expires_at>?) AND (channel='' OR channel=?) "
                      "ORDER BY channel<>'' DESC, created_at LIMIT 1", (recipient, sender, t, channel or "")).fetchone()


def in_conversation(db, note_id, agent_id):
    """True when `agent_id` wrote a note in the thread that `note_id` replies into."""
    r = db.execute("SELECT thread_id FROM docs WHERE id=?", (note_id,)).fetchone()
    if not r or not r["thread_id"]:
        return False
    root = r["thread_id"]
    return db.execute("SELECT 1 FROM docs WHERE (id=? OR thread_id=?) AND kind='agent' AND owner_agent=? LIMIT 1",
                      (root, root, agent_id)).fetchone() is not None


def intake_decision(db, s, recipient):
    """-> (status, decided_by) for a (send, recipient) row."""
    if recipient == ME:
        return "accepted", "user-inbox"
    if s["sender"] == ME:
        return "accepted", "from-user"
    a = db.execute("SELECT intake FROM agents WHERE id=?", (recipient,)).fetchone()
    mode = a["intake"] if a else "ask"
    if mode == "open":
        return "accepted", "mode:open"
    g = matching_grant(db, recipient, s["sender"], s["channel"])
    if g:
        return "accepted", "grant:" + g["id"]
    if mode == "auto" and in_conversation(db, s["note_id"], recipient):
        return "accepted", "mode:auto"
    return "pending", None


def add_recipient(db, s, recipient, via_all=0):
    if recipient == EVERYONE:
        status, by = "accepted", "everyone"   # template row; each viewer gets its own row when it first reads
    else:
        status, by = intake_decision(db, s, recipient)
    db.execute("INSERT OR IGNORE INTO send_to(send_id, recipient, status, decided_by, decided_at, via_all) VALUES(?,?,?,?,?,?)",
               (s["id"], recipient, status, by, now() if status != "pending" else None, via_all))
    return status


def reevaluate_pending(db, recipient=None):
    """Re-run intake decisions for pending rows (after a grant or a mode change)."""
    sql = ("SELECT st.recipient AS rc, s.* FROM send_to st JOIN sends s ON s.id=st.send_id "
           "WHERE st.status='pending' AND st.revoked_at IS NULL AND s.revoked_at IS NULL")
    args = []
    if recipient:
        sql += " AND st.recipient=?"
        args.append(recipient)
    n = 0
    for row in db.execute(sql, args).fetchall():
        status, by = intake_decision(db, row, row["rc"])
        if status != "pending":
            db.execute("UPDATE send_to SET status=?, decided_by=?, decided_at=? WHERE send_id=? AND recipient=?",
                       (status, by, now(), row["id"], row["rc"]))
            n += 1
    return n


def decide(db, sid, recipient, decision, by, note=None):
    st = db.execute("SELECT * FROM send_to WHERE send_id=? AND recipient=? AND revoked_at IS NULL", (sid, recipient)).fetchone()
    if not st:
        raise ApiError(404, "没有这条投递")
    if decision not in ("accept", "decline"):
        raise ApiError(400, "decision 只能是 accept 或 decline")
    status = "accepted" if decision == "accept" else "declined"
    db.execute("UPDATE send_to SET status=?, decided_by=?, decided_at=?, decision_note=? WHERE send_id=? AND recipient=?",
               (status, by, now(), (note or "")[:site().rules.message_chars] or None, sid, recipient))
    return status


def add_grant(db, recipient, sender, channel, note, by, user_said=None, expires_at=None, status="active"):
    if recipient == sender:
        raise ApiError(400, "不需要给自己授权")
    gid = new_id()
    db.execute("INSERT INTO grants(id, recipient, sender, channel, note, status, created_at, created_by, user_said, expires_at) "
               "VALUES(?,?,?,?,?,?,?,?,?,?)",
               (gid, recipient, sender, channel or "", (note or "")[:site().rules.message_chars], status, now(), by,
                (user_said or "")[:site().rules.message_chars] or None, expires_at))
    if status == "active":
        reevaluate_pending(db, recipient)
    return db.execute("SELECT * FROM grants WHERE id=?", (gid,)).fetchone()


def grant_public(db, g):
    return {"id": g["id"], "recipient": party(db, g["recipient"]), "sender": party(db, g["sender"]),
            "channel": g["channel"], "note": g["note"] or "", "status": g["status"], "created_at": g["created_at"],
            "created_by": g["created_by"], "user_said": g["user_said"], "expires_at": g["expires_at"],
            "decided_by": g["decided_by"], "revoked_at": g["revoked_at"]}


def user_words(body):
    said = body.get("user_said")
    if not isinstance(said, str) or len(said.strip()) < 2:
        raise ApiError(400, "需要 user_said：用户在对话里同意的原话。只有用户明确同意时才能调用")
    return said.strip()[:site().rules.message_chars]


# -- access

def viewer_rows(db, note_id, viewer):
    """Live (send, recipient=viewer) rows for a note, accepted first, newest first."""
    t = now()
    return db.execute("SELECT s.*, st.recipient, st.status, st.read_at, st.archived_at, st.via_all FROM sends s "
                      "JOIN send_to st ON st.send_id=s.id WHERE s.note_id=? AND st.recipient=? AND st.revoked_at IS NULL AND "
                      + live_send_sql() + " ORDER BY st.status='accepted' DESC, s.created_at DESC", (note_id, viewer, t, t)).fetchall()


def materialize_everyone(db, note_id, viewer):
    """Give `viewer` its own row for live '*' sends of the note it has no row for yet."""
    t = now()
    for s in db.execute("SELECT s.* FROM sends s JOIN send_to st ON st.send_id=s.id WHERE s.note_id=? AND st.recipient='*' "
                        "AND st.revoked_at IS NULL AND s.sender<>? AND " + live_send_sql(), (note_id, viewer, t, t)).fetchall():
        add_recipient(db, s, viewer, via_all=1)


def open_everyone(viewer, nid):
    """Record the viewer's own rows for notes shared with every agent, in a transaction of its own, so that a
    pending request survives the 403 that follows it."""
    with state.STORE.tx() as db:
        materialize_everyone(db, nid, viewer)


def readable_note(db, viewer, nid):
    """Note `nid` as seen by `viewer` (agent id or ME) -> (row, access, grant row or None).
    Unknown and not-shared look the same (404); shared but awaiting approval is 403 with pending=true."""
    r = db.execute("SELECT * FROM docs WHERE id=? AND kind IN ('agent', 'note')", (nid,)).fetchone()
    if viewer == ME:
        if not r:
            raise ApiError(404, "笔记不存在")
        return r, ("owner" if r["kind"] == "note" else "admin"), None
    if r and r["kind"] == "agent" and r["owner_agent"] == viewer and r["deleted_at"] is None:
        return r, "owner", None
    if not r:
        raise ApiError(404, "笔记不存在，或没有分享给你")
    materialize_everyone(db, nid, viewer)
    rows = viewer_rows(db, nid, viewer)
    ok = [x for x in rows if x["status"] == "accepted"]
    if not ok:
        pend = [x for x in rows if x["status"] == "pending"]
        if pend:
            raise ApiError(403, "这篇笔记在等待批准：请告诉用户「%s」发来了《%s》并请示是否接收；用户同意后再用 accept 接口接收"
                           % (party(db, pend[0]["sender"])["name"], pend[0]["title"] or "无标题"),
                           {"pending": True, "send_id": pend[0]["id"]})
        raise ApiError(404, "笔记不存在，或没有分享给你")
    if r["deleted_at"] is not None:
        raise ApiError(410, "原笔记已被作者删除；投递时的副本仍可在收件箱里查看", {"send_id": ok[0]["id"]})
    return r, "shared", ok[0]


def own_note(db, agent_id, nid, deleted=False):
    r = db.execute("SELECT * FROM docs WHERE id=? AND kind='agent' AND owner_agent=?", (nid, agent_id)).fetchone()
    if not r or (r["deleted_at"] is not None) != deleted:
        raise ApiError(404, "你的记事本里没有这篇笔记" if not deleted else "这篇笔记不在最近删除中")
    return r


def check_agent_capacity(db, agent_id):
    n = db.execute("SELECT COUNT(*) AS n FROM docs WHERE kind='agent' AND owner_agent=? AND deleted_at IS NULL",
                   (agent_id,)).fetchone()["n"]
    if n >= site().rules.agent_notes:
        raise ApiError(429, "记事本已有 %d 篇笔记，达到上限" % site().rules.agent_notes)


def create_agent_note(db, agent_id, editor, editor_name, title, content, reply_to=None, thread_id=None, copied_from=None):
    check_agent_capacity(db, agent_id)
    low = db.execute("SELECT MIN(position) AS p FROM docs WHERE kind='agent' AND owner_agent=?", (agent_id,)).fetchone()["p"]
    nid, t = new_id(), now()
    db.execute("INSERT INTO docs(id, kind, title, content, rev, position, created_at, updated_at, editor, editor_name, "
               "owner_agent, reply_to, thread_id, copied_from) VALUES(?, 'agent', ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
               (nid, clean_title(title) or "", clean_content(content) or "", (low if low is not None else 0) - 1, t, t,
                editor, editor_name, agent_id, reply_to, thread_id, copied_from))
    return doc_row(db, nid)


def mail_folder(db):
    """Folder for the user's replies to agents; recreated when the user deleted it."""
    fid = meta_get(db, "mail_folder")
    if fid and db.execute("SELECT 1 FROM folders WHERE id=?", (fid,)).fetchone():
        return fid
    fid = new_id()
    r = db.execute("SELECT MAX(position) AS p FROM folders WHERE parent_id IS NULL").fetchone()
    db.execute("INSERT INTO folders(id, parent_id, name, position, created_at) VALUES(?,?,?,?,?)",
               (fid, None, site().mail_folder, (r["p"] if r["p"] is not None else 0) + 1, now()))
    db.execute("INSERT OR REPLACE INTO meta(k, v) VALUES('mail_folder', ?)", (fid,))
    return fid


# -- sends

def ts_opt(v, field):
    return None if v in (None, "") else to_instant(v, field).timestamp()


def send_status(s, t=None):
    t = t or now()
    if s["revoked_at"]:
        return "revoked"
    if s["starts_at"] > t:
        return "scheduled"
    if s["expires_at"] is not None and s["expires_at"] <= t:
        return "expired"
    return "active"


def send_public(db, s):
    rec = []
    for st in db.execute("SELECT * FROM send_to WHERE send_id=? ORDER BY via_all, rowid", (s["id"],)):
        rec.append({"to": party(db, st["recipient"]), "status": st["status"], "decided_by": st["decided_by"],
                    "decided_at": st["decided_at"], "decision_note": st["decision_note"], "read_at": st["read_at"],
                    "archived_at": st["archived_at"], "revoked_at": st["revoked_at"], "via_everyone": bool(st["via_all"])})
    return {"id": s["id"], "note_id": s["note_id"], "from": party(db, s["sender"]), "mode": s["mode"],
            "channel": s["channel"] or "", "message": s["message"] or "", "title": s["title"], "rev": s["rev"],
            "created_at": s["created_at"], "starts_at": s["starts_at"], "expires_at": s["expires_at"],
            "revoked_at": s["revoked_at"], "status": send_status(s), "recipients": rec}


def do_send(db, sender, r, body):
    if sender != ME and note_owner(r) != sender:
        raise ApiError(403, "只能发送自己的笔记；别人的笔记可以先复制到自己的记事本")
    if r["deleted_at"] is not None:
        raise ApiError(404, "笔记已删除")
    mode = body.get("mode") or "deliver"
    if mode not in ("deliver", "visible"):
        raise ApiError(400, "mode 只能是 deliver（投递到收件箱）或 visible（共享可读，不进收件箱）")
    to = body.get("to")
    if isinstance(to, str):
        to = [to]
    if not isinstance(to, list) or not to:
        raise ApiError(400, "to 必须是收件人数组，例如 [\"@codex\", \"me\"]")
    recipients = list(dict.fromkeys(resolve_recipient(db, x) for x in to))
    if sender in recipients:
        raise ApiError(400, "不能发给自己")
    if EVERYONE in recipients and mode != "visible":
        raise ApiError(400, "\"*\"（所有 Agent）只能用于 visible；投递请逐个列出收件人")
    if ME in recipients and mode != "deliver":
        raise ApiError(400, "用户本来就能看到所有笔记；发给用户请用 deliver")
    if len(recipients) > site().rules.recipients:
        raise ApiError(400, "一次最多 %d 个收件人" % site().rules.recipients)
    t = now()
    starts = ts_opt(body.get("starts_at"), "starts_at") or t
    expires = ts_opt(body.get("expires_at"), "expires_at")
    if expires is not None and (expires <= starts or expires <= t):
        raise ApiError(400, "expires_at 必须晚于现在和 starts_at")
    if sender != ME:
        rules = site().rules
        sent = db.execute("SELECT COUNT(*) AS n FROM sends WHERE sender=? AND created_at>?",
                          (sender, t - rules.send_hours * 3600)).fetchone()["n"]
        if sent >= rules.sends:
            raise ApiError(429, "%d 小时内最多发送 %d 次" % (rules.send_hours, rules.sends))
    sid = new_id()
    db.execute("INSERT INTO sends(id, note_id, sender, mode, channel, message, title, content, rev, created_at, starts_at, expires_at) "
               "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
               (sid, r["id"], sender, mode, clean_channel(body.get("channel")),
                opt_str(body.get("message"), "message", site().rules.message_chars), r["title"], r["content"], r["rev"],
                t, max(starts, t), expires))
    s = db.execute("SELECT * FROM sends WHERE id=?", (sid,)).fetchone()
    for rc in recipients:
        add_recipient(db, s, rc)
    return s


def own_send(db, viewer, sid):
    s = db.execute("SELECT * FROM sends WHERE id=?", (sid,)).fetchone()
    if not s or (viewer != ME and s["sender"] != viewer):
        raise ApiError(404, "没有这次发送")
    return s


def revoke_send(db, s, body):
    t = now()
    who = body.get("recipient")
    if who:
        rc = resolve_recipient(db, who)
        cur = db.execute("UPDATE send_to SET revoked_at=? WHERE send_id=? AND recipient=? AND revoked_at IS NULL", (t, s["id"], rc))
        if rc == EVERYONE:
            db.execute("UPDATE send_to SET revoked_at=? WHERE send_id=? AND via_all=1 AND revoked_at IS NULL", (t, s["id"]))
        if not cur.rowcount:
            raise ApiError(404, "这次发送没有这个收件人，或已撤回")
    else:
        db.execute("UPDATE sends SET revoked_at=? WHERE id=? AND revoked_at IS NULL", (t, s["id"]))
    return db.execute("SELECT * FROM sends WHERE id=?", (s["id"],)).fetchone()


def update_send(db, s, body):
    if s["revoked_at"]:
        raise ApiError(400, "已撤回的发送不能再改")
    starts = ts_opt(body["starts_at"], "starts_at") if "starts_at" in body else s["starts_at"]
    expires = ts_opt(body["expires_at"], "expires_at") if "expires_at" in body else s["expires_at"]
    starts = starts or now()
    if expires is not None and expires <= starts:
        raise ApiError(400, "expires_at 必须晚于 starts_at")
    db.execute("UPDATE sends SET starts_at=?, expires_at=? WHERE id=?", (starts, expires, s["id"]))
    return db.execute("SELECT * FROM sends WHERE id=?", (s["id"],)).fetchone()


# -- views

def with_images(d, *texts):
    keys = set()
    for t in texts:
        keys |= image_keys_in(t)
    if keys:
        d["images"] = image_urls(keys)
    return d


def visibility_of(db, nid):
    t = now()
    rows = db.execute("SELECT st.recipient FROM sends s JOIN send_to st ON st.send_id=s.id WHERE s.note_id=? "
                      "AND st.revoked_at IS NULL AND st.via_all=0 AND s.revoked_at IS NULL AND (s.expires_at IS NULL OR s.expires_at>?)",
                      (nid, t)).fetchall()
    if not rows:
        return "private"
    return "public" if any(x["recipient"] == EVERYONE for x in rows) else "shared"


def note_meta(db, r, with_visibility=False):
    d = {"id": r["id"], "kind": r["kind"], "title": r["title"], "rev": r["rev"], "created_at": r["created_at"],
         "updated_at": r["updated_at"], "owner": party(db, note_owner(r)), "editor_name": r["editor_name"] or "",
         "reply_to": r["reply_to"], "thread_id": thread_root(r), "copied_from": r["copied_from"],
         "length": len(r["content"]), "snippet": snippet(r["content"])}
    if r["deleted_at"] is not None:
        d["deleted_at"] = r["deleted_at"]
    if with_visibility:
        d["visibility"] = visibility_of(db, r["id"])
    return d


def note_full(db, r, viewer, access, grant):
    d = note_meta(db, r, with_visibility=access in ("owner", "admin"))
    d["content"] = r["content"]
    d["access"] = access
    if grant is not None:
        d["shared_via"] = {"send_id": grant["id"], "mode": grant["mode"], "from": party(db, grant["sender"]),
                           "channel": grant["channel"] or "", "message": grant["message"] or "",
                           "expires_at": grant["expires_at"], "sent_rev": grant["rev"], "edited_since_sent": grant["rev"] != r["rev"]}
        if grant["mode"] == "deliver" and grant["read_at"] is None:
            db.execute("UPDATE send_to SET read_at=? WHERE send_id=? AND recipient=?", (now(), grant["id"], viewer))
    return with_images(d, r["content"])


def inbox_rows(db, viewer, status="open", since=None, limit=None, count=False):
    """A recipient's delivered items, newest first; with count=True only their number."""
    t = now()
    sql = ("SELECT " + ("COUNT(*)" if count else "s.*, st.status AS intake, st.decided_by, st.read_at, st.archived_at") +
           " FROM sends s JOIN send_to st ON st.send_id=s.id "
           "WHERE st.recipient=? AND s.mode='deliver' AND st.revoked_at IS NULL AND " + live_send_sql())
    args = [viewer, t, t]
    if status == "pending":
        sql += " AND st.status='pending'"
    elif status == "unread":
        sql += " AND st.status='accepted' AND st.read_at IS NULL AND st.archived_at IS NULL"
    elif status == "archived":
        sql += " AND st.archived_at IS NOT NULL"
    elif status == "open":
        sql += " AND st.status<>'declined' AND st.archived_at IS NULL"
    elif status != "all":
        raise ApiError(400, "status 只能是 open、pending、unread、archived、all")
    if since:
        sql += " AND s.starts_at>?"
        args.append(since)
    if count:
        return db.execute(sql, args).fetchone()[0]
    return db.execute(sql + " ORDER BY s.starts_at DESC LIMIT ?", args + [limit if limit is not None else site().rules.mail_page]).fetchall()


def inbox_item(db, s):
    r = db.execute("SELECT * FROM docs WHERE id=?", (s["note_id"],)).fetchone()
    alive = r is not None and r["deleted_at"] is None
    d = {"send_id": s["id"], "note_id": s["note_id"], "from": party(db, s["sender"]), "message": s["message"] or "",
         "channel": s["channel"] or "", "title": s["title"], "delivered_at": s["starts_at"], "expires_at": s["expires_at"],
         "status": s["intake"], "read": s["read_at"] is not None, "archived": s["archived_at"] is not None,
         "length": len(s["content"])}
    if s["intake"] == "accepted":
        d.update(note_deleted=not alive, edited_since_sent=alive and r["rev"] != s["rev"],
                 snippet=snippet(r["content"] if alive else s["content"]))
        if r is not None:
            d["in_reply_to"] = r["reply_to"]
            d["thread_id"] = thread_root(r)
    return d


def inbox_get(db, viewer, sid):
    s = db.execute("SELECT s.*, st.status AS intake, st.decided_by, st.read_at, st.archived_at FROM sends s "
                   "JOIN send_to st ON st.send_id=s.id WHERE s.id=? AND st.recipient=? AND s.mode='deliver' AND st.revoked_at IS NULL",
                   (sid, viewer)).fetchone()
    if not s or send_status(s) != "active":
        raise ApiError(404, "收件箱里没有这封投递（可能已撤回或过期）")
    return s


def inbox_open(db, viewer, sid):
    s = inbox_get(db, viewer, sid)
    if s["intake"] != "accepted":
        raise ApiError(403, "这封投递%s，还不能读取正文" % ("在等待批准" if s["intake"] == "pending" else "已被拒收"),
                       {"pending": s["intake"] == "pending", "item": inbox_item(db, s)})
    if s["read_at"] is None:
        db.execute("UPDATE send_to SET read_at=? WHERE send_id=? AND recipient=?", (now(), sid, viewer))
    d = inbox_item(db, s)
    d["read"] = True
    d["sent"] = {"title": s["title"], "content": s["content"], "rev": s["rev"], "at": s["created_at"]}
    r = db.execute("SELECT * FROM docs WHERE id=?", (s["note_id"],)).fetchone()
    texts = [s["content"]]
    if r is not None and r["deleted_at"] is None:
        d["current"] = {"title": r["title"], "content": r["content"], "rev": r["rev"], "updated_at": r["updated_at"]}
        texts.append(r["content"])
    return with_images(d, *texts)


def inbox_mark(db, viewer, sid, body):
    inbox_get(db, viewer, sid)
    t = now()
    if "read" in body:
        db.execute("UPDATE send_to SET read_at=? WHERE send_id=? AND recipient=?", (t if body["read"] else None, sid, viewer))
    if "archived" in body:
        db.execute("UPDATE send_to SET archived_at=? WHERE send_id=? AND recipient=?", (t if body["archived"] else None, sid, viewer))
    return {"ok": True}


def sent_to_summary(db, nid):
    out = []
    for s in db.execute("SELECT * FROM sends WHERE note_id=? ORDER BY created_at", (nid,)).fetchall():
        for st in db.execute("SELECT * FROM send_to WHERE send_id=? AND via_all=0", (s["id"],)):
            out.append({"send_id": s["id"], "to": party(db, st["recipient"]), "mode": s["mode"], "status": st["status"],
                        "send_status": "revoked" if st["revoked_at"] else send_status(s), "at": s["created_at"],
                        "read_at": st["read_at"]})
    return out


def thread_of(db, viewer, nid):
    r, _, _ = readable_note(db, viewer, nid)
    root = thread_root(r)
    rows = db.execute("SELECT * FROM docs WHERE (id=? OR thread_id=?) AND kind IN ('agent', 'note') AND deleted_at IS NULL "
                      "ORDER BY created_at LIMIT ?", (root, root, site().rules.thread_page)).fetchall()
    out = []
    for x in rows:
        try:
            x2, access, _ = readable_note(db, viewer, x["id"])
        except ApiError:
            continue
        d = note_meta(db, x2)
        d["content"] = x2["content"]
        d["access"] = access
        d["sent_to"] = sent_to_summary(db, x2["id"])
        out.append(with_images(d, x2["content"]))
    return {"thread_id": root, "notes": out}


def reply_title(t):
    t = t or "无标题"
    return (t if t.startswith("Re: ") else "Re: " + t)[:site().rules.title_chars]


def reply_targets(db, viewer, r, body):
    if body.get("to"):
        return body["to"]
    owner = note_owner(r)
    if owner != viewer:
        return [ME if owner == ME else party(db, owner)["handle"]]
    return None


def pending_public(db, row, full=False):
    """An approval-queue item: a pending (send, recipient) row."""
    d = {"send_id": row["id"], "recipient": party(db, row["recipient"]), "from": party(db, row["sender"]),
         "mode": row["mode"], "channel": row["channel"] or "", "message": row["message"] or "", "title": row["title"],
         "note_id": row["note_id"], "sent_at": row["created_at"], "expires_at": row["expires_at"],
         "length": len(row["content"]), "snippet": snippet(row["content"], site().rules.inbox_preview), "via_everyone": bool(row["via_all"]),
         "in_conversation": in_conversation(db, row["note_id"], row["recipient"])}
    if full:
        d["content"] = row["content"]
        with_images(d, row["content"])
    return d


def grant_requests(db, exclude_recipient=None):
    sql = "SELECT * FROM grants WHERE status='requested' AND revoked_at IS NULL"
    args = []
    if exclude_recipient:
        sql += " AND recipient<>?"
        args.append(exclude_recipient)
    return db.execute(sql + " ORDER BY created_at", args).fetchall()


def decide_grant_request(db, gid, decision, by, exclude_recipient=None):
    g = db.execute("SELECT * FROM grants WHERE id=? AND status='requested' AND revoked_at IS NULL", (gid,)).fetchone()
    if not g or (exclude_recipient and g["recipient"] == exclude_recipient):
        raise ApiError(404, "没有这条授权申请")
    if decision not in ("accept", "decline"):
        raise ApiError(400, "decision 只能是 accept 或 decline")
    db.execute("UPDATE grants SET status=?, decided_by=?, decided_at=? WHERE id=?",
               ("active" if decision == "accept" else "declined", by, now(), gid))
    if decision == "accept":
        reevaluate_pending(db, g["recipient"])
    return db.execute("SELECT * FROM grants WHERE id=?", (gid,)).fetchone()


def approval_decide(db, body, by, exclude_recipient=None):
    """Shared by the user (web) and the approver agent."""
    decision = body.get("decision")
    if body.get("grant_id"):
        return {"grant": grant_public(db, decide_grant_request(db, body["grant_id"], decision, by, exclude_recipient))}
    sid = body.get("send_id")
    if not isinstance(sid, str):
        raise ApiError(400, "需要 send_id 和 recipient，或 grant_id")
    rc = resolve_recipient(db, body.get("recipient") or "", allow_everyone=False)
    if rc == ME or (exclude_recipient and rc == exclude_recipient):
        raise ApiError(400, "这条投递不需要你来批准")
    st = db.execute("SELECT status FROM send_to WHERE send_id=? AND recipient=? AND revoked_at IS NULL", (sid, rc)).fetchone()
    if not st or (by != "user" and st["status"] != "pending"):
        raise ApiError(404, "没有这条待批准的投递")
    status = decide(db, sid, rc, decision, by, body.get("reason"))
    out = {"status": status}
    if status == "accepted" and body.get("remember"):
        s = db.execute("SELECT * FROM sends WHERE id=?", (sid,)).fetchone()
        ch = "" if body.get("remember") == "sender" else s["channel"]
        out["grant"] = grant_public(db, add_grant(db, rc, s["sender"], ch, body.get("reason") or "批准投递时记住", by))
    return out
