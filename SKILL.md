---
name: prospect-mining-skill
description: 当用户要求“潜在客户挖掘”“精准获客”“根据业务/产品找客户”“高级筛选拉潜客名单”“导出潜客 Excel 表格”“结合存量客户画像扩量”“产业链下游找客户”或“按行业/区域/资质/招投标/招聘信号挖掘目标企业”时使用。先做联网行业速研与紧凑需求调研明确目标方向（支持全量导出并在作战大屏按规模/注册资本动态分层筛选），再编译旷湖 236 字段多高筛条件组组合查询与全池集合打标（以低成本高筛交集组批量标定资质/属性/规模/注资分档，严控单企明细费用），完成预览确认与全量/分层导出、去重排险、AI 逐企语义甄别与 Top N 联网动态核验，通过零新增调用缓存复放，交付全中文 B2B 话术的 6-Sheet Excel 工作簿与默认全屏磨砂 HUD 透视作战大屏 HTML（支持 7 维动态筛选、5 套配色主题一键切换与报告吸顶导航）。
---

# 潜在客户挖掘（prospect-mining-skill）

将**前置需求调研定方向 + 联网行业研究 + 旷湖 236 字段多高筛组合查询 + AI 逐企商业研判**融为一体，帮助 B2B 团队精准挖掘可立即投入拓客的潜在客户清单与可交互作战大屏。完整 JSON 模板、话术示范与复放细节参见 [宿主 Agent 执行手册](references/host-agent-playbook.md)。

## 核心原则

1. **先调研定方向，再动手挖名单（绝不盲筛）**：用户首轮描述通常偏宽泛（缺少体量偏好、切入场景或渠道/直客区分）。**严禁拿到一句话就直接发起真实查数**；必须先做 1 轮联网快速初研，提出清晰默认假设，并用一张**一屏可答的紧凑调研确认卡**与用户一次收敛方向后，再生成多高筛策略并执行。
2. **宿主大模型能力深度协同**：不依赖额外第三方 LLM API Key；在行业词库构建、预览去噪、逐企推荐原因与痛点契合分析、Top N 联网动态核验与下轮扩量策略五个环节充分发挥宿主大模型与联网搜索能力，所有语义产出必须经 `scripts/ai_judgments.py` 确定性门禁校验。
3. **证据诚实与边界纪律**：旷湖返回结果均为工商当前快照或历史公开事实；**严禁编造购买意向、成交概率、成单率或虚构不存在的证据**。联网公开动态信息必须附 `http(s)` 来源 URL 与观测日期，与旷湖结构化数据严格分列。
4. **账本幂等与零重发保护**：所有 `--live` 上游调用经 `output/<批次>/.state/prospect-queries.sqlite3` 持久化记账；同批次缓存命中零重复调用，遇到 `billing_unknown` 立即锁定禁止自动重发；默认不查联系方式，仅在用户明确要求时通过 `--include-contacts` 开启。
5. **高筛条件组集合打标优先（严控单企明细费用）**：面对中大型或超大名单（数百至数万家），**禁止默认对全池逐企调用高额单企明细接口**（`enterprise_base`/`tags`/`metrics`/`anomalies`）；默认启用 `--tag-by-filter auto` 通过 **主池交集高筛条件组（`G1 ∩ TagCondition`）** 以极少量集合查询（叠加零调用约束继承、空集 1 次快跳、全池 1 次短接与 `>1,000` 自动异步导出）批量完成全池资质、生产/ToB 属性、规模分档与注册资本分档打标，仅对 Top K（默认 50）按需做单企深度补全；超大名单可直接采用 `--tag-by-filter always --enrich-top 0 --enrich-depth none` 实现 **0 次单企明细调用**。
6. **全量可见 + 大屏动态筛选 + B2B 商业中文交付纪律**：当用户需要查看完整市场格局或在大屏自由按规模/注册资本下钻时，不提前拦截企业规模与注册资本，改由高筛集合打标与 `report.html` 的 **7 维动态筛选工作台**实时分层；所有交付 Excel、HTML、Markdown 与报告摘要必须严格采用 B2B 商业中文表述，严禁露出 `G1_core_scene`～`G_neg_peer_diff`、`T_*`、`anchor_weighted`、`weighted_overlap`、`filter_tagged`、`recall_only`、`UTC`、`无规模资本门槛` 等内部工程字样（`ai_judgments.py` 已内置 `b2b_copy_violation` 硬门禁）。

## 六阶段标准执行流程

### 阶段 0：联网速研 + 紧凑需求调研定方向（零上游查数！）

收到用户需求后，先检查用户已提供的信息，**绝不重复追问已知项**；若存在关键方向未明确，先结合 **1 轮联网搜索** 摸清该业务的产业链位置、典型下游场景与常见同行噪声，随后向用户输出一张**带推荐默认项的一屏调研确认卡**（用户一句话确认或微调即可进入阶段 1）：

1. **产品定位与优先场景**：我初步理解贵司产品主攻 `【A场景 / B场景】`，这批优先聚焦哪 1–2 个细分应用场景？核心解决什么痛点？
2. **目标客户体量与区域**：是否需要先行设定企业规模/注册资本范围（如仅看大型龙头或中小厂），还是**先覆盖全区域制造企业池，待生成作战地图后再在大屏按规模与注资动态分层筛选**？重点锁定哪些省市？
3. **期望挖掘的商业角色**：只要**终端直客工厂/使用方**，还是同时纳入**设备集成商/OEM配套伙伴**或**区域经销代理商**？
4. **标杆参考与排除清单**：是否有 **2–3 家已成交标杆客户名**、存量客户画像 `report.json`（`--profile-report`）或已合作老客/竞品排除名单（`--exclude-file`）？
5. **本批交付规模与增强项**：默认建议预览确认后采用「**全池导出上地图与 Excel + Top 50 交叉高优深度补全**」；是否需要显式开启公开联系方式查询（`--include-contacts`）？

将用户确认的方向结论结构化写入 `targeting-brief.json` 的 `discovery_context`（`value_proposition`、`priority_scenarios`、`target_size_preference`、`exclude_giants`、`typical_decision_depts`、`benchmark_customers`、`deal_size_band`）。若选择全量上屏动态分层，`constraints` 中保留 `"min_scale_staff": null`、`"max_scale_staff": null`、`"min_reg_capital_wan": null`，`target_size_preference` 写为专业 B2B 表述（如 `全景覆盖目标区域大中小型制造企业（支持在作战大屏按规模与注册资本动态分层筛选）`，严禁写 `无规模资本门槛`）。

### 阶段 1：词库细化与多高筛条件设计

结合阶段 0 确认的方向与联网行业研究，在 `targeting-brief.json` 中完善多维正反向词库：
- `business_keywords`：目标客户主营产品、产线工艺与场景词（避开把同行产品词混作客户词）
- `bidding_keywords` / `recruiting_keywords` / `patent_keywords` / `cert_types` / `std_keywords` / `fair_keywords`：跨维交叉验证信号
- `exclude_signals.name_or_business_nin`（通用排噪词）与 `peer_exclude_keywords`（同行差集排噪词）
- `web_research_notes`：留存行业研究参考链接

### 阶段 2：编译 236 字段多高筛组合 + 预览分析后强制确认关口

1. 先离线编译并检查 **6 组多高筛组合计划**（核心行业锚点 + 招标甲方 + 扩产招聘 + 资质专利 + 官网展商 + 同行差集排噪，全部按实测 PaaS `690dcb1b` 规则自动避开 2010 受限字段与 `must_not`/`correlation_dimension` 静默陷阱，详见 [references/advanced-filter-dsl.md](references/advanced-filter-dsl.md) 与 [references/filter-fields-236.md](references/filter-fields-236.md)）：
   ```sh
   python scripts/compose_report.py --run <批次名> --targeting-brief <brief.json> --composite-mode anchor_weighted --preview
   ```
2. 执行轻量实时预览（每条件组仅 1 次查询，自动返回各组命中总量、首页交叉样本与带预算估算的 **`confirmation_card`**）：
   ```sh
   python scripts/compose_report.py --run <批次名> --targeting-brief <brief.json> --tier balanced --composite-mode anchor_weighted --preview --live
   ```
3. **【强制用户确认关口 — 禁止跳过！】** 拿到 `preview_result.json` 后，**必须先停下来**向用户完整呈现分析研判摘要（各信号通道全库命中量、首页样本信噪比、跨通道重叠度）并**明确请用户确认以下两件事**，再决定是否启动全量拉取与大屏/Excel 生成：
   - **① 是否修改筛选条件**：是否需要收窄或放宽省市区域、国标行业、人员规模上下限（`--min-staff`/`--max-staff`）、注册资本（`--min-capital`，单位：**万元**）、核心关键词或同行排除词？
- **② 是否全量导出生成作战地图与交付全量 Excel**（透明列明调用次数预算，绝不擅自只拉几个样本充当全量交付，也绝不未经确认消耗大量额度）：
     - **方案 A（推荐 · 高筛集合打标 + Top 50 深度补全）**：`--composite-mode anchor_weighted --export-all --tag-by-filter auto --enrich-top 50 --enrich-depth standard --no-aux-channels`（保留主画像 100% 全量主体进入**作战地图 HTML + 全量 Excel**，`> 1,000` 家自动走 `690460c0` 创建任务 → `6909ea11` 获取名单轮询导出进度并下载清单；先用高筛条件组集合为全池廉价贴齐资质/属性/规模/注资标签，再将单企 4 项深度补全 + AI/联网研判集中于交叉排名前 50 家高优主体）
     - **方案 B（超大名单极致省钱 · 纯高筛集合打标 0 单企明细调用）**：`--composite-mode anchor_weighted --export-all --tag-by-filter always --enrich-top 0 --enrich-depth none --no-aux-channels`（**0 次单企明细调用**，仍依靠高筛集合打标完成全池资质、生产/ToB、规模与注资分档，支持大屏 7 维筛选与 6-Sheet Excel 分类交付）
     - **方案 C（全量照面精准落点 / 可加 `--async-export`）**：`--composite-mode anchor_weighted --export-all --tag-by-filter auto --enrich-depth base_only --enrich-top -1 --no-aux-channels`（全量拉取 + 全量调取工商照面精准省市/行业/资本，按企计费，适合中小体量；`≤ 1,000` 家想走异步导出可加 `--async-export`）
     - **方案 D（小规模抽样试跑）**：`--max-leads 100 --enrich-depth standard`（仅取前 100 家深度核验，待验证后再全量导出）

### 阶段 3：按用户确认的方案执行导出、去重排险与集合打标/分层补全

```sh
# 示例：按用户确认的「方案 A 高筛集合全池打标 + Top 50 深度补全」执行（按需显式设置 --max-calls）
python scripts/compose_report.py \
  --run <批次名> \
  --targeting-brief output/<批次名>/targeting_brief.json \
  --tier balanced \
  --composite-mode anchor_weighted \
  --no-aux-channels \
  --export-all --tag-by-filter auto --enrich-top 50 --enrich-depth standard \
  --max-calls 600 --live
```

自动完成全量召回（`≤ 500` 同步翻页、`501–1,000` 互斥分片、`> 1,000` 至 `100,000` 自动走 `690460c0` 创建任务 → `6909ea11` 获取名单查询导出进度 → 下载清单并本地持久化防重放）、老客/异常剔除、Top K 单企深度补全与全池高筛集合打标（支持 `custom_tag_groups` 与 `--tag-profile`），并输出带 `source_sha256` 与 `stage5_replay.command` 的 `output/<批次名>/ai_review_pack.json`。

### 阶段 4：宿主大模型逐企高价值研判 + Top N 联网动态核验

按 [宿主 Agent 执行手册](references/host-agent-playbook.md) 的 JSON 模板完成三份语义产物（均须通过 `scripts/ai_judgments.py` 门禁）：
1. 读取 `output/<批次名>/ai_review_pack.json`，紧扣 `discovery_context` 与每家企业真实证据输出 `output/<批次名>/ai-judgments.json`：
   - 原样携带 `source_sha256`；每条含 `candidate_id`、`priority`（`P0`–`P3`）、`tier`（`A`–`D`）、`commercial_role`（五选一，注意枚举值仅写在此字段内）、`ai_business_summary`、`match_reason`、`scenario_pain_fit`、`target_department`、`active_signals_summary`、`first_call_questions`、`watchouts`、`evidence_fields`（仅引用 `available_evidence_fields` 中真实存在的字段）。
2. 对 Top 10–20 家 A 级潜客执行**联网搜索**，核验当前官网产线、扩产/投产/融资动态，写入 `web-intel.json`（必须附合法 `http(s)` URL 与 `observed_date`）。
3. 撰写 `executive-brief.json` 总结本批市场池与下轮扩量策略。
   - **双门禁红线**：严禁编造购买意向/成交概率（`evidence_boundary_violation`）；所有客户可见正文严禁出现 `无规模资本门槛`、`不设规模门槛`、`不限制人员规模`、`anchor_weighted`、`weighted_overlap`、`filter_tagged`、`recall_only`、`G1_core_scene`～`G_neg_peer_diff`、`T_*`、`prospect-mining-mcp-server` 等内部术语（`b2b_copy_violation`）。

### 阶段 5：同参零新增调用缓存复放 + 交付自检

写完阶段 4 文件后，**切勿删减参数或漏写 `--no-aux-channels` / `--composite-mode` / `--tag-by-filter`**，直接复制并执行 `output/<批次名>/ai_review_pack.json` 中自动生成的 `stage5_replay.command`（已精准还原阶段 3 全部参数并将 `--max-calls` 锁定为当前账本已调用总数），确保 100% 命中 SQLite 缓存、**0 新增上游查数**且 `source_sha256` 严格一致：

```sh
# 从 ai_review_pack.json 读取并执行 stage5_replay.command（示例：参数须与阶段 3 完全一致）
python scripts/compose_report.py \
  --run <批次名> \
  --targeting-brief output/<批次名>/targeting_brief.json \
  --tier balanced --composite-mode anchor_weighted --no-aux-channels \
  --export-all --tag-by-filter auto --enrich-top 50 --enrich-depth standard --max-calls <已调用总数> \
  --ai-judgments output/<批次名>/ai-judgments.json \
  --web-intel output/<批次名>/web-intel.json \
  --executive-brief output/<批次名>/executive-brief.json \
  --live
```

**交付前必检 5 项清单**：
1. 确认 `validate_config.py --allow-placeholders` 返回 `ok: true`；阶段 5 返回 `"budget_capped": false`，且 `.state/prospect-queries.sqlite3` 行数与阶段 3 一致。
2. 用 `officecli validate output/<批次名>/潜在客户挖掘清单_<批次名>.xlsx`（或 `openpyxl`）校验 6 个工作表合规且无报错。
3. 确认 6-Sheet Excel、HTML、Markdown 全面使用业务中文口径，0 内部字段编码/参数词泄露。
4. 确认 `report.html` 零外部 CDN、保留 5 张离线静态 `<svg>` 图表，默认全屏磨砂透明 HUD 作战大屏（无突兀外层滚动条）、支持 7 维筛选与 CSV 导出、支持「纯净大屏 / 缩小为报告视图」、报告视图配备底部滚动可见的吸顶导航与 `↑ 顶部` 跳转，以及 5 套内置配色风格一键切换。
5. 向用户汇总全部交付文件路径及核心量化摘要。

更多细节见：[宿主 Agent 执行手册与 JSON 模板](references/host-agent-playbook.md) · [高筛 DSL 与多高筛组合指南](references/advanced-filter-dsl.md) · [236 字段全量用法手册](references/filter-fields-236.md) · [30 产品接口映射](references/api-reference.md) · [Excel 与报告输出规范](references/report-output.md)。
