"""One definition for operator defaults, owner controls, validation and API limits."""
from collections import namedtuple


# The bounding ranges protect the single-process server. The actual operating
# values come from deployment settings and, optionally, the owner preferences.
RULES = {
    # key: (default, minimum, maximum, group, label, unit)
    "image_mib": (20, 1, 64, "图片", "单张上传上限", "MiB"),
    "upload_minutes": (15, 1, 1440, "图片", "上传凭证有效期", "分钟"),
    "download_minutes": (120, 1, 10080, "图片", "图片链接有效期", "分钟"),
    "orphan_days": (2, 1, 3650, "图片", "未引用图片保留", "天"),
    "trash_days": (30, 1, 3650, "保留与备份", "最近删除保留", "天"),
    "versions": (30, 1, 1000, "保留与备份", "每篇历史版本", "份"),
    "backup_keep": (7, 1, 3650, "保留与备份", "每日数据库快照", "份"),
    "history_days": (180, 1, 3650, "保留与备份", "提醒修改记录", "天"),
    "session_days": (180, 1, 3650, "登录与分享", "登录有效期", "天"),
    "share_minutes": (30, 1, 1440, "登录与分享", "分享码有效期", "分钟"),
    "folder_chars": (80, 1, 500, "笔记与提醒", "文件夹名称", "字"),
    "share_items": (500, 1, 1000, "登录与分享", "单次分享内容", "份"),
    "title_chars": (300, 1, 4096, "笔记与提醒", "笔记标题", "字"),
    "content_chars": (2097152, 1, 2097152, "笔记与提醒", "笔记正文", "字"),
    "todo_chars": (500, 1, 10000, "笔记与提醒", "提醒标题", "字"),
    "notes_chars": (5000, 1, 100000, "笔记与提醒", "提醒备注", "字"),
    "source_chars": (2000, 1, 100000, "笔记与提醒", "来源原文", "字"),
    "max_alert": (40320, 0, 525600, "笔记与提醒", "最大提前时间", "分钟"),
    "batch_items": (200, 1, 1000, "笔记与提醒", "批量操作上限", "条"),
    "due_days": (62, 1, 366, "笔记与提醒", "到点查询跨度", "天"),
    "calendar_days": (60, 0, 3650, "笔记与提醒", "日历显示已完成事项", "天"),
    "calendar_refresh": (15, 1, 1440, "笔记与提醒", "建议日历刷新间隔", "分钟"),
    "search_results": (100, 1, 1000, "列表与同步", "笔记搜索结果", "条"),
    "changes_page": (500, 1, 1000, "列表与同步", "提醒变更默认每页", "条"),
    "history_page": (100, 1, 500, "列表与同步", "修改记录默认每页", "条"),
    "mail_page": (200, 1, 1000, "列表与同步", "收件与发件列表", "条"),
    "thread_page": (300, 1, 1000, "列表与同步", "投递会话与待审批列表", "条"),
    "save_ms": (700, 100, 10000, "列表与同步", "自动保存延迟", "毫秒"),
    "poll_seconds": (6, 2, 3600, "列表与同步", "笔记与提醒刷新", "秒"),
    "tree_seconds": (30, 5, 3600, "列表与同步", "文件夹列表刷新", "秒"),
    "badge_seconds": (20, 5, 3600, "列表与同步", "Agent 未读刷新", "秒"),
    "agent_chars": (40, 1, 200, "Agent", "Agent 名称", "字"),
    "agent_notes": (5000, 1, 100000, "Agent", "每个 Agent 的笔记", "篇"),
    "recipients": (20, 1, 1000, "Agent", "单次收件人", "人"),
    "sends": (300, 1, 10000, "Agent", "24 小时投递上限", "次"),
    "message_chars": (500, 1, 10000, "Agent", "投递附言", "字"),
    "policy_chars": (4000, 1, 100000, "Agent", "代审规则", "字"),
}
Policy = namedtuple("Policy", RULES)
DEFAULTS = Policy(**{key: row[0] for key, row in RULES.items()})
IMAGE_READ_BYTES = RULES["image_mib"][2] * 1024 * 1024


def apply(base, changes):
    if not isinstance(changes, dict) or changes.keys() - RULES.keys():
        raise ValueError("规则名称无效")
    for key, value in changes.items():
        _, low, high, _, label, unit = RULES[key]
        if type(value) is not int or not low <= value <= high:
            raise ValueError(f"{label}应为 {low} 至 {high} {unit}的整数")
    return base._replace(**changes)


def schema():
    return [dict(key=k, minimum=lo, maximum=hi, group=g, label=label, unit=u)
            for k, (_, lo, hi, g, label, u) in RULES.items()]


def presets(values):
    if (not isinstance(values, list) or len(values) > 64
            or any(type(n) is not int or n < 1 or n > 525600 for n in values)):
        raise ValueError("请填写正整数选项，每组最多 64 项")
    return tuple(sorted(set(values)))
