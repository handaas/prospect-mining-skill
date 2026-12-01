# 旷湖高筛 236 字段全量用法手册（实测校准版）

本手册由 `assets/filter-field-catalog.json`（v2.1）同步生成，基于 508 条生产高筛语句、`高筛维度.json` 以及对旷湖高筛三件套 `690dcb1b9c9dc8d0ff3c40eb`（查看名单）、`690460c084846dd1c939abef`（创建任务）、`6909ea11766b5bfa5d338247`（获取名单）与轻量高筛 `690342962e32082a0cfd003a` 的实测校准，覆盖全部 **236 个白名单字段**（其中 `✅ PaaS实测可用` **84** 个、`⚠️ 2010受限` **7** 个、`📋 白名单未实测` **145** 个）。

## 一、实测校准的 10 条铁律（避坑必读）

1. 顶层必须为 {"must": [...]} 或 {"should": [...]}，不支持扁平字段对象或顶层数组
2. must_not 在 PaaS 690dcb1b 会被静默忽略，所有排除条件必须写在 must 内并使用 nin / neq / not_exist
3. correlation_dimension 在 PaaS 690dcb1b 不起过滤作用，须拆为同级 must 条件（注意使用 236 白名单的 biddingAnncPubTimeList/patentTypeList 等带 List 字段）并配合多高筛条件组交叉验证
4. address 省名推荐不带后缀（普通省带“省”虽可兼容，但直辖市写 [["北京市"]] 会静默返回 0 条，须写 [["北京"]]；直辖市下钻区县须写三级 [["北京","北京市","海淀区"]]，跳级写 [["北京","海淀区"]] 会静默返回 0 条）
5. 690dcb1b 入参不支持 unit 键或带单位字符串（传 unit 或 "1000万元" 均报 2007）；全部 10 个资本/营收/年报财务字段入参实测单位均为【万元】，recruitingAvgWorkingSalary 实测为【元/月】，maxRatio 实测为【%（0–100）】；切勿将工商照面/工厂/潜客出参的【元】原值直接填入高筛
6. 严格区分 1D eq（businessType/financingSeries/biddingRole/appClass，用 in 报 400、用 2D 静默失效）、1D in（enterpriseClassification/taxQualificationList/stdTypeList/patentTypeList/domainHomepageLayout/ecrBusinessType，用 eq 报 400）、2D eq 树（operStatus_v2/address/industriesV2/enterpriseType）与 2D in 树（certTypeList 一级分类名写错不报错而静默返回全量）
7. range_num、range_str_num（enterpriseScaleAlgV2 档位 0–10000、annualTurnoverAlgV2 档位 1–100000 万）与 range_date 均支持单对象双键区间 {"gte": ..., "lte": ...}
8. 7 个 PaaS 2010 受限字段（businessTags/isHighTechEnterprise/isSpecializedAndNew/isSpecializedAndNewGiant/isGazelleEnterprise/isUnicornEnterprise/hasHomepageVerified）自动映射至实测替代方案，并在补全阶段用企业标签 669e531c 核验
9. 默认基础清洗底座推荐携带 operStatus_v2=[["营业"]] + enterpriseType neq [["个体户"]] + hasMobile exist "1" + hasNotHighFreqContact exist "1"（纯全景盘点可按需关闭可触达过滤）
10. 690dcb1b 单次同步翻页深度上限为 500 条（pageSize=50、pageIndex=1..10，pageIndex=11 报 400）；501–1,000 条支持互斥分片或异步导出，> 1,000 条全量交付自动通过高筛条件组创建任务（690460c0）→ 高筛条件组获取名单（6909ea11）查询导出进度并下载清单（≤100,000 条）

## 二、操作符模式与实测状态图例

| 模式标识 | 允许操作符 | 值格式示例 | 典型字段 |
| --- | --- | --- | --- |
| `tree_eq_2d` | `eq`, `neq` | `[["广东","深圳市"],["北京"],["北京","北京市","海淀区"]]` | `operStatus_v2`, `address`, `industriesV2`, `enterpriseType` |
| `tree_in_2d` | `in`, `nin` | `[["高新技术企业","高新技术企业"]]` | `certTypeList`, `certNameList`, `ipOperator`, `recruitingAddress` |
| `enum_eq_1d` | `eq`, `neq` | `["toB"]`（切勿写 2D 或用 `in`） | `businessType`, `financingSeries`, `biddingRole`, `appClass` |
| `enum_in_1d` | `in`, `nin` | `["生产型"]`（切勿用 `eq`） | `enterpriseClassification`, `taxQualificationList`, `patentTypeList`, `stdTypeList`, `domainHomepageLayout`, `ecrBusinessType` |
| `text_in_nin` | `in`, `nin` | `["锂电池","动力电池"]` | `businessKeywords`, `desc`, `goodsNameList`, `name`, `recruitingName`, `biddingAnncTitleList`, `patentNameList` |
| `range_num` | `gte`, `lte` | `{"gte": 1000}` / `{"gte":1000,"lte":1000}`（资本/营收/年报财务=**万元**；薪资=**元/月**；持股比例=**%**） | `regCapitalRmb`, `totalPayAmount`, `totalOperatingIncome`, `recruitingAvgWorkingSalary`, `maxRatio`, `arInsuranceNumber`, `patentNumber` |
| `range_str_num` | `gte`, `lte` | `{"gte":"100","lte":"500"}` | `enterpriseScaleAlgV2`, `annualTurnoverAlgV2` |
| `range_date` | `gte`, `lte` | `{"gte":"2024-01-01"}` | `foundTime`, `recruitingPublishedTime`, `biddingAnncPubTimeList` |
| `exist_bool` | `exist`, `not_exist` | `{"exist":"1"}` / `{"not_exist":"0"}` | `hasMobile`, `hasValidMobile`, `hasNotHighFreqContact`, `hasStock`, `hasBidding`, `hasPatent`, `hasICP` |

**PaaS 实测状态说明**：
- `✅ PaaS实测可用`（84 个）：已在真实 `690dcb1b` 接口跑通并确认返回行为与单位口径。
- `⚠️ 2010受限（已配替代）`（7 个）：`690dcb1b` 实测返回 `2010`，`filter_compiler.py` 已自动映射替代方案并在补全阶段通过 `669e531c` 核验。
- `📋 白名单未实测`（145 个）：位于官方 236 `allow_fields` 白名单内，操作符/单位源自词典与契约推断；批量查询前建议先用 `pageSize=2` 预览确认。

## 三、全量 236 字段明细表（按 12 大业务域分组）

### 3.1 官网与数字化推广（45 个字段）

| 字段名 | 中文含义 | 操作符模式 | 单位 | PaaS实测状态 | 用法与避坑说明 |
| --- | --- | --- | --- | --- | --- |
| `360CitedNo` | 360收录量 | `range_num` (`gte/lte`) | 页 | 📋 白名单未实测 | 网站内容体量 |
| `ICPListNumber` | ICP备案域名数量 | `range_num` (`gte/lte`) | 个 | 📋 白名单未实测 | 多站点数字化规模 |
| `W3CDeviate` | 网站W3C偏离度 | `range_num` (`gte/lte`) | - | 📋 白名单未实测 | 技术规范指标 |
| `appAvgRate` | App平均评分 | `range_num` (`gte/lte`) | 分 | 📋 白名单未实测 | 评分范围 |
| `appClass` | App分类 | `enum_eq_1d` (`eq/neq`) | - | ✅ PaaS实测可用 | 实测必须用 1D eq（如 ["办公"]），用 in 返回 400 |
| `appDescList` | App简介描述 | `text_in_nin` (`in/nin`) | - | 📋 白名单未实测 | App 功能关键词 |
| `appNames` | App名称 | `text_in_nin` (`in/nin`) | - | 📋 白名单未实测 | App 名称关键词 |
| `appNumber` | 移动App数量 | `range_num` (`gte/lte`) | 个 | 📋 白名单未实测 | 数量范围 |
| `appPublishTime` | App发布时间 | `range_date` (`gte/lte`) | YYYY-MM-DD | 📋 白名单未实测 | 日期范围 |
| `appStores` | App上架应用商店 | `enum_in_1d` (`in/nin`) | - | 📋 白名单未实测 | 如 ["华为应用市场","小米应用商店"] |
| `appTotalDownloadCount` | App累计下载量 | `range_num` (`gte/lte`) | 次 | 📋 白名单未实测 | C端/平台体量 |
| `appUpgradeTime` | App最近更新时间 | `range_date` (`gte/lte`) | YYYY-MM-DD | 📋 白名单未实测 | 活跃维护信号 |
| `avgErrorRate` | 网站平均错误率 | `range_num` (`gte/lte`) | % | 📋 白名单未实测 | 站点质量指标 |
| `avgResponseTime` | 网站平均响应耗时 | `range_num` (`gte/lte`) | ms | 📋 白名单未实测 | 站点性能指标 |
| `baiduCitedNo` | 百度收录量 | `range_num` (`gte/lte`) | 页 | 📋 白名单未实测 | 网站内容体量 |
| `domainAge` | 域名年龄 | `range_num` (`gte/lte`) | 年 | 📋 白名单未实测 | 数字化经营年限 |
| `domainDesc` | 官网描述(Description) | `text_in_nin` (`in/nin`) | - | ✅ PaaS实测可用 | 实测生效，业务自述摘要 |
| `domainExpireDate` | 域名到期日期 | `range_date` (`gte/lte`) | YYYY-MM-DD | 📋 白名单未实测 | 域名续费周期 |
| `domainHomepageLayout` | 官网页面功能模块 | `enum_in_1d` (`in/nin`) | - | ✅ PaaS实测可用 | 实测必须用 in ["解决方案模块","英文版本","申请试用","招商"]（eq 返回 400） |
| `domainKeywords` | 官网关键词(Keywords) | `text_in_nin` (`in/nin`) | - | ✅ PaaS实测可用 | 实测生效，SEO 核心业务词 |
| `domainServiceOnLineList` | 官网在线客服工具 | `enum_in_1d` (`in/nin`) | - | 📋 白名单未实测 | 如 ["美洽","商桥","53KF","企业微信"] |
| `domainTechnologies` | 网站前端技术栈 | `enum_in_1d` (`in/nin`) | - | 📋 白名单未实测 | 如 ["HTML5","CSS3"] |
| `domainTitle` | 官网标题(Title) | `text_in_nin` (`in/nin`) | - | ✅ PaaS实测可用 | 实测生效，极高精准度的主营业务自述 |
| `filingAuditTimeList` | ICP备案审核日期 | `range_date` (`gte/lte`) | YYYY-MM-DD | 📋 白名单未实测 | 建站/新业务上线时间 |
| `hasApplication` | 是否有移动App | `exist_bool` (`exist/not_exist`) | - | 📋 白名单未实测 | exist:"1" |
| `hasDomainHttps` | 官网是否启用HTTPS | `exist_bool` (`exist/not_exist`) | - | 📋 白名单未实测 | IT 安全合规信号 |
| `hasDomainServiceOnLine` | 官网是否有在线客服 | `exist_bool` (`exist/not_exist`) | - | 📋 白名单未实测 | 线上获客活跃信号 |
| `hasHomepageVerified` | 官网是否已核验 | `exist_bool` (`exist/not_exist`) | - | ⚠️ 2010受限（已配替代） | 实测 PaaS 690dcb1b 返回 2010！改用 hasICP exist:"1" |
| `hasICP` | 是否有ICP备案网站 | `exist_bool` (`exist/not_exist`) | - | ✅ PaaS实测可用 | 实测 exist:"1" 生效，替代受限的 hasHomepageVerified |
| `hasPrmt` | 是否有SEM搜索引擎推广 | `exist_bool` (`exist/not_exist`) | - | ✅ PaaS实测可用 | 实测 exist:"1" 生效，有明确线上营销预算 |
| `homepage` | 企业官网网址 | `text_in_nin` (`in/nin`) | - | 📋 白名单未实测 | 域名或网址关键词 |
| `homepageReachability` | 官网可达性 | `exist_bool` (`exist/not_exist`) | - | 📋 白名单未实测 | 站点存活状态 |
| `icpHomepageContent` | 官网首页正文内容 | `text_in_nin` (`in/nin`) | - | ✅ PaaS实测可用 | 实测生效，覆盖官网展示的产品与应用场景 |
| `ipAddress` | 服务器IP归属地 | `enum_in_1d` (`in/nin`) | - | 📋 白名单未实测 | 服务器所在省市 |
| `ipOperator` | 官网服务器云厂商(树) | `tree_in_2d` (`in/nin`) | - | 📋 白名单未实测 | 如 [["阿里云/阿里巴巴"],["腾讯云"]]，云服务/IT 拓客核心字段 |
| `lastPrmtTime` | 最近一次SEM推广日期 | `range_date` (`gte/lte`) | YYYY-MM-DD | 📋 白名单未实测 | 推广时效性 |
| `prmtCompetitorsNumber` | SEM竞品词数量 | `range_num` (`gte/lte`) | 个 | 📋 白名单未实测 | 行业竞争度 |
| `prmtKeyLastMonth` | 近1个月SEM关键词 | `text_in_nin` (`in/nin`) | - | 📋 白名单未实测 | 近月正在投放的推广词 |
| `prmtKeys` | SEM投放关键词 | `text_in_nin` (`in/nin`) | - | ✅ PaaS实测可用 | 实测生效，直接反映企业花钱获客的核心产品 |
| `prmtKeysNumber` | 推广关键词总数 | `range_num` (`gte/lte`) | 个 | 📋 白名单未实测 | 营销预算强度 |
| `prmtLinksNumber` | 推广着陆页数量 | `range_num` (`gte/lte`) | 个 | 📋 白名单未实测 | 营销规模 |
| `prmtSources` | SEM推广渠道 | `enum_in_1d` (`in/nin`) | - | 📋 白名单未实测 | 如 ["百度","360"] |
| `prmtText` | SEM推广创意文案 | `text_in_nin` (`in/nin`) | - | 📋 白名单未实测 | 推广文案关键词 |
| `weightOn360` | 360权重 | `range_num` (`gte/lte`) | 级 | 📋 白名单未实测 | 网站流量权重 |
| `weightOnBaidu` | 百度权重 | `range_num` (`gte/lte`) | 级 | 📋 白名单未实测 | 网站流量权重 |

### 3.2 资质荣誉与资本（39 个字段）

| 字段名 | 中文含义 | 操作符模式 | 单位 | PaaS实测状态 | 用法与避坑说明 |
| --- | --- | --- | --- | --- | --- |
| `LicenseBeginDateList` | 许可生效日期 | `range_date` (`gte/lte`) | YYYY-MM-DD | 📋 白名单未实测 | 注意首字母大写 L |
| `LicenseEndDateList` | 许可截止日期 | `range_date` (`gte/lte`) | YYYY-MM-DD | 📋 白名单未实测 | 注意首字母大写 L |
| `certAuthorityList` | 发证机构 | `text_in_nin` (`in/nin`) | - | 📋 白名单未实测 | 发证机构关键词 |
| `certExpireTimeList` | 证书有效期截止日期 | `range_date` (`gte/lte`) | YYYY-MM-DD | 📋 白名单未实测 | 筛查近期将到期证书 |
| `certFirstPublishTime` | 首次发证日期 | `range_date` (`gte/lte`) | YYYY-MM-DD | 📋 白名单未实测 | 日期区间 |
| `certIdList` | 证书编号 | `text_in_nin` (`in/nin`) | - | 📋 白名单未实测 | 证书编号匹配 |
| `certLastPublishTime` | 最近发证日期 | `range_date` (`gte/lte`) | YYYY-MM-DD | 📋 白名单未实测 | 日期区间 |
| `certNameList` | 资质证书名称(建筑类二级树) | `tree_in_2d` (`in/nin`) | - | 📋 白名单未实测 | 实测 1D in 返回 400；字典中为建筑类二级树，使用 2D 路径前建议小样本预览确认 |
| `certNumber` | 证书总数 | `range_num` (`gte/lte`) | 本 | 📋 白名单未实测 | 证书数量下限 |
| `certNumberThisYear` | 今年新增证书数 | `range_num` (`gte/lte`) | 本 | 📋 白名单未实测 | 当年拿证活跃度 |
| `certStaffMajorList` | 注册人员专业 | `enum_in_1d` (`in/nin`) | - | 📋 白名单未实测 | 如 ["建筑工程","机电工程"] |
| `certStaffTypeList` | 注册人员资格类别 | `enum_in_1d` (`in/nin`) | - | 📋 白名单未实测 | 如 ["一级注册建造师","注册监理工程师"] |
| `certStandardList` | 证书标准 | `text_in_nin` (`in/nin`) | - | 📋 白名单未实测 | 如 ISO13485、IATF16949 |
| `certTypeList` | 资质证书类型(二级树) | `tree_in_2d` (`in/nin`) | - | ✅ PaaS实测可用 | 极强大！必须精确匹配二级树，如 [["高新技术企业","高新技术企业"]]、[["管理体系认证","质量管理体系认证(ISO9001)"]]；注意一级分类名写错不会报错，而是静默返回全量 |
| `certTypeListLastSixMonth` | 近6个月新增证书类型 | `tree_in_2d` (`in/nin`) | - | 📋 白名单未实测 | 二级树结构同 certTypeList |
| `certTypeListLastThreeMonth` | 近3个月新增证书类型 | `tree_in_2d` (`in/nin`) | - | 📋 白名单未实测 | 二级树结构同 certTypeList |
| `ecrBusinessType` | 海关经营类别 | `enum_in_1d` (`in/nin`) | - | ✅ PaaS实测可用 | 实测必须用 in ["进出口货物收发货人"]（eq 返回 400） |
| `ecrCreditType` | 海关信用等级 | `enum_in_1d` (`in/nin`) | - | 📋 白名单未实测 | 如 ["AEO高级认证企业","AEO一般认证企业"] |
| `ecrIndustry` | 海关注册行业 | `enum_in_1d` (`in/nin`) | - | 📋 白名单未实测 | 海关行业分类 |
| `financingNumber` | 融资次数 | `range_num` (`gte/lte`) | 次 | 📋 白名单未实测 | 融资活跃度 |
| `financingSeries` | 最新融资轮次 | `enum_eq_1d` (`eq/neq`) | - | ✅ PaaS实测可用 | 实测必须用 1D eq ["A轮","B轮"]（in 返回 400，2D 静默失效！） |
| `financingYears` | 融资年份 | `enum_in_1d` (`in/nin`) | 年 | 📋 白名单未实测 | 如 ["2023","2024"] |
| `hasCalInvestment` | 是否有对外控股/投资(计算) | `exist_bool` (`exist/not_exist`) | - | 📋 白名单未实测 | exist:"1" |
| `hasCertificate` | 是否有资质证书 | `exist_bool` (`exist/not_exist`) | - | ✅ PaaS实测可用 | 实测 exist:"1" 生效 |
| `hasECRCreditRating` | 是否有海关备案/信用 | `exist_bool` (`exist/not_exist`) | - | ✅ PaaS实测可用 | 实测 exist:"1" 生效，外贸/出海客户核心标识 |
| `hasInvestment` | 是否有对外投资 | `exist_bool` (`exist/not_exist`) | - | ✅ PaaS实测可用 | 实测 exist:"1" 生效 |
| `hasLicenseList` | 是否有行政许可 | `exist_bool` (`exist/not_exist`) | - | ✅ PaaS实测可用 | 实测 exist:"1" 生效 |
| `hasStock` | 是否上市企业 | `exist_bool` (`exist/not_exist`) | - | ✅ PaaS实测可用 | 实测 exist:"1" 正常生效 |
| `isGazelleEnterprise` | 是否瞪羚企业 | `exist_bool` (`exist/not_exist`) | - | ⚠️ 2010受限（已配替代） | 实测 PaaS 690dcb1b 返回 2010！补全阶段由企业标签核验 |
| `isHighTechEnterprise` | 是否高新技术企业 | `exist_bool` (`exist/not_exist`) | - | ⚠️ 2010受限（已配替代） | 实测 PaaS 690dcb1b 返回 2010！实测已验证完美替代：certTypeList in [["高新技术企业","高新技术企业"]] |
| `isSpecializedAndNew` | 是否专精特新 | `exist_bool` (`exist/not_exist`) | - | ⚠️ 2010受限（已配替代） | 实测 PaaS 690dcb1b 返回 2010！高筛可用 certTypeList(科技型中小企业)+patentNumber 替代，补全阶段用企业标签核验 |
| `isSpecializedAndNewGiant` | 是否专精特新小巨人 | `exist_bool` (`exist/not_exist`) | - | ⚠️ 2010受限（已配替代） | 实测 PaaS 690dcb1b 返回 2010！补全阶段由企业标签 669e531c 精准核验 |
| `isTopEnterprise` | 是否500强企业 | `exist_bool` (`exist/not_exist`) | - | ✅ PaaS实测可用 | 实测 exist:"1" 正常生效 |
| `isUnicornEnterprise` | 是否独角兽企业 | `exist_bool` (`exist/not_exist`) | - | ⚠️ 2010受限（已配替代） | 实测 PaaS 690dcb1b 返回 2010！补全阶段由企业标签核验 |
| `licenseAuthority` | 行政许可发证机关 | `text_in_nin` (`in/nin`) | - | 📋 白名单未实测 | 如 ["药品监督","卫生","生态环境"] |
| `licenseContent` | 行政许可内容 | `text_in_nin` (`in/nin`) | - | ✅ PaaS实测可用 | 医药/器械/食品/环保行业精准利器 |
| `licenseListCount` | 行政许可数量 | `range_num` (`gte/lte`) | 条 | 📋 白名单未实测 | 行政许可条数 |
| `licenseName` | 行政许可名称 | `text_in_nin` (`in/nin`) | - | 📋 白名单未实测 | 如 ["药品生产许可","器械生产","危化品"] |
| `toBeRenewedCertTypeList` | 即将到期需续期证书 | `enum_in_1d` (`in/nin`) | - | 📋 白名单未实测 | 适合认证咨询/检测服务商拓客 |

### 3.3 区域与地址（3 个字段）

| 字段名 | 中文含义 | 操作符模式 | 单位 | PaaS实测状态 | 用法与避坑说明 |
| --- | --- | --- | --- | --- | --- |
| `address` | 注册地区(省市树) | `tree_eq_2d` (`eq/neq`) | - | ✅ PaaS实测可用 | 省名推荐不带后缀（普通省带“省”虽可兼容，但直辖市必须短名 [["北京"]]，写 [["北京市"]] 静默返回 0 条；直辖市区县须写三级 [["北京","北京市","海淀区"]]，跳级写 [["北京","海淀区"]] 静默返回 0 条） |
| `addressValue` | 注册详细地址文本 | `text_in_nin` (`in/nin`) | - | 📋 白名单未实测 | 支持园区/街道关键词如 ["科技园"]，或 nin ["多照"] 排除集群注册 |
| `arAddress` | 年报通信地址 | `text_in_nin` (`in/nin`) | - | 📋 白名单未实测 | 可与 addressValue 做 should 联合定位园区企业 |

### 3.4 基础工商与状态（25 个字段）

| 字段名 | 中文含义 | 操作符模式 | 单位 | PaaS实测状态 | 用法与避坑说明 |
| --- | --- | --- | --- | --- | --- |
| `alterDateList` | 工商变更日期 | `range_date` (`gte/lte`) | YYYY-MM-DD | 📋 白名单未实测 | 按最近变更时间筛选活跃主体 |
| `anomalyRemoveReason` | 经营异常移出原因 | `text_in_nin` (`in/nin`) | - | 📋 白名单未实测 | 按移出原因文本筛选 |
| `arYearList` | 年报年度列表 | `enum_in_1d` (`in/nin`) | 年 | 📋 白名单未实测 | 如 ["2023","2022"] |
| `branchOfficeNumber` | 分支机构数量 | `range_num` (`gte/lte`) | 家 | 📋 白名单未实测 | 反映多地布局规模，如 {"gte": 3} |
| `business` | 经营范围 | `text_in_nin` (`in/nin`) | - | ✅ PaaS实测可用 | 工商登记经营范围，覆盖面广但噪声相对较高，建议搭配排噪词 |
| `deactivateDate` | 注销日期 | `range_date` (`gte/lte`) | YYYY-MM-DD | 📋 白名单未实测 | 风险排查字段 |
| `deactivateReason` | 注销原因 | `text_in_nin` (`in/nin`) | - | 📋 白名单未实测 | 风险排查字段 |
| `desc` | 企业简介 | `text_in_nin` (`in/nin`) | - | ✅ PaaS实测可用 | 极佳的主营业务语义筛选字段 |
| `enterpriseTmAddressChange` | 商标地址是否变更 | `exist_bool` (`exist/not_exist`) | - | 📋 白名单未实测 | 地址迁移信号 |
| `enterpriseType` | 企业类型 | `tree_eq_2d` (`eq/neq`) | - | ✅ PaaS实测可用 | 常用 neq [["个体户"]] 排除个体户，一级枚举：民营/国有/外资/农资/港、澳、台/个体户/其他 |
| `formerNames` | 曾用名 | `text_in_nin` (`in/nin`) | - | 📋 白名单未实测 | 匹配企业历史曾用名 |
| `foundTime` | 成立日期 | `range_date` (`gte/lte`) | YYYY-MM-DD | ✅ PaaS实测可用 | 支持双键区间 {"gte":"2015-01-01","lte":"2024-12-31"} |
| `hasAlter` | 是否有工商变更 | `exist_bool` (`exist/not_exist`) | - | 📋 白名单未实测 | exist:"1" |
| `hasAnnualReport` | 是否有年报 | `exist_bool` (`exist/not_exist`) | - | ✅ PaaS实测可用 | exist:"1" 筛出持续合规报送年报企业 |
| `holderNumber` | 股东数量 | `range_num` (`gte/lte`) | 个 | 📋 白名单未实测 | 股东个数范围 |
| `holderTypeList` | 股东类型 | `enum_in_1d` (`in/nin`) | - | 📋 白名单未实测 | 枚举如 ["企业法人"] |
| `industriesV2` | 国标行业(四级树) | `tree_eq_2d` (`eq/neq`) | - | ✅ PaaS实测可用 | 支持1-4级路径数组如 [["制造业","专用设备制造业"]]，支持 neq 排除行业 |
| `isPaperAnnualReport` | 是否纸质年报 | `exist_bool` (`exist/not_exist`) | - | 📋 白名单未实测 | exist/not_exist |
| `lastAddressChangeDate` | 最后一次地址变更日期 | `range_date` (`gte/lte`) | YYYY-MM-DD | 📋 白名单未实测 | 如 {"gte":"2024-01-01"} 发现搬迁扩租企业 |
| `maxRatio` | 最大股东持股比例 | `range_num` (`gte/lte`) | % | ✅ PaaS实测可用 | 实测单位【%（0–100 百分数）】（如 gte:50 表示 ≥50%，非 0–1 小数） |
| `name` | 企业名称 | `text_in_nin` (`in/nin`) | - | ✅ PaaS实测可用 | 支持 in 正向命中与 nin 排噪（严禁使用 must_not） |
| `operStatus_v2` | 营业状态(新版树) | `tree_eq_2d` (`eq/neq`) | - | ✅ PaaS实测可用 | 必填基础过滤，推荐 [["营业"]] |
| `registerNumber` | 注册号 | `text_in_nin` (`in/nin`) | - | 📋 白名单未实测 | 工商注册号匹配 |
| `revokeDate` | 吊销日期 | `range_date` (`gte/lte`) | YYYY-MM-DD | 📋 白名单未实测 | 风险排查字段 |
| `revokeReason` | 吊销原因 | `text_in_nin` (`in/nin`) | - | 📋 白名单未实测 | 风险排查字段 |

### 3.5 资本与规模营收（18 个字段）

| 字段名 | 中文含义 | 操作符模式 | 单位 | PaaS实测状态 | 用法与避坑说明 |
| --- | --- | --- | --- | --- | --- |
| `annualTurnoverAlgV2` | 算法估算年营业额 | `range_str_num` (`gte/lte`) | 万元 | ✅ PaaS实测可用 | 实测单位【万元】的字符串数值，档位 1/5/10/50/100/500/1000/5000/10000/50000/100000 |
| `arInsuranceNumber` | 年报参保人数 | `range_num` (`gte/lte`) | 人 | ✅ PaaS实测可用 | 高可信度真实在岗规模指标，如 {"gte": 20} |
| `enterpriseScaleAlgV2` | 算法估算人员规模 | `range_str_num` (`gte/lte`) | 人 | ✅ PaaS实测可用 | 字符串数值范围，支持单对象双键 {"gte":"100","lte":"500"} |
| `hasInvoiceBank` | 是否有开票银行信息 | `exist_bool` (`exist/not_exist`) | - | 📋 白名单未实测 | exist:"1" |
| `hasTaxCreditRating` | 是否有A级纳税信用 | `exist_bool` (`exist/not_exist`) | - | ✅ PaaS实测可用 | exist:"1" 过滤合规经营与信用良好主体 |
| `invoiceBankBranchName` | 开票银行支行名称 | `text_in_nin` (`in/nin`) | - | 📋 白名单未实测 | 支行关键词匹配 |
| `invoiceBankHeadName` | 开票银行总行名称 | `enum_in_1d` (`in/nin`) | - | 📋 白名单未实测 | 如 ["招商银行","中国建设银行"] |
| `netProfit` | 净利润 | `range_num` (`gte/lte`) | 万元 | ✅ PaaS实测可用 | 实测单位【万元】（裸数值）；仅覆盖工商年报公示净利润企业 |
| `profit` | 利润总额 | `range_num` (`gte/lte`) | 万元 | ✅ PaaS实测可用 | 实测单位【万元】（裸数值）；仅覆盖工商年报公示利润总额企业 |
| `regCapitalRmb` | 注册资本(人民币) | `range_num` (`gte/lte`) | 万元 | ✅ PaaS实测可用 | 实测单位【万元】（不支持 unit 键或带单位字符串，传参报 2007）；支持双键区间如 {"gte":1000,"lte":1000}，切勿把工商照面出参的【元】直接代入 |
| `taxCreditRatingYearList` | A级纳税评价年度 | `enum_in_1d` (`in/nin`) | 年 | 📋 白名单未实测 | 如 ["2022","2023"] |
| `taxQualificationList` | 税务资格认定 | `enum_in_1d` (`in/nin`) | - | ✅ PaaS实测可用 | 实测必须用 1D in ["一般纳税人"]（eq 返回 400）；字典中的“高新技术产业企业”实测返回 0，筛高企请用 certTypeList |
| `totalAssets` | 资产总额 | `range_num` (`gte/lte`) | 万元 | ✅ PaaS实测可用 | 实测单位【万元】（裸数值）；仅覆盖工商年报选择公示财务数据的企业 |
| `totalLiabilities` | 负债总额 | `range_num` (`gte/lte`) | 万元 | ✅ PaaS实测可用 | 实测单位【万元】（裸数值）；仅覆盖工商年报公示财务企业 |
| `totalOperatingIncome` | 年报营业总收入 | `range_num` (`gte/lte`) | 万元 | ✅ PaaS实测可用 | 实测单位【万元】（裸数值）；仅覆盖工商年报公示营收企业，命中基数远小于 annualTurnoverAlgV2 |
| `totalPayAmount` | 实缴资本 | `range_num` (`gte/lte`) | 万元 | ✅ PaaS实测可用 | 实测单位【万元】（裸数值，不支持 unit 键），实缴资本比认缴更能过滤空壳公司 |
| `totalSubscriptionAmount` | 认缴出资总额 | `range_num` (`gte/lte`) | 万元 | ✅ PaaS实测可用 | 实测单位【万元】（裸数值，深圳 gte:1000 命中与 regCapitalRmb 量级一致） |
| `totalTax` | 纳税总额 | `range_num` (`gte/lte`) | 万元 | ✅ PaaS实测可用 | 实测单位【万元】（裸数值）；仅覆盖工商年报公示纳税额企业 |

### 3.6 触达可用性过滤（19 个字段）

| 字段名 | 中文含义 | 操作符模式 | 单位 | PaaS实测状态 | 用法与避坑说明 |
| --- | --- | --- | --- | --- | --- |
| `associateContactTypeList` | 关联联系方式类型 | `enum_in_1d` (`in/nin`) | - | 📋 白名单未实测 | 如 ["手机","固话","邮箱"] |
| `contactPositionRelates` | 联系人部门与职级树 | `tree_in_2d` (`in/nin`) | - | 📋 白名单未实测 | 如采购部/研发部/高管 |
| `contactPositions` | 联系人职级 | `enum_in_1d` (`in/nin`) | - | 📋 白名单未实测 | 如 ["高管","主管"] |
| `contactSource` | 联系方式来源(二级树) | `tree_in_2d` (`in/nin`) | - | 📋 白名单未实测 | 如 [["年报","2023年年报"],["官网","官网"]] |
| `emailSourceList` | 邮箱来源 | `text_in_nin` (`in/nin`) | - | 📋 白名单未实测 | 来源筛选 |
| `hasAssociateContact` | 是否含关联联系方式 | `exist_bool` (`exist/not_exist`) | - | 📋 白名单未实测 | exist/not_exist |
| `hasEmail` | 是否有公开邮箱 | `exist_bool` (`exist/not_exist`) | - | ✅ PaaS实测可用 | 实测 exist:"1" 生效 |
| `hasHighFreqContact` | 是否含高频代账号码 | `exist_bool` (`exist/not_exist`) | - | 📋 白名单未实测 | 反选/过滤代理记账干扰 |
| `hasMobile` | 是否有公开手机 | `exist_bool` (`exist/not_exist`) | - | ✅ PaaS实测可用 | exist:"1" 确保可外呼 |
| `hasNotHighFreqContact` | 是否有非代理记账/非高频号码 | `exist_bool` (`exist/not_exist`) | - | ✅ PaaS实测可用 | 实测 exist:"1" 生效，剔除纯代账空号，强烈推荐默认开启 |
| `hasPhone` | 是否有公开座机 | `exist_bool` (`exist/not_exist`) | - | ✅ PaaS实测可用 | 实测 exist:"1" 生效 |
| `hasRecentlyContact` | 是否有近期活跃联系方式 | `exist_bool` (`exist/not_exist`) | - | 📋 白名单未实测 | exist:"1" |
| `hasValidMobile` | 是否有有效非空号手机 | `exist_bool` (`exist/not_exist`) | - | ✅ PaaS实测可用 | 实测 exist:"1" 生效，提升接通率 |
| `highFreqContactTypeList` | 高频联系方式类型 | `enum_in_1d` (`in/nin`) | - | 📋 白名单未实测 | 如 ["手机","固话","邮箱"] |
| `mobileNumber` | 有效手机号个数 | `range_num` (`gte/lte`) | 个 | 📋 白名单未实测 | 如 gte:1 |
| `mobileRegion` | 手机号归属地 | `text_in_nin` (`in/nin`) | - | 📋 白名单未实测 | 属地匹配 |
| `mobileSourceList` | 手机号码来源 | `text_in_nin` (`in/nin`) | - | 📋 白名单未实测 | 来源筛选 |
| `notHighFreqContactTypeList` | 非高频联系方式类型 | `enum_in_1d` (`in/nin`) | - | 📋 白名单未实测 | 如 ["手机","固话","邮箱"] |
| `phoneSourceList` | 座机号码来源 | `text_in_nin` (`in/nin`) | - | 📋 白名单未实测 | 来源筛选 |

### 3.7 招聘扩产信号（16 个字段）

| 字段名 | 中文含义 | 操作符模式 | 单位 | PaaS实测状态 | 用法与避坑说明 |
| --- | --- | --- | --- | --- | --- |
| `benefitList` | 企业福利标签 | `text_in_nin` (`in/nin`) | - | 📋 白名单未实测 | 如 ["五险一金","包吃住","班车"] |
| `recruitingAddress` | 招聘工作地区(省市树) | `tree_in_2d` (`in/nin`) | - | 📋 白名单未实测 | 如 [["广东","深圳市"]] |
| `recruitingAddress.value` | 招聘详细工作地点 | `text_in_nin` (`in/nin`) | - | 📋 白名单未实测 | 定位在特定产业园区招聘的企业 |
| `recruitingAvgUpdate` | 招聘平均更新频率 | `range_num` (`gte/lte`) | 天 | 📋 白名单未实测 | 招聘更新周期 |
| `recruitingAvgWorkingSalary` | 平均招聘薪资 | `range_num` (`gte/lte`) | 元/月 | ✅ PaaS实测可用 | 实测单位【元/月】（裸数值，如 gte:10000），非万元 |
| `recruitingCurrentCount` | 当前在招岗位数 | `range_num` (`gte/lte`) | 个 | ✅ PaaS实测可用 | 实测 gte:5 生效，衡量当前扩编强度 |
| `recruitingCurrentNo` | 当前在招人数 | `range_num` (`gte/lte`) | 人 | 📋 白名单未实测 | 当前招聘人数规模 |
| `recruitingDesc` | 招聘岗位职责描述 | `text_in_nin` (`in/nin`) | - | ✅ PaaS实测可用 | 命中设备品牌、工艺软件、产线要求等深层线索 |
| `recruitingLastThreeMonthCount` | 近3个月招聘岗位数 | `range_num` (`gte/lte`) | 个 | ✅ PaaS实测可用 | 实测 gte:5 生效 |
| `recruitingLastThreeMonthNo` | 近3个月招聘人数 | `range_num` (`gte/lte`) | 人 | 📋 白名单未实测 | 近3个月招聘总人数 |
| `recruitingName` | 招聘岗位名称 | `text_in_nin` (`in/nin`) | - | ✅ PaaS实测可用 | 扩产/建团队极强信号；PaaS 690dcb1b 请与 recruitingPublishedTime 作为同级 must 条件组合 |
| `recruitingNameLastMonth` | 近1个月招聘岗位名称 | `text_in_nin` (`in/nin`) | - | 📋 白名单未实测 | 时效性极强的近月扩编信号 |
| `recruitingPublishedTime` | 招聘发布时间 | `range_date` (`gte/lte`) | YYYY-MM-DD | ✅ PaaS实测可用 | 与 recruitingName 同级写入 must 生效（correlation_dimension 在 690dcb1b 不生效） |
| `recruitingSource` | 招聘发布渠道(二级树) | `tree_in_2d` (`in/nin`) | - | 📋 白名单未实测 | 如 [["主流渠道","猎聘网"]] |
| `recruitingSourceCount` | 招聘渠道数量 | `range_num` (`gte/lte`) | 个 | 📋 白名单未实测 | 多渠道招聘活跃度 |
| `recruitingTypes` | 招聘类型(全职/兼职/实习) | `enum_in_1d` (`in/nin`) | - | 📋 白名单未实测 | 如 ["全职"] |

### 3.8 招投标与采购（5 个字段）

| 字段名 | 中文含义 | 操作符模式 | 单位 | PaaS实测状态 | 用法与避坑说明 |
| --- | --- | --- | --- | --- | --- |
| `biddingAnncPubTimeList` | 招投标发布日期 | `range_date` (`gte/lte`) | YYYY-MM-DD | ✅ PaaS实测可用 | 与 biddingAnncTitleList 同级写入 must 生效，如 {"gte":"2024-01-01"} |
| `biddingAnncTitleList` | 招投标公告标题 | `text_in_nin` (`in/nin`) | - | ✅ PaaS实测可用 | 精准命中历史采购标的；与 biddingRole、biddingAnncPubTimeList 作为同级 must 组合 |
| `biddingAnncTypeList` | 招投标公告类型 | `enum_in_1d` (`in/nin`) | - | ✅ PaaS实测可用 | 如 ["招标公告","中标公告","成交公告"] |
| `biddingRole` | 招投标参与角色 | `enum_eq_1d` (`eq/neq`) | - | ✅ PaaS实测可用 | 实测必须用 1D eq 叶节点如 ["招标单位","采购单位","采购人","招标人"] 或 ["中标单位"]（in 报 400，2D 静默失效！） |
| `hasBidding` | 是否有招投标记录 | `exist_bool` (`exist/not_exist`) | - | ✅ PaaS实测可用 | 实测 exist:"1" 生效 |

### 3.9 品牌电商与展会（27 个字段）

| 字段名 | 中文含义 | 操作符模式 | 单位 | PaaS实测状态 | 用法与避坑说明 |
| --- | --- | --- | --- | --- | --- |
| `brandCount` | 品牌数量 | `range_num` (`gte/lte`) | 个 | 📋 白名单未实测 | 数量范围 |
| `brandIndustryList` | 品牌所属行业 | `text_in_nin` (`in/nin`) | - | 📋 白名单未实测 | 品牌行业标签 |
| `brandNameList` | 品牌名称列表 | `text_in_nin` (`in/nin`) | - | 📋 白名单未实测 | 品牌名关键词 |
| `brandProductList` | 品牌主营产品 | `text_in_nin` (`in/nin`) | - | ✅ PaaS实测可用 | 实测 code=10000 但召回极稀（如 ["锂电池"] 返回 0），业务词优先用 businessKeywords/desc/goodsNameList |
| `ecShopAvgRates` | 店铺平均评分 | `range_num` (`gte/lte`) | 分 | 📋 白名单未实测 | 店铺口碑 |
| `ecShopBrands` | 电商店铺品牌 | `text_in_nin` (`in/nin`) | - | 📋 白名单未实测 | 电商品牌匹配 |
| `ecShopEarliestFoundTime` | 最早开店时间 | `range_date` (`gte/lte`) | YYYY-MM-DD | 📋 白名单未实测 | 电商经营资历 |
| `ecShopItemCategories` | 电商商品类目 | `text_in_nin` (`in/nin`) | - | 📋 白名单未实测 | 商品类目匹配 |
| `ecShopItemCount` | 电商在售商品总数 | `range_num` (`gte/lte`) | 件 | 📋 白名单未实测 | SKU 数量 |
| `ecShopNameList` | 电商店铺名称 | `text_in_nin` (`in/nin`) | - | 📋 白名单未实测 | 店铺名关键词 |
| `ecShopNumber` | 电商店铺数量 | `range_num` (`gte/lte`) | 家 | 📋 白名单未实测 | 电商布局规模 |
| `ecShopProducts` | 电商在售商品 | `text_in_nin` (`in/nin`) | - | ✅ PaaS实测可用 | 实测生效，适合 1688 源头厂与消费品牌筛选 |
| `ecSources` | 电商平台来源 | `enum_in_1d` (`in/nin`) | - | 📋 白名单未实测 | 如 ["天猫","京东","1688"] |
| `fairBeginTime` | 展会开始日期 | `range_date` (`gte/lte`) | YYYY-MM-DD | 📋 白名单未实测 | 筛选近期参展活跃企业 |
| `fairName` | 展会名称 | `text_in_nin` (`in/nin`) | - | ✅ PaaS实测可用 | 实测 in ["高交会","光博会","电池"] 精准锁定行业展商 |
| `fairTimes` | 历史参展次数 | `range_num` (`gte/lte`) | 场 | ✅ PaaS实测可用 | 实测 gte:2 生效 |
| `hasBrand` | 是否有品牌资产 | `exist_bool` (`exist/not_exist`) | - | ✅ PaaS实测可用 | 实测 exist:"1" 生效 |
| `hasFair` | 是否有参展记录 | `exist_bool` (`exist/not_exist`) | - | ✅ PaaS实测可用 | 实测 exist:"1" 生效，参展企业通常市场投入积极 |
| `hasTrademark` | 是否有商标 | `exist_bool` (`exist/not_exist`) | - | ✅ PaaS实测可用 | 实测 exist:"1" 生效 |
| `operBrandList` | 经营品牌名列表 | `text_in_nin` (`in/nin`) | - | 📋 白名单未实测 | 自有品牌词匹配 |
| `tmApplicationTime` | 商标申请日期 | `range_date` (`gte/lte`) | YYYY-MM-DD | 📋 白名单未实测 | 新品牌推出信号 |
| `tmInternationalClass` | 商标国际分类(45类) | `enum_in_1d` (`in/nin`) | - | 📋 白名单未实测 | 如 ["9-科学仪器","7-机械设备"] |
| `tmInvalidNumber` | 无效商标数量 | `range_num` (`gte/lte`) | 件 | 📋 白名单未实测 | 商标维护状况 |
| `tmServiceDetail` | 商标核定使用商品/服务项 | `text_in_nin` (`in/nin`) | - | 📋 白名单未实测 | 细分商品服务描述 |
| `tmSpecialTimeList` | 商标专用权期限 | `range_date` (`gte/lte`) | YYYY-MM-DD | 📋 白名单未实测 | 日期区间 |
| `tmStatusV2` | 商标状态(新版) | `enum_in_1d` (`in/nin`) | - | 📋 白名单未实测 | 如 ["商标已注册","初审公告"] |
| `tmValidNumber` | 有效商标数量 | `range_num` (`gte/lte`) | 件 | 📋 白名单未实测 | 品牌建设强度 |

### 3.10 业务与产品词（7 个字段）

| 字段名 | 中文含义 | 操作符模式 | 单位 | PaaS实测状态 | 用法与避坑说明 |
| --- | --- | --- | --- | --- | --- |
| `businessKeywords` | 核心业务关键词 | `text_in_nin` (`in/nin`) | - | ✅ PaaS实测可用 | 实测 PaaS 690dcb1b 最核心的业务词字段，替代受限的 businessTags |
| `businessTags` | 企业业务标签 | `text_in_nin` (`in/nin`) | - | ⚠️ 2010受限（已配替代） | 实测 PaaS 690dcb1b 返回 2010 受限！自动改用 businessKeywords + desc + goodsNameList |
| `businessType` | 客户类型(toB/toC) | `enum_eq_1d` (`eq/neq`) | - | ✅ PaaS实测可用 | 实测必须用 1D eq ["toB"]（in 返回 400，2D [["toB"]] 静默失效！） |
| `enterpriseClassification` | 经营模式(生产型/销售型) | `enum_in_1d` (`in/nin`) | - | ✅ PaaS实测可用 | 实测必须用 in ["生产型"] 或 nin ["销售型"]（eq 返回 400），区分终端制造厂与贸易商的利器！ |
| `goodsNameList` | 企业产品名称列表 | `text_in_nin` (`in/nin`) | - | ✅ PaaS实测可用 | 高召回产品名匹配，适合定位制造/硬件/耗材厂 |
| `goodsNumber` | 产品数量 | `range_num` (`gte/lte`) | 个 | 📋 白名单未实测 | 产品 SKU 丰富度 |
| `hasGoods` | 是否有产品信息 | `exist_bool` (`exist/not_exist`) | - | ✅ PaaS实测可用 | exist:"1" |

### 3.11 知识产权与标准（20 个字段）

| 字段名 | 中文含义 | 操作符模式 | 单位 | PaaS实测状态 | 用法与避坑说明 |
| --- | --- | --- | --- | --- | --- |
| `calPatentLegalStatusList` | 专利法律状态 | `enum_in_1d` (`in/nin`) | - | 📋 白名单未实测 | 如 ["授权","公开","实质审查的生效"] |
| `crName` | 作品著作权名称 | `text_in_nin` (`in/nin`) | - | 📋 白名单未实测 | 名称关键词 |
| `crNumber` | 作品著作权数量 | `range_num` (`gte/lte`) | 件 | 📋 白名单未实测 | 数量范围 |
| `hasCR` | 是否有作品著作权 | `exist_bool` (`exist/not_exist`) | - | 📋 白名单未实测 | exist:"1" |
| `hasPatent` | 是否有专利 | `exist_bool` (`exist/not_exist`) | - | ✅ PaaS实测可用 | 实测 exist:"1" 生效 |
| `hasSR` | 是否有软件著作权 | `exist_bool` (`exist/not_exist`) | - | ✅ PaaS实测可用 | 实测 exist:"1" 生效 |
| `hasStandard` | 是否参与行业/国家标准 | `exist_bool` (`exist/not_exist`) | - | ✅ PaaS实测可用 | 实测 exist:"1" 生效，行业头部强信号 |
| `patentApplicationDateList` | 专利申请日期 | `range_date` (`gte/lte`) | YYYY-MM-DD | 📋 白名单未实测 | 按近期专利申请筛选 |
| `patentApplicationNumberThisYear` | 今年专利申请数 | `range_num` (`gte/lte`) | 件 | 📋 白名单未实测 | 当年持续研发信号 |
| `patentNameList` | 专利名称 | `text_in_nin` (`in/nin`) | - | ✅ PaaS实测可用 | 研发型/技术密集型客户精准反查利器 |
| `patentNumber` | 专利总数 | `range_num` (`gte/lte`) | 件 | ✅ PaaS实测可用 | 实测 gte:5 生效，衡量研发实力 |
| `patentPublicationDateList` | 专利公开日期 | `range_date` (`gte/lte`) | YYYY-MM-DD | 📋 白名单未实测 | 日期区间 |
| `patentPublicationNumberThisYear` | 今年专利公开数 | `range_num` (`gte/lte`) | 件 | 📋 白名单未实测 | 当年技术产出 |
| `patentTypeList` | 专利类型 | `enum_in_1d` (`in/nin`) | - | ✅ PaaS实测可用 | 实测必须用 in ["发明授权","发明申请","实用新型"]（eq 返回 400），且与 patentNameList 同级写入 must |
| `srName` | 软件著作权名称 | `text_in_nin` (`in/nin`) | - | ✅ PaaS实测可用 | 如 ["MES","视觉","自动化控制"] |
| `srNumber` | 软件著作权数量 | `range_num` (`gte/lte`) | 件 | ✅ PaaS实测可用 | 实测 gte:5 生效 |
| `stdCount` | 参与标准数量 | `range_num` (`gte/lte`) | 项 | ✅ PaaS实测可用 | 实测 gte:1 生效 |
| `stdLatestIssueDate` | 最新标准发布日期 | `range_date` (`gte/lte`) | YYYY-MM-DD | 📋 白名单未实测 | 日期范围 |
| `stdTitleList` | 参与标准名称 | `text_in_nin` (`in/nin`) | - | ✅ PaaS实测可用 | 实测 in ["锂电池","储能"] 命中 347 家高质主体 |
| `stdTypeList` | 标准级别 | `enum_in_1d` (`in/nin`) | - | ✅ PaaS实测可用 | 实测必须用 in ["国家标准","行业标准","团体标准"]（eq 返回 400） |

### 3.12 媒体与舆情动态（12 个字段）

| 字段名 | 中文含义 | 操作符模式 | 单位 | PaaS实测状态 | 用法与避坑说明 |
| --- | --- | --- | --- | --- | --- |
| `hasLinkedin` | 是否有领英(LinkedIn)主页 | `exist_bool` (`exist/not_exist`) | - | 📋 白名单未实测 | 出海/外企/跨国B2B企业强信号 |
| `hasMaimai` | 是否有脉脉企业号 | `exist_bool` (`exist/not_exist`) | - | 📋 白名单未实测 | 互联网/科技企业特征 |
| `hasNews` | 是否有新闻报道 | `exist_bool` (`exist/not_exist`) | - | ✅ PaaS实测可用 | 实测 exist:"1" 生效 |
| `hasWeMedia` | 是否有自媒体矩阵 | `exist_bool` (`exist/not_exist`) | - | 📋 白名单未实测 | exist:"1" |
| `hasWechat` | 是否有微信公众号 | `exist_bool` (`exist/not_exist`) | - | 📋 白名单未实测 | exist:"1" |
| `hasWeibo` | 是否有微博 | `exist_bool` (`exist/not_exist`) | - | 📋 白名单未实测 | exist:"1" |
| `hasWeiboOrg` | 是否有企业认证官微 | `exist_bool` (`exist/not_exist`) | - | 📋 白名单未实测 | exist:"1" |
| `lastMonthNewsCount` | 近1个月新闻数量 | `range_num` (`gte/lte`) | 篇 | 📋 白名单未实测 | 近期曝光/扩产/融资动态 |
| `mediaCount` | 自媒体账号数 | `range_num` (`gte/lte`) | 个 | 📋 白名单未实测 | 数量范围 |
| `mediaName` | 自媒体账号名称 | `text_in_nin` (`in/nin`) | - | 📋 白名单未实测 | 账号名称关键词 |
| `newsTitle` | 新闻标题 | `text_in_nin` (`in/nin`) | - | ✅ PaaS实测可用 | 实测生效，可搜“扩产”“投产”“战略合作”“中标”等事件词 |
| `weiboOrgNumber` | 认证官微数量 | `range_num` (`gte/lte`) | 个 | 📋 白名单未实测 | 数量范围 |
