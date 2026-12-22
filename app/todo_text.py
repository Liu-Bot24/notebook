"""Dates written inside to-do text."""

import datetime
import re

from .config import site
from .dates import _safe_date


# -- dates written inside the text (one-off migration, and opt-in parse_date on create)

CN_WD = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
DATE_RES = (
    re.compile(r"(?:(?P<y>\d{4})\s*年\s*)?(?<!\d)(?P<m>\d{1,2})\s*月\s*(?P<d>\d{1,2})\s*[日号號]"),
    re.compile(r"(?<!\d)(?P<y>\d{4})[-/.](?P<m>\d{1,2})[-/.](?P<d>\d{1,2})(?!\d)"),
)
WD_RE = re.compile(r"\s*[（(]?\s*(?:周|星期|礼拜)(?P<wd>[一二三四五六日天])\s*[)）]?")
TIME_RE = re.compile(r"\s*(?P<ap>凌晨|早上|早晨|上午|中午|下午|傍晚|晚上|今晚|夜里)?\s*"
                     r"(?:(?P<hh>\d{1,2})[:：](?P<mm>\d{2})(?!\d)|(?P<h2>\d{1,2})\s*[点點时](?:\s*(?P<half>半)|\s*(?P<m2>\d{1,2})\s*分?)?)")
REL_RE = re.compile(r"今天|明天|后天|今晚|明早|明晚|下周|下个?星期|本周|这周|周末|(?:周|星期|礼拜)[一二三四五六日天]")
TRIM = " \t,，.。:：;；、-—~～"


def parse_date_text(text, ref):
    """Find one unambiguous absolute date (and optional time) in `text`.
    Returns {"due_date", "due_time", "title", "review_note"} or {"reason"} when it should be left alone."""
    found = [m for rx in DATE_RES for m in rx.finditer(text)]
    if not found:
        return {"reason": "相对日期（今天/明天/周几），不自动换算" if REL_RE.search(text) else "没有日期"}
    if len(found) > 1:
        return {"reason": "有不止一个日期"}
    m = found[0]
    mo, dy = int(m.group("m")), int(m.group("d"))
    if m.group("y"):
        date = _safe_date(int(m.group("y")), mo, dy)
    else:
        date = _safe_date(ref.year, mo, dy)
        if date and date < ref - datetime.timedelta(days=site().rules.date_lookback):
            date = _safe_date(ref.year + 1, mo, dy)
    if not date:
        return {"reason": "日期无效"}
    end = m.end()
    wm = WD_RE.match(text, end)
    if wm:
        if CN_WD[wm.group("wd")] != date.weekday():
            return {"reason": "星期和日期对不上"}
        end = wm.end()
    due_time = note = None
    tm = TIME_RE.match(text, end)
    if tm and (tm.group("hh") or tm.group("h2")):
        ap = tm.group("ap")
        if tm.group("hh"):
            h, mi, colon = int(tm.group("hh")), int(tm.group("mm")), True
        else:
            h, mi, colon = int(tm.group("h2")), 30 if tm.group("half") else int(tm.group("m2") or 0), False
        if ap in ("下午", "傍晚", "晚上", "今晚", "夜里") and h < 12:
            h += 12
        elif ap == "中午" and h < 6:
            h += 12
        if h <= 23 and mi <= 59:
            if ap or h >= 13 or (colon and h >= 7):
                due_time = "%02d:%02d" % (h, mi)
                end = tm.end()
            else:
                note = "“%s”没说上午还是下午，时间没有设置" % tm.group(0).strip()
    left, right = text[:m.start()].rstrip(TRIM), text[end:].lstrip(TRIM)
    title = re.sub(r"\s+", " ", (left + " " + right).strip(TRIM))
    if not title:
        return {"reason": "去掉日期后没有内容"}
    return {"due_date": date.isoformat(), "due_time": due_time, "title": title, "review_note": note}
