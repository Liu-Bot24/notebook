# 快捷记事本

一个自托管的个人 Web 记事本。打开速记板就能输入文字、粘贴图片，笔记按文件夹整理，提醒支持重复、提前提醒和日历订阅。你可以把选定的内容交给 Agent，也可以只给它一本独立的记事本。

**默认单用户、SQLite、本地图片存储。** 无需云服务或前端构建。服务运行在站点根路径，建议使用 Python 3.11 或更新版本。

## 快速开始

在项目目录执行以下命令。Linux 和 macOS 上可用 `python3` 替换 `python`。

```console
python server.py init
python server.py
```

首次运行按提示创建账号，密码至少 12 个字符。已有账号不会被覆盖。打开 [本机记事本](http://127.0.0.1:4327)，登录后可直接使用。按 Ctrl+C 停止，下次只需第二条命令。升级前请保留数据和配置。

| 默认位置 | 内容 |
| --- | --- |
| `data/notebook.db` | 笔记、提醒、版本、分享和 Agent 数据 |
| `data/images/` | 本机保存的图片原文件 |
| `data/auth.json` | 用户名和密码哈希 |
| `data/backups/` | 每日数据库快照，默认保留 7 份，不含图片文件 |

## 网页设置

登录后打开右上角 **⋯ → 系统设置**。仅记事本主人能打开和保存设置，Agent 的访问令牌没有此权限。

| 分区 | 可操作内容 |
| --- | --- |
| 图片存储 | 填写或修改存储名称，切换本地或外部存储，按接入协议添加新存储、更新网页保存的凭据，控制自动清理 |
| CDN 与图源 | 为每个存储添加、命名、切换和移除多条分发线路，管理允许展示的 HTTPS 图片源 |
| 提醒时间 | 修改时区、全天提醒时间和提前提醒预设，预览当地时间 |
| 站点与来源 | 修改站点名、主人显示名、回复文件夹默认名、公开地址、投递期限选项与提醒来源名称 |
| 使用规则 | 调整来源与存储数量、图片、版本、保留与备份、登录分享、笔记提醒、摘要预览、同步、提示时长和 Agent 投递周期与限额 |

缩短保留期限或降低版本上限可能在下次清理或保存时移除较早的数据。先备份再调整。降低上传上限不会阻止读取已经保存的大图。调低文字长度后，旧内容可以保留或缩短，不能继续增加超限内容。移动、排序和回收站操作按单次选择的条数限制，分享和批量新建提醒使用各自的上限。网页请求缓存只在当前页面内保留，用于复用服务器确认未变化的结果。修改回复文件夹默认名不重命名已有文件夹。登录期限变更作用于新登录和后续续期，已发出的分享码保留原到期时间。

保存后新请求立即生效。修改存储或域名时，浏览器可能需要刷新以使用新的图片访问策略。切换存储不会迁移或删除旧图片。换桶时请添加新配置并保留原配置。新增存储、更新访问凭据、更改分发线路、公开地址或使用规则时需要再次输入当前登录密码。只在本机或 HTTPS 连接上填写凭据。

网页只记录改动的项目，优先于环境变量与部署文件。将设置改回部署默认值会解除对应覆盖。文件位于数据目录下的 `web-settings.json`，可能含你在网页新增的存储凭据，已有部署凭据不会回显或复制到此文件。请将它与登录和存储配置一起单独安全备份，`backup-stream` 不会导出这些文件。监听地址、文件位置、可信代理和 TLS 由部署端管理。

### 自动版本与提醒

在“提醒时间”勾选工作日，选择“工作日”重复时使用这组星期。已有提醒保留原有星期。快捷日期按站点所在地计算，填 `0, 1, 3` 会显示今天、明天和 3 天后。清空相应选项可隐藏工作日或快捷日期按钮。

“使用规则”中可分别设置新定时事项默认提前的分钟数、新全天事项默认提前的天数。填 `-1` 关闭默认提醒，填 `0` 在指定时间或全天提醒时间提醒。明确选过的提醒选项优先。到点查询默认跨度只在调用方省略结束时间时生效。投递上限按每个 Agent 在指定小时数内的发送次数滚动计算。

单次修改达到绝对阈值时自动备份，或者在原文和修改量达到最少字数后，按修改比例判定。累计修改会对比最近一个版本。内容没有变化时不重复备份。重复间隔和提前时间上限在网页和接口共用，调低上限不会删除已保存的提醒。日期解析的回溯天数用于处理未写年份的日期。

## 站点配置

可用进程环境变量，或将 `NOTEBOOK_CONFIG_FILE` 指向 UTF-8 文本文件。每行写一个 `名称=值`，不加外层引号，不展开变量，整行以 `#` 开头表示注释。进程环境变量优先。配置文件遇到拼写错误、重复项或无效开关会停止启动。改动后重启服务。初始化、启动、备份使用相同的配置文件。

以下示例可在本机保存为 `notebook.env`。Windows PowerShell 用 `$env:NOTEBOOK_CONFIG_FILE = "$PWD\notebook.env"`，Linux 用 `export NOTEBOOK_CONFIG_FILE="$PWD/notebook.env"`。

```ini
NOTEBOOK_PUBLIC_URL=http://127.0.0.1:4327
NOTEBOOK_TIMEZONE=Asia/Shanghai
NOTEBOOK_ALLDAY_TIME=09:00
NOTEBOOK_IMAGE_STORAGE=local
```

| 配置项 | 作用和默认值 |
| --- | --- |
| `NOTEBOOK_HOST`、`NOTEBOOK_PORT` | 监听地址与端口，支持 IPv4 和 IPv6。IPv6 监听地址不加方括号，公开 URL 中的 IPv6 地址要加方括号。默认 `127.0.0.1`、`4327` |
| `NOTEBOOK_PUBLIC_URL` | 用户和 Agent 实际访问的根地址，默认指向本机监听端口。用于生成邀请、图片链接和日历订阅地址。对外部署时填写自己的 HTTPS 域名 |
| `NOTEBOOK_COOKIE_SECURE` | HTTPS 默认 `1`，本机 HTTP 默认 `0` |
| `NOTEBOOK_DATA_DIR`、`NOTEBOOK_AUTH_FILE` | 数据目录和登录配置，默认见上表。服务部署推荐绝对路径 |
| `NOTEBOOK_TIMEZONE` | IANA 时区，默认 `Asia/Shanghai`。例如 `America/New_York`。Windows 或精简系统缺少时区数据时运行 `python -m pip install tzdata` |
| `NOTEBOOK_ALLDAY_TIME` | 全天事项的提醒基准时间，默认 `09:00` |
| `NOTEBOOK_SOURCE_LABELS` | 待办来源标签，例如 `{"voice":"语音","calendar":"日历"}`。未配置的来源显示原始名称 |
| `NOTEBOOK_TRUSTED_PROXIES` | 默认空，只识别直连地址。使用反向代理时填写直接连接服务的可信代理 IP 或 CIDR，逗号分隔 |
| `NOTEBOOK_CLIENT_IP_HEADER` | 默认 `X-Real-IP`。仅对可信代理读取，可按优先级列出多个单 IP 请求头。代理必须覆盖外部传入的同名头 |

“今天”、重复日期、备份日期和邀请到期时间使用站点时区。切换时区保留待办的日历日期和钟表时间，实际提醒时刻随新时区变化。夏令时跳过的时间按跳过的时长顺延，重复的钟点取第一次。全天提前一天按当地日历计算，定时事项的提前分钟数按实际经过时间计算。

可用 `NOTEBOOK_TITLE` 预设站点名，`NOTEBOOK_RULES` 以 JSON 对象预设使用规则。每个键的默认值、范围和单位见 [规则表](app/policy.py)。`NOTEBOOK_TIMED_ALERTS`（分钟）、`NOTEBOOK_DAY_ALERTS` 与 `NOTEBOOK_DELIVERY_DAYS`（天）接受 JSON 正整数数组。`NOTEBOOK_QUICK_DAYS` 接受 0 到 365 的整数数组。`NOTEBOOK_WORKDAYS` 接受 `MO` 到 `SU` 的星期代码数组。其他部署项见 [配置示例](deploy/notebook.env.example)。

设置请求同时受 `NOTEBOOK_REQUEST_MIB` 和 `NOTEBOOK_SETTINGS_KIB` 限制，后者默认 64 KiB。HTTP 图床上传后返回的 JSON 由 `NOTEBOOK_IMAGE_REPLY_KIB` 限制，默认 64 KiB，与图片本身大小无关。带版本号的静态资源按 `NOTEBOOK_STATIC_CACHE_SECONDS` 缓存，默认一年，设为 0 时每次向服务器确认。

## 选择图片存储

**存储名称和接入协议可以分开选择。** 在“图片存储”中输入你习惯的名称，例如「个人图库」「公司云盘」，可用中文和空格。已有配置也能改名，图片仍按原内部标识访问。新建存储时根据服务支持的接口选择 S3、HTTP 或七牛 Kodo 直传。名称不会改变协议。要更换服务商、账号或存储桶，添加新配置并选择它，保留旧配置。

单张图片默认最大 20 MiB。默认放在本机，用 `NOTEBOOK_IMAGE_DIR` 可指定独立目录。请把图片目录放在公开静态目录之外。网页通过登录会话访问，Agent 读取笔记后得到限时链接。由本站签发的图片链接默认有效 2 小时，重启服务后需重新读取笔记。

| `NOTEBOOK_IMAGE_STORAGE` | 新上传的图片去向 |
| --- | --- |
| `local` | 本机目录，新安装默认启用 |
| `disabled` | 关闭新上传和图片清理，已有图片仍可通过保留的配置读取 |
| `qiniu` | 七牛私有空间，浏览器或 Agent 持临时上传凭证直传 |
| 自定义名称 | 选择 `NOTEBOOK_STORAGE_FILE` 中同名的 S3、HTTP 或七牛配置 |

每张图保存所属存储的稳定标识。切换默认存储只影响后续上传。**请保留旧配置和旧文件，换桶时使用新名称。** 切换存储不会自动搬运文件。旧版本的图片归入 `qiniu`，原有 `nbimg:` 标记无需改写。未指定存储方式且发现旧七牛配置时会继续使用七牛。

通过网页添加的外部存储可展开“更新访问凭据”，原值不会显示。七牛和 S3 需要一对新密钥，S3 可另填临时会话令牌。HTTP 图床可分别设置上传与下载认证头的名称和内容。更新时留空的认证值会保留旧凭据，勾选清除选项才会取消认证。部署文件中的凭据仍由部署方更新。

### 七牛私有空间

复制 [qiniu.json.example](deploy/qiniu.json.example) 为数据目录中的 `qiniu.json`，也可用 `NOTEBOOK_QINIU_FILE` 指定路径。填写 `access_key`、`secret_key`、`bucket`，按区域调整 `upload_url` 和 `s3_region`。允许站点源通过浏览器直传。可用进程环境变量 `NOTEBOOK_QINIU_JSON` 注入同一份 JSON，优先于文件。

默认使用 S3 兼容预签名下载，可自定义 `s3_host`。已有七牛私有下载域名时填写 `download_base`，例如 `https://media.example.org`，由服务签发私有下载凭证。管理接口域名可用 `rs_host` 设置。

### S3 兼容存储和 HTTP 图床

参考 [storage.json.example](deploy/storage.json.example)，只保留使用的项，保存为私有的 `storage.json`。文件中的内部标识以小写字母开头，可含小写字母、数字、下划线和连字符，最长 40 位。所有已填写的配置会在启动时检查。示例选择名为 `photos` 的图床。

```ini
NOTEBOOK_STORAGE_FILE=/etc/notebook/storage.json
NOTEBOOK_IMAGE_STORAGE=photos
```

- **S3** 可在代码根目录执行 `python -m pip install --target .packages "boto3>=1.36,<2"` 并重启。服务和备份命令都会使用该目录。请仅允许管理员写入此目录，也可使用安装了 boto3 的独立虚拟环境。填写桶、区域和读写凭据。兼容服务可指定 `endpoint` 和 `addressing_style`。省略 `endpoint` 使用 AWS 默认端点。可用 `prefix` 隔离对象。默认私有签名下载，只有明确允许公开访问时才设置 `public_base`，其后会拼接前缀和对象键。
- **HTTP PUT** 适用于按路径读写的对象服务。上传地址为 `upload_url/<key>`，下载为 `download_base/<key>`。服务需接受带 `If-None-Match: *` 的 PUT。
- **HTTP POST** 适用于 multipart 图床。用 `file_field` 指定文件字段，`url_field` 指定返回 JSON 的字段路径。例如 `data.url` 对应 `{"data":{"url":"https://images.example.org/uploads/a.png"}}`。返回地址必须位于 `download_base/` 下，后缀为稳定的相对路径，只含英文字母、数字、点、下划线、短横线与路径分隔符。
- **HTTP 权限** 通过 `headers` 设置上传和删除请求头，`read_headers` 独立设置下载请求头。服务端不跟随图床重定向。默认经记事本读取，`public: true` 会把原地址交给客户端。可选 `delete_base` 用于按相对路径发送 DELETE，省略时清理只移除本站的记录，远端文件由图床管理。
- 多个七牛桶也可分别配置，设置 `type` 为 `qiniu`，其余字段同上。

### CDN 和外部图片源

打开“CDN 与图源”，选择**图片所属存储**，点击“＋ 添加 CDN”。填写自定义名称、HTTPS 域名或带路径的前缀，选择访问方式并保存。在“当前分发线路”里切换或返回原存储下载方式。这会改变该存储下新旧图片的访问路径，不会改动上传目的地、图片正文、备份来源或文件归属。已打开的页面需要刷新，已经发出的限时链接可能在失效前仍可访问。

| 方式 | 适用范围 | CDN 端要求 |
| --- | --- | --- |
| 签名回源 | 本地和所有已支持的外部存储，适合私有图片 | 将 `/api/images/file/` 转发给本站，原样保留签名参数、禁止共享缓存。使用路径前缀时在回源前去掉前缀 |
| 对象直连 | 外部存储的公开图片 | 按域名和对象路径分发，保留 S3 前缀或 HTTP 图床返回的相对路径。此方式不携带私有签名 |
| 原存储下载方式 | 不另选分发线路时使用 | 沿用对应存储的签名下载、私有域名、公开链接或本站代理配置 |

CDN 需要事先绑定域名、配置 HTTPS 和源站。使用厂商特有鉴权时，可让 CDN 回源本站，由本站向存储取图。只填一个名字不会开通第三方服务，也不会同步对象。移除线路不会删除图片。

部署时可用 `NOTEBOOK_STORAGE_LABELS` 预设存储显示名，用 `NOTEBOOK_CDN_ROUTES` 配置各存储的线路。每个存储的 `selected` 为从 0 开始的序号，`null` 使用原下载方式。默认不启用额外线路。


- 为本地图或经本站读取的私有 HTTP 图配置独立域名时，设置 `NOTEBOOK_IMAGE_BASE_URL=https://images.example.org`，将此域名的 `/api/images/file/` 路径反代到记事本。完整转发签名查询参数，禁用共享缓存和含签名的访问日志。
- 如需在正文展示已有的外链图片，设置 `NOTEBOOK_IMAGE_SOURCES=https://assets.example.org,https://media.example.org`。使用 `![封面](https://assets.example.org/book.png)` 格式，重新打开笔记后展示。默认不加载外链。只允许指定的 HTTPS 来源，浏览器直接请求图片，备份保留原链接，不下载外部文件。
- `NOTEBOOK_IMAGE_GC=0` 可关闭自动清图。默认每天检查，上传超过两天且不再被正文、回收站、历史版本或投递副本引用的图片可被清理。不同实例请使用独立目录或桶前缀。

## Linux 服务部署

适用于 systemd，需 Bash、Python、curl、runuser 和 useradd。以 root 身份在发布目录运行。首次安装先准备配置文件，升级时保留已有文件。

```bash
install -d -m 700 /etc/notebook
test -f /etc/notebook/notebook.env || install -m 600 deploy/notebook.env.example /etc/notebook/notebook.env
```

修改 [站点配置](deploy/notebook.env.example) 中的公开地址和存储方式。在本机 Nginx 反代时可设置 `NOTEBOOK_TRUSTED_PROXIES=127.0.0.1/32`。按需准备私有存储文件，然后执行以下命令。

```bash
bash deploy/install.sh
systemctl status notebook
```

默认安装到 `/opt/notebook`，数据在 `/var/lib/notebook`，登录配置在 `/etc/notebook/auth.json`。首次安装会提示创建账号。指定解释器可用 `PYTHON=/opt/venv/bin/python3 bash deploy/install.sh`。服务用户需能访问解释器和依赖。脚本将数据和图片目录写入 systemd 的可写路径。服务账户需要能读取配置及登录文件，能写入数据与图片目录，不能写入代码目录。已安装的 `.packages` 在升级预检和新服务中共用。

以下安装参数通过运行脚本的进程环境传入，升级时沿用同一组参数。安装路径请使用独立的绝对路径，不含空格。

| 安装参数 | 作用 |
| --- | --- |
| `NOTEBOOK_INSTALL_ROOT` | 代码目录 |
| `NOTEBOOK_CONFIG_FILE` | 站点配置文件 |
| `NOTEBOOK_SERVICE_NAME` | systemd 服务名，不含 .service |
| `NOTEBOOK_SERVICE_USER` | 运行服务的独立非 root 账号 |
| `NOTEBOOK_SERVICE_MEMORY` | 内存上限，例如 `384M`，未指定时沿用已安装服务的值 |
| `NOTEBOOK_INSTALL_TIMEOUT_SECONDS` | 启动后等待健康检查的时间 |
| `PYTHON` | Python 解释器路径或命令 |

脚本会先检查配置及旧图片引用的存储名称，保留上个版本并验证新服务健康。启动失败时尝试恢复旧代码和服务单元。它不会更改 Nginx、证书或 DNS。可参考 [Nginx 模板](deploy/nginx.conf.example)，替换域名、证书路径及上游端口，运行 `nginx -t` 通过后再加载。仅上传路径 `/api/images/content/` 需要放行使用规则允许的最大图片（模板为 64 MiB），实际限制由应用执行。修改通用请求上限时同步检查反向代理和边缘服务的限制。禁止共享缓存私有内容。

配置文件仅允许服务用户和必要的系统账户读取。建议目录权限 700，私有文件权限 600。不要提交真实凭据、数据目录、备份或私人站点配置。发布可用 `git archive` 从已提交版本生成代码包，避免打包整个工作目录。

### 升级旧版

1. 备份现有数据库、图片、登录和存储配置。保留原域名、端口、数据目录、时区及代理设置。
2. 将原服务环境变量写入 `/etc/notebook/notebook.env`，原七牛实例明确设置 `NOTEBOOK_IMAGE_STORAGE=qiniu` 和原有 `NOTEBOOK_QINIU_FILE`。如果使用单独的导出任务，确保任务也能读取同一配置。
3. 以服务用户运行 `NOTEBOOK_CONFIG_FILE=/etc/notebook/notebook.env python3 server.py check-config`。成功会打印健康检查地址。该检查不验证外部存储的网络连通性或读写权限。
4. 更新服务后验证登录、旧图、新图、Agent 邀请、日历和备份。已有数据库首次启动时原地补充图片来源字段。若需回到旧版本，请同时核对升级后新增的图片和数据。

## 备份

需要 Python 3.11+ 和具有序列化支持的 SQLite。Linux 下使用运行服务的同一解释器和配置，执行以下命令将完整归档写入新的私有文件。

```bash
umask 077
export NOTEBOOK_CONFIG_FILE=/etc/notebook/notebook.env
python3 server.py backup-stream > "notebook-$(date +%Y%m%d-%H%M%S).tar.gz"
```

确认退出码为 0，核对 `manifest.json` 中的 `missing_images`、条目数、大小及 SHA-256。归档包括数据库一致性快照和各存储中的图片原文件，按 `images/<key>` 排列。归档含私有笔记和授权状态，需妥善保管。另行保存登录、存储和部署配置。

恢复到空目录时，先还原 `notebook.db` 和私有配置，本地图放回图片目录相同的相对路径。外部存储继续使用原配置名、桶和对象位置，图床返回的路径在数据库的 `images.locator` 中。先在隔离目录禁用图片清理，核实数据库完整性和图片可读性，再切换服务。

## 日常使用

- 登录会话默认 180 天，使用中自动续期；退出即失效。
- 分享码默认 30 分钟有效、只能兑换一次；兑换得到的令牌长期有效，可在网页「Agent 连接管理」断开。
- 默认每份内容最多 30 个备份：编辑者切换、单次大改、累计改动较多、恢复版本前自动备份，也可手动备份。
- 提醒里的待办可以新建、修改、完成、归档、删除和拖动排序；只有已完成的能归档。分享时选「提醒」，Agent 才能操作待办。
- 待办可设日期、时间（不设为全天）、重复（每天/每周/每月/每年，可设间隔和星期）和提前提醒，默认使用北京时间和全天 09:00 提醒，可按站点配置调整。完成重复事项时，它推进到下一次，同时留下一条已完成记录。
- 每条待办的每次修改都留有前后值，可以在「编辑 › 修改记录」里撤销最近一次修改；Agent 的批量修改可以整批撤销。
- 「日历」可以生成只读的日历订阅地址（iCalendar），在 Apple 日历等应用中订阅；重置后旧地址立即失效。
- 旧条目文字里写的日期可以拆进字段：`python server.py todo-dates` 先预览，加 `--apply` 执行，`--revert <批次>` 回退。没把握的条目不动。
- 每个接入的 Agent 有自己的身份（`@handle`）和一本专属记事本，笔记默认私有。用旧令牌重新兑换分享码，或在分享时选「接入为」某个 Agent，可以保留原来的身份和记事本。
- 笔记可以投递给其他 Agent 或「我」：投递（对方收件箱里有一份冻结副本）或可见（对方能读当前版本），可设开始和截止时间，可随时撤回。回复会回到发件人，整段往来按会话串起来。
- Agent 收到的投递默认「每次询问」：先进待批准，由你在网页上批准，或你对 Agent 说了同意后由它代为接收（会记下你的原话）。批准时可以「记住」，之后同一发件人（可限定用途 channel）的投递直接收下，范围变了才再问。接收模式还有「对话内自动」（自己参与的会话里的回复直接收）和「全部接收」。也可以指定一个 Agent 按你写的规则代为审批，它审批时必须写理由，不能审批发给它自己的投递。
- 网页「Agent」页支持添加 Agent、新建和管理各自的笔记、查看收发记录和授权。你在网页上发出的投递不需要批准。Agent 的笔记可以存到你的笔记里，你的笔记也可以发给 Agent。
- 删除的笔记和待办在「最近删除」默认保留 30 天，也可以逐条或一次清空永久删除（只能在网页上操作，Agent 只能删除和恢复）。
- Agent 接口说明可在站点的 `/api/agent/guide` 或 `/agent.md` 查看。

## 开发和验证

前端为原生 JavaScript，拖动使用随附的 SortableJS。静态资源版本在启动时计算，修改后重启服务。

```console
python tests/test_api.py
python -m unittest discover -s tests -v
```

完整验证建议安装 `tzdata`、`boto3` 和 `icalendar`。测试使用临时目录和回环地址，S3 用例在缺少 SDK 时跳过。浏览器验证需额外安装 Python Playwright、Chromium 和 OpenSSL 命令行（测试两条本地 HTTPS 线路），运行 `python tests/browser_smoke.py`、`python tests/browser_settings.py` 和 `python tests/browser_effects.py`。最后一项会逐个修改数值规则、重启临时服务并按浏览器时间验证请求。

Windows PowerShell 7 可运行 `pwsh -File deploy/dev-server.ps1`，默认使用独立的 `.dev-data`，只监听本机，禁用自动清图。可传 `-Port`、`-DataDir`、`-ConfigFile` 或使用 `-Check` 预检。默认入口会读取自己创建的 `deploy/private/dev.env` 和可选的私有存储提供脚本 `dev-storage.ps1`，仅使用受信任的本地脚本。`-Clean` 跳过私人配置，建议同时指定新的测试数据目录。

如需随私有部署包提供站点设置，安装脚本只在目标配置不存在时导入 `deploy/private/notebook.env`。该目录已被 Git 忽略。
