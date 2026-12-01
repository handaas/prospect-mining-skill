# 宿主 Agent 端到端执行手册与 JSON 模板

本手册用于确保任意接入 `$prospect-mining-skill` 的 Agent（无论跨会话还是跨模型）都能稳定复现高质量交付：精准调研定方向 → 预览确认不越权 → 全量上作战大屏与 6-Sheet 中文 Excel → 高价值 AI 研判与零新增调用缓存复放 → 多主题/吸顶导航报告交付。

---

## 一、前置调研与「全量上屏 + 动态筛选」范式

### 何时不提前设规模/资本门槛

- 若用户未要求只看某类体量，或明确表示「先看全库匹配、规模与注册资本在大屏再按需筛选」，请在 `targeting-brief.json` 的 `constraints` 中保留 `"min_reg_capital_wan": null`、`"min_scale_staff": null`、`"max_scale_staff": null`。
- 全库企业进入 HTML 后，用户可直接在顶部的 **7 维潜客分层筛选工作台**实时按企业规模、注册资本区间、国标行业、企业资质、商业角色、商机信号强度与画像完整度动态下钻并导出筛选 CSV。

### B2B 商业文案红线（硬门禁）

面向用户、写入 `targeting_brief.json` / `ai-judgments.json` / `web-intel.json` / `executive-brief.json` 可见文本，以及输出到总结回复时，**严禁出现内部工程代码或查询参数直译词**（已由 `scripts/ai_judgments.py` 确定性拦截并抛出 `b2b_copy_violation`）：

| 场景 | ✅ 推荐 B2B 商业表达 | ❌ 禁止出现（将触发门禁报错） |
| --- | --- | --- |
| 客群定位 | `全景覆盖珠三角大中小型锂电及储能制造企业（支持在作战大屏按规模与注册资本动态分层筛选）` | `无规模资本门槛` / `不设规模门槛` / `不限制人员规模` |
| 组合模式 | `主画像全量覆盖 + 多维信号分层` | `anchor_weighted` / `weighted_overlap` / `anchor_intersection` |
| 信号来源 | `核心行业与主营业务` / `招标采购甲方` / `扩产岗位招聘` / `资质专利门槛` / `官网展商活跃` | `G1_core_scene` / `G2_bidding_buyer` ～ `G_neg_peer_diff`、`T_*` |
| 补全深度 | `深度画像` / `高筛集合打标` / `工商照面核验` / `基础名录覆盖` | `filter_tagged` / `recall_only` |
| 池总量描述 | `目标市场池全库匹配` | `主组当前快照总量` |

### `targeting_brief.json` 标准模板

```json
{
  "schema_version": "2.0",
  "user_business": "为目标区域【行业/工艺】制造工厂提供【产品/解决方案】",
  "target_roles": ["target_end_user"],
  "regions": ["广东省,深圳市", "广东省,东莞市"],
  "exclude_regions": [],
  "industries": ["制造业/专用设备制造业"],
  "exclude_industries": [],
  "include_signals": {
    "business_keywords": ["核心下游产品词1", "核心下游产品词2"],
    "recruiting_keywords": ["产线扩招岗位词1", "工艺工程词2"],
    "bidding_keywords": ["历史采购招标标的词1", "招标项目词2"],
    "cert_types": ["ISO9001"],
    "patent_keywords": ["核心技术研发词1"],
    "std_keywords": ["相关行业标准词1"],
    "fair_keywords": ["行业核心展会词1"]
  },
  "exclude_signals": {
    "name_or_business_nin": ["贸易", "商贸", "物业", "餐饮", "劳务派遣", "租赁"],
    "peer_exclude_keywords": ["与我方完全同行的竞品产品词"],
    "exclude_roles": ["competitor_peer", "trading_shell_or_irrelevant"]
  },
  "constraints": {
    "min_reg_capital_wan": null,
    "min_scale_staff": null,
    "max_scale_staff": null,
    "require_high_tech": true,
    "only_manufacturers": true,
    "only_to_b": true
  },
  "web_research_notes": [],
  "custom_filter_groups": [],
  "tag_profile": "standard",
  "custom_tag_groups": [
    {
      "tag_id": "T_custom_medical_mfg",
      "label": "医疗器械生产许可",
      "target_field": "qualifications",
      "extra_must": [
        {"certTypeList": [{"in": [["食药资质", "医疗器械生产许可证(许可)"]]}]}
      ]
    }
  ],
  "discovery_context": {
    "confirmed": true,
    "value_proposition": "一句话说明为客户产线/业务解决的核心量化或效率价值",
    "priority_scenarios": ["优先切入场景 A", "优先切入场景 B"],
    "target_size_preference": "全景覆盖目标区域大中小型制造企业（支持在作战大屏按规模与注册资本动态分层筛选）",
    "exclude_giants": false,
    "typical_decision_depts": ["设备采购部", "工艺工程部", "品质管理部(QE)"],
    "benchmark_customers": ["参考标杆行业/客群特征"],
    "deal_size_band": "按实际情况填写客单价带"
  }
}
```

---

## 二、阶段 2 预览确认关口沟通模板

运行 `--preview --live` 拿到 `output/<批次>/preview_result.json` 后，**必须先停下来**向用户展示摘要并确认以下两项，严禁跳过确认直接导出或仅交几个预览样本：

1. **多高筛命中概况**：列出各信号通道全库匹配量、首页抽样信噪比与跨信号重叠情况（使用中文通道名）。
2. **明确确认项 1 — 是否调整筛选条件**：是否需要增减省市区域、调整国标行业、限定人员规模/注册资本，或补充排除/关键词？
3. **明确确认项 2 — 是否全量导出与预算方案**（附 `confirmation_card.delivery_options` 估算调用次数）：
   - **方案 A（推荐 · 高筛集合打标 + Top 50 深度补全）**：`--composite-mode anchor_weighted --export-all --tag-by-filter auto --enrich-top 50 --enrich-depth standard --no-aux-channels`（主池 100% 全部进入作战地图与全量 Excel；`> 1,000` 家自动走 `690460c0`→`6909ea11` 异步导出；先用高筛条件组集合廉价完成全池资质/属性/规模/注资打标，再对 Top 50 交叉高优做 4 项深度补全与 AI/联网研判）
   - **方案 B（超大名单极致省钱 · 纯高筛集合打标 0 单企明细调用）**：`--composite-mode anchor_weighted --export-all --tag-by-filter always --enrich-top 0 --enrich-depth none --no-aux-channels`（**0 次单企明细调用**，依靠高筛条件组集合全池贴齐资质、属性、规模与注资分档，同样支持大屏 7 维筛选与 Excel 分类交付）
   - **方案 C（全量照面精准落点 / 可加 `--async-export`）**：`--composite-mode anchor_weighted --export-all --tag-by-filter auto --enrich-depth base_only --enrich-top -1 --no-aux-channels`（适合中小体量；`≤ 1,000` 家如需异步可加 `--async-export`）
   - **方案 D（小规模抽样试跑）**：`--max-leads 100 --enrich-depth standard`

---

## 三、阶段 4 高价值 JSON 模板与门禁要点

生成阶段 4 文件前，先读取 `output/<批次>/ai_review_pack.json`，严格遵循以下规则：

1. **`source_sha256` 原样复制**，否则阶段 5 会被 `ai_digest_mismatch` 拒绝。
2. **`evidence_fields` 只能填该企业 `available_evidence_fields` 列表内已采集的字段名**，否则触发 `ungrounded_evidence`。
3. **严禁预测成交概率或购买意向**（如“已确认采购意向”“成交概率”“高意向买家”），否则触发 `evidence_boundary_violation`。
4. **正文严禁内部编码/参数措辞**，否则触发 `b2b_copy_violation`。
   - 注：`commercial_role` 键名的值必须使用规范枚举（`target_end_user`、`oem_odm_manufacturer`、`channel_distributor`、`competitor_peer`、`trading_shell_or_irrelevant`），门禁仅校验面向客户展示的自然语言文本字段。

### `ai-judgments.json` 模板

```json
{
  "source_sha256": "<原样复制 ai_review_pack.json 中的 source_sha256>",
  "judgments": [
    {
      "candidate_id": "C0001",
      "commercial_role": "target_end_user",
      "tier": "A",
      "priority": "P0",
      "ai_business_summary": "基于工商主营与专利信息，主营动力电池电芯与储能模组研发制造。",
      "match_reason": "同时命中核心行业主营、扩产岗位招聘与招投标采购信号，属于高度契合的目标制造企业。",
      "scenario_pain_fit": "电芯顶盖焊缝及模组外观在线全检场景直接对应我方视觉质检方案。",
      "target_department": "工艺工程部 / 品质管理部(QE) / 设备采购部",
      "active_signals_summary": "近期公开多条产线自动化招聘及电池专利公告，扩产与工艺升级节奏活跃。",
      "watchouts": "头部企业准入认证周期较长，建议先从新建模组线/研发中试线切入测试。",
      "first_call_questions": [
        "贵司目前储能模组线外观/焊缝检测环节是否已完成全自动在线替代？"
      ],
      "evidence_fields": ["name", "business_scope", "business_tags"]
    }
  ]
}
```

### `web-intel.json` 模板（Top N A 级企业联网动态核验）

```json
{
  "items": [
    {
      "candidate_id": "C0001",
      "observed_date": "2026-12-01",
      "summary": "公开报道显示该公司新建锂电储能模组二期产线启动设备招标与产能爬坡。",
      "source_urls": ["https://example.com/news/battery-line"]
    }
  ]
}
```

### `executive-brief.json` 模板

```json
{
  "headline": "珠三角动力电池与储能制造目标客户拓展分析报告",
  "summary": "面向珠三角电芯与储能模组制造场景筛选核心客户池，已完成头部高优客户深度画像与公开动态核验，支持在作战大屏按区域集群与规模维度实时分层推进。",
  "next_round_suggestions": [
    "优先对 A 级强匹配客户按深圳、东莞、惠州产业集群安排属地化拜访与首通核实。",
    "结合首轮反馈的高响应细分工艺场景，下一轮可扩展长三角（苏州/常州）同类型制造基地。"
  ]
}
```

---

## 四、阶段 3 → 阶段 5 零新增调用缓存复放纪律

**常见失误**：阶段 3 加了 `--composite-mode anchor_weighted --export-all --tag-by-filter auto --enrich-top 50 --no-aux-channels`，到阶段 5 回传 `--ai-judgments` 时漏写 `--no-aux-channels`、`--composite-mode` 或 `--tag-by-filter`，导致脚本尝试补发未缓存请求，触发 `BudgetExceededError` 或 `ai_digest_mismatch`！

**标准做法**：
1. 阶段 3 落盘的 `output/<批次>/ai_review_pack.json` 内已自动写入 `stage5_replay.command`（并在终端 JSON 输出 `stage5_replay_command`），已完整保留阶段 3 的全部开关，且将 `--max-calls` **锁定为当前账本已调用总数**。
2. 编写完 `ai-judgments.json`、`web-intel.json`、`executive-brief.json` 后，直接执行 `stage5_replay.command`（若为本地 STDIO 模式按需前置 `HANDAAS_UNIFIED_ENV=...`）。
3. 执行完确认：
   - 返回 JSON 中 `"ok": true`、`"budget_capped": false`、`"semantic_review.status"` 为 `"reviewed"` 或 `"partial"`；
   - `sqlite3 output/<批次>/.state/prospect-queries.sqlite3 "SELECT COUNT(*) FROM queries;"` 行数与阶段 3 结束时完全一致（**0 新增上游调用**）。

---

## 五、交付前自检与验收清单

向用户交付最终结果前，必须确认以下 5 项全部通过：

1. **配置与单元自检**：`python scripts/validate_config.py --allow-placeholders` 返回 `"ok": true`（Node.js、离线 ECharts、周边底图均就绪）。
2. **Excel 结构合规**：使用 `officecli validate output/<批次>/潜在客户挖掘清单_<批次>.xlsx`（或 `openpyxl` 打开）校验 6 个工作表完整性、首屏 31 列结构与数据验证下拉列表无报错。
3. **全局中文口径零泄露**：扫描 6 个 Excel Sheet、HTML、Markdown 均无 `G1_core_scene`～`G_neg_peer_diff`、`T_*`、`anchor_weighted`、`weighted_overlap`、`filter_tagged`、`recall_only`、`Web Search`、`UTC`、`total_dispatched`、`max_calls`、`DSL：`、`无规模资本门槛`、`dry_run_synthetic_sample` 等内部字样。
4. **HTML 离线双模与视觉完备性**：
   - 含 5 张离线静态 `<svg>` 图表、零外部 CDN 引用；
   - 默认以 `100vw × 100vh` 全屏磨砂半透明 HUD 作战大屏打开（无突兀外层滚动条，支持「纯净大屏」与「缩小为报告视图」）；
   - 报告视图具备底部滑动依然可见的**顶部固定吸顶导航**与 **`↑ 顶部`** 快速回顶按钮；
   - 支持 **5 套内置配色风格一键切换**（暗夜战术橙 / 深空星际蓝 / 翡翠雷达绿 / 鎏金商务紫 / 晴空研报白）。
5. **账本零新增调用**：阶段 5 重跑后 SQLite `queries` 行数与阶段 3 结束时完全一致。
