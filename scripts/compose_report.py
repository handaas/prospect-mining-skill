#!/usr/bin/env python3
"""Unified CLI for prospect-mining-skill: compiles 236-field filters, previews/collects via MCP,
verifies AI semantic judgments & web intel, and outputs V3 deliverables (report.html + Word .docx + report.json)."""

from __future__ import annotations

import argparse
import asyncio
import json
import shlex
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from ai_judgments import load_json_file  # noqa: E402
from common import (  # noqa: E402
    COMPOSITE_MODE_LABELS,
    EXPORT_MODE_LABELS,
    OUTPUT_ROOT,
    ROOT,
    ROUTES,
    STRATEGY_TIER_LABELS,
    SkillError,
    sanitize_slug,
)
from follow_up_scope import refresh_follow_up_summary  # noqa: E402
from mcp_client import connect  # noqa: E402
from pipeline import run_dry_run_pipeline, run_live_pipeline, run_live_preview  # noqa: E402
from profile_bridge import apply_cohort_exclusions, build_targeting_brief  # noqa: E402
from prospect_task.ledger import QueryLedger  # noqa: E402
from render_report import render_html, render_markdown  # noqa: E402
from workbook import write_prospect_workbook  # noqa: E402


def _display_path(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(ROOT))
    except ValueError:
        return str(path.resolve())


def _build_stage5_replay(
    args: argparse.Namespace,
    *,
    run_slug: str,
    run_dir: Path,
    brief_path: Path,
    ledger_stats: dict[str, Any],
) -> dict[str, Any]:
    """Build exact Stage 5 zero-new-call replay command preserving all collection & budget flags."""
    is_live = bool(args.live and not args.dry_run)
    tot_dispatched = int(ledger_stats.get("total_dispatched") or 0)
    max_calls_pin = max(1, tot_dispatched) if (is_live and tot_dispatched > 0) else int(args.max_calls)

    cmd_parts = [
        "python",
        "scripts/compose_report.py",
        "--run",
        shlex.quote(run_slug),
        "--targeting-brief",
        shlex.quote(_display_path(brief_path)),
        "--tier",
        shlex.quote(args.tier),
        "--composite-mode",
        shlex.quote(args.composite_mode),
    ]
    if args.min_group_hits != 2:
        cmd_parts.extend(["--min-group-hits", str(int(args.min_group_hits))])
    if args.single_filter:
        cmd_parts.append("--single-filter")
    if args.export_all:
        cmd_parts.append("--export-all")
    else:
        cmd_parts.extend(["--max-leads", str(int(args.max_leads))])
    if args.enrich_top is not None:
        cmd_parts.extend(["--enrich-top", str(int(args.enrich_top))])
    if args.async_export:
        cmd_parts.append("--async-export")
    cmd_parts.extend(["--tag-by-filter", shlex.quote(args.tag_by_filter)])
    if args.tag_profile:
        cmd_parts.extend(["--tag-profile", shlex.quote(args.tag_profile)])
    cmd_parts.extend(["--enrich-depth", shlex.quote(args.enrich_depth)])
    if args.no_aux_channels:
        cmd_parts.append("--no-aux-channels")
    if getattr(args, "no_tam_sizing", False):
        cmd_parts.append("--no-tam-sizing")
    cmd_parts.extend(["--max-calls", str(max_calls_pin)])

    ai_path = Path(args.ai_judgments) if args.ai_judgments else (run_dir / "ai-judgments.json")
    web_path = Path(args.web_intel) if args.web_intel else (run_dir / "web-intel.json")
    exec_path = Path(args.executive_brief) if args.executive_brief else (run_dir / "executive-brief.json")
    cmd_parts.extend([
        "--ai-judgments",
        shlex.quote(_display_path(ai_path)),
        "--web-intel",
        shlex.quote(_display_path(web_path)),
        "--executive-brief",
        shlex.quote(_display_path(exec_path)),
        "--live" if is_live else "--dry-run",
    ])
    return {
        "run_slug": run_slug,
        "mode": "live" if is_live else "dry_run",
        "tier": args.tier,
        "composite_mode": args.composite_mode,
        "min_group_hits": int(args.min_group_hits),
        "single_filter": bool(args.single_filter),
        "export_all": bool(args.export_all),
        "max_leads": None if args.export_all else int(args.max_leads),
        "enrich_top": args.enrich_top,
        "async_export": bool(args.async_export),
        "tag_by_filter": args.tag_by_filter,
        "tag_profile": args.tag_profile,
        "enrich_depth": args.enrich_depth,
        "no_aux_channels": bool(args.no_aux_channels),
        "max_calls_pin": max_calls_pin,
        "note": "阶段 5 回传语义文件时必须沿用完全一致的筛选/补全参数及锁定后的 --max-calls，确保 100% 命中本地 SQLite 缓存且 source_sha256 不漂移。",
        "command": " ".join(cmd_parts),
    }


def build_uniform_report(analysis: dict[str, Any]) -> dict[str, Any]:
    """Assemble the repo-standard report JSON skeleton with quality_report."""
    brief = analysis["targeting_brief"]
    funnel = analysis["funnel"]
    semantic = analysis["semantic_review"]
    strategy_tier = analysis["selected_tier"]
    active_strategy = analysis["strategy_bundle"]["tiers"][strategy_tier]
    business_desc = brief.get("user_business") or "目标客户挖掘任务"

    pool_disp = f"{funnel['pool_total']:,}" if isinstance(funnel.get("pool_total"), int) else "-"
    rem_disp = f"{funnel['unfetched_remainder']:,}" if isinstance(funnel.get("unfetched_remainder"), int) else "-"
    uniq = funnel["unique_fetched"]
    tier_cn = STRATEGY_TIER_LABELS.get(strategy_tier, "均衡覆盖")
    comp_mode = analysis.get("composite_mode", "weighted_overlap")
    comp_cn = COMPOSITE_MODE_LABELS.get(comp_mode, "多维信号加权精选")
    exp_mode = funnel.get("export_mode", "sampled")
    exp_cn = EXPORT_MODE_LABELS.get(exp_mode, "重点分层抽样")
    tam_funnel = analysis.get("tam_funnel") or []
    sourcing_stats = analysis.get("sourcing_channel_stats") or []
    risk_summary = analysis.get("risk_stratification_summary") or {}

    metrics = [
        {"label": "目标市场池规模", "value": pool_disp, "hint": "目标区域与行业生态全量匹配"},
        {"label": "可拓展核心客户", "value": f"{funnel['core_prospect_count']:,}", "hint": f"A 级优先攻坚 {funnel['tier_a_count']} 家 · B 级潜力培育 {funnel['tier_b_count']} 家"},
        {"label": "多维信号强匹配", "value": f"{funnel.get('multi_group_hit_count', 0):,}", "hint": "同时命中 ≥2 项业务/活跃信号，场景契合度更高"},
        {"label": "同业与渠道隔离", "value": str(funnel["isolated_count"]), "hint": "已与终端直客表自动分离，防止误触竞品"},
        {"label": "风险与老客过滤", "value": str(funnel["excluded_count"]), "hint": "老客去重 · 经营异常剔除 · 主体合并"},
    ]

    insights = []
    regions = analysis["distributions"]["regions"]
    if regions:
        top_reg = "、".join(f"{r['name']}({r['count']}家)" for r in regions[:3])
        insights.append({
            "feature": "核心潜客区域集聚特征",
            "evidence": f"本批核心潜客主要分布在 {top_reg}",
            "interpretation": "建议优先按区域集中安排属地化陌拜、展会定向触达或电话核验，提升单日跟进效率。",
        })
    industries = analysis["distributions"]["industries"]
    if industries:
        top_ind = "、".join(f"{r['name']}({r['count']}家)" for r in industries[:3])
        insights.append({
            "feature": "主力行业与细分场景验证",
            "evidence": f"命中居前的国标行业为 {top_ind}",
            "interpretation": "可结合 A 级企业的首通核实反馈，把已核实的应用场景纳入下一轮候选筛选。",
        })
    if tam_funnel or sourcing_stats:
        ev_chunks = []
        if tam_funnel:
            ev_chunks.append(" → ".join(f"{st['label']}({int(st['total']):,}家)" for st in tam_funnel if isinstance(st.get("total"), int)))
        if sourcing_stats:
            ev_chunks.append("；".join(f"{st['label']}全库{int(st['pool_total']):,}家" for st in sourcing_stats))
        insights.append({
            "feature": "大盘容量摸底与多通道获客渗透空间",
            "evidence": "；".join(ev_chunks),
            "interpretation": "先以零导出即时容量摸底校准区域与行业大盘，再联动工厂/渠道/展商多通道精准补召回，既能把握宏观市场天花板，也能快速锁定高活跃度目标企业。",
        })
    if int(risk_summary.get("checked_count") or 0) > 0:
        insights.append({
            "feature": "当前存续 vs 历史已结风险双轨风控净筛",
            "evidence": (
                f"已核验 {int(risk_summary['checked_count'])} 家重点候选，拦截当前红线风险 {int(risk_summary.get('redline_excluded_count') or 0)} 家，"
                f"保留历史已结/已移出风险企业 {int(risk_summary.get('historical_only_preserved_count') or 0)} 家，"
                f"当前/近12月一般涉诉关注 {int(risk_summary.get('current_watch_count') or 0)} 家"
            ),
            "interpretation": "严格隔离当前失信、限高、仍在列经营异常与近12月新增被执行等坏账红线，同时避免因早年已移出经营异常或历史已结案件误杀已恢复稳健经营的高价值客户。",
        })
    if funnel.get("unfetched_remainder") and funnel["unfetched_remainder"] > 0:
        insights.append({
            "feature": "下轮扩量空间与分层策略",
            "evidence": f"当前筛选条件下目标市场池内尚余约 {rem_disp} 家待拓展企业",
            "interpretation": "完成本批 A 级客户首轮触达验证后，可按重点区域或分批导出继续扩量跟进。",
        })
    products_info = [
        {"name": ROUTES[pid]["name"], "product_id": pid}
        if pid in ROUTES
        else {"name": "离线演示样本", "product_id": pid}
        for pid in (analysis.get("products_called") or [])
    ]

    # Section coverage quality_report (6 core sections)
    section_flags = {
        "executive_summary": True,
        "funnel": bool(funnel.get("unique_fetched")),
        "distributions": bool(regions or industries),
        "core_prospects": bool(analysis["core_prospects"]),
        "isolated_or_excluded": bool(analysis["isolated_peers_channels"] or analysis["excluded_records"]),
        "strategy_and_caliber": bool(active_strategy.get("advanced_filter")),
    }
    total_sec = len(section_flags)
    pop_sec = sum(1 for ok in section_flags.values() if ok)
    empty_sec = total_sec - pop_sec
    coverage_pct = round((pop_sec / total_sec) * 100) if total_sec else 0

    representative = [
        {
            "候选编号": c["candidate_id"],
            "匹配分档": c["tier_cn"],
            "企业名称": c["name"],
            "省份/城市": f"{c['province']}/{c['city']}",
            "国标行业": c["industry"],
            "注册资本": c["reg_capital_display"],
            "商业角色": c["commercial_role_cn"],
            "匹配依据": c["match_reason"],
        }
        for c in analysis["core_prospects"][:20]
    ]

    title_prefix = f"B2B 目标客户拓展分析报告：{business_desc[:28]}"

    ft_cnt = int(funnel.get("filter_tagged_count") or 0)
    ft_scope = f"、高筛集合打标 {ft_cnt:,} 家" if ft_cnt > 0 else ""

    return refresh_follow_up_summary({
        "report_type": "prospect_mining_analysis",
        "title": title_prefix,
        "subject": {
            "enterprise": business_desc,
            "matchKeyword": business_desc,
            "keywordType": "business_brief",
            "match_raw": business_desc,
        },
        "metrics": metrics,
        "caliber": {
            "match_target": business_desc,
            "match_type": f"多维企业画像筛选（{tier_cn} / {exp_cn} / {comp_cn}）+ 跨维商业信号交叉验证",
            "data_scope": (
                f"目标市场池总量 {pool_disp} 家，本批纳入唯一主体 {uniq:,} 家"
                f"（其中深度画像与风控核验 {funnel.get('enriched_count', 0):,} 家{ft_scope}，基础名录覆盖 {funnel.get('recall_only_count', 0):,} 家），"
                f"待扩采余量 {rem_disp} 家。"
            ),
            "products": [f"{p['name']} ({p['product_id']})" for p in products_info],
            "limit": (
                "企业工商信息与历史公开记录仅反映客观经营特征，不代表已确认采购意向或成交概率预测；公开新闻动态与工商结构化数据严格分列并附来源链接与观测日期。"
                + (
                    f" 本批存在 {int(analysis['billing_unknown_isolated'])} 笔计费状态未知的上游查询（已在账本中隔离锁定、未自动重发），其余已完成企业证据已完整交付。"
                    if int(analysis.get("billing_unknown_isolated") or 0) > 0
                    else ""
                )
            ),
        },
        "core_analysis": {
            "synthetic_demo": analysis["synthetic_demo"],
            "selected_tier": strategy_tier,
            "composite_mode": analysis.get("composite_mode", "weighted_overlap"),
            "export_mode": funnel.get("export_mode", "sampled"),
            "source_sha256": analysis["source_sha256"],
            "semantic_review": semantic,
            "targeting_brief": {
                "user_business": brief.get("user_business"),
                "regions": brief.get("regions") or [],
                "industries": brief.get("industries") or [],
                "discovery_context": brief.get("discovery_context") or {},
            },
            "funnel": funnel,
            "distributions": analysis["distributions"],
            "active_strategy": active_strategy,
            "multi_filter_stats": analysis.get("multi_filter_stats") or [],
            "tam_funnel": tam_funnel,
            "sourcing_channel_stats": sourcing_stats,
            "risk_stratification_summary": risk_summary,
            "tag_filter_stats": analysis.get("tag_filter_stats") or [],
            "all_strategy_tiers": {
                k: {"human_summary": v["human_summary"], "fields_used": v["validation"]["fields_used"]}
                for k, v in analysis["strategy_bundle"]["tiers"].items()
            },
            "simple_filter_fallback": analysis["strategy_bundle"]["simple_filter_fallback"],
            "core_prospects": analysis["core_prospects"],
            "isolated_peers_channels": analysis["isolated_peers_channels"],
            "excluded_records": analysis["excluded_records"],
            "evidence_details_count": len(analysis["evidence_details"]),
            "ledger_stats": analysis["ledger_stats"],
            **({"billing_unknown_events": analysis["billing_unknown_events"]} if analysis.get("billing_unknown_events") else {}),
        },
        "representative_records": representative,
        "insights": insights,
        "data_source": {
            "mcp_server": "prospect-mining-mcp-server",
            "products": products_info,
            "generated_at": analysis["generated_at"],
            "quality_report": {
                "total_sections": total_sec,
                "populated_sections": pop_sec,
                "empty_sections": empty_sec,
                "coverage_pct": coverage_pct,
            },
        },
    })


def _build_brief_from_args(args: argparse.Namespace) -> dict[str, Any]:
    if args.targeting_brief:
        brief = load_json_file(Path(args.targeting_brief))
        if args.exclude_file:
            from profile_bridge import load_exclusion_file

            extra_excl = []
            for p in args.exclude_file:
                extra_excl.extend(load_exclusion_file(Path(p)))
            brief.setdefault("exclusions", []).extend(extra_excl)
        if args.profile_report:
            apply_cohort_exclusions(brief, Path(args.profile_report))
        inc = brief.setdefault("include_signals", {})
        from profile_bridge import _split_csv_terms

        if getattr(args, "factory_kw", None):
            inc["factory_keywords"] = _split_csv_terms(args.factory_kw)
        if getattr(args, "channel_kw", None):
            inc["channel_keywords"] = _split_csv_terms(args.channel_kw)
            roles = list(brief.get("target_roles") or ["target_end_user"])
            if "channel_distributor" not in roles:
                roles.append("channel_distributor")
            brief["target_roles"] = roles
        if getattr(args, "exhibitor_kw", None):
            inc["exhibitor_keywords"] = _split_csv_terms(args.exhibitor_kw)
        if getattr(args, "fair_region", None):
            inc["fair_region"] = str(args.fair_region).strip()
        if getattr(args, "channel_trade_type", None):
            inc["channel_trade_type"] = str(args.channel_trade_type).strip()
        return brief

    business = args.business or args.enterprise or ""
    if not business and not args.profile_report and not args.include_kw:
        business = "工业自动化与智能制造设备"

    return build_targeting_brief(
        business=business,
        profile_report=Path(args.profile_report) if args.profile_report else None,
        exclude_files=[Path(p) for p in (args.exclude_file or [])],
        regions=args.region,
        exclude_regions=args.exclude_region,
        industries=args.industry,
        exclude_industries=args.exclude_industry,
        include_keywords=args.include_kw,
        exclude_keywords=args.exclude_kw,
        peer_exclude_keywords=args.peer_exclude_kw,
        recruiting_keywords=args.recruiting_kw,
        bidding_keywords=args.bidding_kw,
        cert_keywords=args.cert_kw,
        cert_types=args.cert_type,
        patent_keywords=args.patent_kw,
        license_keywords=args.license_kw,
        std_keywords=args.std_kw,
        fair_keywords=args.fair_kw,
        factory_keywords=getattr(args, "factory_kw", None),
        channel_keywords=getattr(args, "channel_kw", None),
        exhibitor_keywords=getattr(args, "exhibitor_kw", None),
        fair_region=getattr(args, "fair_region", None),
        channel_trade_type=getattr(args, "channel_trade_type", None),
        min_reg_capital_wan=args.min_capital,
        min_paid_capital_wan=args.min_paid_capital,
        min_scale_staff=args.min_staff,
        max_scale_staff=args.max_staff,
        min_insured_staff=args.min_insured,
        min_turnover_wan=args.min_turnover,
        found_after=args.found_after,
        found_before=args.found_before,
        require_high_tech=args.high_tech,
        require_specialized_new=args.specialized_new,
        require_bidding=args.require_bidding,
        require_contactable=not args.no_contactable_filter,
        only_manufacturers=args.manufacturers_only,
        only_to_b=args.to_b_only,
        require_customs_export=args.customs_export,
        require_icp=args.require_icp,
        financing_series=args.financing_series,
        tag_profile=args.tag_profile or "standard",
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="潜在客户挖掘全流程编排与 V3 交付工具（HTML 看板 + Word 专报 + 结构化 JSON）")
    parser.add_argument("--run", default="", help="批次目录名（写入 output/<run>/）")
    parser.add_argument("--business", default="", help="自身业务/产品及目标客户画像描述")
    parser.add_argument("--enterprise", default="", help="兼容参数别名（等同于 --business）")
    parser.add_argument("--profile-report", default=None, help="导入存量客户画像 report.json 路径")
    parser.add_argument("--exclude-file", action="append", default=None, help="已合作老客/黑名单文件路径（可重复）")
    parser.add_argument("--targeting-brief", default=None, help="已由大模型生成的 targeting-brief.json 路径")
    parser.add_argument("--region", action="append", default=None, help="目标区域，如 '广东省,深圳市'（可重复）")
    parser.add_argument("--exclude-region", action="append", default=None, help="排除区域，如 '广东省,广州市'（可重复）")
    parser.add_argument("--industry", action="append", default=None, help="目标国标行业，如 '制造业/专用设备制造业'（可重复）")
    parser.add_argument("--exclude-industry", action="append", default=None, help="排除国标行业（可重复）")
    parser.add_argument("--include-kw", action="append", default=None, help="核心业务/产品关键词（可重复或逗号分隔）")
    parser.add_argument("--exclude-kw", action="append", default=None, help="排除噪声关键词（写入 nin）")
    parser.add_argument("--peer-exclude-kw", action="append", default=None, help="疑似同行/竞品特征词（生成差集排噪组）")
    parser.add_argument("--recruiting-kw", action="append", default=None, help="招聘岗位信号词（自动生成扩产招聘高筛组）")
    parser.add_argument("--bidding-kw", action="append", default=None, help="招投标标的信号词（自动生成招标甲方高筛组）")
    parser.add_argument("--cert-kw", action="append", default=None, help="资质证书关键词（用于辅助反查）")
    parser.add_argument("--cert-type", action="append", default=None, help="高筛 certTypeList 证书类型，如 '高新技术企业','ISO9001','医疗器械生产许可'")
    parser.add_argument("--patent-kw", action="append", default=None, help="专利技术信号词（自动生成专利技术高筛组）")
    parser.add_argument("--license-kw", action="append", default=None, help="行政许可内容信号词")
    parser.add_argument("--std-kw", action="append", default=None, help="国家/行业标准标题信号词")
    parser.add_argument("--fair-kw", action="append", default=None, help="行业展会名称信号词")
    parser.add_argument("--factory-kw", action="append", default=None, help="实体生产工厂定向检索关键词（自动叠加 2D 目标省市）")
    parser.add_argument("--channel-kw", action="append", default=None, help="渠道/经销/代理定向检索关键词（自动叠加 2D 目标省市）")
    parser.add_argument("--channel-trade-type", choices=["全部", "内贸", "外贸"], default=None, help="渠道定向检索贸易类型（全部/内贸/外贸）")
    parser.add_argument("--exhibitor-kw", action="append", default=None, help="行业活跃展商定向检索关键词（按展会行业专题与参展活跃度检索）")
    parser.add_argument("--fair-region", default=None, help="展商定向检索目标省份（如 '广东'、'上海'；未传时自动取首个 --region 省份简称）")
    parser.add_argument("--no-tam-sizing", action="store_true", help="跳过区域-行业大盘零导出即时 TAM/SAM 容量摸底（默认自动开启）")
    parser.add_argument("--min-capital", type=float, default=None, help="最低注册资本（万元）")
    parser.add_argument("--min-paid-capital", type=float, default=None, help="最低实缴资本（万元）")
    parser.add_argument("--min-staff", type=int, default=None, help="最低算法估算人员规模（人）")
    parser.add_argument("--max-staff", type=int, default=None, help="最高算法估算人员规模（人）")
    parser.add_argument("--min-insured", type=int, default=None, help="最低年报参保人数（人）")
    parser.add_argument("--min-turnover", type=int, default=None, help="最低算法估算年营业额（万元）")
    parser.add_argument("--found-after", default=None, help="成立日期起 YYYY-MM-DD")
    parser.add_argument("--found-before", default=None, help="成立日期止 YYYY-MM-DD")
    parser.add_argument("--high-tech", action="store_true", help="要求高新技术企业（自动映射至 certTypeList 实测可用字段）")
    parser.add_argument("--specialized-new", action="store_true", help="偏好专精特新/科技型中小企业（高筛映射+标签核验）")
    parser.add_argument("--require-bidding", action="store_true", help="要求存在历史招投标记录")
    parser.add_argument("--manufacturers-only", action="store_true", help="仅限生产型企业（enterpriseClassification=生产型）")
    parser.add_argument("--to-b-only", action="store_true", help="仅限 toB 企业（businessType=toB）")
    parser.add_argument("--customs-export", action="store_true", help="要求海关进出口收发货人资质")
    parser.add_argument("--require-icp", action="store_true", help="要求具备 ICP 备案官网")
    parser.add_argument("--financing-series", action="append", default=None, help="融资轮次枚举，如 'A轮,B轮,IPO'")
    parser.add_argument("--no-contactable-filter", action="store_true", help="不在高筛中强制要求存在公开手机号")
    parser.add_argument("--tier", choices=["precision", "balanced", "broad"], default="balanced", help="主高筛策略档位")
    parser.add_argument("--composite-mode", choices=["weighted_overlap", "anchor_weighted", "anchor_intersection", "intersection", "union"], default="weighted_overlap", help="多高筛组合模式：weighted_overlap(交叉加权)/anchor_weighted(保留G1全量+信号加权)/anchor_intersection(锚点G1+信号交集)/intersection(任意≥N组交集)/union(并集拓量)")
    parser.add_argument("--min-group-hits", type=int, default=2, help="intersection 严选交集模式最少命中的独立高筛组数")
    parser.add_argument("--single-filter", action="store_true", help="退回单高筛条件组模式（默认自动启用多高筛组合）")
    parser.add_argument("--max-leads", type=int, default=100, help="非全量导出模式下本批最大召回并核验企业数")
    parser.add_argument("--export-all", action="store_true", help="全量导出命中池至区域分布地图与结构化清单（自动多页翻页/异步任务拉取，解除 --max-leads 截断）")
    parser.add_argument("--enrich-top", type=int, default=None, help="全量导出时仅对多高筛排序前 K 家单企深度补全（默认 50；0=不调单企补全；-1=全量补全）")
    parser.add_argument(
        "--async-export",
        action="store_true",
        help="可选高级覆盖参数：默认由 Skill 根据高筛圈定规模自动分流（≤500 同步翻页 / 501–1,000 分片 / >1,000 自动走 690460c0→6909ea11 异步导出）；仅在 501–1,000 区间需强制改为异步导出时传入",
    )
    parser.add_argument(
        "--tag-by-filter",
        choices=["auto", "always", "off"],
        default="auto",
        help="通过高筛条件组组合为全池企业构建资质/经营属性/规模/注资分档标签（替代昂贵单企明细调用）；auto 在大池或分层导出时自动开启",
    )
    parser.add_argument(
        "--tag-profile",
        choices=["standard", "compact", "custom_only"],
        default=None,
        help="高筛集合打标档位：standard(全套内置+自定义，默认) / compact(核心精简组) / custom_only(仅自定义标签与零调用继承)",
    )
    parser.add_argument("--enrich-depth", choices=["none", "base_only", "light", "standard", "deep"], default="standard", help="单企补全深度")
    parser.add_argument("--no-aux-channels", action="store_true", help="仅用高筛组合，跳过产业链/反查辅助通道")
    parser.add_argument("--max-calls", type=int, default=400, help="本批 SQLite 账本最大上游调用次数硬上限")
    parser.add_argument("--config", default=None, help="可选 MCP 配置文件路径")
    parser.add_argument("--dry-run", action="store_true", help="离线演练模式（默认，不访问上游）")
    parser.add_argument("--preview", action="store_true", help="与 --live 联用：预览全部多高筛条件组的命中总量、首页样本与跨组重叠")
    parser.add_argument("--live", action="store_true", help="显式授权发起真实旷湖 MCP 查询")
    parser.add_argument("--ai-judgments", default=None, help="宿主大模型输出的 ai-judgments.json 路径")
    parser.add_argument("--web-intel", default=None, help="宿主大模型联网检索输出的 web-intel.json 路径")
    parser.add_argument("--executive-brief", default=None, help="宿主大模型总括 executive-brief.json 路径")
    parser.add_argument("--output", type=Path, default=None, help="结构化报告 JSON 输出路径（默认 report.json）")
    parser.add_argument("--report-output", type=Path, default=None, help="HTML 报告输出路径（默认 report.html）")
    parser.add_argument("--docx-output", type=Path, default=None, help="Word (.docx) 专报输出路径（默认同目录自动中文命名）")
    parser.add_argument("--no-docx", action="store_true", help="跳过 Word (.docx) 专报生成")
    parser.add_argument("--pdf", action="store_true", help="可选：显式同步导出 A4 PDF（V3 默认不再生成）")
    parser.add_argument("--pdf-output", type=Path, default=None, help="可选：显式指定 A4 PDF 输出路径")
    parser.add_argument("--xlsx-output", type=Path, default=None, help="可选：显式指定 6-Sheet Excel 工作簿输出路径（V3 默认不再生成）")
    parser.add_argument("--markdown-only", action="store_true", help="兼容模式：仅产出 JSON 与 Markdown，跳过 HTML 与 Word 渲染")
    args = parser.parse_args()

    brief = _build_brief_from_args(args)
    if args.tag_profile:
        brief["tag_profile"] = args.tag_profile
    elif not brief.get("tag_profile"):
        brief["tag_profile"] = "standard"
    run_slug = sanitize_slug(args.run or brief.get("user_business") or "prospect_batch")
    run_dir = (OUTPUT_ROOT / run_slug).resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    state_dir = run_dir / ".state"
    state_dir.mkdir(parents=True, exist_ok=True)

    brief_path = run_dir / "targeting_brief.json"
    brief_path.write_text(json.dumps(brief, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # Preview-only mode
    if args.preview:
        if not args.live:
            from filter_compiler import compile_strategies

            compiled = compile_strategies(
                brief,
                selected_tier=args.tier,
                composite_mode=args.composite_mode,
                min_group_hits=args.min_group_hits,
            )
            print(json.dumps({
                "ok": True,
                "mode": "dry_run_multi_filter_strategy_preview",
                "run_dir": str(run_dir),
                "targeting_brief": str(brief_path),
                "multi_filter_plan": compiled["multi_filter_plan"],
                "tag_filter_plan": compiled["tag_filter_plan"],
                "tiers": {
                    k: {"human_summary": v["human_summary"], "advanced_filter": v["advanced_filter"]}
                    for k, v in compiled["tiers"].items()
                },
                "simple_filter_fallback": compiled["simple_filter_fallback"],
                "tam_funnel_queries": compiled["tam_funnel_queries"],
                "dedicated_sourcing_queries": compiled["dedicated_sourcing_queries"],
                "auxiliary_queries": compiled["auxiliary_queries"],
            }, ensure_ascii=False, indent=2))
            return

        async def _do_preview() -> dict[str, Any]:
            async with connect(args.config) as client:
                await client.verify_tools()
                with QueryLedger(
                    state_dir / "prospect-queries.sqlite3",
                    run_id=run_slug,
                    backend_identity=client.settings.backend_identity(),
                    max_calls=args.max_calls,
                ) as ledger:
                    return await run_live_preview(
                        client,
                        ledger,
                        brief,
                        strategy_tier=args.tier,
                        composite_mode=args.composite_mode,
                        min_group_hits=args.min_group_hits,
                        multi_filter=not args.single_filter,
                        enable_tam_sizing=not args.no_tam_sizing,
                    )

        preview_res = asyncio.run(_do_preview())
        preview_path = run_dir / "preview_result.json"
        preview_path.write_text(json.dumps(preview_res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({"ok": True, "preview_file": str(preview_path), **preview_res}, ensure_ascii=False, indent=2))
        return

    ai_judgments_raw = load_json_file(Path(args.ai_judgments)) if args.ai_judgments else None
    web_intel_raw = load_json_file(Path(args.web_intel)) if args.web_intel else None
    executive_brief_raw = load_json_file(Path(args.executive_brief)) if args.executive_brief else None

    if args.live and not args.dry_run:
        async def _do_live() -> dict[str, Any]:
            async with connect(args.config) as client:
                await client.verify_tools()
                with QueryLedger(
                    state_dir / "prospect-queries.sqlite3",
                    run_id=run_slug,
                    backend_identity=client.settings.backend_identity(),
                    max_calls=args.max_calls,
                ) as ledger:
                    return await run_live_pipeline(
                        client,
                        ledger,
                        brief,
                        strategy_tier=args.tier,
                        composite_mode=args.composite_mode,
                        min_group_hits=args.min_group_hits,
                        multi_filter=not args.single_filter,
                        max_leads=args.max_leads,
                        export_all=args.export_all,
                        enrich_top=args.enrich_top,
                        async_export=args.async_export,
                        tag_by_filter=args.tag_by_filter,
                        enrich_depth=args.enrich_depth,
                        enable_aux_channels=not args.no_aux_channels,
                        enable_tam_sizing=not args.no_tam_sizing,
                        ai_judgments_raw=ai_judgments_raw,
                        web_intel_raw=web_intel_raw,
                        executive_brief_raw=executive_brief_raw,
                    )

        analysis = asyncio.run(_do_live())
    else:
        analysis = run_dry_run_pipeline(
            brief,
            strategy_tier=args.tier,
            composite_mode=args.composite_mode,
            min_group_hits=args.min_group_hits,
            ai_judgments_raw=ai_judgments_raw,
            web_intel_raw=web_intel_raw,
            executive_brief_raw=executive_brief_raw,
        )

    import pathlib as _ndg_pl, sys as _ndg_sys
    _ndg_dir = str(_ndg_pl.Path(__file__).resolve().parent)
    if _ndg_dir not in _ndg_sys.path:
        _ndg_sys.path.insert(0, _ndg_dir)
    from no_data_guard import abort_if_no_data as _abort_if_no_data
    _abort_if_no_data(analysis, domain_slug="prospect-mining-skill", domain_label="潜在客户挖掘与筛选", is_dry_run=bool(args.dry_run))

    # Write AI review pack for host LLM semantic pass
    replay_meta = _build_stage5_replay(
        args,
        run_slug=run_slug,
        run_dir=run_dir,
        brief_path=brief_path,
        ledger_stats=analysis.get("ledger_stats") or {},
    )
    analysis["ai_review_pack"]["stage5_replay"] = replay_meta
    review_pack_path = run_dir / "ai_review_pack.json"
    review_pack_path.write_text(
        json.dumps(analysis["ai_review_pack"], ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    report = build_uniform_report(analysis)

    json_path = args.output.expanduser().resolve() if args.output else (run_dir / "report.json")
    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    if args.report_output:
        rep_out = args.report_output.expanduser().resolve()
        html_path = rep_out if rep_out.suffix.lower() == ".html" else rep_out.with_suffix(".html")
        md_path = rep_out if rep_out.suffix.lower() == ".md" else rep_out.with_suffix(".md")
    else:
        html_path = run_dir / "report.html"
        md_path = run_dir / "report.md"

    outputs: dict[str, str] = {
        "json": str(json_path),
        "targeting_brief": str(brief_path),
        "ai_review_pack": str(review_pack_path),
    }

    if args.markdown_only:
        md_path.parent.mkdir(parents=True, exist_ok=True)
        md_path.write_text(render_markdown(report), encoding="utf-8")
        outputs["md"] = str(md_path)
    else:
        html_path.parent.mkdir(parents=True, exist_ok=True)
        html_doc = render_html(report)
        html_path.write_text(html_doc, encoding="utf-8")
        outputs["html"] = str(html_path)
        if not args.no_docx:
            from deliver_prospect_docx import build_prospect_docx, default_docx_filename

            docx_target = (
                args.docx_output.expanduser().resolve()
                if args.docx_output
                else (html_path.parent / default_docx_filename(report))
            )
            saved_docx = build_prospect_docx(report, docx_target)
            outputs["docx"] = str(saved_docx)
        if args.pdf or args.pdf_output:
            from render_report import html_to_pdf

            pdf_target = args.pdf_output.expanduser().resolve() if args.pdf_output else html_path.with_suffix(".pdf")
            html_to_pdf(html_doc, pdf_target)
            outputs["pdf"] = str(pdf_target)

    if args.xlsx_output:
        xlsx_path = args.xlsx_output.expanduser().resolve()
        write_prospect_workbook(analysis, xlsx_path)
        outputs["xlsx"] = str(xlsx_path)

    public_funnel = report["core_analysis"]["funnel"]
    print(json.dumps({
        "ok": True,
        "mode": "live" if (args.live and not args.dry_run) else "dry_run",
        "export_mode": analysis["funnel"].get("export_mode", "sampled"),
        "budget_capped": bool(analysis.get("budget_capped")),
        "source_sha256": analysis["source_sha256"],
        "stage5_replay_command": replay_meta["command"],
        "semantic_review": analysis["semantic_review"],
        "funnel": public_funnel,
        "tam_funnel": analysis.get("tam_funnel") or [],
        "sourcing_channel_stats": analysis.get("sourcing_channel_stats") or [],
        "risk_stratification_summary": analysis.get("risk_stratification_summary") or {},
        "async_export_tasks": public_funnel.get("async_export_tasks") or [],
        "tag_filter_stats": analysis.get("tag_filter_stats") or [],
        "quality_report": report["data_source"]["quality_report"],
        "outputs": outputs,
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (SkillError, RuntimeError) as exc:
        print(json.dumps({"ok": False, "code": getattr(exc, "code", "error"), "message": str(exc)}, ensure_ascii=False, indent=2))
        raise SystemExit(1)
