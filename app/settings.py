"""Load a plain UTF-8 configuration file, never shell commands."""
import ipaddress
import json
import os
import re
from urllib.parse import urlsplit


# The site profile is not a shell environment. Reject typos instead of quietly
# running on the default bucket, port, proxy policy or data directory.
PROFILE_KEYS = frozenset("NOTEBOOK_" + name for name in """
AGENT_ACTIVITY_SECONDS ALLDAY_TIME AUTH_FILE BACKUP_ATTEMPTS BACKUP_RETRY_SECONDS CDN_ROUTES
CLIENT_IP_HEADER CONNECT_PER_IP CONNECT_TOTAL CONNECT_WINDOW_SECONDS COOKIE_SECURE DATA_DIR
DAY_ALERTS DB_TIMEOUT_SECONDS DELETE_TIMEOUT_SECONDS DELIVERY_DAYS GZIP_MIN_BYTES HOST
IMAGE_BASE_URL IMAGE_DIR IMAGE_GC IMAGE_REPLY_KIB IMAGE_SOURCES IMAGE_STORAGE LEGACY_IMAGE_STORAGE LOGIN_PER_IP
LOGIN_TOTAL LOGIN_WINDOW_SECONDS MAIL_FOLDER MAINTENANCE_SECONDS OBJECT_TIMEOUT_SECONDS OWNER_NAME
PORT PUBLIC_URL QUICK_DAYS QINIU_FILE QINIU_JSON QINIU_REGION QINIU_UPLOAD_HOSTS QINIU_UPLOAD_URL REQUEST_MIB
RULES S3_REGION SESSION_RENEW_SECONDS SETTINGS_KIB SHARE_GRACE_SECONDS SOURCE_LABELS STATIC_CACHE_SECONDS STORAGE_FILE
STORAGE_LABELS TIMED_ALERTS TIMEZONE TITLE TRUSTED_PROXIES UPLOAD_TIMEOUT_SECONDS WORKDAYS
""".split())


def flag(key, default):
    value = os.getenv(key, str(int(bool(default)))).strip().lower()
    if value in ("1", "true", "yes", "on"):
        return True
    if value in ("0", "false", "no", "off"):
        return False
    raise ValueError("%s 必须是明确的开关值" % key)


def number(key, default, minimum=1):
    value = int(os.getenv(key, str(default)))
    if value < minimum:
        raise ValueError("%s 不能小于 %s" % (key, minimum))
    return value


def load_settings():
    path = os.getenv("NOTEBOOK_CONFIG_FILE")
    if not path:
        return
    with open(path, encoding="utf-8-sig") as fh:
        seen = set()
        for n, line in enumerate(fh, 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            key, sep, value = line.partition("=")
            if not sep or not re.fullmatch(r"NOTEBOOK_[A-Z0-9_]+", key) or key in seen or key not in PROFILE_KEYS:
                raise ValueError("配置文件第 %d 行无效或重复" % n)
            seen.add(key)
            os.environ.setdefault(key, value.strip())


def origin(url, allow_path=False):
    p = urlsplit(url)
    if (p.scheme not in ("http", "https") or not p.hostname or p.username is not None
            or p.query or p.fragment or (p.path.strip("/") and not allow_path)
            or not re.fullmatch(r"[A-Za-z0-9.\[\]:-]+", p.netloc)
            or any(c.isspace() or ord(c) < 32 or c in "\\?#" for c in url) or p.port == 0):
        raise ValueError("地址必须是 HTTP(S) 地址，不能包含凭据、查询参数或片段")
    return p.scheme + "://" + p.netloc


def client_ip(peer, headers, networks, header):
    if networks and any(ipaddress.ip_address(peer) in net for net in networks):
        for name in header.split(","):
            try:
                return str(ipaddress.ip_address(headers.get(name.strip(), "").strip()))
            except ValueError:
                continue
    return peer


def normalize_source(value):
    return re.sub(r"\s+", " ", value).strip()


def valid_source(value):
    return bool(value and value.isprintable() and normalize_source(value) == value)


def labels(value):
    mapping = json.loads(value)
    if not isinstance(mapping, dict) or not all(valid_source(k) and isinstance(v, str) and v.strip() for k, v in mapping.items()):
        raise ValueError("NOTEBOOK_SOURCE_LABELS 必须是字符串映射")
    return {"agent": "Agent", **mapping}
