---
name: prospect-mining-skill
description: >-
  当用户要求“潜在客户挖掘”“精准获客”“根据业务/产品找客户”“高级筛选拉潜客名单”“导出潜客 Excel 表格”“结合存量客户画像扩量”“产业链下游找客户”或“按行业/区域/资质/招投标/招聘信号挖掘目标企业”时使用。
  先做联网行业初研与一屏需求确认明确目标方向（支持全量导出并在区域分布地图与交互看板按规模/注册资本动态分层筛选），再编译 236 字段多高筛组合查询与全池高筛集合打标（以低成本高筛交集批量标定资质、属性、规模与注资分档，严控单企明细调用），经预览确认后完成全量/分层导出、去重排险、重点客户画像核查与 Top N 公开动态核验，通过同参零新增调用缓存复放，交付 6 工作表 Excel 拓展清单与离线交互式 HTML 区域分布地图看板。
---

# 潜在客户挖掘与目标客户筛选（prospect-mining-skill）

整合前置需求调研、公开行业检索、236 字段多高筛组合查询、高筛集合全池打标与重点客户画像核查，帮助 B2B 团队生成可直接用于客户跟进的筛选清单与区域分布地图看板。完整 JSON 模板与复放细节参见 [执行手册与 JSON 模板](references/host-agent-playbook.md)。

## 1. 适用业务场景

- **按产品与业务场景挖掘新客**：依据目标产品、下游工艺场景、目标省市与国标行业，多通道交叉召回符合条件的制造与服务企业，自动隔离同业竞品及渠道代理。
- **结合存量客户画像扩量**：导入 `customer-cohort-profile-skill` 产出的 `report.json`（`--profile-report`）自动提取目标行业与关键词，并通过 `--exclude-file` 排除已合作老客与竞品。
- **大规模名单低成本全池打标**：针对数百至数万家候选企业，默认通过高筛交集条件组（`--tag-by-filter auto`）批量标定高新/专精特新资质、生产制造/ToB 属性、规模档位与注册资本分档，仅对头部重点客户按需调用单企明细。
- **交互式区域分布与动态分层**：将全量匹配企业落点至离线区域分布地图与 7 维筛选工作台，支持按规模、注册资本、行业、资质与角色实时下钻并导出 CSV。

## 2. 查询流程与命令参数示例

### 核心执行纪律

1. **先确认方向再查数**：收到宽泛需求时，先做 1 轮联网行业初研，输出一屏需求确认卡（产品优先场景、目标区域与体量、期望商业角色、标杆与排除名单、交付方案偏好），确认后写入 `targeting-brief.json`。若选择全量上屏动态分层，`constraints` 中规模与注册资本留 `null`。
2. **预览强制确认关口**：调用 `--preview --live` 获取各高筛通道命中总量、首页样本与带调用预算估算的 `confirmation_card`，必须向用户确认「是否修改条件」及「是否全量导出」后再启动正式拉取。
3. **账本幂等与零重发保护**：所有 `--live` 调用记录在本地 `output/<批次>/.state/prospect-queries.sqlite3`，同批次缓存命中零重复调用；单条超时或断连记为 `billing_unknown` 并隔离锁定，禁止删账本或换批次绕过。

### 命令示例

```sh
# 1. 离线演练（不消耗接口额度）
python scripts/compose_report.py \
  --run demo_vision \
  --business "为新能源锂电与半导体制造厂提供工业视觉质检设备" \
  --region "广东省,深圳市" --region "江苏省,苏州市" \
  --industry "制造业/专用设备制造业" \
  --include-kw "动力电池,锂电池,半导体封装" \
  --high-tech \
  --dry-run

# 2. 编译多高筛组合并执行实时预览（等待用户确认）
python scripts/compose_report.py \
  --run <批次名> \
  --targeting-brief output/<批次名>/targeting_brief.json \
  --tier balanced --composite-mode anchor_weighted --preview --live

# 3A. 方案 A（推荐）：主池全量导出 + 高筛集合全池打标 + Top 50 深度补全
python scripts/compose_report.py \
  --run <批次名> \
  --targeting-brief output/<批次名>/targeting_brief.json \
  --tier balanced --composite-mode anchor_weighted --no-aux-channels \
  --export-all --tag-by-filter auto --enrich-top 50 --enrich-depth standard \
  --max-calls 600 --live

# 3B. 方案 B（超大名单省成本）：纯高筛集合打标（0 次单企明细调用）
python scripts/compose_report.py \
  --run <批次名> \
  --targeting-brief output/<批次名>/targeting_brief.json \
  --composite-mode anchor_weighted --no-aux-channels \
  --export-all --tag-by-filter always --enrich-top 0 --enrich-depth none \
  --max-calls 180 --live

# 4. 重点客户画像核查与公开动态核验后，同参零新增调用缓存复放
# 直接执行 output/<批次名>/ai_review_pack.json 中生成的 stage5_replay.command，并传入核查 JSON：
python scripts/compose_report.py \
  --run <批次名> \
  --targeting-brief output/<批次名>/targeting_brief.json \
  --tier balanced --composite-mode anchor_weighted --no-aux-channels \
  --export-all --tag-by-filter auto --enrich-top 50 --enrich-depth standard --max-calls <已调用总数> \
  --ai-judgments output/<批次名>/ai-judgments.json \
  --web-intel output/<批次名>/web-intel.json \
  --executive-brief output/<批次名>/executive-brief.json \
  --live

# 5. 仅重渲染已有 report.json（不访问上游接口）
python scripts/render_report.py output/<批次名>/report.json
```

> 自动按规模调度拉取方式：`≤ 500` 条同步翻页、`501–1,000` 条互斥分片、`> 1,000` 条自动创建异步导出任务（`690460c0` → `6909ea11`）并本地缓存防重放。

## 3. 交付物清单及用途

每批次产物输出至本地 `output/<批次名>/`：

| 文件名 | 用途 |
| --- | --- |
| `潜在客户挖掘清单_<批次名>.xlsx` | 6 工作表 Excel 拓展清单：`核心潜客工作表`（30 列，含优先级、匹配原因、场景契合点、建议对接部门、首通核实问题与跟进状态下拉校验）、`挖掘总览与漏斗`、`疑似同行与渠道隔离`、`已排除与去重记录`、`多源证据明细`、`筛选条件与采集口径` |
| `report.html` | 离线交互式区域分布地图与筛选看板，内嵌 5 张静态 `<svg>` 图表、7 维动态筛选工作台、CSV 导出、5 套配色主题切换、报告视图吸顶导航与打印样式 |
| `report.md` / `report.json` | Markdown 摘要与结构化报告数据（含 `quality_report` 覆盖统计） |
| `report.pdf` | 传入 `--pdf` 时导出的 A4 PDF |
| `ai_review_pack.json` / `targeting_brief.json` | 含 `source_sha256`、`available_evidence_fields` 与 `stage5_replay.command` 的核查证据包与筛选策略快照 |
| `.state/prospect-queries.sqlite3` | 本地批次查询账本（幂等缓存、`max_calls` 上限与 `billing_unknown` 隔离锁定） |

## 4. 数据口径与边界

- **客观事实边界**：工商照面、高筛条件与公开记录仅反映企业客观经营特征，严禁编造购买意向、成交概率或不存在的证据（`scripts/ai_judgments.py` 强制校验 `evidence_boundary_violation`）。
- **公开动态分列**：联网检索到的企业官网、产线或扩产动态必须附合法 `http(s)` 来源 URL 与观测日期，与结构化工商数据分列呈现。
- **业务中文交付**：所有面向读者的 Excel、HTML 与 Markdown 正文严禁出现内部组号或工程参数词（如 `G1_core_scene`、`T_*`、`anchor_weighted`、`filter_tagged`、`recall_only`、`无规模资本门槛`，由 `b2b_copy_violation` 门禁校验）。
- **交付前校验**：确认 `validate_config.py --allow-placeholders` 通过、`budget_capped` 为 `false`、6 工作表 Excel 可正常打开且 `report.html` 零外部 CDN。

## 5. 运行依赖与配置说明

- **运行环境**：Python 3.10+、Node.js（预渲染离线 SVG 与 2D 中国地图）及经 `python scripts/install_charts.py` 校验的本地 ECharts 5.5.0；导出 PDF 需 Chromium 或 Playwright。
- **服务配置**：远程 Streamable HTTP 模式配置专属环境变量 `PROSPECT_MINING_MCP_URL`（非本机 loopback 须为 HTTPS）与 `PROSPECT_MINING_MCP_TOKEN`（至少 32 位非空白可打印 ASCII）；本地开发未设 URL 时自动通过 stdio 拉起 `prospect-mining-mcp-server`。
- **凭证安全**：令牌仅保存在受控环境变量或客户端密钥设置中，切勿提交到 Git 仓库、写入 URL 或输出到日志中。

更多细节见：[执行手册与 JSON 模板](references/host-agent-playbook.md) · [236 字段高筛 DSL 指南](references/advanced-filter-dsl.md) · [236 字段用法手册](references/filter-fields-236.md) · [29 产品接口映射](references/api-reference.md) · [Excel 与报告输出规范](references/report-output.md)。
