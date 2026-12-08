# 潜在客户挖掘与目标客户筛选（prospect-mining-skill）

基于 HandaaS 公开企业大数据与 236 字段高级筛选引擎的 B2B 潜在客户挖掘工具。连接 `prospect-mining-mcp-server` 提供的 29 个查询工具，支持先做行业初研与一屏需求确认，再编译多高筛条件组与高筛集合全池打标（大幅降低全池单企明细调用成本），经预览确认命中总量与调用预算后，按规模自动决策同步翻页、分片或异步导出，完成去重排险、重点客户画像核查与零新增调用缓存复放，输出 6 工作表 Excel 拓展清单、离线交互式区域分布地图看板 HTML、Markdown 与结构化 `report.json`；名单、筛选策略与查询账本均保存在本地。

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

```sh
python3 -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt && python scripts/install_charts.py
```

在环境中配置本工具专属的 `PROSPECT_MINING_MCP_URL` 与 `PROSPECT_MINING_MCP_TOKEN`（至少 32 位非空白可打印 ASCII 字符，仅保存在客户端密钥设置或受控环境变量中，**切勿提交到 Git 代码仓库、写入 URL、日志或对话记录中；令牌由你保管，请勿泄露**，一旦泄露请立即轮换）。

## 运行环境

- Python 3.10+，核心依赖见 [requirements.txt](requirements.txt)（`mcp>=1.26,<2`、`httpx>=0.27`、`openpyxl>=3.1`、`python-dotenv>=1.0`）。
- 生成含离线静态 `<svg>` 图表与 2D 中国地图的 `report.html` 需安装 Node.js（推荐当前 LTS，无需额外全局 npm 包）及经 `scripts/install_charts.py` SHA-256 校验的本地 **ECharts 5.5.0**。
- 透视区域分布地图基于 **Canvas 2D + CSS 3D** 离线绘制（周边国家底图已内置于 `assets/asia-hud-geo.json`），零 WebGL 与零外部 CDN 依赖；查看已生成的 `report.html` 或使用 `--markdown-only` 仅输出 Markdown / Excel 时无需 Node.js。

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

配套无状态服务 `prospect-mining-mcp-server` 提供 **29 个 `prospect_query_*` 工具**（5 个高级筛选引擎接口、11 个产业链下游与多维反向召回接口、13 个企业补全与风险排查接口）。多轮条件组合、高筛命中规模自动同步/分片/异步调度、SQLite 账本幂等、证据门禁与可视化渲染全部在本地完成。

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

若同级工作区已部署 `prospect-mining-mcp-server`，未配置 HTTP URL 时会自动通过 `scripts/mcp_server_wrapper.py` 以 STDIO 模式拉起本地服务并传参 `--query-contract v1`（网关凭据保留在服务端 `.env` 中，脚本不打印、不复制任何密钥）：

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

## 核心工作流与快速上手

标准执行分为六个阶段：**需求调研定方向 → 词库与多高筛设计 → 实时预览与预算确认 → 全量/分层导出与集合打标 → 重点客户画像核查与公开动态核验 → 同参零新增调用缓存复放**。若未预先设置人数或资本门槛，全库匹配主体将完整输出并在 `report.html` 的 7 维筛选工作台实时分层。

> 注意：以下示例中的 `output/` 路径均为本机批次目录，仅本地可用，不包含在远端 Git 仓库中。

```sh
# 1. 离线演练：验证多高筛编译、6 工作表中文 Excel 与离线静态图 HTML（不访问上游）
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

# 6. 仅重渲染已有 report.json（不触达任何上游接口，同步产出最新 HTML 与 Markdown）
python scripts/render_report.py output/vision_q4/report.json
```

## 交付产物

每批次产物统一输出到本机 `output/<批次>/`（不包含在远端 Git 仓库中）：

| 文件 | 用途与核心特性 |
| --- | --- |
| `潜在客户挖掘清单_<批次>.xlsx` | 6 工作表 Excel 拓展清单：首屏 `核心潜客工作表` 含 30 列（优先级、匹配分档、核心推荐匹配原因、场景痛点契合点、建议对接部门、首通核实问题、核实注意点与跟进状态下拉菜单），配套 `挖掘总览与漏斗`、`疑似同行与渠道隔离`、`已排除与去重记录`、`多源证据明细`、`筛选条件与采集口径` |
| `report.html` | 离线交互式区域分布地图与客户筛选看板：内嵌 5 张静态 `<svg>` 图表、7 维实时筛选工作台、CSV 导出、5 套内置配色风格一键切换、报告视图吸顶导航、透视/2D 地图切换与打印排版 |
| `report.md` / `report.json` | Markdown 摘要与统一结构化 JSON 报告骨架（含 `quality_report` 覆盖统计） |
| `report.pdf` | 传入 `--pdf` 时导出的 A4 PDF |
| `ai_review_pack.json` / `targeting_brief.json` | 含 `source_sha256`、`available_evidence_fields` 及 `stage5_replay.command` 的核查证据包与筛选策略快照 |
| `.state/prospect-queries.sqlite3` | 本机批次查询账本，记录每次工具调用摘要、缓存结果、`max_calls` 硬上限与 `billing_unknown` 防重发锁定 |

## 文件、账本与缓存恢复

- **账本与环境绑定**：`.state/prospect-queries.sqlite3` 记录 `backend_identity` 与 `catalog_digest`；若切换连接端点/令牌或修改参数，系统会拒绝跨账本混查以防重复计费，已有导出文件仍可离线打开。
- **零新增调用复放**：阶段 5 提交核查 JSON 时，请直接执行 `ai_review_pack.json` 记录的 `stage5_replay.command`（保留阶段 3 全部参数并将 `--max-calls` 锁定为当前已调用总数）。
- **`billing_unknown` 保护**：单次查询如遇上游超时或断连，会记录并隔离为 `billing_unknown`，在同账本内锁定不再重发，同时保留其余已确认结果；切勿更换批次或删除账本绕过锁定。
- **离线重渲染**：需要重新生成 HTML / Markdown 时运行 `python scripts/render_report.py output/<批次>/report.json`，不消耗上游额度。

## 源码仓库自测

> 以下测试与 `tests/` 仅在本机源码仓库运行，不随远端仓库发布；示例命令中的 `output/` 路径也仅本地可用。

```sh
python -m unittest discover -s tests -v
```

`tests/test_prospect_mining.py` 共包含 18 项离线回归测试，覆盖 29 个路由与 236 个允许字段对齐、省市归一化与多高筛编译、高筛集合打标与零单企明细模式、存量画像导入排重、SQLite 账本幂等与 `billing_unknown` 单条隔离、超 500 条分片及超 1,000 条自动异步导出与缓存复放、证据边界门禁与 B2B 中文文案门禁、6 工作表校验、`stage5_replay` 自动生成、静态 `<svg>` 预渲染与周边底图缺省降级。

## 故障排查

1. **阶段 5 报 `ai_digest_mismatch` 或 `budget_exceeded`**
   - 多因重跑时漏写阶段 3 的 `--composite-mode`（如 `anchor_weighted`）或 `--no-aux-channels` 导致尝试发起未缓存调用。请直接复制执行 `output/<批次>/ai_review_pack.json` 中的 `stage5_replay.command`。
2. **报 `b2b_copy_violation` / `evidence_boundary_violation` / `ungrounded_evidence`**
   - 说明核查 JSON 中出现了预测购买意向话术、内部编码或条件术语（如 `G1_core_scene`、`anchor_weighted`、`无规模资本门槛`），或引用了不在 `available_evidence_fields` 内的字段。请对照 [执行手册与 JSON 模板](references/host-agent-playbook.md) 修正后重试。
3. **Streamable HTTP 返回 `401` / `403` / `421`**
   - 检查 `PROSPECT_MINING_MCP_URL` 是否为有效 HTTPS（非本机 loopback 禁止明文 HTTP）且无查询参数；检查 `PROSPECT_MINING_MCP_TOKEN` 是否满足 ≥32 位非空白可打印 ASCII 且与服务端一致；HTTP 421 时需在服务端配置 `PROSPECT_ALLOWED_HOSTS` / `PROSPECT_ALLOWED_ORIGINS`。
4. **渲染 HTML 提示缺少 Node.js 或 ECharts**
   - 执行 `node --version` 确认 Node.js 在 `PATH` 中，并重新运行 `python scripts/install_charts.py` 校验本地 `assets/vendor/echarts.min.js`；或临时加 `--markdown-only` 先输出 Markdown 与 Excel。
5. **本地 STDIO 模式提示找不到服务或依赖缺失**
   - 设置 `HANDAAS_MCP_SERVER_ROOT` 指向包含 `prospect-mining-mcp-server` 的父目录，并通过 `PROSPECT_MINING_MCP_PYTHON` 指定安装了依赖的服务端解释器；使用本地 `.env` 时确保 `HANDAAS_UNIFIED_ENV` 路径准确且权限受控。

## 延伸阅读

- [使用流程与规范](SKILL.md)
- [执行手册与 JSON 模板](references/host-agent-playbook.md)
- [236 字段高级筛选 DSL 与多高筛组合指南](references/advanced-filter-dsl.md)
- [236 字段全量用法手册（实测校准版）](references/filter-fields-236.md)
- [29 个数据产品与补全深度说明](references/api-reference.md)
- [6 工作表 Excel 与报告输出契约](references/report-output.md)
