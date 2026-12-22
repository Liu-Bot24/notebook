"""User-selected delivery routes. A route never owns or moves an object."""
import re
import unicodedata
from urllib.parse import quote, urlsplit

from .external import object_path
from .policy import RULES
from .settings import origin
from .util import ApiError


def display_name(value):
    cap = RULES["display_chars"][2]
    if isinstance(value, str):
        value = unicodedata.normalize("NFC", value.strip())
        if 1 <= len(value) <= cap and value.isprintable():
            return value
    raise ApiError(400, "名称需为 1 到 %d 个可显示字符" % cap)


def unique(names):
    keys = [unicodedata.normalize("NFKC", name).casefold() for name in names]
    if len(keys) != len(set(keys)):
        raise ApiError(400, "名称重复，请为不同配置使用不同名称")


def validate_routes(configs, profiles):
    if not isinstance(configs, dict) or not configs.keys() <= profiles.keys():
        raise ApiError(400, "请选择已有的图片存储")
    result = {}
    for name, cfg in configs.items():
        if not isinstance(cfg, dict) or set(cfg) != {"selected", "routes"}:
            raise ApiError(400, "CDN 配置格式不正确")
        selected, routes = cfg["selected"], cfg["routes"]
        if not isinstance(routes, list) or (selected is not None and
                (type(selected) is not int or not 0 <= selected < len(routes))):
            raise ApiError(400, "选择的 CDN 不存在")
        cleaned = []
        for row in routes:
            if not isinstance(row, dict) or set(row) != {"label", "base", "mode"}:
                raise ApiError(400, "请填写 CDN 名称、地址和访问方式")
            label = display_name(row["label"])
            mode = row["mode"]
            if mode not in ("proxy", "public") or (mode == "public" and name == "local"):
                raise ApiError(400, "本地私有文件请使用签名回源")
            try:
                base = row["base"].strip().rstrip("/")
                host = origin(base, allow_path=True)
                parsed = urlsplit(base)
                if (not host.startswith("https://") or not base.isascii() or len(base) > 512
                        or not re.fullmatch(r"[A-Za-z0-9._~/-]*", parsed.path)
                        or any(p in (".", "..") for p in parsed.path.split("/"))):
                    raise ValueError
            except (AttributeError, ValueError):
                raise ApiError(400, "请填写 HTTPS 域名，可带路径前缀，不含凭据、参数和片段") from None
            cleaned.append(dict(label=label, base=base, mode=mode))
        unique(row["label"] for row in cleaned)
        if cleaned:
            result[name] = {"selected": selected, "routes": cleaned}
    return result


def active(configs, name):
    cfg = configs.get(name)
    if cfg and cfg["selected"] is not None:
        return cfg["routes"][cfg["selected"]]
    return None


def public_url(route, backend, key, locator):
    # HTTP image hosts return a locator; S3 object keys include the configured prefix.
    path = locator or (getattr(backend, "prefix", "") + key)
    return route["base"] + "/" + quote(object_path(path))
