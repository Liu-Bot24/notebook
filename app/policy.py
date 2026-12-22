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
    "storage_profiles": (24, 1, 128, "图片", "网页添加的外部存储", "个"),
    "image_source_count": (32, 1, 128, "图片", "外链图片来源", "个"),
    "trash_days": (30, 1, 3650, "保留与备份", "最近删除保留", "天"),
    "versions": (30, 1, 1000, "保留与备份", "每篇历史版本", "份"),
    "backup_keep": (7, 1, 3650, "保留与备份", "每日数据库快照", "份"),
    "history_days": (180, 1, 3650, "保留与备份", "提醒修改记录", "天"),
    "snapshot_chars": (500, 1, 2097152, "自动版本", "单次修改绝对阈值", "字"),
    "snapshot_min": (50, 1, 2097152, "自动版本", "单次比例判定最少修改", "字"),
    "snapshot_base": (100, 1, 2097152, "自动版本", "单次比例判定最短原文", "字"),
    "snapshot_percent": (40, 1, 100, "自动版本", "单次修改比例阈值", "%"),
    "drift_chars": (1500, 1, 2097152, "自动版本", "累计修改绝对阈值", "字"),
    "drift_min": (200, 1, 2097152, "自动版本", "累计比例判定最少修改", "字"),
    "drift_percent": (50, 1, 100, "自动版本", "累计修改比例阈值", "%"),
    "reason_chars": (60, 1, 1000, "自动版本", "手动版本说明", "字"),
    "agent_reason_chars": (80, 1, 1000, "自动版本", "Agent 版本说明", "字"),
    "session_days": (180, 1, 3650, "登录与分享", "登录有效期", "天"),
    "share_minutes": (30, 1, 1440, "登录与分享", "分享码有效期", "分钟"),
    "folder_chars": (80, 1, 500, "笔记与提醒", "文件夹名称", "字"),
    "share_items": (500, 1, 1000, "登录与分享", "单次分享内容", "份"),
    "title_chars": (300, 1, 4096, "笔记与提醒", "笔记标题", "字"),
    "content_chars": (2097152, 1, 2097152, "笔记与提醒", "笔记正文", "字"),
    "todo_chars": (500, 1, 10000, "笔记与提醒", "提醒标题", "字"),
    "notes_chars": (5000, 1, 100000, "笔记与提醒", "提醒备注", "字"),
    "source_chars": (2000, 1, 100000, "笔记与提醒", "来源原文", "字"),
    "timed_default": (0, -1, 525600, "笔记与提醒", "新定时事项默认提前，-1 不提醒", "分钟"),
    "day_default": (0, -1, 365, "笔记与提醒", "新全天事项默认提前，-1 不提醒", "天"),
    "max_alert": (40320, 0, 525600, "笔记与提醒", "最大提前时间", "分钟"),
    "batch_items": (200, 1, 1000, "笔记与提醒", "批量创建或修改提醒", "条"),
    "selection_items": (1000, 1, 10000, "笔记与提醒", "移动、排序或回收站单次选择", "条"),
    "due_default_days": (1, 1, 366, "笔记与提醒", "到点查询默认跨度", "天"),
    "due_days": (62, 1, 366, "笔记与提醒", "到点查询跨度", "天"),
    "repeat_interval": (999, 1, 999, "笔记与提醒", "最大重复间隔", "周期"),
    "date_lookback": (60, 0, 365, "笔记与提醒", "未写年份时允许回溯", "天"),
    "upcoming_days": (7, 3, 365, "笔记与提醒", "近期分组跨度", "天"),
    "source_name_chars": (40, 1, 160, "笔记与提醒", "来源标识长度", "字"),
    "review_chars": (500, 1, 10000, "笔记与提醒", "待确认说明", "字"),
    "external_system_chars": (32, 1, 160, "笔记与提醒", "外部系统名称", "字"),
    "external_id_chars": (200, 1, 2000, "笔记与提醒", "外部系统 ID 长度", "字"),
    "calendar_days": (60, 0, 3650, "笔记与提醒", "日历显示已完成事项", "天"),
    "calendar_refresh": (15, 1, 1440, "笔记与提醒", "建议日历刷新间隔", "分钟"),
    "cache_entries": (40, 0, 500, "列表与同步", "网页请求缓存，0 关闭", "条"),
    "search_results": (100, 1, 1000, "列表与同步", "笔记搜索结果", "条"),
    "changes_page": (500, 1, 1000, "列表与同步", "提醒变更默认每页", "条"),
    "history_page": (100, 1, 500, "列表与同步", "修改记录默认每页", "条"),
    "mail_page": (200, 1, 1000, "列表与同步", "收件与发件列表", "条"),
    "thread_page": (300, 1, 1000, "列表与同步", "投递会话与待审批列表", "条"),
    "snippet_chars": (90, 1, 2000, "列表与同步", "笔记摘要", "字"),
    "version_preview": (120, 1, 2000, "列表与同步", "版本预览", "字"),
    "inbox_preview": (160, 1, 2000, "列表与同步", "收件箱摘要", "字"),
    "search_before": (30, 0, 1000, "列表与同步", "搜索命中前文", "字"),
    "toast_ms": (2200, 500, 60000, "列表与同步", "操作提示显示时长", "毫秒"),
    "error_ms": (4500, 500, 60000, "列表与同步", "错误提示显示时长", "毫秒"),
    "search_ms": (250, 0, 5000, "列表与同步", "搜索输入延迟", "毫秒"),
    "retry_ms": (5000, 500, 60000, "列表与同步", "保存失败重试间隔", "毫秒"),
    "pending_ms": (800, 100, 30000, "列表与同步", "上传中检查间隔", "毫秒"),
    "save_ms": (700, 100, 10000, "列表与同步", "自动保存延迟", "毫秒"),
    "poll_seconds": (6, 2, 3600, "列表与同步", "笔记与提醒刷新", "秒"),
    "tree_seconds": (30, 5, 3600, "列表与同步", "文件夹列表刷新", "秒"),
    "badge_seconds": (20, 5, 3600, "列表与同步", "Agent 未读刷新", "秒"),
    "handle_chars": (24, 8, 160, "Agent", "Agent 账号标识", "字"),
    "channel_chars": (32, 1, 160, "Agent", "投递用途标识", "字"),
    "agent_chars": (40, 1, 200, "Agent", "Agent 名称", "字"),
    "agent_notes": (5000, 1, 100000, "Agent", "每个 Agent 的笔记", "篇"),
    "recipients": (20, 1, 1000, "Agent", "单次收件人", "人"),
    "send_hours": (24, 1, 8760, "Agent", "投递次数统计周期", "小时"),
    "sends": (300, 1, 10000, "Agent", "周期内投递上限", "次"),
    "message_chars": (500, 1, 10000, "Agent", "投递附言", "字"),
    "policy_chars": (4000, 1, 100000, "Agent", "代审规则", "字"),
    "display_chars": (80, 1, 512, "站点与来源", "站点、主人、回复文件夹和存储线路名称", "字"),
    "source_labels_count": (50, 1, 500, "站点与来源", "提醒来源数量", "个"),
    "source_label_chars": (50, 1, 512, "站点与来源", "来源显示名", "字"),
    "preset_items": (64, 1, 512, "站点与来源", "每组提醒或投递预设", "项"),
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


def presets(values, minimum=1, maximum=525600):
    cap = RULES["preset_items"][2]
    if (not isinstance(values, list) or len(values) > cap
            or any(type(n) is not int or not minimum <= n <= maximum for n in values)):
        raise ValueError("请填写 %d 到 %d 的整数，每组最多 %d 项" % (minimum, maximum, cap))
    return tuple(sorted(set(values)))
