# 30 个旷湖数据产品与 MCP 工具映射

所有产品定义与参数契约与 `prospect-mining-mcp-server` 保持严格 1:1 同步（见 `assets/product-routes.json`，契约版本 `v1`）。

## 一、高级筛选引擎（5 个）

| 工具名 | 产品 ID | 产品名 | 主要用途 |
| --- | --- | --- | --- |
| `prospect_query_advanced_filter_preview` | `690dcb1b9c9dc8d0ff3c40eb` | 高筛条件组查看名单 | 236 字段 DSL 实时预览（总数 + 分页名单，≤50 条/页） |
| `prospect_query_advanced_filter_create_task` | `690460c084846dd1c939abef` | 高筛条件组创建任务 | 大批量名单异步导出任务创建（≤100,000） |
| `prospect_query_advanced_filter_task_result` | `6909ea11766b5bfa5d338247` | 高筛条件组获取名单 | 查询异步任务状态与导出下载链接 |
| `prospect_query_simple_filter_count` | `690342962e32082a0cfd003a` | 高筛获取总数 | 11 参数轻量高筛总数统计（回退方案） |
| `prospect_query_simple_filter_list` | `690367b52e32082a0cfd00ba` | 高筛企业列表 | 11 参数轻量高筛分页列表（≤10 条/页） |

> **大批量名单异步导出调用顺序（命中 `> 1,000` 家自动启用）**：① 先调 `prospect_query_advanced_filter_preview`（`690dcb1b`）确认命中量级（单次同步深度上限 `500` 条，`501–1,000` 条支持分片或异步）；② 超过 `1,000` 条需全量交付时，调 `prospect_query_advanced_filter_create_task`（`690460c0` · 高筛条件组创建任务）取得 `taskId`；③ 持续轮询 `prospect_query_advanced_filter_task_result`（`6909ea11` · 高筛条件组获取名单）查询导出进度 `status`，待任务完成返回 `url` 后下载清单文件（`≤100,000` 条）并进入 Excel / 作战地图生成流程。

## 二、产业链下游与多维反向召回（11 个）

| 工具名 | 产品 ID | 产品名 | 主要用途 |
| --- | --- | --- | --- |
| `prospect_query_downstream_products` | `68c02b268cc760ff46ee93c3` | 下游产品 | 输入自身产品词推荐下游行业与产品词库 |
| `prospect_query_downstream_enterprises` | `68c02fb58cc760ff46ee948e` | 潜客搜索 | 产业链潜客直推（含关联推荐理由） |
| `prospect_query_search_by_product` | `66ed53bd15858a879f402283` | 产品查询企业 | 产品名反查企业 |
| `prospect_query_search_by_job` | `66e2d2ca428a1f4cd69c1094` | 岗位查询企业 | 招聘岗位词反查扩编企业 |
| `prospect_query_search_by_patent` | `66e2d2c9428a1f4cd69c0ffc` | 专利查询企业 | 专利词反查技术研发主体 |
| `prospect_query_search_by_certificate` | `66e39e20c3b955743bf67ec3` | 证书查询企业 | 行业资质证书反查合规主体 |
| `prospect_query_search_factories` | `66aa4eac4bb1f40b86c46efe` | 工厂搜索 | 按产品/地区搜索制造工厂 |
| `prospect_query_search_channels` | `66b71b498dd25dbfbe8b0acd` | 渠道搜索 | 按产品/内外贸搜索经销渠道商 |
| `prospect_query_search_bidding` | `66bf124bf134a4c21b4fc34c` | 招投标搜索 | 按关键词/地区/时间/金额反查历史采购主体 |
| `prospect_query_search_exhibitors` | `66d5b7e0537c3f61d646c473` | 展商搜索 | 按展会专题与活跃度筛选参展企业 |
| `prospect_query_high_potential_cohort` | `6858cfe89ae50a5069dfe1f4` | 高潜企业客群 | 按省市区发现高企/专精特新培育高潜主体 |

## 三、候选补全、核验、风险与可选触达（14 个）

| 工具名 | 产品 ID | 产品名 | 所属补全档位 |
| --- | --- | --- | --- |
| `prospect_query_enterprise_base` | `66dbccbec7a7e3460f5e613f` | 工商照面 | `light` / `standard` / `deep` |
| `prospect_query_enterprise_tags` | `669e531ce1fd7bff82321d8d` | 企业标签 | `light` / `standard` / `deep` |
| `prospect_query_enterprise_metrics` | `67f395f086f49583db6a7939` | 企业指标 | `standard` / `deep` |
| `prospect_query_enterprise_operating_anomalies` | `66a248f381d41651f2689d95` | 经营异常 | `standard` / `deep` |
| `prospect_query_enterprise_search` | `675cea1f0e009a9ea37edaa1` | 关键词查询企业 | 排除名单/模糊主体核验 |
| `prospect_query_factory_info` | `66aa4eac4bb1f40b86c46ebd` | 工厂信息 | `deep` |
| `prospect_query_enterprise_channels` | `66b71b498dd25dbfbe8b0a90` | 企业渠道信息 | `deep` |
| `prospect_query_recruitment_details` | `66b338e274bf098447db7f09` | 招聘明细 | `deep` |
| `prospect_query_enterprise_bids` | `66bf124bf134a4c21b4fc2fa` | 企业招投标信息 | `deep` |
| `prospect_query_enterprise_domains` | `66a0f258ce3408eb23b56706` | 域名信息 | `deep` / 联网核验辅助 |
| `prospect_query_enterprise_website` | `66bf124bf134a4c21b4fc2cb` | 企业官网信息 | `deep` |
| `prospect_query_enterprise_litigation` | `66bb1aa834d3cd3e43928163` | 法律诉讼风险概况 | `deep` |
| `prospect_query_enterprise_contacts` | `66a0c04f3049600c5e865304` | 联系方式 | 仅 `--include-contacts` 显式开启 |
| `prospect_query_office_details` | `6786528b1677add9f934358f` | 办公地址明细 | 按需属地拜访核验 |
