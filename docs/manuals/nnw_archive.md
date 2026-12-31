# nnw_archive

独立项目：`/opt/foundry/projects/pysugar/nnw_archive`。源码、测试和文档在本项目维护；
本机 `/opt/local/bin/nnw_archive` 保留为转发入口。安装和开发入口见[README](../../README.md)。

NetNewsWire On My Mac 长期历史归档工具。它只读 NetNewsWire 原生 SQLite 数据库，
通过 SQLite backup API 取得一致快照，再合并到独立历史库：

```text
~/.local/state/netnewswire-archive/archive.sqlite3
```

默认源库查找顺序：

1. `~/Library/Containers/com.ranchero.NetNewsWire-Evergreen/Data/Library/Application Support/NetNewsWire/Accounts/OnMyMac/DB.sqlite3`
2. 当前工作目录的 `netnewswire.sqlite3`

可用 `--source /path/to/DB.sqlite3` 覆盖。

## 常用命令

```bash
nnw_archive sync
nnw_archive stats
nnw_archive web --port 8765
```

查看完整 JSON 同步结果：

```bash
nnw_archive sync --json
```

导入旧备份：

```bash
nnw_archive sync --source /path/to/old/DB.sqlite3
```

如果 NetNewsWire schema hash 变化，默认会中止同步；人工确认后可显式允许：

```bash
nnw_archive sync --allow-schema-change
```

同步中止时，错误信息会列出旧/新 schema hash、变化级别，并在已有历史 payload
时输出 unified diff。变化级别分为：

- `core table definitions changed`：`articles`、`statuses`，以及源库中仍存在的旧版
  `authors` / `authorsLookup` 的 `CREATE TABLE` 定义变化，需要重点确认字段语义。
- `auxiliary schema objects changed`：核心表定义未变，只是相关 index、trigger 或 view
  变化，通常风险较低。
- `previous schema payload unavailable`：旧归档库还没有保存 schema payload，无法自动
  diff；确认后运行一次 `--allow-schema-change`，后续变化会有 diff。

## Web UI

```bash
nnw_archive web --host 127.0.0.1 --port 8765
```

Web UI 基于 Flask。以下查询只读归档。

- `GET /api/search?page=1&page_size=50&q=...`
- `GET /api/articles/<articleID>`
- `GET /api/feeds`
- `GET /api/stats`
- `GET /api/integrations/pkm/v1`
- `GET /api/integrations/pkm/v1/article?article_id=…`

### 浏览与搜索

打开 [本机阅读归档](http://127.0.0.1:8765/)。桌面左侧是文章列表，右侧是独立滚动的阅读区。
有星标时，首页会列出按文章日期排序的最近四篇星标。点击其中一篇会切换到星标列表并打开文章。
在这里阅读或导出不会改变 NetNewsWire 的未读和星标状态。

- 输入关键词后按回车。中文可搜连续文字中的词，多个词用空格隔开，须全部命中。列表优先显示命中处附近的文字。展开筛选可勾选「只搜索标题」。
- 「未读」「星标」「历史保留」可以组合。「历史保留」指已经从 NetNewsWire 原始库移除、仍在归档中的文章。「全部」只取消这三种状态，「清除筛选」会一并清空搜索和其他条件。
- 展开筛选可选择文件夹、订阅源和日期范围。文章日期按 UTC 显示，结束日期包含当天。收起面板后可以逐个移除筛选条件。
- 可切换最新或最早优先，点击排序旁的按钮隐藏或显示摘要。点击底部页码，输入目标页后回车。浏览器会记住每页篇数、摘要显示、主题和字号。
- 阅读区上方的箭头可跨页切换文章。窄窗口点击左上角返回列表，保留原来的滚动位置。细线显示本篇阅读进度。字号和主题调整不会重置进度。
- 点击「阅读原文」或文末的附件链接打开来源。图片加载失败时会尝试归档中已有的备用地址。图片、音视频和原文仍依赖来源网站。
- 工具栏链条按钮复制本地文章链接。分享链接只包含归档地址和文章 ID。刷新当前页面会保留筛选、页码和选中文章。打开旧链接时会按当前数据重新定位页码。
- 加载失败可以重试。遇到同步标记异常时，请查看本地同步日志。

| 按键 | 用途 |
| --- | --- |
| `/` | 聚焦搜索框 |
| `J` / `K` | 下一篇 / 上一篇，可以跨页 |
| `N` / `Shift+N` | 跳到正文中的下一处 / 上一处匹配，点击阅读工具栏的放大镜也可向后查找 |
| `Esc` | 关闭弹窗或返回列表 |
| `?` | 查看快捷键 |

### 收录到 PKM

**一键保存原文**

打开文章，点击「收录到 PKM」。窄屏按钮显示「PKM」。按钮旁的箭头保留手动收藏和导出方式。选区不影响一键收录的范围。

1. 阅读器优先提交原站 URL，PKM 匿名获取原文、转为 Markdown 并保存配图。默认复用已有网页，不强制刷新。无需打开桌面版、启用接收器、粘贴或选择目录。
2. 可继续浏览或提交另一篇。工具栏下方显示当前结果，顶部书签图标可查看最近收录记录并返回文章。最多 8 篇同时等待或执行。切换或刷新不会重发。
3. 看到「已收录到 PKM」或「PKM 已有这篇原文」后，在同一个 Vault 的「知识库 → 收藏」查看。已打开的页面可重新进入。缺图时会提示缺图数。需要翻译时在 PKM 里选择原文版本，再主动发起。收录本身不会调用模型。

**原站不可用时**

- 默认不在抓取失败后自动改用 RSS。旧版 CLI 也可能因为依赖、权限或文件校验出错而报告抓取失败。如果看到「无法区分原站与本机故障」，请检查 PKM CLI 和知识库。原网页收录与缓存命中仍可正常使用。
- 已验证并启用兜底时，只有 PKM 明确报告原站不可用或未取得可用全文，阅读器才重新核对归档版本。正文可信时自动保存 Markdown 并保留原始 URL。确实没有链接的文章可直接判断归档。地址被拒绝时停止，不会把它当作无链接文章。
- 归档只有摘要、节选、试读、付费提示或链接时，页面提示未收录。即使篇幅很长，也不会把明确片段当作全文。可从箭头菜单复制收藏或导出笔记。归档图片保留已有链接。
- 只有完整性难以判断的内容会显示「仍收录归档内容」。核对后愿意保留再点击，标题会注明完整性未确认。切换文章或刷新不会代替确认。
- 收录结果未确认时，请先在 PKM 搜索原文，核对后再决定是否重试。超时、隐私限制、存储错误、版本冲突等都不会触发自动兜底。阅读期间归档变更时请重新打开文章。
- 最近记录保存在 Web 进程内，重启后不会自动重试。标签页保留未确认请求的简要信息。已经写入的原文及历史版本由 PKM 管理。

**本机配置**

默认使用 PKM CLI 0.1.1 起的通用契约。启动 Web 前可设置 `NNW_PKM_CLI`（默认 `~/.local/bin/pkm`）、`NNW_PKM_VAULT`（沿用 `PKM_VAULT`，否则 `/opt/pkm/vault`）、`NNW_PKM_STATE_DIR`（沿用 `PKM_STATE_DIR`，否则使用桌面版默认状态目录）和 `NNW_PKM_TIMEOUT`（默认 180 秒，范围 1–240）。使用绝对路径，支持 `~` 展开。只配置同一个 PKM 实例使用的状态目录，不要通过更换目录绕开「仅本机」。

**仅对经过验证的命令启用兜底。** 0.1.1 和 0.1.2rc1 的回执格式相同。使用 0.1.1 或能力未知时保留默认值。确认指定命令已区分原站失败与本地故障后，在同一 Web 进程环境中显式设置 `NNW_PKM_CLI` 为该命令绝对路径，并设置 `NNW_PKM_ALLOW_FALLBACK=1`。仅改路径、仅升级版本或仅设置开关都不会启用。删除开关或设为 `0` 即可关闭。替换命令后需重新核实。

只有旧版接收器兼容场景才设置 `NNW_PKM_TRANSPORT=socket`。此时需由 PKM 启用接收器，断开后主按钮打开手动方式。两种通道互斥。详细字段和故障处理见[接入契约](../integrations/pkm-v1.md)。

**收藏原文或选段**

1. 只想保留一段时，先在正文中选中文字。没有选区时，默认附带归档正文。
2. 点「收录到 PKM」旁的箭头，核对摘录，点「复制收藏」。浏览器拒绝剪贴板权限时会展开并选中内容，可手动复制。
3. 在 PKM「今天」的记录框或快速记录框中粘贴，看到「收藏」后按回车。到「知识库 → 收藏」查看。相同链接沿用 PKM 的去重规则，已有收藏和批注不会被这次粘贴覆盖。

PKM 的收藏正文上限为 12,000 个字符。超限时窗口会说明，复制内容仅附开头 600 个字符和出处。
没有合适的 HTTP(S) 原文链接时，收藏会使用本地归档链接。

**保留整篇归档**

1. 点「收录到 PKM」旁的箭头，再点「保存 Markdown…」，选择 PKM 笔记 Vault 下的 `Notes/` 文件夹，可在其中新建 `NetNewsWire/` 子目录。
   请选择一个新文件名。检测到同名文件已有内容时，页面会提示另存。浏览器不支持文件选择器时点「下载 Markdown」，把下载的 `.md` 放入上述目录。
2. 在 PKM 重新打开「知识库 → 笔记」，搜索标题或 `NetNewsWire`。笔记包含标题、订阅源、可用的作者与日期、原文地址、本地归档回链、归档正文和附件链接。即使之前选中过一段，整篇笔记也会导出完整的归档正文。
3. 需要回看时点击笔记中的「打开本地归档」。本机需在保存链接时的地址和端口运行同一归档服务。

导出范围是 RSS 实际留存的内容。只有摘要的文章会保存摘要。没有正文时只保留可用信息。
外链图片和附件以链接保留，不下载原件。PKM 单篇笔记上限为 4 MiB，更大的文件会提示需拆分。
归档服务本身不读写 PKM 数据库或 Vault，也不会扫描应用端口。单篇收录由明确的用户点击发起。
请勿将私人订阅内容或带访问参数的链接发送给无权查看的人。

### 只读 API

`GET /api/search` 支持 `q`、`title_only`、`feed_id`、`folder`、`starred`、`unread`、`retained`、
`from`、`to`、`order=newest|oldest`、`page` 和 `page_size`。提供 `locate=<articleID>` 时，
优先返回该文章在当前结果集中的页，未找到时返回首页。响应包含 `page`、`page_size`、`total`、`pages` 和 `items`。

```bash
curl 'http://127.0.0.1:8765/api/search?q=agent&page=2&page_size=25'
```

Web 和 `stats` 使用 SQLite 只读连接。首次使用先运行 `nnw_archive sync`。
更换代码后，需要重新启动当前 Web 进程，再刷新页面。

## 每日同步

安装 LaunchAgent：

```bash
nnw_archive install-launchd
```

预览 plist：

```bash
nnw_archive install-launchd --dry-run
```

`--feed-settings-db`、`--opml`、`--feed-metadata` 会写入生成的同步命令，
`--hour` 范围为 0–23，`--minute` 为 0–59。更新代码不会自动修改已安装的 plist。

新 plist 使用当前 Python 解释器和 CLI 文件的绝对路径，不依赖 shell 的工作目录或旧仓库。
checkout 或解释器迁移后需重新生成。既有 `/opt/local/bin/nnw_archive` plist 可继续走本机
转发入口；此次独立迁移没有重装、加载或重启 LaunchAgent。

移除：

```bash
nnw_archive uninstall-launchd
```

## 数据语义

- 归档库保留原生镜像表：`articles`、`statuses`、`authors`、`authorsLookup`。
  新版 NetNewsWire 源库可能不再有 `authors` / `authorsLookup` 表；同步会从
  `articles.authors` JSON 字段标准化出作者和文章-作者关联。
- 同步会为旧归档添加 `articles.attachments` 和 `articles.thumbnailURL`，原样保存新版
  NetNewsWire 提供的附件元数据和缩略图地址。导入缺少这些列的旧备份时，保留已归档的值。
- 归档 sidecar 表统一使用 `archive_` 前缀。
- `archive_source_schemas` 按 hash 保存已接受过的 NetNewsWire 源库 schema payload，
  用于后续 schema 变化 diff。
- `created_at` 表示文章第一次进入归档库的 UTC 时间。
- `updated_at` 在文章内容或 read/starred/dateArrived 状态变化时更新。
- `last_seen_at` 每次源库仍存在该文章时更新。
- 源库删除文章时归档库不删除，只写 `source_deleted_at`。
- read/starred/dateArrived 使用最新 NetNewsWire 状态覆盖。
- 源库和归档不能是同一文件（包括符号链接、硬链接），避免误写 NetNewsWire 原库。
- 仍在源库中的文章会更新作者关联；源库已移除的文章保留作者信息。坏作者 JSON 不清空旧关联。

## 日志

默认日志：

```text
~/.local/state/netnewswire-archive/nnw_archive.log
```

所有命令支持 `-v/--verbose`，会同时把详细日志输出到 stderr。

常见排查：

- `NetNewsWire source database not found`：确认原生容器路径是否存在，或传
  `--source /path/to/DB.sqlite3` / 旧备份路径。
- `Source schema hash changed`：阅读错误里的变化级别和 schema diff。核心表定义变化
  要重点确认；仅 index/trigger/view 变化通常可接受。确认无误后用
  `--allow-schema-change` 记录新 schema。
- Feed 名称或 folder 缺失：同步不会因此失败，检查日志中 `FeedSettings.db`、OPML 或
  plist 的 warning。

## 验证

```bash
NNW_ARCHIVE_PYTHON=/opt/local/.venv/bin/python scripts/check.sh
UV_CACHE_DIR=/tmp/uv-cache uv run --no-project /opt/local/.venv/bin/python tests/nnw_archive_browser_check.py --output-dir /tmp/nnw-archive-browser-check
```

浏览器脚本使用临时样本和独立 headless Chrome，验证滚动、筛选、图片、错误恢复与移动端，
不会连接真实归档或用户的浏览器 profile。默认使用已安装的 Chrome（`--channel chrome`）。
验收截图和 `results.json` 保存在 `--output-dir`。

macOS 上通过 Codex 执行浏览器脚本时，须从首次启动起使用经批准的沙箱外命令，
不能在默认沙箱中尝试启动 Chrome/Chromium；headless 同样适用。普通检查脚本不启动浏览器。

旧 Socket 通道联调使用指定应用引擎、临时 Vault、独立的本机端口和测试接收器。一键路径不操作剪贴板和文件选择器。手动路径使用浏览器私有文件系统与隔离剪贴板。测试不连接运行中的 PKM，不提交翻译任务。

```bash
UV_CACHE_DIR="$TMPDIR/codex-uv-cache" uv run --no-project /opt/local/.venv/bin/python tests/nnw_archive_browser_check.py \
  --output-dir /tmp/nnw-pkm-check --pkm-root /Applications/PKM.app/Contents/Resources/engine
```

CLI 浏览器测试默认只使用模拟回执。测试会创建临时 HOME、状态目录、Vault、归档和动态端口。第二条命令要求 `VERIFIED_CLI` 已指向隔离验证过的命令绝对路径，在临时库实测 `.invalid` 域名和 Markdown，不启动桌面应用。可选 `--schema-dir` 指向 PKM 的 `docs/integrations`，需测试环境已有 `jsonschema`。

```bash
UV_CACHE_DIR="$TMPDIR/codex-uv-cache" uv run --no-project /opt/local/.venv/bin/python -B tests/nnw_cli_browser_check.py \
  --output-dir /tmp/nnw-cli-offline
UV_CACHE_DIR="$TMPDIR/codex-uv-cache" uv run --no-project /opt/local/.venv/bin/python -B tests/nnw_cli_browser_check.py \
  --verified-fallback --cli "$VERIFIED_CLI" --output-dir /tmp/nnw-cli-acceptance
```

加 `--public-article` 才会访问 W3C 公开文章及配图，收录后用独立引擎回读。可通过 `--pkm-root` 指定临时解包的引擎，省略时从 `--app` 指定的应用包读取引擎。`--require-app-closed` 检查桌面主程序是否已退出，不会自行关闭应用。测试无需登录或模型调用。

[归档完整性与版本兼容复现步骤](../reviews/pkm-archive-quality-2026-12-29.md) · [2026-12-28 旧策略验收记录](../reviews/pkm-cli-2026-12-28.md)

以下为旧 `/opt/local` 仓库 2026-04 的历史命令，不是新 checkout 的验收命令；
原数据库 symlink 未迁入项目。执行时写入的是指定临时目录：

```bash
bin/nnw_archive sync --source prototypes/localtools/rss/netnewswire.sqlite3 --data-dir /tmp/nnw-archive-stable-smoke-20260426 --json
```
