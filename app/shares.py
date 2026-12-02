"""Share codes and rate limiting."""

import re
import threading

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


LOGIN_LIMIT = RateLimiter(8, 40, 900)
CODE_LIMIT = RateLimiter(15, 60, 900)
