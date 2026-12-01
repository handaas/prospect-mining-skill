#!/usr/bin/env python3
"""Deterministic verification gate for host-Agent LLM semantic judgments and web search intel.

Ensures:
1. Every AI judgment binds strictly to the candidate bundle SHA-256 and existing candidate IDs.
2. Every cited evidence field exists in the actual collected HandaaS record (anti-hallucination).
3. Forbidden sales-intent prediction phrases are strictly blocked.
4. Optional web-intel entries MUST carry valid http(s) URLs and observation dates and remain
   strictly separated from HandaaS facts.
5. When AI review has not yet been provided, status stays explicitly 'pending' — rule fallback
   is NEVER disguised as AI semantic judgment.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from common import SkillError

COMMERCIAL_ROLES: dict[str, str] = {
    "target_end_user": "目标终端客户",
    "oem_odm_manufacturer": "代工/制造配套",
    "channel_distributor": "渠道/经销/代理",
    "competitor_peer": "疑似同行/竞品",
    "trading_shell_or_irrelevant": "商贸空壳/不相关",
}

MATCH_TIERS: dict[str, str] = {
    "A": "A级-强证据优先核验",
    "B": "B级-画像匹配待核实",
    "C": "C级-疑似同行或渠道隔离",
    "D": "D级-排除",
}

PRIORITY_LEVELS: dict[str, str] = {
    "P0": "P0-立即推进",
    "P1": "P1-重点跟进",
    "P2": "P2-观察储备",
    "P3": "P3-隔离/暂不推进",
}

_TIER_DEFAULT_PRIORITY = {"A": "P0", "B": "P1", "C": "P3", "D": "P3"}

FORBIDDEN_PHRASES = (
    "已确认采购意向",
    "确认有采购需求",
    "必然采购",
    "一定购买",
    "成交概率",
    "预测成交",
    "成单概率",
    "高意向买家",
    "极高购买意向",
    "即将下单",
)

FORBIDDEN_INTERNAL_JARGON = (
    "无规模资本门槛",
    "不设规模门槛",
    "不设规模",
    "不限制人员规模",
    "不限制注册资本",
    "主组当前快照总量",
    "G1_core_scene",
    "G2_bidding_buyer",
    "G3_hiring_expansion",
    "G4_tech_cert_patent",
    "G5_digital_fair",
    "G_neg_peer_diff",
    "anchor_weighted",
    "weighted_overlap",
    "anchor_intersection",
    "filter_tagged",
    "recall_only",
    "prospect-mining-mcp-server",
)

_DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")


def _check_forbidden_phrases(text: str, field_label: str) -> None:
    if not text:
        return
    for phrase in FORBIDDEN_PHRASES:
        if phrase in text:
            raise SkillError(
                f"语义研判文本（{field_label}）触发证据边界门禁：禁止出现“{phrase}”等未经核实的采购意向/成交概率断语。",
                code="evidence_boundary_violation",
            )


def _check_b2b_copy_hygiene(text: str, field_label: str) -> None:
    if not text:
        return
    for jargon in FORBIDDEN_INTERNAL_JARGON:
        if jargon in text:
            raise SkillError(
                f"面向客户的文案字段（{field_label}）触发 B2B 商业表述门禁：禁止直接暴露内部工程编码或查询条件术语“{jargon}”，请改写为专业 B2B 中文商务表述。",
                code="b2b_copy_violation",
            )


def _is_valid_http_url(url: str) -> bool:
    try:
        parts = urlsplit((url or "").strip())
    except Exception:
        return False
    return parts.scheme in ("http", "https") and bool(parts.netloc)


def verify_ai_judgments(
    judgments_payload: dict[str, Any],
    *,
    expected_source_sha256: str,
    candidates_by_id: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Verify host-Agent LLM semantic judgments against collected candidate evidence."""
    if not isinstance(judgments_payload, dict):
        raise SkillError("ai-judgments.json 顶层必须是 JSON 对象。", code="invalid_ai_judgments")

    actual_sha = str(judgments_payload.get("source_sha256") or "").strip()
    if expected_source_sha256 and actual_sha != expected_source_sha256:
        raise SkillError(
            "ai-judgments.json 的 source_sha256 与当前候选快照不匹配，禁止跨批次复用语义结论。",
            code="ai_digest_mismatch",
        )

    items = judgments_payload.get("judgments")
    if not isinstance(items, list):
        raise SkillError("ai-judgments.json 缺少 judgments 数组。", code="invalid_ai_judgments")

    verified: dict[str, dict[str, Any]] = {}
    for idx, item in enumerate(items, 1):
        if not isinstance(item, dict):
            raise SkillError(f"第 {idx} 条语义研判不是对象。", code="invalid_ai_judgments")
        cid = str(item.get("candidate_id") or "").strip()
        if not cid or cid not in candidates_by_id:
            raise SkillError(f"第 {idx} 条语义研判引用了不在当前候选集内的 candidate_id：{cid}。", code="invalid_ai_judgments")

        role = str(item.get("commercial_role") or "").strip()
        if role not in COMMERCIAL_ROLES:
            raise SkillError(f"候选 {cid} 的 commercial_role 无效：{role}。", code="invalid_ai_judgments")

        tier = str(item.get("tier") or "").strip().upper()
        if tier not in MATCH_TIERS:
            raise SkillError(f"候选 {cid} 的 tier 必须为 A/B/C/D，当前为：{tier}。", code="invalid_ai_judgments")

        summary = str(item.get("ai_business_summary") or "").strip()
        reason = str(item.get("match_reason") or "").strip()
        if not summary or not reason:
            raise SkillError(f"候选 {cid} 缺少 ai_business_summary 或 match_reason。", code="invalid_ai_judgments")

        priority_code = str(item.get("priority") or _TIER_DEFAULT_PRIORITY[tier]).strip().upper()
        if priority_code not in PRIORITY_LEVELS:
            raise SkillError(f"候选 {cid} 的 priority 必须为 P0/P1/P2/P3，当前为：{priority_code}。", code="invalid_ai_judgments")

        scenario_fit = str(item.get("scenario_pain_fit") or "").strip()
        target_dept = str(item.get("target_department") or "").strip()
        active_signals = str(item.get("active_signals_summary") or "").strip()
        watchouts = str(item.get("watchouts") or "").strip()

        _check_forbidden_phrases(summary, f"{cid}.ai_business_summary")
        _check_forbidden_phrases(reason, f"{cid}.match_reason")
        _check_forbidden_phrases(scenario_fit, f"{cid}.scenario_pain_fit")
        _check_forbidden_phrases(active_signals, f"{cid}.active_signals_summary")
        _check_forbidden_phrases(watchouts, f"{cid}.watchouts")
        _check_b2b_copy_hygiene(summary, f"{cid}.ai_business_summary")
        _check_b2b_copy_hygiene(reason, f"{cid}.match_reason")
        _check_b2b_copy_hygiene(scenario_fit, f"{cid}.scenario_pain_fit")
        _check_b2b_copy_hygiene(active_signals, f"{cid}.active_signals_summary")
        _check_b2b_copy_hygiene(watchouts, f"{cid}.watchouts")

        questions = item.get("first_call_questions") or []
        if not isinstance(questions, list):
            raise SkillError(f"候选 {cid} 的 first_call_questions 必须是字符串数组。", code="invalid_ai_judgments")
        clean_questions = [str(q).strip() for q in questions if str(q).strip()][:3]
        for q in clean_questions:
            _check_forbidden_phrases(q, f"{cid}.first_call_questions")
            _check_b2b_copy_hygiene(q, f"{cid}.first_call_questions")

        cited = item.get("evidence_fields") or []
        if not isinstance(cited, list) or not cited:
            raise SkillError(f"候选 {cid} 必须至少引用一个实证字段（evidence_fields）。", code="invalid_ai_judgments")

        cand = candidates_by_id[cid]
        available_evidence = cand.get("available_evidence_fields") or set()
        for field_name in cited:
            fname = str(field_name).strip()
            if available_evidence and fname not in available_evidence:
                raise SkillError(
                    f"候选 {cid} 的语义研判引用了当前未采集或为空的字段 {fname}。",
                    code="ungrounded_evidence",
                )

        verified[cid] = {
            "candidate_id": cid,
            "commercial_role": role,
            "commercial_role_cn": COMMERCIAL_ROLES[role],
            "tier": tier,
            "tier_cn": MATCH_TIERS[tier],
            "priority": priority_code,
            "priority_cn": PRIORITY_LEVELS[priority_code],
            "ai_business_summary": summary,
            "match_reason": reason,
            "scenario_pain_fit": scenario_fit or "-",
            "target_department": target_dept or "-",
            "active_signals_summary": active_signals or "-",
            "watchouts": watchouts or "-",
            "first_call_questions": clean_questions,
            "evidence_fields": [str(f).strip() for f in cited],
            "reviewed_by": "host_llm",
        }

    return verified


def verify_web_intel(
    web_payload: dict[str, Any],
    *,
    candidates_by_id: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Verify optional Top-N web-search enrichment (requires valid URLs, dates, and clear source separation)."""
    if not isinstance(web_payload, dict):
        raise SkillError("web-intel.json 顶层必须是 JSON 对象。", code="invalid_web_intel")
    items = web_payload.get("items")
    if not isinstance(items, list):
        raise SkillError("web-intel.json 缺少 items 数组。", code="invalid_web_intel")

    verified: dict[str, dict[str, Any]] = {}
    for idx, item in enumerate(items, 1):
        if not isinstance(item, dict):
            raise SkillError(f"第 {idx} 条联网补充信息不是对象。", code="invalid_web_intel")
        cid = str(item.get("candidate_id") or "").strip()
        if not cid or cid not in candidates_by_id:
            raise SkillError(f"联网补充信息引用了未知候选 {cid}。", code="invalid_web_intel")
        summary = str(item.get("summary") or "").strip()
        if not summary:
            raise SkillError(f"候选 {cid} 的联网补充摘要不能为空。", code="invalid_web_intel")
        _check_forbidden_phrases(summary, f"web_intel.{cid}.summary")
        _check_b2b_copy_hygiene(summary, f"web_intel.{cid}.summary")

        obs_date = str(item.get("observed_date") or "").strip()
        if not _DATE_RE.fullmatch(obs_date):
            raise SkillError(f"候选 {cid} 的联网补充缺少 YYYY-MM-DD 格式的 observed_date。", code="invalid_web_intel")

        urls = item.get("source_urls") or []
        if not isinstance(urls, list) or not urls or not all(_is_valid_http_url(str(u)) for u in urls):
            raise SkillError(f"候选 {cid} 的联网补充必须提供至少一个合法的 http(s) 来源 URL。", code="invalid_web_intel")

        verified[cid] = {
            "candidate_id": cid,
            "source_type": "web_search",
            "observed_date": obs_date,
            "summary": summary,
            "source_urls": [str(u).strip() for u in urls[:5]],
        }
    return verified


def verify_executive_brief(brief_payload: dict[str, Any]) -> dict[str, Any]:
    """Verify optional host-LLM executive summary & next-round expansion suggestions."""
    if not isinstance(brief_payload, dict):
        raise SkillError("executive-brief.json 顶层必须是 JSON 对象。", code="invalid_executive_brief")
    headline = str(brief_payload.get("headline") or "").strip()
    summary = str(brief_payload.get("summary") or "").strip()
    next_steps = [str(x).strip() for x in (brief_payload.get("next_round_suggestions") or []) if str(x).strip()]
    _check_forbidden_phrases(headline, "executive_brief.headline")
    _check_forbidden_phrases(summary, "executive_brief.summary")
    _check_b2b_copy_hygiene(headline, "executive_brief.headline")
    _check_b2b_copy_hygiene(summary, "executive_brief.summary")
    for step in next_steps:
        _check_forbidden_phrases(step, "executive_brief.next_round_suggestions")
        _check_b2b_copy_hygiene(step, "executive_brief.next_round_suggestions")
    return {
        "headline": headline,
        "summary": summary,
        "next_round_suggestions": next_steps[:6],
    }


def load_json_file(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise SkillError(f"找不到指定文件：{path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        raise SkillError(f"无法解析 JSON 文件：{path}") from None
    if not isinstance(data, dict):
        raise SkillError(f"JSON 文件顶层必须是对象：{path}")
    return data


def export_ai_review_pack(
    candidates: list[dict[str, Any]],
    *,
    source_sha256: str,
    targeting_brief: dict[str, Any],
) -> dict[str, Any]:
    """Generate a compact, evidence-grounded review pack for the host LLM to judge every candidate."""
    pack_rows = []
    for c in candidates:
        if c.get("bucket") == "excluded":
            continue
        pack_rows.append({
            "candidate_id": c["candidate_id"],
            "name": c.get("name", ""),
            "province": c.get("province", ""),
            "city": c.get("city", ""),
            "industry": c.get("industry", ""),
            "scale": c.get("scale", ""),
            "reg_capital_display": c.get("reg_capital_display", "-"),
            "found_time": c.get("found_time", "-"),
            "qualifications": c.get("qualifications", []),
            "business_tags": c.get("business_tags", [])[:15],
            "business_scope_snippet": (c.get("business_scope") or "")[:240],
            "recall_channels": c.get("recall_channels", []),
            "evidence_snippets": c.get("evidence_snippets", [])[:6],
            "available_evidence_fields": sorted(c.get("available_evidence_fields") or []),
        })
    return {
        "source_sha256": source_sha256,
        "user_business": targeting_brief.get("user_business", ""),
        "discovery_context": targeting_brief.get("discovery_context") or {},
        "target_roles": targeting_brief.get("target_roles", []),
        "instructions": (
            "请结合 user_business、discovery_context 与每家企业的客观证据，输出 ai-judgments.json："
            "必须原样携带 source_sha256；每条包含 candidate_id、commercial_role("
            "target_end_user/oem_odm_manufacturer/channel_distributor/competitor_peer/"
            "trading_shell_or_irrelevant)、tier(A/B/C/D)、priority(P0/P1/P2/P3)、"
            "ai_business_summary(一句话主营画像)、match_reason(核心推荐匹配原因)、"
            "scenario_pain_fit(业务场景与痛点契合点)、target_department(建议切入部门/关键角色)、"
            "active_signals_summary(近期扩产/招标/招聘/资质等活跃信号摘要)、watchouts(核实注意点/潜在障碍)、"
            "first_call_questions(1-3条具体首通破冰核实问题)、"
            "evidence_fields(仅引用 available_evidence_fields 中存在的字段)。"
            "必须使用专业 B2B 中文商务表达，严禁编造购买意向概率或虚构未提供的事实，"
            "严禁在面向客户的文案中输出 G1_core_scene..G_neg_peer_diff、anchor_weighted、"
            "recall_only、无规模资本门槛、不限制人员规模 等内部工程标识与查询条件措辞。"
            "阶段 5 重跑时请直接执行 stage5_replay.command（保留相同筛选/补全参数与锁定后的 --max-calls），"
            "确保 100% 命中本地 SQLite 缓存且 source_sha256 严格一致。"
        ),
        "candidates": pack_rows,
    }
