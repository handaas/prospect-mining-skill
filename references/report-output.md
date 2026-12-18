# V3 报告输出契约：HTML 交互看板 / 机构级 Word（`.docx`）/ 冻结 JSON

本文件说明 `prospect-mining-skill` 在 V3 标准下的默认交付物契约：**离线交互式区域分布地图看板 HTML（`report.html`）+ 机构级精装 Word 专项决策报告（`潜在客户挖掘与拓展专报_<主题>.docx`）+ 结构化报告数据（`report.json`）**。

> V3 标准下默认不再产出独立 `.xlsx` 工作簿、`.md` 速报与 `.pdf` 导出；筛选后的潜客名单可在 `report.html` 7 维筛选工作台一键导出 UTF-8 BOM CSV，全量结构化候选池与筛选口径完整留存在同目录 `report.json` 中。

## 一、离线交互式潜客作战大屏 HTML（`report.html`）

- **严格静态图优先**：基于内置 `assets/china-geo.json` + 本地 ECharts 5.5.0 在构建期由 Node.js 预渲染全部 5 张静态矢量 `<svg>` 图表（含中国/战区作战地图），断网、禁用 JS 或浏览器原生 `@media print` 打印时仍完整保留静态 SVG 与默认详情卡。
- **默认全屏地图 + 悬浮工作台（支持缩小为报告视图、吸顶导航与多风格配色切换）**：页面加载后默认以 `100vw × 100vh` 全屏铺开 **客户分布地图**，并将顶栏控制条、KPI 指标带、7 维筛选工作台、左侧漏斗图翼栏、右侧客户队列/详情翼栏与底部战区筹码条作为磨砂半透明 HUD 浮窗环绕呈现；支持右上角/顶部一键收起任意浮窗或开启「纯净大屏」，并可随时点击 **`缩小为报告视图`**（或按 `Esc`）切回三栏滚动报告 + 全量分页列表视图。报告视图配备「数据洞察」、**固定吸顶导航栏**（随滚动高亮当前章节、提供 **`↑ 顶部`** 与 **全屏 HUD 大屏** 切换）与展开式文末的两个附录；顶栏内置 **5 套配色风格一键切换**（`hud-obsidian` 暗夜战术橙 / `cyber-cyan` 深空星际蓝 / `emerald-radar` 翡翠雷达绿 / `royal-gold` 鎏金商务紫 / `porcelain-light` 晴空研报白）。
- **客户分布地图（Canvas 2D + CSS 3D，零 WebGL 与零外链 CDN）**：底图叠加周边国家（`assets/asia-hud-geo.json`，Natural Earth 公共领域数据）、省界与国界双描边及南海诸岛；支持拖拽平移、滚轮缩放、右键调整倾角与旋转、点击光圈/标签锁定城市、双击复位，以及 **HUD 透视 / 2D 平面**、**战区聚焦 / 全国态势**、**重置视角**切换。
- **7 维潜客动态筛选工作台与 CSV 导出**：支持按**企业规模**（大型/中型/小微/未补全）、**注册资本区间**（≥1亿 / 5000万–1亿 / 1000万–5000万 / <1000万）、**国标行业**、**资质荣誉标签**、**商业角色**、**高筛交叉组数**、**字段补全深度**与关键词实时联合过滤；任意条件变动同步重绘地图光圈/省份热力、2D 信标、右侧重点攻坚队列与 50 条/页全量列表，支持**重置筛选**及一键**导出筛选 CSV**（UTF-8 BOM）。
- **全量与分层口径透明**：启用 `--export-all` 时，主组全量命中企业全部进入区域分布地图看板与 `report.json`；其中排序前 `--enrich-top` 家经过单企工商照面/标签/指标/异常/诉讼深度补全，其余全量池保留主体通过高筛集合打标自动落点至城市信标并在口径边界中透明披露；圈定规模超过 `1,000` 家时自动触发异步导出拉取全字段基础池。

## 二、机构级精装 Word 专报（`潜在客户挖掘与拓展专报_<主题>.docx`）与交付检查

Word 专报由 `scripts/deliver_prospect_docx.py`（`build_prospect_docx`）从同目录 `report.json` 编译，严格遵循 V3 精装排版标准并内置质量检查：

- **独立 A4 封面**：第 1 页场景封面（含场景插图）并隐藏封面页眉页脚，标题做完整中文截断保护，绝不出现半词断行。
- **全包中文排版规范**：强制统一整包文档、`styles.xml`、`theme`、`fontTable`、页眉页脚与全部 run 为 `微软雅黑` 及 `w:lang eastAsia="zh-CN"`。
- **正文结构**：第 2 页呈现核心 KPI 与筛选漏斗总览 + 顶部「数据洞察」（原生 `RGBColor` 语义分段），正文依次嵌入 4–5 张 2x Retina 浅色高清图谱、各地区和渠道的企业数量、A/B 级核心客群外联推进表、疑似同行与渠道隔离表及当前/历史双轨风控核验表。
- **文末的两个附录**：固定仅保留「附录一：口径与边界」与「附录二：指标口径与专业术语注释」，严禁混入过程性清洗流水账。
- **内置 `audit_docx_quality` 交付检查**：`deliver_prospect_docx.py` 在写出目标 `.docx` 后立即调用 `report_layout_flow.audit_docx_quality(target, has_xlsx=False, has_html=True)` 逐项强制校验独立 A4 场景封面、封面无页眉页脚、全包 `微软雅黑` + `zh-CN`、内嵌高清图谱数量、「数据洞察」、无冗余执行摘要、连续中文编号章节、文末的两个附录、零空值占位/原始键值/工程词与零已退役格式引用；校验不通过即刻报错中止。

## 三、统一结构化报告数据（`report.json`）

- 遵循仓库统一顶层结构（`report_type`、`title`、`subject`、`abstract`、`summary`、`executive_summary`、`metrics`、`caliber`、`core_analysis`、`representative_records`、`insights`、`data_source`），完整保留全量候选明细、多通道归因、排除/隔离对账与筛选口径，供程序对接与 `scripts/render_report.py` / `scripts/deliver_prospect_docx.py` 离线重渲染。
- `data_source.quality_report` 记录 6 大板块填充率（`total_sections`、`populated_sections`、`empty_sections`、`coverage_pct`）。
- 空值纪律：`"-"` 表示字段缺失，`0` 表示真实为零，空章节自动隐藏不渲染空壳。

## 四、AI 语义复核与联网核验检查（`scripts/ai_judgments.py`）

- `ai-judgments.json` 必须校验 `source_sha256`、`candidate_id`、`priority`（`P0/P1/P2/P3`）、`tier`（`A/B/C/D`）、`commercial_role` 与 `evidence_fields` 真实存在性。
- 严格拦截“已确认采购意向”“成交概率”“高意向买家”等未经核实的断语（覆盖 `ai_business_summary`、`match_reason`、`scenario_pain_fit`、`active_signals_summary`、`watchouts`、`first_call_questions` 全部文本字段）。
- `web-intel.json` 每条必须提供合法 `http(s)` 来源 URL 与 `YYYY-MM-DD` 格式的 `observed_date`。
- 未提供 `--ai-judgments` 时自动回退为确定性规则初筛并明确标注 `semantic_review.status = pending`。

## 五、跨 Agent 中文口径与 B2B 商业文案契约

- **全域中文业务映射**：`common.py` 内建策略档位（`precision`/`balanced`/`broad`）、组合模式（`anchor_weighted` 等）、信号组（`G1_core_scene`～`G_neg_peer_diff`）、补全深度（`recall_only`/`standard` 等）、产品名称（含 `dry_run_synthetic_sample`）与账本统计（`累计查询 … 次`）的中文映射，确保 HTML 看板、Word 专报、高清图谱与作战地图零内部编码暴露。
- **B2B 商业文案检查（`b2b_copy_violation`）**：`scripts/ai_judgments.py` 对语义研判、联网核验与执行摘要文本执行确定性扫描，禁止直接输出 `无规模资本门槛`、`不设规模门槛`、`不限制人员规模`、`主组当前快照总量`、`G1_core_scene`～`G_neg_peer_diff`、`anchor_weighted`、`weighted_overlap`、`recall_only`、`prospect-mining-mcp-server` 等内部术语。
- **无数据早退检查**：实时检索全库 0 命中时中止报告生成并输出 `status="no_data"`（退出码 `2`），不产出空壳 HTML / Word / JSON。
