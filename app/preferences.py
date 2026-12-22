"""Owner settings: deployment defaults plus atomic, private, per-site overrides."""
import copy
import importlib.util
import ipaddress
import json
import os
import re
import secrets
import subprocess
import tempfile
import threading
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlsplit

from . import config, delivery, policy
from .external import HttpStorage, S3Storage
from .qiniu import Qiniu
from .settings import origin, valid_source
from .storage import Storage
from .util import ApiError

FILE = Path(config.DATA_DIR) / "web-settings.json"
LOCK = threading.RLock()
_base = None
_saved = {}
_current = None
_generation = ""
FIELDS = {"workdays", "quick_days", "owner_name", "mail_folder", "timed_alerts", "day_alerts", "delivery_days", "title", "rules", "public_url", "image_base_url", "image_sources", "image_gc", "source_labels",
          "timezone", "allday_time", "storage"}
SENSITIVE = {"credentials", "rules", "delivery", "public_url", "image_base_url", "domains", "new_profile"}


def require(ok, message):
    if not ok:
        raise ApiError(400, message)


def address(value, path=False, optional=False):
    if optional and value == "":
        return ""
    require(isinstance(value, str) and 0 < len(value) <= 512 and value.isascii(), "请填写完整的 HTTPS 地址")
    try:
        host = origin(value, allow_path=path)
        parsed = urlsplit(host)
        if not parsed.hostname:
            raise ValueError
        if ":" in parsed.hostname:
            ipaddress.IPv6Address(parsed.hostname)
        elif not re.fullmatch(r"[a-z0-9.-]+", parsed.hostname):
            raise ValueError
        if parsed.scheme != "https" and parsed.hostname not in ("localhost", "127.0.0.1", "::1"):
            raise ValueError
    except ValueError:
        raise ApiError(400, "地址须使用 HTTPS，且不能带账号、参数或片段。站点和图片源只填域名及端口。") from None
    return value.rstrip("/")


def validate(fields):
    require(isinstance(fields, dict) and fields.keys() <= FIELDS, "有不支持的设置项")
    values = {}
    for key, v in fields.items():
        if key in ("timed_alerts", "day_alerts", "delivery_days", "quick_days", "workdays"):
            try:
                if key == "workdays":
                    v = config.workday_list(v)
                elif key == "quick_days":
                    v = policy.presets(v, 0, 365)
                else:
                    v = policy.presets(v)
            except ValueError as exc:
                raise ApiError(400, str(exc)) from None
        elif key in ("title", "owner_name", "mail_folder"):
            v = delivery.display_name(v)
        elif key == "rules":
            try:
                v = policy.apply(config.DEFAULT_SITE.rules, v)
            except ValueError as exc:
                raise ApiError(400, str(exc)) from None
        elif key == "timezone":
            require(isinstance(v, str) and re.fullmatch(r"[a-zA-Z0-9_+/-]{1,80}", v), "请填写 IANA 时区名称")
            try:
                values["zone"] = config.timezone_for(v)
            except ValueError:
                raise ApiError(400, "无法识别该时区，请检查名称或安装 tzdata") from None
        elif key == "allday_time":
            require(isinstance(v, str) and re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", v), "请选择有效的提醒时间")
        elif key == "image_gc":
            require(type(v) is bool, "自动清理必须是开关")
        elif key == "source_labels":
            require(isinstance(v, dict) and len(v) <= policy.RULES["source_labels_count"][2], "来源列表过长")
            require(all(valid_source(k) and len(k) <= policy.RULES["source_name_chars"][2]
                        and isinstance(s, str) and 1 <= len(s.strip()) <= policy.RULES["source_label_chars"][2] and s.isprintable()
                        for k, s in v.items()), "请填写有效的来源标识和显示名称")
            v = tuple((k, s.strip()) for k, s in v.items())
        elif key == "image_sources":
            require(isinstance(v, list) and len(v) <= policy.RULES["image_source_count"][2], "图片源列表过长")
            v = tuple(dict.fromkeys(address(s) for s in v))
            require(all(s.startswith("https://") for s in v) and sum(map(len, v)) <= 2048, "外链图片源只允许 HTTPS，总长度不能超过 2048")
        elif key in ("public_url", "image_base_url"):
            v = address(v, optional=key == "image_base_url")
        elif key == "storage":
            require(isinstance(v, str), "请选择存储方式")
            continue
        values[key] = v
    result = replace(config.DEFAULT_SITE, **values)
    r = result.rules
    require(r.timed_default <= r.max_alert and r.day_default * 1440 <= r.max_alert,
            "默认提前时间不能超过最大提前时间")
    require(r.due_default_days <= r.due_days, "到点查询默认跨度不能超过查询跨度上限")
    return result


def apply_http_auth(cfg, form):
    # Only the authentication field is customizable, never transport control headers.
    for key, target in (("authorization", "headers"), ("read_authorization", "read_headers")):
        field = form.pop(key + "_name", "Authorization") or "Authorization"
        value = form.pop(key, "")
        require(isinstance(field, str) and re.fullmatch("[A-Za-z0-9_-]+", field)
                and field.lower() not in {"host","content-length","content-type","transfer-encoding","connection",
                                          "expect","proxy-authorization","if-none-match","cookie","upgrade"},
                "请填写有效的图床认证头名称")
        require(isinstance(value, str) and value.isascii() and (not value or value.isprintable()), "认证头的值必须是可显示的 ASCII 字符")
        cfg[target] = {field: value} if value else {}


def change_credentials(data, payload):
    require(isinstance(payload, dict), "凭据格式无效")
    values = dict(payload)
    name = values.pop("name", None)
    require(isinstance(name, str) and name in data.get("profiles", {}), "仅支持更新网页添加的存储凭据")
    cfg = data["profiles"][name]
    require(all(isinstance(v, str) and len(v) <= 2048 and v.isprintable() for v in values.values()), "凭据格式无效")
    if cfg["type"] == "http":
        reset = values.pop("clear", False)
        require(reset in ("1", False), "无效的清除标记")
        updated = {}
        apply_http_auth(updated, values)
        require(not values, "不支持的图床认证字段")
        require(reset or any(updated.values()), "请填写新凭据或明确选择清除认证")
        for key, headers in updated.items():
            if reset:
                cfg[key] = {}
            elif headers:
                cfg[key] = headers
    else:
        allowed = {"access_key", "secret_key"}
        if cfg["type"] == "s3":
            allowed.add("session_token")
            values.setdefault("session_token", "")
        require(values.keys() <= allowed and values.get("access_key") and values.get("secret_key"), "请填写完整的新密钥")
        cfg.update(values)


def new_profile(data):
    require(isinstance(data, dict), "请填写存储配置")
    data = dict(data)
    # Existing API clients may supply an explicit identifier. The UI only needs a label.
    name = data.pop("name", "")
    label = delivery.display_name(data.pop("display_name", name))
    if not isinstance(name, str) or not re.fullmatch("[a-z][a-z0-9_-]{0,39}", name) or name in ("local", "qiniu", "disabled"):
        name = "store-" + secrets.token_hex(10)
    require(all(isinstance(v, str) and len(v) <= 2048 and v.isprintable() for v in data.values()),
            "存储字段过长或包含不可用的字符")
    kind = data.get("type")
    common = {"type", "access_key", "secret_key", "bucket"}
    if kind in ("s3", "qiniu"):
        require(data.get("access_key") and data.get("secret_key"), "请填写访问密钥和私密密钥")
        require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}", data.get("bucket", "")), "请填写有效的存储桶名称")
        region = data.get("region", "")
        require(re.fullmatch(r"[a-zA-Z0-9-]{1,60}", region), "请填写存储区域")
        if kind == "qiniu":
            require(data.keys() <= common | {"region", "upload_url", "download_base"}, "七牛配置字段无效")
            data["s3_region"] = data.pop("region")
            data["upload_url"] = address(data.get("upload_url"))
            host = urlsplit(data["upload_url"]).hostname
            require(any(host.endswith(s) if s.startswith(".") else host == s
                        for s in (x.strip().lower() for x in config.QINIU_UPLOAD_HOSTS) if s),
                    "上传域名不在该直传协议的允许列表中")
            data["download_base"] = address(data.get("download_base", ""), path=True, optional=True)
        else:
            require(data.keys() <= common | {"region", "endpoint", "prefix", "addressing_style", "public_base", "session_token"}, "S3 配置字段无效")
            require(importlib.util.find_spec("boto3") is not None, "服务器缺少 S3 组件 boto3")
            require(data.get("addressing_style", "auto") in ("auto", "virtual", "path"), "S3 路径风格无效")
            for k in ("endpoint", "public_base"):
                data[k] = address(data.get(k, ""), path=True, optional=True)
    elif kind == "http":
        require(data.keys() <= {"type", "method", "upload_url", "download_base", "file_field", "url_field",
                                "delete_base", "authorization", "read_authorization", "public",
                                "authorization_name", "read_authorization_name"}, "图床配置字段无效")
        require(data.get("method") in ("POST", "PUT"), "请指定上传方法")
        for k in ("upload_url", "download_base", "delete_base"):
            data[k] = address(data.get(k, ""), path=True, optional=k == "delete_base")
        apply_http_auth(data, data)
        if data["method"] == "POST":
            require(re.fullmatch(r"[\w.-]+", data.get("url_field", ""), re.ASCII), "请填写返回地址的 JSON 字段")
        data["public"] = data.get("public") == "1"
    else:
        raise ApiError(400, "请选择有效的外部存储类型")
    return name, label, data


def build(data):
    fields = data.get("fields", {})
    values = validate(fields)
    storage = _base.configured(values, fields.get("storage", _base.active), data.get("profiles", {}),
                               data.get("domains", {}), data.get("aliases", {}), data.get("delivery", {}))
    require(len(storage.image_origins) < 4096, "图片域名列表过长")
    return replace(values, storage=storage)


def initialize():
    global _base, _saved, _current, _generation
    with LOCK:
        _base = Storage()
        _saved = json.loads(FILE.read_text(encoding="utf8")) if FILE.exists() else {}
        _current = build(_saved)
        _generation = secrets.token_hex(12)
        config.publish(_current)
        return _current


def describe(name, backend):
    info = {"name": name, "display_name": _current.storage.label(name), "managed": name in _saved.get("profiles", {})}
    if isinstance(backend, Qiniu):
        info.update(type="qiniu", region=backend.region, bucket=backend.bucket,
                    upload_url=backend.upload_url, domain=backend.download_base)
    elif isinstance(backend, S3Storage):
        info.update(type="s3", bucket=backend.bucket, region=backend.client.meta.region_name,
                    prefix=backend.prefix, domain=backend.cdn or "")
    elif isinstance(backend, HttpStorage):
        info.update(type="http", method=backend.method, upload_url=origin(backend.upload, allow_path=True),
                    auth_header=next(iter(backend.headers), ""), read_header=next(iter(backend.read_headers), ""),
                    download_base=origin(backend.download, allow_path=True), public=backend.public)
    else:
        info.update(type="local")
    return info


def public():
    with LOCK:
        s = _current
        values = {k: getattr(s, k) for k in FIELDS - {"storage", "source_labels"}}
        values.update(rules=s.rules._asdict(), storage=s.storage.active, source_labels=dict(s.source_labels))
        return {"version": _generation, "values": values,
                "rule_schema": policy.schema(),
                "protocols": [
                    {"id": "s3", "title": "S3 兼容接口", "region": config.S3_REGION},
                    {"id": "http", "title": "HTTP 图床 / 对象接口"},
                    {"id": "qiniu", "title": "七牛 Kodo 直传", "region": config.QINIU_REGION,
                     "upload_url": config.QINIU_UPLOAD}],
                "delivery": copy.deepcopy(s.storage.delivery),
                "profiles": [describe(k, b) for k, b in s.storage.profiles.items()],
                "s3_available": importlib.util.find_spec("boto3") is not None}


def persist(data):
    # Keep the old file and running state intact if serialization or disk writes fail.
    fd, path = tempfile.mkstemp(prefix=".web-settings-", dir=FILE.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf8") as f:
            if os.name == "nt":
                import getpass
                subprocess.run(["icacls", path, "/inheritance:r", "/grant:r", getpass.getuser() + ":F",
                                "*S-1-5-18:F"], check=True, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(path, FILE)
    finally:
        if os.path.exists(path):
            os.unlink(path)


def check_edits(changes, candidate):
    """Apply new limits to edits without invalidating existing deployment or web settings."""
    rules = candidate.rules

    def capacity(key, value, before=()):
        limit = getattr(rules, key)
        require(len(value) <= max(limit, len(before)),
                "%s最多 %d %s" % (policy.RULES[key][4], limit, policy.RULES[key][5]))

    for key in ("title", "owner_name", "mail_folder"):
        if changes.get(key) is not None:
            capacity("display_chars", getattr(candidate, key), getattr(_current, key))
    for key in ("timed_alerts", "day_alerts", "delivery_days", "quick_days"):
        if changes.get(key) is not None:
            capacity("preset_items", getattr(candidate, key), getattr(_current, key))
    if changes.get("source_labels") is not None:
        old = dict(_current.source_labels)
        capacity("source_labels_count", candidate.source_labels, old)
        for name, label in candidate.source_labels:
            capacity("source_label_chars", label, old.get(name, ""))
    if changes.get("image_sources") is not None:
        capacity("image_source_count", candidate.image_sources, _current.image_sources)
    if "new_profile" in changes:
        capacity("display_chars", candidate.storage.label(candidate.storage.active))
    for name in changes.get("aliases", {}):
        capacity("display_chars", candidate.storage.label(name), _current.storage.label(name))
    for name in changes.get("delivery", {}):
        old = {r["label"] for r in _current.storage.delivery.get(name, {}).get("routes", [])}
        for row in candidate.storage.delivery.get(name, {}).get("routes", []):
            if row["label"] not in old:
                capacity("display_chars", row["label"])


def update(version, changes):
    global _saved, _current, _generation
    with LOCK:
        if version != _generation:
            raise ApiError(409, "设置已在其他页面更新，请重新打开设置")
        require(isinstance(changes, dict) and changes.keys() <= FIELDS | SENSITIVE | {"aliases"}, "不支持的设置项")
        data = copy.deepcopy(_saved)
        fields = data.setdefault("fields", {})
        for k in changes.keys() & FIELDS:
            if k == "rules" and changes[k] is not None:
                require(isinstance(changes[k], dict), "请填写有效的规则")
                rules = fields.setdefault("rules", {})
                rules.update(changes[k])
                continue
            if changes[k] is None:
                fields.pop(k, None)
            else:
                fields[k] = changes[k]
        if "credentials" in changes:
            change_credentials(data, changes["credentials"])
        if "new_profile" in changes:
            name, label, cfg = new_profile(changes["new_profile"])
            require(name not in _current.storage.profiles, "此配置名已存在，请换一个名称")
            limit = validate(fields).rules.storage_profiles
            require(len(data.get("profiles", {})) < limit, "网页存储配置最多 %d 个" % limit)
            data.setdefault("profiles", {})[name] = cfg
            if name != label:
                data.setdefault("aliases", {})[name] = label
            fields["storage"] = name
        if "aliases" in changes:
            aliases = changes["aliases"]
            require(isinstance(aliases, dict) and aliases.keys() <= _current.storage.profiles.keys(), "存储不存在")
            for name, value in aliases.items():
                label = delivery.display_name(value)
                default = _base.label(name) if name in _base.profiles else name
                if label == default:
                    data.get("aliases", {}).pop(name, None)
                else:
                    data.setdefault("aliases", {})[name] = label
        if "delivery" in changes:
            routes = changes["delivery"]
            delivery.validate_routes(routes, _current.storage.profiles)
            for name, cfg in routes.items():
                if cfg == _base.delivery.get(name, {"selected": None, "routes": []}):
                    data.get("delivery", {}).pop(name, None)
                else:
                    data.setdefault("delivery", {})[name] = cfg
        if "domains" in changes:
            require(isinstance(changes["domains"], dict), "CDN 配置无效")
            for name, url in changes["domains"].items():
                require(name in _current.storage.profiles, "存储配置不存在")
                data.setdefault("domains", {})[name] = address(url, path=True, optional=True)
        try:
            candidate = build(data)
            check_edits(changes, candidate)
            for field, factor in (("timed_alerts", 1), ("day_alerts", 1440)):
                if changes.get(field):
                    require(all(n * factor <= candidate.rules.max_alert for n in getattr(candidate, field)),
                            "提前提醒预设超过最大提前时间，请调整预设或使用规则")
            if "aliases" in changes or "new_profile" in changes:
                delivery.unique(candidate.storage.label(n) for n in candidate.storage.profiles)
            for name in list(data.get("delivery", {})):
                data["delivery"][name] = candidate.storage.delivery.get(name, {"selected": None, "routes": []})
        except ApiError:
            raise
        except Exception:
            raise ApiError(400, "存储配置无效，请检查配置名称、区域、路径与服务地址") from None
        # Returning a control to its deployment value releases that override.
        for key in list(fields):
            default = _base.active if key == "storage" else getattr(config.DEFAULT_SITE, key)
            actual = candidate.storage.active if key == "storage" else getattr(candidate, key)
            if actual == default:
                fields.pop(key)
            elif key == "rules":
                fields[key] = {k: v for k, v in actual._asdict().items() if v != getattr(default, k)}
        for name in list(data.get("domains", {})):
            provider = _base.profiles.get(name)
            if provider and data["domains"][name] == (getattr(provider, "download_base", None) or getattr(provider, "cdn", "") or ""):
                del data["domains"][name]
        try:
            persist(data)
        except (OSError, subprocess.SubprocessError):
            raise ApiError(500, "设置未保存，请检查数据目录的写入权限") from None
        _saved, _current, _generation = data, candidate, secrets.token_hex(12)
        config.publish(candidate)
        return public()
