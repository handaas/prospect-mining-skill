# 潜在客户挖掘

一个可被本地智能体使用的 HandaaS 潜在客户挖掘 Skill。连接 `prospect-mining-mcp-server` 的 30 个查询工具，用户只需描述自身产品与目标客群（例如“使用潜在客户挖掘，为我找珠三角新能源动力电池与储能工厂的工业视觉质检客户”），智能体先做联网速研与需求确认，再编译旷湖 236 字段多高筛组合与高筛集合全池打标（替代昂贵的全池单企明细调用），经预览确认命中总量与调用预算、大批量异步导出、去重排险、AI 逐企商业研判与零新增调用缓存复放，输出全中文 B2B 话术的 6-Sheet 销售 Excel、默认全屏磨砂 HUD 作战指挥大屏 HTML、Markdown 与 JSON 报告；名单、策略与查询账本留在本地。

> 本 Skill 不托管用户账户或 API 密钥。线上接入请使用本 Skill 专属 `PROSPECT_MINING_MCP_TOKEN` 并仅保存于客户端私有密钥/环境变量中；本地联调仅由同级 MCP 服务 `.env` 持有网关凭据。所有高筛与工商数据均为客观公开事实，严禁编造购买意向或成交概率。

## 目录

- [一句话安装](#一句话安装)
- [运行环境](#运行环境)
- [接入 MCP 服务](#接入-mcp-服务)
- [核心工作流与快速上手](#核心工作流与快速上手)
- [交付产物](#交付产物)
- [文件、账本与缓存恢复](#文件账本与缓存恢复)
- [源码仓库自测（不访问旷湖）](#源码仓库自测不访问旷湖)
- [故障排查](#故障排查)
- [延伸阅读](#延伸阅读)

## 一句话安装

```sh
python3 -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt && python scripts/install_charts.py
```

在环境中配置本 Skill 专属的 `PROSPECT_MINING_MCP_URL` 与 `PROSPECT_MINING_MCP_TOKEN`（至少 32 位非空白可打印 ASCII 字符，仅保存在客户端密钥设置或受控环境变量中，绝不写入 URL、仓库、日志或聊天；**令牌由你保管，请勿泄露**，一旦泄露请立即轮换）。若交由本地智能体一键配置并开始挖客，可参考以下说明：

```text
请帮我配置并运行 prospect-mining-skill：
1. 阅读并遵循本 Skill 的 SKILL.md、README.md 与 references/host-agent-playbook.md：
   - GitHub：https://github.com/handaas/prospect-mining-skill
   - Gitee 镜像：https://gitee.com/handaas/prospect-mining-skill
   安装依赖并确认 Node.js 与离线 ECharts 就绪（python scripts/validate_config.py --allow-placeholders）。
2. 使用本 Skill 专属变量 PROSPECT_MINING_MCP_URL 与 PROSPECT_MINING_MCP_TOKEN（原样保留字符、不放入 URL、不手动加 Bearer、不配置共享 Token；令牌由你保管，请勿泄露），运行 python scripts/mcp_client.py ping 与 tools 核对 30 个 prospect_query_* 工具。
3. 正式执行前须先做 1 轮联网行业速研 + 一屏调研确认卡对齐方向，然后执行 --preview --live 并把各高筛通道命中量、样本与预算估算发我确认「是否修改条件」及「是否全量导出」，获确认后按选定方案执行真实查询、AI 逐企研判与阶段 5 同参零新增调用缓存复放；--dry-run 仅用于离线演示与本地预检，不访问上游接口。
4. 仅返回脱敏摘要：安装目录、连接模式与工具数、真实调用次数、零泄露检验结论以及交付 Excel / HTML 报告路径。
```

## 运行环境

- Python 3.10+，核心依赖见 [requirements.txt](requirements.txt)（`mcp>=1.26,<2`、`httpx>=0.27`、`openpyxl>=3.1`、`python-dotenv>=1.0`）。
- 生成含静态矢量 `<svg>` 图表与 2D 中国地图的 `report.html` 需安装 Node.js（推荐当前 LTS，无需额外全局 npm 包）及经 `scripts/install_charts.py` SHA-256 校验的本地 **ECharts 5.5.0**。
- HUD 透视作战地图基于 **Canvas 2D + CSS 3D** 离线绘制（周边国家底图已随 Skill 内置于 `assets/asia-hud-geo.json`），零 WebGL 与零外部 CDN 依赖；打开已生成的 `report.html` 或使用 `--markdown-only` 仅生成 Markdown / Excel 时无需 Node.js。

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python scripts/install_charts.py
# 离线/隔离网络环境可指向已校验的本地资源目录：
# python scripts/install_charts.py --from-dir /path/to/verified/echarts-assets
python scripts/validate_config.py --allow-placeholders
```

> 报告生成与浏览全程零 CDN 访问；若静态 SVG 预渲染依赖缺失或渲染失败，脚本会明确报错并中止，绝不输出空白图表容器。

## 接入 MCP 服务

本 Skill 配套无状态服务 `prospect-mining-mcp-server`（提供 **30 个 `prospect_query_*` 工具**，涵盖 5 个高筛引擎接口、11 个产业链下游与多维反向召回接口、14 个候选补全/风险排查/可选触达接口）。多轮条件组合、SQLite 账本幂等、AI 研判门禁与可视化交付全部在本地 Skill 完成。

### 方式一：Streamable HTTP 模式（推荐线上/跨机使用）

已部署自建 Streamable HTTP 服务端（或受控远程反代实例）时，配置本 Skill 专属环境变量（不要将 Token 拼入 URL，也不要复用其他服务的令牌）：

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

若同级工作区已部署 `prospect-mining-mcp-server`，未配置 HTTP URL 时会自动通过 `scripts/mcp_server_wrapper.py` 以 STDIO 模式拉起本地服务并传参 `--query-contract v1`（网关凭据保留在服务端 `.env` 中，Skill 不打印、不复制任何密钥）：

```sh
export HANDAAS_MCP_SERVER_ROOT="$(cd ../../handaas-mcp-server && pwd)"
export HANDAAS_UNIFIED_ENV="$HANDAAS_MCP_SERVER_ROOT/prospect-mining-mcp-server/.env"
# 如独立虚拟环境不在 mcp_env/ 下可显式指定解释器：
# export PROSPECT_MINING_MCP_PYTHON="$HANDAAS_MCP_SERVER_ROOT/prospect-mining-mcp-server/mcp_env/bin/python"
# 多账号区分时可设置：export HANDAAS_INTEGRATOR_ID="your_integrator_id"
```

### MCP 连接验证

```sh
PROSPECT_LIVE=0 python scripts/mcp_client.py ping    # 仅验证连通与 30 个工具契约，不访问旷湖
python scripts/mcp_client.py tools                    # 列出已校验的 30 个工具名称与中文标题
```

> 请使用当前服务默认真实查询模式或清除 `PROSPECT_LIVE=0` 后再正式执行 `--preview --live` / `--live` 查询。`ping` 通过只代表握手与工具清单匹配，不能替代线上产品权限核验。

## 核心工作流与快速上手

本 Skill 内置「**调研定方向 → 词库设计 → 预览强制确认（含预算） → 全量/分层拉取 → AI 逐企研判与联网核验（过 `b2b_copy_violation` / 证据门禁） → 同参零新增调用缓存复放**」六阶段流水线；如未指定人数/资本门槛，全库匹配主体将完整上屏并留给 `report.html` 的 **7 维动态筛选工作台**实时分层。

> 注意：以下示例中的 `output/` 路径均为本机批次产物目录，仅本地可用，不包含在远端仓库中。

```sh
# 1. 离线演练：验证多高筛编译、6-Sheet 中文 Excel 与离线静态图 HTML 全链路（不访问上游）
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
# （anchor_weighted 保留核心锚点 100% 全量主体，> 1,000 家自动走 690460c0→6909ea11 异步导出下载；
#  --tag-by-filter auto 以少量高筛集合查询为全池贴齐资质/生产制造/ToB/规模/注资标签，大幅降低单企明细费用）
python scripts/compose_report.py \
  --run vision_q4 \
  --targeting-brief output/vision_q4/targeting_brief.json \
  --tier balanced --composite-mode anchor_weighted --no-aux-channels \
  --export-all --tag-by-filter auto --enrich-top 50 --enrich-depth standard --max-calls 600 --live

# 3B. 【超大名单极致省钱】纯高筛条件组集合全池打标（0 次单企明细调用）+ 大批量异步导出
python scripts/compose_report.py \
  --run vision_q4 \
  --targeting-brief output/vision_q4/targeting_brief.json \
  --composite-mode anchor_weighted --no-aux-channels \
  --export-all --tag-by-filter always --enrich-top 0 --enrich-depth none --max-calls 180 --live

# 3C. 中等规模池（501–1,000 家）也可加 --async-export 强制启用异步任务创建与进度轮询下载
python scripts/compose_report.py \
  --run vision_q4 \
  --targeting-brief output/vision_q4/targeting_brief.json \
  --composite-mode anchor_weighted --no-aux-channels \
  --export-all --async-export --enrich-top 50 --max-calls 800 --live

# 4. 阶段 5 零新增调用复放：注入 ai-judgments.json / web-intel.json / executive-brief.json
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
| `潜在客户挖掘清单_<批次>.xlsx` | **6-Sheet 高价值销售决策 Excel**：默认首屏 `核心潜客工作表` 含 31 列（P0/A 色标、核心推荐匹配原因、场景痛点契合点、建议切入部门、首通破冰问题、核实注意点、跟进状态下拉菜单）、`挖掘总览与漏斗`、`疑似同行与渠道隔离`、`已排除与去重记录`、`多源证据明细`、`筛选条件与采集口径`；全工作簿统一业务中文映射，零内部编码 |
| `report.html` | **默认全屏磨砂 HUD 作战指挥大屏（离线可用）**：内嵌 5 张静态 `<svg>` 图表、无外层突兀滚动条、周围环绕半透明磨砂工作台（支持「纯净大屏」收起与一键「缩小为报告视图」）；顶部配备报告吸顶固定导航栏与 **`↑ 顶部`** 快速回顶；内置 **5 套配色风格一键切换**（暗夜战术橙 / 深空星际蓝 / 翡翠雷达绿 / 鎏金商务紫 / 晴空研报白）同步联动磨砂面板、全部图表、2D 中国地图与 HUD 透视舞台；配备 7 维实时筛选、HUD/2D 切换、战区/全国切换与目标名单 CSV 导出 |
| `report.md` / `report.json` | 面向 Wiki / 系统消费的 Markdown 简报与仓库统一 JSON 报告骨架（含 `quality_report` 覆盖率统计） |
| `ai_review_pack.json` / `targeting_brief.json` | 含 `source_sha256`、`available_evidence_fields` 约束及阶段 5 `stage5_replay.command` 自动复放配置的语义研判证据包与编译策略快照 |
| `.state/prospect-queries.sqlite3` | 本机批次查询账本，持久化记录每次工具调用入参摘要、缓存结果、`max_calls` 硬上限与 `billing_unknown` 防重发锁定 |

## 文件、账本与缓存恢复

- **账本与环境强绑定**：`.state/prospect-queries.sqlite3` 记录 `backend_identity` 与 `catalog_digest`；若切换连接端点/令牌或修改参数，系统会拒绝跨账本混查以防重复计费，原有已导出文件仍可离线打开。
- **零新增调用复放**：阶段 5 提交大模型语义 JSON 时，必须直接执行 `ai_review_pack.json` 记录的 `stage5_replay.command`（保留阶段 3 的 `--composite-mode`、`--no-aux-channels`、`--export-all` 等参数并将 `--max-calls` 锁定为当前已调用总数）。
- **`billing_unknown` 保护**：上游超时、中断或异常响应会被锁定为 `billing_unknown` 并立即中止继续调用，客户端严禁更换批次或删除账本绕过锁。
- **离线页面重渲染**：调整展示或需要重新输出 HTML / Markdown 时，运行 `python scripts/render_report.py output/<批次>/report.json` 即可，不消耗上游额度。

## 源码仓库自测（不访问旷湖）

> 以下测试与 `tests/` 仅在本机源码仓库运行，不随 Skill 远端发布；示例命令中的 `output/` 路径也仅本地可用。

```sh
python -m unittest discover -s tests -v
```

`tests/test_prospect_mining.py` 共包含 17 项离线回归测试，覆盖：30 个 MCP 路由与 236 个允许字段 1:1 对齐、省市归一化与 3 档高筛/多高筛编译、**高筛条件组集合打标编译与零单企明细降本执行**、存量画像导入排重、SQLite 账本幂等与 `billing_unknown` 锁定、超 500 条分片及超 1,000 条异步导出与缓存复放、AI 证据边界门禁与 `b2b_copy_violation` B2B 文案门禁、6-Sheet 工作簿无内部编码泄露验证、`stage5_replay` 自动生成、静态 `<svg>` 预渲染与 HUD 周边底图缺省降级。

## 故障排查

1. **阶段 5 报 `ai_digest_mismatch` 或 `budget_exceeded`**
   - 多由阶段 5 重跑时漏写阶段 3 的 `--composite-mode`（如 `anchor_weighted`）或 `--no-aux-channels` 导致尝试发起未缓存调用所致。请直接复制执行 `output/<批次>/ai_review_pack.json` 中的 `stage5_replay.command`。
2. **报 `b2b_copy_violation` / `evidence_boundary_violation` / `ungrounded_evidence`**
   - 说明 `ai-judgments.json`、`web-intel.json` 或 `executive-brief.json` 中出现了预测购买意向话术、内部编码/条件术语（如 `G1_core_scene`、`anchor_weighted`、`无规模资本门槛`），或引用了不在 `available_evidence_fields` 内的字段。请对照 [宿主 Agent 执行手册与 JSON 模板](references/host-agent-playbook.md) 修正后重试。
3. **Streamable HTTP 返回 `401` / `403` / `421`**
   - 检查 `PROSPECT_MINING_MCP_URL` 是否为有效 HTTPS（非本机 loopback 禁止明文 HTTP）且无查询参数；检查 `PROSPECT_MINING_MCP_TOKEN` 是否满足 ≥32 位非空白可打印 ASCII 且与服务端一致；HTTP 421 时需在服务端配置 `PROSPECT_ALLOWED_HOSTS` / `PROSPECT_ALLOWED_ORIGINS`。
4. **渲染 HTML 提示缺少 Node.js 或 ECharts**
   - 执行 `node --version` 确认 Node.js 在 `PATH` 中，并重新运行 `python scripts/install_charts.py` 校验本地 `assets/vendor/echarts.min.js`；或临时加 `--markdown-only` 先产出 Markdown 与 Excel。
5. **本地 STDIO 模式提示找不到服务或依赖缺失**
   - 设置 `HANDAAS_MCP_SERVER_ROOT` 指向包含 `prospect-mining-mcp-server` 的父目录，并通过 `PROSPECT_MINING_MCP_PYTHON` 指定安装了 `mcp` 等依赖的服务端 `mcp_env/bin/python`；使用本地服务端 `.env` 时确保 `HANDAAS_UNIFIED_ENV` 路径准确且权限受控。

## 延伸阅读

- [执行流程与大模型协同规范](SKILL.md)
- [宿主 Agent 执行手册与 JSON 模板](references/host-agent-playbook.md)
- [236 字段高级筛选 DSL 与多高筛组合指南](references/advanced-filter-dsl.md)
- [236 字段全量用法手册（实测校准版）](references/filter-fields-236.md)
- [30 个数据产品与补全深度说明](references/api-reference.md)
- [6-Sheet Excel 与报告输出契约](references/report-output.md)
