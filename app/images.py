"""Image upload tokens and signed redirects."""

import secrets
import time

from .config import BJ_OFFSET, HUMAN, IMAGE_TYPES, MAX_IMAGE_BYTES
from .util import ApiError, now
from . import state
from .web import route


def issue_upload(body, uploader):
    if state.QINIU is None:
        raise ApiError(503, "图片存储未配置")
    mime = str(body.get("mime") or "").lower()
    if mime not in IMAGE_TYPES:
        raise ApiError(400, "不支持的图片格式")
    try:
        size = int(body.get("size") or 0)
    except (TypeError, ValueError):
        size = 0
    if size > MAX_IMAGE_BYTES:
        raise ApiError(413, "图片不能超过 20 MB")
    t = now()
    key = "n/%s/%s.%s" % (time.strftime("%Y/%m", time.gmtime(t + BJ_OFFSET)), secrets.token_hex(16), IMAGE_TYPES[mime])
    with state.STORE.tx() as db:
        db.execute("INSERT INTO images(key, created_at, mime, size, uploader) VALUES(?,?,?,?,?)", (key, t, mime, size, uploader))
    return {"upload_url": state.QINIU.upload_url, "token": state.QINIU.upload_token(key), "key": key,
            "markdown": "![图片](nbimg:%s)" % key}


@route("POST", "/api/images/upload-token")
def r_upload_token(req, body):
    return issue_upload(body, HUMAN)


@route("GET", "/img/(?P<key>n/[0-9]{4}/[0-9]{2}/[0-9a-f]{32}\\.[a-z0-9]{2,5})")
def r_image(req, body, key):
    if state.QINIU is None:
        raise ApiError(503, "图片存储未配置")
    req.send_bytes(302, b"", "text/plain", [
        ("Location", state.QINIU.download_url(key)),
        ("Cache-Control", "private, max-age=3000"),
    ] + list(req.extra_headers))
