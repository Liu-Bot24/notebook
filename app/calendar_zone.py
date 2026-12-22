"""Build a VTIMEZONE using the same transition data as the reminder API."""
import datetime as dt
from functools import lru_cache

from .config import site


def offset(delta):
    seconds = int(delta.total_seconds())
    h, rest = divmod(abs(seconds), 3600)
    m, s = divmod(rest, 60)
    return ("%s%02d%02d" % ("-" if seconds < 0 else "+", h, m)) + ("%02d" % s if s else "")


def timezone_lines(year):
    return _timezone_lines(year, site().timezone, site().zone)


@lru_cache(maxsize=8)
def _timezone_lines(year, name, zone):
    # A rolling subscription is regenerated each year. Keep a bounded horizon
    # for unbounded recurrences and preserve the IANA ID for native clients.
    start = dt.datetime(1970, 1, 1, tzinfo=dt.timezone.utc)
    stop = dt.datetime(year + 21, 1, 1, tzinfo=dt.timezone.utc)
    prev = start.astimezone(zone)
    groups = {}

    def record(at, before, after):
        kind = "DAYLIGHT" if after.dst() else "STANDARD"
        key = (kind, offset(before.utcoffset()), offset(after.utcoffset()), after.tzname())
        groups.setdefault(key, []).append(at.strftime("%Y%m%dT%H%M%S"))

    record(prev, prev, prev)
    left = start
    while left < stop:
        right = min(left + dt.timedelta(days=1), stop)
        current = right.astimezone(zone)
        if current.utcoffset() != prev.utcoffset():
            lo, hi = 0, 86400
            while hi - lo > 1:
                mid = (lo + hi) // 2
                if (left + dt.timedelta(seconds=mid)).astimezone(zone).utcoffset() == prev.utcoffset():
                    lo = mid
                else:
                    hi = mid
            # RFC 5545 DTSTART is expressed using the offset before the change.
            record(left + dt.timedelta(seconds=hi) + prev.utcoffset(), prev, current)
        left, prev = right, current
    lines = ["BEGIN:VTIMEZONE", "TZID:" + name]
    for (kind, old, new, name), dates in groups.items():
        lines += ["BEGIN:" + kind, "DTSTART:" + dates[0], "TZOFFSETFROM:" + old,
                  "TZOFFSETTO:" + new, "TZNAME:" + name]
        if len(dates) > 1:
            lines.append("RDATE:" + ",".join(dates[1:]))
        lines.append("END:" + kind)
    return lines + ["END:VTIMEZONE"]
