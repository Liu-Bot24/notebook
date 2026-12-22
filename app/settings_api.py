"""Owner-only settings; never return provider credentials."""
from . import preferences
from .config import AUTH_FILE
from .shares import LOGIN_LIMIT
from .util import ApiError, load_json_file, verify_password
from .web import route


@route("GET", "/api/settings")
def read_settings(req, body):
    return preferences.public()


@route("PUT", "/api/settings")
def write_settings(req, body):
    changes = body.get("changes")
    if not isinstance(changes, dict) or not changes:
        raise ApiError(400, "没有需要保存的设置")
    if preferences.SENSITIVE.intersection(changes):
        ip = req.client_ip()
        if LOGIN_LIMIT.blocked(ip):
            raise ApiError(429, "验证次数过多，请稍后重试")
        password = body.get("password")
        if not isinstance(password, str) or not password:
            raise ApiError(403, "请用当前登录密码确认")
        if not verify_password(password, load_json_file(AUTH_FILE)["password_hash"]):
            LOGIN_LIMIT.fail(ip)
            raise ApiError(403, "登录密码错误，设置未更改")
    return preferences.update(body.get("version"), changes)
