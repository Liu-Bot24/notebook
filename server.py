#!/usr/bin/env python3
"""快捷记事本：单进程 Web 应用，只依赖 Python 标准库（3.8+）。

数据保存在 SQLite；图片直接从浏览器上传到七牛私有空间，服务器只签发上传凭证和限时下载链接。
代码在 app/ 包里，这个文件是入口：systemd、deploy/dev-server.ps1 和测试都运行它。
"""
import os
import sys

# `python -I` (used by systemd) does not put the script's folder on sys.path.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.main import main  # noqa: E402

if __name__ == "__main__":
    main()
