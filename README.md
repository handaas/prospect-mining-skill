# 潜在客户挖掘与目标客户筛选（prospect-mining-skill）

基于 HandaaS 公开企业大数据与 236 字段高级筛选引擎的 B2B 潜在客户挖掘工具。连接 `prospect-mining-mcp-server` 提供的 29 个查询工具，支持先做行业初研与一屏需求确认，再编译多高筛条件组与高筛集合全池打标（大幅降低全池单企明细调用成本），经预览确认命中总量与调用预算后，按规模自动决策同步翻页、分片或异步导出，完成去重排险、重点客户画像核查与零新增调用缓存复放，默认交付离线交互式区域分布地图看板 HTML（`report.html`）、机构级高清配图 Word 专报（`.docx`）与原始结构化数据（`report.json`）；名单、筛选策略与查询账本均保存在本地。

> 本工具不托管用户账户或 API 密钥。远程接入请使用专属 `PROSPECT_MINING_MCP_TOKEN` 并仅保存于客户端密钥设置或受控环境变量中；本地联调由同级服务端 `.env` 持有网关凭据。所有高筛与工商数据均为客观公开事实，不推算购买意向或成交概率。

## 目录

- [一句话安装](#一句话安装)
- [运行环境](#运行环境)
- [接入数据服务](#接入数据服务)
- [核心工作流与快速上手](#核心工作流与快速上手)
- [交付产物](#交付产物)
- [文件、账本与缓存恢复](#文件账本与缓存恢复)
- [源码仓库自测](#源码仓库自测)
- [故障排查](#故障排查)
- [延伸阅读](#延伸阅读)

## 一句话安装

### 给智能体的一句话安装指引（旷湖 SKILL 平台）

将下方整段复制给你的 AI 智能体，仅替换最后一行的 Token 即可完成安装、配置并在预览确认后正式执行潜客挖掘：

```text
请帮我安装并配置 prospect-mining-skill：
1. 阅读并遵循本 Skill 的 SKILL.md 与 README.md，仓库地址按网络环境二选一：
   国外环境：https://github.com/handaas/prospect-mining-skill
   国内环境：https://gitee.com/handaas/prospect-mining-skill
   按当前环境规范安装到实际包含 SKILL.md 的目录；保留已有配置，不默认全局注册。
2. 使用旷湖 SKILL 平台在线 MCP：配置本 Skill 专属的 PROSPECT_MINING_MCP_URL（以平台返回地址为准）；不部署本地 MCP，不索要 INTEGRATOR_ID / SECRET_ID / SECRET_KEY。
3. 将下方提供的完整 PROSPECT_MINING_MCP_TOKEN 仅作为本 Skill 专属环境变量 PROSPECT_MINING_MCP_TOKEN 注入运行 Python 的进程，不要配置或复用其他共享或跨 Skill 令牌变量；原样保留逗号等字符，不拆分、不解码、不放进 URL、不手动加 Bearer，不写入仓库、README、SKILL.md、示例配置、报告或终端历史，也不回显 Token 或原始鉴权错误。
4. 安装依赖后在 Skill 目录运行 scripts/install_charts.py 校验离线 ECharts（隔离网络可用 --from-dir 指定本地资源目录），校验 29 个查询工具后按「预览确认（--preview --live）→ 正式全量执行（--live）」流程产出离线交互报告 report.html、机构级 Word 专报与 report.json。
5. 仅返回脱敏结果：安装目录、服务连接与工具清单状态、命中范围与交付路径；缺少地址或 Token 时明确指出缺失项。

PROSPECT_MINING_MCP_TOKEN：<在此粘贴本人在旷湖 SKILL 平台获取的 prospect-mining-skill 专属完整 Token>
```

### 命令行手动安装

```sh
python3 -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt && python scripts/install_charts.py
```

在环境中配置本工具专属的 `PROSPECT_MINING_MCP_URL` 与 `PROSPECT_MINING_MCP_TOKEN`（至少 32 位非空白可打印 ASCII 字符，仅保存在客户端密钥设置或受控环境变量中，**切勿提交到 Git 代码仓库、写入 URL、日志或对话记录中；令牌由你保管，请勿泄露**，一旦泄露请立即轮换）。

## 运行环境

- Python 3.10+，核心依赖见 [requirements.txt](requirements.txt)（`mcp>=1.26,<2`、`httpx>=0.27`、`openpyxl>=3.1`、`python-docx>=1.1.0`、`python-dotenv>=1.0`、`Pillow>=10.0.0`）。
- 生成含离线静态 `<svg>` 图表与 2D 中国地图的 `report.html` 及 Word 专报（`.docx`）需安装 Node.js（推荐当前 LTS，无需额外全局 npm 包）及经 `scripts/install_charts.py` SHA-256 校验的本地 **ECharts**；Word 封面由 `Pillow` 本地生成，2x 高清图谱栅格化优先使用 Playwright Chromium（或本机 Chrome / Edge，并支持 `cairosvg` 回退）。
- 透视区域分布地图基于 **Canvas 2D + CSS 3D** 离线绘制（周边国家底图已内置于 `assets/asia-hud-geo.json`），零 WebGL 与零外部 CDN 依赖；查看已生成的 `report.html` 或使用 `--markdown-only` 兼容模式时无需 Node.js。

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python scripts/install_charts.py
# 离线/隔离网络环境可指向已校验的本地资源目录：
# python scripts/install_charts.py --from-dir /path/to/verified/echarts-assets
python scripts/validate_config.py --allow-placeholders
```

> 报告生成与浏览全程零 CDN 访问；若静态 SVG 预渲染依赖缺失或渲染失败，脚本会明确报错并中止，不输出空白图表容器。

## 接入数据服务

配套无状态服务 `prospect-mining-mcp-server` 提供 **29 个 `prospect_query_*` 工具**（5 个高级筛选引擎接口、11 个产业链下游与多维反向召回接口、13 个企业补全与风险排查接口）。多轮条件组合、高筛命中规模自动同步/分片/异步调度、SQLite 账本幂等、证据检查与可视化渲染全部在本地完成。

### 方式一：Streamable HTTP 模式（推荐远程/跨机使用）

已部署 Streamable HTTP 服务端时，配置专属环境变量（不要将令牌拼入 URL，也不要复用其他服务的令牌）：

macOS / Linux：

```sh
export PROSPECT_MINING_MCP_URL="https://your-mcp-host/mcp"
export PROSPECT_MINING_MCP_TOKEN="your_32_plus_char_exclusive_token"
```

Windows PowerShell：

```powershell
$env:PROSPECT_MINING_MCP_URL = "https://your-mcp-host/mcp"
$env:PROSPECT_MINING_MCP_TOKEN = "your_32_plus_char_exclusive_token"
```

### 方式二：本地 STDIO 模式（同机开发/联调）

若同级工作区已部署 `prospect-mining-mcp-server`，未配置 HTTP URL 时会自动通过 `scripts/mcp_server_wrapper.py` 以 STDIO 模式拉起本地服务（网关凭据保留在服务端 `.env` 中，脚本不打印、不复制任何密钥）：

```sh
export HANDAAS_MCP_SERVER_ROOT="$(cd ../../handaas-mcp-server && pwd)"
export HANDAAS_UNIFIED_ENV="$HANDAAS_MCP_SERVER_ROOT/prospect-mining-mcp-server/.env"
# 如独立虚拟环境不在 mcp_env/ 下可显式指定解释器：
# export PROSPECT_MINING_MCP_PYTHON="$HANDAAS_MCP_SERVER_ROOT/prospect-mining-mcp-server/mcp_env/bin/python"
# 多账号区分时可设置：export HANDAAS_INTEGRATOR_ID="your_integrator_id"
```

### 连接验证

```sh
PROSPECT_LIVE=0 python scripts/mcp_client.py ping    # 仅验证连通与 29 个工具契约，不调用业务接口
python scripts/mcp_client.py tools                    # 列出已校验的 29 个工具名称与中文标题
```

> 正式执行 `--preview --live` / `--live` 前请清除 `PROSPECT_LIVE=0` 并使用服务默认真实查询模式。`ping` 通过仅代表握手与工具清单匹配，不能替代线上产品权限核验；`--dry-run` 仅用于离线示例演示，不访问上游接口。

### 关键增强能力（多通道定向召回 · TAM/SAM 容量摸底 · 风险时效分层）

- **零导出即时 TAM/SAM 大盘容量摸底**：在正式拉取前默认自动调用轻量高筛计数接口（`prospect_query_simple_filter_count`，可通过 `--no-tam-sizing` 关闭），自动完成省市 2D 数组与经营状态归一化（`存续` → `营业`），即时测算省级行业大盘、目标区域行业池及注册资本规模门槛池，先看盘子再控量导出。
- **工厂 / 渠道 / 活跃展商三路定向召回**：
  - `--factory-kw`：调用 `prospect_query_search_factories`（自动叠加 2D 省市参数）定向挖掘具备生产制造能力的实体工厂及主营产品清单；
  - `--channel-kw`（可选 `--channel-trade-type 全部|内贸|外贸`）：调用 `prospect_query_search_channels` 定向挖掘区域渠道商与经销代理（显式启用时自动将其保留为可拓展渠道目标，而非误判隔离）；
  - `--exhibitor-kw` / `--fair-region`：调用 `prospect_query_search_exhibitors`（自动将举办地规范为省份简称如 `广东`/`上海`，并支持 `fairIndustries` 精准专题与 `matchKeyword` 回退）定向捕捉高频活跃展商，并自动通过 `nameId` 照面水合企业全称与注册信息。
- **当前 vs 历史双轨风险分层风控**：单企 `standard`/`deep` 深度核验同步采集经营异常与法律诉讼概况，由 `scripts/risk_time_split.py` 严格切分近 12 个月/当前存续红线（当前失信、限制高消费、仍在列未移出经营异常、近 12 个月新增被执行 → 拦截剔除防坏账）与历史已结记录（12 个月前历史涉诉或已移出经营异常 → 保护性保留，不误杀已恢复稳健经营的优质客户）。

## 核心工作流与快速上手

标准执行分为六个阶段：**需求调研定方向 → 词库与多高筛设计 → 实时预览与预算确认 → 全量/分层导出与集合打标 → 重点客户画像核查与公开动态核验 → 同参零新增调用缓存复放**。若未预先设置人数或资本门槛，全库匹配主体将完整输出并在 `report.html` 的 7 维筛选工作台实时分层。

> 注意：以下示例中的 `output/` 路径均为本机批次目录，仅本地可用，不包含在远端 Git 仓库中。

```sh
# 1. 离线演练：验证多高筛编译、离线静态图 HTML 与 Word 专报（不访问上游）
python scripts/compose_report.py \
  --run demo_vision \
  --business "为新能源锂电与半导体制造厂提供工业视觉质检设备" \
  --region "广东省,深圳市" --region "江苏省,苏州市" \
  --industry "制造业/专用设备制造业" \
  --include-kw "动力电池,锂电池,半导体封装" \
  --high-tech \
  --dry-run

# 2. 真实高筛预览：输出各高筛通道命中总量、首页交叉样本与 confirmation_card 预算方案（等待用户确认）
python scripts/compose_report.py \
  --run vision_q4 \
  --targeting-brief output/vision_q4/targeting_brief.json \
  --tier balanced --composite-mode anchor_weighted --preview --live

# 3A. 【推荐 · 用户确认后执行】主池全量导出 + 高筛集合全池打标 + Top 50 深度补全
# （> 1,000 家自动走 690460c0→6909ea11 异步导出下载；--tag-by-filter auto 批量标定资质/属性/规模/注资）
python scripts/compose_report.py \
  --run vision_q4 \
  --targeting-brief output/vision_q4/targeting_brief.json \
  --tier balanced --composite-mode anchor_weighted --no-aux-channels \
  --export-all --tag-by-filter auto --enrich-top 50 --enrich-depth standard --max-calls 600 --live

# 3B. 【超大名单省成本】纯高筛条件组集合全池打标（0 次单企明细调用）+ 自动按规模异步导出
python scripts/compose_report.py \
  --run vision_q4 \
  --targeting-brief output/vision_q4/targeting_brief.json \
  --composite-mode anchor_weighted --no-aux-channels \
  --export-all --tag-by-filter always --enrich-top 0 --enrich-depth none --max-calls 180 --live

# （无需手动指定异步导出：程序根据圈定规模自动在 ≤500 同步翻页 / 501–1,000 分片 / >1,000 异步导出间切换）

# 4. 阶段 5 零新增调用复放：注入核查与动态 JSON
# （严格沿用阶段 3 参数并将 --max-calls 锁定为已调用数，可直接执行 ai_review_pack.json 中的 stage5_replay.command）
python scripts/compose_report.py \
  --run vision_q4 \
  --targeting-brief output/vision_q4/targeting_brief.json \
  --tier balanced --composite-mode anchor_weighted --no-aux-channels \
  --export-all --tag-by-filter auto --enrich-top 50 --enrich-depth standard --max-calls 283 \
  --ai-judgments output/vision_q4/ai-judgments.json \
  --web-intel output/vision_q4/web-intel.json \
  --executive-brief output/vision_q4/executive-brief.json \
  --live

# 5. 衔接存量客户画像 report.json 自动提炼目标行业/关键词并排除已合作老客
python scripts/compose_report.py \
  --run cohort_expand \
  --profile-report /path/to/cohort_report.json \
  --exclude-file /path/to/existing_customers.xlsx \
  --tier balanced --composite-mode anchor_weighted --live

# 5B. 多通道联动定向拓客（TAM/SAM 即时容量摸底 + 工厂/渠道/展商定向召回 + 双轨风险分层）
python scripts/compose_report.py \
  --run live_gd_med_multichannel \
  --business "面向广东医疗器械工厂、渠道商与活跃展商提供精密检测方案" \
  --region "广东省,深圳市" \
  --industry "制造业/专用设备制造业" \
  --include-kw "医疗器械,体外诊断,医用耗材" \
  --factory-kw "医疗器械" --channel-kw "医疗器械" \
  --exhibitor-kw "医疗器械" --fair-region "广东" \
  --max-leads 45 --enrich-top 20 --enrich-depth standard --no-aux-channels --live

# 6. 仅重渲染已有 report.json（不触达任何上游接口，同步产出最新 HTML 看板与 Word 专报）
python scripts/render_report.py output/vision_q4/report.json
# 或仅独立重新生成 Word 专报：
python scripts/deliver_prospect_docx.py output/vision_q4/report.json
```

## 交付产物

每批次默认产出三类核心成品到本机 `output/<批次>/`（不包含在远端 Git 仓库中；默认不再产出 `.md`、`.pdf` 与 `.xlsx`）：

| 文件 | 用途与核心特性 |
| --- | --- |
| `report.html` | 离线客户筛选报告，含本批数据图表、地图、7 维筛选、CSV 导出、快速导航与附录。默认以报告视图打开，可切换透视或全屏地图。关闭 JavaScript 时仍可查看正文、静态图和首批名单 |
| `潜在客户挖掘与拓展专报_<主题>.docx` | 机构级精装可编辑 Word 专项决策报告：独立 A4 场景封面（含场景插图，首页隐藏页眉页脚）、全包 `微软雅黑` + `zh-CN` 排版并内置跨平台无衬线字体回退链、次页核心 KPI 与筛选漏斗总览 + 「数据洞察」、4–5 张 2x Retina 浅色高清内嵌图谱、区域战区与多通道命中矩阵、A/B 级客群外联推进表、同业隔离与双轨风控核验、文末两个附录（「附录一：口径与边界」「附录二：指标口径与专业术语注释」），并在 `scripts/deliver_prospect_docx.py` 写出前内置通过 **`audit_docx_quality` 检查项**（含零截断与括号闭合门禁） |
| `report.json` | 原始统一结构化 JSON 报告数据（含 `quality_report` 覆盖统计与全量候选明细，支持程序对接与离线重渲染） |
| `ai_review_pack.json` / `targeting_brief.json` | 内部流程文件：含 `source_sha256`、`available_evidence_fields` 及 `stage5_replay.command` 的核查证据包与筛选策略快照 |
| `.state/prospect-queries.sqlite3` | 本机批次查询账本，记录每次工具调用摘要、缓存结果、`max_calls` 硬上限与 `billing_unknown` 防重发锁定 |

### 快速查看示例交付物

全部业务场景示例成品已整理在 [examples/README.md](examples/README.md)，点击下方链接可直接快速查看：

| 示例场景 | 模式 | 快速查看 |
| --- | --- | --- |
| B2B 目标客户拓展分析报告：面向广东医疗器械生产工厂、区域渠道商与活跃展商提供精密检 | `contract_prospect` | [HTML](examples/live_gd_med_multichannel/report.html) · [Word](examples/live_gd_med_multichannel/潜在客户挖掘与拓展专报_广东医疗器械生产工厂_区域渠道商与活跃展商.docx) · [JSON](examples/live_gd_med_multichannel/report.json) · [说明](examples/live_gd_med_multichannel/README.md) |
| 珠三角新能源动力电池与储能制造目标客户拓展分析报告 | `contract_prospect` | [HTML](examples/live_battery_vision_full/report.html) · [Word](examples/live_battery_vision_full/潜在客户挖掘与拓展专报_珠三角新能源动力电池与储能制造.docx) · [JSON](examples/live_battery_vision_full/report.json) · [说明](examples/live_battery_vision_full/README.md) |

## 文件、账本与缓存恢复

- **账本与环境绑定**：`.state/prospect-queries.sqlite3` 记录 `backend_identity` 与 `catalog_digest`；若切换连接端点/令牌或修改参数，系统会拒绝跨账本混查以防重复计费，已有导出文件仍可离线打开。
- **零新增调用复放**：阶段 5 提交核查 JSON 时，请直接执行 `ai_review_pack.json` 记录的 `stage5_replay.command`（保留阶段 3 全部参数并将 `--max-calls` 锁定为当前已调用总数）。
- **`billing_unknown` 保护**：单次查询如遇上游超时或断连，会记录并隔离为 `billing_unknown`，在同账本内锁定不再重发，同时保留其余已确认结果；切勿更换批次或删除账本绕过锁定。
- **离线重渲染**：需要重新生成 HTML 看板与 Word 专报时运行 `python scripts/render_report.py output/<批次>/report.json`，不消耗上游额度。

## 如何核对新客名单

多渠道筛选采用暖色开篇，先看各渠道检索范围、本批样本数和优先联系名单。各渠道可能查到同一家企业，统计应分别阅读。区域客户名录采用深绿色开篇，先看覆盖城市，再用地图或城市筛选查看企业。地图按可定位的记录绘制，本批总量以候选名录为准。

导入存量画像后，系统自动排除已确认的客户。匹配有歧义的主体保留待核，额外的排除名单可以通过 `--exclude-file` 补充。用户明确指定的行业和关键词优先。

核对总量时，分别查看市场筛查规模、本批纳入分析的企业、筛后直客名单和优先联系名单。优先联系名单分别列出入选数量、完成企业画像的数量与有公开动态依据的数量，未完成画像的企业仍需核查。

对离线重渲染的 HTML 核对开篇数字和名单。尝试按地区或企业条件筛选，检查详情和 CSV 是否与当前条件一致。关闭 JavaScript 验证静态图与首批名单，另检查窄屏与 A4 打印预览。

## 源码仓库自测

> 以下测试与 `tests/` 仅在本机源码仓库运行，不随远端仓库发布；示例命令中的 `output/` 路径也仅本地可用。

```sh
python -m pytest -q tests/
```

离线回归测试覆盖存量客户匹配、优先名单核查进度、 29 个路由与 236 个允许字段对齐、省市归一化与多高筛编译、TAM/SAM 零导出容量摸底与工厂/渠道/展商三路定向召回、当前存续 vs 历史已结双轨风险分层（严拦红线且不误杀历史已修复企业）、高筛集合打标与零单企明细模式、存量画像导入排重、SQLite 账本幂等与 `billing_unknown` 单条隔离、超 500 条分片及超 1,000 条自动异步导出与缓存复放、证据边界检查与 B2B 中文文案检查、结构化对账校验、`stage5_replay` 自动生成、静态 `<svg>` 预渲染与周边底图缺省降级。

## 故障排查

1. **阶段 5 报 `ai_digest_mismatch` 或 `budget_exceeded`**
   - 多因重跑时漏写阶段 3 的 `--composite-mode`（如 `anchor_weighted`）或 `--no-aux-channels` 导致尝试发起未缓存调用。请直接复制执行 `output/<批次>/ai_review_pack.json` 中的 `stage5_replay.command`。
2. **报 `b2b_copy_violation` / `evidence_boundary_violation` / `ungrounded_evidence`**
   - 说明核查 JSON 中出现了预测购买意向话术、内部编码或条件术语（如 `G1_core_scene`、`anchor_weighted`、`无规模资本门槛`），或引用了不在 `available_evidence_fields` 内的字段。请对照 [执行手册与 JSON 模板](references/host-agent-playbook.md) 修正后重试。
3. **Streamable HTTP 返回 `401` / `403` / `421`**
   - 检查 `PROSPECT_MINING_MCP_URL` 是否为有效 HTTPS（非本机 loopback 禁止明文 HTTP）且无查询参数；检查 `PROSPECT_MINING_MCP_TOKEN` 是否满足 ≥32 位非空白可打印 ASCII 且与服务端一致；HTTP 421 时需在服务端配置 `PROSPECT_ALLOWED_HOSTS` / `PROSPECT_ALLOWED_ORIGINS`。
4. **渲染 HTML 提示缺少 Node.js 或 ECharts**
   - 执行 `node --version` 确认 Node.js 在 `PATH` 中，并重新运行 `python scripts/install_charts.py` 校验本地 `assets/vendor/echarts.min.js`；或临时加 `--markdown-only` 先输出离线 Markdown。
5. **本地 STDIO 模式提示找不到服务或依赖缺失**
   - 设置 `HANDAAS_MCP_SERVER_ROOT` 指向包含 `prospect-mining-mcp-server` 的父目录，并通过 `PROSPECT_MINING_MCP_PYTHON` 指定安装了依赖的服务端解释器；使用本地 `.env` 时确保 `HANDAAS_UNIFIED_ENV` 路径准确且权限受控。

## 延伸阅读

- [使用流程与规范](SKILL.md)
- [产品介绍与业务场景说明（PRODUCT_README.md）](PRODUCT_README.md)
- [业务场景示例交付物总览（examples/README.md）](examples/README.md)
- [执行手册与 JSON 模板](references/host-agent-playbook.md)
- [236 字段高级筛选 DSL 与多高筛组合指南](references/advanced-filter-dsl.md)
- [236 字段全量用法手册](references/filter-fields-236.md)
- [29 个数据产品与补全深度说明](references/api-reference.md)
- [HTML + Word + JSON 报告输出契约](references/report-output.md)
