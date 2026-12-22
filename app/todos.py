"""To-do model: scope, rows, history, request fields."""

import json
import re
import uuid

from .config import site, EXT_KEY_RE, HUMAN, PUBLIC_NAME, TODO_SCOPE, TODO_SNAP
from .settings import normalize_source
from .util import ApiError, new_id, now
from .db import meta_get
from .dates import (
    site_now, due_instant, iso_site, next_occurrence, occurrences, parse_rrule,
    remind_instant, rrule_text, rule_from_value, rule_label, rule_public, to_date,
    to_hm, to_instant)
from .todo_text import parse_date_text


# ---------------------------------------------------------------- todos (human + agent)


def has_todo_scope(db, connection_id):
    return db.execute("SELECT 1 FROM connection_docs WHERE connection_id=? AND doc_id=?",
                      (connection_id, TODO_SCOPE)).fetchone() is not None


def todo_actor(req, db):
    """Who is acting on the to-do list; agents need the list in their share scope."""
    if req.agent:
        if not has_todo_scope(db, req.agent["id"]):
            raise ApiError(403, "提醒（待办清单）不在本次分享范围内")
        return req.agent["editor"], req.agent["name"]
    return HUMAN, site().owner_name


def clean_todo_text(t, previous=""):
    if not isinstance(t, str):
        raise ApiError(400, "title 必须是字符串")
    t = re.sub(r"\s+", " ", t).strip()
    if not t:
        raise ApiError(400, "待办内容不能为空")
    if len(t) > max(site().rules.todo_chars, len(previous)):
        raise ApiError(400, "待办内容过长（最多 %d 字）" % site().rules.todo_chars)
    return t


def opt_str(v, field, limit, oneline=False):
    if v is None:
        return None
    if not isinstance(v, str):
        raise ApiError(400, "%s 必须是字符串" % field)
    v = normalize_source(v) if oneline else v.replace("\r\n", "\n").strip()
    if len(v) > limit:
        raise ApiError(400, "%s 过长（最多 %d 字）" % (field, limit))
    return v or None


# -- rows, snapshots, history

def todo_get(db, tid):
    return db.execute("SELECT * FROM todos WHERE id=?", (tid,)).fetchone()


def todo_row(db, tid, deleted=False):
    r = todo_get(db, tid)
    if not r or (r["deleted_at"] is not None) != deleted:
        raise ApiError(404, "待办不存在" if not deleted else "这条待办不在最近删除中")
    return r


def todo_snap(r):
    return {k: r[k] for k in TODO_SNAP}


def ext_ids(raw):
    try:
        v = json.loads(raw or "{}")
        return v if isinstance(v, dict) else {}
    except ValueError:
        return {}


def todo_public(r, now_dt=None):
    now_dt = now_dt or site_now()
    rule = parse_rrule(r["rrule"]) if r["rrule"] else None
    due = rem = None
    overdue = False
    if r["due_date"]:
        dd = to_date(r["due_date"])
        due = due_instant(dd, r["due_time"])
        rem = remind_instant(dd, r["due_time"], r["alert_minutes"])
        if r["done_at"] is None and r["deleted_at"] is None:
            overdue = due.timestamp() < now_dt.timestamp() if r["due_time"] else dd < now_dt.date()
    d = {
        "id": r["id"], "title": r["text"], "text": r["text"], "notes": r["notes"] or "",
        "due_date": r["due_date"], "due_time": r["due_time"], "all_day": bool(r["due_date"] and not r["due_time"]),
        "due_at": iso_site(due), "alert_minutes": r["alert_minutes"], "remind_at": iso_site(rem),
        "rrule": r["rrule"], "repeat": rule_public(rule) if rule else None, "repeat_label": rule_label(rule) if rule else "",
        "overdue": overdue,
        "done": r["done_at"] is not None, "done_at": r["done_at"],
        "archived": r["archived_at"] is not None, "archived_at": r["archived_at"],
        "deleted": r["deleted_at"] is not None,
        "series_id": r["series_id"],
        "source": r["source"], "source_text": r["source_text"],
        "needs_review": bool(r["needs_review"]), "review_note": r["review_note"],
        "external_ids": ext_ids(r["external_ids"]),
        "version": r["version"], "seq": r["seq"], "position": r["position"],
        "created_at": r["created_at"], "updated_at": r["updated_at"], "created_by": r["creator_name"] or "",
        "editor_name": r["editor_name"] or "", "editor_is_agent": bool(r["editor"] and r["editor"] != HUMAN),
    }
    if r["deleted_at"] is not None:
        d["deleted_at"] = r["deleted_at"]
    return d


def todo_counts(db):
    r = db.execute(
        "SELECT SUM(deleted_at IS NULL AND done_at IS NULL) AS open, "
        "SUM(deleted_at IS NULL AND done_at IS NOT NULL AND archived_at IS NULL) AS done, "
        "SUM(deleted_at IS NULL AND archived_at IS NOT NULL) AS archived, "
        "SUM(deleted_at IS NOT NULL) AS deleted, "
        "SUM(deleted_at IS NULL AND done_at IS NULL AND needs_review=1) AS review FROM todos").fetchone()
    return {"open_count": r["open"] or 0, "done_count": r["done"] or 0, "archived_count": r["archived"] or 0,
            "deleted_count": r["deleted"] or 0, "needs_review_count": r["review"] or 0}


def next_seq(db):
    r = db.execute("SELECT v FROM meta WHERE k='todo_seq'").fetchone()
    n = (int(r["v"]) if r else 0) + 1
    db.execute("INSERT OR REPLACE INTO meta(k, v) VALUES('todo_seq', ?)", (str(n),))
    return n


def todo_group():
    return uuid.uuid4().hex[:12]


def log_todo(db, tid, action, actor, before, after, vb, va, group):
    db.execute("INSERT INTO todo_history(todo_id, at, action, editor, editor_name, version_before, version_after, "
               "before, after, group_id) VALUES(?,?,?,?,?,?,?,?,?,?)",
               (tid, now(), action, actor[0], actor[1], vb, va,
                None if before is None else json.dumps(before, ensure_ascii=False),
                json.dumps(after, ensure_ascii=False), group))


def todo_set(db, r, changes, actor, action, group):
    """Apply column changes to a row: bumps version and change seq, records before/after in todo_history."""
    before = todo_snap(r)
    after = dict(before)
    after.update(changes)
    cols = [k for k in TODO_SNAP if after[k] != before[k]]
    if not cols:
        return r
    db.execute("UPDATE todos SET %s, version=version+1, seq=?, updated_at=?, editor=?, editor_name=? WHERE id=?"
               % ", ".join("%s=?" % c for c in cols),
               [after[c] for c in cols] + [next_seq(db), now(), actor[0], actor[1], r["id"]])
    log_todo(db, r["id"], action, actor, before, after, r["version"], r["version"] + 1, group)
    return todo_get(db, r["id"])


def todo_blank():
    d = {k: None for k in TODO_SNAP}
    d.update(notes="", needs_review=0, external_ids="{}")
    return d


def todo_insert(db, values, actor, group, position, action="create"):
    tid, t = new_id(), now()
    row = todo_blank()
    row.update(values)
    cols = list(TODO_SNAP) + ["id", "position", "created_at", "updated_at", "creator_name", "editor", "editor_name",
                              "version", "seq"]
    vals = [row[k] for k in TODO_SNAP] + [tid, position, t, t, actor[1], actor[0], actor[1], 1, next_seq(db)]
    db.execute("INSERT INTO todos(%s) VALUES(%s)" % (", ".join(cols), ", ".join("?" * len(cols))), vals)
    log_todo(db, tid, action, actor, None, {k: row[k] for k in TODO_SNAP}, None, 1, group)
    return todo_get(db, tid)


# -- request fields

def todo_fields(body, previous=None):
    """Writable fields present in a request body → {column: value}; each field validated on its own."""
    def limit(key, configured):
        return max(configured, len(previous[key] or "")) if previous else configured

    f = {}
    if "title" in body or "text" in body:
        f["text"] = clean_todo_text(body["title"] if "title" in body else body["text"], previous["text"] if previous else "")
    if "notes" in body:
        f["notes"] = opt_str(body["notes"], "notes", limit("notes", site().rules.notes_chars)) or ""
    if "due" in body:
        v = body["due"]
        if v in (None, ""):
            f["due_date"] = f["due_time"] = None
        elif isinstance(v, str) and re.match(r"^\d{4}-\d{2}-\d{2}$", v.strip()):
            f["due_date"], f["due_time"] = to_date(v, "due").isoformat(), None
        else:
            dt = to_instant(v, "due")
            f["due_date"], f["due_time"] = dt.date().isoformat(), dt.strftime("%H:%M")
    if "due_date" in body:
        v = body["due_date"]
        f["due_date"] = None if v in (None, "") else to_date(v).isoformat()
    if "due_time" in body:
        v = body["due_time"]
        f["due_time"] = None if v in (None, "") else to_hm(v)
    if "rrule" in body or "repeat" in body:
        v = body["rrule"] if "rrule" in body else body["repeat"]
        rule = None if v in (None, "", False) else rule_from_value(v)
        f["rrule"] = rrule_text(rule) if rule else None
        if (rule and rule["interval"] > site().rules.repeat_interval
                and (not previous or f["rrule"] != previous["rrule"])):
            raise ApiError(400, "重复间隔不能超过 %d" % site().rules.repeat_interval)
    if "alert_minutes" in body:
        v = body["alert_minutes"]
        if v is not None:
            if isinstance(v, bool) or not isinstance(v, (int, float)) or v != int(v) or not 0 <= v <= max(site().rules.max_alert, (previous["alert_minutes"] or 0) if previous else 0):
                raise ApiError(400, "alert_minutes 必须是 0 到 %d 的整数，或 null 表示不提醒" % site().rules.max_alert)
            v = int(v)
        f["alert_minutes"] = v
    if "source" in body:
        f["source"] = opt_str(body["source"], "source", limit("source", site().rules.source_name_chars), oneline=True)
    if "source_text" in body:
        f["source_text"] = opt_str(body["source_text"], "source_text", limit("source_text", site().rules.source_chars))
    if "needs_review" in body:
        f["needs_review"] = 1 if body["needs_review"] else 0
    if "review_note" in body:
        f["review_note"] = opt_str(body["review_note"], "review_note", limit("review_note", site().rules.review_chars), oneline=True)
    if "external_ids" in body:
        v = body["external_ids"]
        if not isinstance(v, dict):
            raise ApiError(400, "external_ids 必须是对象，例如 {\"calendar\": \"...\"}")
        existing = ext_ids(previous["external_ids"]) if previous else {}
        rules = site().rules
        for k, x in v.items():
            if not EXT_KEY_RE.fullmatch(k) or (k not in existing and len(k) > rules.external_system_chars):
                raise ApiError(400, "external_ids 的键只能用小写字母、数字和 _ . -（最长 %d）" % rules.external_system_chars)
            size = max(rules.external_id_chars, len(existing.get(k) or ""))
            if x is not None and (not isinstance(x, str) or not x or len(x) > size):
                raise ApiError(400, "external_ids 的值必须是 1 到 %d 字的字符串，或 null 表示删除" % rules.external_id_chars)
        f["external_ids"] = v
    return f


def todo_resolve(cur, f):
    """Merge validated fields into a snapshot and enforce the cross-field rules."""
    new = dict(cur)
    ext = f.get("external_ids")
    new.update({k: v for k, v in f.items() if k != "external_ids"})
    if ext is not None:
        merged = ext_ids(cur.get("external_ids"))
        for k, v in ext.items():
            if v is None:
                merged.pop(k, None)
            else:
                merged[k] = v
        new["external_ids"] = json.dumps(merged, ensure_ascii=False, sort_keys=True)
    if new["due_date"] is None:
        if f.get("due_time"):
            raise ApiError(400, "设置时间之前要先有日期（due_date）")
        if f.get("rrule"):
            raise ApiError(400, "设置重复之前要先有日期（due_date）")
        new["due_time"] = new["rrule"] = new["alert_minutes"] = None
    else:
        if cur.get("due_date") is None and "alert_minutes" not in f:
            new["alert_minutes"] = site().default_alert(new["due_time"])
        if new["rrule"]:
            rule = parse_rrule(new["rrule"])
            if rule["byday"]:
                first = next(occurrences(to_date(new["due_date"]), rule), None)
                if first:
                    new["due_date"] = first.isoformat()
    if "needs_review" in f and not new["needs_review"] and "review_note" not in f:
        new["review_note"] = None
    return new


def check_version(r, body):
    v = body.get("version")
    if v is None:
        return
    if isinstance(v, bool) or not (isinstance(v, int) or (isinstance(v, str) and v.isdigit())):
        raise ApiError(400, "version 必须是整数")
    if int(v) != r["version"]:
        raise ApiError(409, "这条待办在你读取之后被「%s」改过（当前 version=%d），请重新读取、合并后再提交"
                       % (r["editor_name"] or "其他人", r["version"]),
                       {"item": todo_public(r), "current_version": r["version"]})


def todo_create_values(item, is_agent):
    body = {"text": item} if isinstance(item, str) else item
    if not isinstance(body, dict):
        raise ApiError(400, "每条待办必须是文字或对象")
    if "title" not in body and "text" not in body:
        raise ApiError(400, "缺少 title")
    f = todo_fields(body)
    if body.get("parse_date") and not any(k in body for k in ("due", "due_date", "due_time")):
        p = parse_date_text(f["text"], site_now().date())
        if p.get("due_date"):
            if "source_text" not in f:
                f["source_text"] = opt_str(f["text"], "source_text", site().rules.source_chars)
            f.update(text=p["title"], due_date=p["due_date"], due_time=p["due_time"])
            if p.get("review_note"):
                f.update(needs_review=1, review_note=p["review_note"])
    new = todo_resolve(todo_blank(), f)
    new.update(done_at=None, archived_at=None, deleted_at=None, series_id=None)
    if not new["source"]:
        new["source"] = "agent" if is_agent else "web"
    return new


def todo_update(db, actor, r, body, group):
    check_version(r, body)
    new = todo_resolve(todo_snap(r), todo_fields(body, r))
    t = now()
    completed = None
    action = "update"
    if "done" in body:
        if body["done"]:
            if r["done_at"] is None:
                action = "complete"
                rule = parse_rrule(new["rrule"]) if new["rrule"] else None
                nxt = next_occurrence(to_date(new["due_date"]), rule, site_now().date()) if rule else None
                if nxt:
                    occ = {k: new[k] for k in ("text", "notes", "due_date", "due_time", "alert_minutes", "source", "source_text")}
                    occ.update(done_at=t, series_id=r["id"])
                    completed = todo_insert(db, occ, actor, group, r["position"], action="occurrence")
                    new["due_date"] = nxt.isoformat()
                    action = "repeat"
                else:
                    new["done_at"] = t
        elif r["done_at"] is not None:
            new["done_at"] = new["archived_at"] = None
            action = "reopen"
    if "archived" in body:
        if body["archived"]:
            if new["done_at"] is None:
                raise ApiError(400, "只有已完成的待办可以归档")
            if new["archived_at"] is None:
                new["archived_at"] = t
                action = "archive"
        else:
            new["archived_at"] = None
    return todo_set(db, r, new, actor, action, group), completed


def todo_delete(db, actor, r, body, group):
    check_version(r, body)
    return todo_set(db, r, {"deleted_at": now()}, actor, "delete", group)


def todo_restore(db, actor, r, group):
    return todo_set(db, r, {"deleted_at": None}, actor, "restore", group)


def todo_purge(db, rows):
    """Remove deleted to-dos and their history for good. The change feed's floor moves past them, so a client syncing
    from an older cursor is told to re-sync in full instead of missing the removal."""
    if not rows:
        return 0
    floor = max([r["seq"] for r in rows] + [int(meta_get(db, "todo_purged_seq") or 0)])
    db.execute("INSERT OR REPLACE INTO meta(k, v) VALUES('todo_purged_seq', ?)", (str(floor),))
    for r in rows:
        db.execute("DELETE FROM todos WHERE id=?", (r["id"],))
        db.execute("DELETE FROM todo_history WHERE todo_id=?", (r["id"],))
    return len(rows)


def todo_revert(db, actor, entries, group, force=False):
    """Undo history entries: each touched item goes back to its state before the first entry,
    unless it changed again after the last one (then 409 unless force)."""
    per = {}
    for entry in entries:
        tid = entry["todo_id"]
        if tid in per:
            per[tid][1] = entry
        else:
            per[tid] = [entry, entry]
    results = []
    for tid, (first, last) in per.items():
        r = todo_get(db, tid)
        res = {"id": tid}
        if r is None:
            res.update(ok=False, status=410, error="这条待办已被彻底清理，无法撤销")
        elif not force and r["version"] != last["version_after"]:
            res.update(ok=False, status=409, item=todo_public(r),
                       error="这条待办之后又被改过（当前 version=%d），没有撤销；确认要覆盖请加 force=true" % r["version"])
        else:
            target = json.loads(first["before"]) if first["before"] else None
            changes = {"deleted_at": r["deleted_at"] or now()} if target is None else {k: target.get(k) for k in TODO_SNAP}
            res.update(ok=True, status=200, item=todo_public(todo_set(db, r, changes, actor, "revert", group)))
        results.append(res)
    return results


def history_public(e):
    before = json.loads(e["before"]) if e["before"] else {}
    after = json.loads(e["after"]) if e["after"] else {}
    for side in (before, after):
        if "external_ids" in side:
            side["external_ids"] = ext_ids(side["external_ids"])
    changes = {}
    for k in TODO_SNAP:
        a, b = before.get(k), after.get(k)
        if e["before"] is None and b in (None, "", 0, {}):
            continue
        if a != b:
            changes[PUBLIC_NAME.get(k, k)] = {"from": a, "to": b}
    return {"id": e["id"], "todo_id": e["todo_id"], "title": after.get("text") or before.get("text") or "",
            "at": e["at"], "action": e["action"], "editor_name": e["editor_name"] or "",
            "editor_is_agent": bool(e["editor"] and e["editor"] != HUMAN),
            "version_before": e["version_before"], "version_after": e["version_after"],
            "group_id": e["group_id"], "changes": changes}
