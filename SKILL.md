---
name: prospect-mining-skill
description: >-
  当用户要求“潜在客户挖掘”“精准获客”“根据业务/产品找客户”“高级筛选拉潜客名单”“生成潜客拓客专报”“结合存量客户画像扩量”“产业链下游找客户”或“按行业/区域/资质/招投标/招聘信号挖掘目标企业”时使用。
  先做联网行业初研与一屏需求确认明确目标方向（支持全量导出并在区域分布地图与交互看板按规模/注册资本动态分层筛选），再编译 236 字段多高筛组合查询与全池高筛集合打标（以低成本高筛交集批量标定资质、属性、规模与注资分档，严控单企明细调用），经预览确认后完成全量/分层导出、去重排险、重点客户画像核查与 Top N 公开动态核验，通过同参零新增调用缓存复放，默认交付离线交互式区域分布地图看板 HTML（`report.html`）、机构级高清配图 Word 专报（`.docx`）与原始结构化数据（`report.json`）。
---

# 潜在客户挖掘与目标客户筛选（prospect-mining-skill）

整合前置需求调研、公开行业检索、236 字段多高筛组合查询、高筛集合全池打标与重点客户画像核查，帮助 B2B 团队生成可直接用于客户跟进的筛选清单与区域分布地图看板。完整 JSON 模板与复放细节参见 [执行手册与 JSON 模板](references/host-agent-playbook.md)。

## 1. 适用业务场景

- **按产品与业务场景挖掘新客**：依据目标产品、下游工艺场景、目标省市与国标行业，多通道交叉召回符合条件的制造与服务企业，自动隔离同业竞品及渠道代理。
- **区域行业大盘 TAM/SAM 即时容量摸底**：在重型导出前自动调用轻量高筛计数接口完成省级/市级行业大盘与规模门槛可触达池测算（零导出成本，自动将 `存续` 归一化为 `营业`、省市归一化为 2D 数组），帮助先定盘子再控量拉取。
- **工厂 / 渠道 / 活跃展商多通道定向拓客**：除 236 字段高筛外，支持通过 `--factory-kw`（实体生产工厂检索）、`--channel-kw` / `--channel-trade-type`（内贸/外贸渠道商与经销代理检索）、`--exhibitor-kw` / `--fair-region`（按展会专题与省份简称检索高频参展商，并自动通过 `nameId` 照面水合）一键交叉补召回。
- **结合存量客户画像扩量**。通过 `--profile-report` 导入存量画像的 `report.json`，优先采用用户明确给出的筛选条件。自动排除已确认的存量企业，保留歧义记录供核查。另有排除名单时可补充 `--exclude-file`。报告分开统计入选、已完成画像与有公开动态依据的企业。
- **大规模名单低成本全池打标**：针对数百至数万家候选企业，默认通过高筛交集条件组（`--tag-by-filter auto`）批量标定高新/专精特新资质、生产制造/ToB 属性、规模档位与注册资本分档，仅对头部重点客户按需调用单企明细。
- **当前 vs 历史双轨风险风控净筛**：单企深度核验（`standard`/`deep`）同时采集经营异常与法律诉讼概况，基于时间窗口自动切分 **当前存续/近12个月高危红线**（当前失信、限高、仍在列经营异常、近12月新增被执行 → 自动拦截防坏账）与 **历史已结/已移出风险**（12个月前历史记录或已移出异常 → 保护性保留，不误杀已修复的优质客户）。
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

# 2. 编译多高筛组合 + TAM/SAM 即时摸底 + 工厂/渠道/展商多通道预览（等待用户确认）
python scripts/compose_report.py \
  --run <批次名> \
  --targeting-brief output/<批次名>/targeting_brief.json \
  --factory-kw "医疗器械" --channel-kw "医疗器械" --exhibitor-kw "医疗器械" --fair-region "广东" \
  --tier balanced --composite-mode anchor_weighted --preview --live

# 2B. 多通道联动直出（TAM/SAM 容量摸底 + 工厂/渠道/展商定向召回 + Top 20 双轨风控补全）
python scripts/compose_report.py \
  --run live_gd_med_multichannel \
  --business "面向广东医疗器械工厂、渠道商与活跃展商提供精密检测方案" \
  --region "广东省,深圳市" --industry "制造业/专用设备制造业" \
  --include-kw "医疗器械,体外诊断,医用耗材" \
  --factory-kw "医疗器械" --channel-kw "医疗器械" --exhibitor-kw "医疗器械" --fair-region "广东" \
  --max-leads 45 --enrich-top 20 --enrich-depth standard --no-aux-channels --live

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

# 5. 仅重渲染已有 report.json 为最新 HTML 看板与 Word 专报（不访问上游接口）
python scripts/render_report.py output/<批次名>/report.json
# 或仅独立生成 Word 专报：
python scripts/deliver_prospect_docx.py output/<批次名>/report.json
```

> 自动按规模调度拉取方式：`≤ 500` 条同步翻页、`501–1,000` 条互斥分片、`> 1,000` 条自动创建异步导出任务（`690460c0` → `6909ea11`）并本地缓存防重放。

## 3. 交付物清单及用途（V3 标准）

**HTML 版式**根据本批材料选择。多渠道筛选用暖色开篇，突出各渠道检索范围、本批样本数和优先联系名单。区域客户名录用深绿开篇，以地图、城市筛选和候选名单为入口。默认打开报告视图，读者可自行切换透视地图或全屏。

**Word 版式**随业务场景确定。区域渠道与客户采用地形等高线，产业客户拓展采用晶体阵列。同一场景沿用对应的构图和配色。A4 封面文字用可编辑段落排版，禁用表格和文本框。正文表格不设可见边框，保留业务图表、数据来源和统计口径。按 `requirements.txt` 安装依赖，Pillow 用于绘制封面插图。使用 `scripts/render_report.py` 生成 Word，写出前由生成脚本校验样式和结构。

每批次默认输出三类核心成品至本地 `output/<批次名>/`（默认不再生成 `.md`、`.pdf` 与 `.xlsx`）：

| 文件名 | 用途 |
| --- | --- |
| `report.html` | 离线客户筛选报告，含本批数据图表、地图、7 维筛选、CSV 导出、快速导航与附录。关闭 JavaScript 时仍可查看正文、静态图和首批名单 |
| `潜在客户挖掘与拓展专报_<主题>.docx` | 机构级精装可编辑 Word 专项决策报告：独立 A4 场景封面（含场景插图，首页隐藏页眉页脚）、全包 `微软雅黑` + `zh-CN` 排版、次页核心 KPI 与筛选漏斗总览 + 「数据洞察」、4–5 张 2x Retina 高清内嵌图表、区域战区与多通道命中矩阵、A/B 级客群外联推进表、同业隔离与双轨风控审计、文末两个附录（「附录一：口径与边界」「附录二：指标口径与专业术语注释」），并在 `scripts/deliver_prospect_docx.py` 写出前内置强制执行 **`audit_docx_quality` 检查项** |
| `report.json` | 原始结构化报告数据（完整保留 `subject`、`caliber`、`core_analysis`、`quality_report` 及全量候选明细，供程序化对接与离线重渲染） |
| `ai_review_pack.json` / `targeting_brief.json` | 内部流程文件：含 `source_sha256`、`available_evidence_fields` 与 `stage5_replay.command` 的核查证据包与筛选策略快照 |
| `.state/prospect-queries.sqlite3` | 本地批次查询账本（幂等缓存、`max_calls` 上限与 `billing_unknown` 隔离锁定） |

## 4. 数据口径与边界

- **样本范围**：分别核对市场筛查规模、本批纳入分析、筛后直客候选和优先联系名单。各渠道可能查到同一家企业，各渠道统计分别阅读。地图标记取可定位的记录，按城市筛选可查看对应企业。进入优先名单只表示联系顺序，画像和公开动态的核查数量在名单中分别列出。
- **HTML 验收**：用同一份冻结报告复编，核对开篇家数和渠道或城市入口。验证筛选、企业详情和导出与当前名单一致。断网或关闭 JavaScript 后检查静态图和首批名单，另检查窄屏及 A4 打印预览。
- **客观事实边界**：工商照面、高筛条件与公开记录仅反映企业客观经营特征，严禁编造购买意向、成交概率或不存在的证据（`scripts/ai_judgments.py` 强制校验 `evidence_boundary_violation`）。
- **公开动态分列**：联网检索到的企业官网、产线或扩产动态必须附合法 `http(s)` 来源 URL 与观测日期，与结构化工商数据分列呈现。
- **业务中文交付**：所有面向读者的 HTML 与 Word 正文严禁出现底层工程词、过程性清洗流水账、内部组号或参数词（如 `MCP`、`*-skill`、`G1_core_scene`、`T_*`、`anchor_weighted`、`filter_tagged`、`recall_only`、`无规模资本门槛`，由 `b2b_copy_violation` 交付检查）。
- **风险时效分层风控**：`scripts/risk_time_split.py` 对 `standard`/`deep` 补全的重点客户自动切分「当前存续/近12个月高危红线」（当前失信/限高/仍在列经营异常/近12月新增被执行 → 自动剔除）与「历史已结/已移出风险」（>12个月或已移出经营异常 → 保护性保留不误杀，并在看板与 Word 专报明晰标注）。
- **交付前校验**：确认 `validate_config.py --allow-placeholders` 通过、`budget_capped` 为 `false`、`report.html` 零外部 CDN / 零 JS 报错 / 零空表壳；Word 专报由 `scripts/deliver_prospect_docx.py` 内置执行 **`audit_docx_quality` 检查项**（独立 A4 场景封面、封面无页眉页脚、全包 `微软雅黑` + `zh-CN`、「数据洞察」、高清配图 `≥2` 张、完整业务表 `≥5` 张、文末两个附录、零工程词及零已退役格式引用）。

## 5. 运行依赖与配置说明

- **运行环境**：Python 3.10+（含 `python-docx>=1.1.0`）、Node.js（预渲染离线 SVG 与 2D 中国地图）及经 `python scripts/install_charts.py` 校验的本地 ECharts 5.5.0；Word 专报高清图谱栅格化优先使用 Playwright Chromium（自动回退 `cairosvg`），封面插图使用 Pillow。
- **服务配置**：远程 Streamable HTTP 模式配置专属环境变量 `PROSPECT_MINING_MCP_URL`（非本机 loopback 须为 HTTPS）与 `PROSPECT_MINING_MCP_TOKEN`（至少 32 位非空白可打印 ASCII）；本地开发未设 URL 时自动通过 stdio 拉起 `prospect-mining-mcp-server`。
- **凭证安全**：令牌仅保存在受控环境变量或客户端密钥设置中，切勿提交到 Git 仓库、写入 URL 或输出到日志中。

更多细节见：[执行手册与 JSON 模板](references/host-agent-playbook.md) · [236 字段高筛 DSL 指南](references/advanced-filter-dsl.md) · [236 字段用法手册](references/filter-fields-236.md) · [29 产品接口映射](references/api-reference.md) · [V3 HTML + Word + JSON 报告输出规范](references/report-output.md)。

## 无数据早退约定

- 若实时查询在当前业务维度全库 0 命中（含主体未匹配或组合条件交集为空），脚本将**直接终止报告生成**（不产出空壳 HTML/Word/JSON），输出结构化 `status="no_data"` 提示并以退出码 `2` 结束。
- 遇到退出码 `2` 时，请直接向用户说明无法分析的原因与排查建议（核对工商全称、放宽区域或高筛条件组合），严禁编造数据或强行生成空报告。

## 报告写法

说明客户入选依据、与目标条件的差异和首次联系时要核对的问题。匹配得分仅用于排列联系顺序。

标题直接写所查事项。正文先列事实与统计范围，再写判断或待核实的材料。保留原始名称和披露精度，避免用颜色代替具体建议。
