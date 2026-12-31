# 归档完整性与 PKM 通用 CLI v1 兼容验收

2026-12-29 · macOS arm64 · 工作树验证，未部署

**两例误收均已拦截。** 同一份测试归档在修复前写入两篇原文，修复后写入零篇。另在已有正常版本的临时库中重放，两篇两版、全部原文文件摘要和既有成功任务均保持不变。

[契约及配置](../integrations/pkm-v1.md) · [阅读器手册](../manuals/nnw_archive.md#收录到-pkm) · [分类表](../../tests/test_pkm_quality.py) · [任务与回执](../../tests/test_pkm_cli.py) · [浏览器场景](../../tests/nnw_quality_browser.py)

## 复现与判定

基线为 `8873e40` 上已有 36 项修改和未跟踪文件的本地工作树，包含此前的 CLI 适配。仅检出这个提交无法还原基线。开始前记录状态并复制当前源码作为临时对照。

使用 [浏览器脚本](../../tests/nnw_cli_browser_check.py) 的 `fixture`、[单测](../../tests/test_pkm_cli.py) 的 `FULL` 与相同的候选命令。给下列两行合成文章的 Markdown 末尾分别追加两个 LF 和对应声明，保留原有摘要。原站使用保留域名 `nnw-unavailable.invalid`。先直调 `quality`，再在本机临时端口逐篇点击「收录到 PKM」，比对 `/captures`、界面文案、调用类型及临时 Vault 中的 `source.md`。修复后显式开启候选命令的兜底，确保真实进入质量判断。

| 原始测试文章和追加声明 | 修复前 | 修复后 |
| --- | --- | --- |
| `fallback` · 本文共 3500 字，此处仅摘录部分内容。 | `full / saved`，URL 失败后再调 Markdown，界面显示「原站获取失败，已收录归档正文」 | `partial / failed`，仅 1 次 URL，0 次 Markdown，界面显示「原站获取失败，归档为节选或受限内容，未收录」 |
| `local` · This article has been shortened for RSS. | `full / saved`，无 URL，直接调用 Markdown，界面显示「无原文链接，已收录归档正文」 | `partial / failed`，0 次 CLI，界面显示「无原文链接，归档为节选或受限内容，未收录」 |

修复前两份 `source.md` 均实际含对应声明。修复后在空白库中两例合计 0 篇、0 版。另一次验收先用正常 `FULL` 收录两篇，再通过临时源库同步这两条修订。两例均没有手动确认入口，刷新仍提示未收录，直接请求 `/capture/archive` 返回 409。原有 2 篇 2 版的文件清单、哈希和两个旧任务逐项相同。

## 原因与修复

- 旧判断依赖部分关键词，未识别摘录说明和 RSS 缩写声明。两份正文都满足篇幅、段落和句末条件，PKM 收到明确的 Markdown 请求后按约保存。[完整性判断](../../src/nnw_archive/pkm_quality.py) 现在先检查明确限制，再评估篇幅。匹配副本处理断词、换行、全半角、部分简繁体和英文，也检查清洗前的表单、按钮、可访问性标签及付费墙。代码和引文不当作发布方声明，保留订阅业务讨论、普通百分比、非限制性页脚等全文对照。
- 旧 CLI 可能把本机故障也编码为 `capture_failed`。v1 没有能力字段。[命令适配器](../../src/nnw_archive/pkm_cli.py) 默认关闭失败换来源。必须显式指定已验证的 `NNW_PKM_CLI` 且 `NNW_PKM_ALLOW_FALLBACK=1`，再满足 URL 请求、正确关联的单条合法错误回执、退出码 1、`capture_failed` 和布尔 `retryable=true` 才允许继续。没有读 stderr、检查版本文案或改动 PKM Schema。
- [任务处理](../../src/nnw_archive/pkm_jobs.py) 在 URL 失败后核对修订，提交 Markdown 前再核对一次。只有 `full` 自动提交，只有 `uncertain` 可人工确认。缺少 URL 与地址被拒绝分开处理。[只读能力查询](../../src/nnw_archive/pkm_api.py) 反映本机开关。[页面](../../src/nnw_archive/static/capture-cli.js) 区分核对 CLI、确认归档、拒收片段和未确认结果。同一修订重试丢失响应时，历史成功不替代新任务。

## 验收数据

| 范围 | 结果 |
| --- | --- |
| 项目检查 | `scripts/check.sh` 通过 73 项单元测试、Shell 检查、Python 编译、JS 语法和入口检查。复用本机已有的锁定依赖副本再跑 73 项通过。改动的 Python 文件通过 Ruff，`git diff --check` 通过 |
| 分类、回执、任务及 Socket 单测 | 37 项通过。67 种声明分别放在长文首尾共 134 个对照，另测 HTML 控件、Markdown 内嵌标签、引用、代码、普通数字、真实摘要、纯链接、短文和正常长文 |
| 默认离线浏览器 | 8 组通过。模拟 CLI 仅返回 v1 回执，不写库。旧语义失败、错号、错退出码、缺命令、未知契约、重试丢响应、进程重建、人工确认和同步变更均有覆盖 |
| 真实候选命令，开关关闭 | 13 组通过。W3C 网页、无链接全文各 1 版，站点失败未换来源。7 对真实输入与回执通过两份 Schema。候选命令关闭开关用于验证兼容策略，0.1.1 的歧义回执由替身模拟 |
| 真实候选命令，显式开启 | 15 组通过。21 对真实请求与回执均符合 Draft 2020-12，两端请求号相同、各次调用号互异。4 次 URL 成功、6 次 Markdown 成功、8 次 `capture_failed`、1 次 `privacy_blocked`、2 次 `timeout` |
| 现有阅读器回归 | 22 组通过，含浏览、搜索、图片回退、移动端、选段收藏、笔记导出、旧 Socket 和临时引擎回读。只检查翻译输入，不创建任务 |

真实命令使用 PKM 已提供的 0.1.2rc1 wheel 解包副本，SHA-256 为 `f574cf6342778ec8137a520a5f753a8d18fd847c546d490a1ea70e56240c285e`。没有安装、替换全局命令或连接正式桌面应用。合成测试命令只生成回执，统计中的 `schema_checked` 仅计算显式指定的真实命令。各次浏览器运行、以下两个场景和旧 Socket 使用独立临时库，数字不相加。

### 原网页和配图

RSS 只有摘要。指定候选 CLI 抓取项目已有的 W3C 公开样本，保存 11,401 字节 Markdown、1 张本地配图，缺图 0。持锁超过 15 秒，1 次点击和 12 个并发请求合并为同一任务。刷新、切换文章和排队期间仍可阅读。重复点击、同端口重建临时服务后主动重试及「仅本机」下复用均命中同一 ID 和版本，无额外 Markdown。

开启兜底的这一组最终由候选引擎读出 4 篇各 1 版，分别为网页、无链接全文、正常归档兜底和手动确认短文。正文摘要和本地图片逐一核对，浏览器屏蔽外站后仍能解码图片。翻译及模型任务为 0。

### 同步与失败

以下为独立的归档场景。使用真实候选 CLI 和临时库时按每次结果核对文件。模拟网页成功、缓存和旧版歧义回执只检查交互与调用次数，不计入真实写入。

| 操作 | 本次调用 | 最终状态 | 累计文章 / 版本 |
| --- | --- | --- | --- |
| 完整归档兜底 | URL 1，Markdown 1 | `saved / full`，保留原始 URL | 1 / 1 |
| 无链接全文 | Markdown 1 | `saved / full`，无伪造链接 | 2 / 2 |
| 同步中文节选后重试 | URL 1 | `failed / partial` | 2 / 2 |
| 同步英文 RSS 缩短版后重试 | 无 | `failed / partial` | 2 / 2 |
| 只有摘要 | URL 1 | `failed / summary` | 2 / 2 |
| 短文首次请求 | URL 1 | `review / uncertain` | 2 / 2 |
| 明确确认同一短文 | Markdown 1 | `saved / uncertain`，正文一致，标题注明完整性未确认 | 3 / 3 |
| 等待 URL 结果期间同步新内容 | URL 1 | `failed / article_changed` | 3 / 3 |
| 临时库持锁超时并刷新 | URL 1 | `unconfirmed / timeout` | 3 / 3 |

检查 320、390、760、1024、1366px 的状态提示和确认按钮，另测 16 种宽度的工具栏与确认界面。丢失 POST、第二个标签页尚未知旧成功和服务重建均由受控测试复现。模拟回执还覆盖内部错误、权限与存储、冲突和协议异常。没有给这些错误自动重试或换来源的权限。

## 复跑

在本项目根目录执行。下列命令复用本机已有环境。`wheel` 必须是已核准的临时候选产物。macOS 启动 Chrome 须从首次启动起使用经授权的沙箱外命令，浏览器自身沙箱保持开启。脚本创建一次性浏览器配置、独立回环端口和临时测试数据。仅带 `--public-article` 的两项会额外请求 W3C 公开样本及其配图。`--schema-dir` 需要已有 `jsonschema`，不影响阅读器运行。

```bash
set -eu
T=$(mktemp -d /private/tmp/nnw-check.XXXXXXXX)
mkdir "$T/home" "$T/tmp" "$T/rc"
export UV_CACHE_DIR="$TMPDIR/codex-uv-cache" UV_OFFLINE=1
export HOME="$T/home" TMPDIR="$T/tmp"
nnw_test_python() { uv run --no-project /opt/local/.venv/bin/python -B "$@"; }

NNW_ARCHIVE_PYTHON=/opt/local/.venv/bin/python scripts/check.sh
nnw_test_python -m unittest -v tests.test_pkm_quality tests.test_pkm_cli tests.test_pkm
nnw_test_python tests/nnw_cli_browser_check.py --output-dir "$T/offline"

wheel=../pkm-app/dist/cli-0.1.2rc1/pkm_app-0.1.2rc1-py3-none-any.whl
test "$(shasum -a 256 "$wheel" | cut -d' ' -f1)" = f574cf6342778ec8137a520a5f753a8d18fd847c546d490a1ea70e56240c285e
nnw_test_python -m zipfile -e "$wheel" "$T/rc"
cat > "$T/rc/pkm" <<'PY'
#!/opt/local/.venv/bin/python -B
from pkm_app.__main__ import main
raise SystemExit(main())
PY
chmod 700 "$T/rc/pkm"

nnw_test_python tests/nnw_archive_browser_check.py --pkm-root "$T/rc" --output-dir "$T/reader"
nnw_test_python tests/nnw_cli_browser_check.py --cli "$T/rc/pkm" \
  --schema-dir ../pkm-app/docs/integrations --public-article --pkm-root "$T/rc" --output-dir "$T/default"
nnw_test_python tests/nnw_cli_browser_check.py --verified-fallback --cli "$T/rc/pkm" \
  --schema-dir ../pkm-app/docs/integrations --public-article --pkm-root "$T/rc" --output-dir "$T/verified"
```

若只需复核两例与候选命令的归档写入，可从最后一条命令移除 `--public-article --pkm-root "$T/rc"`。仅保留 `.invalid` 测试域名，无需桌面引擎。原始对照、截图和本机测试汇总放在忽略版本控制的 `workdir/pkm-quality-20261229/`，未放入数据库、Vault、执行文件、用户资料或命令原始输入输出。

## 边界与双方配合

- **阅读器侧**保留显式配置。未知命令、旧版或回退时关闭兜底。启用前核实具体命令已将依赖、权限和校验错误分流。没有可见提示的裁剪、纯图片和未覆盖的语言仍可能误判。校验修订只能保护提交前的归档，不能撤回已交给 CLI 的请求。
- **PKM 侧**无需新增专用接口。如需无人工配置的协商，建议将「明确原站失败才返回 `capture_failed`」作为独立、只读、可版本化的能力声明。v1 目前没有该能力。未协商、未知值或旧版继续按关闭处理，不向严格 v1 回执附加字段。
- **本轮未测**正式 Vault、正式归档、全局 0.1.1 命令、已安装 App、真实登录或付费站点、PDF、X 和模型任务。未安装、部署、重启正式服务、提交或推送。PKM 项目只读。
