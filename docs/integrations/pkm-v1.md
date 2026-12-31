# NetNewsWire 归档与 PKM 单篇收录契约 v1

2026-12-29 · 阅读器默认通过 PKM 通用原文收录 CLI v1 请求收录。原有单篇 GET 和可选 Socket 接口继续保留。

阅读器在用户点击后提交单篇文章，由 PKM 负责网页抓取、图片本地化和持久化。收录不启动翻译或模型任务。选中的文字只影响「复制收藏」。用户操作见[手册](../manuals/nnw_archive.md#收录到-pkm)。

## 1. PKM 主动取一篇文章

本机默认服务为 `http://127.0.0.1:8765`。PKM 原生端或本地服务可直接 GET。无需连接接收器即可读取。不要让跨站网页直接访问，不使用代理，不跟随重定向。

| 方法与路径 | 结果 |
| --- | --- |
| `GET /api/integrations/pkm/v1` | `article`、`capture`、`transport`、`max_capture_bytes` 和 `connected`。CLI 的 `connected` 仅表示本机配置和可执行入口可用，Vault 可写性和协议支持在实际收录时校验 |
| `GET /api/integrations/pkm/v1/article?article_id=…` | `nnw.article.v1` 单篇 JSON。只接受一个非空 ID，按 UTF-8 查询参数编码。无效参数返回 400，找不到文章返回 404 |
| `POST /api/integrations/pkm/v1/capture` | 阅读器发起单篇收录。默认返回 HTTP 202，详见第 3 节 |
| `GET /api/integrations/pkm/v1/captures` | 查询本进程内最近的 CLI 任务，不触发写入 |
| `POST /api/integrations/pkm/v1/capture/archive` | 用户确认收录完整性不明的归档内容，仅接受此前获准核对的同一版本 |

从归档链接 `http://127.0.0.1:8765/#article=…` 的片段读取 `article` 参数。解析一次后通过查询参数库构造请求。不要把整条链接当成任意网络地址来获取。ID 也可从已有 `GET /api/search` 的 `items[].articleID` 取得。以下命令只读查询，不触发入库。

```bash
base=http://127.0.0.1:8765
curl --noproxy '*' -fsS "$base/api/integrations/pkm/v1"
id=$(curl --noproxy '*' -fsS "$base/api/search?page_size=10" | jq -er '.items[0].articleID')
curl --noproxy '*' -fsSG "$base/api/integrations/pkm/v1/article" \
  --data-urlencode "article_id=$id" | jq '{contract,source:.content.source,bytes:(.content.markdown|utf8bytelength)}'
```

## 2. 文章字段

| 字段 | 语义 |
| --- | --- |
| `contract` | 固定 `nnw.article.v1`。同一主版本只增补字段。忽略不认识的可选字段，拒绝未知主版本 |
| `article_id`、`source_key` | 归档中的不透明 ID，最长 4,096 字符。来源键为 `nnw_archive:` 加 ID，在同一归档内稳定。接多个独立归档时由接收方另加归档身份 |
| `revision` | 来源版本标识，64 位小写十六进制。源内容、出处等变化时可变，未读、星标、同步时间和端口不参与。消费者按不透明字符串比较 |
| `title`、`feed_title`、`authors` | 单行标题、可空的订阅名和作者名数组。没有标题时使用「无标题文章」。不导出作者邮箱和订阅凭据 |
| `published_at`、`arrived_at`、`retained` | UTC ISO 时间或 `null`。`retained=true` 表示 NetNewsWire 已移除但归档保留 |
| `original_url` | 原文 HTTP(S) 链接或 `null`，优先 `url` 再用 `externalURL`。过滤用户信息和已知敏感查询参数。只是来源信息，不代表已通过 PKM 的公开 URL、重定向、网络或权限校验 |
| `archive_url` | 当前本机归档回链。保存回链便于重读，不把它作为公开网页抓取或翻译 |
| `content.source` | 依次取 `contentHTML`、`contentText`、`markdown`、`summary`、`none` 中首个可用来源。`summary` 只有摘要，`none` 正文为空。其他值也只代表 RSS 实际保留的范围 |
| `content.markdown` | UTF-8 正文，不含 nnw 生成的 frontmatter 和外层标题。HTML 转换保留段落、表格、代码和链接，HTML 中的图片转普通链接。已有 Markdown 保留原始语法，换行统一为 LF。所有内容按不可信输入处理 |
| `content.sha256` | 对解码后的 `content.markdown` 原样编码为 UTF-8 求 SHA-256，64 位小写十六进制。不要对 JSON 或包含标题、元数据的最终文件求值来核对它 |
| `attachments` | 数组，每项含 `url` 及可空 `title`。仅提供链接，不下载附件或媒体 |

## 3. 默认使用 PKM 原文收录 CLI

以 PKM 的 `docs/integrations/article-cli-v1.md` 和同目录的 `article-capture-v1.schema.json`、`article-receipt-v1.schema.json` 为准。这里的 `nnw.article.v1` 仍供本机按 ID 读取归档。通用 CLI 只接收下面两种原文请求。两套协议的回执不可互换。

**默认不在 URL 失败时更换来源。** PKM 的 0.1.1 与 0.1.2rc1 使用相同的 v1 字段和错误码。0.1.1 会把部分转换器依赖、权限和校验故障也归为 `capture_failed`，候选版才将这类故障分开。回执本身无法证明命令具有新语义。即使路径中写有版本号，阅读器也不会推断能力、解析中文错误或检查 stderr。

### 调用与配置

[ArticleCLI](../../src/nnw_archive/pkm_cli.py) 从 Web 服务进程的本机环境读取配置，启动时确定参数。无需启动 PKM 桌面版，无需开启接收器。仅浏览、搜索、复制和导出时不会执行外部命令。

| 变量 | 默认值与约束 |
| --- | --- |
| `NNW_PKM_TRANSPORT` | `cli`。显式设为 `socket` 才使用第 4 节的旧通道。未知值禁用一键收录，两个通道互不重试 |
| `NNW_PKM_CLI` | `~/.local/bin/pkm`。展开用户目录后须为可执行文件的绝对路径，不通过 PATH 查找 |
| `NNW_PKM_ALLOW_FALLBACK` | 默认关闭。必须显式设置 `NNW_PKM_CLI` 指向已核实错误分类的命令，并且此值严格等于 `1` 才允许评估 URL 失败后的归档。未设置、`0` 和其他值都关闭。更换、升级或回退该命令时应先关闭并重新验证 |
| `NNW_PKM_VAULT` | 未设时沿用 `PKM_VAULT`，都未设时使用 `/opt/pkm/vault`。现有 Vault 的绝对路径，交由 PKM 校验 |
| `NNW_PKM_STATE_DIR` | 未设时沿用 `PKM_STATE_DIR`，都未设时由 PKM 使用默认状态目录。macOS 默认为 `~/Library/Application Support/PKM`。须与该实例的隐私设置一致 |
| `NNW_PKM_TIMEOUT` | 180 秒。允许 1–240 整秒，用于单次 CLI 的等锁和抓取预算。外层多留 20 秒，随后先发 SIGTERM，最多再等 5 秒才强制终止 |

参数数组固定为 `[executable, "articles", "add", "--stdin", "--vault", vault, "--timeout", seconds]`。状态目录有配置时追加 `["--state-dir", state_dir]`。不拼接 shell，不传 `--refresh`。外部内容仅通过 UTF-8 JSON 标准输入传递。阅读器不读取或创建 Vault 文件，不扫描 PKM 端口。不要用空白状态目录绕开正式实例的隐私设置。

```json
{"contract":"pkm.article.capture.v1","request_id":"0123456789abcdef0123456789abcdef","type":"url","url":"https://example.org/posts/42"}
```

1. 后端优先用归档中的 `url`，其次 `externalURL`。排除已知订阅地址、回环、本机和常见快照地址、带凭据或敏感查询参数的地址。归档回链、订阅地址和附件都不作为抓取来源。即使 RSS 只有摘要，也先请求原站。PKM 负责网络安全、抓取正文及配图、转换网页、缓存、去重和版本管理。收到可信的成功或重复回执即结束。
2. 只有两个地址字段都为 `null` 或空串时，才直接判断归档，无需开启兜底。若有地址但没有合格候选，返回 `invalid_url`。PKM 拒绝的链接也不能走无地址分支。
3. 对于已经发出的 `type=url`，须先验证整条回执，且本机已启用兜底、退出码为整数 `1`、`status=error`、`code=capture_failed`、`retryable=true`、`request_id` 与本次完全一致，才重新读归档并核对修订。未启用时，收到上述错误即以 `failed/fallback_disabled` 停止，提示检查 CLI 和知识库，不显示归档确认按钮。`retryable` 单独只表示可重试。没有自动重放，也不会从 Markdown 或 Socket 切换来源。
4. [正文判断](../../src/nnw_archive/pkm_quality.py) 使用诊断副本检查 Markdown、原始 HTML 和转换时删除的表单、按钮等。只为匹配合并标签拆词、全半角及部分简繁体形式。明确的试读、节选、截断、剩余阅读比例、付费限制和 RSS 缩短声明优先于篇幅。忽略引用、代码和链接目标，避免仅凭「订阅」「paywall」或普通百分比认定不完整。不会改写保存的正文。

| 归档判断 | 操作 |
| --- | --- |
| `full` | 只有这一类可自动提交。至少 3 段各含 40 个文字或数字的不同正文，合计至少 550 个，至少 3 行有完整句末，至少 5 处句末且结尾完整。排除与摘要基本重合的内容。篇幅只提供启发式证据 |
| `summary`、`partial`、`empty` | 摘要、明确片段或受限内容、无有效正文或仅有链接均停止。没有「仍收录归档内容」入口，直接调用确认接口返回 409。复制收藏和导出笔记仍可用 |
| `uncertain` | 短文等完整性不明的内容进入 `review`。用户明确点击「仍收录归档内容」后重新校验同一修订并重做判断。只有仍为 `uncertain` 才提交，标题追加「（归档内容，完整性未确认）」 |

转换和评估期间也可能发生同步。每次提交 Markdown 前再读一次归档核对修订，变化即停止。每次调用使用独立请求号，有原始 URL 时保留原址。Markdown 最多 4 MiB，超限不截断。归档图片只保留已有链接，阅读器不另行联网补图。

```json
{"contract":"pkm.article.capture.v1","request_id":"1123456789abcdef0123456789abcdef","type":"markdown","title":"文章标题","url":"https://example.org/posts/42","markdown":"这里是归档提供的正文。"}
```

示例只展示字段。没有原始 URL 时省略 `url`。通用 v1 不支持附加归档回链、作者或订阅专属字段，阅读器不会擅自改写正文以插入元数据。PKM 中的「翻译」可以选中保存的版本，是否发起由用户另行决定。

### 阅读器接口和状态

- 两个 POST 均须使用 `application/json`、匹配的 `Origin` 和 `X-NNW-Capture: 1`，严格接受 `{"article_id":"…","revision":"…"}`。只接收回环客户端和本机 Host，核对端口和请求来源，禁止跨域。没有 URL、目录、正文、额外参数或目标命令入口。
- `GET /api/integrations/pkm/v1` 的 CLI 响应中，`allow_fallback` 仅描述阅读器的本机配置和命令可用性，不是 PKM 能力协商结果。此字段不会发往 PKM，浏览器不能设置它。
- `POST /capture` 在只读归档复核 `GET /api/articles/<id>` 返回的 `pkm_revision` 后返回 HTTP 202 和任务。`POST /capture/archive` 只用于同版本上一次 `review` 后的明确确认。若未获准则 409，服务重启后须重新判断。入队、开始执行和 URL 失败后的兜底均校验版本。文章发生变化后应重新打开。
- [CaptureJobs](../../src/nnw_archive/pkm_jobs.py) 在单进程内串行处理，最多 8 篇在途。相同版本的并发请求合并，队满立即返回 409。`GET /captures` 返回 `jobs`，最多保留 32 个归档版本各自最新一次的结果。只在内存保存任务元数据，不存正文、外部命令输出或绝对路径。
- 每个任务有 `job_id`、`article_id`、`revision`、`title`、`mode` 和 `status`。`mode` 为 `url`、`fallback`、`archive` 或 `manual`。`queued`、`fetching`、`archiving` 表示进行中。`review` 表示等待确认。`failed`、`unconfirmed` 和 `saved` 分别表示失败、结果未确认、PKM 已确认原文版本。入队不等于已保存。
- 只有退出码 0、单行 UTF-8 `pkm.article.receipt.v1`、本次 `request_id`、`status=saved`、合法 `id` 和 `version`、布尔 `duplicate` 与 `fetched`、匹配的来源、路径、摘要格式和图片计数全部通过检查才接受。浏览器可读 `id`、`version`、`duplicate`、`provider`、`fetched`、`images`、`missing_images`。`duplicate=true` 表示已有该原文。文件实际校验由 PKM 完成。
- 退出码 2 仅接受 `invalid_request`、`unsupported_contract`、`invalid_url`。退出码 1 的 `privacy_blocked`、`vault_unavailable`、`storage_error`、`conflict`、`internal_error` 直接失败。缺命令、无启动权限或配置错误在启动前提示。`timeout`、`interrupted`、非预期退出、重复键、字段或类型不符、未知错误、错号和回执丢失均显示未确认。以上情形都不会改用 Markdown 或 Socket。请先在 PKM 核对原文，必要时主动重试。
- 页面短请求超时 8 秒，轮询只发 GET。刷新和切换文章不中断已入队的任务。标签页通过 `sessionStorage` 保存待确认任务的版本、短标题和请求标识等最少信息，不保存正文或原文链接。待确认请求只认同一 `job_id`。丢失提交响应时，即使历史里有同一修订的成功记录，也不能替代本次确认。服务重启不重放任务，查不到进行中的任务时提示未确认。此前启动的 CLI 可能已写入或仍在完成。

## 4. 可选兼容通道 Unix Socket

仅适用于显式设置 `NNW_PKM_TRANSPORT=socket` 的 Web 进程。阅读器请求为 `nnw.capture.v1`，包含 `intent: "collect"`、每次传输重新生成的 `request_id`（32 位小写十六进制）及第 2 节的完整 `article`。原有 [JSON Schema](nnw-pkm-v1.schema.json) 与 [JSON 示例](nnw-pkm-v1.example.json) 仅描述这套协议和文章投影。以下同步 HTTP 状态与超时仅适用于旧通道。

1. PKM 自主决定何时启用。由接收方在**归档数据库所在目录**下创建当前用户独占的 `pkm/` 目录（权限 `0700`），监听 `capture-v1.sock`。默认完整路径为 `~/.local/state/netnewswire-archive/pkm/capture-v1.sock`。使用 `XDG_STATE_HOME`、`--data-dir` 或 `--archive-db` 时以实际归档文件的父目录为准。双方在同一用户下运行。目录和 socket 不接受符号链接。接收方管理自己的监听生命周期，退出时只清理自己创建的入口。
2. 阅读页加载和窗口重新获取焦点时检查能力。接收端已注册时，主按钮直接收录整篇，右侧箭头保留手动方式。未连接时按钮打开手动窗口。检查只看本地入口，不扫描端口，不启动 PKM。
3. 主按钮的同源 POST 使用 `application/json`、匹配的 `Origin`、`X-NNW-Capture: 1`。请求只允许 `article_id` 和 `revision` 两个字段，后者来自 `GET /api/articles/<id>` 的 `pkm_revision`。服务端从只读归档重新读取并核对版本，不接收目标 URL、路径、正文或命令。仅接受回环客户端与本机 Host，不开放跨域写入。
4. 每次收录连接一次 `AF_UNIX/SOCK_STREAM`。发送一行 UTF-8 JSON（含末尾 LF 最多 4 MiB）后半关闭写端。接收方按 LF 分帧，读完整行再解析。连接时限 1 秒，发送及等待回执共 10 秒。接收方返回一行 UTF-8 JSON（含 LF 最多 4,096 字节），再关闭连接。超过大小限制拒绝，不静默截断。
5. PKM 应先在本地完成持久化或查到已有记录，再回传同一 `request_id`。长时间的抓取或翻译不能作为成功回执的前提。当前协议不把排队、打开 App 或收到请求视为入库成功。

### 回执与重复点击

以下为三个独立示例，每次只返回其中一行。

```jsonl
{"contract":"nnw.receipt.v1","request_id":"0123456789abcdef0123456789abcdef","status":"created","kind":"note","item_id":"01JEXAMPLE0000000000000000"}
{"contract":"nnw.receipt.v1","request_id":"0123456789abcdef0123456789abcdef","status":"duplicate","kind":"bookmark","item_id":"01JEXAMPLE0000000000000001"}
{"contract":"nnw.receipt.v1","request_id":"0123456789abcdef0123456789abcdef","status":"rejected","code":"vault_unavailable"}
```

- `created` 与 `duplicate` 需返回 `kind`（`bookmark`、`note` 或 `article`）及稳定 `item_id`。ID 只含英文字母、数字、下划线、点、冒号和连字符，长度 1–160。不要回传文件路径、凭据或原文。
- `request_id` 仅关联一次请求和应答。接收端按目标库和 `source_key` 去重，使用 `revision` 比较来源版本。相同原文 URL 还可沿用 PKM 的链接去重。已有用户修改或新版本冲突时保留旧内容，返回 `conflict` 或按 PKM 决策保存独立版本。切换库时重新确认目标，不能把请求转到另一个库。
- `rejected.code` 可为 `vault_unavailable`、`conflict`、`too_large`、`unsupported`、`declined`、`busy`。阅读页显示对应提示。丢失回执、格式错误、超时或请求号不符都视为 `unconfirmed`，不会自动重试。

| HTTP 状态 | 阅读器内部含义 |
| --- | --- |
| 200 | 经核对的 `created` 或 `duplicate` |
| 400 / 403 / 404 / 415 | 请求格式不符 / 非法来源 / 文章不存在 / 需要 JSON |
| 409 | `article_changed`、`busy` 或 PKM 明确拒绝 |
| 413 | 请求或交付内容过大 |
| 502 / 503 | `unconfirmed` 结果不确定 / `not_connected` 未连接 |

## 5. 联调

[CLI 浏览器联调](../../tests/nnw_cli_browser_check.py) 默认使用模拟回执，覆盖旧语义和两条误收。`--verified-fallback --cli /绝对路径/pkm` 才让指定命令在独立 HOME、状态目录和 Vault 中验证 `.invalid`、Markdown 与版本数。`--schema-dir` 可用 PKM 两份 Schema 核对实际命令输入和回执。`--public-article` 增加 W3C 公开示例和配图验证，可用 `--pkm-root` 指定临时引擎。`--require-app-closed` 检查桌面主进程是否已退出，不会主动关闭应用。详见[隔离验收](../reviews/pkm-archive-quality-2026-12-29.md)。

[浏览器联调代码](../../tests/nnw_capture_browser.py) 使用临时接收器和临时 PKM Vault，覆盖直接收录、重复、长文、异常回执和 URL / Markdown 的离线预检。测试用的短文收藏、长文笔记分流只用于验证两条已有存储路径。生产中的存储决策和持久化去重由 PKM 负责。命令和隔离要求见[验证说明](../manuals/nnw_archive.md#验证)。
