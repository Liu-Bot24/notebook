"""Issue direct Qiniu forms or single-use PUT tickets. Keep private files behind authorization."""
import hmac
import secrets
import threading

from .config import UPLOAD_TIMEOUT, site
from .config import HUMAN, IMAGE_KEY_RE, IMAGE_TYPES
from .qiniu import Qiniu
from .util import ApiError, site_time, log, now
from . import delivery, state
from .web import route

KEY = r"(?P<key>n/[0-9]{4}/[0-9]{2}/[0-9a-f]{32}\.[a-z0-9]{2,5})"
MIMES = {ext: mime for mime, ext in IMAGE_TYPES.items()}
_inflight = set()
_lock = threading.Lock()


def sign(scope, key, payload):
    return hmac.digest(site().storage.signing_key, ("%s:%s:%s" % (scope, key, payload)).encode(), "sha256").hex()


def validate(scope, key, token):
    payload, _, mac = token.rpartition(".")
    deadline = payload.split(".", 1)[0]
    if (not deadline.isascii() or not deadline.isdigit() or len(deadline) > 12 or int(deadline) <= now()
            or not mac.isascii() or not hmac.compare_digest(sign(scope, key, payload), mac)):
        raise ApiError(403, "图片凭证无效或已过期")
    return payload


def issue_upload(body, uploader):
    storage = site().storage
    if not storage.writer:
        raise ApiError(503, "图片上传已关闭")
    mime = str(body.get("mime") or "").lower()
    if mime not in IMAGE_TYPES:
        raise ApiError(400, "不支持的图片格式")
    try:
        size = int(body.get("size") or 0)
    except (TypeError, ValueError, OverflowError):
        raise ApiError(400, "图片大小无效")
    if size < 0:
        raise ApiError(400, "图片大小无效")
    if size > site().rules.image_mib * 1024 * 1024:
        raise ApiError(413, "图片不能超过 %d MiB" % site().rules.image_mib)
    t = now()
    key = "n/%s/%s.%s" % (site_time(t, "%Y/%m"), secrets.token_hex(16), IMAGE_TYPES[mime])
    result = {"key": key, "markdown": "![图片](nbimg:%s)" % key}
    if isinstance(storage.writer, Qiniu):
        with state.STORE.tx() as db:
            db.execute("INSERT INTO images(key,created_at,mime,size,uploader,storage) VALUES(?,?,?,?,?,?)",
                       (key, t, mime, size, uploader, storage.active))
        result.update(method="POST", upload_url=storage.writer.upload_url, token=storage.writer.upload_token(key))
    else:
        payload = "%d.%d.%s" % (t + site().rules.upload_minutes * 60, size, uploader)
        path = "/api/images/content/" + key
        result.update(method="PUT", upload_url=site().public_url + path, upload_path=path,
                      token=payload + "." + sign("put:" + storage.active, key, payload))
    return result


def matches(data, mime):
    signatures = {"image/png": b"\x89PNG\r\n\x1a\n", "image/jpeg": b"\xff\xd8\xff",
                  "image/gif": (b"GIF89a", b"GIF87a"), "image/bmp": b"BM"}
    if mime == "image/webp":
        return data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    if mime in ("image/heic", "image/heif", "image/avif"):
        return data[4:8] == b"ftyp" and data[8:12] in (b"avif", b"avis", b"heic", b"heix", b"mif1", b"msf1", b"hevc")
    return mime in signatures and data.startswith(signatures[mime])


@route("POST", "/api/images/upload-token")
def r_upload_token(req, body):
    return issue_upload(body, HUMAN)


@route("PUT", "/api/images/content/" + KEY, auth=None, raw=True)
def r_put(req, body, key):
    req.close_connection = True  # never interpret an unread or oversized body as a new request
    token = req.headers.get("X-Upload-Token", "")
    _, expected, uploader = validate("put:" + site().storage.active, key, token).split(".", 2)
    lengths = req.headers.get_all("Content-Length", [])
    if (req.headers.get("Transfer-Encoding") or len(lengths) != 1 or not lengths[0].isdigit()
            or not lengths[0].isascii() or len(lengths[0]) > 12):
        raise ApiError(400, "请提供图片长度")
    size = int(lengths[0])
    if size > site().rules.image_mib * 1024 * 1024:
        raise ApiError(413, "图片不能超过 %d MiB" % site().rules.image_mib)
    if not size or (int(expected) and size != int(expected)):
        raise ApiError(400, "图片长度与申请不符")
    mime = MIMES.get(key.rsplit(".", 1)[1])
    if mime != req.headers.get_content_type():
        raise ApiError(400, "图片类型与申请不符")
    with _lock:
        if key in _inflight:
            raise ApiError(409, "图片正在上传")
        _inflight.add(key)
    try:
        with state.STORE.tx() as db:
            if db.execute("SELECT 1 FROM images WHERE key=?", (key,)).fetchone():
                raise ApiError(409, "图片已上传")
        req.connection.settimeout(UPLOAD_TIMEOUT)
        try:
            data = req.rfile.read(size)
        except TimeoutError:
            raise ApiError(408, "图片上传超时，请重新上传") from None
        req.body_pending = False
        if len(data) != size or not matches(data, mime):
            raise ApiError(400, "图片内容与格式不符")
        try:
            locator = site().storage.writer.write(key, data, mime)
        except Exception as exc:
            log.error("image upload failed: %s", type(exc).__name__)
            raise ApiError(502, "图片存储写入失败，请检查存储设置") from None
        with state.STORE.tx() as db:
            db.execute("INSERT INTO images(key,created_at,mime,size,uploader,storage,locator) VALUES(?,?,?,?,?,?,?)",
                       (key, now(), mime, size, uploader, site().storage.active, locator))
        return {"key": key}
    finally:
        with _lock:
            _inflight.discard(key)


def resolve(db, key):
    row = db.execute("SELECT storage,locator FROM images WHERE key=?", (key,)).fetchone()
    storage = site().storage
    name = row["storage"] if row else storage.legacy
    return storage.profiles.get(name), (row["locator"] if row else ""), delivery.active(storage.delivery, name)


def signed_url(key, base=None):
    expires = str(int(now()) + site().rules.download_minutes * 60)
    return "%s/api/images/file/%s?t=%s.%s" % (base or site().image_base_url or site().public_url, key, expires, sign("get", key, expires))


def link(store, key, locator, route, *, agent=False):
    if route:
        if route["mode"] == "proxy":
            return signed_url(key, route["base"])
        return delivery.public_url(route, store, key, locator)
    direct = store.download_url(key, locator)
    if not direct and (agent or site().image_base_url):
        return signed_url(key)
    return direct


def image_urls(keys):
    urls = {}
    with state.STORE.lock:
        for key in sorted(keys):
            if not IMAGE_KEY_RE.fullmatch(key):
                continue
            store, locator, route = resolve(state.STORE.conn, key)
            if store:
                urls[key] = link(store, key, locator, route, agent=True)
    return urls


def serve(req, key, via_cdn=False):
    with state.STORE.tx() as db:
        store, locator, route = resolve(db, key)
    if not store:
        raise ApiError(404, "找不到图片存储")
    headers = [("Cache-Control", "private, no-store"), ("Content-Security-Policy", "default-src 'none'; sandbox")]
    # Signed origin requests terminate here. Never redirect back to a CDN.
    url = link(store, key, locator, route) if via_cdn else None
    if url:
        req.send_bytes(302, b"", "text/plain", [("Location", url)] + headers + list(req.extra_headers))
        return
    try:
        data = store.read(key, locator)
    except Exception as exc:
        log.error("image read failed: %s", type(exc).__name__)
        raise ApiError(502, "读取图片失败") from None
    mime = MIMES.get(key.rsplit(".", 1)[1])
    if not data or not matches(data, mime):
        raise ApiError(404, "找不到图片")
    req.send_bytes(200, data, mime, headers + list(req.extra_headers))


@route("GET", "/img/" + KEY)
def r_image(req, body, key):
    serve(req, key, via_cdn=True)


@route("GET", "/api/images/file/" + KEY, auth=None)
def r_signed(req, body, key):
    validate("get", key, req.query.get("t", [""])[0])
    serve(req, key)
