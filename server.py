#!/usr/bin/env python3
"""快捷记事本：单进程 Web 应用，默认仅需 Python 标准库和时区数据。

数据保存在 SQLite；图片默认保存在本机，可按部署配置接入外部存储。
代码在 app/ 包里，这个文件是入口：systemd、deploy/dev-server.ps1 和测试都运行它。
"""
import os
import sys

# `python -I` (used by systemd) does not put the script's folder on sys.path.
root = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, root)
# Optional dependencies installed alongside the code by the administrator.
packages = os.path.join(root, ".packages")
if os.path.isdir(packages):
    sys.path.insert(1, packages)

from app.main import main  # noqa: E402

if __name__ == "__main__":
    main()
