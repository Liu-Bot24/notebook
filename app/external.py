"""Optional object stores. All external credentials stay on the server."""
import json
import re
import secrets
import urllib.error
import urllib.request
from urllib.parse import quote

from .policy import IMAGE_READ_BYTES
from .config import OBJECT_TIMEOUT, DELETE_TIMEOUT, IMAGE_REPLY_BYTES, site
from .settings import origin


def base_url(value):
    value = value.rstrip("/")
    origin(value, allow_path=True)
    return value


def read_limited(stream):
    body = stream.read(IMAGE_READ_BYTES + 1)
    if len(body) > IMAGE_READ_BYTES:
        raise ValueError("图片超过大小限制")
    return body


def object_path(path):
    if (not isinstance(path, str) or not re.fullmatch("[A-Za-z0-9._/-]+", path)
            or any(part in ("", ".", "..") for part in path.split("/"))):
        raise ValueError("图片路径无效")
    return path


class NoRedirect(urllib.request.HTTPRedirectHandler):
    # Never forward service credentials to a redirect target.
    def redirect_request(self, *args):
        return None


class HttpStorage:
    """Key-addressed PUT/GET stores or multipart image hosts with a JSON response."""
    def __init__(self, cfg):
        self.upload = base_url(cfg["upload_url"])
        self.download = base_url(cfg["download_base"])
        self.delete_base = base_url(cfg["delete_base"]) if cfg.get("delete_base") else None
        self.headers = cfg.get("headers", {})
        self.read_headers = cfg.get("read_headers", {})
        self.field = cfg.get("file_field", "file")
        self.method = cfg.get("method", "PUT")
        self.result = cfg.get("url_field", "data.url")
        self.public = cfg.get("public", False) is True
        if self.method not in ("POST", "PUT") or not re.fullmatch(r"[\w.-]+", self.field, re.ASCII):
            raise ValueError("图床仅支持 PUT 或 POST，file_field 必须是合法字段名")
        self.opener = urllib.request.build_opener(NoRedirect())

    def write(self, key, data, mime):
        headers = dict(self.headers)
        url = self.upload
        if self.method == "POST":
            boundary = secrets.token_hex(24)
            headers["Content-Type"] = "multipart/form-data; boundary=" + boundary
            pre = ('--%s\r\nContent-Disposition: form-data; name="%s"; filename="%s"\r\n'
                   'Content-Type: %s\r\n\r\n' % (boundary, self.field, key.split("/")[-1], mime))
            data = pre.encode() + data + ("\r\n--%s--\r\n" % boundary).encode()
        else:
            url += "/" + object_path(key)
            headers.update({"Content-Type": mime, "If-None-Match": "*"})
        req = urllib.request.Request(url, data, headers, method=self.method)
        with self.opener.open(req, timeout=OBJECT_TIMEOUT) as response:
            if self.method == "PUT":
                return ""
            raw = response.read(IMAGE_REPLY_BYTES + 1)
            if len(raw) > IMAGE_REPLY_BYTES:
                raise ValueError("图床返回的信息超过大小限制")
            result = json.loads(raw)
            for name in self.result.split("."):
                result = result[name]
            prefix = self.download + "/"
            if not isinstance(result, str) or not result.startswith(prefix):
                raise ValueError("图床返回的地址与 download_base 不匹配")
            return object_path(result[len(prefix):])

    def _url(self, key, locator):
        return self.download + "/" + object_path(locator or key)

    def download_url(self, key, locator):
        return self._url(key, locator) if self.public else None

    def read(self, key, locator):
        req = urllib.request.Request(self._url(key, locator), headers=self.read_headers)
        try:
            with self.opener.open(req, timeout=OBJECT_TIMEOUT) as response:
                return read_limited(response)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            raise

    def delete(self, key, locator):
        if not self.delete_base:
            return True  # Explicitly unmanaged: forget the reference only.
        req = urllib.request.Request(self.delete_base + "/" + object_path(locator or key),
                                     headers=self.headers, method="DELETE")
        try:
            with self.opener.open(req, timeout=DELETE_TIMEOUT):
                return True
        except urllib.error.HTTPError as exc:
            return exc.code == 404


class S3Storage:
    def __init__(self, cfg):
        try:
            import boto3
            from botocore.config import Config
        except ImportError:
            raise ValueError("使用 S3 存储需要安装 boto3") from None
        self.bucket = cfg["bucket"]
        self.prefix = object_path(cfg["prefix"].strip("/")) + "/" if cfg.get("prefix") else ""
        self.cdn = base_url(cfg["public_base"]) if cfg.get("public_base") else None
        endpoint = base_url(cfg["endpoint"]) if cfg.get("endpoint") else None
        if not all(cfg.get(k) for k in ("bucket", "access_key", "secret_key", "region")):
            raise ValueError("S3 配置不完整")
        self.client = boto3.client("s3", endpoint_url=endpoint, region_name=cfg["region"],
                                   aws_access_key_id=cfg["access_key"], aws_secret_access_key=cfg["secret_key"],
                                   aws_session_token=cfg.get("session_token") or None,
                                   config=Config(signature_version="s3v4", connect_timeout=OBJECT_TIMEOUT, read_timeout=OBJECT_TIMEOUT,
                                                 s3={"addressing_style": cfg.get("addressing_style", "auto")}))

    def _args(self, key):
        return {"Bucket": self.bucket, "Key": self.prefix + object_path(key)}

    def write(self, key, data, mime):
        self.client.put_object(**self._args(key), Body=data, ContentType=mime)
        return ""

    def download_url(self, key, locator):
        if self.cdn:
            return self.cdn + "/" + quote(self._args(key)["Key"])
        return self.client.generate_presigned_url("get_object", Params=self._args(key), ExpiresIn=site().rules.download_minutes * 60)

    def read(self, key, locator):
        try:
            stream = self.client.get_object(**self._args(key))["Body"]
        except self.client.exceptions.ClientError as exc:
            if exc.response["ResponseMetadata"]["HTTPStatusCode"] == 404:
                return None
            raise
        with stream:
            return read_limited(stream)

    def delete(self, key, locator):
        self.client.delete_object(**self._args(key))
        return True
