# 快捷记事本

https://notebook.example.org — 私人速记板 + 文件夹笔记 + 提醒（待办清单），可通过分享码把内容交给 Agent 长期读写。

- 单文件后端 `server.py`，只用 Python 标准库（3.8+），数据存 SQLite。
- 前端 `static/`，原生 JS；拖动排序用 SortableJS 1.15.6（`static/vendor`，MIT）。
- 图片由浏览器直传七牛私有空间 `your-private-bucket`，页面和 Agent 拿到的是 2 小时有效的签名链接。
- Agent 接口说明：`/api/agent/guide`（公开）。

## 本地开发

```powershell
pwsh -File deploy/dev-server.ps1        # http://127.0.0.1:4327，首次运行时为 dev 设置密码
python tests/test_api.py                # 端到端接口测试（临时目录、随机端口）
```

修改 `static/` 后需重启服务，静态资源版本号在启动时计算。

## 服务器

| 项目 | 位置 |
| --- | --- |
| 代码 | `/opt/notebook` |
| 数据 | `/var/lib/notebook/notebook.db`，每日备份在 `backups/`（保留 7 天） |
| 凭据 | `/etc/notebook/auth.json`（登录口令哈希）、`qiniu.json`（七牛密钥），notebook 用户 600 |
| 服务 | `notebook.service`（127.0.0.1:4327） |
| Nginx | `/etc/nginx/conf.d/notebook.example.org.conf` |

更新：把 `server.py static deploy tests` 打包上传到服务器任意目录，解压后以 root 运行 `bash deploy/install.sh`。

## 规则

- 登录会话 180 天，使用中自动续期；退出即失效。
- 分享码 30 分钟有效、只能兑换一次；兑换得到的令牌长期有效，可在网页「Agent 连接管理」断开。
- 每份内容最多 30 个备份：编辑者切换、单次大改、累计改动较多、恢复版本前自动备份，也可手动备份。
- 提醒里的待办可以新建、修改、完成、归档、删除和拖动排序；只有已完成的能归档。分享时选「提醒」，Agent 才能操作待办。
- 待办可设日期、时间（不设为全天）、重复（每天/每周/每月/每年，可设间隔和星期）和提前提醒，时区固定为北京时间。全天事项的提醒以当天 9:00 为准。完成重复事项时，它推进到下一次，同时留下一条已完成记录。
- 每条待办的每次修改都留有前后值，可以在「编辑 › 修改记录」里撤销最近一次修改；Agent 的批量修改可以整批撤销。
- 「日历」可以生成只读的日历订阅地址（iCalendar），在 Apple 日历等应用中订阅；重置后旧地址立即失效。
- 旧条目文字里写的日期可以拆进字段：`python server.py todo-dates` 先预览，加 `--apply` 执行，`--revert <批次>` 回退。没把握的条目不动。
- 删除的笔记和待办在「最近删除」保留 30 天；不再被任何笔记或备份引用的图片，2 天后从七牛删除。
