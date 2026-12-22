"""Storage profiles are stable IDs. Switching the default never moves existing objects."""
import copy
import os
import re
import secrets
import sqlite3
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

from . import delivery
from .config import DATA_DIR, LEGACY_STORAGE, STORAGE_LABELS, DELIVERY_ROUTES, IMAGE_BASE_URL, IMAGE_KEY_RE, IMAGE_SOURCES, QINIU_FILE
from .external import HttpStorage, S3Storage, read_limited
from .qiniu import Qiniu, load_qiniu
from .settings import origin
from .util import load_json_file


class LocalStorage:
    def __init__(self, directory):
        self.root = Path(directory).resolve()

    def path(self, key):
        if not IMAGE_KEY_RE.fullmatch(key):
            raise ValueError("图片标识无效")
        path = (self.root / key).resolve()
        if self.root not in path.parents:
            raise ValueError("图片路径超出存储目录")
        return path

    def write(self, key, data, mime):
        path = self.path(key)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
            try:
                f.write(data)
                f.flush()
            except OSError:
                f.close()
                path.unlink()
                raise
        return ""

    def download_url(self, key, locator):
        return None

    def read(self, key, locator):
        try:
            with self.path(key).open("rb") as f:
                return read_limited(f)
        except FileNotFoundError:
            return None

    def delete(self, key, locator):
        self.path(key).unlink(missing_ok=True)
        return True


class Storage:
    def __init__(self):
        self.labels = {"local": "本地存储", **STORAGE_LABELS}
        self.legacy = LEGACY_STORAGE
        self.profiles = {"local": LocalStorage(os.getenv("NOTEBOOK_IMAGE_DIR") or Path(DATA_DIR) / "images")}
        # Before profiles, every upload was a Qiniu object. Keep those installations working.
        legacy = os.getenv("NOTEBOOK_QINIU_JSON") or os.path.isfile(QINIU_FILE)
        self.active = os.getenv("NOTEBOOK_IMAGE_STORAGE", "qiniu" if legacy else "local")
        if legacy:
            self.profiles["qiniu"] = load_qiniu()
        path = os.getenv("NOTEBOOK_STORAGE_FILE")
        if path:
            for name, cfg in load_json_file(path).items():
                if name in ("local", "qiniu", "disabled") or not re.fullmatch("[a-z][a-z0-9_-]{0,39}", name):
                    raise ValueError("存储配置名称无效或与内置名称重复")
                factory = {"http": HttpStorage, "s3": S3Storage, "qiniu": Qiniu}.get(cfg["type"])
                if not factory:
                    raise ValueError("不支持的图片存储类型")
                self.profiles[name] = factory(cfg)
                if cfg.get("display_name"):
                    self.labels[name] = delivery.display_name(cfg["display_name"])
        self.delivery = delivery.validate_routes(DELIVERY_ROUTES, self.profiles)
        self.signing_key = secrets.token_bytes(32)
        self._configure(IMAGE_SOURCES, IMAGE_BASE_URL)

    def label(self, name):
        return self.labels.get(name) or (getattr(self.profiles[name], "bucket", None) if name == self.legacy else None) or name

    def configured(self, values, active, profiles, domains, aliases, routes):
        result = copy.copy(self)
        result.profiles = self.profiles.copy()
        result.active = active
        for name, cfg in profiles.items():
            if name in result.profiles or name in ("qiniu", "disabled"):
                raise ValueError("存储名称已占用")
            result.profiles[name] = {"qiniu": Qiniu, "http": HttpStorage, "s3": S3Storage}[cfg["type"]](cfg)
        for name, url in domains.items():
            backend = copy.copy(result.get(name))
            if isinstance(backend, Qiniu):
                backend.download_base = url
            elif isinstance(backend, S3Storage):
                backend.cdn = url or None
            else:
                raise ValueError("该存储不支持独立 CDN 地址")
            result.profiles[name] = backend
        result.labels = {**self.labels, **aliases}
        result.delivery = delivery.validate_routes({**self.delivery, **routes}, result.profiles)
        result._configure(values.image_sources, values.image_base_url)
        return result

    def _configure(self, image_sources, image_base_url):
        self.writer = self.profiles.get(self.active)
        if not self.writer and self.active != "disabled":
            raise ValueError("找不到指定的图片存储配置，请核对 NOTEBOOK_IMAGE_STORAGE 和存储文件")
        self.upload_origin = origin(self.writer.upload_url, allow_path=True) if isinstance(self.writer, Qiniu) else ""
        sources = set(image_sources)
        for name in self.delivery:
            route = delivery.active(self.delivery, name)
            if route:
                sources.add(origin(route["base"], allow_path=True))
        if image_base_url:
            sources.add(image_base_url)
        # Determine the actual download origins for CSP without fetching any images.
        for profile in self.profiles.values():
            sample = profile.download_url("n/2000/01/" + "0" * 32 + ".png", "")
            if sample:
                parts = urlsplit(sample)
                sources.add(origin(parts.scheme + "://" + parts.netloc))
        self.image_origins = " ".join(sorted(sources))

    def check_existing(self):
        """Preflight a deployment without opening a writable DB or migrating the schema."""
        path = Path(DATA_DIR, "notebook.db")
        if not path.is_file():
            return
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            columns = {row[1] for row in db.execute("PRAGMA table_info(images)")}
            if not columns:
                return
            column = "storage" if "storage" in columns else None
            if column is None:
                if db.execute("SELECT 1 FROM images LIMIT 1").fetchone():
                    self.get(self.legacy)
                return
            for name, in db.execute("SELECT DISTINCT " + column + " FROM images"):
                self.get(name)

    def get(self, name):
        if name not in self.profiles:
            raise ValueError("缺少历史图片存储配置 %s，请保留该配置" % name)
        return self.profiles[name]
