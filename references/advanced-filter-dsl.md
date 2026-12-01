# 236 字段高级筛选 DSL 与多高筛组合查询指南（实测校准版）

旷湖核心高筛引擎由 **3 个配套接口**组成：`690dcb1b9c9dc8d0ff3c40eb`（高筛条件组查看名单）、`690460c084846dd1c939abef`（高筛条件组创建任务）与 **`6909ea11766b5bfa5d338247`（高筛条件组获取名单）**，共支持 **236 个白名单字段**。全量 236 字段明细、中文含义、操作符模式、单位与实测状态覆盖统计（`84` 个 PaaS 实测可用 + `7` 个 2010 受限 + `145` 个白名单未实测）见 **[references/filter-fields-236.md](filter-fields-236.md)** 及机器可读目录 `assets/filter-field-catalog.json`。

## 1. 实测校准的 10 条铁律（基于真实 PaaS `690dcb1b` 接口）

1. **顶层必须为组合键**：必须包裹在 `{"must": [...]}` 或 `{"should": [...]}` 内；直接传扁平字段对象或顶层数组会返回 `50000 / 查询参数错误`。
2. **禁止使用 `must_not`**：PaaS `690dcb1b` 会**静默忽略 `must_not`**；所有排噪条件必须写在 `must` 内，使用 `nin`（文本/枚举）、`neq`（树型字段如 `address`/`industriesV2`/`enterpriseType`）或 `not_exist`（存在性字段）。
3. **`correlation_dimension` 在 PaaS `690dcb1b` 不起过滤作用**：实测关联维度子句会被忽略，因此必须把 `biddingRole`/`biddingAnncPubTimeList`、`recruitingPublishedTime`、`patentTypeList` 写成**同级 `must` 条件**，并配合**多高筛条件组组合查询**提升精准度。
   - **字段名差异提醒**：236 白名单顶层字段使用带 `List` 后缀的 `biddingAnncPubTimeList`、`patentTypeList`；旧探迹内部 `correlation_dimension` 中不带 `List` 后缀的 `biddingAnncPubTime`、`patentType`、`biddingAnncTitle`、`calPatentLegalStatus` 不在 236 顶层白名单内，不得直接用作高筛顶层键。
4. **`address` 省市与直辖市区县路径格式（实测校准）**：
   - **普通省份**：推荐写不带“省/自治区”的短名（如 `[["广东","深圳市"]]`）；实测带“省”与不带“省”命中总数一致（如 `["广东省","深圳市"]` 与 `["广东","深圳市"]` 在深圳在营基数下均返回 `4,417,666`），但统一短名可对齐官方模板与 `高筛维度.json`。
   - **直辖市市级**：**不得**写 `[["北京市"]]`（实测静默返回 **`0` 条**）；必须写 `[["北京"]]`（实测 `3,014,568`）或 `[["北京","北京市"]]`（实测 `3,014,524`）。
   - **直辖市区县级**：**必须写三级全路径** `[["北京","北京市","海淀区"]]`（实测 `306,872`）；跳级写二级 `[["北京","海淀区"]]` 会静默返回 **`0` 条**！`filter_compiler.py` 已内置自动补全与静态拦截。
   - **跨接口差异**：轻量高筛 `69034296`/`690367b5` 要求省份带“省/市”前缀（如 `[["广东省","深圳市"]]`），`filter_compiler.py` 会按接口自动归一化。
5. **数值、金额与比例单位规范（实测校准 + 跨接口对照）**：
   - **`690dcb1b` / `690460c0` 入参不支持 `unit` 键或带单位字符串**：实测传 `{"regCapitalRmb":[{"gte":1000,"unit":"元"}]}` 或 `{"regCapitalRmb":[{"gte":"1000万元"}]}` 均返回 **`code=50000 | 查询失败: 2007`**。所有数值字段只能传**裸数字**（`range_num`）或**裸数字字符串**（`range_str_num`），单位由接口按字段隐式固定。
   - **资本 / 营收 / 年报财务 10 字段入参实测单位均为【万元】**：
     - 工商资本与估算营收：`regCapitalRmb`（注册资本，实测 `gte:1000`=250,270、`1000..1000`=120,049、`gte:10000`=26,502）、`totalPayAmount`（实缴资本，实测 `gte:1000`=76,846）、`totalSubscriptionAmount`（认缴出资总额，实测 `gte:1000`=246,112）、`annualTurnoverAlgV2`（算法估算年营业额，字符串数值，实测 `gte:"1000"`=112,947）。
     - 工商年报财务 6 项（仅覆盖年报选择公示财务数据的企业，命中基数显著小于工商资本字段）：`totalAssets`（资产总额，深圳 `gte:1`=367,602 → `gte:1000`=14,085）、`totalLiabilities`（负债总额，`gte:1000`=3,808）、`totalOperatingIncome`（营业总收入，`gte:1`=16,492 → `gte:1000`=2,277 → `gte:10000`=1,306）、`netProfit`（净利润，`gte:1`=4,057 → `gte:1000`=146）、`profit`（利润总额，`gte:1000`=159）、`totalTax`（纳税总额，`gte:1000`=230）。
   - **非万元数值字段实测口径**：
     - `recruitingAvgWorkingSalary`（平均招聘薪资）：单位为 **元/月**（深圳 `gte:10000` 实测 `133,078` 家，切勿按万元填）。
     - `maxRatio`（最大股东持股比例）：单位为 **`%`（0–100 百分数）**，非 0–1 小数（深圳 `gte:0.5`=2,864,386、`gte:50`=2,778,782）。
   - **为什么会看到“接口自带单位 / 单位是元”——跨接口金额单位对照表**（切勿把工商照面/工厂/潜客出参的【元】直接代入高筛入参！）：

| 工具 / 产品 ID | 阶段 / 方向 | 核心字段 | 实测单位 / 口径 | 补充说明 |
| --- | --- | --- | --- | --- |
| `690dcb1b` / `690460c0`（高筛条件组） | 筛选入参 | `regCapitalRmb` 等 10 个资本/财务字段 | **万元**（裸数字，禁传 `unit`） | `annualTurnoverAlgV2` 传字符串数字 |
| `69034296` / `690367b5`（轻量高筛） | 筛选入参 | `regCapitalRmbGte/Lte`、`totalPayAmountGte/Lte` | **万元**（上限 `< 999999`） | 传 ≥999999 报 `21008`；注：部分历史工具描述误标“人民币元”，实测以网关万元口径为准 |
| `68c02fb5`（潜客搜索） | 筛选入参 vs 出参 | 入参 `regCapitalMin/Max`；出参 `regCapitalRmb` / `regCapital` | 入参 **万元**；出参 `regCapitalRmb` / `.value` 为 **元** | `regCapital.origin` 自带原始单位文本 |
| `66bf124b`（招投标搜索） | 筛选入参 | `biddingProjectMinAmount/MaxAmount` | **万元** | — |
| `66dbccbe`（工商照面）/ `66aa4eac`（工厂信息） | 补全出参 | `regCapital.value`、`payAmountCount.amount` | **元** | `66aa4eac` 显式自带 `regCapital.unit="元"`；`pipeline.py` 会统一折算展示为万元 |

6. **一维 `eq` vs 一维 `in` vs 二维树（严格区分，写错会报 400 或静默全量失效）**：
   - **一维 `eq`**（用 `in` 报 `400`，用二维 `[["..."]]` 静默返回全量）：`businessType` (`["toB"]`)、`financingSeries` (`["A轮","B轮"]`)、`biddingRole`（必须用叶节点枚举如 `["招标单位","采购人","招标人","采购单位","医院名称","比选人"]`）、`appClass`（实测 `eq:["办公"]` 命中 `2,551`，`in` 报 `400`）。
   - **一维 `in`/`nin`**（切勿用 `eq`，实测 `eq` 均报 `400`）：`enterpriseClassification` (`["生产型"]`)、`taxQualificationList` (`["一般纳税人"]`)、`patentTypeList` (`["发明授权","实用新型"]`)、`stdTypeList` (`["国家标准","行业标准"]`)、`domainHomepageLayout` (`["解决方案模块"]`)、`ecrBusinessType` (`["进出口货物收发货人"]`)、`biddingAnncTypeList` (`["招标公告","中标公告"]`)，以及全部文本关键词字段。
   - **二维 `eq`/`neq` 树**：`operStatus_v2`、`address`、`industriesV2`、`enterpriseType`。
   - **二维 `in`/`nin` 树**：`certTypeList`（如 `[["高新技术企业","高新技术企业"]]`、`[["管理体系认证","质量管理体系认证(ISO9001)"]]`、`[["科技型中小企业","科技型中小企业"]]`）、`certNameList`（`1D in` 报 `400`）、`ipOperator`、`recruitingAddress`。
   - **常见静默失效/零命中陷阱**：
     - `certTypeList` **一级分类名写错不会报错，而是静默返回全量**（如误写 `[["体系认证","质量管理体系认证(ISO9001)"]]` 返回深圳全量 `4,417,666`，正确一级分类名是 `管理体系认证`）；
     - `biddingRole` 与 `businessType` / `financingSeries` 误套二维数组 `[["..."]]` 同样**静默返回全量 `4,417,666`**；
     - `taxQualificationList: ["高新技术产业企业"]` 与 `brandProductList: ["锂电池"]` 实测返回 `0` 条（筛高企用 `certTypeList`，筛业务词用 `businessKeywords`/`desc`/`goodsNameList`）。
7. **区间支持单对象双键与离散档位**：
   - `range_num`（如 `regCapitalRmb: {"gte":1000,"lte":1000}`）、`range_date`（如 `foundTime: {"gte":"2015-01-01","lte":"2024-12-31"}`）以及 `range_str_num` 均支持单对象双键区间。
   - 两个 `range_str_num` 字段必须传**字符串形式整数**，对应离散档位如下：
     - `enterpriseScaleAlgV2`（员工规模）：`"0"`、`"50"`、`"100"`、`"300"`、`"500"`、`"1000"`、`"3000"`、`"5000"`、`"10000"`（例：`{"gte":"100","lte":"500"}`）。
     - `annualTurnoverAlgV2`（年营业额，万元）：`"1"`、`"5"`、`"10"`、`"50"`、`"100"`、`"500"`、`"1000"`、`"5000"`、`"10000"`、`"50000"`、`"100000"`。
8. **7 个 PaaS `2010` 受限字段的实测可用替代**：
   - `businessTags`（`2010`）→ 自动改用 `businessKeywords` + `desc` + `goodsNameList` + `domainKeywords`
   - `isHighTechEnterprise`（`2010`）→ 实测可用替代：`certTypeList: [{"in": [["高新技术企业", "高新技术企业"]]}]`
   - `isSpecializedAndNew` / `isSpecializedAndNewGiant` / `isGazelleEnterprise` / `isUnicornEnterprise`（`2010`）→ 高筛侧用 `certTypeList: [["科技型中小企业","科技型中小企业"]]` + `patentNumber >= 5` + `enterpriseClassification: ["生产型"]`，补全阶段用 `prospect_query_enterprise_tags`（`669e531c`）精准核验！
   - `hasHomepageVerified`（`2010`）→ 自动改用 `hasICP: [{"exist": "1"}]`
9. **默认基础清洗底座**：建议每组携带 `operStatus_v2=[["营业"]]` + `enterpriseType neq [["个体户"]]` + `hasMobile exist "1"` + `hasNotHighFreqContact exist "1"`，有效过滤吊注销、个体户与代理记账空号（若用户明确做“全区域无触达要求市场盘点”，可通过 brief 关闭可触达约束）。
10. **同步翻页 500 条深度上限 & 三档全量拉取策略（实测校准）**：
    - `690dcb1b`（高筛条件组查看名单）单次同步查询最多返回前 **500 条**（`pageSize=50`、`pageIndex=1..10`），`pageIndex=11` 会触发网关 `400/upstream_rejected`。
    - **`≤ 500` 条**：直接使用 `690dcb1b` 同步翻页拉全；
    - **`501–1,000` 条**：`pipeline.py`（`_select_filter_fetch_mode`）自动识别规模并切换 `address × industriesV2 × foundTime` 互斥分片全量拉取；
    - **`> 1,000` 条（至 `100,000` 条）**：无论全量导出或 `--max-leads > 1,000`，均由 **Skill 自动判定触发异步导出任务流**：先调 `690460c0`（高筛条件组创建任务）取得 `taskId`，再轮询 `6909ea11`（高筛条件组获取名单）查询导出进度 `status` 与下载链接 `url`，导出完成后下载全量清单解析并进入交付物生成（详见第 3 节）。

## 2. 多高筛条件组组合查询引擎（Multi-Filter Composite Query）

相比将所有条件堆进单个扁平 `should` 查询，**多高筛组合查询**从多个独立经营维度构建互补条件组（每组均自动继承顶层行业/生产型/资本护栏防跨业干扰），再通过集合代数与交叉命中加权显著提升潜客准确度：

| 条件组 ID | 角色 | 默认权重 | 核心维度与作用 |
| --- | --- | --- | --- |
| `G1_core_scene` | 正向锚点 | `2.0` | 国标行业 + `businessKeywords`/`desc`/`goodsNameList` + 规模/资本/生产型/toB + `name nin` 排噪 |
| `G2_bidding_buyer` | 正向信号 | `2.5` | `biddingAnncTitleList` + 一维 `biddingRole eq` 招标甲方 + `biddingAnncPubTimeList` 近期招标（直锁历史真实采购甲方） |
| `G3_hiring_expansion` | 正向信号 | `2.0` | `recruitingName`/`recruitingDesc` + `recruitingPublishedTime`（捕获近期扩产建团队企业） |
| `G4_tech_cert_patent` | 正向信号 | `2.0` | `certTypeList`（高企/ISO9001/医疗器械等）+ `patentNameList`/`patentTypeList` + `stdTitleList`/`licenseContent` |
| `G5_digital_fair` | 正向信号 | `1.5` | `domainTitle`/`icpHomepageContent`/`prmtKeys`/`fairName` + `businessType`/`ecrBusinessType` |
| `G_neg_peer_diff` | 差集排噪 | `-3.0` | 独立召回强同行/竞品特征主体，与正向池做差集自动隔离至 Sheet 3 |

支持 **5 种组合模式**（`--composite-mode`）：
- `anchor_weighted`（全量导出 `--export-all` 首选推荐）：保留主画像 `G1_core_scene` 全量合格企业，同时叠加 `G2`～`G5` 多维商机信号计分排序，确保作战地图与全量 Excel 100% 完整交付且高匹配企业置顶补全。
- `weighted_overlap`（默认精选）：合并全部正向高筛组并按命中独立高筛组数与加权分降序排位，多组交叉命中企业优先补全与晋升 A 级。
- `anchor_intersection`（高精度严选）：**必须同时命中核心锚点 `G1_core_scene` 且至少命中 `min_group_hits`（默认 2）个独立高筛组**，彻底过滤跨行业噪声。
- `intersection`：保留任意命中 `≥ min_group_hits` 个独立正向高筛组的企业。
- `union`：全量并集拓量，同时保留每家企业的命中组标签与计数供 Excel 筛选。

## 3. 大批量名单异步导出全流程（由 Skill 自动识别高筛圈定规模触发）

`scripts/pipeline.py` 通过 `_select_filter_fetch_mode` 根据高筛组实测命中总量（`total`）与本批所需数量（`--export-all` 或 `--max-leads`）**自动决定**是否走异步导出流程，无需用户或调用方手动判断或单独在提问中指定 `create_task` / `task_result`：

### 三档拉取自动分流阈值

| 圈定拉取规模 | 自动决策策略 | 涉及接口 | 上限说明 |
| --- | --- | --- | --- |
| `≤ 500` 家 | 同步分页直拉（`sync_paged`） | `690dcb1b`（`pageSize=50`） | 单次同步深度上限 `500` |
| `501–1,000` 家 | 互斥分片全量拉取（`sharded_sync`） | `690dcb1b` 多分片 | 按省市/行业/成立时间拆分 |
| `> 1,000` 家（至 `100,000`） | **Skill 自动切换异步导出任务流**（异常时自动分片兜底） | **`690460c0` → `6909ea11` → 下载清单** | 单次异步导出上限 `100,000` 条 |

### 异步导出三步闭环（已内置于 `_run_async_filter_export`）

1. **第 1 步 · 提交任务：`prospect_query_advanced_filter_create_task`（`690460c084846dd1c939abef` · 高筛条件组创建任务）**
   - 入参：`{"filter": <236字段DSL JSON>, "maxCount": min(pool_total, 100000)}`（与 `690dcb1b` 共用同一份 `allow_fields` 白名单和 DSL 语法）。
   - 返回：`taskId`。若未能取得 `taskId` 或未开通异步接口权限，系统记录失败状态并自动切换 `address × industriesV2 × foundTime` 互斥分片拉取兜底。
2. **第 2 步 · 轮询进度：`prospect_query_advanced_filter_task_result`（`6909ea11766b5bfa5d338247` · 高筛条件组获取名单）**
   - 入参：`{"taskId": "<taskId>"}`。
   - 返回：`status`（任务当前状态/进度，如处理中或完成）与 `url`（导出清单下载地址）。
   - `_run_async_filter_export` 默认按每 `3.0` 秒轮询 1 次、最多 `20` 次（总窗口约 `60` 秒；每次轮询通过账本 `bypass_cache` 获取实时进度），拿到非空 `url` 或终态失败标识（`FAIL`/`ERROR`/`CANCEL` 等）立即停止轮询。
3. **第 3 步 · 下载解析与本地防重放缓存**
   - 自动下载 `url` 指向的导出清单（兼容 JSON、CSV/TSV、XLSX 与 ZIP 压缩包），提取企业 ID、企业名称与统一社会信用代码后全量并入多维排序、去重排险与 Top K 单企深度补全流程。
   - **本地持久化与阶段 5 零调用复放**：下载解析后的记录自动持久化至 `output/<批次>/.state/async_exports/<taskId>_rows.json`；阶段 5 重跑注入 AI 语义与联网核验时，`QueryLedger.list_succeeded` 直接命中历史终态结果并加载本地清单缓存，**既不重复轮询 `6909ea11`，也不再依赖可能过期的外部下载链接（0 新增调用、0 网络依赖）**。
   - 终端 JSON 返回 `async_export_tasks` 摘要，Excel Sheet 6「筛选条件与采集口径」同步审计记录异步任务编号、中文状态与已解析企业数。

---

## 4. 高筛条件组集合打标（Set-Based Tagging）降本架构

面对数千乃至数万家规模的目标市场池，若逐企调用 `enterprise_base` / `enterprise_tags` / `enterprise_metrics` / `enterprise_operating_anomalies` 等单企明细接口，调用次数与成本呈线性爆炸。`prospect-mining-skill` 默认采用 **「高筛条件组集合打标优先 + Top K 按需单企深挖」** 架构（`--tag-by-filter auto|always|off`，`compile_tag_filter_groups` 自动生成 `G1 ∩ TagCondition` 交集组），以**集合级查询一次标定全池标签、规模与注册资本分档**，将全池标签构建费用压降 **95%–99%**：

### 单企明细 vs 高筛集合打标成本对比

| 目标池规模 | 全池逐企 4 项明细方案 | **高筛集合打标（`--enrich-top 0`）** | **高筛集合全池打标 + Top 50 深度精挖（默认推荐）** |
| --- | --- | --- | --- |
| `1,000` 家 | `~4,000+` 次明细调用 | **`~20–55` 次集合查询（0 单企调用）** | `~220–255` 次（含 Top 50 × 4 深度画像） |
| `10,000` 家 | `~40,000+` 次明细调用 | **`~40–100` 次集合+异步导出（0 单企调用）** | `~240–300` 次（含 Top 50 × 4 深度画像） |

### 内置 18 组实测 `verified_ok` 标签组与档位

通过 `--tag-profile`（或 `targeting_brief.json` 的 `"tag_profile"`）选择 `standard`（全套，默认）、`compact`（精简，跳过专利≥5件/已获融资/微型/1000万以下）或 `custom_only`（仅零调用继承 + 自定义标签）：

| 类别 | 内置标签组 | 实测高筛字段与条件 | 写入字段与分档 |
| --- | --- | --- | --- |
| **资质与实力** | 高新技术企业 / 科技型中小企业 / ISO9001认证 | `certTypeList` 精确二级树 | `qualifications` + 大屏「企业资质与标签」 |
| **资质与实力** | 上市企业 / A级纳税 / 外贸海关备案 / 已获融资 / 专利≥5件 | `hasStock` / `hasTaxCreditRating` / `hasECRCreditRating` / `financingSeries` / `patentNumber>=5` | `qualifications` + `filter_tags` |
| **经营属性** | 生产制造型 / ToB企业 | `enterpriseClassification in ["生产型"]` / `businessType eq ["toB"]` | `business_tags` + `filter_tags`（直接服务直客/工厂筛选） |
| **人员规模分档** | 大型 / 中型 / 小型 / 微型企业（规模分档） | `enterpriseScaleAlgV2` 区间（自动与主筛选条件求交集） | 未做单企核验时回填 `scale`（不覆盖 Top K 精确值） |
| **注册资本分档** | ≥1亿元 / 5000万-1亿元 / 1000万-5000万元 / 1000万元以下 | `regCapitalRmb` 万元区间（自动与 `min_reg_capital_wan` 求交集） | 回填 honest 区间串 `（高筛分档）` 与下界数值供大屏筛选 |

### 四项内置极致省费机制

1. **零调用约束继承**：主高筛组 `G1` 若已强制限定高新技术企业、生产型、`toB`、海关出口、ICP 官网、历史招投标、融资轮次，或人员规模/注册资本已完整落入单一分档，编译器自动对全池零调用继承对应标签，并**跳过**冗余查询组。
2. **空集 1 次快跳**：任一标签组第 1 页返回 `total == 0` 立即停止（仅 1 次调用）。
3. **全池 1 次短接**：严格子集标签组第 1 页 `total >= pool_total` 时，直接给全池主组企业贴标并跳过翻页/异步任务（仅 1 次调用）。
4. **`> 1,000` 自动异步导出与严格交集**：高命中标签组同样复用 `≤500` 同步翻页 / `501–1,000` 分片 / `>1,000` 自动走 `690460c0`→`6909ea11` 异步导出与本地持久化缓存；打标严格只与已召回合格池取交集，**绝不引入池外噪声，且不膨胀 `matched_group_count` 多维信号权重分**。

### 行业自定义标签组（`custom_tag_groups`）JSON 示例

宿主大模型可在 `targeting_brief.json` 中按行业需求编排任意高筛标签组（自动与 `G1["must"]` 合并为严格子集，并经 `validate_advanced_filter(..., strict_live=True)` 校验）：

```json
{
  "tag_profile": "standard",
  "custom_tag_groups": [
    {
      "tag_id": "T_custom_medical_mfg",
      "label": "医疗器械生产许可",
      "target_field": "qualifications",
      "extra_must": [
        {"certTypeList": [{"in": [["食药资质", "医疗器械生产许可证(许可)"]]}]}
      ]
    },
    {
      "tag_id": "T_custom_recent_bidding",
      "label": "近一年活跃招标甲方",
      "target_field": "business_tags",
      "extra_must": [
        {"hasBidding": [{"exist": "1"}]},
        {"biddingAnncPubTimeList": [{"gte": "2025-01-01"}]}
      ]
    }
  ]
}
```
