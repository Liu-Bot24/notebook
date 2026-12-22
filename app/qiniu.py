"""Qiniu private-bucket client: upload tokens, signed download links, deletes."""

import datetime
import hashlib
import hmac
import json
import os
import urllib.error
import urllib.parse
import urllib.request

from .config import OBJECT_TIMEOUT, DELETE_TIMEOUT, site, QINIU_FILE, QINIU_REGION, QINIU_UPLOAD
from .external import base_url, read_limited
from .util import b64u, load_json_file, now


# ---------------------------------------------------------------- Qiniu

class Qiniu:
    """七牛私有空间：浏览器表单直传；下载用 S3 兼容预签名链接，或绑定的自定义域名 + 私有下载凭证。"""

    def __init__(self, cfg):
        if not all(cfg.get(k) for k in ("access_key", "secret_key", "bucket")):
            raise ValueError("七牛配置不完整")
        self.ak = cfg["access_key"]
        self.sk = cfg["secret_key"].encode("utf-8")
        self.bucket = cfg["bucket"]
        self.upload_url = base_url(cfg.get("upload_url", QINIU_UPLOAD))
        self.region = cfg.get("s3_region", QINIU_REGION)
        self.s3_host = cfg.get("s3_host", "%s.s3.%s.qiniucs.com" % (self.bucket, self.region))
        self.download_base = base_url(cfg["download_base"]) if cfg.get("download_base") else ""
        self.rs_host = cfg.get("rs_host", "rs.qiniuapi.com")

    def upload_token(self, key, expires=None):
        if expires is None:
            expires = site().rules.upload_minutes * 60
        policy = {
            "scope": "%s:%s" % (self.bucket, key),
            "deadline": int(now()) + expires,
            "insertOnly": 1,
            "fsizeLimit": site().rules.image_mib * 1024 * 1024,
            "mimeLimit": "image/*",
        }
        enc = b64u(json.dumps(policy, separators=(",", ":")).encode("utf-8"))
        sign = b64u(hmac.new(self.sk, enc.encode("ascii"), hashlib.sha1).digest())
        return "%s:%s:%s" % (self.ak, sign, enc)

    def download_url(self, key, locator="", expires=None):
        if expires is None:
            expires = site().rules.download_minutes * 60
        if self.download_base:
            deadline = int(now()) + expires
            base = "%s/%s?e=%d" % (self.download_base, urllib.parse.quote(key), deadline)
            sign = b64u(hmac.new(self.sk, base.encode("utf-8"), hashlib.sha1).digest())
            return "%s&token=%s:%s" % (base, self.ak, sign)
        return self._s3_presign(key, expires)

    def _s3_presign(self, key, expires):
        service = "s3"
        t = datetime.datetime.now(datetime.timezone.utc)
        amz = t.strftime("%Y%m%dT%H%M%SZ")
        day = t.strftime("%Y%m%d")
        scope = "%s/%s/%s/aws4_request" % (day, self.region, service)
        q = {
            "X-Amz-Algorithm": "AWS4-HMAC-SHA256",
            "X-Amz-Credential": self.ak + "/" + scope,
            "X-Amz-Date": amz,
            "X-Amz-Expires": str(expires),
            "X-Amz-SignedHeaders": "host",
        }
        cq = "&".join("%s=%s" % (urllib.parse.quote(k, safe=""), urllib.parse.quote(v, safe=""))
                      for k, v in sorted(q.items()))
        path = "/" + urllib.parse.quote(key)
        creq = "\n".join(["GET", path, cq, "host:" + self.s3_host + "\n", "host", "UNSIGNED-PAYLOAD"])
        sts = "\n".join(["AWS4-HMAC-SHA256", amz, scope, hashlib.sha256(creq.encode()).hexdigest()])
        k = ("AWS4" + self.sk.decode("utf-8")).encode("utf-8")
        for part in (day, self.region, service, "aws4_request"):
            k = hmac.new(k, part.encode("utf-8"), hashlib.sha256).digest()
        sig = hmac.new(k, sts.encode("utf-8"), hashlib.sha256).hexdigest()
        return "https://%s%s?%s&X-Amz-Signature=%s" % (self.s3_host, path, cq, sig)

    def read(self, key, locator):
        try:
            with urllib.request.urlopen(self.download_url(key), timeout=OBJECT_TIMEOUT) as resp:
                return read_limited(resp)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            raise

    def delete(self, key, locator=""):
        path = "/delete/" + b64u(("%s:%s" % (self.bucket, key)).encode("utf-8"))
        date = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        ctype = "application/x-www-form-urlencoded"
        signed = ("POST %s\nHost: %s\nContent-Type: %s\nX-Qiniu-Date: %s\n\n" % (path, self.rs_host, ctype, date)).encode()
        auth = "Qiniu %s:%s" % (self.ak, b64u(hmac.new(self.sk, signed, hashlib.sha1).digest()))
        req = urllib.request.Request("https://" + self.rs_host + path, data=b"", method="POST",
                                     headers={"Authorization": auth, "Content-Type": ctype, "X-Qiniu-Date": date})
        try:
            with urllib.request.urlopen(req, timeout=DELETE_TIMEOUT) as resp:
                return resp.status == 200
        except urllib.error.HTTPError as e:
            return e.code == 612  # 已不存在
        except Exception:
            return False


def load_qiniu():
    env = os.environ.pop("NOTEBOOK_QINIU_JSON", None)
    return Qiniu(json.loads(env) if env else load_json_file(QINIU_FILE))
