#!/usr/bin/env python3
"""Bridge user business inputs, existing cohort-profile report.json, and exclusion lists into targeting-brief.json."""

from __future__ import annotations

import csv
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

from common import SkillError


_SUSPECT_DELETE_MARKERS = (
    "(删除)", "（删除）", "[删除]", "【删除】", "已删除", "待删除", "待删",
    "作废", "(作废)", "（作废）", "(无效)", "（无效）", "(停用)", "（停用）",
)
_SUSPECT_ENTITY_SUFFIXES = (
    "公司", "厂", "中心", "集团", "医院", "银行", "学校", "大学", "学院",
    "研究院", "研究所", "事务所", "合作社", "协会", "商会", "局", "院", "所", "馆", "店", "社", "行",
)
_SUSPECT_TEST_RE = re.compile(
    r"(?:^|[\s_\-()（）\[\]【】0-9])(test|demo|sample|dummy|placeholder|asdf|qwer|xxxx|zhz)(?:$|[\s_\-()（）\[\]【】0-9])",
    re.IGNORECASE,
)


def classify_suspect_enterprise_name(name: str | None, *, credit_code: str = "") -> str | None:
    """Flag likely test/deleted/invalid short names for user awareness without silent deletion."""
    cleaned = str(name or "").strip()
    if not cleaned:
        return None
    if any(m in cleaned for m in _SUSPECT_DELETE_MARKERS):
        return "含删除/作废标记"
    if "测试" in cleaned or _SUSPECT_TEST_RE.search(cleaned):
        return "命中测试/占位关键词"
    if not normalize_credit_code(credit_code):
        if len(cleaned) <= 4 and not any(cleaned.endswith(s) or s in cleaned for s in _SUSPECT_ENTITY_SUFFIXES):
            return "名称过短（≤4字符且无企业实体后缀）"
    return None


def detect_suspect_exclusions(exclusions: list[dict[str, str]]) -> list[dict[str, str]]:
    """Return suspect entries found in user-supplied exclusion/seed lists without deleting them."""
    flagged: list[dict[str, str]] = []
    for row in exclusions:
        reason = classify_suspect_enterprise_name(
            row.get("name"), credit_code=str(row.get("socialCreditCode") or "")
        )
        if reason:
            flagged.append({"name": str(row.get("name") or ""), "reason": reason})
    return flagged


def normalize_company_name(name: str) -> str:
    """Normalize Chinese enterprise name for reliable deduplication and exclusion matching."""
    text = (name or "").strip()
    text = text.replace("（", "(").replace("）", ")").replace("　", "").replace(" ", "")
    return text.lower()


def normalize_credit_code(code: str) -> str:
    cleaned = re.sub(r"[^0-9A-Za-z]", "", (code or "").strip()).upper()
    return cleaned if len(cleaned) >= 15 else ""


def _split_csv_terms(raw: str | list[str] | None) -> list[str]:
    if not raw:
        return []
    if isinstance(raw, list):
        items: list[str] = []
        for elem in raw:
            items.extend(seg.strip() for seg in re.split(r"[,，、;；\n]+", str(elem)))
    else:
        items = [seg.strip() for seg in re.split(r"[,，、;；\n]+", str(raw))]
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def load_exclusion_file(path: Path) -> list[dict[str, str]]:
    """Read existing customers / blacklist from .xlsx, .csv, .json, or .txt."""
    if not path.is_file():
        raise SkillError(f"找不到排除名单文件：{path}")
    suffix = path.suffix.lower()
    records: list[dict[str, str]] = []

    if suffix == ".txt":
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            name = line.strip()
            if name and not name.startswith("#"):
                records.append({"name": name, "socialCreditCode": "", "nameId": "", "reason": "用户提供的排除名单"})
        return records

    if suffix == ".json":
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        rows = data if isinstance(data, list) else data.get("enterprises", data.get("records", []))
        for row in rows:
            if isinstance(row, str):
                records.append({"name": row.strip(), "socialCreditCode": "", "nameId": "", "reason": "用户提供的排除名单"})
            elif isinstance(row, dict):
                name = str(row.get("name") or row.get("enterprise") or row.get("企业名称") or "").strip()
                credit = str(row.get("socialCreditCode") or row.get("socialCode") or row.get("统一社会信用代码") or "").strip()
                nid = str(row.get("nameId") or row.get("_id") or row.get("enterpriseId") or "").strip()
                reason = str(row.get("reason") or "用户提供的排除名单").strip()
                if name or credit or nid:
                    records.append({"name": name, "socialCreditCode": credit, "nameId": nid, "reason": reason})
        return records

    if suffix == ".csv":
        with path.open("r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            for row in reader:
                records.append(_extract_exclusion_row(row))
        return [r for r in records if r["name"] or r["socialCreditCode"] or r["nameId"]]

    if suffix in (".xlsx", ".xlsm"):
        import openpyxl

        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            ws = wb.active
            rows_iter = ws.iter_rows(values_only=True)
            headers = [str(c).strip() if c is not None else "" for c in next(rows_iter, ())]
            for vals in rows_iter:
                row_dict = {headers[i]: ("" if i >= len(vals) or vals[i] is None else str(vals[i]).strip()) for i in range(len(headers))}
                rec = _extract_exclusion_row(row_dict)
                if rec["name"] or rec["socialCreditCode"] or rec["nameId"]:
                    records.append(rec)
        finally:
            wb.close()
        return records

    raise SkillError(f"不支持的排除名单格式：{suffix}（支持 .xlsx/.csv/.json/.txt）。")


def _extract_exclusion_row(row: dict[str, Any]) -> dict[str, str]:
    def pick(*keys: str) -> str:
        for k in keys:
            if k in row and str(row[k]).strip():
                return str(row[k]).strip()
        for rk, rv in row.items():
            low = str(rk).strip().lower()
            for k in keys:
                if k.lower() in low and str(rv).strip():
                    return str(rv).strip()
        return ""

    return {
        "name": pick("企业名称", "公司名称", "客户名称", "name", "entName", "enterprise"),
        "socialCreditCode": pick("统一社会信用代码", "信用代码", "socialCreditCode", "socialCode"),
        "nameId": pick("nameId", "enterpriseId", "_id", "企业ID"),
        "reason": pick("排除原因", "reason", "备注") or "用户提供的排除名单",
    }


def extract_from_cohort_report(report_path: Path) -> dict[str, Any]:
    """Import structured profile insights and existing-customer exclusions from customer-cohort-profile-skill report.json."""
    if not report_path.is_file():
        raise SkillError(f"找不到存量客户画像报告：{report_path}")
    try:
        report = json.loads(report_path.read_text(encoding="utf-8-sig"))
    except Exception:
        raise SkillError("存量客户画像报告不是合法 JSON 文件。") from None
    if not isinstance(report, dict):
        raise SkillError("存量客户画像报告顶层必须是 JSON 对象。")

    industries: Counter[str] = Counter()
    regions: Counter[str] = Counter()
    scales: Counter[str] = Counter()
    keywords: Counter[str] = Counter()
    exclusions: list[dict[str, str]] = []
    seen_excl: set[str] = set()

    def add_excl(name: str, credit: str = "", nid: str = "") -> None:
        key = normalize_credit_code(credit) or nid.strip() or normalize_company_name(name)
        if not key or key in seen_excl:
            return
        seen_excl.add(key)
        exclusions.append({
            "name": name.strip(),
            "socialCreditCode": credit.strip(),
            "nameId": nid.strip(),
            "reason": "已在存量客户画像名单中（自动去重）",
        })

    core = report.get("core_analysis") if isinstance(report.get("core_analysis"), dict) else {}
    profiles = core.get("profiles")
    v3_profiles = isinstance(profiles, list)
    candidate_lists: list[list[Any]] = []
    if v3_profiles:
        mappings = core.get("mappings")
        counted_subjects = None
        if isinstance(mappings, list):
            counted_subjects = {
                row["subject_id"]
                for row in mappings
                if isinstance(row, dict)
                and row.get("subject_id")
                and row.get("counted_in_N") is True
                and row.get("mapping_status") == "matched"
            }
        candidate_lists.append([
            row for row in profiles
            if isinstance(row, dict) and row.get("resolution_status") == "confirmed"
            and (counted_subjects is None or row.get("subject_id") in counted_subjects)
        ])
    else:
        if isinstance(report.get("representative_records"), list):
            candidate_lists.append(report["representative_records"])
        for key in ("enterprises", "enterprise_profiles", "cohort_members", "verified_enterprises", "records"):
            if isinstance(core.get(key), list):
                candidate_lists.append(core[key])

    for rows in candidate_lists:
        for row in rows:
            if not isinstance(row, dict):
                continue
            name = str(row.get("name") or row.get("entName") or row.get("企业名称") or row.get("enterprise_name") or "").strip()
            credit = str(row.get("socialCreditCode") or row.get("统一社会信用代码") or row.get("social_credit_code") or "").strip()
            nid = str(row.get("nameId") or row.get("_id") or "").strip()
            if name or credit or nid:
                add_excl(name, credit, nid)
            ind = str(row.get("industry") or row.get("firstIndustry") or row.get("国标行业") or row.get("所属行业") or "").strip()
            if v3_profiles:
                levels = [str(row.get(key) or "").strip() for key in ("industry_l1", "industry_l2")]
                confirmed_levels = [level for level in dict.fromkeys(levels) if level not in {"", "-", "—"}]
                ind = "/".join(confirmed_levels) or ind
            if ind and ind not in {"-", "—"}:
                industries[ind] += 1
            prov = str(row.get("province") or row.get("省份") or "").strip()
            city = str(row.get("city") or row.get("城市") or "").strip()
            if prov and prov != "-":
                regions[f"{prov},{city}" if city and city != "-" else prov] += 1
            sc = str(row.get("enterpriseSize") or row.get("scale") or row.get("企业规模") or row.get("size") or "").strip()
            if sc and sc != "-":
                scales[sc] += 1
            for tag_key in ("businessTags", "tags", "keywords", "主营产品", "业务词"):
                val = row.get(tag_key)
                if isinstance(val, list):
                    row_terms = dict.fromkeys(t.strip() for t in val if isinstance(t, str))
                    for term in row_terms:
                        if term not in {"", "-", "—"}:
                            keywords[term] += 1
                elif isinstance(val, str) and val.strip() and val.strip() != "-":
                    for t in _split_csv_terms(val):
                        keywords[t] += 1

    for dist_key, target_counter in (
        ("industry_distribution", industries),
        ("region_distribution", regions),
        ("scale_distribution", scales),
        ("top_business_terms", keywords),
    ):
        items = core.get(dist_key)
        if not v3_profiles and isinstance(items, list):
            for item in items:
                if isinstance(item, dict):
                    label = str(item.get("name") or item.get("label") or item.get("term") or "").strip()
                    cnt = item.get("count") or item.get("value") or 1
                    if label and label != "-":
                        try:
                            target_counter[label] += int(cnt)
                        except (TypeError, ValueError):
                            target_counter[label] += 1

    subject = report.get("subject") if isinstance(report.get("subject"), dict) else {}
    return {
        "source_report": str(report_path),
        "source_title": str(report.get("title") or ""),
        "source_business": str(subject.get("business") or subject.get("match_raw") or ""),
        "top_industries": [k for k, _ in industries.most_common(8)],
        "top_regions": [k for k, _ in regions.most_common(10)],
        "top_scales": [k for k, _ in scales.most_common(4)],
        "top_keywords": [k for k, _ in keywords.most_common(15)],
        "exclusions": exclusions,
    }


def _cohort_import_metadata(cohort_info: dict[str, Any] | None) -> dict[str, Any]:
    return {
        "imported": cohort_info is not None,
        "source_report": cohort_info["source_report"] if cohort_info else None,
        "source_title": cohort_info["source_title"] if cohort_info else None,
        "imported_exclusion_count": len(cohort_info["exclusions"]) if cohort_info else 0,
    }


def apply_cohort_exclusions(brief: dict[str, Any], profile_report: Path) -> None:
    """Supplement the exclusions of an existing brief while respecting its confirmed filters."""
    cohort_info = extract_from_cohort_report(profile_report)
    exclusions = list(brief.get("exclusions") or [])

    def identity(row: dict[str, str]) -> tuple[str, str, str]:
        return (
            normalize_company_name(row.get("name") or ""),
            normalize_credit_code(row.get("socialCreditCode") or ""),
            (row.get("nameId") or "").strip(),
        )

    seen = {identity(row) for row in exclusions}
    for row in cohort_info["exclusions"]:
        key = identity(row)
        if key not in seen:
            exclusions.append(row)
            seen.add(key)
    brief["exclusions"] = exclusions
    brief["suspect_exclusions"] = detect_suspect_exclusions(exclusions)
    brief["cohort_import"] = _cohort_import_metadata(cohort_info)


def build_targeting_brief(
    *,
    business: str = "",
    profile_report: Path | None = None,
    exclude_files: list[Path] | None = None,
    regions: list[str] | None = None,
    exclude_regions: list[str] | None = None,
    industries: list[str] | None = None,
    exclude_industries: list[str] | None = None,
    include_keywords: list[str] | None = None,
    exclude_keywords: list[str] | None = None,
    peer_exclude_keywords: list[str] | None = None,
    recruiting_keywords: list[str] | None = None,
    bidding_keywords: list[str] | None = None,
    cert_keywords: list[str] | None = None,
    cert_types: list[str] | None = None,
    patent_keywords: list[str] | None = None,
    license_keywords: list[str] | None = None,
    std_keywords: list[str] | None = None,
    fair_keywords: list[str] | None = None,
    factory_keywords: list[str] | None = None,
    channel_keywords: list[str] | None = None,
    exhibitor_keywords: list[str] | None = None,
    fair_region: str | None = None,
    channel_trade_type: str | None = None,
    min_reg_capital_wan: float | None = None,
    min_paid_capital_wan: float | None = None,
    min_scale_staff: int | None = None,
    max_scale_staff: int | None = None,
    min_insured_staff: int | None = None,
    min_turnover_wan: int | None = None,
    found_after: str | None = None,
    found_before: str | None = None,
    require_high_tech: bool = False,
    require_specialized_new: bool = False,
    require_above_scale: bool = False,
    require_bidding: bool = False,
    require_contactable: bool = True,
    require_not_high_freq_contact: bool = True,
    only_manufacturers: bool = False,
    only_to_b: bool = False,
    require_customs_export: bool = False,
    require_icp: bool = False,
    financing_series: list[str] | None = None,
    target_roles: list[str] | None = None,
    discovery_context: dict[str, Any] | None = None,
    web_research_notes: list[dict[str, str]] | None = None,
    custom_filter_groups: list[dict[str, Any]] | None = None,
    tag_profile: str = "standard",
    custom_tag_groups: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build normalized targeting-brief.json supporting rich 236-field & multi-filter composite queries."""
    cohort_info = extract_from_cohort_report(profile_report) if profile_report else None

    exclusions: list[dict[str, str]] = []
    if cohort_info:
        exclusions.extend(cohort_info["exclusions"])
    for path in exclude_files or []:
        exclusions.extend(load_exclusion_file(path))

    dedup_exclusions: list[dict[str, str]] = []
    seen: set[str] = set()
    for row in exclusions:
        key = (
            normalize_credit_code(row.get("socialCreditCode", ""))
            or row.get("nameId", "").strip()
            or normalize_company_name(row.get("name", ""))
        )
        if key and key not in seen:
            seen.add(key)
            dedup_exclusions.append(row)

    merged_business = (business or "").strip() or (cohort_info["source_business"] if cohort_info else "")
    merged_regions = list(regions or []) or (cohort_info["top_regions"][:6] if cohort_info else [])
    merged_industries = list(industries or []) or (cohort_info["top_industries"][:5] if cohort_info else [])
    merged_include = _split_csv_terms(include_keywords)
    if not merged_include and cohort_info and cohort_info["top_keywords"]:
        merged_include = cohort_info["top_keywords"][:10]
    if not merged_include and merged_business:
        raw_tokens = re.findall(r"[\u4e00-\u9fffA-Za-z0-9]{2,10}", merged_business)
        stop = {"我们", "公司", "提供", "主要", "销售", "产品", "服务", "目标", "客户", "企业", "行业", "面向", "挖掘", "潜在"}
        merged_include = [t for t in dict.fromkeys(raw_tokens) if t not in stop][:8]

    merged_exclude = _split_csv_terms(exclude_keywords) or ["房地产", "物业管理", "餐饮管理", "小额贷款", "劳务派遣"]
    merged_factory_kws = _split_csv_terms(factory_keywords)
    merged_channel_kws = _split_csv_terms(channel_keywords)
    merged_exhibitor_kws = _split_csv_terms(exhibitor_keywords)
    effective_target_roles = list(target_roles) if target_roles else ["target_end_user"]
    if merged_channel_kws and not target_roles and "channel_distributor" not in effective_target_roles:
        effective_target_roles.append("channel_distributor")

    return {
        "schema_version": "2.2",
        "user_business": merged_business,
        "discovery_context": discovery_context or {
            "confirmed": False,
            "value_proposition": merged_business,
            "priority_scenarios": [],
            "target_size_preference": "",
            "exclude_giants": False,
            "typical_decision_depts": [],
            "benchmark_customers": [],
            "deal_size_band": "",
        },
        "target_roles": effective_target_roles,
        "regions": merged_regions,
        "exclude_regions": list(exclude_regions or []),
        "industries": merged_industries,
        "exclude_industries": list(exclude_industries or []),
        "include_signals": {
            "business_keywords": merged_include,
            "recruiting_keywords": _split_csv_terms(recruiting_keywords),
            "bidding_keywords": _split_csv_terms(bidding_keywords),
            "cert_keywords": _split_csv_terms(cert_keywords),
            "cert_types": _split_csv_terms(cert_types),
            "patent_keywords": _split_csv_terms(patent_keywords),
            "license_keywords": _split_csv_terms(license_keywords),
            "std_keywords": _split_csv_terms(std_keywords),
            "fair_keywords": _split_csv_terms(fair_keywords),
            "factory_keywords": merged_factory_kws,
            "channel_keywords": merged_channel_kws,
            "exhibitor_keywords": merged_exhibitor_kws,
            "fair_region": (fair_region or "").strip(),
            "channel_trade_type": (channel_trade_type or "").strip(),
        },
        "exclude_signals": {
            "name_or_business_nin": merged_exclude,
            "peer_exclude_keywords": _split_csv_terms(peer_exclude_keywords),
            "exclude_roles": ["competitor_peer", "trading_shell_or_irrelevant"],
        },
        "constraints": {
            "min_reg_capital_wan": min_reg_capital_wan,
            "min_paid_capital_wan": min_paid_capital_wan,
            "min_scale_staff": min_scale_staff,
            "max_scale_staff": max_scale_staff,
            "min_insured_staff": min_insured_staff,
            "min_turnover_wan": min_turnover_wan,
            "found_after": found_after,
            "found_before": found_before,
            "require_high_tech": bool(require_high_tech),
            "require_specialized_new": bool(require_specialized_new),
            "require_above_scale": bool(require_above_scale),
            "require_bidding": bool(require_bidding),
            "require_contactable": bool(require_contactable),
            "require_not_high_freq_contact": bool(require_not_high_freq_contact),
            "only_manufacturers": bool(only_manufacturers),
            "only_to_b": bool(only_to_b),
            "require_customs_export": bool(require_customs_export),
            "require_icp": bool(require_icp),
            "financing_series": _split_csv_terms(financing_series),
        },
        "cohort_import": _cohort_import_metadata(cohort_info),
        "web_research_notes": web_research_notes or [],
        "custom_filter_groups": custom_filter_groups or [],
        "tag_profile": (str(tag_profile or "standard").strip() or "standard"),
        "custom_tag_groups": list(custom_tag_groups or []),
        "exclusions": dedup_exclusions,
        "suspect_exclusions": detect_suspect_exclusions(dedup_exclusions),
    }


def build_exclusion_index(exclusions: list[dict[str, str]]) -> dict[str, dict[str, str]]:
    """Build fast lookup index across socialCreditCode, nameId, and normalized enterprise name."""
    by_credit: dict[str, str] = {}
    by_id: dict[str, str] = {}
    by_name: dict[str, str] = {}
    for row in exclusions:
        reason = str(row.get("reason") or "已合作/排除名单").strip()
        cc = normalize_credit_code(str(row.get("socialCreditCode") or ""))
        if cc:
            by_credit[cc] = reason
        nid = str(row.get("nameId") or "").strip()
        if nid:
            by_id[nid] = reason
        nm = normalize_company_name(str(row.get("name") or ""))
        if nm:
            by_name[nm] = reason
    return {"by_credit": by_credit, "by_id": by_id, "by_name": by_name}
