"""Site-local dates and times, and the RRULE subset used by repeating to-dos."""

import datetime
import re

from .config import FREQ_UNIT, WD_CN, WEEKDAYS, site
from .policy import RULES
from .util import ApiError


# -- dates and times

def site_now():
    return datetime.datetime.now(site().zone)


def iso_site(dt):
    return dt.astimezone(site().zone).isoformat(timespec="seconds") if dt else None


def to_date(s, field="due_date"):
    if isinstance(s, str) and re.match(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$", s.strip()):
        s = s.strip()
        try:
            return datetime.date(int(s[:4]), int(s[5:7]), int(s[8:]))
        except ValueError:
            pass
    raise ApiError(400, "%s 必须是有效日期 YYYY-MM-DD" % field)


def to_hm(s, field="due_time"):
    m = re.match(r"^([01]?[0-9]|2[0-3]):([0-5][0-9])(?::00)?$", s.strip()) if isinstance(s, str) else None
    if not m:
        raise ApiError(400, "%s 必须是 24 小时制 HH:MM" % field)
    return "%02d:%s" % (int(m.group(1)), m.group(2))


def normalize(dt):
    # fold=0 chooses the first occurrence of an ambiguous wall time. A UTC round
    # trip advances nonexistent wall times by the DST gap, including recurrences.
    try:
        return dt.astimezone(datetime.timezone.utc).astimezone(site().zone)
    except OverflowError:
        raise ApiError(400, "日期超出可表示的时区范围") from None


def to_instant(v, field):
    """ISO 8601 (naive = site time), YYYY-MM-DD (00:00 site time) or Unix seconds → aware datetime in site().zone."""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return datetime.datetime.fromtimestamp(v, site().zone)
    if isinstance(v, str):
        s = v.strip()
        if re.match(r"^[0-9]{9,11}(\.[0-9]+)?$", s):
            return datetime.datetime.fromtimestamp(float(s), site().zone)
        if re.match(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$", s):
            return due_instant(to_date(s, field), None)
        s = re.sub(r"[zZ]$", "+00:00", s.replace(" ", "T", 1))
        try:
            dt = datetime.datetime.fromisoformat(s)
        except ValueError:
            dt = None
        if dt is not None:
            return normalize(dt.replace(tzinfo=site().zone) if dt.tzinfo is None else dt)
    raise ApiError(400, "%s 必须是 ISO 8601 时间（如 2026-11-30T15:00:00Z）或 Unix 秒" % field)


def due_instant(d, hm):
    t = datetime.time(int(hm[:2]), int(hm[3:5])) if hm else datetime.time(0)
    return normalize(datetime.datetime.combine(d, t, site().zone))


def remind_instant(d, hm, alert):
    if alert is None:
        return None
    try:
        if hm:
            # Timed alerts are elapsed minutes, not wall-clock subtraction across DST.
            due = due_instant(d, hm).astimezone(datetime.timezone.utc)
            return (due - datetime.timedelta(minutes=alert)).astimezone(site().zone)
        midnight = datetime.datetime.combine(d, datetime.time(), site().zone)
        return normalize(midnight + datetime.timedelta(minutes=site().allday_remind - alert))
    except OverflowError:
        raise ApiError(400, "提醒时间超出范围") from None


# -- recurrence: RRULE subset FREQ / INTERVAL / BYDAY (weekly) / UNTIL (date)

def make_rule(freq, interval=1, byday=None, until=None):
    freq = str(freq or "").strip().upper()
    if freq not in FREQ_UNIT:
        raise ApiError(400, "重复频率 freq 必须是 DAILY、WEEKLY、MONTHLY 或 YEARLY")
    # Parse previously saved recurrences even after a site lowers its write limit.
    maximum = RULES["repeat_interval"][2]
    if isinstance(interval, bool) or (isinstance(interval, float) and not interval.is_integer()):
        raise ApiError(400, "interval 必须是 1 到 %d 的整数" % maximum)
    try:
        iv = int(interval)
    except (TypeError, ValueError):
        raise ApiError(400, "interval 必须是 1 到 %d 的整数" % maximum)
    if not 1 <= iv <= maximum:
        raise ApiError(400, "interval 必须是 1 到 %d 的整数" % maximum)
    days = None
    if byday:
        if freq != "WEEKLY":
            raise ApiError(400, "BYDAY 只能和 FREQ=WEEKLY 一起用")
        if isinstance(byday, str):
            byday = byday.split(",")
        if not isinstance(byday, list):
            raise ApiError(400, "byday 必须是 [\"MO\", \"WE\"] 这样的数组")
        days = []
        for d in byday:
            d = str(d).strip().upper()
            if d not in WEEKDAYS:
                raise ApiError(400, "byday 只能是 MO TU WE TH FR SA SU")
            if d not in days:
                days.append(d)
        days.sort(key=WEEKDAYS.index)
    u = None
    if until:
        m = re.match(r"^([0-9]{4})-?([0-9]{2})-?([0-9]{2})(?:T[0-9]{6}Z?)?$", str(until).strip())
        try:
            u = datetime.date(*map(int, m.groups())) if m else None
        except ValueError:
            u = None
        if u is None:
            raise ApiError(400, "until 必须是日期 YYYY-MM-DD")
    return {"freq": freq, "interval": iv, "byday": days, "until": u}


def parse_rrule(s):
    if not isinstance(s, str):
        raise ApiError(400, "rrule 必须是字符串")
    s = s.strip()
    if s.upper() in FREQ_UNIT:
        return make_rule(s)
    if s.upper().startswith("RRULE:"):
        s = s[6:]
    parts = {}
    for p in s.split(";"):
        p = p.strip()
        if not p:
            continue
        if "=" not in p:
            raise ApiError(400, "rrule 格式错误：%s" % p)
        k, v = p.split("=", 1)
        parts[k.strip().upper()] = v.strip().upper()
    extra = set(parts) - {"FREQ", "INTERVAL", "BYDAY", "UNTIL", "WKST"}
    if extra or parts.get("WKST", "MO") != "MO":
        raise ApiError(400, "rrule 只支持 FREQ、INTERVAL、BYDAY（仅每周）和 UNTIL")
    return make_rule(parts.get("FREQ"), parts.get("INTERVAL", "1"), parts.get("BYDAY"), parts.get("UNTIL"))


def rule_from_value(v):
    if isinstance(v, dict):
        return make_rule(v.get("freq"), v.get("interval", 1), v.get("byday"), v.get("until"))
    return parse_rrule(v)


def rrule_text(rule):
    s = "FREQ=%s;INTERVAL=%d" % (rule["freq"], rule["interval"])
    if rule["byday"]:
        s += ";BYDAY=" + ",".join(rule["byday"])
    if rule["until"]:
        s += ";UNTIL=" + rule["until"].strftime("%Y%m%d")
    return s


def rule_public(rule):
    return {"freq": rule["freq"].lower(), "interval": rule["interval"], "byday": rule["byday"],
            "until": rule["until"].isoformat() if rule["until"] else None}


def rule_label(rule):
    f, iv = rule["freq"], rule["interval"]
    base = {"DAILY": "每天", "WEEKLY": "每周", "MONTHLY": "每月", "YEARLY": "每年"}[f] if iv == 1 else "每%d%s" % (iv, FREQ_UNIT[f])
    if rule["byday"]:
        days = "、".join(WD_CN[WEEKDAYS.index(d)] for d in rule["byday"])
        if tuple(rule["byday"]) == site().workdays:
            base = "工作日" if iv == 1 else "每%d周的工作日" % iv
        else:
            base = "每周" + days if iv == 1 else "每%d周的周%s" % (iv, days)
    if rule["until"]:
        base += "，到 %d月%d日" % (rule["until"].month, rule["until"].day)
    return base


def _safe_date(y, m, d):
    try:
        return datetime.date(y, m, d)
    except (ValueError, OverflowError):
        return None


def _first_step(start, rule, near):
    """An occurrence step whose date is on or before `near`, so a series begun long ago need not be walked from the start."""
    if near is None or near <= start:
        return 0
    f, days = rule["freq"], (near - start).days
    if f == "DAILY":
        steps = days
    elif f == "WEEKLY":
        steps = days // 7
    elif f == "MONTHLY":
        steps = (near.year - start.year) * 12 + near.month - start.month
    else:
        steps = near.year - start.year
    return max(0, steps // rule["interval"] - 1)


def occurrences(start, rule, stop=None, near=None):
    """Occurrence dates on or after `start` (RFC 5545 semantics: months without the day are skipped). With `near`, dates
    well before it may be left out: iteration begins shortly before `near`."""
    ends = [d for d in (rule["until"], stop) if d is not None]
    end = min(ends) if ends else None
    f, iv = rule["freq"], rule["interval"]
    first = _first_step(start, rule, near)
    for i in range(first, first + 20000):
        try:
            if f == "DAILY":
                cands = [start + datetime.timedelta(days=i * iv)]
            elif f == "WEEKLY" and rule["byday"]:
                wk = start - datetime.timedelta(days=start.weekday()) + datetime.timedelta(weeks=i * iv)
                cands = [wk + datetime.timedelta(days=WEEKDAYS.index(d)) for d in rule["byday"]]
            elif f == "WEEKLY":
                cands = [start + datetime.timedelta(weeks=i * iv)]
            elif f == "MONTHLY":
                k = start.month - 1 + i * iv
                if start.year + k // 12 > 9999:
                    return
                cands = [_safe_date(start.year + k // 12, k % 12 + 1, start.day)]
            else:
                if start.year + i * iv > 9999:
                    return
                cands = [_safe_date(start.year + i * iv, start.month, start.day)]
        except OverflowError:
            return
        for d in cands:
            if d is None or d < start:
                continue
            if end is not None and d > end:
                return
            yield d


def next_occurrence(due, rule, min_date):
    for d in occurrences(due, rule, near=max(due, min_date)):
        if d > due and d >= min_date:
            return d
    return None
