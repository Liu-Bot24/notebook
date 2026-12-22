"""To-do routes (human and agent) and the calendar feed."""

import datetime
import hmac
import json
import re
import secrets
import time
import urllib.parse

from .calendar_zone import timezone_lines
from .policy import RULES
from .config import site
from .config import EXT_KEY_RE, HUMAN, TID, TODO_LIVE
from .util import ApiError, id_list, now
from .db import meta_get
from . import state
from .web import route
from .dates import site_now, due_instant, iso_site, occurrences, parse_rrule, remind_instant, to_date, to_instant
from .todos import (
    ext_ids, history_public, next_seq, todo_actor, todo_counts, todo_create_values,
    todo_delete, todo_get, todo_group, todo_insert, todo_public, todo_purge, todo_restore,
    todo_revert, todo_row, todo_set, todo_update)


# -- calendar feed (read-only iCalendar)

def ics_escape(s):
    return (s or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r\n", "\n").replace("\n", "\\n")


def ics_fold(line):
    out, cur, size = [], "", 0
    for ch in line:
        b = len(ch.encode("utf-8"))
        if size + b > (75 if not out else 74):
            out.append(cur)
            cur, size = "", 0
        cur += ch
        size += b
    out.append(cur)
    return "\r\n ".join(out)


def ics_duration(minutes):
    if minutes == 0:
        return "PT0S"
    sign, m = ("-" if minutes < 0 else ""), abs(minutes)
    d, rest = divmod(m, 1440)
    h, mi = divmod(rest, 60)
    s = "P" + ("%dD" % d if d else "")
    if h or mi:
        s += "T" + ("%dH" % h if h else "") + ("%dM" % mi if mi else "")
    return sign + s


def ics_utc(ts):
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(ts))


def build_ics(rows):
    host = urllib.parse.urlsplit(site().public_url).hostname or "notebook"
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//notebook//reminders//ZH", "CALSCALE:GREGORIAN",
             "METHOD:PUBLISH", "X-WR-CALNAME:提醒", "X-WR-TIMEZONE:" + site().timezone,
             f"REFRESH-INTERVAL;VALUE=DURATION:PT{site().rules.calendar_refresh}M",
             f"X-PUBLISHED-TTL:PT{site().rules.calendar_refresh}M"]
    lines.extend(timezone_lines(site_now().year))
    for r in rows:
        d = to_date(r["due_date"])
        done = r["done_at"] is not None
        ev = ["BEGIN:VEVENT", "UID:%s@%s" % (r["id"], host), "DTSTAMP:" + ics_utc(r["updated_at"]),
              "LAST-MODIFIED:" + ics_utc(r["updated_at"]), "SEQUENCE:%d" % r["version"],
              "SUMMARY:" + ics_escape(("✓ " if done else "") + r["text"])]
        if r["due_time"]:
            ev += ["DTSTART;TZID=%s:%s" % (site().timezone, due_instant(d, r["due_time"]).strftime("%Y%m%dT%H%M%S")), "DURATION:PT30M"]
        else:
            ev += ["DTSTART;VALUE=DATE:" + d.strftime("%Y%m%d"),
                   "DTEND;VALUE=DATE:" + (d + datetime.timedelta(days=1)).strftime("%Y%m%d"), "TRANSP:TRANSPARENT"]
        if r["notes"]:
            ev.append("DESCRIPTION:" + ics_escape(r["notes"]))
        if r["rrule"] and not done:
            rule = parse_rrule(r["rrule"])
            rr = "FREQ=%s;INTERVAL=%d" % (rule["freq"], rule["interval"])
            if rule["byday"]:
                rr += ";BYDAY=" + ",".join(rule["byday"])
            if rule["until"]:
                if r["due_time"]:  # RFC 5545: with a TZID start, UNTIL is a UTC date-time
                    end = datetime.datetime.combine(rule["until"], datetime.time(23, 59, 59), site().zone)
                    rr += ";UNTIL=" + end.astimezone(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
                else:
                    rr += ";UNTIL=" + rule["until"].strftime("%Y%m%d")
            ev.append("RRULE:" + rr)
        if r["alert_minutes"] is not None and not done:
            trig = -r["alert_minutes"] if r["due_time"] else site().allday_remind - r["alert_minutes"]
            ev += ["BEGIN:VALARM", "ACTION:DISPLAY", "DESCRIPTION:" + ics_escape(r["text"]),
                   "TRIGGER:" + ics_duration(trig), "END:VALARM"]
        ev.append("END:VEVENT")
        lines += ev
    lines.append("END:VCALENDAR")
    return "".join(ics_fold(x) + "\r\n" for x in lines)


def calendar_info(db):
    tok = meta_get(db, "ics_token")
    if not tok:
        return {"enabled": False}
    url = "%s/api/calendar/%s.ics" % (site().public_url, tok)
    return {"enabled": True, "url": url, "webcal": re.sub(r"^https?://", "webcal://", url)}


# -- routes (specific paths first; item routes only match 16-hex ids)

def todo_route(method, suffix=""):
    def register(fn):
        route(method, "/api/agent/todos" + suffix, auth="agent")(fn)
        return route(method, "/api/todos" + suffix)(fn)
    return register


@todo_route("GET")
def r_todos(req, body):
    with state.STORE.tx() as db:
        todo_actor(req, db)
        open_rows = db.execute("SELECT * FROM todos WHERE %s AND done_at IS NULL ORDER BY position, created_at" % TODO_LIVE).fetchall()
        done_rows = db.execute("SELECT * FROM todos WHERE %s AND done_at IS NOT NULL ORDER BY done_at DESC" % TODO_LIVE).fetchall()
        if (req.query.get("sort") or [""])[0] == "due":
            open_rows.sort(key=lambda r: (r["due_date"] is None, r["due_date"] or "", r["due_time"] or "", r["position"]))
        n = site_now()
        out = {"items": [todo_public(r, n) for r in open_rows + done_rows], "timezone": site().timezone, "now": iso_site(n)}
        out.update(todo_counts(db))
        return out


@todo_route("GET", "/archived")
def r_todos_archived(req, body):
    with state.STORE.tx() as db:
        todo_actor(req, db)
        rows = db.execute("SELECT * FROM todos WHERE deleted_at IS NULL AND archived_at IS NOT NULL ORDER BY archived_at DESC").fetchall()
        return {"items": [todo_public(r) for r in rows]}


@todo_route("GET", "/deleted")
def r_todos_deleted(req, body):
    with state.STORE.tx() as db:
        todo_actor(req, db)
        rows = db.execute("SELECT * FROM todos WHERE deleted_at IS NOT NULL ORDER BY deleted_at DESC").fetchall()
        return {"items": [todo_public(r) for r in rows], "keep_days": site().rules.trash_days}


@route("POST", "/api/todos/deleted/purge")
def r_todos_purge(req, body):
    """Permanently remove to-dos from 最近删除: {"ids": [...]} or {"all": true}. Web UI only: agents can delete and
    restore, not purge."""
    with state.STORE.tx() as db:
        if body.get("all") is True:
            rows = db.execute("SELECT id, seq FROM todos WHERE deleted_at IS NOT NULL").fetchall()
        else:
            found = (db.execute("SELECT id, seq FROM todos WHERE id=? AND deleted_at IS NOT NULL", (i,)).fetchone()
                     for i in dict.fromkeys(id_list(body)))
            rows = [r for r in found if r]
        return {"ok": True, "purged": todo_purge(db, rows)}


@todo_route("GET", "/changes")
def r_todo_changes(req, body):
    try:
        since = int((req.query.get("since") or ["0"])[0])
        limit = max(1, min(int((req.query.get("limit") or [site().rules.changes_page])[0]), RULES["changes_page"][2]))
    except ValueError:
        raise ApiError(400, "since 和 limit 必须是整数")
    with state.STORE.tx() as db:
        todo_actor(req, db)
        purged = int(meta_get(db, "todo_purged_seq") or 0)
        if since < purged:
            raise ApiError(410, "这个游标之后有删除记录已被清理，请用 since=0 重新全量同步",
                           {"full_resync": True, "min_since": purged})
        rows = db.execute("SELECT * FROM todos WHERE seq > ? ORDER BY seq LIMIT ?", (since, limit + 1)).fetchall()
        more = len(rows) > limit
        rows = rows[:limit]
        cursor = rows[-1]["seq"] if rows else max(since, int(meta_get(db, "todo_seq") or 0))
        n = site_now()
        return {"items": [todo_public(r, n) for r in rows], "cursor": cursor, "has_more": more,
                "timezone": site().timezone, "now": iso_site(n)}


@todo_route("GET", "/due")
def r_todo_due(req, body):
    n = site_now()
    q = lambda k: (req.query.get(k) or [None])[0]  # noqa: E731
    frm = to_instant(q("from"), "from") if q("from") else n
    to = to_instant(q("to"), "to") if q("to") else frm + datetime.timedelta(days=site().rules.due_default_days)
    field = q("field") or "remind"
    if field not in ("remind", "due"):
        raise ApiError(400, "field 只能是 remind 或 due")
    start_ts, end_ts = frm.timestamp(), to.timestamp()
    if end_ts <= start_ts or to - frm > datetime.timedelta(days=site().rules.due_days):
        raise ApiError(400, "时间窗口必须为正，且不超过 %d 天" % site().rules.due_days)
    entries = []
    with state.STORE.tx() as db:
        todo_actor(req, db)
        rows = db.execute("SELECT * FROM todos WHERE %s AND done_at IS NULL AND due_date IS NOT NULL" % TODO_LIVE).fetchall()
        for r in rows:
            if field == "remind" and r["alert_minutes"] is None:
                continue
            start = to_date(r["due_date"])
            if r["rrule"]:
                stop = (to + datetime.timedelta(minutes=r["alert_minutes"] or 0)).date() + datetime.timedelta(days=1)
                dates = occurrences(start, parse_rrule(r["rrule"]), stop, near=frm.date() - datetime.timedelta(days=1))
            else:
                dates = [start]
            item = None
            for d in dates:
                due = due_instant(d, r["due_time"])
                rem = remind_instant(d, r["due_time"], r["alert_minutes"])
                inst = rem if field == "remind" else due
                if inst.timestamp() >= end_ts:
                    break
                if inst.timestamp() < start_ts:
                    continue
                item = item or todo_public(r, n)
                entries.append({"key": "%s@%s" % (r["id"], d.isoformat()), "todo_id": r["id"],
                                "occurrence_date": d.isoformat(), "due_at": iso_site(due), "remind_at": iso_site(rem),
                                "all_day": not r["due_time"], "title": r["text"], "item": item})
    entries.sort(key=lambda e: datetime.datetime.fromisoformat(e["remind_at" if field == "remind" else "due_at"]))
    return {"items": entries, "from": iso_site(frm), "to": iso_site(to), "field": field, "timezone": site().timezone}


@todo_route("GET", "/lookup")
def r_todo_lookup(req, body):
    system = (req.query.get("system") or [""])[0]
    ext = (req.query.get("external_id") or [""])[0]
    if len(system) > RULES["external_system_chars"][2] or not EXT_KEY_RE.fullmatch(system) or not ext:
        raise ApiError(400, "需要 system 和 external_id 参数")
    with state.STORE.tx() as db:
        todo_actor(req, db)
        rows = db.execute("SELECT * FROM todos WHERE external_ids LIKE ?", ("%" + json.dumps(ext, ensure_ascii=False)[1:-1] + "%",)).fetchall()
        return {"items": [todo_public(r) for r in rows if ext_ids(r["external_ids"]).get(system) == ext]}


@todo_route("GET", "/history")
def r_todo_history_all(req, body):
    q = lambda k: (req.query.get(k) or [None])[0]  # noqa: E731
    try:
        limit = max(1, min(int(q("limit") or site().rules.history_page), RULES["history_page"][2]))
        before = int(q("before_id")) if q("before_id") else None
    except ValueError:
        raise ApiError(400, "limit 和 before_id 必须是整数")
    sql, args = "SELECT * FROM todo_history WHERE 1=1", []
    if before:
        sql += " AND id < ?"
        args.append(before)
    if q("group_id"):
        sql += " AND group_id = ?"
        args.append(q("group_id"))
    if q("editor") == "agent":
        sql += " AND editor <> ?"
        args.append(HUMAN)
    elif q("editor") == "human":
        sql += " AND editor = ?"
        args.append(HUMAN)
    with state.STORE.tx() as db:
        todo_actor(req, db)
        rows = db.execute(sql + " ORDER BY id DESC LIMIT ?", args + [limit]).fetchall()
        return {"items": [history_public(e) for e in rows]}


@todo_route("POST")
def r_todo_create(req, body):
    many = "items" in body
    if many:
        raw = body.get("items")
        if not isinstance(raw, list) or not raw or len(raw) > site().rules.batch_items:
            raise ApiError(400, "items 必须是 1 到 %d 条组成的数组" % site().rules.batch_items)
    else:
        raw = [body]
    group = todo_group()
    with state.STORE.tx() as db:
        actor = todo_actor(req, db)
        values = [todo_create_values(x, bool(req.agent)) for x in raw]
        top = db.execute("SELECT MIN(position) AS p FROM todos").fetchone()["p"]
        base = (top if top is not None else 0) - len(values)
        items = [todo_public(todo_insert(db, v, actor, group, base + i)) for i, v in enumerate(values)]
    return {"items": items, "group_id": group} if many else items[0]


@todo_route("POST", "/batch")
def r_todo_batch(req, body):
    ops = body.get("ops")
    if not isinstance(ops, list) or not ops or len(ops) > site().rules.batch_items:
        raise ApiError(400, "ops 必须是 1 到 %d 个操作组成的数组" % site().rules.batch_items)
    group = todo_group()
    results = []
    with state.STORE.tx() as db:
        actor = todo_actor(req, db)
        top = db.execute("SELECT MIN(position) AS p FROM todos").fetchone()["p"] or 0
        for i, op in enumerate(ops):
            res = {"index": i}
            db.execute("SAVEPOINT todo_op")
            try:
                if not isinstance(op, dict):
                    raise ApiError(400, "每个操作必须是对象")
                if "ref" in op:
                    res["ref"] = op["ref"]
                kind = op.get("op")
                res["op"] = kind
                occ = None
                if kind == "create":
                    top -= 1
                    row = todo_insert(db, todo_create_values(op, bool(req.agent)), actor, group, top)
                elif kind in ("update", "delete", "restore"):
                    if not isinstance(op.get("id"), str):
                        raise ApiError(400, "%s 需要 id" % kind)
                    res["id"] = op["id"]
                    if kind == "update":
                        row, occ = todo_update(db, actor, todo_row(db, op["id"]), op, group)
                    elif kind == "delete":
                        row = todo_delete(db, actor, todo_row(db, op["id"]), op, group)
                    else:
                        row = todo_restore(db, actor, todo_row(db, op["id"], deleted=True), group)
                else:
                    raise ApiError(400, "op 必须是 create、update、delete 或 restore")
                db.execute("RELEASE todo_op")
                res.update(ok=True, status=200, id=row["id"], item=todo_public(row))
                if occ:
                    res["completed_occurrence"] = todo_public(occ)
            except ApiError as e:
                db.execute("ROLLBACK TO todo_op")
                db.execute("RELEASE todo_op")
                res.update(ok=False, status=e.status, error=e.message)
                res.update(e.extra)
            results.append(res)
    ok_n = sum(1 for x in results if x["ok"])
    return {"group_id": group, "results": results, "ok_count": ok_n, "error_count": len(results) - ok_n}


@todo_route("POST", "/revert")
def r_todo_revert(req, body):
    with state.STORE.tx() as db:
        actor = todo_actor(req, db)
        if body.get("group_id"):
            entries = db.execute("SELECT * FROM todo_history WHERE group_id=? ORDER BY id", (str(body["group_id"]),)).fetchall()
        elif body.get("history_id") is not None:
            try:
                entries = db.execute("SELECT * FROM todo_history WHERE id=?", (int(body["history_id"]),)).fetchall()
            except (TypeError, ValueError):
                raise ApiError(400, "history_id 必须是整数")
        else:
            raise ApiError(400, "需要 group_id 或 history_id")
        if not entries:
            raise ApiError(404, "没有找到这条修改记录")
        group = todo_group()
        results = todo_revert(db, actor, entries, group, bool(body.get("force")))
    return {"group_id": group, "results": results}


@todo_route("POST", "/archive-done")
def r_todo_archive_done(req, body):
    group = todo_group()
    with state.STORE.tx() as db:
        actor = todo_actor(req, db)
        rows = db.execute("SELECT * FROM todos WHERE %s AND done_at IS NOT NULL" % TODO_LIVE).fetchall()
        t = now()
        for r in rows:
            todo_set(db, r, {"archived_at": t}, actor, "archive", group)
    return {"ok": True, "archived": len(rows), "group_id": group}


@todo_route("POST", "/reorder")
def r_todo_reorder(req, body):
    ids = list(dict.fromkeys(id_list(body)))
    with state.STORE.tx() as db:
        todo_actor(req, db)
        rows = [db.execute("SELECT id, position FROM todos WHERE id=? AND deleted_at IS NULL", (i,)).fetchone() for i in ids]
        if any(r is None for r in rows):
            raise ApiError(400, "包含不存在的待办")
        positions = sorted(r["position"] for r in rows)
        if len(set(positions)) < len(positions):
            positions = [positions[0] + i * 1e-3 for i in range(len(positions))]
        old = {r["id"]: r["position"] for r in rows}
        for i, tid in enumerate(ids):
            if old[tid] != positions[i]:
                db.execute("UPDATE todos SET position=?, seq=? WHERE id=?", (positions[i], next_seq(db), tid))
    return {"ok": True}


@route("GET", "/api/todos/calendar")
def r_calendar_info(req, body):
    with state.STORE.tx() as db:
        return calendar_info(db)


@route("POST", "/api/todos/calendar")
def r_calendar_reset(req, body):
    with state.STORE.tx() as db:
        db.execute("INSERT OR REPLACE INTO meta(k, v) VALUES('ics_token', ?)", (secrets.token_urlsafe(24),))
        return calendar_info(db)


@route("DELETE", "/api/todos/calendar")
def r_calendar_off(req, body):
    with state.STORE.tx() as db:
        db.execute("DELETE FROM meta WHERE k='ics_token'")
        return calendar_info(db)


@route("GET", "/api/calendar/(?P<token>[A-Za-z0-9_-]{16,80})\\.ics", auth=None)
def r_calendar_feed(req, body, token):
    with state.STORE.tx() as db:
        cur = meta_get(db, "ics_token")
        if not cur or not hmac.compare_digest(cur, token):
            raise ApiError(404, "订阅地址无效或已重置")
        rows = db.execute("SELECT * FROM todos WHERE deleted_at IS NULL AND archived_at IS NULL AND due_date IS NOT NULL "
                          "AND (done_at IS NULL OR done_at > ?) ORDER BY due_date, due_time", (now() - site().rules.calendar_days * 86400,)).fetchall()
    req.send_bytes(200, build_ics(rows).encode("utf-8"), "text/calendar; charset=utf-8",
                   [("Cache-Control", "no-store, private"), ("Content-Disposition", 'inline; filename="reminders.ics"')])


@todo_route("GET", "/" + TID)
def r_todo_get(req, body, tid):
    with state.STORE.tx() as db:
        todo_actor(req, db)
        r = todo_get(db, tid)
        if not r:
            raise ApiError(404, "待办不存在")
        return todo_public(r)


@todo_route("GET", "/" + TID + "/history")
def r_todo_history(req, body, tid):
    with state.STORE.tx() as db:
        todo_actor(req, db)
        rows = db.execute("SELECT * FROM todo_history WHERE todo_id=? ORDER BY id DESC LIMIT ?", (tid, site().rules.history_page)).fetchall()
        return {"items": [history_public(e) for e in rows]}


@todo_route("PATCH", "/" + TID)
def r_todo_update(req, body, tid):
    with state.STORE.tx() as db:
        actor = todo_actor(req, db)
        row, occ = todo_update(db, actor, todo_row(db, tid), body, todo_group())
        out = todo_public(row)
        if occ:
            out["completed_occurrence"] = todo_public(occ)
        return out


@todo_route("DELETE", "/" + TID)
def r_todo_delete(req, body, tid):
    with state.STORE.tx() as db:
        actor = todo_actor(req, db)
        row = todo_delete(db, actor, todo_row(db, tid), body, todo_group())
        return {"ok": True, "item": todo_public(row)}


@todo_route("POST", "/" + TID + "/restore")
def r_todo_restore(req, body, tid):
    with state.STORE.tx() as db:
        actor = todo_actor(req, db)
        return todo_public(todo_restore(db, actor, todo_row(db, tid, deleted=True), todo_group()))
