"""Paths, environment settings and limits."""

import datetime
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import ipaddress
import json
import os
import re

from . import policy
from .settings import flag, labels, load_settings, number, origin

load_settings()
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATIC_DIR = os.path.join(BASE_DIR, "static")
DATA_DIR = os.environ.get("NOTEBOOK_DATA_DIR", os.path.join(BASE_DIR, "data"))
AUTH_FILE = os.environ.get("NOTEBOOK_AUTH_FILE", os.path.join(DATA_DIR, "auth.json"))
STORAGE_LABELS = json.loads(os.getenv("NOTEBOOK_STORAGE_LABELS", "{}"))
DELIVERY_ROUTES = json.loads(os.getenv("NOTEBOOK_CDN_ROUTES", "{}"))
LEGACY_STORAGE = os.getenv("NOTEBOOK_LEGACY_IMAGE_STORAGE", "qiniu")
if not re.fullmatch("[a-z][a-z0-9_-]{0,39}", LEGACY_STORAGE):
    raise ValueError("旧图片来源标识无效")
QINIU_UPLOAD = os.getenv("NOTEBOOK_QINIU_UPLOAD_URL", "https://upload-z0.qiniup.com")
QINIU_REGION = os.getenv("NOTEBOOK_QINIU_REGION", "cn-east-1")
QINIU_UPLOAD_HOSTS = os.getenv("NOTEBOOK_QINIU_UPLOAD_HOSTS", ".qiniup.com,.qiniu.com").split(",")
S3_REGION = os.getenv("NOTEBOOK_S3_REGION", "us-east-1")
QINIU_FILE = os.environ.get("NOTEBOOK_QINIU_FILE", os.path.join(DATA_DIR, "qiniu.json"))
LISTEN_HOST = os.getenv("NOTEBOOK_HOST", "127.0.0.1").strip()
if not LISTEN_HOST or any(c.isspace() or c in "/?#@%[]" for c in LISTEN_HOST):
    raise ValueError("NOTEBOOK_HOST 应为主机名或不带方括号的 IP 地址")
if ":" in LISTEN_HOST:
    ipaddress.IPv6Address(LISTEN_HOST)
LISTEN_PORT = int(os.environ.get("NOTEBOOK_PORT", "4327"))
LOCAL_ORIGIN = "http://%s:%d" % ("[::1]" if ":" in LISTEN_HOST else "127.0.0.1", LISTEN_PORT)
PUBLIC_URL = os.environ.get("NOTEBOOK_PUBLIC_URL", LOCAL_ORIGIN).rstrip("/")
origin(PUBLIC_URL)
IMAGE_BASE_URL = os.getenv("NOTEBOOK_IMAGE_BASE_URL", "").rstrip("/")
if IMAGE_BASE_URL:
    origin(IMAGE_BASE_URL)
IMAGE_SOURCES = [origin(x.strip()) for x in os.getenv("NOTEBOOK_IMAGE_SOURCES", "").split(",") if x.strip()]
if any(not x.startswith("https://") for x in IMAGE_SOURCES):
    raise ValueError("外部图片源必须使用 HTTPS")
IMAGE_GC = flag("NOTEBOOK_IMAGE_GC", True)
if not 1 <= LISTEN_PORT <= 65535:
    raise ValueError("NOTEBOOK_PORT 必须在 1 到 65535 之间")
COOKIE_SECURE = flag("NOTEBOOK_COOKIE_SECURE", PUBLIC_URL.lower().startswith("https://"))
TRUSTED_PROXIES = tuple(ipaddress.ip_network(x.strip()) for x in os.getenv("NOTEBOOK_TRUSTED_PROXIES", "").split(",") if x.strip())
CLIENT_IP_HEADER = os.getenv("NOTEBOOK_CLIENT_IP_HEADER", "X-Real-IP")
if not all(re.fullmatch("[A-Za-z0-9-]+", h.strip()) for h in CLIENT_IP_HEADER.split(",")):
    raise ValueError("NOTEBOOK_CLIENT_IP_HEADER 无效")
SOURCE_LABELS = labels(os.getenv("NOTEBOOK_SOURCE_LABELS", "{}"))
COOKIE_NAME = "__Host-nb_session" if COOKIE_SECURE else "nb_session"

SESSION_RENEW_AFTER = number("NOTEBOOK_SESSION_RENEW_SECONDS", 86400, 0)
MAINTENANCE_SECONDS = number("NOTEBOOK_MAINTENANCE_SECONDS", 3600)
MAX_BODY = number("NOTEBOOK_REQUEST_MIB", 8) * 1024 * 1024
SETTINGS_BYTES = number("NOTEBOOK_SETTINGS_KIB", 64) * 1024
IMAGE_REPLY_BYTES = number("NOTEBOOK_IMAGE_REPLY_KIB", 64) * 1024
STATIC_CACHE_SECONDS = number("NOTEBOOK_STATIC_CACHE_SECONDS", 31536000, 0)
GZIP_MIN = number("NOTEBOOK_GZIP_MIN_BYTES", 1024, 0)
AGENT_ACTIVITY = number("NOTEBOOK_AGENT_ACTIVITY_SECONDS", 60, 0)
SHARE_GRACE = number("NOTEBOOK_SHARE_GRACE_SECONDS", 86400, 0)
DB_TIMEOUT = number("NOTEBOOK_DB_TIMEOUT_SECONDS", 30)
UPLOAD_TIMEOUT = number("NOTEBOOK_UPLOAD_TIMEOUT_SECONDS", 60)
OBJECT_TIMEOUT = number("NOTEBOOK_OBJECT_TIMEOUT_SECONDS", 60)
DELETE_TIMEOUT = number("NOTEBOOK_DELETE_TIMEOUT_SECONDS", 30)
BACKUP_ATTEMPTS = number("NOTEBOOK_BACKUP_ATTEMPTS", 3)
BACKUP_DELAY = number("NOTEBOOK_BACKUP_RETRY_SECONDS", 2, 0)
PAD_ID = "pad"
TODO_SCOPE = "todos"  # pseudo doc id that grants a connection access to the to-do list
HUMAN = "human"
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
IMAGE_TYPES = {
    "image/png": "png", "image/jpeg": "jpg", "image/gif": "gif", "image/webp": "webp",
    "image/heic": "heic", "image/heif": "heif", "image/avif": "avif", "image/bmp": "bmp",
}
IMAGE_TOKEN_RE = re.compile(r"!\[[^\]\n]*\]\(nbimg:([A-Za-z0-9/._-]+)\)")
IMAGE_KEY_RE = re.compile(r"^n/\d{4}/\d{2}/[0-9a-f]{32}\.[a-z0-9]{2,5}$")


TODO_ITEM = {"id": TODO_SCOPE, "kind": TODO_SCOPE, "title": "提醒"}
TODO_LIVE = "deleted_at IS NULL AND archived_at IS NULL"
TID = "(?P<tid>[0-9a-f]{16})"
TZ_NAME = os.getenv("NOTEBOOK_TIMEZONE", "Asia/Shanghai")


def timezone_for(name):
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except (ImportError, KeyError):
        if name == "Asia/Shanghai":
            return datetime.timezone(datetime.timedelta(hours=8), "CST")
        if name == "UTC":
            return datetime.timezone.utc
        raise ValueError("时区不可用，请检查时区名称及 tzdata 安装") from None


ALLDAY_TIME = os.getenv("NOTEBOOK_ALLDAY_TIME", "09:00")
if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", ALLDAY_TIME):
    raise ValueError("NOTEBOOK_ALLDAY_TIME 应为 HH:MM")
TODO_SNAP = ("text", "notes", "due_date", "due_time", "rrule", "alert_minutes", "source", "source_text",
             "needs_review", "review_note", "external_ids", "done_at", "archived_at", "deleted_at", "series_id")
PUBLIC_NAME = {"text": "title"}
WEEKDAYS = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")
WD_CN = "一二三四五六日"
FREQ_UNIT = {"DAILY": "天", "WEEKLY": "周", "MONTHLY": "个月", "YEARLY": "年"}
EXT_KEY_RE = re.compile(r"[a-z0-9][a-z0-9_.-]*")
SYSTEM_ACTOR = ("system", "日期整理")


def workday_list(values):
    if not isinstance(values, list) or any(day not in WEEKDAYS for day in values):
        raise ValueError("请使用周一至周日对应的 MO、TU、WE、TH、FR、SA、SU")
    return tuple(day for day in WEEKDAYS if day in values)


@dataclass(frozen=True)
class Site:
    """One consistent view for a request, including settings changed through the UI."""
    title: str = os.getenv("NOTEBOOK_TITLE", "快捷记事本")
    owner_name: str = os.getenv("NOTEBOOK_OWNER_NAME", "我")
    mail_folder: str = os.getenv("NOTEBOOK_MAIL_FOLDER", "Agent 往来")
    workdays: tuple = workday_list(json.loads(os.getenv("NOTEBOOK_WORKDAYS", '["MO","TU","WE","TH","FR"]')))
    quick_days: tuple = policy.presets(json.loads(os.getenv("NOTEBOOK_QUICK_DAYS", "[0,1]")), 0, 365)
    timed_alerts: tuple = policy.presets(json.loads(os.getenv("NOTEBOOK_TIMED_ALERTS", "[5,15,30,60,120,1440]")))
    day_alerts: tuple = policy.presets(json.loads(os.getenv("NOTEBOOK_DAY_ALERTS", "[1,2,7]")))
    delivery_days: tuple = policy.presets(json.loads(os.getenv("NOTEBOOK_DELIVERY_DAYS", "[1,7,30]")))
    rules: policy.Policy = policy.apply(policy.DEFAULTS, json.loads(os.getenv("NOTEBOOK_RULES", "{}")))
    public_url: str = PUBLIC_URL
    timezone: str = TZ_NAME
    zone: datetime.tzinfo = timezone_for(TZ_NAME)
    allday_time: str = ALLDAY_TIME
    image_base_url: str = IMAGE_BASE_URL
    image_sources: tuple = tuple(IMAGE_SOURCES)
    image_gc: bool = IMAGE_GC
    source_labels: tuple = tuple(SOURCE_LABELS.items())
    storage: object = None

    def default_alert(self, timed):
        value = self.rules.timed_default if timed else self.rules.day_default * 1440
        return None if value < 0 else value

    @property
    def allday_remind(self):
        return int(self.allday_time[:2]) * 60 + int(self.allday_time[3:])


DEFAULT_SITE = Site()
_current = DEFAULT_SITE
_request = ContextVar("notebook_site", default=None)


def site():
    return _request.get() or _current


def publish(value):
    global _current
    _current = value


@contextmanager
def snapshot():
    token = _request.set(_current)
    try:
        yield
    finally:
        _request.reset(token)
