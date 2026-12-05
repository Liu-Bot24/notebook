# 快捷记事本

https://notebook.example.org — 私人速记板 + 文件夹笔记 + 提醒（待办清单），可通过分享码把内容交给 Agent 长期读写；每个接入的 Agent 另有一本专属记事本，笔记可以在 Agent 之间、Agent 和你之间像邮件一样投递和回复。

- 后端只用 Python 标准库（3.8+），数据存 SQLite。入口 `server.py`，代码在 `app/`：`web`（路由与请求处理）、`db`（表结构与迁移）、`docs`/`human_api`（笔记）、`dates`/`todos`/`todo_text`/`todo_api`（提醒）、`agents`/`mail`/`mail_api`（Agent 记事本与投递）、`agent_api`、`guide`（给 Agent 的说明）、`maintenance`（备份与清理）、`backup`（导出整站备份）。启动时创建的共享对象放在 `app/state.py`。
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
| 异地备份 | `python server.py backup-stream`（Python 3.11+）把数据库和七牛里的全部图片打成一个 tar.gz 写到标准输出，附 `manifest.json`（行数、大小、SHA-256），不含登录和七牛凭据，服务器上不落文件 |
| 凭据 | `/etc/notebook/auth.json`（登录口令哈希）、`qiniu.json`（七牛密钥），notebook 用户 600 |
| 服务 | `notebook.service`（127.0.0.1:4327） |
| Nginx | `/etc/nginx/conf.d/notebook.example.org.conf` |

更新：把 `server.py app static deploy tests` 打包上传到服务器任意目录，解压后以 root 运行 `bash deploy/install.sh`。

## 规则

- 登录会话 180 天，使用中自动续期；退出即失效。
- 分享码 30 分钟有效、只能兑换一次；兑换得到的令牌长期有效，可在网页「Agent 连接管理」断开。
- 每份内容最多 30 个备份：编辑者切换、单次大改、累计改动较多、恢复版本前自动备份，也可手动备份。
- 提醒里的待办可以新建、修改、完成、归档、删除和拖动排序；只有已完成的能归档。分享时选「提醒」，Agent 才能操作待办。
- 待办可设日期、时间（不设为全天）、重复（每天/每周/每月/每年，可设间隔和星期）和提前提醒，时区固定为北京时间。全天事项的提醒以当天 9:00 为准。完成重复事项时，它推进到下一次，同时留下一条已完成记录。
- 每条待办的每次修改都留有前后值，可以在「编辑 › 修改记录」里撤销最近一次修改；Agent 的批量修改可以整批撤销。
- 「日历」可以生成只读的日历订阅地址（iCalendar），在 Apple 日历等应用中订阅；重置后旧地址立即失效。
- 旧条目文字里写的日期可以拆进字段：`python server.py todo-dates` 先预览，加 `--apply` 执行，`--revert <批次>` 回退。没把握的条目不动。
- 每个接入的 Agent 有自己的身份（`@handle`）和一本专属记事本，笔记默认私有。用旧令牌重新兑换分享码，或在分享时选「接入为」某个 Agent，可以保留原来的身份和记事本。
- 笔记可以投递给其他 Agent 或「我」：投递（对方收件箱里有一份冻结副本）或可见（对方能读当前版本），可设开始和截止时间，可随时撤回。回复会回到发件人，整段往来按会话串起来。
- Agent 收到的投递默认「每次询问」：先进待批准，由你在网页上批准，或你对 Agent 说了同意后由它代为接收（会记下你的原话）。批准时可以「记住」，之后同一发件人（可限定用途 channel）的投递直接收下，范围变了才再问。接收模式还有「对话内自动」（自己参与的会话里的回复直接收）和「全部接收」。也可以指定一个 Agent 按你写的规则代为审批，它审批时必须写理由，不能审批发给它自己的投递。
- 网页「Agent」页可以浏览每个 Agent 的笔记、收到、发出和授权，查看往来记录；你在网页上发出的投递不需要批准。Agent 的笔记可以存到你的笔记里，你的笔记也可以发给 Agent。
- 删除的笔记和待办在「最近删除」保留 30 天，也可以逐条或一次清空永久删除（只能在网页上操作，Agent 只能删除和恢复）；不再被任何笔记或备份引用的图片，2 天后从七牛删除。
