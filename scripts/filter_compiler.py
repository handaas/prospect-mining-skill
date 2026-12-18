#!/usr/bin/env python3
"""Live-calibrated 236-field HandaaS Advanced Filter compiler & Multi-Filter Composite Plan builder.

Calibrated empirically against live HandaaS PaaS 690dcb1b9c9dc8d0ff3c40eb & 690342962e32082a0cfd003a:
- Units: 690dcb1b rejects 'unit' keys or unit-suffixed strings (code 2007). The 10 capital/revenue/annual-report
  financial fields (regCapitalRmb, totalPayAmount, totalSubscriptionAmount, annualTurnoverAlgV2, totalAssets,
  totalLiabilities, totalOperatingIncome, netProfit, profit, totalTax) all use 万元; recruitingAvgWorkingSalary
  uses 元/月; maxRatio uses % (0-100). Simple filter regCapitalRmbGte also uses 万元 (< 999999).
- Regions: advanced filter omits 省/市/自治区 on provinces and municipalities (["北京"], ["广东","深圳市"]),
  and municipality districts MUST use 3-level paths (["北京","北京市","海淀区"], 2-level ["北京","海淀区"] returns 0)
- Exclusions: must_not is silently ignored on 690dcb1b; always use nin/neq/not_exist inside must
- Correlation: correlation_dimension is silently ignored on 690dcb1b; emit sibling must conditions
  and leverage Multi-Filter Composite Queries (intersection / weighted_overlap / exclude_diff)
- Restricted (2010) fields: automatically avoids businessTags / isHighTechEnterprise / isSpecializedAndNew
  in 690dcb1b and maps to live-verified alternatives (businessKeywords+desc+goodsNameList,
  certTypeList=[["高新技术企业","高新技术企业"]], certTypeList=[["科技型中小企业","科技型中小企业"]]+patentNumber)
"""

from __future__ import annotations

import copy
import json
import math
import re
from pathlib import Path
from typing import Any

from common import ALLOW_FIELDS, ASSETS_DIR, STRATEGY_TIER_LABELS, SkillError

CATALOG_PATH = ASSETS_DIR / "filter-field-catalog.json"
_CATALOG_DATA: dict[str, Any] = json.loads(CATALOG_PATH.read_text(encoding="utf-8")) if CATALOG_PATH.is_file() else {}
FIELD_CATALOG: dict[str, dict[str, Any]] = _CATALOG_DATA.get("fields") or {}
VERIFIED_ENUMS: dict[str, Any] = _CATALOG_DATA.get("verified_enums") or {}

_PROVINCE_SHORT_TO_FULL: dict[str, str] = {
    "北京": "北京市", "天津": "天津市", "上海": "上海市", "重庆": "重庆市",
    "河北": "河北省", "山西": "山西省", "辽宁": "辽宁省", "吉林": "吉林省",
    "黑龙江": "黑龙江省", "江苏": "江苏省", "浙江": "浙江省", "安徽": "安徽省",
    "福建": "福建省", "江西": "江西省", "山东": "山东省", "河南": "河南省",
    "湖北": "湖北省", "湖南": "湖南省", "广东": "广东省", "海南": "海南省",
    "四川": "四川省", "贵州": "贵州省", "云南": "云南省", "陕西": "陕西省",
    "甘肃": "甘肃省", "青海": "青海省", "台湾": "台湾省",
    "内蒙古": "内蒙古自治区", "广西": "广西壮族自治区", "西藏": "西藏自治区",
    "宁夏": "宁夏回族自治区", "新疆": "新疆维吾尔自治区",
    "香港": "香港特别行政区", "澳门": "澳门特别行政区",
}
_PROVINCE_FULL_TO_SHORT: dict[str, str] = {v: k for k, v in _PROVINCE_SHORT_TO_FULL.items()}
_MUNICIPALITIES = frozenset({"北京", "天津", "上海", "重庆"})

_COMBINATORS = frozenset({"must", "should"})
_RANGE_OPS = frozenset({"gte", "lte"})
_VALID_OPS = frozenset({"eq", "neq", "in", "nin", "gte", "lte", "exist", "not_exist"})

_BUYER_ROLES: list[str] = VERIFIED_ENUMS.get("biddingRole_buyer_leaves") or [
    "招标单位", "采购人", "招标人", "采购单位", "医院名称", "比选人"
]
_CERT_ALIASES: dict[str, list[str]] = VERIFIED_ENUMS.get("certTypeList_common") or {
    "高新技术企业": ["高新技术企业", "高新技术企业"],
    "科技型中小企业": ["科技型中小企业", "科技型中小企业"],
    "ISO9001": ["管理体系认证", "质量管理体系认证(ISO9001)"],
    "ISO13485医疗器械": ["管理体系认证", "医疗器械质量管理体系认证"],
    "医疗器械生产许可": ["食药资质", "医疗器械生产许可证(许可)"],
}

_SCALE_TAG_BUCKETS: tuple[tuple[str, str, int, int | None], ...] = (
    ("T_scale_large", "大型企业", 1000, None),
    ("T_scale_medium", "中型企业", 300, 999),
    ("T_scale_small", "小型企业", 50, 299),
    ("T_scale_micro", "微型企业", 1, 49),
)

_CAPITAL_TAG_BUCKETS: tuple[tuple[str, float, float | None, str, float], ...] = (
    ("T_cap_100m", 10000.0, None, "1亿元及以上（高筛分档）", 10000.0),
    ("T_cap_50m", 5000.0, 9999.99, "5000万-1亿元（高筛分档）", 5000.0),
    ("T_cap_10m", 1000.0, 4999.99, "1000万-5000万元（高筛分档）", 1000.0),
    ("T_cap_lt10m", 0.01, 999.99, "1000万元以下（高筛分档）", 500.0),
)

_FINANCING_TAG_SERIES: list[str] = ["A轮", "B轮", "C轮", "D轮", "E轮", "战略投资", "IPO", "并购", "新三板", "上市"]

_COMPACT_SKIP_TAGS = frozenset({"T_patent_5plus", "T_financed", "T_scale_micro", "T_cap_lt10m"})


def normalize_region_pair(raw: str, *, mode: str) -> list[str]:
    """Normalize a region string like '广东省,深圳市' or '北京' into endpoint-specific list."""
    parts = [p.strip() for p in re.split(r"[,，/\-\s]+", (raw or "").strip()) if p.strip()]
    if not parts:
        return []
    prov_raw = parts[0]
    short_prov = _PROVINCE_FULL_TO_SHORT.get(prov_raw)
    if short_prov is None:
        stripped = re.sub(r"(省|市|壮族自治区|回族自治区|维吾尔自治区|自治区|特别行政区)$", "", prov_raw)
        short_prov = stripped if stripped in _PROVINCE_SHORT_TO_FULL else prov_raw
    full_prov = _PROVINCE_SHORT_TO_FULL.get(short_prov, prov_raw)

    if mode == "advanced":
        if short_prov in _MUNICIPALITIES:
            if len(parts) == 1:
                return [short_prov]
            if len(parts) == 2:
                if parts[1] in (short_prov, full_prov):
                    return [short_prov]
                return [short_prov, full_prov, parts[1]]
            mid = full_prov if parts[1] in (short_prov, full_prov) else parts[1]
            return [short_prov, mid, parts[2]]

        out = [short_prov]
        if len(parts) >= 2:
            city = parts[1]
            if not city.endswith(("市", "州", "盟", "地区", "县", "区")):
                city += "市"
            out.append(city)
        return out

    if mode == "simple":
        out = [full_prov]
        if len(parts) >= 2:
            city = parts[1]
            if short_prov not in _MUNICIPALITIES and not city.endswith(("市", "州", "盟", "地区", "县", "区")):
                city += "市"
            out.append(city)
        return out

    raise SkillError(f"不支持的地区格式化模式：{mode}")


def normalize_regions(regions: list[str], *, mode: str) -> list[list[str]]:
    seen: set[tuple[str, ...]] = set()
    result: list[list[str]] = []
    for raw in regions:
        pair = normalize_region_pair(raw, mode=mode)
        if pair and tuple(pair) not in seen:
            seen.add(tuple(pair))
            result.append(pair)
    return result


_SIMPLE_OPER_STATUS_MAP: dict[str, str] = {
    "营业": "营业",
    "存续": "营业",
    "在营": "营业",
    "在业": "营业",
    "正常": "营业",
    "开业": "营业",
    "吊销": "吊销",
    "注销": "注销",
    "其他": "其他",
}


def normalize_simple_oper_status(raw: str | None) -> str:
    """Normalize operating status for 69034296 / 690367b5 (valid enums: 营业/吊销/注销/其他; 存续 -> 营业)."""
    key = str(raw or "").strip()
    if not key:
        return "营业"
    return _SIMPLE_OPER_STATUS_MAP.get(key, "营业")


def normalize_fair_region(raw: str | None) -> str:
    """Normalize exhibition region into short province name (e.g. '上海市' -> '上海', '广东省,深圳市' -> '广东')."""
    text = str(raw or "").strip()
    if not text:
        return ""
    pair = normalize_region_pair(text, mode="advanced")
    return pair[0] if pair else text


def resolve_cert_tree_paths(cert_types: list[str], *, require_high_tech: bool = False, require_specialized_new: bool = False) -> list[list[str]]:
    """Map human certificate labels to verified 2D certTypeList tree paths."""
    paths: list[list[str]] = []
    seen: set[tuple[str, ...]] = set()

    def add(p: list[str]) -> None:
        key = tuple(p)
        if p and key not in seen:
            seen.add(key)
            paths.append(p)

    if require_high_tech:
        add(["高新技术企业", "高新技术企业"])
    if require_specialized_new:
        add(["科技型中小企业", "科技型中小企业"])

    for raw in cert_types:
        s = str(raw).strip()
        if not s:
            continue
        if s in _CERT_ALIASES:
            add(list(_CERT_ALIASES[s]))
        elif "/" in s or "," in s:
            parts = [seg.strip() for seg in re.split(r"[/,>]+", s) if seg.strip()]
            if parts:
                add(parts)
        else:
            # Fuzzy lookup in verified aliases
            matched = False
            for alias, target in _CERT_ALIASES.items():
                if s.lower() in alias.lower() or alias.lower() in s.lower():
                    add(list(target))
                    matched = True
                    break
            if not matched:
                add([s, s])
    return paths


def validate_advanced_filter(node: Any, *, depth: int = 0, strict_live: bool = True) -> dict[str, Any]:
    """Validate 236-field filter DSL against live-calibrated PaaS 690dcb1b rules."""
    fields_used: set[str] = set()
    warnings: list[str] = []

    def _check_field_ops(fk: str, ops: Any) -> None:
        if fk not in ALLOW_FIELDS:
            raise SkillError(f"高筛字段 {fk} 不在 236 字段白名单内。")
        fmeta = FIELD_CATALOG.get(fk)
        if strict_live and fmeta and fmeta.get("live_status") == "restricted_2010":
            raise SkillError(
                f"字段 {fk} 在 PaaS 高筛接口 690dcb1b 实测返回 2010 受限：{fmeta.get('note')}"
            )
        if not isinstance(ops, list) or not ops:
            raise SkillError(f"高筛字段 {fk} 操作符数组不能为空。")
        mode = fmeta.get("op_mode") if fmeta else None
        allowed_ops = set(fmeta.get("allowed_ops") or _VALID_OPS) if fmeta else _VALID_OPS

        for op_item in ops:
            if not isinstance(op_item, dict) or not op_item:
                raise SkillError(f"高筛字段 {fk} 的操作符项必须为非空对象。")
            if len(op_item) > 1 and not set(op_item.keys()).issubset(_RANGE_OPS):
                raise SkillError(f"高筛字段 {fk} 非范围操作符项必须为单键对象。")
            for op, val in op_item.items():
                if op not in _VALID_OPS:
                    raise SkillError(f"高筛字段 {fk} 使用了不支持的操作符 {op}。")
                if strict_live and op not in allowed_ops:
                    raise SkillError(
                        f"高筛字段 {fk}（模式 {mode}）在 PaaS 690dcb1b 不支持操作符 {op}，请改用 {'/'.join(sorted(allowed_ops))}。"
                    )
                if op in ("eq", "neq", "in", "nin"):
                    if not isinstance(val, list) or not val:
                        raise SkillError(f"高筛字段 {fk} 的 {op} 值必须是非空列表。")
                    if strict_live and mode == "enum_eq_1d" and any(isinstance(el, list) for el in val):
                        raise SkillError(f"高筛字段 {fk} 必须使用一维数组（如 [\"toB\"]），二维数组会在 PaaS 静默失效。")
                    if strict_live and mode in ("tree_eq_2d", "tree_in_2d") and not all(isinstance(el, list) and el for el in val):
                        raise SkillError(f"高筛字段 {fk} 必须使用二维路径数组（如 [[\"广东\",\"深圳市\"]]）。")
                    if fk == "address":
                        for path in val:
                            if isinstance(path, list) and path:
                                if path[0] in {"北京市", "上海市", "天津市", "重庆市"}:
                                    raise SkillError(
                                        f"address 直辖市不能带“市”字（{path[0]} 会静默返回 0 条），请改为 {path[0][:-1]}。"
                                    )
                                if (
                                    len(path) == 2
                                    and path[0] in _MUNICIPALITIES
                                    and path[1] != _PROVINCE_SHORT_TO_FULL[path[0]]
                                ):
                                    full_city = _PROVINCE_SHORT_TO_FULL[path[0]]
                                    fixed_path = json.dumps([path[0], full_city, path[1]], ensure_ascii=False)
                                    raise SkillError(
                                        f"address 直辖市下钻区县必须写三级路径（{json.dumps(path, ensure_ascii=False)} 会静默返回 0 条），请改为 {fixed_path}。"
                                    )
                elif op in _RANGE_OPS:
                    if isinstance(val, str):
                        if not val.strip():
                            raise SkillError(f"高筛字段 {fk} 范围值不能为空。")
                        if (
                            strict_live
                            and mode in ("range_num", "range_str_num")
                            and re.search(r"[\u4e00-\u9fff%a-zA-Z]", val)
                        ):
                            unit_hint = (fmeta or {}).get("unit") or "按字段约定"
                            raise SkillError(
                                f"高筛数值字段 {fk}（模式 {mode}）在 PaaS 690dcb1b 不支持带单位字符串（传 {val!r} 会报 2007 错误），请传裸数字（默认单位：{unit_hint}）。"
                            )
                    elif isinstance(val, float) and not math.isfinite(val):
                        raise SkillError(f"高筛字段 {fk} 数值非法。")

    def _walk(curr: Any, d: int) -> int:
        if d > 8:
            raise SkillError("高筛条件嵌套层级超过 8 层。")
        if not isinstance(curr, dict) or not curr:
            raise SkillError("高筛条件节点必须是非空对象。")
        if "must_not" in curr:
            raise SkillError("PaaS 690dcb1b 会静默忽略 must_not，请改用 must 内的 nin / neq / not_exist。")
        comb = [k for k in curr if k in _COMBINATORS]
        has_corr = "correlation_dimension" in curr
        fkeys = [k for k in curr if k not in _COMBINATORS and k != "correlation_dimension"]
        if comb and (fkeys or has_corr):
            raise SkillError("高筛条件节点不能同时包含逻辑键与字段键。")
        if has_corr:
            warnings.append("PaaS 690dcb1b 实测会忽略 correlation_dimension，建议改用同级 must 条件或多高筛条件组交叉验证。")
        leaves = 0
        for ck in comb:
            arr = curr[ck]
            if not isinstance(arr, list) or not arr:
                raise SkillError(f"高筛条件 {ck} 必须是非空数组。")
            for child in arr:
                leaves += _walk(child, d + 1)
        for fk in fkeys:
            _check_field_ops(fk, curr[fk])
            fields_used.add(fk)
            leaves += 1
        return leaves

    leaf_count = _walk(node, depth)
    trivial_only = {
        "operStatus_v2", "hasMobile", "hasPhone", "hasEmail",
        "hasNotHighFreqContact", "hasValidMobile", "enterpriseType",
    }
    substantive = fields_used - trivial_only
    if leaf_count < 1 or not substantive:
        raise SkillError("高筛条件过于宽泛（缺少业务/行业/地区/资质等实质筛选条件），禁止发起裸查全库请求。")
    return {"valid": True, "leaf_count": leaf_count, "fields_used": sorted(fields_used), "warnings": warnings}


def _common_base_must(brief: dict[str, Any], *, include_region: bool = True, include_nin: bool = True) -> list[dict[str, Any]]:
    """Shared hygiene foundation proven on live PaaS 690dcb1b."""
    must: list[dict[str, Any]] = [
        {"operStatus_v2": [{"eq": [["营业"]]}]},
        {"enterpriseType": [{"neq": [["个体户"]]}]},
    ]
    constraints = brief.get("constraints") or {}
    if include_region:
        regions_adv = normalize_regions(list(brief.get("regions") or []), mode="advanced")
        if regions_adv:
            must.append({"address": [{"eq": regions_adv}]})
        excl_regions = normalize_regions(list(brief.get("exclude_regions") or []), mode="advanced")
        if excl_regions:
            must.append({"address": [{"neq": excl_regions}]})

    if constraints.get("require_contactable", True):
        must.append({"hasMobile": [{"exist": "1"}]})
    if constraints.get("require_not_high_freq_contact", True):
        must.append({"hasNotHighFreqContact": [{"exist": "1"}]})

    if include_nin:
        nin_kws = list((brief.get("exclude_signals") or {}).get("name_or_business_nin") or [])
        if nin_kws:
            must.append({"name": [{"nin": nin_kws}]})
    return must


def _apply_scale_and_profile_constraints(must: list[dict[str, Any]], brief: dict[str, Any], *, tier: str) -> None:
    constraints = brief.get("constraints") or {}

    # 单位：万元（实测验证，切勿乘以 10000！）
    min_cap_wan = constraints.get("min_reg_capital_wan")
    if min_cap_wan is not None and float(min_cap_wan) > 0:
        val = float(min_cap_wan) if tier != "broad" else max(10.0, float(min_cap_wan) / 2.0)
        must.append({"regCapitalRmb": [{"gte": int(val) if val.is_integer() else val}]})

    min_paid_wan = constraints.get("min_paid_capital_wan")
    if min_paid_wan is not None and float(min_paid_wan) > 0 and tier != "broad":
        val = float(min_paid_wan)
        must.append({"totalPayAmount": [{"gte": int(val) if val.is_integer() else val}]})

    min_staff = constraints.get("min_scale_staff")
    max_staff = constraints.get("max_scale_staff")
    if min_staff is not None or max_staff is not None:
        rng: dict[str, str] = {}
        if min_staff is not None:
            rng["gte"] = str(int(min_staff))
        if max_staff is not None:
            rng["lte"] = str(int(max_staff))
        must.append({"enterpriseScaleAlgV2": [rng]})

    min_insured = constraints.get("min_insured_staff")
    if min_insured is not None and int(min_insured) > 0 and tier != "broad":
        must.append({"arInsuranceNumber": [{"gte": int(min_insured)}]})

    min_turnover = constraints.get("min_turnover_wan")
    if min_turnover is not None and int(min_turnover) > 0 and tier != "broad":
        must.append({"annualTurnoverAlgV2": [{"gte": str(int(min_turnover))}]})

    found_rng: dict[str, str] = {}
    if constraints.get("found_after"):
        found_rng["gte"] = str(constraints["found_after"])
    if constraints.get("found_before"):
        found_rng["lte"] = str(constraints["found_before"])
    if found_rng:
        must.append({"foundTime": [found_rng]})

    if constraints.get("only_manufacturers"):
        must.append({"enterpriseClassification": [{"in": ["生产型"]}]})
    if constraints.get("only_to_b"):
        must.append({"businessType": [{"eq": ["toB"]}]})
    if constraints.get("require_customs_export"):
        must.append({"ecrBusinessType": [{"in": ["进出口货物收发货人"]}]})
    if constraints.get("require_icp"):
        must.append({"hasICP": [{"exist": "1"}]})
    fin = list(constraints.get("financing_series") or [])
    if fin:
        must.append({"financingSeries": [{"eq": fin}]})


def _industry_paths(industries: list[str]) -> list[list[str]]:
    paths = []
    for ind in industries:
        segs = [seg.strip() for seg in re.split(r"[/,>]+", str(ind)) if seg.strip()]
        if segs:
            paths.append(segs)
    return paths


def _build_tier_filter(brief: dict[str, Any], tier: str) -> dict[str, Any]:
    """Build live-calibrated precision / balanced / broad 236-field filter DSL (zero 2010 restricted fields)."""
    must = _common_base_must(brief)
    constraints = brief.get("constraints") or {}
    inc = brief.get("include_signals") or {}

    ind_paths = _industry_paths(list(brief.get("industries") or []))
    if ind_paths and tier in ("precision", "balanced"):
        must.append({"industriesV2": [{"eq": ind_paths}]})
    excl_ind_paths = _industry_paths(list(brief.get("exclude_industries") or []))
    if excl_ind_paths:
        must.append({"industriesV2": [{"neq": excl_ind_paths}]})

    _apply_scale_and_profile_constraints(must, brief, tier=tier)

    # 实测：isHighTechEnterprise 等返回 2010，自动改用已验证的 certTypeList 二级树与 patentNumber！
    cert_paths = resolve_cert_tree_paths(
        list(inc.get("cert_types") or []),
        require_high_tech=bool(constraints.get("require_high_tech")),
        require_specialized_new=bool(constraints.get("require_specialized_new")),
    )
    if cert_paths and tier == "precision":
        must.append({"certTypeList": [{"in": cert_paths}]})
    elif cert_paths and tier == "balanced" and constraints.get("require_high_tech"):
        must.append({"certTypeList": [{"in": cert_paths}]})

    if constraints.get("require_specialized_new") and tier == "precision":
        must.append({"patentNumber": [{"gte": 5}]})
    if constraints.get("require_bidding") and tier == "precision":
        must.append({"hasBidding": [{"exist": "1"}]})

    # 核心业务信号组（用 PaaS 实测有效的 businessKeywords/desc/goodsNameList/domainKeywords，避开 2010 businessTags）
    biz_kws = list(inc.get("business_keywords") or [])
    rec_kws = list(inc.get("recruiting_keywords") or [])
    bid_kws = list(inc.get("bidding_keywords") or [])
    pat_kws = list(inc.get("patent_keywords") or [])
    lic_kws = list(inc.get("license_keywords") or [])
    std_kws = list(inc.get("std_keywords") or [])
    fair_kws = list(inc.get("fair_keywords") or [])

    signal_should: list[dict[str, Any]] = []
    if biz_kws:
        signal_should.append({"businessKeywords": [{"in": biz_kws}]})
        signal_should.append({"desc": [{"in": biz_kws}]})
        signal_should.append({"goodsNameList": [{"in": biz_kws}]})
        if tier in ("balanced", "broad"):
            signal_should.append({"domainKeywords": [{"in": biz_kws}]})
            signal_should.append({"icpHomepageContent": [{"in": biz_kws}]})
        if tier == "broad":
            signal_should.append({"business": [{"in": biz_kws}]})
            signal_should.append({"name": [{"in": biz_kws}]})
    if rec_kws:
        signal_should.append({"recruitingName": [{"in": rec_kws}]})
        if tier != "precision":
            signal_should.append({"recruitingDesc": [{"in": rec_kws}]})
    if bid_kws:
        signal_should.append({"biddingAnncTitleList": [{"in": bid_kws}]})
    if pat_kws:
        signal_should.append({"patentNameList": [{"in": pat_kws}]})
    if lic_kws:
        signal_should.append({"licenseContent": [{"in": lic_kws}]})
    if std_kws:
        signal_should.append({"stdTitleList": [{"in": std_kws}]})
    if fair_kws:
        signal_should.append({"fairName": [{"in": fair_kws}]})

    if signal_should:
        must.append({"should": signal_should})

    return {"must": must}


def _signal_group_guardrails(must: list[dict[str, Any]], brief: dict[str, Any]) -> None:
    """Apply top-level industry/manufacturer/scale anchors to auxiliary signal groups (G2/G3/G4/G5)
    so cross-industry giants (e.g. banks/insurance/logistics hiring AI engineers) never pollute manufacturing pools."""
    constraints = brief.get("constraints") or {}
    ind_paths = _industry_paths(list(brief.get("industries") or []))
    if ind_paths:
        # Use top-level industry gates (e.g. [["制造业"]]) to prevent finance/logistics leakage while preserving recall
        top_inds = []
        seen = set()
        for p in ind_paths:
            if p and p[0] not in seen:
                seen.add(p[0])
                top_inds.append([p[0]])
        if top_inds:
            must.append({"industriesV2": [{"eq": top_inds}]})
    excl_ind_paths = _industry_paths(list(brief.get("exclude_industries") or []))
    if excl_ind_paths:
        must.append({"industriesV2": [{"neq": excl_ind_paths}]})
    if constraints.get("only_manufacturers"):
        must.append({"enterpriseClassification": [{"in": ["生产型"]}]})
    min_cap_wan = constraints.get("min_reg_capital_wan")
    if min_cap_wan is not None and float(min_cap_wan) > 0:
        min_cap = float(min_cap_wan)
        half_cap = min(min_cap, max(10.0, min_cap / 2.0))
        must.append({"regCapitalRmb": [{"gte": int(half_cap) if half_cap.is_integer() else half_cap}]})


def compile_multi_filter_plan(
    brief: dict[str, Any],
    *,
    tier: str = "balanced",
    composite_mode: str = "weighted_overlap",
    min_group_hits: int = 2,
) -> dict[str, Any]:
    """Compile a Multi-Filter Composite Query Plan (多高筛条件组组合查询) for superior precision.

    Builds complementary, live-validated high-filter groups across independent evidence dimensions:
      - G1_core_scene:        行业 + 业务/产品/官网核心词 + 规模门槛（锚点主组）
      - G2_bidding_buyer:     公开招标采购主体（biddingAnncTitleList + 1D biddingRole 招标甲方 + 近期发布 + 顶层行业护栏）
      - G3_hiring_expansion:  近期扩产/建团队招聘信号（recruitingName/Desc + recruitingPublishedTime + 顶层行业护栏）
      - G4_tech_cert_patent:  硬核资质/专利/标准/许可门槛（certTypeList + patentNameList + patentTypeList/stdTitleList + 顶层行业护栏）
      - G5_digital_fair:      官网解决方案/行业展商/外贸活跃特征（icpHomepageContent/domainTitle/fairName/toB + 顶层行业护栏）
      - G_neg_peer_diff:      可选差集排噪组（竞品词特征隔离）
    Composite modes:
      - anchor_weighted:           保留主锚点 G1_core_scene 全量合格企业，并叠加 G2-G5 多维商机信号计分排序（--export-all 首选）
      - weighted_overlap (default): 合并全部正向组并按命中独立高筛组数与权重降序排序
      - anchor_intersection:       必须命中锚点主组 G1_core_scene 且至少命中 min_group_hits 个独立高筛组（精度极高）
      - intersection:              至少命中 min_group_hits 个独立正向高筛组
      - union:                     保留全部正向组并集，按命中组数标记
    """
    inc = brief.get("include_signals") or {}
    exc = brief.get("exclude_signals") or {}
    constraints = brief.get("constraints") or {}
    groups: list[dict[str, Any]] = []

    def add_group(
        group_id: str, label: str, role: str, weight: float, dsl: dict[str, Any], rationale: str, *, is_anchor: bool = False
    ) -> None:
        val = validate_advanced_filter(dsl, strict_live=True)
        groups.append({
            "group_id": group_id,
            "label": label,
            "role": role,  # "positive" | "exclude_diff"
            "is_anchor": is_anchor,
            "weight": weight,
            "rationale": rationale,
            "advanced_filter": dsl,
            "advanced_filter_json": json.dumps(dsl, ensure_ascii=False, separators=(",", ":")),
            "validation": val,
        })

    # G1: Core industry + product/business scene (anchor group)
    g1_dsl = _build_tier_filter(brief, tier)
    tier_label = STRATEGY_TIER_LABELS.get(tier, tier)
    add_group(
        "G1_core_scene",
        "核心行业与主营业务组",
        "positive",
        2.0,
        g1_dsl,
        f"基于{tier_label}档国标行业、核心业务/产品词、规模门槛与排噪词构建主召回锚点池。",
        is_anchor=True,
    )

    biz_kws = list(inc.get("business_keywords") or [])
    bid_kws = list(inc.get("bidding_keywords") or [])
    rec_kws = list(inc.get("recruiting_keywords") or [])
    pat_kws = list(inc.get("patent_keywords") or [])
    lic_kws = list(inc.get("license_keywords") or [])
    std_kws = list(inc.get("std_keywords") or [])
    fair_kws = list(inc.get("fair_keywords") or [])
    cert_paths = resolve_cert_tree_paths(
        list(inc.get("cert_types") or []),
        require_high_tech=bool(constraints.get("require_high_tech")),
        require_specialized_new=bool(constraints.get("require_specialized_new")),
    )

    # G2: Bidding buyer group (proven live: sibling must with 1D biddingRole + pubTime + industry guardrail)
    effective_bid_kws = bid_kws or (biz_kws[:5] if constraints.get("require_bidding") else [])
    if effective_bid_kws:
        g2_must = _common_base_must(brief)
        _signal_group_guardrails(g2_must, brief)
        g2_must.append({"biddingAnncTitleList": [{"in": effective_bid_kws}]})
        g2_must.append({"biddingRole": [{"eq": _BUYER_ROLES}]})
        g2_must.append({"biddingAnncPubTimeList": [{"gte": "2023-01-01"}]})
        add_group(
            "G2_bidding_buyer",
            "历史招标采购甲方组",
            "positive",
            2.5,
            {"must": g2_must},
            "锁定 2023 年以来以招标/采购单位角色公开招标相关标的物的真实甲方（叠加行业护栏）。",
        )

    # G3: Hiring expansion group (sibling must with recruitingPublishedTime + industry guardrail)
    if rec_kws:
        g3_must = _common_base_must(brief)
        _signal_group_guardrails(g3_must, brief)
        g3_must.append({
            "should": [
                {"recruitingName": [{"in": rec_kws}]},
                {"recruitingDesc": [{"in": rec_kws}]},
            ]
        })
        g3_must.append({"recruitingPublishedTime": [{"gte": "2024-01-01"}]})
        add_group(
            "G3_hiring_expansion",
            "近期扩产与岗位招聘组",
            "positive",
            2.0,
            {"must": g3_must},
            "通过近期招聘关键产线/研发岗位反查处于扩产或建设期的活跃企业（叠加行业护栏防跨业干扰）。",
        )

    # G4: Tech / Cert / Patent / Standard / License threshold group
    g4_signals: list[dict[str, Any]] = []
    if pat_kws:
        g4_signals.append({"patentNameList": [{"in": pat_kws}]})
    if std_kws:
        g4_signals.append({"stdTitleList": [{"in": std_kws}]})
    if lic_kws:
        g4_signals.append({"licenseContent": [{"in": lic_kws}]})
    if g4_signals or cert_paths:
        g4_must = _common_base_must(brief)
        _signal_group_guardrails(g4_must, brief)
        if cert_paths:
            g4_must.append({"certTypeList": [{"in": cert_paths}]})
        if g4_signals:
            g4_must.append({"should": g4_signals})
        if pat_kws:
            g4_must.append({"patentTypeList": [{"in": ["发明授权", "发明申请", "实用新型"]}]})
        elif biz_kws:
            g4_must.append({"should": [{"businessKeywords": [{"in": biz_kws}]}, {"goodsNameList": [{"in": biz_kws}]}]})
        add_group(
            "G4_tech_cert_patent",
            "资质专利与技术门槛组",
            "positive",
            2.0,
            {"must": g4_must},
            "通过高新技术/体系认证、发明专利、行业标准或行政许可筛选硬实力主体（叠加行业护栏）。",
        )

    # G5: Digital / Exhibition / Export active signal group
    g5_signals: list[dict[str, Any]] = []
    if fair_kws:
        g5_signals.append({"fairName": [{"in": fair_kws}]})
    if biz_kws:
        g5_signals.append({"domainTitle": [{"in": biz_kws}]})
        g5_signals.append({"icpHomepageContent": [{"in": biz_kws}]})
        g5_signals.append({"prmtKeys": [{"in": biz_kws}]})
    if g5_signals and (fair_kws or constraints.get("only_to_b") or constraints.get("require_customs_export") or len(biz_kws) >= 2):
        g5_must = _common_base_must(brief)
        _signal_group_guardrails(g5_must, brief)
        g5_must.append({"should": g5_signals})
        if constraints.get("only_to_b"):
            g5_must.append({"businessType": [{"eq": ["toB"]}]})
        if constraints.get("require_customs_export"):
            g5_must.append({"ecrBusinessType": [{"in": ["进出口货物收发货人"]}]})
        add_group(
            "G5_digital_fair",
            "官网自述与展商活跃组",
            "positive",
            1.5,
            {"must": g5_must},
            "补充官网首页、SEM推广与行业展商记录，捕获工商经营范围未覆盖的真实业务方（叠加行业护栏）。",
        )

    # Optional negative difference group (差集排噪组)
    peer_kws = list(exc.get("peer_exclude_keywords") or [])
    if peer_kws:
        gn_must = _common_base_must(brief, include_nin=False)
        gn_must.append({
            "should": [
                {"name": [{"in": peer_kws}]},
                {"domainTitle": [{"in": peer_kws}]},
                {"goodsNameList": [{"in": peer_kws}]},
            ]
        })
        add_group(
            "G_neg_peer_diff",
            "疑似同行/竞品差集排噪组",
            "exclude_diff",
            -3.0,
            {"must": gn_must},
            "独立召回强同行/竞品特征主体，与正向高筛结果做差集自动隔离。",
        )

    # User/LLM custom filter groups
    for idx, cg in enumerate(brief.get("custom_filter_groups") or [], 1):
        if isinstance(cg, dict) and isinstance(cg.get("advanced_filter"), dict):
            add_group(
                str(cg.get("group_id") or f"G_custom_{idx}"),
                str(cg.get("label") or f"自定义高筛组 {idx}"),
                str(cg.get("role") or "positive"),
                float(cg.get("weight") or 2.0),
                cg["advanced_filter"],
                str(cg.get("rationale") or "由宿主大模型或用户定制的高筛条件组。"),
            )

    pos_groups = [g for g in groups if g["role"] == "positive"]
    return {
        "composite_mode": composite_mode,
        "min_group_hits": max(1, min(int(min_group_hits), max(1, len(pos_groups)))),
        "positive_group_count": len(pos_groups),
        "negative_group_count": len(groups) - len(pos_groups),
        "groups": groups,
    }


def _build_simple_fallback(brief: dict[str, Any]) -> dict[str, Any]:
    """Build 11-parameter lightweight filter fallback (69034296 / 690367b5) with '省'-suffixed provinces."""
    constraints = brief.get("constraints") or {}
    params: dict[str, Any] = {
        "operStatus": normalize_simple_oper_status(constraints.get("oper_status")),
    }
    regions_simple = normalize_regions(list(brief.get("regions") or []), mode="simple")
    if regions_simple:
        params["address"] = regions_simple
    industries = [str(x).strip() for x in (brief.get("industries") or []) if str(x).strip()]
    if industries:
        params["industries"] = re.split(r"[/,>]+", industries[0])[0].strip()
    if constraints.get("found_after"):
        params["foundTimeGte"] = str(constraints["found_after"])
    if constraints.get("found_before"):
        params["foundTimeLte"] = str(constraints["found_before"])
    min_cap_wan = constraints.get("min_reg_capital_wan")
    if min_cap_wan is not None and float(min_cap_wan) > 0:
        # 轻量高筛 69034296 / 690367b5 实测 regCapitalRmbGte 为万元且网关校验须 < 999999（>=999999 报 21008）
        params["regCapitalRmbGte"] = min(float(min_cap_wan), 999998.0)
    biz_kws = list((brief.get("include_signals") or {}).get("business_keywords") or [])
    if biz_kws and len(params) == 1:
        params["name"] = biz_kws[0]
    return params


def compile_tam_funnel_queries(brief: dict[str, Any]) -> list[dict[str, Any]]:
    """Compile 1-3 instant (<0.5s, zero-export) TAM/SAM macro sizing queries via simple_filter_count (69034296)."""
    constraints = brief.get("constraints") or {}
    oper_status = normalize_simple_oper_status(constraints.get("oper_status"))
    regions_simple = normalize_regions(list(brief.get("regions") or []), mode="simple")
    # Also compute province-level 2D array for regional TAM benchmark (e.g. [["广东省"]])
    prov_simple: list[list[str]] = []
    seen_p: set[str] = set()
    for pair in regions_simple:
        if pair and pair[0] not in seen_p:
            seen_p.add(pair[0])
            prov_simple.append([pair[0]])

    industries = [str(x).strip() for x in (brief.get("industries") or []) if str(x).strip()]
    top_industry = re.split(r"[/,>]+", industries[0])[0].strip() if industries else ""

    steps: list[dict[str, Any]] = []
    if regions_simple and top_industry:
        reg_label = "、".join("".join(p) for p in regions_simple[:3]) + ("等" if len(regions_simple) > 3 else "")
        # Step 1: Province-wide Industry TAM (when city-level regions were specified, show province benchmark too)
        if prov_simple and prov_simple != regions_simple:
            prov_label = "、".join(p[0] for p in prov_simple[:3])
            steps.append({
                "stage_id": "tam_province_industry",
                "label": f"{prov_label}·{top_industry}大盘（在营）",
                "tier_tag": "TAM 省级行业大盘",
                "tool_name": "prospect_query_simple_filter_count",
                "params": {"address": prov_simple, "industries": top_industry, "operStatus": oper_status},
                "rationale": f"零导出即时摸底 {prov_label} {top_industry} 存续在营企业总盘。",
            })
        # Step 2: Target Region + Industry SAM
        steps.append({
            "stage_id": "sam_region_industry",
            "label": f"{reg_label}·{top_industry}（在营）",
            "tier_tag": "SAM 目标区域行业池",
            "tool_name": "prospect_query_simple_filter_count",
            "params": {"address": regions_simple, "industries": top_industry, "operStatus": oper_status},
            "rationale": f"锁定目标投放区域（{reg_label}）内 {top_industry} 在营企业基数。",
        })
        # Step 3: Qualified SAM with capital scale threshold (explicit min_capital or default 1,000万 scale reference)
        cap_thr = constraints.get("min_reg_capital_wan")
        eff_cap = min(float(cap_thr), 999998.0) if (cap_thr is not None and float(cap_thr) > 0) else 1000.0
        cap_label = f"注册资本≥{_fmt_num(eff_cap)}万"
        sam_params: dict[str, Any] = {
            "address": regions_simple,
            "industries": top_industry,
            "operStatus": oper_status,
            "regCapitalRmbGte": int(eff_cap) if float(eff_cap).is_integer() else eff_cap,
        }
        if constraints.get("found_after"):
            sam_params["foundTimeGte"] = str(constraints["found_after"])
        if constraints.get("found_before"):
            sam_params["foundTimeLte"] = str(constraints["found_before"])
        steps.append({
            "stage_id": "sam_scaled_industry",
            "label": f"{reg_label}·{top_industry}（{cap_label}）",
            "tier_tag": "SAM 规模门槛可触达池",
            "tool_name": "prospect_query_simple_filter_count",
            "params": sam_params,
            "rationale": f"在目标区域行业盘中叠加{cap_label}门槛，衡量具备中大型采购预算潜力的可触达规模。",
        })
    elif regions_simple:
        reg_label = "、".join("".join(p) for p in regions_simple[:3])
        steps.append({
            "stage_id": "tam_region_all",
            "label": f"{reg_label}全行业在营大盘",
            "tier_tag": "TAM 区域大盘",
            "tool_name": "prospect_query_simple_filter_count",
            "params": {"address": regions_simple, "operStatus": oper_status},
            "rationale": f"摸底 {reg_label} 区域在营企业总量基线。",
        })
    elif top_industry:
        steps.append({
            "stage_id": "tam_national_industry",
            "label": f"全国·{top_industry}在营大盘",
            "tier_tag": "TAM 行业大盘",
            "tool_name": "prospect_query_simple_filter_count",
            "params": {"industries": top_industry, "operStatus": oper_status},
            "rationale": f"摸底全国 {top_industry} 在营企业总量基线。",
        })
    return steps


def compile_dedicated_sourcing_queries(brief: dict[str, Any]) -> list[dict[str, Any]]:
    """Compile explicitly requested dedicated sourcing channels: Factories, Channels/Distributors, Exhibitors."""
    inc = brief.get("include_signals") or {}
    factory_kws = [str(k).strip() for k in (inc.get("factory_keywords") or []) if str(k).strip()]
    channel_kws = [str(k).strip() for k in (inc.get("channel_keywords") or []) if str(k).strip()]
    exhibitor_kws = [str(k).strip() for k in (inc.get("exhibitor_keywords") or []) if str(k).strip()]
    fair_region_raw = str(inc.get("fair_region") or "").strip()
    channel_trade = str(inc.get("channel_trade_type") or "").strip()
    regions_simple = normalize_regions(list(brief.get("regions") or []), mode="simple")

    queries: list[dict[str, Any]] = []

    # 1. Factory Search (66aa4eac4bb1f40b86c46efe) — 2D address array when regions specified; max pageSize=10
    if factory_kws:
        f_params: dict[str, Any] = {
            "matchKeyword": "、".join(factory_kws[:5]),
            "keywordType": "综合搜索",
            "pageIndex": 1,
            "pageSize": 10,
        }
        if regions_simple:
            f_params["address"] = regions_simple
        queries.append({
            "channel": "search_factories",
            "label": "实体生产工厂定向检索",
            "tool_name": "prospect_query_search_factories",
            "params": f_params,
            "weight": 2.2,
            "purpose": f"按主营产品关键词「{'、'.join(factory_kws[:5])}」定向检索具备实体生产制造能力的工厂企业",
        })

    # 2. Channel / Distributor Search (66b71b498dd25dbfbe8b0acd) — 2D address array when regions specified
    if channel_kws:
        c_params: dict[str, Any] = {
            "matchKeyword": "、".join(channel_kws[:5]),
            "keywordType": "综合搜索",
            "pageIndex": 1,
            "pageSize": 15,
        }
        if regions_simple:
            c_params["address"] = regions_simple
        if channel_trade in ("全部", "外贸", "内贸"):
            c_params["channelTradeType"] = channel_trade
        queries.append({
            "channel": "search_channels",
            "label": "渠道经销代理定向检索",
            "tool_name": "prospect_query_search_channels",
            "params": c_params,
            "weight": 1.8,
            "purpose": f"按品类关键词「{'、'.join(channel_kws[:5])}」定向检索区域内贸/外贸经销商、代理商与渠道商",
        })

    # 3. Exhibitor Search (66d5b7e0537c3f61d646c473) — fairRegion normalized to short province (e.g. 广东/上海)
    if exhibitor_kws or fair_region_raw:
        eff_ex_kws = exhibitor_kws or list(inc.get("fair_keywords") or []) or list(inc.get("business_keywords") or [])
        ex_kw = eff_ex_kws[0] if eff_ex_kws else ""
        ex_region = normalize_fair_region(fair_region_raw or ((brief.get("regions") or [""])[0]))
        e_params: dict[str, Any] = {"pageIndex": 1, "pageSize": 15}
        if ex_kw:
            e_params["matchKeyword"] = ex_kw
            e_params["fairIndustries"] = ex_kw
        if ex_region:
            e_params["fairRegion"] = ex_region
        if len(e_params) > 2:
            fallback_params: dict[str, Any] = {"pageIndex": 1, "pageSize": 15}
            if ex_kw:
                fallback_params["matchKeyword"] = ex_kw
            if ex_region:
                fallback_params["fairRegion"] = ex_region
            queries.append({
                "channel": "search_exhibitors",
                "label": "行业活跃展商定向检索",
                "tool_name": "prospect_query_search_exhibitors",
                "params": e_params,
                "fallback_params": fallback_params if "fairIndustries" in e_params else None,
                "weight": 2.0,
                "purpose": (
                    f"定向检索{'在' + ex_region + '参展的' if ex_region else ''}"
                    f"「{ex_kw or '目标行业'}」高频活跃参展企业（含参展场次与最近参展时间）"
                ),
            })

    return queries


def _build_auxiliary_queries(brief: dict[str, Any]) -> list[dict[str, Any]]:
    queries: list[dict[str, Any]] = []
    inc = brief.get("include_signals") or {}
    biz_kws = list(inc.get("business_keywords") or [])
    rec_kws = list(inc.get("recruiting_keywords") or [])
    bid_kws = list(inc.get("bidding_keywords") or [])
    pat_kws = list(inc.get("patent_keywords") or [])
    cert_kws = list(inc.get("cert_keywords") or [])
    regions_simple = normalize_regions(list(brief.get("regions") or []), mode="simple")

    if biz_kws:
        queries.append({
            "channel": "downstream_products",
            "tool_name": "prospect_query_downstream_products",
            "params": {"keywords": ",".join(biz_kws[:3])},
            "purpose": "产业链下游产品推荐，用于验证与拓展下游应用词库",
        })
        ds_params: dict[str, Any] = {"keywords": ",".join(biz_kws[:3]), "pageIndex": 1, "pageSize": 20}
        if regions_simple:
            ds_params["address"] = ",".join(regions_simple[0])
        queries.append({
            "channel": "downstream_enterprises",
            "tool_name": "prospect_query_downstream_enterprises",
            "params": ds_params,
            "purpose": "产业链下游潜客直推（附推荐理由）",
        })
        queries.append({
            "channel": "search_by_product",
            "tool_name": "prospect_query_search_by_product",
            "params": {"matchKeyword": biz_kws[0], "pageIndex": 1, "pageSize": 20},
            "purpose": "产品词反查企业",
        })
    if rec_kws:
        queries.append({
            "channel": "search_by_job",
            "tool_name": "prospect_query_search_by_job",
            "params": {"matchKeyword": rec_kws[0], "pageIndex": 1, "pageSize": 20},
            "purpose": "关键岗位反查扩编/建设团队的企业",
        })
    if bid_kws:
        queries.append({
            "channel": "search_bidding",
            "tool_name": "prospect_query_search_bidding",
            "params": {"matchKeyword": bid_kws[0], "searchMode": "标题匹配", "pageIndex": 1, "pageSize": 20},
            "purpose": "招投标公告反查历史采购主体",
        })
    if pat_kws:
        queries.append({
            "channel": "search_by_patent",
            "tool_name": "prospect_query_search_by_patent",
            "params": {"matchKeyword": pat_kws[0], "pageIndex": 1, "pageSize": 20},
            "purpose": "技术专利反查研发型目标主体",
        })
    if cert_kws:
        queries.append({
            "channel": "search_by_certificate",
            "tool_name": "prospect_query_search_by_certificate",
            "params": {"matchKeyword": cert_kws[0], "pageIndex": 1, "pageSize": 20},
            "purpose": "行业资质证书反查合规生产主体",
        })
    return queries


def _describe_strategy(brief: dict[str, Any], tier: str, meta: dict[str, Any]) -> str:
    tier_cn = {"precision": "精准档（高匹配/强资质）", "balanced": "均衡档（推荐默认）", "broad": "拓量档（扩圈补充）"}[tier]
    parts = [f"策略档位：{tier_cn}"]
    if brief.get("regions"):
        parts.append("区域：" + "、".join(brief["regions"]))
    if brief.get("industries"):
        parts.append("行业：" + "、".join(brief["industries"]))
    inc = brief.get("include_signals") or {}
    if inc.get("business_keywords"):
        parts.append("核心业务词：" + "、".join(inc["business_keywords"][:8]))
    exc = brief.get("exclude_signals") or {}
    if exc.get("name_or_business_nin"):
        parts.append("排除词：" + "、".join(exc["name_or_business_nin"][:6]))
    parts.append(f"命中实测白名单字段：{len(meta['fields_used'])} 个（{', '.join(meta['fields_used'][:8])}）")
    return "；".join(parts)


def _fmt_num(val: float) -> str:
    if float(val).is_integer():
        return str(int(val))
    return f"{val:.2f}".rstrip("0").rstrip(".")


def _num_or_int(val: float) -> int | float:
    return int(val) if float(val).is_integer() else round(val, 2)


def _extract_field_bounds(base_must: list[dict[str, Any]], field_name: str) -> tuple[float | None, float | None]:
    lo: float | None = None
    hi: float | None = None
    for cl in base_must:
        if not isinstance(cl, dict) or field_name not in cl or not isinstance(cl[field_name], list):
            continue
        for op_item in cl[field_name]:
            if not isinstance(op_item, dict):
                continue
            if "gte" in op_item:
                try:
                    v = float(op_item["gte"])
                    lo = v if lo is None else max(lo, v)
                except (TypeError, ValueError):
                    pass
            if "lte" in op_item:
                try:
                    v = float(op_item["lte"])
                    hi = v if hi is None else min(hi, v)
                except (TypeError, ValueError):
                    pass
    return lo, hi


def _without_field_clauses(base_must: list[dict[str, Any]], *field_names: str) -> list[dict[str, Any]]:
    fset = set(field_names)
    return [copy.deepcopy(cl) for cl in base_must if not (isinstance(cl, dict) and (set(cl.keys()) & fset))]


def compile_tag_filter_groups(brief: dict[str, Any], base_dsl: dict[str, Any]) -> dict[str, Any]:
    """Compile Set-Based High-Filter Tag Groups (G1 ∩ TagCondition) for whole-pool tagging.

    Replaces expensive per-enterprise detail calls with ~8-18 live-verified set-level queries
    that attach qualifications, business attributes, scale tiers, and capital bands to the
    entire anchor pool, plus zero-call constraint inheritance when G1 already enforces a tag.
    """
    raw_profile = str(brief.get("tag_profile") or "standard").strip().lower()
    tag_profile = raw_profile if raw_profile in ("standard", "compact", "custom_only") else "standard"
    base_must = list((base_dsl or {}).get("must") or [])

    inherited_tags: list[dict[str, Any]] = []
    inherited_seen: set[tuple[str, str]] = set()
    skip_tag_ids: set[str] = set()

    def _add_inherited(
        tag_id: str,
        label: str,
        target_field: str,
        tag_value: str,
        rationale: str,
        *,
        category: str = "约束零调用继承",
        cap_num_wan: float | None = None,
        priority: int = 1,
    ) -> None:
        key = (target_field, tag_value)
        if key in inherited_seen:
            return
        inherited_seen.add(key)
        skip_tag_ids.add(tag_id)
        inherited_tags.append({
            "tag_id": tag_id,
            "label": label,
            "category": category,
            "target_field": target_field,
            "tag_value": tag_value,
            "cap_num_wan": cap_num_wan,
            "rationale": rationale,
            "priority": priority,
            "mode": "inherited",
        })

    # Inspect forced G1 clauses for zero-call constraint inheritance
    for cl in base_must:
        if not isinstance(cl, dict):
            continue
        if "certTypeList" in cl and isinstance(cl["certTypeList"], list):
            for op in cl["certTypeList"]:
                if isinstance(op, dict) and isinstance(op.get("in"), list) and len(op["in"]) == 1:
                    path = op["in"][0]
                    if path == ["高新技术企业", "高新技术企业"]:
                        _add_inherited("T_high_tech", "高新技术企业", "qualifications", "高新技术企业", "主高筛组已强制限定高新技术企业，全池零调用直接继承。")
                    elif path == ["科技型中小企业", "科技型中小企业"]:
                        _add_inherited("T_tech_sme", "科技型中小企业", "qualifications", "科技型中小企业", "主高筛组已强制限定科技型中小企业，全池零调用直接继承。")
                    elif path == ["管理体系认证", "质量管理体系认证(ISO9001)"]:
                        _add_inherited("T_iso9001", "ISO9001认证", "qualifications", "ISO9001认证", "主高筛组已强制限定 ISO9001 质量管理体系认证，全池零调用直接继承。")
                    elif isinstance(path, list) and path:
                        leaf = str(path[-1]).strip()
                        for alias, target in _CERT_ALIASES.items():
                            if path == target:
                                leaf = alias
                                break
                        if leaf:
                            _add_inherited(f"I_cert_{leaf}", leaf, "qualifications", leaf, f"主高筛组已强制限定资质「{leaf}」，全池零调用直接继承。")
        if "enterpriseClassification" in cl and isinstance(cl["enterpriseClassification"], list):
            for op in cl["enterpriseClassification"]:
                if isinstance(op, dict) and op.get("in") == ["生产型"]:
                    _add_inherited("T_manufacturer", "生产制造型", "business_tags", "生产制造型", "主高筛组已强制限定生产型企业，全池零调用直接继承。")
        if "businessType" in cl and isinstance(cl["businessType"], list):
            for op in cl["businessType"]:
                if isinstance(op, dict) and op.get("eq") == ["toB"]:
                    _add_inherited("T_to_b", "ToB企业", "business_tags", "ToB企业", "主高筛组已强制限定 ToB 企业，全池零调用直接继承。")
        if "ecrBusinessType" in cl and isinstance(cl["ecrBusinessType"], list):
            for op in cl["ecrBusinessType"]:
                if isinstance(op, dict) and "进出口货物收发货人" in (op.get("in") or []):
                    _add_inherited("T_export", "外贸/海关备案", "qualifications", "外贸/海关备案", "主高筛组已强制限定海关进出口收发货人资质，全池零调用直接继承。")
        if "hasECRCreditRating" in cl and isinstance(cl["hasECRCreditRating"], list):
            for op in cl["hasECRCreditRating"]:
                if isinstance(op, dict) and op.get("exist") == "1":
                    _add_inherited("T_export", "外贸/海关备案", "qualifications", "外贸/海关备案", "主高筛组已强制限定海关外贸资质，全池零调用直接继承。")
        if "hasICP" in cl and isinstance(cl["hasICP"], list):
            for op in cl["hasICP"]:
                if isinstance(op, dict) and op.get("exist") == "1":
                    _add_inherited("I_icp", "已备案官网", "business_tags", "已备案官网", "主高筛组已强制要求具备 ICP 备案官网，全池零调用直接继承。")
        if "hasBidding" in cl and isinstance(cl["hasBidding"], list):
            for op in cl["hasBidding"]:
                if isinstance(op, dict) and op.get("exist") == "1":
                    _add_inherited("I_bidding", "有招投标记录", "business_tags", "有招投标记录", "主高筛组已强制要求存在招投标记录，全池零调用直接继承。")
        if "financingSeries" in cl and isinstance(cl["financingSeries"], list):
            for op in cl["financingSeries"]:
                if isinstance(op, dict) and isinstance(op.get("eq"), list) and op["eq"]:
                    _add_inherited("T_financed", "已获融资", "qualifications", "已获融资", "主高筛组已限定融资轮次，全池零调用直接继承。")

    # Intersect enterpriseScaleAlgV2 bounds with the 4 scale buckets
    s_lo, s_hi = _extract_field_bounds(base_must, "enterpriseScaleAlgV2")
    scale_cands: list[tuple[str, str, int, int | None, int, int | None]] = []
    for tag_id, scale_label, b_lo, b_hi in _SCALE_TAG_BUCKETS:
        eff_lo_f = max(float(b_lo), s_lo) if s_lo is not None else float(b_lo)
        eff_hi_f = min(float(b_hi), s_hi) if (b_hi is not None and s_hi is not None) else (float(b_hi) if b_hi is not None else s_hi)
        i_lo = int(math.ceil(eff_lo_f))
        i_hi = int(math.floor(eff_hi_f)) if eff_hi_f is not None else None
        if i_hi is not None and i_lo > i_hi:
            continue
        scale_cands.append((tag_id, scale_label, b_lo, b_hi, i_lo, i_hi))

    if len(scale_cands) == 1 and s_lo is not None:
        only_tid, only_lbl, ob_lo, ob_hi, _, _ = scale_cands[0]
        contained = (s_lo >= ob_lo) and (ob_hi is None or (s_hi is not None and s_hi <= ob_hi))
        if contained:
            _add_inherited(
                only_tid,
                only_lbl,
                "scale",
                only_lbl,
                f"主高筛组人员规模条件已完整落在「{only_lbl}」区间内，全池零调用直接继承。",
            )
            scale_cands = []

    # Intersect regCapitalRmb (万元) bounds with the 4 capital buckets
    c_lo, c_hi = _extract_field_bounds(base_must, "regCapitalRmb")
    cap_cands: list[tuple[str, float, float | None, float, float | None, str, float]] = []
    for tag_id, b_lo, b_hi, def_label, def_cap_num in _CAPITAL_TAG_BUCKETS:
        eff_lo = max(b_lo, c_lo) if c_lo is not None else b_lo
        eff_hi = min(b_hi, c_hi) if (b_hi is not None and c_hi is not None) else (b_hi if b_hi is not None else c_hi)
        if eff_hi is not None and eff_lo > eff_hi:
            continue
        if tag_id == "T_cap_lt10m":
            if c_lo is not None and c_lo > 0.01:
                lbl = f"{_fmt_num(eff_lo)}万-1000万元（高筛分档）"
                cnum = float(eff_lo)
            else:
                lbl = def_label
                cnum = def_cap_num
        elif c_lo is not None and eff_lo > b_lo:
            if tag_id == "T_cap_100m":
                lbl = f"{_fmt_num(eff_lo)}万元及以上（高筛分档）"
            elif tag_id == "T_cap_50m":
                lbl = f"{_fmt_num(eff_lo)}万-1亿元（高筛分档）"
            else:
                lbl = f"{_fmt_num(eff_lo)}万-5000万元（高筛分档）"
            cnum = float(eff_lo)
        else:
            lbl = def_label
            cnum = def_cap_num
        cap_cands.append((tag_id, b_lo, b_hi, eff_lo, eff_hi, lbl, cnum))

    if len(cap_cands) == 1 and c_lo is not None:
        only_tid, ob_lo, ob_hi, _, _, only_lbl, only_cnum = cap_cands[0]
        contained = (c_lo >= ob_lo) and (ob_hi is None or (c_hi is not None and c_hi <= ob_hi))
        if contained:
            _add_inherited(
                only_tid,
                only_lbl,
                "reg_capital",
                only_lbl,
                f"主高筛组注册资本门槛已完整落在「{only_lbl}」区间内，全池零调用直接继承。",
                cap_num_wan=only_cnum,
            )
            cap_cands = []

    groups: list[dict[str, Any]] = []

    def _add_tag_group(
        *,
        tag_id: str,
        label: str,
        category: str,
        target_field: str,
        tag_value: str,
        priority: int,
        dsl: dict[str, Any],
        rationale: str,
        cap_num_wan: float | None = None,
        is_g1_subset: bool = True,
    ) -> None:
        val = validate_advanced_filter(dsl, strict_live=True)
        groups.append({
            "tag_id": tag_id,
            "label": label,
            "role": "tag",
            "category": category,
            "target_field": target_field,
            "tag_value": tag_value,
            "cap_num_wan": cap_num_wan,
            "priority": priority,
            "is_g1_subset": is_g1_subset,
            "rationale": rationale,
            "advanced_filter": dsl,
            "advanced_filter_json": json.dumps(dsl, ensure_ascii=False, separators=(",", ":")),
            "validation": val,
        })

    # 1. Custom domain tag groups (priority 5, always enabled even under custom_only)
    for idx, cg in enumerate(brief.get("custom_tag_groups") or [], 1):
        if not isinstance(cg, dict):
            continue
        extra_must = cg.get("extra_must")
        full_dsl = cg.get("advanced_filter")
        if isinstance(extra_must, dict):
            extra_must = [extra_must]
        if isinstance(extra_must, list) and extra_must:
            dsl = {"must": copy.deepcopy(base_must) + copy.deepcopy(extra_must)}
            is_sub = True
        elif isinstance(full_dsl, dict):
            dsl = copy.deepcopy(full_dsl)
            is_sub = False
        else:
            continue
        dsl_str = json.dumps(dsl, ensure_ascii=False)
        default_tf = "qualifications" if "certTypeList" in dsl_str else "business_tags"
        tf = str(cg.get("target_field") or default_tf).strip()
        if tf not in ("qualifications", "business_tags", "scale", "reg_capital"):
            tf = default_tf
        tid = str(cg.get("tag_id") or f"T_custom_{idx}").strip() or f"T_custom_{idx}"
        lbl = str(cg.get("label") or f"自定义标签 {idx}").strip() or f"自定义标签 {idx}"
        tval = str(cg.get("tag_value") or lbl).strip() or lbl
        cnum_raw = cg.get("cap_num_wan")
        cnum_val = float(cnum_raw) if (tf == "reg_capital" and cnum_raw is not None) else None
        _add_tag_group(
            tag_id=tid,
            label=lbl,
            category=str(cg.get("category") or "自定义高筛标签").strip(),
            target_field=tf,
            tag_value=tval,
            priority=int(cg.get("priority") or 5),
            dsl=dsl,
            rationale=str(cg.get("rationale") or f"基于业务自定义高筛条件「{lbl}」为全池集合打标。"),
            cap_num_wan=cnum_val,
            is_g1_subset=is_sub,
        )

    # 2. Built-in verified_ok tag groups (disabled under custom_only)
    if tag_profile != "custom_only":
        builtin_specs: list[tuple[str, str, str, str, int, dict[str, Any], str]] = [
            (
                "T_high_tech", "高新技术企业", "资质与实力", "qualifications", 10,
                {"certTypeList": [{"in": [["高新技术企业", "高新技术企业"]]}]},
                "在主池内通过 certTypeList 集合查询一次标定全部高新技术企业。",
            ),
            (
                "T_tech_sme", "科技型中小企业", "资质与实力", "qualifications", 11,
                {"certTypeList": [{"in": [["科技型中小企业", "科技型中小企业"]]}]},
                "在主池内通过 certTypeList 集合查询一次标定全部科技型中小企业。",
            ),
            (
                "T_iso9001", "ISO9001认证", "资质与实力", "qualifications", 12,
                {"certTypeList": [{"in": [["管理体系认证", "质量管理体系认证(ISO9001)"]]}]},
                "在主池内一次标定通过 ISO9001 质量管理体系认证企业。",
            ),
            (
                "T_listed", "上市企业", "资质与实力", "qualifications", 13,
                {"hasStock": [{"exist": "1"}]},
                "在主池内一次标定全部上市挂牌主体。",
            ),
            (
                "T_tax_a", "A级纳税", "资质与实力", "qualifications", 14,
                {"hasTaxCreditRating": [{"exist": "1"}]},
                "在主池内一次标定税务信用评级良好（A级纳税等）企业。",
            ),
            (
                "T_export", "外贸/海关备案", "资质与实力", "qualifications", 15,
                {"hasECRCreditRating": [{"exist": "1"}]},
                "在主池内一次标定具备海关外贸备案与信用记录的出海企业。",
            ),
            (
                "T_financed", "已获融资", "资质与实力", "qualifications", 16,
                {"financingSeries": [{"eq": _FINANCING_TAG_SERIES}]},
                "在主池内一次标定披露过股权融资或挂牌上市轮次的企业。",
            ),
            (
                "T_patent_5plus", "专利≥5件", "资质与实力", "qualifications", 17,
                {"patentNumber": [{"gte": 5}]},
                "在主池内一次标定持有 ≥5 件专利的研发密集型企业。",
            ),
            (
                "T_manufacturer", "生产制造型", "经营属性", "business_tags", 20,
                {"enterpriseClassification": [{"in": ["生产型"]}]},
                "在主池内一次标定属实具备生产制造属性的实体工厂，辅助区分纯贸易主体。",
            ),
            (
                "T_to_b", "ToB企业", "经营属性", "business_tags", 21,
                {"businessType": [{"eq": ["toB"]}]},
                "在主池内一次标定面向对公采购场景的 ToB 主体。",
            ),
        ]

        for tid, lbl, cat, tf, prio, extra_cl, desc in builtin_specs:
            if tid in skip_tag_ids:
                continue
            if tag_profile == "compact" and tid in _COMPACT_SKIP_TAGS:
                continue
            _add_tag_group(
                tag_id=tid,
                label=lbl,
                category=cat,
                target_field=tf,
                tag_value=lbl,
                priority=prio,
                dsl={"must": copy.deepcopy(base_must) + [extra_cl]},
                rationale=desc,
            )

        # Scale tiers (priority 30..33)
        for idx_s, (tid, scale_label, _, _, i_lo, i_hi) in enumerate(scale_cands):
            if tid in skip_tag_ids:
                continue
            if tag_profile == "compact" and tid in _COMPACT_SKIP_TAGS:
                continue
            rng_s: dict[str, str] = {"gte": str(i_lo)}
            if i_hi is not None:
                rng_s["lte"] = str(i_hi)
            s_must = _without_field_clauses(base_must, "enterpriseScaleAlgV2")
            s_must.append({"enterpriseScaleAlgV2": [rng_s]})
            _add_tag_group(
                tag_id=tid,
                label=f"{scale_label}(规模分档)",
                category="人员规模分档",
                target_field="scale",
                tag_value=scale_label,
                priority=30 + idx_s,
                dsl={"must": s_must},
                rationale=f"按算法人员规模区间为全池批量分档「{scale_label}」，免单企规模接口逐个查询。",
            )

        # Capital bands (priority 40..43)
        for idx_c, (tid, _, _, eff_lo, eff_hi, lbl, cnum) in enumerate(cap_cands):
            if tid in skip_tag_ids:
                continue
            if tag_profile == "compact" and tid in _COMPACT_SKIP_TAGS:
                continue
            rng_c: dict[str, int | float] = {"gte": _num_or_int(eff_lo)}
            if eff_hi is not None:
                rng_c["lte"] = _num_or_int(eff_hi)
            c_must = _without_field_clauses(base_must, "regCapitalRmb")
            c_must.append({"regCapitalRmb": [rng_c]})
            _add_tag_group(
                tag_id=tid,
                label=lbl,
                category="注册资本分档",
                target_field="reg_capital",
                tag_value=lbl,
                cap_num_wan=cnum,
                priority=40 + idx_c,
                dsl={"must": c_must},
                rationale=f"按注册资本（万元）区间为全池批量标定「{lbl}」，免单企照面接口逐个查询。",
            )

    groups.sort(key=lambda g: (int(g.get("priority") or 50), g.get("tag_id") or ""))
    return {
        "tag_profile": tag_profile,
        "group_count": len(groups),
        "inherited_count": len(inherited_tags),
        "inherited_tags": inherited_tags,
        "groups": groups,
    }


def compile_strategies(
    brief: dict[str, Any],
    *,
    selected_tier: str = "balanced",
    composite_mode: str = "weighted_overlap",
    min_group_hits: int = 2,
) -> dict[str, Any]:
    """Compile targeting-brief into validated 3-tier strategies + Multi-Filter Composite Plan + Tag Plan."""
    tiers: dict[str, dict[str, Any]] = {}
    for tier in ("precision", "balanced", "broad"):
        dsl = _build_tier_filter(brief, tier)
        validation = validate_advanced_filter(dsl, strict_live=True)
        tiers[tier] = {
            "tier": tier,
            "advanced_filter": dsl,
            "advanced_filter_json": json.dumps(dsl, ensure_ascii=False, separators=(",", ":")),
            "validation": validation,
            "human_summary": _describe_strategy(brief, tier, validation),
        }

    eff_tier = selected_tier if selected_tier in tiers else "balanced"
    return {
        "tiers": tiers,
        "multi_filter_plan": compile_multi_filter_plan(
            brief, tier=selected_tier, composite_mode=composite_mode, min_group_hits=min_group_hits
        ),
        "tag_filter_plan": compile_tag_filter_groups(brief, tiers[eff_tier]["advanced_filter"]),
        "simple_filter_fallback": _build_simple_fallback(brief),
        "tam_funnel_queries": compile_tam_funnel_queries(brief),
        "dedicated_sourcing_queries": compile_dedicated_sourcing_queries(brief),
        "auxiliary_queries": _build_auxiliary_queries(brief),
    }
