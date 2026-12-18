"""Derive the sales follow-up scope from a report's frozen candidate evidence."""
from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from typing import Any
from urllib.parse import urlsplit

SHORTLIST_LIMIT = 50
SELECTION_BASIS = "仅纳入 A 级候选。按 P0、P1 顺序排列，同优先级沿用原报告的命中信号组数及综合评分顺序，最多列 50 家。"
EVIDENCE_BOUNDARY = "分档用于安排沟通与核实顺序。采购意向、预算和成交情况须由后续沟通确认。"


def has_profile_review(record: Mapping[str, Any]) -> bool:
    return record.get("reviewed_by") == "host_llm"


def has_public_evidence(record: Mapping[str, Any]) -> bool:
    if str(record.get("web_intel_summary") or "").strip() in {"", "-", "—"}:
        return False
    try:
        date.fromisoformat(str(record.get("web_intel_date") or "").strip())
    except ValueError:
        return False

    sources = record.get("web_intel_urls")
    if not isinstance(sources, list) or not sources:
        return False
    try:
        urls = [urlsplit(str(source).strip()) for source in sources]
        return all(url.scheme in {"https", "http"} and url.hostname for url in urls)
    except ValueError:
        return False


def _count(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _is_tier_a(record: Mapping[str, Any]) -> bool:
    return str(record.get("tier") or "").upper() == "A"


def analyze_follow_up_scope(
    core: Mapping[str, Any],
) -> tuple[dict[str, Any], list[Mapping[str, Any]]]:
    """Separate recorded coverage, follow-up priority, and performed review."""
    funnel = core.get("funnel") or {}
    candidates = [row for row in (core.get("core_prospects") or []) if isinstance(row, Mapping)]
    tier_a = [row for row in candidates if _is_tier_a(row)]
    priority_rank = {"P0": 0, "P1": 1}
    shortlist = sorted(tier_a, key=lambda row: priority_rank.get(str(row.get("priority") or ""), 2))[:SHORTLIST_LIMIT]
    scope = {
        "market_pool_count": _count(funnel.get("pool_total")),
        "analyzed_count": _count(funnel.get("unique_fetched")),
        "eligible_count": len(candidates) if "core_prospects" in core else _count(funnel.get("core_prospect_count")),
        "priority_count": len(tier_a),
        "priority_p0_count": sum(row.get("priority") == "P0" for row in tier_a),
        "priority_p1_count": sum(row.get("priority") == "P1" for row in tier_a),
        "nurture_count": sum(str(row.get("tier") or "").upper() == "B" for row in candidates),
        "eligible_reviewed_count": sum(has_profile_review(row) for row in candidates),
        "eligible_public_evidence_count": sum(has_public_evidence(row) for row in candidates),
        "shortlist_count": len(shortlist),
        "shortlist_reviewed_count": sum(has_profile_review(row) for row in shortlist),
        "shortlist_public_evidence_count": sum(has_public_evidence(row) for row in shortlist),
        "shortlist_candidate_ids": [row.get("candidate_id") for row in shortlist],
        "shortlist_limit": SHORTLIST_LIMIT,
        "selection_basis": SELECTION_BASIS,
    }
    return scope, shortlist


def follow_up_status(record: Mapping[str, Any]) -> str:
    profile = "已整理画像与沟通要点" if has_profile_review(record) else "待复核画像与沟通要点"
    public = "有公开动态记录" if has_public_evidence(record) else "未记录公开动态"
    return f"{profile} · {public}"


def follow_up_copy(scope: Mapping[str, Any]) -> tuple[str, str, str]:
    pool, analyzed, eligible = (scope[key] for key in ("market_pool_count", "analyzed_count", "eligible_count"))
    market = f"市场筛查池 {pool:,} 家" if pool is not None else "市场筛查池规模未记录"
    analyzed_text = f"本批纳入分析 {analyzed:,} 家" if analyzed is not None else "本批分析数量未记录"
    eligible_text = f"筛后直客候选 {eligible:,} 家" if eligible is not None else "筛后直客候选数未记录"
    coverage = f"{market}，{analyzed_text}，{eligible_text}。"
    priority = (
        f"A 级优先跟进 {scope['priority_count']:,} 家"
        f"（P0 {scope['priority_p0_count']:,} 家、P1 {scope['priority_p1_count']:,} 家），"
        f"B 级常规培育 {scope['nurture_count']:,} 家。"
    )
    shortlist_count = scope["shortlist_count"]
    review = (
        f"优先跟进清单 {shortlist_count:,} 家，其中已整理画像与沟通要点 "
        f"{scope['shortlist_reviewed_count']:,}/{shortlist_count:,} 家，"
        f"有可追溯公开动态 {scope['shortlist_public_evidence_count']:,}/{shortlist_count:,} 家。"
        if shortlist_count else "本批没有 A 级优先跟进清单。"
    )
    return coverage, priority, review


def refresh_follow_up_summary(report: Mapping[str, Any]) -> dict[str, Any]:
    """Return a copy with derived summaries and stable original candidate evidence."""
    core = report.get("core_analysis") or {}
    funnel = core.get("funnel") or {}
    tasks = funnel.get("async_export_tasks")
    if isinstance(tasks, list):
        # Frozen reports can contain old temporary download URLs. Preserve task status and IDs.
        funnel = {
            **funnel,
            "async_export_tasks": [
                {key: value for key, value in task.items() if key != "url"}
                if isinstance(task, Mapping) else task
                for task in tasks
            ],
        }
        core = {**core, "funnel": funnel}
    if isinstance(core.get("tam_funnel"), list):
        tier_labels = {
            "TAM 省级行业大盘": "全省同行业企业",
            "SAM 目标区域行业池": "目标地区同行业企业",
            "SAM 规模门槛可触达池": "符合规模条件的企业",
            "TAM 区域大盘": "区域内企业",
            "TAM 行业大盘": "同行业企业",
        }
        stages = []
        for stage in core["tam_funnel"]:
            if isinstance(stage, Mapping):
                stage = dict(stage)
                tag = stage.get("tier_tag")
                if isinstance(tag, str) and tag in tier_labels:
                    stage["tier_tag"] = tier_labels[tag]
                if isinstance(stage.get("label"), str):
                    stage["label"] = stage["label"].removeprefix("零导出即时摸底 ").replace("存续在营企业总盘", "在营企业总数")
            stages.append(stage)
        core = {**core, "tam_funnel": stages}
    scope, _ = analyze_follow_up_scope(core)
    coverage, priority, review = follow_up_copy(scope)
    summary = coverage + priority + review
    points = [
        scope["selection_basis"],
        f"筛后直客候选中，已整理画像与沟通要点 {scope['eligible_reviewed_count']:,} 家，有可追溯公开动态 {scope['eligible_public_evidence_count']:,} 家。",
        EVIDENCE_BOUNDARY,
    ]
    for label, key in (("同业与渠道已分开列示", "isolated_count"), ("老客、重复或风险主体已过滤", "excluded_count")):
        count = _count(funnel.get(key))
        if count is not None:
            points.append(f"{label} {count:,} 家。")

    labels = {
        "目标市场池规模": ("市场筛查池", "按选定区域、行业与筛查条件匹配"),
        "可拓展核心客户": ("筛后直客候选", f"A 级优先跟进 {scope['priority_count']:,} 家 · B 级常规培育 {scope['nurture_count']:,} 家"),
    }
    metrics = []
    for metric in report.get("metrics") or []:
        label, hint = labels.get(metric.get("label"), (metric.get("label"), metric.get("hint")))
        metrics.append({**metric, "label": label, "hint": hint})
    insights = []
    for item in report.get("insights") or []:
        if str(item.get("feature") or "").startswith("分阶段拓客行动建议"):
            continue  # Archived suggestions use a generic evidence label without record-level support.
        interpretation = str(item.get("interpretation") or "").replace(
            "将高转化细分场景持续反哺至下一轮精准拓客画像词库",
            "把已核实的应用场景纳入下一轮候选筛选",
        )
        insights.append({**item, "interpretation": interpretation})

    return {
        **report,
        "abstract": summary,
        "summary": summary,
        "executive_summary": points,
        "metrics": metrics,
        "insights": insights,
        "core_analysis": {**core, "follow_up_scope": scope},
    }
