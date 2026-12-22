"""Load a plain UTF-8 configuration file, never shell commands."""
import ipaddress
import json
import os
import re
from urllib.parse import urlsplit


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
            if not sep or not re.fullmatch(r"NOTEBOOK_[A-Z0-9_]+", key) or key in seen or key == "NOTEBOOK_CONFIG_FILE":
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


def labels(value):
    mapping = json.loads(value)
    if not isinstance(mapping, dict) or not all(isinstance(v, str) for v in mapping.values()):
        raise ValueError("NOTEBOOK_SOURCE_LABELS 必须是字符串映射")
    return {"agent": "Agent", **mapping}
