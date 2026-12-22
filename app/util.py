"""Errors, time, ids, passwords and change metrics."""

import base64
import datetime
import hashlib
import hmac
import json
import logging
import secrets
import time
import uuid

from .config import site


log = logging.getLogger("notebook")


class ApiError(Exception):
    def __init__(self, status, message, extra=None):
        Exception.__init__(self, message)
        self.status = status
        self.message = message
        self.extra = extra or {}


def now():
    return time.time()


def sha256_hex(s):
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def new_id():
    return uuid.uuid4().hex[:16]


def site_time(ts, fmt="%Y-%m-%d %H:%M"):
    return datetime.datetime.fromtimestamp(ts, site().zone).strftime(fmt)


def b64u(data):
    return base64.urlsafe_b64encode(data).decode("ascii")


# ---------------------------------------------------------------- passwords

def hash_password(password, iterations=600000):
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return "pbkdf2_sha256$%d$%s$%s" % (iterations, b64u(salt), b64u(dk))


def verify_password(password, stored):
    try:
        algo, iterations, salt, expected = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                                 base64.urlsafe_b64decode(salt), int(iterations))
        return hmac.compare_digest(b64u(dk), expected)
    except Exception:
        return False


def load_json_file(path):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


# ---------------------------------------------------------------- change metrics

def _common_prefix(a, b):
    lo, hi = 0, min(len(a), len(b))
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if a[:mid] == b[:mid]:
            lo = mid
        else:
            hi = mid - 1
    return lo


def _common_suffix(a, b, limit):
    lo, hi = 0, limit
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if a[len(a) - mid:] == b[len(b) - mid:]:
            lo = mid
        else:
            hi = mid - 1
    return lo


def change_size(a, b):
    """Size of the single changed region between two texts (cheap upper bound of edit size)."""
    if a == b:
        return 0
    p = _common_prefix(a, b)
    s = _common_suffix(a, b, min(len(a), len(b)) - p)
    return max(len(a) - p - s, len(b) - p - s)


def is_large_change(old, new):
    c = change_size(old, new)
    r = site().rules
    return c >= r.snapshot_chars or (c >= r.snapshot_min and len(old) >= r.snapshot_base
                                    and c * 100 >= r.snapshot_percent * len(old))


def is_drift(base, new):
    c = change_size(base, new)
    r = site().rules
    return c >= r.drift_chars or (c >= r.drift_min and c * 100 >= r.drift_percent * max(len(base), 1))


def id_list(body, key="ids", limit=None):
    ids = body.get(key)
    if limit is None:
        limit = site().rules.selection_items
    if not isinstance(ids, list) or not all(isinstance(x, str) for x in ids):
        raise ApiError(400, "%s 必须是字符串数组" % key)
    if len(ids) > limit:
        raise ApiError(400, "%s 一次最多选择 %d 条" % (key, limit))
    return ids
