"""Share codes and rate limiting."""

import re
import threading
import os

from .util import now


# ---------------------------------------------------------------- share codes

def format_code(raw):
    return "NB-%s-%s" % (raw[:4], raw[4:])


def normalize_code(code):
    s = re.sub(r"[^A-Za-z0-9]", "", str(code or "")).upper()
    if len(s) == 10 and s.startswith("NB"):
        s = s[2:]
    return s


class RateLimiter:
    def __init__(self, per_key, global_limit, window):
        self.per_key = per_key
        self.global_limit = global_limit
        self.window = window
        self.hits = {}
        self.all = []
        self.lock = threading.Lock()

    def _trim(self, t):
        self.all = [x for x in self.all if x > t - self.window]
        for k in list(self.hits):
            self.hits[k] = [x for x in self.hits[k] if x > t - self.window]
            if not self.hits[k]:
                del self.hits[k]

    def blocked(self, key):
        with self.lock:
            t = now()
            self._trim(t)
            return len(self.hits.get(key, [])) >= self.per_key or len(self.all) >= self.global_limit

    def fail(self, key):
        with self.lock:
            t = now()
            self.hits.setdefault(key, []).append(t)
            self.all.append(t)


def rate_limit(prefix, per_ip, total, seconds=900):
    values = [int(os.getenv("NOTEBOOK_" + prefix + "_" + k, v))
              for k, v in (("PER_IP", per_ip), ("TOTAL", total), ("WINDOW_SECONDS", seconds))]
    if min(values) < 1:
        raise ValueError("频率限制必须为正整数")
    return RateLimiter(*values)


LOGIN_LIMIT = rate_limit("LOGIN", 8, 40)
CODE_LIMIT = rate_limit("CONNECT", 15, 60)
