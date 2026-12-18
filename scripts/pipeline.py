#!/usr/bin/env python3
"""Multi-filter composite recall, cross-group intersection scoring, deduplication, enrichment, and classification."""

from __future__ import annotations

import asyncio
import csv
import io
import json
import math
import re
import urllib.request
import zipfile
from collections import Counter
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ai_judgments import (
    COMMERCIAL_ROLES,
    MATCH_TIERS,
    PRIORITY_LEVELS,
    export_ai_review_pack,
    verify_ai_judgments,
    verify_executive_brief,
    verify_web_intel,
)
from common import CHINA_GEO_PATH, RISK_TIER_LABELS, ROUTES, SkillError, digest, format_filter_group
from filter_compiler import compile_strategies
from mcp_client import ProspectMCPClient
from profile_bridge import build_exclusion_index, normalize_company_name, normalize_credit_code
from prospect_task.ledger import BillingUnknownLockError, BudgetExceededError, LedgerMismatchError, QueryLedger
from risk_time_split import analyze_risk_bundle_dual

_DISTRIBUTOR_HINTS = ("贸易", "商贸", "经销", "代理", "供应链管理", "进出口", "商行", "百货", "批发")
_FACTORY_HINTS = ("制造", "工业", "装备", "精密", "电子", "材料", "新能源", "智能", "医药", "生物", "科技", "自动化")
_BAD_STATUS_HINTS = ("注销", "吊销", "迁出", "停业", "清算")
_DEDICATED_SOURCING_CHANNELS = frozenset({"search_factories", "search_channels", "search_exhibitors"})
ASYNC_EXPORT_THRESHOLD = 1000
_TERMINAL_FAIL_TOKENS = ("FAIL", "ERROR", "CANCEL", "失败", "异常", "取消")

_AMBIGUOUS_CITY_SHORTS = frozenset({
    "海南", "吉林", "大同", "和平", "兴安", "朝阳", "光明", "长治", "白银", "黑河",
    "黄山", "泰山", "丽水", "新余", "吉安", "鹰潭", "上饶", "南平", "三明", "龙岩",
    "宣城", "六安", "中卫", "固原", "海东", "海西", "海北", "黄南", "果洛", "玉树",
    "和田", "阿勒", "兴安", "日照", "商丘", "淮北", "淮南", "保山", "临沧", "普洱",
})
_GEO_LOOKUP_CACHE: dict[str, Any] | None = None


def _load_geo_lookup() -> dict[str, Any]:
    global _GEO_LOOKUP_CACHE
    if _GEO_LOOKUP_CACHE is not None:
        return _GEO_LOOKUP_CACHE
    if not CHINA_GEO_PATH.is_file():
        _GEO_LOOKUP_CACHE = {
            "provinces": {},
            "aliases": {},
            "full_cities": [],
            "short_cities": {},
        }
        return _GEO_LOOKUP_CACHE
    raw = json.loads(CHINA_GEO_PATH.read_text(encoding="utf-8"))
    cities_db = raw.get("cities") or {}
    full_cities = sorted(
        (c for c in cities_db.keys() if c.endswith(("市", "自治州", "地区", "盟")) and len(c) >= 3),
        key=len,
        reverse=True,
    )
    short_cities: dict[str, str] = {}
    for c in full_cities:
        for suf in ("市", "自治州", "地区", "盟"):
            if c.endswith(suf) and len(c) > len(suf) + 1:
                short = c[: -len(suf)]
                if len(short) >= 2 and short not in _AMBIGUOUS_CITY_SHORTS:
                    short_cities.setdefault(short, c)
    _GEO_LOOKUP_CACHE = {
        "provinces": raw.get("provinces") or {},
        "aliases": raw.get("province_aliases") or {},
        "full_cities": full_cities,
        "short_cities": short_cities,
    }
    return _GEO_LOOKUP_CACHE


def _infer_location_from_name_and_brief(name: str, brief: dict[str, Any]) -> tuple[str, str, str]:
    """Infer (province, city, location_source) from company name and targeting brief regions."""
    geo = _load_geo_lookup()
    aliases: dict[str, str] = geo["aliases"]
    full_cities: list[str] = geo["full_cities"]
    short_cities: dict[str, str] = geo["short_cities"]

    brief_city_to_prov: dict[str, str] = {}
    brief_provs: list[str] = []
    for raw_reg in brief.get("regions") or []:
        parts = [p.strip() for p in re.split(r"[,，/]+", str(raw_reg)) if p.strip()]
        if not parts:
            continue
        norm_p = aliases.get(parts[0], parts[0])
        if norm_p and norm_p not in brief_provs:
            brief_provs.append(norm_p)
        if len(parts) >= 2:
            raw_c = parts[1]
            full_c = raw_c if raw_c.endswith(("市", "自治州", "地区", "盟")) else f"{raw_c}市"
            brief_city_to_prov[full_c] = norm_p
            short_c = raw_c[: -1] if raw_c.endswith("市") else raw_c
            if len(short_c) >= 2:
                brief_city_to_prov[short_c] = norm_p

    matched_prov = ""
    for alias, canon in sorted(aliases.items(), key=lambda kv: len(kv[0]), reverse=True):
        if len(alias) >= 2 and alias in name:
            matched_prov = canon
            break

    matched_city = ""
    # 1. Explicit full city suffix anywhere in name (e.g. 深圳市 / 苏州市)
    for fc in full_cities:
        if fc in name:
            matched_city = fc
            break

    # 2. Cities explicitly listed in targeting_brief regions (even without "市" suffix, e.g. 惠州亿纬锂能)
    if brief_city_to_prov:
        if matched_city and not matched_prov:
            matched_prov = brief_city_to_prov.get(matched_city, "")
        if not matched_city:
            for short_c, p_canon in sorted(brief_city_to_prov.items(), key=lambda kv: len(kv[0]), reverse=True):
                if short_c in name:
                    matched_city = short_c if short_c.endswith(("市", "自治州", "地区", "盟")) else f"{short_c}市"
                    if not matched_prov:
                        matched_prov = p_canon
                    break

    # 3. Any known city short prefix occurring in the leading 6 chars (or right after province)
    if not matched_city:
        lead = name[:8]
        for short_c, full_c in sorted(short_cities.items(), key=lambda kv: len(kv[0]), reverse=True):
            if short_c in lead:
                matched_city = full_c
                break

    if matched_city in {"北京市", "上海市", "天津市", "重庆市"} and not matched_prov:
        matched_prov = matched_city
    if not matched_prov and len(brief_provs) == 1:
        matched_prov = brief_provs[0]

    src = "名称/筛选口径推断" if (matched_city or matched_prov) else "待照面核实"
    return matched_prov or "-", matched_city or "-", src


def _fmt_capital(reg_capital: Any, raw_value: Any = None, raw_coin: Any = None) -> tuple[str, float | None]:
    from decimal import Decimal, InvalidOperation

    def _fmt_num(val: Any, coin: str) -> tuple[str, float | None]:
        try:
            dec = Decimal(str(val))
        except InvalidOperation:
            return "-", None
        if not dec.is_finite():
            return "-", None
        num = float(dec)
        # HandaaS enterprise_base regCapital.value is typically in 元 (e.g. 9117200000 = 911,720 万元)
        if dec >= Decimal("10000"):
            wan = (dec / Decimal("10000")).normalize()
            wan_txt = format(wan, "f")
            if "." in wan_txt:
                wan_txt = wan_txt.rstrip("0").rstrip(".")
            if "." not in wan_txt:
                wan_txt = f"{int(wan_txt):,}"
            return f"{wan_txt}万元({coin})", num
        plain = format(dec.normalize(), "f")
        if "." in plain:
            plain = plain.rstrip("0").rstrip(".")
        return f"{plain}({coin})", num

    if isinstance(reg_capital, dict):
        origin = str(reg_capital.get("origin") or "").strip()
        val = reg_capital.get("value")
        coin = str(reg_capital.get("coinType") or "人民币").strip()
        num = float(val) if isinstance(val, (int, float)) else None
        if origin:
            return origin, num
        if isinstance(val, (int, float)):
            return _fmt_num(val, coin)
    if isinstance(raw_value, (int, float)):
        coin = str(raw_coin or "人民币").strip()
        return _fmt_num(raw_value, coin)
    return "-", None


def _candidate_dedup_key(name: str, credit: str, nid: str) -> str:
    cc = normalize_credit_code(credit)
    if cc:
        return f"cc:{cc}"
    if nid and nid.strip():
        return f"id:{nid.strip()}"
    return f"nm:{normalize_company_name(name)}"


def _evaluate_candidate_dual_risk(
    litigation_raw: dict[str, Any] | None = None,
    anomalies_raw: dict[str, Any] | None = None,
    *,
    months: int = 12,
) -> dict[str, Any]:
    """Stratify Current/Recent-12m active risks vs Historical resolved risks via risk_time_split.

    Only Current red-line risks (当前失信/限高/仍在列经营异常/近12月新增被执行) trigger bad-debt exclusion;
    historical-only resolved risks (已移出经营异常 / 12个月前已结记录) are preserved without false exclusion.
    """
    lit = litigation_raw if isinstance(litigation_raw, dict) else {}
    anom = anomalies_raw if isinstance(anomalies_raw, dict) else {}
    dual = analyze_risk_bundle_dual(litigation_profile=lit, anomalies=anom, months=months)

    dims = dual.get("dimensions") or {}
    active_anom = int((dims.get("anomalies") or {}).get("active_in_list") or 0)
    ed_cnt = int(lit.get("edTotal") or lit.get("dishonestCount") or 0)
    lim_cnt = int(lit.get("limitedTotal") or lit.get("limitHighCount") or 0)
    cur_enf = int((dims.get("enforcement") or {}).get("current") or 0)

    redline_reasons: list[str] = []
    if ed_cnt > 0:
        redline_reasons.append(f"当前失信被执行人 {ed_cnt} 条")
    if lim_cnt > 0:
        redline_reasons.append(f"当前限制高消费 {lim_cnt} 条")
    if active_anom > 0:
        redline_reasons.append(f"当前仍在列经营异常 {active_anom} 条")
    if cur_enf > 0:
        redline_reasons.append(f"近12个月新增被执行人 {cur_enf} 条")

    if redline_reasons:
        risk_tier = "redline_excluded"
    elif int(dual.get("current_count") or 0) > 0:
        risk_tier = "current_watch"
    elif int(dual.get("historical_count") or 0) > 0:
        risk_tier = "historical_only"
    else:
        risk_tier = "clean"

    cur_items = list(dual.get("current_items") or [])
    hist_items = list(dual.get("historical_items") or [])
    cur_summary = "；".join(str(x.get("label") or "") for x in cur_items[:4] if x.get("label")) or "当前存续及近12个月未检出新增实质风险"
    hist_summary = "；".join(str(x.get("label") or "") for x in hist_items[:4] if x.get("label")) or "未检出12个月前历史风险记录"

    return {
        "risk_checked": True,
        "risk_tier": risk_tier,
        "risk_tier_cn": RISK_TIER_LABELS.get(risk_tier, risk_tier),
        "cutoff_date": dual.get("cutoff_date") or "",
        "months": int(dual.get("months") or months),
        "verdict": dual.get("verdict") or "",
        "current_count": len(cur_items),
        "historical_count": len(hist_items),
        "current_items": cur_items,
        "historical_items": hist_items,
        "dimensions": dims,
        "active_anomaly_count": active_anom,
        "current_severe_litigation_count": ed_cnt + lim_cnt + cur_enf,
        "redline_reasons": redline_reasons,
        "current_summary": cur_summary,
        "historical_summary": hist_summary,
    }


def _apply_risk_watchout_prefix(watchouts: str, dual: dict[str, Any] | None) -> str:
    if not isinstance(dual, dict) or not dual.get("risk_checked"):
        return watchouts
    rt = str(dual.get("risk_tier") or "")
    if rt == "current_watch":
        prefix = f"【当前/近12月一般涉诉关注】{dual.get('current_summary', '-')}"
        if int(dual.get("historical_count") or 0) > 0:
            prefix += f"（另存12月前历史记录 {dual['historical_count']} 项，已区分）"
        return f"{prefix}；{watchouts}" if watchouts and watchouts != "-" else prefix
    if rt == "historical_only":
        prefix = f"【当前清洁·仅存历史已结记录】{dual.get('historical_summary', '-')}（已移出/超12月窗口，正常保留未误杀）"
        return f"{prefix}；{watchouts}" if watchouts and watchouts != "-" else prefix
    return watchouts


def _rule_classify_candidate(cand: dict[str, Any], brief: dict[str, Any]) -> dict[str, Any]:
    """Deterministic structural fallback when host-LLM semantic review is still pending."""
    name = cand.get("name") or ""
    scope = cand.get("business_scope") or ""
    tags = cand.get("business_tags") or []
    quals = cand.get("qualifications") or []
    channels = cand.get("recall_channels") or []
    matched_groups = cand.get("matched_filter_groups") or []
    matched_groups_cn = [format_filter_group(g) for g in matched_groups]
    channel_types = cand.get("channel_types") or []
    biz_kws = [str(k) for k in ((brief.get("include_signals") or {}).get("business_keywords") or [])]
    target_roles = set(brief.get("target_roles") or ["target_end_user"])
    dual_risk = cand.get("risk_dual_track") if isinstance(cand.get("risk_dual_track"), dict) else None

    if cand.get("hit_negative_diff_group"):
        return {
            "commercial_role": "competitor_peer",
            "commercial_role_cn": COMMERCIAL_ROLES["competitor_peer"],
            "tier": "C",
            "tier_cn": MATCH_TIERS["C"],
            "priority": "P3",
            "priority_cn": PRIORITY_LEVELS["P3"],
            "ai_business_summary": "【多维差集隔离】命中疑似同行/竞品差集排噪特征。",
            "match_reason": f"正向命中：{'、'.join(matched_groups_cn) or '-'}；同时命中差集排噪组，已隔离防止误触同行。",
            "scenario_pain_fit": "疑似提供同类方案或同赛道设备，暂不作为终端直客推进。",
            "target_department": "生态合作/战略部（仅需评估伙伴关系时）",
            "active_signals_summary": "、".join(matched_groups_cn) or "-",
            "watchouts": "存在同行竞争风险，切勿直接发送终端报价方案。",
            "first_call_questions": ["核实贵司是自研销售同类产品，还是作为下游集成/终端使用方采购？"],
            "evidence_fields": sorted(cand.get("available_evidence_fields") or ["name"])[:4],
            "reviewed_by": "structural_rule_fallback",
        }

    haystack = " ".join([name, scope, " ".join(tags), " ".join(cand.get("evidence_snippets") or [])])
    matched_kws = [kw for kw in biz_kws if kw and kw in haystack]

    is_from_channel_sourcing = "search_channels" in matched_groups
    is_distributor = bool(channel_types) or is_from_channel_sourcing or (
        any(h in name for h in _DISTRIBUTOR_HINTS) and not any(h in name for h in _FACTORY_HINTS)
    )
    if is_distributor:
        if "channel_distributor" in target_roles:
            group_hits_c = len(matched_groups)
            c_tier = "A" if group_hits_c >= 2 else "B"
            c_prio = "P1" if group_hits_c >= 2 else "P2"
            base_watch = "属渠道经销/代理合作对象，首通建议确认授权区域、现有合作品牌与经销返点模式。"
            return {
                "commercial_role": "channel_distributor",
                "commercial_role_cn": COMMERCIAL_ROLES["channel_distributor"],
                "tier": c_tier,
                "tier_cn": MATCH_TIERS[c_tier],
                "priority": c_prio,
                "priority_cn": PRIORITY_LEVELS[c_prio],
                "ai_business_summary": f"【渠道定向召回】主营涵盖{'、'.join((tags or matched_kws)[:4]) or '目标品类经销代理'}，具备区域分销合作潜力。",
                "match_reason": f"命中信号维度：{'、'.join(matched_groups_cn or channels) or '-'}；符合本次定向拓展的区域渠道/经销代理画像。",
                "scenario_pain_fit": "适合纳入区域代理/经销合作或供应链协同渠道拓展队列。",
                "target_department": "渠道合作部 / 招商经理 / 采购负责人",
                "active_signals_summary": "；".join((cand.get("evidence_snippets") or [])[:2]) or ("、".join(matched_groups_cn) or "-"),
                "watchouts": _apply_risk_watchout_prefix(base_watch, dual_risk),
                "first_call_questions": [
                    "核实贵司当前重点覆盖的终端客户区域、主营代理品类及经销合作准入标准？",
                ],
                "evidence_fields": sorted(cand.get("available_evidence_fields") or ["name"])[:4],
                "reviewed_by": "structural_rule_fallback",
            }
        return {
            "commercial_role": "channel_distributor",
            "commercial_role_cn": COMMERCIAL_ROLES["channel_distributor"],
            "tier": "C",
            "tier_cn": MATCH_TIERS["C"],
            "priority": "P3",
            "priority_cn": PRIORITY_LEVELS["P3"],
            "ai_business_summary": "【角色初筛隔离】名称或渠道记录显示偏向经销/贸易流通属性。",
            "match_reason": f"命中条件组：{'、'.join(matched_groups_cn or channels) or '-'}；检测到贸易/渠道特征，隔离至渠道池供复核。",
            "scenario_pain_fit": "偏向经销代理或贸易分销，非终端自用工厂。",
            "target_department": "渠道/招商合作部门",
            "active_signals_summary": "、".join(channels) or "-",
            "watchouts": "若本批仅做终端直客拓客，应跳过此主体。",
            "first_call_questions": ["贵司目前以自产终端使用为主，还是以代理经销配套为主？"],
            "evidence_fields": sorted(cand.get("available_evidence_fields") or ["name"])[:4],
            "reviewed_by": "structural_rule_fallback",
        }

    group_hits = len(matched_groups)
    enrich_lvl = str(cand.get("enrichment_level") or "")
    if enrich_lvl == "filter_tagged":
        loc_src = cand.get("location_source") or "高筛区域精准归属"
        ftags = list(cand.get("filter_tags") or [])
        all_tags = list(dict.fromkeys([*quals, *tags, *ftags]))
        scale_str = str(cand.get("scale") or "-")
        cap_str = str(cand.get("reg_capital_display") or "-")
        tag_desc = "、".join(all_tags[:5]) or "目标行业合规属性"
        size_parts = []
        if scale_str not in ("", "-"):
            size_parts.append(f"规模：{scale_str}")
        if cap_str not in ("", "-"):
            size_parts.append(f"注册资本：{cap_str}")
        size_txt = ("（" + "，".join(size_parts) + "）") if size_parts else ""

        if group_hits >= 2:
            tier = "A"
            prio = "P0" if group_hits >= 3 else "P1"
            summary = f"【高筛集合打标·多维交叉{group_hits}维】已通过高筛条件组标定「{tag_desc}」{size_txt}。"
        else:
            tier = "B"
            prio = "P2"
            summary = f"【高筛集合打标·全池标签覆盖】契合「{brief.get('user_business') or '目标业务'}」并标定「{tag_desc}」{size_txt}。"

        reason = (
            f"命中{'、'.join(matched_groups_cn) or '目标行业与区域画像'}；"
            f"高筛集合核验标签：{'、'.join(quals or all_tags) or '基础合规主体'}{size_txt}，"
            f"已落点区域分布地图与全量跟进表（{loc_src}）。"
        )
        disc_depts = (brief.get("discovery_context") or {}).get("typical_decision_depts") or []
        if disc_depts:
            dept = " / ".join(disc_depts[:3])
        elif "大型" in scale_str:
            dept = "设备采购部 / 工艺工程部 / 品质管理部"
        elif "中型" in scale_str:
            dept = "生产制造部 / 采购经理 / 质量负责人"
        else:
            dept = "生产/工程/采购对应部门"
        return {
            "commercial_role": "target_end_user",
            "commercial_role_cn": COMMERCIAL_ROLES["target_end_user"],
            "tier": tier,
            "tier_cn": MATCH_TIERS[tier],
            "priority": prio,
            "priority_cn": PRIORITY_LEVELS[prio],
            "ai_business_summary": summary,
            "match_reason": reason,
            "scenario_pain_fit": f"契合「{brief.get('user_business') or '目标业务'}」对应制造产线与工艺升级场景。",
            "target_department": dept,
            "active_signals_summary": "；".join((cand.get("evidence_snippets") or [])[:2]) or "-",
            "watchouts": "由高筛条件组集合核验完成全池标签与体量分档（未逐企调高额单企明细）；重点推进前建议结合大屏体量筛选并核实具体业务部门。",
            "first_call_questions": [
                "确认贵司当前核心产线/业务环节与我方产品场景匹配度，以及对应技术评估部门。",
            ],
            "evidence_fields": sorted(cand.get("available_evidence_fields") or ["name", "matched_filter_groups", "filter_tags"])[:5],
            "reviewed_by": "filter_tag_rule",
        }

    if enrich_lvl == "recall_only":
        loc_src = cand.get("location_source") or "企业名称与区域标签定位"
        if group_hits >= 2:
            tier = "A"
            prio = "P1"
            summary = f"【多维信号交叉·{group_hits}维命中】同时契合目标行业与活跃商机特征，建议纳入优先核验梯队。"
            reason = (
                f"跨维度命中 {group_hits} 项核心业务与活跃信号（{'、'.join(matched_groups_cn)}），"
                f"具备较高场景契合度；已落点区域分布地图（{loc_src}），建议推进前补充经营细节。"
            )
        else:
            tier = "B"
            prio = "P2"
            summary = f"【目标生态名录】符合「{brief.get('user_business') or '目标客户画像'}」核心行业与区域特征。"
            reason = (
                f"命中「{'、'.join(matched_groups_cn) or '目标行业与区域画像'}」，"
                f"已纳入全量区域分布地图与客户跟进清单（{loc_src}），建议结合企业体量与产线情况分层推进。"
            )
        disc_depts = (brief.get("discovery_context") or {}).get("typical_decision_depts") or []
        return {
            "commercial_role": "target_end_user",
            "commercial_role_cn": COMMERCIAL_ROLES["target_end_user"],
            "tier": tier,
            "tier_cn": MATCH_TIERS[tier],
            "priority": prio,
            "priority_cn": PRIORITY_LEVELS[prio],
            "ai_business_summary": summary,
            "match_reason": reason,
            "scenario_pain_fit": f"契合「{brief.get('user_business') or '目标业务'}」对应制造产线与工艺升级场景。",
            "target_department": " / ".join(disc_depts[:3]) if disc_depts else "生产/工程/采购对应部门",
            "active_signals_summary": "；".join((cand.get("evidence_snippets") or [])[:2]) or "-",
            "watchouts": "基础目标名录覆盖企业（尚未补充单企经营规模与风险明细），发起正式商务触达前建议核实经营状态与对应业务部门。",
            "first_call_questions": [
                "确认贵司当前核心产线/业务环节与我方产品场景匹配度，以及对应技术评估部门。",
            ],
            "evidence_fields": sorted(cand.get("available_evidence_fields") or ["name", "matched_filter_groups"])[:4],
            "reviewed_by": "full_pool_recall_rule",
        }

    evidence_strength = (
        (2 if group_hits >= 2 else 0)
        + min(2, len(matched_kws))
        + (1 if len(channels) >= 2 else 0)
        + (1 if quals else 0)
        + (1 if cand.get("has_factory_evidence") or cand.get("has_bidding_evidence") or cand.get("has_recruitment_evidence") else 0)
    )
    if group_hits >= 2 or evidence_strength >= 4:
        tier = "A"
        prio = "P0" if group_hits >= 3 else "P1"
        cross_tag = f"多维商机交叉验证({group_hits}维) + " if group_hits >= 2 else ""
        summary = f"【结构化商机初筛】{cross_tag}主营命中{'、'.join(matched_kws[:4]) or '核心业务画像'}，具备较强结构化经营证据。"
    else:
        tier = "B"
        prio = "P2"
        summary = f"【结构化商机初筛】命中{'、'.join(matched_groups_cn[:2]) or '目标行业画像'}，建议结合首通核实具体产线与采购需求。"

    scale_str = str(cand.get("scale") or "")
    disc_depts = (brief.get("discovery_context") or {}).get("typical_decision_depts") or []
    if disc_depts:
        default_dept = " / ".join(disc_depts[:3])
    elif "大型" in scale_str:
        default_dept = "设备采购部 / 工艺工程部 / 品质管理部"
    elif "中型" in scale_str:
        default_dept = "生产制造部 / 采购经理 / 质量负责人"
    else:
        default_dept = "总经理 / 生产厂长 / 核心采购负责人"

    role = "oem_odm_manufacturer" if cand.get("has_factory_evidence") and "代工" in haystack else "target_end_user"
    return {
        "commercial_role": role,
        "commercial_role_cn": COMMERCIAL_ROLES[role],
        "tier": tier,
        "tier_cn": MATCH_TIERS[tier],
        "priority": prio,
        "priority_cn": PRIORITY_LEVELS[prio],
        "ai_business_summary": summary,
        "match_reason": (
            f"命中高筛组({group_hits}组)：{'、'.join(matched_groups_cn) or '、'.join(channels) or '-'}；"
            f"资质：{'、'.join(quals) or '常规企业'}；命中词：{'、'.join(matched_kws[:4]) or '-'}。"
        ),
        "scenario_pain_fit": f"经营证据命中「{'、'.join(matched_kws[:3]) or '目标行业场景'}」，建议结合首通核实具体业务切入点。",
        "target_department": default_dept,
        "active_signals_summary": "；".join((cand.get("evidence_snippets") or [])[:2]) or "-",
        "watchouts": _apply_risk_watchout_prefix("当前为结构化商机初筛结果，建议首通核实具体产线规模与采购周期。", dual_risk),
        "first_call_questions": [
            f"核实贵司当前在{'、'.join(matched_kws[:2]) or '核心业务产线'}环节的现有方案与选型标准。",
            "确认负责采购或技术评估的对应部门与年度规划节奏。",
        ],
        "evidence_fields": sorted(cand.get("available_evidence_fields") or ["name"])[:4],
        "reviewed_by": "structural_rule_fallback",
    }


def _finalize_candidate_records(
    raw_candidates: list[dict[str, Any]],
    *,
    brief: dict[str, Any],
    strategy_bundle: dict[str, Any],
    selected_tier: str,
    pool_total: int | None,
    group_stats: list[dict[str, Any]] | None = None,
    negative_diff_keys: set[str] | None = None,
    ai_judgments_raw: dict[str, Any] | None = None,
    web_intel_raw: dict[str, Any] | None = None,
    executive_brief_raw: dict[str, Any] | None = None,
    ledger_stats: dict[str, Any] | None = None,
    products_called: list[str] | None = None,
    synthetic_demo: bool = False,
    export_mode: str = "sampled",
    async_export_tasks: list[dict[str, Any]] | None = None,
    tag_group_stats: list[dict[str, Any]] | None = None,
    tam_funnel: list[dict[str, Any]] | None = None,
    sourcing_channel_stats: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Deduplicate, score multi-filter intersections, exclude, run AI/Web gates, and classify 4 buckets."""
    excl_index = build_exclusion_index(list(brief.get("exclusions") or []))
    neg_keys = negative_diff_keys or set()
    mf_plan = strategy_bundle.get("multi_filter_plan") or {}
    composite_mode = str(mf_plan.get("composite_mode") or "weighted_overlap")
    min_group_hits = int(mf_plan.get("min_group_hits") or 2)
    target_roles = set(brief.get("target_roles") or ["target_end_user"])

    # 1. Deduplicate and aggregate multi-filter hits & weights
    merged: dict[str, dict[str, Any]] = {}
    duplicate_records: list[dict[str, Any]] = []
    for item in raw_candidates:
        name = str(item.get("name") or "").strip()
        credit = str(item.get("socialCreditCode") or item.get("socialCode") or "").strip()
        nid = str(item.get("nameId") or item.get("_id") or item.get("enterpriseId") or "").strip()
        if not (name or credit or nid):
            continue
        key = _candidate_dedup_key(name, credit, nid)
        item_groups = list(item.get("matched_filter_groups") or [])
        item_weight = float(item.get("composite_score") or 0.0)

        if key in merged:
            existing = merged[key]
            for ch in item.get("recall_channels") or []:
                if ch not in existing["recall_channels"]:
                    existing["recall_channels"].append(ch)
            for grp in item_groups:
                if grp not in existing["matched_filter_groups"]:
                    existing["matched_filter_groups"].append(grp)
                    existing["composite_score"] = round(existing["composite_score"] + (item_weight or 1.5), 2)
            for sn in item.get("evidence_snippets") or []:
                if sn not in existing["evidence_snippets"]:
                    existing["evidence_snippets"].append(sn)
            for ev in item.get("evidence_details") or []:
                existing["evidence_details"].append(ev)
            for tg in item.get("business_tags") or []:
                if tg not in existing["business_tags"]:
                    existing["business_tags"].append(tg)
            for ql in item.get("qualifications") or []:
                if ql not in existing["qualifications"]:
                    existing["qualifications"].append(ql)
            for ft in item.get("filter_tags") or []:
                if ft not in existing["filter_tags"]:
                    existing["filter_tags"].append(ft)
            if not existing["socialCreditCode"] and credit:
                existing["socialCreditCode"] = credit
            if not existing["nameId"] and nid:
                existing["nameId"] = nid
            if not existing.get("risk_dual_track") and isinstance(item.get("risk_dual_track"), dict):
                existing["risk_dual_track"] = item["risk_dual_track"]
            duplicate_records.append({
                "name": name or existing["name"],
                "socialCreditCode": credit or existing["socialCreditCode"] or "-",
                "exclude_category": "多高筛/多通道重复命中合并（交叉加权）",
                "exclude_reason": f"与 {existing['name']} 为同一主体，已合并并叠加信号：{'、'.join(item_groups or item.get('recall_channels') or [])}",
            })
            continue

        merged[key] = {
            "candidate_id": f"C{len(merged) + 1:04d}",
            "dedup_key": key,
            "name": name,
            "socialCreditCode": credit,
            "nameId": nid,
            "oper_status": str(item.get("oper_status") or "营业"),
            "province": str(item.get("province") or "-"),
            "city": str(item.get("city") or "-"),
            "district": str(item.get("district") or "-"),
            "industry": str(item.get("industry") or "-"),
            "scale": str(item.get("scale") or "-"),
            "found_time": str(item.get("found_time") or "-"),
            "reg_capital_display": str(item.get("reg_capital_display") or "-"),
            "reg_capital_num": item.get("reg_capital_num"),
            "business_scope": str(item.get("business_scope") or ""),
            "business_tags": list(item.get("business_tags") or []),
            "qualifications": list(item.get("qualifications") or []),
            "filter_tags": list(item.get("filter_tags") or []),
            "recall_channels": list(item.get("recall_channels") or []),
            "matched_filter_groups": list(item_groups),
            "composite_score": round(item_weight or (2.0 if item_groups else 1.0), 2),
            "hit_negative_diff_group": (key in neg_keys) or bool(item.get("hit_negative_diff_group")),
            "evidence_snippets": list(item.get("evidence_snippets") or []),
            "evidence_details": list(item.get("evidence_details") or []),
            "channel_types": list(item.get("channel_types") or []),
            "has_factory_evidence": bool(item.get("has_factory_evidence")),
            "has_bidding_evidence": bool(item.get("has_bidding_evidence")),
            "has_recruitment_evidence": bool(item.get("has_recruitment_evidence")),
            "is_anomaly": bool(item.get("is_anomaly")),
            "anomaly_count": int(item.get("anomaly_count") or 0),
            "litigation_severe_count": int(item.get("litigation_severe_count") or 0),
            "risk_dual_track": item.get("risk_dual_track") if isinstance(item.get("risk_dual_track"), dict) else None,
            "homepage": str(item.get("homepage") or "-"),
            "office_address": str(item.get("office_address") or "-"),
            "enrichment_level": str(item.get("enrichment_level") or ("recall_only" if not synthetic_demo and not item.get("business_scope") and not item.get("socialCreditCode") else "standard")),
            "location_source": str(item.get("location_source") or ("工商照面实核" if item.get("business_scope") else "高筛归属")),
            "available_evidence_fields": set(item.get("available_evidence_fields") or ["name"]),
        }

    # Finalize matched_group_count & sort by multi-filter composite score descending
    ordered_merged = sorted(
        merged.values(),
        key=lambda c: (-len(c["matched_filter_groups"]), -c["composite_score"], c["candidate_id"]),
    )
    for idx, c in enumerate(ordered_merged, 1):
        c["candidate_id"] = f"C{idx:04d}"
        c["matched_group_count"] = len(c["matched_filter_groups"])
        if c["matched_group_count"] >= 2:
            c["available_evidence_fields"].add("matched_filter_groups")

    # 2. Exclusion checks (existing customers, abnormal status, risk, intersection mode threshold)
    active_candidates: list[dict[str, Any]] = []
    excluded_records: list[dict[str, Any]] = list(duplicate_records)
    for cand in ordered_merged:
        cc = normalize_credit_code(cand["socialCreditCode"])
        nid = cand["nameId"].strip()
        nm = normalize_company_name(cand["name"])

        excl_reason = (
            excl_index["by_credit"].get(cc)
            or excl_index["by_id"].get(nid)
            or excl_index["by_name"].get(nm)
        )
        if excl_reason:
            cand["bucket"] = "excluded"
            excluded_records.append({
                "name": cand["name"],
                "socialCreditCode": cand["socialCreditCode"] or "-",
                "exclude_category": "存量客户/排除名单命中",
                "exclude_reason": excl_reason,
            })
            continue

        if any(bad in cand["oper_status"] for bad in _BAD_STATUS_HINTS):
            cand["bucket"] = "excluded"
            excluded_records.append({
                "name": cand["name"],
                "socialCreditCode": cand["socialCreditCode"] or "-",
                "exclude_category": "异常经营状态剔除",
                "exclude_reason": f"工商状态为 {cand['oper_status']}",
            })
            continue

        if not cand["name"]:
            # Un-hydrated nameId-only exhibitor record: never leak blank-name shells into deliverables
            continue

        dual_risk = cand.get("risk_dual_track") if isinstance(cand.get("risk_dual_track"), dict) else None
        if dual_risk and dual_risk.get("risk_checked"):
            if dual_risk.get("risk_tier") == "redline_excluded":
                cand["bucket"] = "excluded"
                rl_reasons = list(dual_risk.get("redline_reasons") or [])
                reason_txt = "；".join(rl_reasons) or str(dual_risk.get("current_summary") or "存在当前高危红线风险")
                if int(dual_risk.get("historical_count") or 0) > 0:
                    reason_txt += f"（另存12月前历史记录 {dual_risk['historical_count']} 项，已独立区分）"
                excluded_records.append({
                    "name": cand["name"],
                    "socialCreditCode": cand["socialCreditCode"] or "-",
                    "exclude_category": "当前高危风险剔除（近12月/在列红线）",
                    "exclude_reason": reason_txt,
                })
                continue
        elif cand["is_anomaly"] or cand["anomaly_count"] > 0 or cand["litigation_severe_count"] > 0:
            cand["bucket"] = "excluded"
            reasons = []
            if cand["is_anomaly"] or cand["anomaly_count"] > 0:
                reasons.append(f"存在当前经营异常({cand['anomaly_count'] or 1}条)")
            if cand["litigation_severe_count"] > 0:
                reasons.append(f"存在失信/限高/近12月被执行风险({cand['litigation_severe_count']}条)")
            excluded_records.append({
                "name": cand["name"],
                "socialCreditCode": cand["socialCreditCode"] or "-",
                "exclude_category": "当前高危风险剔除（近12月/在列红线）",
                "exclude_reason": "；".join(reasons),
            })
            continue

        if (
            composite_mode == "anchor_intersection"
            and mf_plan.get("positive_group_count", 1) >= 2
            and ("G1_core_scene" not in cand["matched_filter_groups"] or cand["matched_group_count"] < min_group_hits)
        ):
            grp_cn = "、".join(format_filter_group(g) for g in cand["matched_filter_groups"]) or "-"
            cand["bucket"] = "excluded"
            excluded_records.append({
                "name": cand["name"],
                "socialCreditCode": cand["socialCreditCode"] or "-",
                "exclude_category": f"核心主画像交集门槛过滤（需命中核心行业组且≥{min_group_hits}组）",
                "exclude_reason": f"命中信号组为 {grp_cn}，未同时满足核心行业与主营业务锚点及 ≥{min_group_hits} 组交叉验证",
            })
            continue

        if (
            composite_mode == "intersection"
            and mf_plan.get("positive_group_count", 1) >= min_group_hits
            and cand["matched_group_count"] < min_group_hits
        ):
            grp_cn = "、".join(format_filter_group(g) for g in cand["matched_filter_groups"]) or "-"
            cand["bucket"] = "excluded"
            excluded_records.append({
                "name": cand["name"],
                "socialCreditCode": cand["socialCreditCode"] or "-",
                "exclude_category": f"严选交集门槛过滤（<{min_group_hits}组）",
                "exclude_reason": f"仅命中 {cand['matched_group_count']} 个商机信号组（{grp_cn}），未达到多维信号严选交集 ≥{min_group_hits} 组交叉门槛",
            })
            continue

        cand["bucket"] = "active"
        active_candidates.append(cand)

    # 3. Canonical snapshot SHA-256 for AI review gate
    snapshot_payload = [
        {
            "candidate_id": c["candidate_id"],
            "name": c["name"],
            "socialCreditCode": c["socialCreditCode"],
            "industry": c["industry"],
            "groups": sorted(c["matched_filter_groups"]),
            "tags": sorted(c["business_tags"]),
            "quals": sorted(c["qualifications"]),
            "filter_tags": sorted(c.get("filter_tags") or []),
        }
        for c in active_candidates
    ]
    source_sha256 = digest(snapshot_payload)
    by_id = {c["candidate_id"]: c for c in active_candidates}

    verified_ai = (
        verify_ai_judgments(ai_judgments_raw, expected_source_sha256=source_sha256, candidates_by_id=by_id)
        if ai_judgments_raw is not None
        else {}
    )
    verified_web = (
        verify_web_intel(web_intel_raw, candidates_by_id=by_id)
        if web_intel_raw is not None
        else {}
    )
    verified_exec = verify_executive_brief(executive_brief_raw) if executive_brief_raw is not None else None

    # 4. Classify into 4 buckets
    tier_a: list[dict[str, Any]] = []
    tier_b: list[dict[str, Any]] = []
    isolated_peers_channels: list[dict[str, Any]] = []

    for cand in active_candidates:
        cid = cand["candidate_id"]
        judgment = verified_ai.get(cid) or _rule_classify_candidate(cand, brief)
        web_info = verified_web.get(cid)
        cand.update(judgment)
        if web_info:
            cand["web_intel_summary"] = f"[{web_info['observed_date']}] {web_info['summary']}"
            cand["web_intel_urls"] = web_info["source_urls"]
            cand["web_intel_date"] = web_info["observed_date"]
        else:
            cand["web_intel_summary"] = "-"
            cand["web_intel_urls"] = []
            cand["web_intel_date"] = "-"

        if judgment["tier"] == "D" or judgment["commercial_role"] == "trading_shell_or_irrelevant":
            cand["bucket"] = "excluded"
            excluded_records.append({
                "name": cand["name"],
                "socialCreditCode": cand["socialCreditCode"] or "-",
                "exclude_category": "语义复核排除（不相关/空壳）",
                "exclude_reason": judgment["match_reason"],
            })
        elif (
            judgment["tier"] == "C"
            or judgment["commercial_role"] == "competitor_peer"
            or (
                judgment["commercial_role"] == "channel_distributor"
                and "channel_distributor" not in target_roles
            )
        ):
            cand["bucket"] = "isolated"
            isolated_peers_channels.append(cand)
        elif judgment["tier"] == "A":
            cand["bucket"] = "tier_a"
            tier_a.append(cand)
        else:
            cand["bucket"] = "tier_b"
            tier_b.append(cand)

    core_prospects = tier_a + tier_b
    semantic_status = "reviewed" if (active_candidates and len(verified_ai) == len(active_candidates)) else (
        "partial" if verified_ai else "pending"
    )

    # 5. Aggregate funnel & multi-filter stats
    raw_fetched = len(raw_candidates)
    unique_fetched = len(merged)
    unfetched_remainder = max(0, pool_total - unique_fetched) if isinstance(pool_total, int) else None
    multi_group_hit_count = sum(1 for c in core_prospects if c["matched_group_count"] >= 2)

    region_counter = Counter(c["province"] for c in core_prospects if c["province"] != "-")
    industry_counter = Counter(c["industry"] for c in core_prospects if c["industry"] != "-")
    scale_counter = Counter(c["scale"] for c in core_prospects if c["scale"] != "-")
    channel_counter = Counter(ch for c in core_prospects for ch in c["recall_channels"])
    group_counter = Counter(g for c in core_prospects for g in c["matched_filter_groups"])
    role_counter = Counter(c["commercial_role_cn"] for c in (core_prospects + isolated_peers_channels))

    all_evidence_rows: list[dict[str, Any]] = []
    for c in core_prospects + isolated_peers_channels:
        for ev in c.get("evidence_details") or []:
            all_evidence_rows.append({
                "candidate_id": c["candidate_id"],
                "name": c["name"],
                "tier": c["tier_cn"],
                "source_channel": ev.get("source_channel", "-"),
                "evidence_type": ev.get("evidence_type", "-"),
                "evidence_text": ev.get("evidence_text", "-"),
                "observed_date": ev.get("observed_date", "-"),
            })
        if c["web_intel_summary"] != "-":
            all_evidence_rows.append({
                "candidate_id": c["candidate_id"],
                "name": c["name"],
                "tier": c["tier_cn"],
                "source_channel": "公开联网动态核验",
                "evidence_type": "官网/近期动态核验",
                "evidence_text": f"{c['web_intel_summary']} | 来源: {' ; '.join(c['web_intel_urls'])}",
                "observed_date": c["web_intel_date"],
            })

    enriched_count = sum(
        1 for c in (core_prospects + isolated_peers_channels)
        if c.get("enrichment_level") not in ("recall_only", "filter_tagged")
    )
    filter_tagged_count = sum(
        1 for c in (core_prospects + isolated_peers_channels)
        if c.get("enrichment_level") == "filter_tagged"
    )
    recall_only_count = sum(
        1 for c in (core_prospects + isolated_peers_channels)
        if c.get("enrichment_level") == "recall_only"
    )

    # Aggregate Current vs Historical dual-track risk stratification across all candidates
    risk_cutoff = ""
    risk_checked_cnt = 0
    risk_redline_cnt = 0
    risk_watch_cnt = 0
    risk_hist_only_cnt = 0
    risk_clean_cnt = 0
    risk_unchecked_cnt = 0
    cur_items_total = 0
    hist_items_total = 0
    risk_audit_rows: list[dict[str, Any]] = []
    for c in ordered_merged:
        if not c.get("name"):
            continue
        dr = c.get("risk_dual_track") if isinstance(c.get("risk_dual_track"), dict) else None
        if dr and dr.get("risk_checked"):
            risk_checked_cnt += 1
            if not risk_cutoff and dr.get("cutoff_date"):
                risk_cutoff = str(dr["cutoff_date"])
            rt = str(dr.get("risk_tier") or "clean")
            c_cnt = int(dr.get("current_count") or 0)
            h_cnt = int(dr.get("historical_count") or 0)
            cur_items_total += c_cnt
            hist_items_total += h_cnt
            if rt == "redline_excluded":
                risk_redline_cnt += 1
                action_cn = "已拦截剔除（防坏账）"
            elif rt == "current_watch":
                risk_watch_cnt += 1
                action_cn = "保留跟进 · 标注当前关注"
            elif rt == "historical_only":
                risk_hist_only_cnt += 1
                action_cn = "保留未误杀（历史已修复）"
            else:
                risk_clean_cnt += 1
                action_cn = "低风险清洁"
            if rt in ("redline_excluded", "current_watch", "historical_only"):
                risk_audit_rows.append({
                    "candidate_id": c["candidate_id"],
                    "name": c["name"],
                    "risk_tier": rt,
                    "risk_tier_cn": dr.get("risk_tier_cn") or RISK_TIER_LABELS.get(rt, rt),
                    "current_count": c_cnt,
                    "historical_count": h_cnt,
                    "current_summary": dr.get("current_summary") or "-",
                    "historical_summary": dr.get("historical_summary") or "-",
                    "disposition": action_cn,
                })
        else:
            risk_unchecked_cnt += 1

    risk_stratification_summary = {
        "cutoff_date": risk_cutoff,
        "checked_count": risk_checked_cnt,
        "redline_excluded_count": risk_redline_cnt,
        "current_watch_count": risk_watch_cnt,
        "historical_only_preserved_count": risk_hist_only_cnt,
        "clean_count": risk_clean_cnt,
        "unchecked_count": risk_unchecked_cnt,
        "current_risk_items_total": cur_items_total,
        "historical_risk_items_total": hist_items_total,
        "audit_rows": risk_audit_rows[:30],
    }

    export_summaries = [
        {key: task[key] for key in ("group_id", "label", "task_id", "status", "parsed_count") if key in task}
        for task in async_export_tasks or []
    ]
    funnel = {
        "pool_total": pool_total,
        "raw_fetched": raw_fetched,
        "unique_fetched": unique_fetched,
        "unfetched_remainder": unfetched_remainder,
        "excluded_count": len(excluded_records),
        "isolated_count": len(isolated_peers_channels),
        "core_prospect_count": len(core_prospects),
        "tier_a_count": len(tier_a),
        "tier_b_count": len(tier_b),
        "multi_group_hit_count": multi_group_hit_count,
        "web_verified_count": len(verified_web),
        "export_mode": export_mode,
        "enriched_count": enriched_count,
        "filter_tagged_count": filter_tagged_count,
        "recall_only_count": recall_only_count,
        "async_export_tasks": export_summaries,
        "risk_redline_excluded_count": risk_redline_cnt,
        "risk_historical_only_preserved_count": risk_hist_only_cnt,
    }

    review_pack = export_ai_review_pack(active_candidates, source_sha256=source_sha256, targeting_brief=brief)

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "synthetic_demo": synthetic_demo,
        "selected_tier": selected_tier,
        "composite_mode": composite_mode,
        "source_sha256": source_sha256,
        "semantic_review": {
            "status": semantic_status,
            "reviewed_count": len(verified_ai),
            "active_count": len(active_candidates),
            "web_intel_count": len(verified_web),
        },
        "targeting_brief": brief,
        "strategy_bundle": strategy_bundle,
        "multi_filter_stats": group_stats or [],
        "tam_funnel": tam_funnel or [],
        "sourcing_channel_stats": sourcing_channel_stats or [],
        "risk_stratification_summary": risk_stratification_summary,
        "executive_brief": verified_exec,
        "funnel": funnel,
        "distributions": {
            "regions": [{"name": k, "count": v} for k, v in region_counter.most_common(12)],
            "industries": [{"name": k, "count": v} for k, v in industry_counter.most_common(12)],
            "scales": [{"name": k, "count": v} for k, v in scale_counter.most_common(6)],
            "channels": [{"name": k, "count": v} for k, v in channel_counter.most_common(10)],
            "filter_groups": [{"name": k, "count": v} for k, v in group_counter.most_common(10)],
            "roles": [{"name": k, "count": v} for k, v in role_counter.most_common(6)],
        },
        "core_prospects": [
            {k: (sorted(v) if isinstance(v, set) else v) for k, v in c.items()}
            for c in core_prospects
        ],
        "isolated_peers_channels": [
            {k: (sorted(v) if isinstance(v, set) else v) for k, v in c.items()}
            for c in isolated_peers_channels
        ],
        "excluded_records": excluded_records,
        "evidence_details": all_evidence_rows,
        "ai_review_pack": review_pack,
        "ledger_stats": ledger_stats or {"total_dispatched": 0, "max_calls": 0},
        "products_called": products_called or [],
        "async_export_tasks": export_summaries,
        "tag_filter_stats": tag_group_stats or [],
    }


def run_dry_run_pipeline(
    brief: dict[str, Any],
    *,
    strategy_tier: str = "balanced",
    composite_mode: str = "weighted_overlap",
    min_group_hits: int = 2,
    ai_judgments_raw: dict[str, Any] | None = None,
    web_intel_raw: dict[str, Any] | None = None,
    executive_brief_raw: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run 100% offline dry-run demonstrating Multi-Filter Composite recall & full deliverables."""
    strategy_bundle = compile_strategies(
        brief, selected_tier=strategy_tier, composite_mode=composite_mode, min_group_hits=min_group_hits
    )
    biz_kws = list((brief.get("include_signals") or {}).get("business_keywords") or ["精密制造", "自动化"])
    kw0 = biz_kws[0]
    kw1 = biz_kws[1] if len(biz_kws) > 1 else kw0
    regions = list(brief.get("regions") or ["广东省,深圳市", "江苏省,苏州市", "浙江省,杭州市"])
    ind0 = (brief.get("industries") or ["专用设备制造业"])[0]

    def _region_split(idx: int) -> tuple[str, str]:
        raw = regions[idx % len(regions)]
        parts = [p.strip() for p in re.split(r"[,，/]+", raw) if p.strip()]
        return (parts[0] if parts else "广东省"), (parts[1] if len(parts) > 1 else "深圳市")

    p0, c0 = _region_split(0)
    p1, c1 = _region_split(1)
    p2, c2 = _region_split(2)

    synthetic_candidates: list[dict[str, Any]] = [
        {
            "name": f"示例企业·华创{kw0}装备有限公司",
            "socialCreditCode": "91440300MA5DEMO001",
            "nameId": "demo_ent_001",
            "oper_status": "营业",
            "province": p0,
            "city": c0,
            "industry": ind0,
            "scale": "中型企业",
            "found_time": "2016-05-12",
            "reg_capital_display": "5000万元人民币",
            "reg_capital_num": 5000.0,
            "business_scope": f"从事{kw0}系统研发、{kw1}产线集成制造及配套零部件加工生产。",
            "business_tags": [kw0, kw1, "智能制造", "高新技术企业"],
            "qualifications": ["高新技术企业", "专精特新中小企业", "规上工业"],
            "recall_channels": ["核心行业与主营业务组", "近期扩产与岗位招聘组", "资质专利与技术门槛组"],
            "matched_filter_groups": ["G1_core_scene", "G3_hiring_expansion", "G4_tech_cert_patent"],
            "composite_score": 6.0,
            "evidence_snippets": [f"多高筛交叉命中 3 组：{kw0}业务词 + 自动化岗位扩招 + 高企/发明专利"],
            "evidence_details": [
                {"source_channel": "核心行业与主营业务", "evidence_type": "多高筛组合命中", "evidence_text": f"命中 {kw0}/{kw1} 核心业务词与生产型门槛", "observed_date": "2026-11-01"},
                {"source_channel": "近期扩产与岗位招聘", "evidence_type": "扩产招聘信号", "evidence_text": "近期招聘产线自动化工程师", "observed_date": "2026-10-18"},
            ],
            "has_factory_evidence": True,
            "has_bidding_evidence": True,
            "has_recruitment_evidence": True,
            "risk_dual_track": _evaluate_candidate_dual_risk({}, {"anomalyList": []}),
            "homepage": "https://demo-huachuang.example",
            "office_address": f"{p0}{c0}高新科技产业园A栋",
            "available_evidence_fields": {"name", "business_scope", "business_tags", "qualifications", "recall_channels", "matched_filter_groups", "evidence_snippets", "risk_dual_track"},
        },
        {
            "name": f"示例企业·精工{kw1}精密制造股份有限公司",
            "socialCreditCode": "91320500MA5DEMO002",
            "nameId": "demo_ent_002",
            "oper_status": "营业",
            "province": p1,
            "city": c1,
            "industry": ind0,
            "scale": "大型企业",
            "found_time": "2012-08-20",
            "reg_capital_display": "12000万元人民币",
            "reg_capital_num": 12000.0,
            "business_scope": f"专注{kw0}与{kw1}核心部件规模化制造，拥有多条自动化装配产线。",
            "business_tags": [kw0, kw1, "制造业单项冠军培育"],
            "qualifications": ["高新技术企业", "专精特新小巨人", "规上工业"],
            "recall_channels": ["核心行业与主营业务组", "历史招标采购甲方组"],
            "matched_filter_groups": ["G1_core_scene", "G2_bidding_buyer"],
            "composite_score": 4.5,
            "evidence_snippets": [f"多高筛交叉命中 2 组：核心业务场景 + 招标采购甲方记录", "风险时效核验：2019年历史经营异常已移出，当前清洁未误杀"],
            "evidence_details": [
                {"source_channel": "历史招标采购甲方", "evidence_type": "历史公开招标甲方", "evidence_text": f"2026年发布{kw0}产线改造招标公告（招标单位）", "observed_date": "2026-09-15"},
            ],
            "has_factory_evidence": True,
            "has_bidding_evidence": True,
            "has_recruitment_evidence": False,
            "risk_dual_track": _evaluate_candidate_dual_risk(
                {"edTotal": 0, "limitedTotal": 0, "enforcementTotal": 0, "jdList": [{"jdPublishDate": "2021-05-10", "jdCaseNumber": "(2021)苏05民初101号"}]},
                {"anomalyList": [{"createDate": "2019-07-05", "removeDate": "2019-07-22", "createReason": "未按期公示年报", "removeReason": "补报年报已移出"}]},
            ),
            "homepage": "https://demo-jinggong.example",
            "office_address": f"{p1}{c1}工业园区星湖街88号",
            "available_evidence_fields": {"name", "business_scope", "business_tags", "qualifications", "recall_channels", "matched_filter_groups", "evidence_snippets", "risk_dual_track"},
        },
        {
            "name": f"示例企业·启明{kw0}科技有限公司",
            "socialCreditCode": "91330100MA5DEMO003",
            "nameId": "demo_ent_003",
            "oper_status": "营业",
            "province": p2,
            "city": c2,
            "industry": ind0,
            "scale": "小型企业",
            "found_time": "2020-03-10",
            "reg_capital_display": "1000万元人民币",
            "reg_capital_num": 1000.0,
            "business_scope": f"开展{kw0}应用技术研发与行业解决方案实施。",
            "business_tags": [kw0],
            "qualifications": ["高新技术企业"],
            "recall_channels": ["核心行业与主营业务组"],
            "matched_filter_groups": ["G1_core_scene"],
            "composite_score": 2.0,
            "evidence_snippets": [f"单高筛组命中：经营范围与业务词含 {kw0}"],
            "evidence_details": [
                {"source_channel": "核心行业与主营业务", "evidence_type": "基础画像", "evidence_text": f"经营范围包含 {kw0} 应用研发", "observed_date": "2026-11-01"},
            ],
            "has_factory_evidence": False,
            "has_bidding_evidence": False,
            "has_recruitment_evidence": False,
            "homepage": "-",
            "office_address": f"{p2}{c2}未来科技城12号楼",
            "available_evidence_fields": {"name", "business_scope", "business_tags", "qualifications"},
        },
        {
            "name": f"示例企业·联达{kw0}国际贸易有限公司",
            "socialCreditCode": "91440100MA5DEMO004",
            "nameId": "demo_ent_004",
            "oper_status": "营业",
            "province": p0,
            "city": c0,
            "industry": "批发业",
            "scale": "小型企业",
            "found_time": "2019-11-04",
            "reg_capital_display": "500万元人民币",
            "reg_capital_num": 500.0,
            "business_scope": f"{kw0}设备批发、进出口代理与国内渠道分销。",
            "business_tags": [kw0, "经销代理", "贸易"],
            "qualifications": [],
            "recall_channels": ["核心行业与主营业务组"],
            "matched_filter_groups": ["G1_core_scene"],
            "composite_score": 2.0,
            "channel_types": ["经销代理"],
            "evidence_snippets": ["企业渠道信息显示主营代理分销，无自有工厂记录"],
            "evidence_details": [
                {"source_channel": "企业渠道信息", "evidence_type": "角色甄别", "evidence_text": "渠道类型：经销代理/内贸分销", "observed_date": "2026-11-01"},
            ],
            "available_evidence_fields": {"name", "business_scope", "business_tags", "channel_types"},
        },
        {
            "name": f"示例企业·异常风险{kw0}厂",
            "socialCreditCode": "91440300MA5DEMO005",
            "nameId": "demo_ent_005",
            "oper_status": "营业",
            "province": p0,
            "city": c0,
            "industry": ind0,
            "scale": "微型企业",
            "found_time": "2018-04-01",
            "reg_capital_display": "100万元人民币",
            "reg_capital_num": 100.0,
            "business_scope": f"{kw0}零配件加工。",
            "business_tags": [kw0],
            "qualifications": [],
            "recall_channels": ["核心行业与主营业务组"],
            "matched_filter_groups": ["G1_core_scene"],
            "composite_score": 2.0,
            "is_anomaly": True,
            "anomaly_count": 2,
            "risk_dual_track": _evaluate_candidate_dual_risk(
                {"edTotal": 1, "limitedTotal": 0, "enforcementTotal": 1},
                {"anomalyList": [{"createDate": "2026-03-10", "removeDate": "", "createReason": "通过登记的住所或者经营场所无法联系"}]},
            ),
            "available_evidence_fields": {"name", "is_anomaly", "risk_dual_track"},
        },
    ]

    demo_group_stats = [
        {
            "group_id": g["group_id"],
            "label": g["label"],
            "role": g["role"],
            "weight": g["weight"],
            "pool_total": 1280 if g["group_id"] == "G1_core_scene" else 185,
            "fetched": 5 if g["group_id"] == "G1_core_scene" else 2,
        }
        for g in strategy_bundle["multi_filter_plan"]["groups"]
    ]
    demo_tam_funnel = [
        {
            "stage_id": q["stage_id"],
            "label": q["label"],
            "tier_tag": q["tier_tag"],
            "total": 128000 if idx == 0 else (36000 if idx == 1 else 6400),
            "rationale": q["rationale"],
            "params": q["params"],
        }
        for idx, q in enumerate(strategy_bundle.get("tam_funnel_queries") or [])
    ]

    return _finalize_candidate_records(
        synthetic_candidates,
        brief=brief,
        strategy_bundle=strategy_bundle,
        selected_tier=strategy_tier,
        pool_total=1280,
        group_stats=demo_group_stats,
        ai_judgments_raw=ai_judgments_raw,
        web_intel_raw=web_intel_raw,
        executive_brief_raw=executive_brief_raw,
        ledger_stats={"total_dispatched": 0, "max_calls": 400},
        products_called=["dry_run_synthetic_sample"],
        synthetic_demo=True,
        tam_funnel=demo_tam_funnel,
    )


def _parse_rows_from_bytes(raw: bytes, filename_hint: str = "") -> list[dict[str, Any]]:
    lower_name = filename_hint.lower()
    rows: list[dict[str, Any]] = []
    if lower_name.endswith(".zip") or (raw.startswith(b"PK") and not lower_name.endswith(".xlsx")):
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as zf:
                for member in zf.namelist():
                    if member.endswith("/"):
                        continue
                    rows.extend(_parse_rows_from_bytes(zf.read(member), member))
            if rows:
                return rows
        except Exception:
            pass
    if lower_name.endswith(".json") or raw.lstrip().startswith((b"{", b"[")):
        try:
            parsed = json.loads(raw.decode("utf-8-sig"))
            items = parsed if isinstance(parsed, list) else (parsed.get("resultList") or parsed.get("data") or [])
            for item in items:
                if isinstance(item, dict) and (item.get("name") or item.get("_id")):
                    rows.append({
                        "_id": str(item.get("_id") or item.get("nameId") or ""),
                        "name": str(item.get("name") or item.get("entName") or ""),
                        "socialCode": str(item.get("socialCode") or item.get("socialCreditCode") or ""),
                    })
            return rows
        except Exception:
            pass
    if lower_name.endswith(".xlsx") or raw.startswith(b"PK"):
        try:
            import openpyxl

            wb = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
            ws = wb.active
            it = ws.iter_rows(values_only=True)
            header = [str(h or "").strip() for h in next(it, ())]
            for r in it:
                rec = dict(zip(header, r))
                nm = str(rec.get("企业名称") or rec.get("name") or rec.get("entName") or "").strip()
                nid = str(rec.get("_id") or rec.get("nameId") or "").strip()
                sc = str(rec.get("统一社会信用代码") or rec.get("socialCode") or rec.get("socialCreditCode") or "").strip()
                if nm or nid:
                    rows.append({"_id": nid, "name": nm, "socialCode": sc})
            wb.close()
            return rows
        except Exception:
            return []
    # CSV / TSV / plain lines fallback
    try:
        text = raw.decode("utf-8-sig", errors="replace").strip()
        if not text:
            return []
        lines = text.splitlines()
        delim = "\t" if "\t" in lines[0] else ","
        first_cols = [c.strip().strip('"') for c in lines[0].split(delim)]
        has_header = any(k in first_cols for k in ("企业名称", "name", "entName", "_id", "nameId"))
        if has_header:
            reader = csv.DictReader(io.StringIO(text), delimiter=delim)
            for rec in reader:
                nm = str(rec.get("企业名称") or rec.get("name") or rec.get("entName") or "").strip()
                nid = str(rec.get("_id") or rec.get("nameId") or "").strip()
                sc = str(rec.get("统一社会信用代码") or rec.get("socialCode") or rec.get("socialCreditCode") or "").strip()
                if nm or nid:
                    rows.append({"_id": nid, "name": nm, "socialCode": sc})
        else:
            for line in lines:
                cols = [c.strip().strip('"') for c in line.split(delim)]
                if len(cols) >= 2:
                    # Handle either (_id, name) or (name, _id)
                    c0, c1 = cols[0], cols[1]
                    if len(c0) == 16 and c0.isalnum() and not c1.isalnum():
                        rows.append({"_id": c0, "name": c1, "socialCode": cols[2] if len(cols) > 2 else ""})
                    else:
                        rows.append({"_id": c1 if len(c1) == 16 else "", "name": c0, "socialCode": cols[2] if len(cols) > 2 else ""})
                elif cols and cols[0]:
                    c0 = cols[0]
                    if re.fullmatch(r"[0-9a-fA-F]{16}", c0):
                        rows.append({"_id": c0, "name": "", "socialCode": ""})
                    else:
                        rows.append({"_id": "", "name": c0, "socialCode": ""})
    except Exception:
        return []
    return rows


def _parse_async_export_rows(url: str) -> list[dict[str, Any]]:
    """Best-effort download and parse of HandaaS async export URL (JSON/CSV/TSV/XLSX/ZIP)."""
    if not url or not (url.startswith("https://") or url.startswith("http://")):
        return []
    req = urllib.request.Request(url, headers={"User-Agent": "prospect-mining-skill/1.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        raw = resp.read(32 * 1024 * 1024 + 1)
    if len(raw) > 32 * 1024 * 1024:
        return []
    lower_url = url.lower().split("?", 1)[0]
    return _parse_rows_from_bytes(raw, lower_url)


def _replace_must_field_eq(dsl: dict[str, Any], field: str, single_path: list[str]) -> dict[str, Any]:
    out = deepcopy(dsl)
    must = out.get("must") or []
    new_must = []
    replaced = False
    for clause in must:
        if isinstance(clause, dict) and field in clause and isinstance(clause[field], list):
            ops = clause[field]
            if ops and isinstance(ops[0], dict) and "eq" in ops[0] and not replaced:
                new_must.append({field: [{"eq": [single_path]}]})
                replaced = True
                continue
        new_must.append(clause)
    if not replaced:
        new_must.append({field: [{"eq": [single_path]}]})
    out["must"] = new_must
    return out


def _add_found_time_clause(dsl: dict[str, Any], rng: dict[str, str]) -> dict[str, Any]:
    out = deepcopy(dsl)
    must = [c for c in (out.get("must") or []) if not (isinstance(c, dict) and "foundTime" in c)]
    must.append({"foundTime": [rng]})
    out["must"] = must
    return out


async def _sharded_sync_pull(
    client: ProspectMCPClient,
    ledger: QueryLedger,
    base_dsl: dict[str, Any],
    products_called: set[str],
    *,
    sync_cap: int = 500,
) -> tuple[list[dict[str, Any]], bool]:
    """Pull >500-row pools cleanly by splitting address × industriesV2 × foundTime into <=500-row shards."""
    must = base_dsl.get("must") or []
    addr_paths: list[list[str]] = []
    ind_paths: list[list[str]] = []
    has_found_time = False
    for clause in must:
        if not isinstance(clause, dict):
            continue
        if "foundTime" in clause:
            has_found_time = True
        if "address" in clause and isinstance(clause["address"], list):
            for op in clause["address"]:
                if isinstance(op, dict) and "eq" in op and isinstance(op["eq"], list):
                    addr_paths.extend(op["eq"])
        if "industriesV2" in clause and isinstance(clause["industriesV2"], list):
            for op in clause["industriesV2"]:
                if isinstance(op, dict) and "eq" in op and isinstance(op["eq"], list):
                    ind_paths.extend(op["eq"])

    shards: list[dict[str, Any]] = [deepcopy(base_dsl)]
    if len(addr_paths) >= 2:
        shards = [_replace_must_field_eq(s, "address", ap) for s in shards for ap in addr_paths]
    if len(ind_paths) >= 2:
        shards = [_replace_must_field_eq(s, "industriesV2", ip) for s in shards for ip in ind_paths]
    if len(shards) == 1 and not has_found_time:
        shards = [
            _add_found_time_clause(shards[0], {"lte": "2016-12-31"}),
            _add_found_time_clause(shards[0], {"gte": "2017-01-01", "lte": "2020-12-31"}),
            _add_found_time_clause(shards[0], {"gte": "2021-01-01"}),
        ]

    per_page = 50
    max_pages = max(1, sync_cap // per_page)
    collected: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    budget_capped = False

    async def _pull_one_shard(sdsl: dict[str, Any], allow_split: bool) -> None:
        nonlocal budget_capped
        if budget_capped:
            return
        sjson = json.dumps(sdsl, ensure_ascii=False, separators=(",", ":"))
        try:
            p1, _ = await ledger.execute(
                "prospect_query_advanced_filter_preview",
                {"filter": sjson, "pageIndex": 1, "pageSize": per_page},
                client.call,
            )
            products_called.add("690dcb1b9c9dc8d0ff3c40eb")
        except LedgerMismatchError:
            raise
        except BillingUnknownLockError:
            return
        except BudgetExceededError:
            budget_capped = True
            return
        except SkillError:
            return

        stotal = int(p1["total"]) if str(p1.get("total", "")).isdigit() else 0
        rows1 = p1.get("resultList") if isinstance(p1.get("resultList"), list) else []

        if stotal > sync_cap and allow_split:
            for rng in (
                {"lte": "2015-12-31"},
                {"gte": "2016-01-01", "lte": "2019-12-31"},
                {"gte": "2020-01-01"},
            ):
                if budget_capped:
                    break
                await _pull_one_shard(_add_found_time_clause(sdsl, rng), allow_split=False)
            return

        sdsl_addr: list[str] = []
        for cl in sdsl.get("must") or []:
            if isinstance(cl, dict) and "address" in cl and isinstance(cl["address"], list):
                for op in cl["address"]:
                    if isinstance(op, dict) and isinstance(op.get("eq"), list) and len(op["eq"]) == 1:
                        sdsl_addr = op["eq"][0]
                        break
        geo_aliases = _load_geo_lookup()["aliases"]
        sh_prov = geo_aliases.get(sdsl_addr[0], sdsl_addr[0]) if sdsl_addr else ""
        sh_city = sdsl_addr[1] if len(sdsl_addr) >= 2 else (sh_prov if sh_prov in {"北京市", "上海市", "天津市", "重庆市"} else "")

        def _tag_row(raw_row: dict[str, Any]) -> dict[str, Any]:
            if sh_prov or sh_city:
                copy_r = dict(raw_row)
                if sh_prov:
                    copy_r.setdefault("_shard_province", sh_prov)
                if sh_city:
                    copy_r.setdefault("_shard_city", sh_city)
                return copy_r
            return raw_row

        for r in rows1:
            k = _candidate_dedup_key(r.get("name", ""), r.get("socialCode", ""), r.get("_id", ""))
            if k not in seen_keys:
                seen_keys.add(k)
                collected.append(_tag_row(r))

        shard_pages = min(max_pages, max(1, math.ceil(min(stotal or len(rows1), sync_cap) / per_page)))
        if len(rows1) >= per_page and shard_pages >= 2:
            for page in range(2, shard_pages + 1):
                if budget_capped:
                    break
                try:
                    pn, _ = await ledger.execute(
                        "prospect_query_advanced_filter_preview",
                        {"filter": sjson, "pageIndex": page, "pageSize": per_page},
                        client.call,
                    )
                    products_called.add("690dcb1b9c9dc8d0ff3c40eb")
                except LedgerMismatchError:
                    raise
                except BillingUnknownLockError:
                    break
                except BudgetExceededError:
                    budget_capped = True
                    break
                except SkillError as exc:
                    if exc.code in ("upstream_rejected", "upstream_schema_error", "invalid_response"):
                        break
                    raise
                rns = pn.get("resultList") if isinstance(pn.get("resultList"), list) else []
                for r in rns:
                    k = _candidate_dedup_key(r.get("name", ""), r.get("socialCode", ""), r.get("_id", ""))
                    if k not in seen_keys:
                        seen_keys.add(k)
                        collected.append(_tag_row(r))
                if len(rns) < per_page:
                    break

    for sdsl in shards:
        if budget_capped:
            break
        await _pull_one_shard(sdsl, allow_split=(not has_found_time))

    return collected, budget_capped


async def _run_async_filter_export(
    client: ProspectMCPClient,
    ledger: QueryLedger,
    filter_json: str,
    max_count: int,
    *,
    poll_attempts: int = 20,
    poll_interval: float = 3.0,
) -> dict[str, Any]:
    """Create an async 236-field export task (690460c0), poll (6909ea11), and locally cache downloaded rows."""
    create_data, _ = await ledger.execute(
        "prospect_query_advanced_filter_create_task",
        {"filter": filter_json, "maxCount": min(100000, max(1, int(max_count)))},
        client.call,
    )
    task_id = str(
        create_data.get("taskId")
        or (create_data.get("result") or {}).get("taskId")
        or ""
    ).strip()
    if not task_id:
        return {"task_id": "", "status": "create_failed", "url": "", "records": [], "cache_file": ""}

    status = "PENDING"
    download_url = ""
    poll_params = {"taskId": task_id}
    cached_polls = ledger.list_succeeded("prospect_query_advanced_filter_task_result", poll_params)
    found_terminal = False
    for resp in cached_polls:
        inner = resp.get("result") if isinstance(resp.get("result"), dict) else resp
        st = str(inner.get("status") or resp.get("status") or "").strip()
        u = str(inner.get("url") or resp.get("url") or "").strip()
        if u:
            status = st or "SUCCESS"
            download_url = u
            found_terminal = True
            break
        if st and any(tok in st.upper() or tok in st for tok in _TERMINAL_FAIL_TOKENS):
            status = st
            found_terminal = True
            break

    if not found_terminal:
        has_prior_poll = bool(cached_polls)
        for attempt in range(max(1, poll_attempts)):
            res_data, _ = await ledger.execute(
                "prospect_query_advanced_filter_task_result",
                poll_params,
                client.call,
                bypass_cache=(attempt > 0 or has_prior_poll),
            )
            inner = res_data.get("result") if isinstance(res_data.get("result"), dict) else res_data
            status = str(inner.get("status") or res_data.get("status") or "UNKNOWN")
            download_url = str(inner.get("url") or res_data.get("url") or "").strip()
            if download_url:
                break
            if any(tok in status.upper() or tok in status for tok in _TERMINAL_FAIL_TOKENS):
                break
            if attempt < poll_attempts - 1 and poll_interval > 0:
                await asyncio.sleep(poll_interval)

    safe_tid = re.sub(r"[^A-Za-z0-9._-]+", "_", task_id)[:64] or "task"
    rows_cache_path = ledger.db_path.parent / "async_exports" / f"{safe_tid}_rows.json"
    records: list[dict[str, Any]] = []
    if download_url:
        if rows_cache_path.is_file():
            try:
                cached_rows = json.loads(rows_cache_path.read_text(encoding="utf-8"))
                if isinstance(cached_rows, list):
                    records = [r for r in cached_rows if isinstance(r, dict)]
            except Exception:
                records = []
        if not records:
            try:
                records = _parse_async_export_rows(download_url)
            except Exception:
                records = []
            if records:
                rows_cache_path.parent.mkdir(parents=True, exist_ok=True)
                rows_cache_path.write_text(
                    json.dumps(records, ensure_ascii=False, separators=(",", ":")),
                    encoding="utf-8",
                )
    return {
        "task_id": task_id,
        "status": status,
        "url": download_url,
        "records": records,
        "cache_file": str(rows_cache_path) if records else "",
    }


def _select_filter_fetch_mode(
    desired: int,
    grp_total: int | None,
    *,
    force_async: bool = False,
    sync_cap: int = 500,
) -> str:
    """Automatically choose sync_paged (<=500), sharded_sync (501-1000), or async_export (>1000) by pool scope."""
    eff_desired = max(0, int(desired))
    if isinstance(grp_total, int) and grp_total >= 0:
        eff_desired = min(eff_desired, grp_total)
    if eff_desired <= sync_cap:
        return "sync_paged"
    if eff_desired > ASYNC_EXPORT_THRESHOLD or force_async:
        return "async_export"
    return "sharded_sync"


async def _pull_tag_group_rows(
    client: ProspectMCPClient,
    ledger: QueryLedger,
    tgrp: dict[str, Any],
    products_called: set[str],
    *,
    pool_total: int | None = None,
    async_export: bool = False,
    sync_cap: int = 500,
) -> dict[str, Any]:
    """Pull rows for one Set-Based Tag Group with 1-call empty skip, 1-call full-pool shortcut, and >1000 async export."""
    per_page = 50
    try:
        first_data, _ = await ledger.execute(
            "prospect_query_advanced_filter_preview",
            {"filter": tgrp["advanced_filter_json"], "pageIndex": 1, "pageSize": per_page},
            client.call,
        )
        products_called.add("690dcb1b9c9dc8d0ff3c40eb")
    except LedgerMismatchError:
        raise
    except BillingUnknownLockError:
        return {"rows": [], "total": None, "mode": "billing_unknown_isolated", "async_meta": None, "budget_capped": False}
    except BudgetExceededError:
        return {"rows": [], "total": None, "mode": "budget_capped", "async_meta": None, "budget_capped": True}
    except SkillError as exc:
        if exc.code in ("upstream_rejected", "upstream_schema_error", "invalid_response"):
            return {"rows": [], "total": None, "mode": f"skipped_{exc.code}", "async_meta": None, "budget_capped": False}
        raise

    t_total = int(first_data["total"]) if str(first_data.get("total", "")).isdigit() else None
    first_rows = first_data.get("resultList") if isinstance(first_data.get("resultList"), list) else []

    if t_total == 0 or not first_rows:
        return {
            "rows": [],
            "total": 0 if t_total is None else t_total,
            "mode": "empty_skip",
            "async_meta": None,
            "budget_capped": False,
        }

    # If G1 subset tag matches the entire G1 pool, skip paging/export in 1 call!
    if (
        tgrp.get("is_g1_subset")
        and isinstance(pool_total, int)
        and pool_total > 0
        and isinstance(t_total, int)
        and t_total >= pool_total
    ):
        return {
            "rows": [],
            "total": t_total,
            "mode": "full_pool_shortcut",
            "async_meta": None,
            "budget_capped": False,
        }

    eff_total = t_total if isinstance(t_total, int) else len(first_rows)
    if eff_total <= len(first_rows):
        return {
            "rows": first_rows,
            "total": t_total,
            "mode": "sync_paged",
            "async_meta": None,
            "budget_capped": False,
        }

    fetch_mode = _select_filter_fetch_mode(eff_total, t_total, force_async=async_export, sync_cap=sync_cap)
    async_meta: dict[str, Any] | None = None
    if fetch_mode == "async_export":
        try:
            async_res = await _run_async_filter_export(
                client, ledger, tgrp["advanced_filter_json"], min(eff_total, 100000)
            )
            products_called.add("690460c084846dd1c939abef")
            if async_res["task_id"]:
                products_called.add("6909ea11766b5bfa5d338247")
            async_meta = {
                "group_id": tgrp["tag_id"],
                "label": tgrp["label"],
                "task_id": async_res["task_id"],
                "status": async_res["status"],
                "url": async_res["url"],
                "parsed_count": len(async_res["records"]),
                "cache_file": async_res.get("cache_file") or "",
            }
            if async_res["records"]:
                return {
                    "rows": async_res["records"],
                    "total": t_total,
                    "mode": "async_export",
                    "async_meta": async_meta,
                    "budget_capped": False,
                }
        except LedgerMismatchError:
            raise
        except BillingUnknownLockError:
            async_meta = {
                "group_id": tgrp["tag_id"],
                "label": tgrp["label"],
                "task_id": "",
                "status": "billing_unknown_isolated",
                "url": "",
                "parsed_count": 0,
                "cache_file": "",
            }
        except BudgetExceededError:
            return {"rows": [], "total": t_total, "mode": "budget_capped", "async_meta": async_meta, "budget_capped": True}
        except SkillError as exc:
            async_meta = {
                "group_id": tgrp["tag_id"],
                "label": tgrp["label"],
                "task_id": "",
                "status": f"error:{exc.code}",
                "url": "",
                "parsed_count": 0,
                "cache_file": "",
            }
        except Exception:
            pass

    if fetch_mode in ("async_export", "sharded_sync") and eff_total > sync_cap:
        try:
            sharded_rows, shard_capped = await _sharded_sync_pull(
                client, ledger, tgrp["advanced_filter"], products_called, sync_cap=sync_cap
            )
            if len(sharded_rows) > len(first_rows):
                return {
                    "rows": sharded_rows,
                    "total": t_total,
                    "mode": "sharded_sync",
                    "async_meta": async_meta,
                    "budget_capped": shard_capped,
                }
            if shard_capped:
                return {
                    "rows": first_rows,
                    "total": t_total,
                    "mode": "sync_paged",
                    "async_meta": async_meta,
                    "budget_capped": True,
                }
        except LedgerMismatchError:
            raise
        except BillingUnknownLockError:
            return {"rows": first_rows, "total": t_total, "mode": "billing_unknown_isolated", "async_meta": async_meta, "budget_capped": False}
        except BudgetExceededError:
            return {"rows": first_rows, "total": t_total, "mode": "budget_capped", "async_meta": async_meta, "budget_capped": True}
        except Exception:
            pass

    collected = list(first_rows)
    seen = {
        _candidate_dedup_key(r.get("name", ""), r.get("socialCode", ""), r.get("_id", ""))
        for r in first_rows
    }
    sync_target = min(eff_total, sync_cap)
    pages = max(1, math.ceil(sync_target / per_page))
    capped = False
    for page in range(2, pages + 1):
        try:
            data, _ = await ledger.execute(
                "prospect_query_advanced_filter_preview",
                {"filter": tgrp["advanced_filter_json"], "pageIndex": page, "pageSize": per_page},
                client.call,
            )
            products_called.add("690dcb1b9c9dc8d0ff3c40eb")
        except LedgerMismatchError:
            raise
        except BillingUnknownLockError:
            break
        except BudgetExceededError:
            capped = True
            break
        except SkillError as exc:
            if exc.code in ("upstream_rejected", "upstream_schema_error", "invalid_response"):
                break
            raise
        rows = data.get("resultList") if isinstance(data.get("resultList"), list) else []
        for r in rows:
            rk = _candidate_dedup_key(r.get("name", ""), r.get("socialCode", ""), r.get("_id", ""))
            if rk not in seen:
                seen.add(rk)
                collected.append(r)
        if len(rows) < per_page or len(collected) >= sync_target:
            break

    return {
        "rows": collected,
        "total": t_total,
        "mode": "sync_paged",
        "async_meta": async_meta,
        "budget_capped": capped,
    }


def _apply_tag_to_item(
    item: dict[str, Any],
    *,
    target_field: str,
    tag_value: str,
    cap_num_wan: float | None = None,
) -> None:
    """Attach a single set-based filter tag without overwriting exact per-enterprise base/metrics values."""
    ftags = item.setdefault("filter_tags", [])
    if tag_value not in ftags:
        ftags.append(tag_value)
    avail = item.setdefault("available_evidence_fields", set())
    avail.add("filter_tags")

    if target_field == "qualifications":
        quals = item.setdefault("qualifications", [])
        if tag_value not in quals:
            quals.append(tag_value)
        avail.add("qualifications")
    elif target_field == "business_tags":
        btags = item.setdefault("business_tags", [])
        if tag_value not in btags:
            btags.append(tag_value)
        avail.add("business_tags")
    elif target_field == "scale":
        cur_scale = str(item.get("scale") or "").strip()
        if cur_scale in ("", "-", "--", "null", "None"):
            item["scale"] = tag_value
        avail.add("scale")
    elif target_field == "reg_capital":
        cur_cap = str(item.get("reg_capital_display") or "").strip()
        if cur_cap in ("", "-", "--", "null", "None"):
            item["reg_capital_display"] = tag_value
            if cap_num_wan is not None:
                item["reg_capital_num"] = float(cap_num_wan)


async def _run_tam_funnel_sizing(
    client: ProspectMCPClient,
    ledger: QueryLedger,
    strategy_bundle: dict[str, Any],
    products_called: set[str],
    billing_unknown_events: list[dict[str, str]],
) -> tuple[list[dict[str, Any]], bool]:
    """Execute instant (<0.5s, zero-export) TAM/SAM funnel sizing via simple_filter_count (69034296)."""
    tam_queries = list(strategy_bundle.get("tam_funnel_queries") or [])
    steps: list[dict[str, Any]] = []
    budget_capped = False
    for q in tam_queries:
        try:
            data, from_cache = await ledger.execute(q["tool_name"], q["params"], client.call)
        except LedgerMismatchError:
            raise
        except BillingUnknownLockError:
            billing_unknown_events.append({"stage": "tam_sizing", "target": q["stage_id"], "tool": q["tool_name"]})
            continue
        except BudgetExceededError:
            budget_capped = True
            break
        except Exception:
            continue
        raw_tot = data.get("total") if isinstance(data, dict) else None
        if isinstance(raw_tot, int) or (isinstance(raw_tot, str) and raw_tot.isdigit()):
            products_called.add("690342962e32082a0cfd003a")
            steps.append({
                "stage_id": q["stage_id"],
                "label": q["label"],
                "tier_tag": q["tier_tag"],
                "total": int(raw_tot),
                "rationale": q["rationale"],
                "params": q["params"],
                "from_cache": from_cache,
            })
    return steps, budget_capped


async def _run_dedicated_sourcing_queries(
    client: ProspectMCPClient,
    ledger: QueryLedger,
    strategy_bundle: dict[str, Any],
    products_called: set[str],
    billing_unknown_events: list[dict[str, str]],
    *,
    today_str: str,
    preview_only: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], bool]:
    """Execute dedicated Factories, Channels/Distributors, and Exhibitors sourcing queries."""
    dedicated = list(strategy_bundle.get("dedicated_sourcing_queries") or [])
    channel_stats: list[dict[str, Any]] = []
    candidates: list[dict[str, Any]] = []
    budget_capped = False

    for sq in dedicated:
        if budget_capped:
            break
        tool = sq["tool_name"]
        params = dict(sq["params"])
        if preview_only:
            params["pageSize"] = min(int(params.get("pageSize") or 10), 10)
        used_params = params
        try:
            data, from_cache = await ledger.execute(tool, params, client.call)
            products_called.add(ROUTES_BY_TOOL(tool))
        except LedgerMismatchError:
            raise
        except BillingUnknownLockError:
            billing_unknown_events.append({"stage": "dedicated_sourcing", "target": sq["channel"], "tool": tool})
            continue
        except BudgetExceededError:
            budget_capped = True
            break
        except Exception:
            continue

        rows = data.get("resultList") if isinstance(data, dict) and isinstance(data.get("resultList"), list) else []
        raw_tot = data.get("total") if isinstance(data, dict) else None

        # Graceful fallback for search_exhibitors when fairIndustries enum returned 0
        if not rows and sq.get("fallback_params") and not budget_capped:
            fb_params = dict(sq["fallback_params"])
            if preview_only:
                fb_params["pageSize"] = min(int(fb_params.get("pageSize") or 10), 10)
            try:
                fb_data, fb_cache = await ledger.execute(tool, fb_params, client.call)
                fb_rows = fb_data.get("resultList") if isinstance(fb_data, dict) and isinstance(fb_data.get("resultList"), list) else []
                if fb_rows:
                    rows = fb_rows
                    raw_tot = fb_data.get("total")
                    used_params = fb_params
                    from_cache = fb_cache
            except LedgerMismatchError:
                raise
            except BudgetExceededError:
                budget_capped = True
            except Exception:
                pass

        tot_int = int(raw_tot) if isinstance(raw_tot, int) or (isinstance(raw_tot, str) and raw_tot.isdigit()) else len(rows)

        # Single-region hint from 2D address param
        hint_prov, hint_city = "-", "-"
        addr_param = used_params.get("address")
        if isinstance(addr_param, list) and len(addr_param) == 1 and isinstance(addr_param[0], list) and addr_param[0]:
            hint_prov = str(addr_param[0][0])
            if len(addr_param[0]) >= 2:
                hint_city = str(addr_param[0][1])

        samples_out: list[dict[str, Any]] = []
        channel_code = sq["channel"]
        for row in rows:
            if not isinstance(row, dict):
                continue
            cname = str(row.get("name") or (row.get("enterpriseInfo") or {}).get("name") or "").strip()
            nid = str(row.get("nameId") or row.get("_id") or row.get("enterpriseId") or "").strip()
            if not (cname or nid):
                continue

            if channel_code == "search_factories":
                prods = [str(p).strip() for p in (row.get("mainProducts") or []) if str(p).strip()]
                cap_disp, cap_num = _fmt_capital(row.get("regCapital"))
                snip = f"实体生产工厂主营产品：{'、'.join(prods[:6])}" if prods else sq["purpose"]
                samples_out.append({"name": cname, "nameId": nid, "mainProducts": prods[:5], "regCapital": cap_disp})
                if not preview_only:
                    candidates.append({
                        "name": cname,
                        "nameId": nid,
                        "province": hint_prov,
                        "city": hint_city,
                        "found_time": str(row.get("foundTime") or "-"),
                        "reg_capital_display": cap_disp,
                        "reg_capital_num": cap_num,
                        "business_tags": prods[:8],
                        "has_factory_evidence": True,
                        "recall_channels": [sq["label"]],
                        "matched_filter_groups": [channel_code],
                        "composite_score": float(sq.get("weight") or 2.2),
                        "evidence_snippets": [snip],
                        "evidence_details": [
                            {
                                "source_channel": sq["label"],
                                "evidence_type": "实体工厂主营产品",
                                "evidence_text": snip,
                                "observed_date": today_str,
                            }
                        ],
                        "available_evidence_fields": {"name", "recall_channels", "matched_filter_groups", "business_tags", "factory_info"},
                    })
            elif channel_code == "search_channels":
                prods = [str(p).strip() for p in (row.get("mainProducts") or []) if str(p).strip()]
                tnames = [str(t).strip() for t in (row.get("tagNames") or []) if str(t).strip()]
                cap_disp, cap_num = _fmt_capital(row.get("regCapital"))
                snip = f"渠道经销品类：{'、'.join(prods[:6])}" if prods else sq["purpose"]
                samples_out.append({"name": cname, "nameId": nid, "mainProducts": prods[:5], "regCapital": cap_disp})
                if not preview_only:
                    candidates.append({
                        "name": cname,
                        "nameId": nid,
                        "province": hint_prov,
                        "city": hint_city,
                        "found_time": str(row.get("foundTime") or "-"),
                        "reg_capital_display": cap_disp,
                        "reg_capital_num": cap_num,
                        "business_tags": list(dict.fromkeys([*prods[:6], *tnames[:4]])),
                        "channel_types": tnames or ["渠道经销代理"],
                        "recall_channels": [sq["label"]],
                        "matched_filter_groups": [channel_code],
                        "composite_score": float(sq.get("weight") or 1.8),
                        "evidence_snippets": [snip],
                        "evidence_details": [
                            {
                                "source_channel": sq["label"],
                                "evidence_type": "渠道代理经销",
                                "evidence_text": snip,
                                "observed_date": today_str,
                            }
                        ],
                        "available_evidence_fields": {"name", "recall_channels", "matched_filter_groups", "business_tags", "channel_types"},
                    })
            elif channel_code == "search_exhibitors":
                fair_cnt = int(row.get("fairCount") or 0)
                latest_fair = row.get("latestFair") if isinstance(row.get("latestFair"), dict) else {}
                latest_dt = str(row.get("latestFairBeginTime") or latest_fair.get("fairBeginTime") or row.get("fairBeginTime") or "").strip()
                fair_name = str(row.get("fairName") or latest_fair.get("fairName") or "").strip()
                parts = []
                if fair_cnt > 0:
                    parts.append(f"累计参展 {fair_cnt} 场")
                if latest_dt:
                    parts.append(f"最近参展 {latest_dt}")
                if fair_name:
                    parts.append(f"最近展会：{fair_name}")
                snip = "行业活跃展商：" + ("，".join(parts) if parts else sq["purpose"])
                samples_out.append({
                    "name": cname or f"(待照面补全 nameId:{nid})",
                    "nameId": nid,
                    "fairCount": fair_cnt,
                    "latestFairBeginTime": latest_dt or "-",
                })
                if not preview_only:
                    # Slight frequency tie-breaker so high-activity exhibitors rank first for hydration
                    ex_score = round(float(sq.get("weight") or 2.0) + min(0.45, fair_cnt / 200.0), 2)
                    candidates.append({
                        "name": cname,
                        "nameId": nid,
                        "province": str(row.get("province") or "-"),
                        "city": str(row.get("city") or "-"),
                        "found_time": str(row.get("foundTime") or "-"),
                        "fair_count": fair_cnt,
                        "needs_name_hydration": not bool(cname),
                        "recall_channels": [sq["label"]],
                        "matched_filter_groups": [channel_code],
                        "composite_score": ex_score,
                        "evidence_snippets": [snip],
                        "evidence_details": [
                            {
                                "source_channel": sq["label"],
                                "evidence_type": "行业活跃参展记录",
                                "evidence_text": snip,
                                "observed_date": latest_dt or today_str,
                            }
                        ],
                        "available_evidence_fields": {"name", "recall_channels", "matched_filter_groups"},
                    })

        channel_stats.append({
            "channel": channel_code,
            "label": sq["label"],
            "tool_name": tool,
            "pool_total": tot_int,
            "fetched": len(rows),
            "purpose": sq["purpose"],
            "params": used_params,
            "from_cache": from_cache,
            "samples": samples_out[:8],
        })

    return channel_stats, candidates, budget_capped


async def run_live_preview(
    client: ProspectMCPClient,
    ledger: QueryLedger,
    brief: dict[str, Any],
    *,
    strategy_tier: str = "balanced",
    composite_mode: str = "weighted_overlap",
    min_group_hits: int = 2,
    preview_size: int = 20,
    multi_filter: bool = True,
    enable_tam_sizing: bool = True,
) -> dict[str, Any]:
    """Preview ALL enabled high-filter groups + instant TAM/SAM sizing + dedicated sourcing channels."""
    strategy_bundle = compile_strategies(
        brief, selected_tier=strategy_tier, composite_mode=composite_mode, min_group_hits=min_group_hits
    )
    mf_plan = strategy_bundle["multi_filter_plan"]
    groups = mf_plan["groups"] if multi_filter else mf_plan["groups"][:1]
    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    preview_products: set[str] = set()
    preview_bu: list[dict[str, str]] = []

    tam_funnel: list[dict[str, Any]] = []
    if enable_tam_sizing:
        tam_funnel, _ = await _run_tam_funnel_sizing(client, ledger, strategy_bundle, preview_products, preview_bu)

    sourcing_previews, _, _ = await _run_dedicated_sourcing_queries(
        client, ledger, strategy_bundle, preview_products, preview_bu, today_str=today_str, preview_only=True
    )

    group_previews: list[dict[str, Any]] = []
    seen_in_groups: dict[str, set[str]] = {}
    name_by_key: dict[str, str] = {}

    for grp in groups:
        params = {
            "filter": grp["advanced_filter_json"],
            "pageIndex": 1,
            "pageSize": min(50, max(5, int(preview_size))),
        }
        data, from_cache = await ledger.execute(
            "prospect_query_advanced_filter_preview", params, client.call
        )
        total = int(data.get("total")) if str(data.get("total", "")).isdigit() else None
        rows = data.get("resultList") if isinstance(data.get("resultList"), list) else []
        noise_hits = [
            r.get("name", "") for r in rows
            if any(tok in str(r.get("name") or "") for tok in _DISTRIBUTOR_HINTS)
        ]
        if grp["role"] == "positive":
            for r in rows:
                k = _candidate_dedup_key(r.get("name", ""), r.get("socialCode", ""), r.get("_id", ""))
                seen_in_groups.setdefault(k, set()).add(grp["group_id"])
                name_by_key[k] = r.get("name", "")
        group_previews.append({
            "group_id": grp["group_id"],
            "label": grp["label"],
            "role": grp["role"],
            "weight": grp["weight"],
            "rationale": grp["rationale"],
            "pool_total": total,
            "sample_count": len(rows),
            "samples": [
                {"name": r.get("name", ""), "_id": r.get("_id", ""), "socialCode": r.get("socialCode", "")}
                for r in rows[:10]
            ],
            "noise_sample_count": len(noise_hits),
            "from_cache": from_cache,
            "filter_dsl": grp["advanced_filter"],
        })

    multi_hit_samples = [
        {"name": name_by_key[k], "matched_groups": sorted(gs), "hit_count": len(gs)}
        for k, gs in seen_in_groups.items()
        if len(gs) >= 2
    ]
    multi_hit_samples.sort(key=lambda x: -x["hit_count"])

    primary_total = group_previews[0]["pool_total"] if group_previews else None
    recommendation = "预览结果已出，请先向用户展示筛选条件摘要、各组命中总量与下表交付方案，确认是否修改条件及是否全量导出。"
    if primary_total == 0:
        recommendation = "主高筛组命中 0 家，建议先修改筛选条件（放宽区域/行业或切换至广域拓面档）后再全量导出。"
    elif multi_hit_samples:
        recommendation = (
            f"主组全库命中 {primary_total or '-'} 家，且首页交叉发现 {len(multi_hit_samples)} 家多高筛叠加主体。"
            f"请确认是否微调条件，并选择是否全量导出生成交互区域分布地图、Word 专报与结构化数据。"
        )
    elif isinstance(primary_total, int) and primary_total > 50000:
        recommendation = f"主高筛组命中 {primary_total:,} 家偏宽泛，建议先收窄条件（若需全量导出将自动创建异步导出任务）后再生成区域分布地图与 Word 专报。"

    n_est = primary_total if isinstance(primary_total, int) and primary_total > 0 else 100
    will_async = isinstance(primary_total, int) and primary_total > ASYNC_EXPORT_THRESHOLD
    # Empirical PaaS 690dcb1b limit: max 500 rows (10 pages x 50) per single sync query;
    # > 1,000 rows auto-trigger async export (690460c0 create_task + 6909ea11 task_result poll/download);
    # 501-1,000 rows pull via disjoint city/industry/foundTime shards (or --async-export).
    if will_async:
        g1_recall_calls = 10  # 1 preview + 1 create_task(690460c0) + ~8 task_result polls(6909ea11)
    else:
        g1_recall_calls = math.ceil(n_est / 50) + (6 if n_est > 500 else 0)
    signal_pages_est = sum(
        math.ceil(min(int(gp["pool_total"] or 0), 500) / 50)
        for gp in group_previews[1:]
        if isinstance(gp.get("pool_total"), int) and gp["pool_total"] > 0
    )
    recall_calls = g1_recall_calls + signal_pages_est
    top_k = min(n_est, 50)
    tag_plan = strategy_bundle.get("tag_filter_plan") or {}
    tag_groups = tag_plan.get("groups") or []
    inherited_tags = tag_plan.get("inherited_tags") or []
    tag_calls_est = sum(
        4 if n_est > ASYNC_EXPORT_THRESHOLD else max(1, min(4, math.ceil(max(1, n_est * 0.25) / 50)))
        for _ in tag_groups
    )
    async_hint = "（>1,000 家自动创建异步导出任务、轮询进度并下载清单）" if will_async else ""

    confirmation_card = {
        "requires_user_confirmation": True,
        "pool_total": primary_total,
        "async_export_auto_enabled": will_async,
        "async_export_threshold": ASYNC_EXPORT_THRESHOLD,
        "tag_group_count": len(tag_groups),
        "inherited_tag_count": len(inherited_tags),
        "questions": [
            "1. 条件是否需要修改？（如调整目标区域、国标行业、企业规模人数、注册资本门槛或业务/排噪关键词）",
            "2. 是否执行全量导出并生成『离线交互区域分布看板 HTML + 机构级 Word 专报 + 结构化 JSON』？大名单推荐先用高筛条件组集合全池打标替代昂贵单企明细，请确认以下方案：",
        ],
        "delivery_options": [
            {
                "option_id": "full_tiered",
                "label": f"【推荐】全量 {n_est} 家导出上地图与 Word 专报{async_hint} + 高筛条件组全池打标（~{len(tag_groups)}组集合查询替代全池单企明细）+ Top {top_k} 深度补全与重点客户核查",
                "cli_flags": "--composite-mode anchor_weighted --export-all --tag-by-filter auto --enrich-top 50 --enrich-depth standard --no-aux-channels",
                "estimated_calls": recall_calls + tag_calls_est + top_k * 4,
                "recommended": True,
            },
            {
                "option_id": "full_filter_tag_only",
                "label": f"【超大名单极致省钱】全量 {n_est} 家导出上地图与 Word 专报{async_hint} + 纯高筛条件组集合全池打标（0 次单企明细调用，仍可完成大屏 7 维筛选与分层交付）",
                "cli_flags": "--composite-mode anchor_weighted --export-all --tag-by-filter always --enrich-top 0 --enrich-depth none --no-aux-channels",
                "estimated_calls": recall_calls + tag_calls_est,
                "recommended": False,
            },
            {
                "option_id": "full_base_only",
                "label": f"全量 {n_est} 家导出上地图与 Word 专报{async_hint} + 全量工商照面精准落点（按企计费，适合中小体量）",
                "cli_flags": "--composite-mode anchor_weighted --export-all --tag-by-filter auto --enrich-depth base_only --enrich-top -1 --no-aux-channels",
                "estimated_calls": recall_calls + min(n_est, 2000),
                "recommended": False,
            },
            {
                "option_id": "sample_100",
                "label": "仅抽样 Top 100 家深度核验（控量快速试跑）",
                "cli_flags": "--max-leads 100 --enrich-depth standard",
                "estimated_calls": min(15, recall_calls) + min(n_est, 100) * 4,
                "recommended": False,
            },
        ],
    }

    return {
        "mode": "multi_filter_preview" if len(group_previews) > 1 else "preview",
        "strategy_tier": strategy_tier,
        "composite_mode": composite_mode,
        "pool_total": primary_total,
        "tam_funnel": tam_funnel,
        "sourcing_channel_previews": sourcing_previews,
        "group_count": len(group_previews),
        "groups": group_previews,
        "multi_hit_preview_count": len(multi_hit_samples),
        "multi_hit_preview_samples": multi_hit_samples[:15],
        "recommendation": recommendation,
        "confirmation_card": confirmation_card,
        "ledger_stats": ledger.stats(),
    }


async def run_live_pipeline(
    client: ProspectMCPClient,
    ledger: QueryLedger,
    brief: dict[str, Any],
    *,
    strategy_tier: str = "balanced",
    composite_mode: str = "weighted_overlap",
    min_group_hits: int = 2,
    multi_filter: bool = True,
    max_leads: int = 100,
    export_all: bool = False,
    enrich_top: int | None = None,
    async_export: bool = False,
    tag_by_filter: str = "auto",
    enrich_depth: str = "standard",
    enable_aux_channels: bool = True,
    enable_tam_sizing: bool = True,
    ai_judgments_raw: dict[str, Any] | None = None,
    web_intel_raw: dict[str, Any] | None = None,
    executive_brief_raw: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute budgeted Multi-Filter Composite recall + TAM sizing + dedicated sourcing + dual-track risk enrichment."""
    strategy_bundle = compile_strategies(
        brief, selected_tier=strategy_tier, composite_mode=composite_mode, min_group_hits=min_group_hits
    )
    mf_plan = strategy_bundle["multi_filter_plan"]
    groups = mf_plan["groups"] if multi_filter else mf_plan["groups"][:1]

    products_called: set[str] = set()
    raw_candidates: list[dict[str, Any]] = []
    negative_diff_keys: set[str] = set()
    group_stats: list[dict[str, Any]] = []
    async_export_tasks: list[dict[str, Any]] = []
    billing_unknown_events: list[dict[str, str]] = []
    pool_total: int | None = None
    budget_capped = False
    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    # 0. Instant (<0.5s, zero-export) TAM/SAM Regional-Industry Funnel Sizing
    tam_funnel: list[dict[str, Any]] = []
    if enable_tam_sizing:
        tam_funnel, tam_capped = await _run_tam_funnel_sizing(
            client, ledger, strategy_bundle, products_called, billing_unknown_events
        )
        if tam_capped:
            budget_capped = True

    # 1. Execute every high-filter group with calibrated 500-row sync cap + async/sharded full recall
    pos_groups = [g for g in groups if g["role"] == "positive"]
    per_page = 50
    sync_recall_cap = 500  # PaaS 690dcb1b hard depth ceiling: pageIndex * pageSize <= 500

    def _record_group_rows(grp: dict[str, Any], rows: list[dict[str, Any]]) -> None:
        if grp["role"] == "exclude_diff":
            for row in rows:
                negative_diff_keys.add(
                    _candidate_dedup_key(row.get("name", ""), row.get("socialCode", ""), row.get("_id", ""))
                )
        else:
            for row in rows:
                loc_fields: dict[str, Any] = {}
                if row.get("_shard_province"):
                    loc_fields["province"] = row["_shard_province"]
                if row.get("_shard_city"):
                    loc_fields["city"] = row["_shard_city"]
                if loc_fields:
                    loc_fields["location_source"] = "高筛区域精准归属"
                raw_candidates.append({
                    "name": row.get("name", ""),
                    "nameId": row.get("_id", ""),
                    "socialCreditCode": row.get("socialCode", ""),
                    **loc_fields,
                    "recall_channels": [grp["label"]],
                    "matched_filter_groups": [grp["group_id"]],
                    "composite_score": float(grp["weight"]),
                    "evidence_snippets": [f"高筛组[{grp['label']}]命中：{grp['rationale']}"],
                    "evidence_details": [
                        {
                            "source_channel": f"信号通道：{grp['label']}",
                            "evidence_type": grp["label"],
                            "evidence_text": grp["rationale"],
                            "observed_date": today_str,
                        }
                    ],
                    "available_evidence_fields": {"name", "recall_channels", "matched_filter_groups"},
                })

    for grp in groups:
        if budget_capped:
            break
        grp_total: int | None = None
        grp_fetched = 0

        # Always fetch Page 1 first to observe exact pool total
        try:
            first_data, _ = await ledger.execute(
                "prospect_query_advanced_filter_preview",
                {"filter": grp["advanced_filter_json"], "pageIndex": 1, "pageSize": per_page},
                client.call,
            )
            products_called.add("690dcb1b9c9dc8d0ff3c40eb")
        except LedgerMismatchError:
            raise
        except BillingUnknownLockError:
            billing_unknown_events.append({"stage": "filter_group", "target": grp["group_id"], "tool": "prospect_query_advanced_filter_preview"})
            continue
        except BudgetExceededError:
            budget_capped = True
            break

        if str(first_data.get("total", "")).isdigit():
            grp_total = int(first_data["total"])
        if grp["group_id"] == "G1_core_scene" and grp_total is not None:
            pool_total = grp_total

        first_rows = first_data.get("resultList") if isinstance(first_data.get("resultList"), list) else []

        # Determine how many records to pull from this group (skill auto-selects sync / sharded / async by scope)
        if export_all:
            if grp["group_id"] == "G1_core_scene":
                target_for_grp = min(grp_total or len(first_rows), 100000)
            else:
                signal_cap = min(sync_recall_cap, max(250, pool_total or sync_recall_cap))
                target_for_grp = min(grp_total or signal_cap, signal_cap)
        else:
            if grp["role"] == "exclude_diff":
                target_for_grp = min(grp_total or 100, sync_recall_cap, max(50, min(200, int(max_leads))))
            elif grp["group_id"] == "G1_core_scene":
                raw_lim = max(50, int(max_leads))
                target_for_grp = min(grp_total or raw_lim, raw_lim, 100000)
            else:
                target_for_grp = min(grp_total or max(50, int(max_leads)), sync_recall_cap, max(50, int(max_leads)))

        used_full_g1 = False
        async_id_only_rows: list[dict[str, Any]] = []
        if (
            grp["group_id"] == "G1_core_scene"
            and not budget_capped
            and (grp_total is None or grp_total > len(first_rows))
        ):
            g1_fetch_mode = _select_filter_fetch_mode(
                target_for_grp,
                grp_total,
                force_async=async_export,
                sync_cap=sync_recall_cap,
            )
            # Step 1A: 圈定拉取范围 > 1,000 家（或显式覆写）自动走异步导出任务流：
            # 690460c0 创建任务 -> 6909ea11 高筛条件组获取名单轮询进度 -> 下载全量清单解析
            if g1_fetch_mode == "async_export":
                max_cnt = min(100000, max(1, target_for_grp))
                try:
                    async_res = await _run_async_filter_export(
                        client, ledger, grp["advanced_filter_json"], max_cnt
                    )
                    products_called.add("690460c084846dd1c939abef")
                    if async_res["task_id"]:
                        products_called.add("6909ea11766b5bfa5d338247")
                    async_export_tasks.append({
                        "group_id": grp["group_id"],
                        "task_id": async_res["task_id"],
                        "status": async_res["status"],
                        "url": async_res["url"],
                        "parsed_count": len(async_res["records"]),
                        "cache_file": async_res.get("cache_file") or "",
                    })
                    if async_res["records"]:
                        if any(str(r.get("name") or "").strip() for r in async_res["records"]):
                            _record_group_rows(grp, async_res["records"])
                            grp_fetched = len(async_res["records"])
                            used_full_g1 = True
                        else:
                            async_id_only_rows = list(async_res["records"])
                except LedgerMismatchError:
                    raise
                except BillingUnknownLockError:
                    billing_unknown_events.append({"stage": "async_export", "target": grp["group_id"], "tool": "prospect_query_advanced_filter_create_task"})
                except BudgetExceededError:
                    budget_capped = True
                except SkillError as exc:
                    async_export_tasks.append({
                        "group_id": grp["group_id"],
                        "task_id": "",
                        "status": f"error:{exc.code}",
                        "url": "",
                        "parsed_count": 0,
                        "cache_file": "",
                    })
                except Exception:
                    pass

            # Step 1B: 501–1,000 家（或异步仅返回 nameId 需补全企业名称时的自动分片水合）
            if not used_full_g1 and not budget_capped and g1_fetch_mode in ("async_export", "sharded_sync"):
                try:
                    sharded_rows, shard_capped = await _sharded_sync_pull(
                        client, ledger, grp["advanced_filter"], products_called, sync_cap=sync_recall_cap
                    )
                    if shard_capped:
                        budget_capped = True
                    if len(sharded_rows) > len(first_rows):
                        combined_rows = list(sharded_rows)
                        if async_id_only_rows:
                            sharded_ids = {str(r.get("_id") or "").strip() for r in sharded_rows if r.get("_id")}
                            for ar in async_id_only_rows:
                                aid = str(ar.get("_id") or "").strip()
                                if aid and aid not in sharded_ids:
                                    combined_rows.append(ar)
                        _record_group_rows(grp, combined_rows)
                        grp_fetched = len(combined_rows)
                        used_full_g1 = True
                except LedgerMismatchError:
                    raise
                except BillingUnknownLockError:
                    billing_unknown_events.append({"stage": "sharded_sync", "target": grp["group_id"], "tool": "prospect_query_advanced_filter_preview"})
                except BudgetExceededError:
                    budget_capped = True
                except Exception:
                    pass

            if not used_full_g1 and async_id_only_rows:
                _record_group_rows(grp, async_id_only_rows)
                grp_fetched = len(async_id_only_rows)
                used_full_g1 = True

        if not used_full_g1:
            _record_group_rows(grp, first_rows)
            grp_fetched += len(first_rows)
            sync_target = min(target_for_grp, sync_recall_cap)
            pages = max(1, math.ceil(sync_target / per_page))
            if len(first_rows) >= per_page and grp_fetched < sync_target and not budget_capped:
                for page in range(2, pages + 1):
                    try:
                        data, _ = await ledger.execute(
                            "prospect_query_advanced_filter_preview",
                            {"filter": grp["advanced_filter_json"], "pageIndex": page, "pageSize": per_page},
                            client.call,
                        )
                        products_called.add("690dcb1b9c9dc8d0ff3c40eb")
                    except LedgerMismatchError:
                        raise
                    except BillingUnknownLockError:
                        billing_unknown_events.append({"stage": "filter_page", "target": f"{grp['group_id']}:p{page}", "tool": "prospect_query_advanced_filter_preview"})
                        break
                    except BudgetExceededError:
                        budget_capped = True
                        break
                    except SkillError as exc:
                        if exc.code in ("upstream_rejected", "upstream_schema_error", "invalid_response"):
                            break
                        raise
                    rows = data.get("resultList") if isinstance(data.get("resultList"), list) else []
                    _record_group_rows(grp, rows)
                    grp_fetched += len(rows)
                    if len(rows) < per_page or grp_fetched >= sync_target:
                        break

        group_stats.append({
            "group_id": grp["group_id"],
            "label": grp["label"],
            "role": grp["role"],
            "weight": grp["weight"],
            "pool_total": grp_total,
            "fetched": grp_fetched,
        })

    # 1.5 Dedicated Multi-Channel Sourcing (Factories / Channels / Exhibitors) — always runs when explicitly configured
    sourcing_channel_stats: list[dict[str, Any]] = []
    if strategy_bundle.get("dedicated_sourcing_queries") and not budget_capped:
        sourcing_channel_stats, dedicated_cands, ded_capped = await _run_dedicated_sourcing_queries(
            client,
            ledger,
            strategy_bundle,
            products_called,
            billing_unknown_events,
            today_str=today_str,
            preview_only=False,
        )
        raw_candidates.extend(dedicated_cands)
        if ded_capped:
            budget_capped = True

    # 2. Optional Auxiliary Recall (downstream / reverse search)
    if enable_aux_channels and not budget_capped:
        for aux in strategy_bundle["auxiliary_queries"][:3]:
            tool = aux["tool_name"]
            if tool == "prospect_query_downstream_products":
                continue
            try:
                data, _ = await ledger.execute(tool, aux["params"], client.call)
                products_called.add(ROUTES_BY_TOOL(tool))
            except LedgerMismatchError:
                raise
            except BillingUnknownLockError:
                billing_unknown_events.append({"stage": "aux_recall", "target": tool, "tool": tool})
                continue
            except BudgetExceededError:
                budget_capped = True
                break
            except Exception:
                continue
            rows = data.get("resultList") if isinstance(data.get("resultList"), list) else []
            for row in rows[:20]:
                cname = row.get("name") or ""
                nid = row.get("nameId") or row.get("enterpriseId") or ""
                if not cname and isinstance(row.get("biddingPurchasingInfoList"), list) and row["biddingPurchasingInfoList"]:
                    first_buyer = row["biddingPurchasingInfoList"][0]
                    cname = first_buyer.get("name", "")
                    nid = first_buyer.get("nameId", "")
                if not cname:
                    continue
                cap_disp, cap_num = _fmt_capital(row.get("regCapital"), row.get("regCapitalValue"), row.get("regCapitalCoinType"))
                raw_candidates.append({
                    "name": cname,
                    "nameId": nid,
                    "province": row.get("province") or "-",
                    "city": row.get("city") or "-",
                    "found_time": row.get("foundTime") or "-",
                    "reg_capital_display": cap_disp,
                    "reg_capital_num": cap_num,
                    "recall_channels": [aux["purpose"]],
                    "matched_filter_groups": [f"AUX_{aux['channel']}"],
                    "composite_score": 1.5,
                    "evidence_snippets": [aux["purpose"]],
                    "evidence_details": [
                        {
                            "source_channel": format_filter_group(aux["channel"]),
                            "evidence_type": "多维反向召回",
                            "evidence_text": aux["purpose"],
                            "observed_date": today_str,
                        }
                    ],
                    "available_evidence_fields": {"name", "recall_channels"},
                })

    # 3. Pre-merge multi-group hits across ALL identity aliases (socialCreditCode / nameId / normalized name)
    #    BEFORE enrichment so channels lacking socialCode (factories/channels/exhibitors) still merge cleanly!
    excl_index = build_exclusion_index(list(brief.get("exclusions") or []))
    merged_pre: dict[str, dict[str, Any]] = {}
    pre_alias_to_key: dict[str, str] = {}
    pre_duplicates: list[dict[str, Any]] = []
    for item in raw_candidates:
        nm_raw = str(item.get("name") or "")
        cc_raw = str(item.get("socialCreditCode") or "")
        nid_raw = str(item.get("nameId") or "")
        aliases = [
            a
            for a in (
                f"cc:{normalize_credit_code(cc_raw)}" if normalize_credit_code(cc_raw) else "",
                f"id:{nid_raw.strip()}" if nid_raw.strip() else "",
                f"nm:{normalize_company_name(nm_raw)}" if normalize_company_name(nm_raw) else "",
            )
            if a
        ]
        matched_key = next((pre_alias_to_key[a] for a in aliases if a in pre_alias_to_key), None)
        key = matched_key or _candidate_dedup_key(nm_raw, cc_raw, nid_raw)
        if key not in merged_pre:
            merged_pre[key] = item
            for a in aliases:
                pre_alias_to_key[a] = key
            continue
        existing = merged_pre[key]
        for a in aliases:
            pre_alias_to_key[a] = key
        for ch in item.get("recall_channels") or []:
            if ch not in existing["recall_channels"]:
                existing["recall_channels"].append(ch)
        for grp_id in item.get("matched_filter_groups") or []:
            if grp_id not in existing["matched_filter_groups"]:
                existing["matched_filter_groups"].append(grp_id)
                existing["composite_score"] = round(
                    float(existing.get("composite_score") or 0.0) + float(item.get("composite_score") or 1.5), 2
                )
        for sn in item.get("evidence_snippets") or []:
            if sn not in existing["evidence_snippets"]:
                existing["evidence_snippets"].append(sn)
        for ev in item.get("evidence_details") or []:
            existing["evidence_details"].append(ev)
        for tg in item.get("business_tags") or []:
            if tg not in existing.setdefault("business_tags", []):
                existing["business_tags"].append(tg)
        for ct in item.get("channel_types") or []:
            if ct not in existing.setdefault("channel_types", []):
                existing["channel_types"].append(ct)
        if item.get("has_factory_evidence"):
            existing["has_factory_evidence"] = True
        if not existing.get("name") and item.get("name"):
            existing["name"] = item["name"]
            existing["needs_name_hydration"] = False
        if not existing.get("socialCreditCode") and item.get("socialCreditCode"):
            existing["socialCreditCode"] = item["socialCreditCode"]
        if not existing.get("nameId") and item.get("nameId"):
            existing["nameId"] = item["nameId"]
        if (not existing.get("reg_capital_display") or existing.get("reg_capital_display") == "-") and item.get("reg_capital_display") not in (None, "", "-"):
            existing["reg_capital_display"] = item["reg_capital_display"]
            existing["reg_capital_num"] = item.get("reg_capital_num")
        if (not existing.get("found_time") or existing.get("found_time") == "-") and item.get("found_time") not in (None, "", "-"):
            existing["found_time"] = item["found_time"]
        existing.setdefault("available_evidence_fields", set()).update(item.get("available_evidence_fields") or set())
        pre_duplicates.append(item)

    ranked_keys = sorted(
        merged_pre.keys(),
        key=lambda k: (
            k in negative_diff_keys,
            -len(merged_pre[k].get("matched_filter_groups") or []),
            -float(merged_pre[k].get("composite_score") or 0.0),
        ),
    )

    eligible_pool_keys: list[str] = []
    kept_pre_keys: set[str] = set()
    for key in ranked_keys:
        item = merged_pre[key]
        if key in negative_diff_keys:
            item["hit_negative_diff_group"] = True
        cc = normalize_credit_code(str(item.get("socialCreditCode") or ""))
        nid = str(item.get("nameId") or "").strip()
        nm = normalize_company_name(str(item.get("name") or ""))
        if cc in excl_index["by_credit"] or nid in excl_index["by_id"] or nm in excl_index["by_name"]:
            kept_pre_keys.add(key)
            continue
        grp_list = item.get("matched_filter_groups") or []
        has_dedicated = bool(set(grp_list) & _DEDICATED_SOURCING_CHANNELS)
        if composite_mode == "anchor_weighted" and len(pos_groups) >= 1:
            if "G1_core_scene" not in grp_list and not has_dedicated:
                continue
        if composite_mode == "anchor_intersection" and len(pos_groups) >= 2:
            if "G1_core_scene" not in grp_list or len(grp_list) < min_group_hits:
                continue
        if composite_mode == "intersection" and len(pos_groups) >= min_group_hits and len(grp_list) < min_group_hits:
            continue
        eligible_pool_keys.append(key)

    if not export_all and len(eligible_pool_keys) > max_leads:
        if sourcing_channel_stats:
            selected_keys: list[str] = []
            selected_set: set[str] = set()
            buckets: list[list[str]] = []
            multi_keys = [k for k in eligible_pool_keys if len(merged_pre[k].get("matched_filter_groups") or []) >= 2]
            if multi_keys:
                buckets.append(multi_keys)
            for ch_code in ("search_factories", "search_channels", "search_exhibitors", "G1_core_scene"):
                bk = [k for k in eligible_pool_keys if ch_code in (merged_pre[k].get("matched_filter_groups") or [])]
                if bk:
                    buckets.append(bk)
            ptrs_k = [0] * len(buckets)
            while len(selected_keys) < max_leads:
                progressed = False
                for bi, bk in enumerate(buckets):
                    while ptrs_k[bi] < len(bk) and bk[ptrs_k[bi]] in selected_set:
                        ptrs_k[bi] += 1
                    if ptrs_k[bi] < len(bk):
                        k_pick = bk[ptrs_k[bi]]
                        selected_keys.append(k_pick)
                        selected_set.add(k_pick)
                        ptrs_k[bi] += 1
                        progressed = True
                        if len(selected_keys) >= max_leads:
                            break
                if not progressed:
                    break
            for k in eligible_pool_keys:
                if len(selected_keys) >= max_leads:
                    break
                if k not in selected_set:
                    selected_keys.append(k)
                    selected_set.add(k)
            chosen_keys = selected_keys
        else:
            chosen_keys = eligible_pool_keys[:max_leads]
    else:
        chosen_keys = eligible_pool_keys

    eligible_targets: list[dict[str, Any]] = [merged_pre[k] for k in chosen_keys]
    kept_pre_keys.update(chosen_keys)

    # 4. Tiered Enrichment (prioritized: multi-hit candidates FIRST, plus balanced slots across active dedicated channels)
    if enrich_depth == "none" or enrich_top == 0:
        effective_enrich_limit = 0
    elif enrich_top is not None and enrich_top < 0:
        effective_enrich_limit = len(eligible_targets)
    elif enrich_top is not None:
        effective_enrich_limit = min(len(eligible_targets), max(0, int(enrich_top)))
    elif export_all:
        effective_enrich_limit = min(50, len(eligible_targets))
    else:
        effective_enrich_limit = len(eligible_targets)

    enrich_indices: set[int] = set()
    if effective_enrich_limit > 0:
        if sourcing_channel_stats and effective_enrich_limit < len(eligible_targets):
            # Reserve multi-channel cross-hits first, then round-robin top leads from each active sourcing channel + G1
            active_buckets: list[list[int]] = []
            multi_hit_idxs = [i for i, it in enumerate(eligible_targets) if len(it.get("matched_filter_groups") or []) >= 2]
            if multi_hit_idxs:
                active_buckets.append(multi_hit_idxs)
            for ch_code in ("search_factories", "search_channels", "search_exhibitors", "G1_core_scene"):
                b = [i for i, it in enumerate(eligible_targets) if ch_code in (it.get("matched_filter_groups") or [])]
                if b:
                    active_buckets.append(b)
            # Round-robin fill up to effective_enrich_limit
            ptrs = [0] * len(active_buckets)
            while len(enrich_indices) < effective_enrich_limit:
                progressed = False
                for bi, bucket in enumerate(active_buckets):
                    while ptrs[bi] < len(bucket) and bucket[ptrs[bi]] in enrich_indices:
                        ptrs[bi] += 1
                    if ptrs[bi] < len(bucket):
                        enrich_indices.add(bucket[ptrs[bi]])
                        ptrs[bi] += 1
                        progressed = True
                        if len(enrich_indices) >= effective_enrich_limit:
                            break
                if not progressed:
                    break
            for i in range(len(eligible_targets)):
                if len(enrich_indices) >= effective_enrich_limit:
                    break
                enrich_indices.add(i)
        else:
            enrich_indices = set(range(effective_enrich_limit))

    for idx_target, item in enumerate(eligible_targets):
        if idx_target not in enrich_indices or budget_capped:
            item["enrichment_level"] = "recall_only"
            if not item.get("city") or item.get("city") == "-" or not item.get("province") or item.get("province") == "-":
                inf_prov, inf_city, loc_src = _infer_location_from_name_and_brief(str(item.get("name") or ""), brief)
                if not item.get("province") or item.get("province") == "-":
                    item["province"] = inf_prov
                if not item.get("city") or item.get("city") == "-":
                    item["city"] = inf_city
                item["location_source"] = loc_src
            continue

        item["enrichment_level"] = enrich_depth
        match_kw = item.get("socialCreditCode") or item.get("nameId") or item.get("name")
        kw_type = "socialCreditCode" if item.get("socialCreditCode") else ("nameId" if item.get("nameId") else "name")
        base_args = {"matchKeyword": match_kw, "keywordType": kw_type}

        # Base
        try:
            base = (await ledger.execute("prospect_query_enterprise_base", base_args, client.call))[0]
            products_called.add("66dbccbec7a7e3460f5e613f")
            if base:
                addr = base.get("addressValue") or {}
                ind = base.get("industry") or {}
                cap_disp, cap_num = _fmt_capital(base.get("regCapital"))
                item["name"] = base.get("name") or item["name"]
                item["socialCreditCode"] = base.get("socialCreditCode") or item.get("socialCreditCode", "")
                item["oper_status"] = base.get("operStatus") or item.get("oper_status", "营业")
                item["province"] = addr.get("province") or item.get("province", "-")
                item["city"] = addr.get("city") or item.get("city", "-")
                item["district"] = addr.get("district") or "-"
                item["location_source"] = "工商照面实核"
                item["industry"] = ind.get("thirdIndustry") or ind.get("secondIndustry") or ind.get("firstIndustry") or "-"
                item["found_time"] = base.get("foundTime") or "-"
                item["reg_capital_display"] = cap_disp
                item["reg_capital_num"] = cap_num
                item["business_scope"] = base.get("business") or ""
                item["available_evidence_fields"].update({"name", "oper_status", "industry", "business_scope"})
        except LedgerMismatchError:
            raise
        except BillingUnknownLockError:
            billing_unknown_events.append({"stage": "enrich_base", "target": str(item.get("name") or "")[:40], "tool": "prospect_query_enterprise_base"})
            item["enrichment_level"] = "partial_billing_unknown"
            continue
        except BudgetExceededError:
            budget_capped = True
            item["enrichment_level"] = "recall_only"
            inf_prov, inf_city, loc_src = _infer_location_from_name_and_brief(str(item.get("name") or ""), brief)
            item.setdefault("province", inf_prov)
            item.setdefault("city", inf_city)
            item["location_source"] = loc_src
            continue
        except Exception:
            pass

        # Backfill location from name if base missed city/province
        if not item.get("city") or item.get("city") == "-":
            inf_prov, inf_city, loc_src = _infer_location_from_name_and_brief(str(item.get("name") or ""), brief)
            if not item.get("province") or item.get("province") == "-":
                item["province"] = inf_prov
            if inf_city != "-":
                item["city"] = inf_city
                item.setdefault("location_source", loc_src)

        if enrich_depth == "base_only":
            continue

        # Tags (also compensates for 2010-restricted high-tech/specialized flags!)
        try:
            tags = (await ledger.execute("prospect_query_enterprise_tags", base_args, client.call))[0]
            products_called.add("669e531ce1fd7bff82321d8d")
            if tags:
                item["business_tags"] = list(tags.get("businessTags") or [])
                quals = []
                if tags.get("isHighTechEnterprise"):
                    quals.append("高新技术企业")
                if tags.get("isSpecializedAndNewGiant"):
                    quals.append("专精特新小巨人")
                elif tags.get("isSpecializedAndNew"):
                    quals.append("专精特新中小企业")
                if tags.get("isGazelleEnterprise"):
                    quals.append("瞪羚企业")
                if tags.get("isUnicornEnterprise"):
                    quals.append("独角兽")
                if tags.get("hasStock"):
                    quals.append("上市企业")
                existing_quals = list(item.get("qualifications") or [])
                for q in quals:
                    if q not in existing_quals:
                        existing_quals.append(q)
                item["qualifications"] = existing_quals
                item["is_anomaly"] = bool(tags.get("isAnomaly"))
                if tags.get("enterpriseScaleAlgValue"):
                    item["scale"] = str(tags["enterpriseScaleAlgValue"])
                item["available_evidence_fields"].update({"business_tags", "qualifications"})
        except LedgerMismatchError:
            raise
        except BillingUnknownLockError:
            billing_unknown_events.append({"stage": "enrich_tags", "target": str(item.get("name") or "")[:40], "tool": "prospect_query_enterprise_tags"})
        except BudgetExceededError:
            budget_capped = True
            continue
        except Exception:
            pass

        if enrich_depth in ("standard", "deep"):
            try:
                met = (await ledger.execute("prospect_query_enterprise_metrics", base_args, client.call))[0]
                products_called.add("67f395f086f49583db6a7939")
                if met:
                    if met.get("enterpriseSize"):
                        item["scale"] = str(met["enterpriseSize"])
                    if met.get("isAboveScaleIndustry"):
                        item.setdefault("qualifications", []).append("规上工业")
                    item["available_evidence_fields"].add("scale")
            except LedgerMismatchError:
                raise
            except BillingUnknownLockError:
                billing_unknown_events.append({"stage": "enrich_metrics", "target": str(item.get("name") or "")[:40], "tool": "prospect_query_enterprise_metrics"})
            except BudgetExceededError:
                budget_capped = True
                continue
            except Exception:
                pass

            anom_raw: dict[str, Any] = {}
            anom_queried = False
            try:
                anom = (await ledger.execute("prospect_query_enterprise_operating_anomalies", base_args, client.call))[0]
                products_called.add("66a248f381d41651f2689d95")
                anom_queried = True
                if isinstance(anom, dict):
                    anom_raw = anom
            except LedgerMismatchError:
                raise
            except BillingUnknownLockError:
                billing_unknown_events.append({"stage": "enrich_anomalies", "target": str(item.get("name") or "")[:40], "tool": "prospect_query_enterprise_operating_anomalies"})
            except BudgetExceededError:
                budget_capped = True
                continue
            except Exception:
                pass

            lit_raw: dict[str, Any] = {}
            lit_queried = False
            try:
                lit = (await ledger.execute("prospect_query_enterprise_litigation", base_args, client.call))[0]
                products_called.add("66bb1aa834d3cd3e43928163")
                lit_queried = True
                if isinstance(lit, dict):
                    lit_raw = lit
            except LedgerMismatchError:
                raise
            except BillingUnknownLockError:
                billing_unknown_events.append({"stage": "enrich_litigation", "target": str(item.get("name") or "")[:40], "tool": "prospect_query_enterprise_litigation"})
            except BudgetExceededError:
                budget_capped = True
                continue
            except Exception:
                pass

            if anom_queried or lit_queried:
                dual = _evaluate_candidate_dual_risk(lit_raw, anom_raw)
                item["risk_dual_track"] = dual
                item["anomaly_count"] = int(dual["active_anomaly_count"])
                if anom_queried:
                    # Authoritative anomaly check overrides stale tag-level isAnomaly flag when all anomalies were removed
                    item["is_anomaly"] = int(dual["active_anomaly_count"]) > 0
                item["litigation_severe_count"] = int(dual["current_severe_litigation_count"])
                item["available_evidence_fields"].add("risk_dual_track")
                if dual["risk_tier"] == "historical_only":
                    item.setdefault("evidence_snippets", []).append(
                        f"风险时效核验：当前清洁（{dual['historical_summary']}，已移出/超12月窗口未误杀）"
                    )
                    item.setdefault("evidence_details", []).append({
                        "source_channel": "风险时效分层核验",
                        "evidence_type": "历史已结风险（当前清洁）",
                        "evidence_text": dual["historical_summary"],
                        "observed_date": today_str,
                    })
                elif dual["risk_tier"] == "current_watch":
                    item.setdefault("evidence_snippets", []).append(
                        f"风险时效核验：当前/近12月关注（{dual['current_summary']}）"
                    )
                    item.setdefault("evidence_details", []).append({
                        "source_channel": "风险时效分层核验",
                        "evidence_type": "当前/近12月一般涉诉关注",
                        "evidence_text": dual["current_summary"],
                        "observed_date": today_str,
                    })

        if enrich_depth == "deep":
            for tool_name, pid in (
                ("prospect_query_factory_info", "66aa4eac4bb1f40b86c46ebd"),
                ("prospect_query_enterprise_channels", "66b71b498dd25dbfbe8b0a90"),
                ("prospect_query_recruitment_details", "66b338e274bf098447db7f09"),
                ("prospect_query_enterprise_bids", "66bf124bf134a4c21b4fc2fa"),
            ):
                try:
                    extra = (await ledger.execute(tool_name, base_args, client.call))[0]
                    products_called.add(pid)
                except LedgerMismatchError:
                    raise
                except BillingUnknownLockError:
                    billing_unknown_events.append({"stage": "enrich_deep", "target": str(item.get("name") or "")[:40], "tool": tool_name})
                    continue
                except BudgetExceededError:
                    budget_capped = True
                    break
                except Exception:
                    continue
                if not extra:
                    continue
                if tool_name == "prospect_query_factory_info" and (extra.get("factoryScale") or extra.get("assemblyLine")):
                    item["has_factory_evidence"] = True
                    item.setdefault("evidence_snippets", []).append(
                        f"工厂规模：{extra.get('factoryScale', '-')}，产线：{extra.get('assemblyLine', '-')}"
                    )
                    item["available_evidence_fields"].add("factory_info")
                elif tool_name == "prospect_query_enterprise_channels" and extra.get("channelTypeList"):
                    item["channel_types"] = list(extra.get("channelTypeList") or [])
                    item["available_evidence_fields"].add("channel_types")
                elif tool_name == "prospect_query_recruitment_details" and extra.get("resultList"):
                    item["has_recruitment_evidence"] = True
                    jobs = [r.get("recruitingName", "") for r in extra["resultList"][:3] if r.get("recruitingName")]
                    if jobs:
                        item.setdefault("evidence_snippets", []).append(f"近期招聘：{'、'.join(jobs)}")
                        item["available_evidence_fields"].add("recruitment")
                elif tool_name == "prospect_query_enterprise_bids" and extra.get("resultList"):
                    item["has_bidding_evidence"] = True
                    bids = [r.get("title", "") for r in extra["resultList"][:2] if r.get("title")]
                    if bids:
                        item.setdefault("evidence_snippets", []).append(f"招投标记录：{'；'.join(bids)}")
                        item["available_evidence_fields"].add("bidding")
            if budget_capped:
                continue

    # 5. Set-Based High-Filter Tagging (G1 ∩ TagCondition): stamp whole pool cheaply after Top-K enrichment
    tag_plan = strategy_bundle.get("tag_filter_plan") or {"inherited_tags": [], "groups": []}
    tag_group_stats: list[dict[str, Any]] = []
    applied_tags_by_idx: dict[int, list[str]] = {}
    tag_mode_choice = str(tag_by_filter or "auto").strip().lower()
    if tag_mode_choice not in ("auto", "always", "off"):
        tag_mode_choice = "auto"

    # Build fast multi-key lookup across eligible_targets so set-tag rows never leak outside pool
    target_lookup: dict[str, int] = {}
    for tidx, item in enumerate(eligible_targets):
        nm_raw = str(item.get("name") or "")
        cc_raw = str(item.get("socialCreditCode") or "")
        nid_raw = str(item.get("nameId") or "")
        for k_cand in (
            _candidate_dedup_key(nm_raw, cc_raw, nid_raw),
            f"cc:{normalize_credit_code(cc_raw)}" if normalize_credit_code(cc_raw) else "",
            f"id:{nid_raw.strip()}" if nid_raw.strip() else "",
            f"nm:{normalize_company_name(nm_raw)}" if normalize_company_name(nm_raw) else "",
        ):
            if k_cand:
                target_lookup.setdefault(k_cand, tidx)

    if tag_mode_choice != "off" and eligible_targets:
        has_g1_targets = any("G1_core_scene" in (it.get("matched_filter_groups") or []) for it in eligible_targets)
        for inh in tag_plan.get("inherited_tags") or []:
            inh_cnt = 0
            for tidx, item in enumerate(eligible_targets):
                if has_g1_targets and "G1_core_scene" not in (item.get("matched_filter_groups") or []):
                    continue
                _apply_tag_to_item(
                    item,
                    target_field=inh["target_field"],
                    tag_value=inh["tag_value"],
                    cap_num_wan=inh.get("cap_num_wan"),
                )
                applied_tags_by_idx.setdefault(tidx, []).append(inh["tag_value"])
                inh_cnt += 1
            tag_group_stats.append({
                "tag_id": inh["tag_id"],
                "label": inh["label"],
                "category": inh.get("category") or "约束零调用继承",
                "target_field": inh["target_field"],
                "pool_total": pool_total,
                "tagged_count": inh_cnt,
                "mode": "inherited",
            })

        should_run_tag_queries = (
            bool(tag_plan.get("groups"))
            and not budget_capped
            and (
                tag_mode_choice == "always"
                or (
                    tag_mode_choice == "auto"
                    and multi_filter
                    and effective_enrich_limit < len(eligible_targets)
                )
            )
        )
        if should_run_tag_queries:
            for tgrp in tag_plan.get("groups") or []:
                if budget_capped:
                    break
                pull_res = await _pull_tag_group_rows(
                    client,
                    ledger,
                    tgrp,
                    products_called,
                    pool_total=pool_total,
                    async_export=async_export,
                    sync_cap=sync_recall_cap,
                )
                if pull_res.get("async_meta"):
                    async_export_tasks.append(pull_res["async_meta"])
                if pull_res.get("budget_capped"):
                    budget_capped = True

                exec_mode = str(pull_res.get("mode") or "sync_paged")
                matched_indices: set[int] = set()
                if exec_mode == "full_pool_shortcut":
                    for tidx, item in enumerate(eligible_targets):
                        if has_g1_targets and "G1_core_scene" not in (item.get("matched_filter_groups") or []):
                            continue
                        matched_indices.add(tidx)
                else:
                    for row in pull_res.get("rows") or []:
                        if not isinstance(row, dict):
                            continue
                        rname = str(row.get("name") or "")
                        rcc = str(row.get("socialCode") or row.get("socialCreditCode") or "")
                        rnid = str(row.get("_id") or row.get("nameId") or "")
                        matched_tidx: int | None = None
                        for rk in (
                            _candidate_dedup_key(rname, rcc, rnid),
                            f"cc:{normalize_credit_code(rcc)}" if normalize_credit_code(rcc) else "",
                            f"id:{rnid.strip()}" if rnid.strip() else "",
                            f"nm:{normalize_company_name(rname)}" if normalize_company_name(rname) else "",
                        ):
                            if rk and rk in target_lookup:
                                matched_tidx = target_lookup[rk]
                                break
                        if matched_tidx is not None:
                            matched_indices.add(matched_tidx)

                for tidx in matched_indices:
                    item = eligible_targets[tidx]
                    _apply_tag_to_item(
                        item,
                        target_field=tgrp["target_field"],
                        tag_value=tgrp["tag_value"],
                        cap_num_wan=tgrp.get("cap_num_wan"),
                    )
                    applied_tags_by_idx.setdefault(tidx, []).append(tgrp["tag_value"])

                tag_group_stats.append({
                    "tag_id": tgrp["tag_id"],
                    "label": tgrp["label"],
                    "category": tgrp["category"],
                    "target_field": tgrp["target_field"],
                    "pool_total": pull_res.get("total"),
                    "tagged_count": len(matched_indices),
                    "mode": exec_mode,
                })

        for tidx, lbls in applied_tags_by_idx.items():
            if not lbls:
                continue
            item = eligible_targets[tidx]
            if item.get("enrichment_level") == "recall_only":
                item["enrichment_level"] = "filter_tagged"
            uniq_lbls = list(dict.fromkeys(lbls))
            item.setdefault("evidence_details", []).append({
                "source_channel": "高筛条件组集合打标",
                "evidence_type": "集合标签组合核验",
                "evidence_text": f"命中高筛组合标签：{'、'.join(uniq_lbls)}",
                "observed_date": today_str,
            })
            item.setdefault("evidence_snippets", []).append(f"高筛集合标签：{'、'.join(uniq_lbls[:5])}")

    filtered_raw = [
        merged_pre[k]
        for k in ranked_keys
        if k in kept_pre_keys and str(merged_pre[k].get("name") or "").strip()
    ]

    result = _finalize_candidate_records(
        filtered_raw,
        brief=brief,
        strategy_bundle=strategy_bundle,
        selected_tier=strategy_tier,
        pool_total=pool_total,
        group_stats=group_stats,
        negative_diff_keys=negative_diff_keys,
        ai_judgments_raw=ai_judgments_raw,
        web_intel_raw=web_intel_raw,
        executive_brief_raw=executive_brief_raw,
        ledger_stats=ledger.stats(),
        products_called=sorted(products_called),
        synthetic_demo=False,
        export_mode="export_all" if export_all else "sampled",
        async_export_tasks=async_export_tasks,
        tag_group_stats=tag_group_stats,
        tam_funnel=tam_funnel,
        sourcing_channel_stats=sourcing_channel_stats,
    )
    result["budget_capped"] = budget_capped
    result["billing_unknown_events"] = billing_unknown_events
    result["billing_unknown_isolated"] = len(billing_unknown_events)
    return result


def ROUTES_BY_TOOL(tool_name: str) -> str:
    for pid, route in ROUTES.items():
        if route["tool_name"] == tool_name:
            return pid
    return tool_name
