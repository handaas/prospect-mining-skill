#!/usr/bin/env python3
"""Generate the flagship 6-Sheet sales-ready Excel workbook for prospect-mining-skill."""

from __future__ import annotations

import json
import math
import unicodedata
from pathlib import Path
from typing import Any

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from common import (
    COMPOSITE_MODE_LABELS,
    EXPORT_MODE_LABELS,
    FILTER_ROLE_LABELS,
    ROUTES,
    SEMANTIC_STATUS_LABELS,
    STRATEGY_TIER_LABELS,
    TAG_EXEC_MODE_LABELS,
    format_derived_pct,
    format_filter_group,
    format_role_list,
    humanize_signal_text,
    scrub_public_copy,
)

# Explicit 8-digit ARGB hex colors (FF alpha) for universal Excel/WPS/Numbers/QuickLook compatibility.
_NAVY_FILL = PatternFill("solid", fgColor="FF0B3768")
_SUBHEADER_FILL = PatternFill("solid", fgColor="FFE8F1FA")
_WHITE_FILL = PatternFill("solid", fgColor="FFFFFFFF")
_ZEBRA_FILL = PatternFill("solid", fgColor="FFF8FBFF")
_TIER_A_FILL = PatternFill("solid", fgColor="FFDCFCE7")
_TIER_B_FILL = PatternFill("solid", fgColor="FFFEF3C7")
_ISOLATED_FILL = PatternFill("solid", fgColor="FFF1F5F9")
_WARN_FILL = PatternFill("solid", fgColor="FFFEE2E2")

_HEADER_FONT = Font(name="PingFang SC", size=10, bold=True, color="FFFFFFFF")
_TITLE_FONT = Font(name="PingFang SC", size=13, bold=True, color="FF0B3768")
_SECTION_FONT = Font(name="PingFang SC", size=11, bold=True, color="FF0B3768")
_BODY_FONT = Font(name="PingFang SC", size=10, color="FF1E293B")
_BOLD_FONT = Font(name="PingFang SC", size=10, bold=True, color="FF0F172A")
_MUTED_FONT = Font(name="PingFang SC", size=9, color="FF64748B")

_THIN = Side(style="thin", color="FFCBD5E1")
_BORDER = Border(left=_THIN, right=_THIN, top=_THIN, bottom=_THIN)


def _visual_width(text: str) -> float:
    """Estimate Excel display width in Latin character units (CJK wide chars = 2.05)."""
    width = 0.0
    for ch in text:
        width += 2.05 if unicodedata.east_asian_width(ch) in ("W", "F") else 1.0
    return width


def _estimate_wrapped_lines(text: str, col_width: float) -> int:
    if not text:
        return 1
    usable = max(8.0, col_width - 2.5)
    total_lines = 0
    for raw_line in text.split("\n"):
        vw = _visual_width(raw_line)
        total_lines += max(1, math.ceil((vw * 1.08) / usable))
    return max(1, total_lines)


def _style_header_row(ws, row_idx: int, col_count: int) -> None:
    ws.row_dimensions[row_idx].height = 30
    for c in range(1, col_count + 1):
        cell = ws.cell(row=row_idx, column=c)
        cell.fill = _NAVY_FILL
        cell.font = _HEADER_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = _BORDER


def _style_data_rows(
    ws,
    start_row: int,
    end_row: int,
    col_count: int,
    *,
    wrap_cols: set[int] | None = None,
    col_widths: dict[int, float] | None = None,
    center_cols: set[int] | None = None,
    max_cap_lines: int = 12,
) -> None:
    wrap_cols = wrap_cols or set()
    col_widths = col_widths or {}
    center_cols = center_cols or set()
    for r in range(start_row, end_row + 1):
        zebra = (r - start_row) % 2 == 1
        max_lines = 1
        for c in range(1, col_count + 1):
            cell = ws.cell(row=r, column=c)
            if zebra and cell.fill.fill_type is None:
                cell.fill = _ZEBRA_FILL
            cell.font = _BODY_FONT
            cell.border = _BORDER
            horiz = "center" if c in center_cols else "left"
            cell.alignment = Alignment(
                horizontal=horiz,
                vertical="top" if c in wrap_cols else "center",
                wrap_text=True if c in wrap_cols else False,
            )
            if c in wrap_cols:
                val_str = str(cell.value or "")
                est = _estimate_wrapped_lines(val_str, col_widths.get(c, 26.0))
                max_lines = max(max_lines, min(est, max_cap_lines))
        ws.row_dimensions[r].height = max(24, max_lines * 16 + 10)


def _auto_fit(ws, widths: dict[int, float]) -> None:
    for col_idx, width in widths.items():
        ws.column_dimensions[get_column_letter(col_idx)].width = width


def _configure_sheet_view(ws, *, landscape: bool = True, fit_to_width: int | None = 1, active: bool = False) -> None:
    ws.views.sheetView[0].showGridLines = True
    ws.views.sheetView[0].tabSelected = active
    ws.page_setup.orientation = ws.ORIENTATION_LANDSCAPE if landscape else ws.ORIENTATION_PORTRAIT
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    if fit_to_width is not None:
        ws.sheet_properties.pageSetUpPr.fitToPage = True
        ws.page_setup.fitToWidth = fit_to_width
        ws.page_setup.fitToHeight = 0


def write_prospect_workbook(analysis: dict[str, Any], output_path: Path) -> Path:
    """Write the 6-Sheet sales-ops Excel workbook and return its resolved path.

    Sheet 1 is intentionally ``核心潜客工作表`` (default active tab) so opening the workbook
    in Excel, WPS, Numbers, macOS Quick Look, or IDE previewers immediately displays the
    actionable prospect list with company names, priorities, and match reasons on screen 1.
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)
    wb = openpyxl.Workbook()

    funnel = analysis["funnel"]
    brief = analysis["targeting_brief"]
    semantic = analysis["semantic_review"]
    core_list = analysis["core_prospects"]
    isolated_list = analysis["isolated_peers_channels"]
    excluded_list = analysis["excluded_records"]
    evidence_list = analysis["evidence_details"]
    strategy_bundle = analysis["strategy_bundle"]
    selected_tier = analysis["selected_tier"]

    # =========================================================================
    # Sheet 1 (默认首屏): 核心潜客工作表（高价值业务决策与拓客操作台）
    # =========================================================================
    ws_core = wb.active
    ws_core.title = "核心潜客工作表"
    _configure_sheet_view(ws_core, landscape=True, fit_to_width=None, active=True)
    ws_core.freeze_panes = "C2"  # Freeze only row 1 + Col A (候选编号) & Col B (企业名称)
    ws_core.print_title_rows = "1:1"
    ws_core.print_title_cols = "A:B"

    core_headers = [
        "候选编号", "企业名称", "推荐优先级", "匹配分档", "核心推荐匹配原因", "场景与痛点契合点",
        "建议切入部门/角色", "商业角色", "多高筛命中组数", "组合准确度分",
        "主营业务一句话画像", "近期活跃/扩产信号", "初次联系需核实的问题", "核实注意点/潜在障碍",
        "联网公开动态核验", "联网信息来源 URL", "省份", "城市",
        "国标行业", "企业规模", "注册资本（原值）", "成立日期", "资质荣誉",
        "统一社会信用代码", "命中高筛条件组", "企业官网", "实际办公地址",
        "跟进状态（下拉）", "销售负责人", "跟进与核实备注",
    ]
    core_widths = {
        1: 10, 2: 28, 3: 14, 4: 20, 5: 42, 6: 38, 7: 24, 8: 15, 9: 13, 10: 13,
        11: 36, 12: 32, 13: 38, 14: 30, 15: 34, 16: 30, 17: 11, 18: 11,
        19: 20, 20: 12, 21: 20, 22: 13, 23: 24, 24: 22, 25: 26, 26: 24,
        27: 28, 28: 15, 29: 13, 30: 24,
    }
    for col, text in enumerate(core_headers, 1):
        ws_core.cell(1, col, text)
    _style_header_row(ws_core, 1, len(core_headers))

    mf_plan = strategy_bundle.get("multi_filter_plan") or {}
    mf_stats_list = analysis.get("multi_filter_stats") or []
    mf_stats_by_id = {s["group_id"]: s for s in mf_stats_list}
    tag_stats_list = analysis.get("tag_filter_stats") or []
    gmap = {str(s["group_id"]): str(s["label"]) for s in mf_stats_list if isinstance(s, dict) and s.get("group_id") and s.get("label")}
    for ts in tag_stats_list:
        if isinstance(ts, dict) and ts.get("tag_id") and ts.get("label"):
            gmap[str(ts["tag_id"])] = str(ts["label"])

    _scale_excl = frozenset({"大型企业", "中型企业", "小型企业", "微型企业"})
    for idx, c in enumerate(core_list, start=2):
        groups_disp = [format_filter_group(g, custom_map=gmap) for g in (c.get("matched_filter_groups") or c.get("recall_channels") or [])]
        quals_and_tags = list(dict.fromkeys([
            *(c.get("qualifications") or []),
            *(t for t in (c.get("filter_tags") or []) if t and t not in _scale_excl and "（高筛分档）" not in str(t)),
        ]))
        watch_txt = str(c.get("watchouts") or "-")
        dr = c.get("risk_dual_track") if isinstance(c.get("risk_dual_track"), dict) else None
        if dr and dr.get("risk_checked") and "风险时效" not in watch_txt and "当前清洁·仅存历史" not in watch_txt and "当前/近12月一般涉诉" not in watch_txt:
            rt_cn = str(dr.get("risk_tier_cn") or "")
            if dr.get("risk_tier") == "current_watch":
                watch_txt = f"【{rt_cn}】{dr.get('current_summary', '-')}；{watch_txt}"
            elif dr.get("risk_tier") == "historical_only":
                watch_txt = f"【{rt_cn}】{dr.get('historical_summary', '-')}（已移出/超12月窗口，未误杀）；{watch_txt}"
        row = [
            c["candidate_id"],
            c["name"],
            c.get("priority_cn") or ("P0-立即推进" if c.get("tier") == "A" else "P1-重点跟进"),
            c["tier_cn"],
            humanize_signal_text(c["match_reason"], custom_map=gmap),
            c.get("scenario_pain_fit") or "-",
            c.get("target_department") or "-",
            c["commercial_role_cn"],
            c.get("matched_group_count", len(c.get("matched_filter_groups") or [])),
            c.get("composite_score", "-"),
            humanize_signal_text(c["ai_business_summary"], custom_map=gmap),
            humanize_signal_text(c.get("active_signals_summary") or "-", custom_map=gmap),
            "\n".join(f"{i + 1}. {q}" for i, q in enumerate(c["first_call_questions"])) if c["first_call_questions"] else "-",
            watch_txt,
            c["web_intel_summary"],
            "\n".join(c["web_intel_urls"]) if c["web_intel_urls"] else "-",
            c["province"],
            c["city"],
            c["industry"],
            c["scale"],
            c["reg_capital_display"],
            c["found_time"],
            "、".join(quals_and_tags) if quals_and_tags else "-",
            c["socialCreditCode"] or "-",
            "、".join(groups_disp) or "-",
            c["homepage"],
            c["office_address"],
            "待核实",
            "",
            "",
        ]
        for col, val in enumerate(row, 1):
            ws_core.cell(idx, col, scrub_public_copy(val) if isinstance(val, str) else val)

    last_core_row = max(2, len(core_list) + 1)
    if core_list:
        _style_data_rows(
            ws_core,
            2,
            last_core_row,
            len(core_headers),
            wrap_cols={2, 5, 6, 7, 11, 12, 13, 14, 15, 16, 23, 25, 27},
            col_widths=core_widths,
            center_cols={1, 3, 9, 10, 17, 18, 22, 28},
        )
        for r in range(2, last_core_row + 1):
            ws_core.cell(r, 2).font = _BOLD_FONT
            prio_cell = ws_core.cell(r, 3)
            tier_cell = ws_core.cell(r, 4)
            if str(prio_cell.value).startswith("P0") or str(tier_cell.value).startswith("A级"):
                prio_cell.fill = _TIER_A_FILL
                prio_cell.font = _BOLD_FONT
                tier_cell.fill = _TIER_A_FILL
                tier_cell.font = _BOLD_FONT
            elif str(prio_cell.value).startswith("P1") or str(tier_cell.value).startswith("B级"):
                prio_cell.fill = _TIER_B_FILL
                prio_cell.font = _BOLD_FONT
                tier_cell.fill = _TIER_B_FILL
                tier_cell.font = _BOLD_FONT
        # Excel dropdown validation for follow-up status (col 28 = AB)
        dv = DataValidation(type="list", formula1='"待核实,已联系,意向跟进,暂不匹配,已转客户"', allow_blank=True)
        ws_core.add_data_validation(dv)
        dv.add(f"AB2:AB{last_core_row}")
    else:
        ws_core.cell(2, 1, "-")
        ws_core.cell(2, 2, "本批筛选条件下暂无满足门槛的核心潜客，请切换至『挖掘总览与漏斗』或『筛选条件与采集口径』放宽条件。")
        ws_core.merge_cells("B2:G2")
        ws_core.cell(2, 2).font = _MUTED_FONT
        ws_core.row_dimensions[2].height = 28

    ws_core.auto_filter.ref = f"A1:{get_column_letter(len(core_headers))}{last_core_row}"
    _auto_fit(ws_core, core_widths)

    # =========================================================================
    # Sheet 2: 挖掘总览与漏斗（含核心潜客速览 + 全链路对账 + 分布汇总）
    # =========================================================================
    ws_sum = wb.create_sheet("挖掘总览与漏斗")
    _configure_sheet_view(ws_sum, landscape=True, fit_to_width=1, active=False)
    sum_widths = {1: 28, 2: 26, 3: 24, 4: 44, 5: 22}

    mode_tag = "【演示数据样例】" if analysis.get("synthetic_demo") else "【B2B 客户拓展实战交付】"
    ws_sum["A1"] = f"B2B 潜在客户拓展总览与漏斗对账  {mode_tag}"
    ws_sum["A1"].font = _TITLE_FONT
    ws_sum.merge_cells("A1:E1")
    ws_sum.row_dimensions[1].height = 30

    disc = brief.get("discovery_context") or {}
    comp_mode = analysis.get("composite_mode", "weighted_overlap")
    exp_mode_raw = funnel.get("export_mode", "sampled")
    exp_mode = EXPORT_MODE_LABELS.get(exp_mode_raw, "重点分层抽样")
    tier_cn = STRATEGY_TIER_LABELS.get(selected_tier, "均衡覆盖")
    comp_cn = COMPOSITE_MODE_LABELS.get(comp_mode, "多维信号加权精选")
    sem_cn = SEMANTIC_STATUS_LABELS.get(semantic.get("status", "pending"), "已完成结构化商机初筛")
    roles_cn = format_role_list(brief.get("target_roles"))
    enr_cnt = funnel.get("enriched_count", len(core_list) + len(isolated_list))
    ft_cnt = int(funnel.get("filter_tagged_count") or 0)
    rec_cnt = funnel.get("recall_only_count", 0)
    cov_detail = (
        f"深度画像 {enr_cnt} 家 / 高筛集合打标 {ft_cnt} 家 / 基础名录 {rec_cnt} 家"
        if ft_cnt > 0
        else f"深度画像 {enr_cnt} 家 / 基础名录 {rec_cnt} 家"
    )
    meta_rows = [
        ("目标业务与产品", brief.get("user_business") or "-", "筛选策略与覆盖模式", f"{tier_cn} / {comp_cn}（{exp_mode}：{cov_detail}）"),
        ("核心落地场景", "、".join(disc.get("priority_scenarios") or []) or "按业务方向匹配下游核心场景", "目标客群定位", disc.get("target_size_preference") or "全景覆盖大中小型目标生态（支持在大屏按规模与注册资本动态分层筛选）"),
        ("期望商业角色", roles_cn, "建议切入决策部门", "、".join(disc.get("typical_decision_depts") or []) or "按企业体量动态适配关键决策链"),
        ("报告生成时间", str(analysis.get("generated_at") or "-").replace("T", " ").replace("+00:00", "")[:19], "商业研判与动态核验", f"{sem_cn}（重点客户画像核查 {semantic['reviewed_count']}/{semantic['active_count']} 家，公开动态核验 {semantic['web_intel_count']} 家）"),
        ("参考标杆/存量画像", ("、".join(disc.get("benchmark_customers") or []) or ("已导入存量客户画像" if (brief.get("cohort_import") or {}).get("imported") else "通用行业标杆生态")), "老客/排除名单数", f"{len(brief.get('exclusions') or [])} 家"),
    ]
    for idx, (k1, v1, k2, v2) in enumerate(meta_rows, start=3):
        ws_sum.cell(idx, 1, k1).font = _BOLD_FONT
        ws_sum.cell(idx, 2, scrub_public_copy(v1) if isinstance(v1, str) else v1).font = _BODY_FONT
        ws_sum.cell(idx, 3, k2).font = _BOLD_FONT
        ws_sum.cell(idx, 4, scrub_public_copy(v2) if isinstance(v2, str) else v2).font = _BODY_FONT
        ws_sum.merge_cells(start_row=idx, start_column=4, end_row=idx, end_column=5)
        for col in range(1, 6):
            ws_sum.cell(idx, col).border = _BORDER
            ws_sum.cell(idx, col).fill = _SUBHEADER_FILL if col in (1, 3) else _WHITE_FILL
            ws_sum.cell(idx, col).alignment = Alignment(vertical="center", wrap_text=True)
        lines = max(
            _estimate_wrapped_lines(str(v1), sum_widths[2]),
            _estimate_wrapped_lines(str(v2), sum_widths[4] + sum_widths[5]),
        )
        ws_sum.row_dimensions[idx].height = max(24, lines * 16 + 8)

    ws_sum["A9"] = "一、全流程挖掘漏斗与对账（口径透明，不隐瞒未采集余量）"
    ws_sum["A9"].font = _SECTION_FONT
    ws_sum.merge_cells("A9:E9")
    ws_sum.row_dimensions[9].height = 24

    funnel_headers = ["漏斗阶段", "企业数量", "占本批唯一主体比例（推算）", "口径说明", "对应工作表"]
    for col, text in enumerate(funnel_headers, 1):
        ws_sum.cell(10, col, text)
    _style_header_row(ws_sum, 10, len(funnel_headers))

    uniq = funnel["unique_fetched"]
    tam_funnel = analysis.get("tam_funnel") or []
    sourcing_stats = analysis.get("sourcing_channel_stats") or []
    risk_summary = analysis.get("risk_stratification_summary") or {}

    funnel_rows: list[tuple[Any, ...]] = []
    for st in tam_funnel:
        if isinstance(st.get("total"), int):
            funnel_rows.append((
                f"【{st.get('tier_tag') or 'TAM/SAM摸底'}】{st.get('label') or '-'}",
                st["total"],
                "-",
                st.get("rationale") or "区域-行业零导出即时大盘摸底",
                "筛选条件与采集口径",
            ))
    for sst in sourcing_stats:
        funnel_rows.append((
            f"【定向通道】{sst.get('label') or '-'}",
            sst.get("pool_total", "-"),
            "-",
            f"本批采样 {int(sst.get('fetched') or 0)} 家；{sst.get('purpose') or ''}",
            "多源证据明细",
        ))
    funnel_rows.extend([
        ("目标市场池全库匹配总量", funnel["pool_total"] if funnel["pool_total"] is not None else "-", "-", "目标行业与区域生态全库匹配企业总数", "筛选条件与采集口径"),
        ("多通道原始召回总量", funnel["raw_fetched"], "-", "多维度商机与产业链通道合并去重前条数", "-"),
        ("本批去重后唯一企业数", uniq, "100%" if uniq else "-", "按统一社会信用代码/企业ID/规范名称合并后", "-"),
        ("多维信号交叉强匹配（≥2维）", funnel.get("multi_group_hit_count", 0), format_derived_pct(funnel.get("multi_group_hit_count", 0), uniq), "同时命中 ≥2 项独立业务与活跃商机信号，场景契合度更高", "核心潜客工作表"),
        ("目标池待扩采余量", funnel["unfetched_remainder"] if funnel["unfetched_remainder"] is not None else "-", "-", "市场池匹配总量减去本批已纳入主体数（0 表示全量覆盖）", "筛选条件与采集口径"),
        ("老客排重与风险过滤数", funnel["excluded_count"], format_derived_pct(funnel["excluded_count"], uniq), "含老客排除、异常/吊销/当前高危红线剔除、同企合并及不相关剔除", "已排除与去重记录"),
        ("同业竞品与渠道隔离数", funnel["isolated_count"], format_derived_pct(funnel["isolated_count"], uniq), "经销/贸易/代理/疑似竞品单独隔离，不混入终端直客触达表", "疑似同行与渠道隔离"),
        ("可拓展核心潜客总量（A级 + B级）", funnel["core_prospect_count"], format_derived_pct(funnel["core_prospect_count"], uniq), "进入首屏跟进工作表的优先可拓展潜在客户", "核心潜客工作表"),
        ("  ├─ A级-强证据优先攻坚", funnel["tier_a_count"], format_derived_pct(funnel["tier_a_count"], uniq), "多维信号交叉验证或强业务证据，建议首轮重点推进", "核心潜客工作表"),
        ("  └─ B级-画像契合潜力培育", funnel["tier_b_count"], format_derived_pct(funnel["tier_b_count"], uniq), "符合基础业务与区域画像，建议结合规模注资分层核实推进", "核心潜客工作表"),
    ])
    if int(risk_summary.get("checked_count") or 0) > 0:
        checked_n = int(risk_summary["checked_count"])
        funnel_rows.append((
            f"风险时效双轨核验（切分点 {risk_summary.get('cutoff_date') or '近12个月'}）",
            checked_n,
            format_derived_pct(checked_n, uniq),
            (
                f"拦截当前红线 {int(risk_summary.get('redline_excluded_count') or 0)} 家 / "
                f"近12月一般涉诉关注 {int(risk_summary.get('current_watch_count') or 0)} 家 / "
                f"保留历史已结优质客户 {int(risk_summary.get('historical_only_preserved_count') or 0)} 家（未误杀） / "
                f"低风险清洁 {int(risk_summary.get('clean_count') or 0)} 家"
            ),
            "已排除与去重记录",
        ))
    for offset, row_vals in enumerate(funnel_rows, start=11):
        for col, val in enumerate(row_vals, 1):
            ws_sum.cell(offset, col, scrub_public_copy(val) if isinstance(val, str) else val)
    _style_data_rows(
        ws_sum,
        11,
        11 + len(funnel_rows) - 1,
        len(funnel_headers),
        wrap_cols={1, 4},
        col_widths=sum_widths,
        center_cols={2, 3, 5},
    )

    # Compact Top Core Prospects preview right on the summary sheet too
    top_preview = core_list[:15]
    top_start = 11 + len(funnel_rows) + 2
    ws_sum.cell(top_start, 1, f"二、核心潜客清单速览（展示前 {len(top_preview)} / 共 {len(core_list)} 家，完整 30 列全量清单见第 1 个工作表『核心潜客工作表』）").font = _SECTION_FONT
    ws_sum.merge_cells(start_row=top_start, start_column=1, end_row=top_start, end_column=5)
    ws_sum.row_dimensions[top_start].height = 24

    top_headers = ["企业名称", "推荐优先级 / 分档", "建议切入部门/角色", "核心推荐匹配原因", "所在城市 / 行业"]
    for col, text in enumerate(top_headers, 1):
        ws_sum.cell(top_start + 1, col, text)
    _style_header_row(ws_sum, top_start + 1, len(top_headers))

    if top_preview:
        for idx_p, c in enumerate(top_preview, start=top_start + 2):
            prio = c.get("priority_cn") or ("P0-立即推进" if c.get("tier") == "A" else "P1-重点跟进")
            loc_ind = " / ".join(x for x in (c.get("city"), c.get("industry")) if x and x != "-") or "-"
            vals = [
                f"{c['candidate_id']}  {c['name']}",
                f"{prio} | {c['tier_cn']}",
                c.get("target_department") or "-",
                humanize_signal_text(c["match_reason"], custom_map=gmap),
                loc_ind,
            ]
            for col, val in enumerate(vals, 1):
                ws_sum.cell(idx_p, col, val)
        _style_data_rows(
            ws_sum,
            top_start + 2,
            top_start + 1 + len(top_preview),
            len(top_headers),
            wrap_cols={1, 2, 3, 4, 5},
            col_widths=sum_widths,
        )
        for r in range(top_start + 2, top_start + 2 + len(top_preview)):
            ws_sum.cell(r, 1).font = _BOLD_FONT
            prio_val = str(ws_sum.cell(r, 2).value or "")
            if prio_val.startswith("P0") or "A级" in prio_val:
                ws_sum.cell(r, 2).fill = _TIER_A_FILL
                ws_sum.cell(r, 2).font = _BOLD_FONT
            elif prio_val.startswith("P1") or "B级" in prio_val:
                ws_sum.cell(r, 2).fill = _TIER_B_FILL
                ws_sum.cell(r, 2).font = _BOLD_FONT
        dist_start = top_start + 2 + len(top_preview) + 2
    else:
        ws_sum.cell(top_start + 2, 1, "本批暂无核心潜客。").font = _MUTED_FONT
        ws_sum.merge_cells(start_row=top_start + 2, start_column=1, end_row=top_start + 2, end_column=5)
        ws_sum.row_dimensions[top_start + 2].height = 24
        dist_start = top_start + 5

    # Region & Industry side-by-side summary
    ws_sum.cell(dist_start, 1, "三、核心潜客区域分布（Top 10）").font = _SECTION_FONT
    ws_sum.cell(dist_start, 4, "四、核心潜客行业分布（Top 10）").font = _SECTION_FONT
    ws_sum.row_dimensions[dist_start].height = 24
    for col, h in ((1, "省份"), (2, "核心潜客家数"), (4, "国标行业"), (5, "核心潜客家数")):
        cell = ws_sum.cell(dist_start + 1, col, h)
        cell.fill = _NAVY_FILL
        cell.font = _HEADER_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = _BORDER
    ws_sum.row_dimensions[dist_start + 1].height = 26

    regions_dist = analysis["distributions"]["regions"][:10]
    industries_dist = analysis["distributions"]["industries"][:10]
    max_dist = max(len(regions_dist), len(industries_dist), 1)
    for i in range(max_dist):
        r = dist_start + 2 + i
        if i < len(regions_dist):
            ws_sum.cell(r, 1, regions_dist[i]["name"])
            ws_sum.cell(r, 2, regions_dist[i]["count"])
        if i < len(industries_dist):
            ws_sum.cell(r, 4, industries_dist[i]["name"])
            ws_sum.cell(r, 5, industries_dist[i]["count"])
        for col in (1, 2, 4, 5):
            c = ws_sum.cell(r, col)
            c.font = _BODY_FONT
            c.border = _BORDER
            c.alignment = Alignment(horizontal="center" if col in (2, 5) else "left", vertical="center")
        ws_sum.row_dimensions[r].height = 22

    _auto_fit(ws_sum, sum_widths)

    # =========================================================================
    # Sheet 3: 疑似同行与渠道隔离
    # =========================================================================
    ws3 = wb.create_sheet("疑似同行与渠道隔离")
    _configure_sheet_view(ws3, landscape=True, fit_to_width=1, active=False)
    ws3.freeze_panes = "A2"
    iso_headers = [
        "候选编号", "隔离角色", "企业名称", "统一社会信用代码", "省份", "城市",
        "国标行业", "注册资本（原值）", "隔离原因与依据", "业务画像摘要", "召回通道",
    ]
    iso_widths = {1: 12, 2: 18, 3: 30, 4: 22, 5: 11, 6: 11, 7: 20, 8: 18, 9: 38, 10: 36, 11: 22}
    for col, text in enumerate(iso_headers, 1):
        ws3.cell(1, col, text)
    _style_header_row(ws3, 1, len(iso_headers))

    for idx, c in enumerate(isolated_list, start=2):
        iso_channels = [format_filter_group(ch, custom_map=gmap) for ch in (c.get("recall_channels") or [])]
        row = [
            c["candidate_id"], c["commercial_role_cn"], c["name"], c["socialCreditCode"] or "-",
            c["province"], c["city"], c["industry"], c["reg_capital_display"],
            humanize_signal_text(c["match_reason"], custom_map=gmap),
            humanize_signal_text(c["ai_business_summary"], custom_map=gmap),
            "、".join(iso_channels) or "-",
        ]
        for col, val in enumerate(row, 1):
            ws3.cell(idx, col, scrub_public_copy(val) if isinstance(val, str) else val)
    if isolated_list:
        _style_data_rows(
            ws3,
            2,
            len(isolated_list) + 1,
            len(iso_headers),
            wrap_cols={3, 9, 10, 11},
            col_widths=iso_widths,
            center_cols={1, 2, 5, 6},
        )
        for r in range(2, len(isolated_list) + 2):
            ws3.cell(r, 2).fill = _ISOLATED_FILL
            ws3.cell(r, 2).font = _BOLD_FONT
            ws3.cell(r, 3).font = _BOLD_FONT
    ws3.auto_filter.ref = f"A1:{get_column_letter(len(iso_headers))}{max(2, len(isolated_list) + 1)}"
    _auto_fit(ws3, iso_widths)

    # =========================================================================
    # Sheet 4: 已排除与去重记录
    # =========================================================================
    ws4 = wb.create_sheet("已排除与去重记录")
    _configure_sheet_view(ws4, landscape=True, fit_to_width=1, active=False)
    ws4.freeze_panes = "A2"
    exc_headers = ["序号", "企业名称", "统一社会信用代码", "排除分类", "详细原因"]
    exc_widths = {1: 9, 2: 32, 3: 24, 4: 24, 5: 50}
    for col, text in enumerate(exc_headers, 1):
        ws4.cell(1, col, text)
    _style_header_row(ws4, 1, len(exc_headers))
    for idx, rec in enumerate(excluded_list, start=2):
        for col, val in enumerate([
            idx - 1, rec.get("name", "-"), rec.get("socialCreditCode", "-"),
            rec.get("exclude_category", "-"), rec.get("exclude_reason", "-"),
        ], 1):
            ws4.cell(idx, col, scrub_public_copy(val) if isinstance(val, str) else val)
    if excluded_list:
        _style_data_rows(
            ws4,
            2,
            len(excluded_list) + 1,
            len(exc_headers),
            wrap_cols={2, 5},
            col_widths=exc_widths,
            center_cols={1, 4},
        )
        for r in range(2, len(excluded_list) + 2):
            if "风险" in str(ws4.cell(r, 4).value) or "异常" in str(ws4.cell(r, 4).value):
                ws4.cell(r, 4).fill = _WARN_FILL
    ws4.auto_filter.ref = f"A1:{get_column_letter(len(exc_headers))}{max(2, len(excluded_list) + 1)}"
    _auto_fit(ws4, exc_widths)

    # =========================================================================
    # Sheet 5: 多源证据明细
    # =========================================================================
    ws5 = wb.create_sheet("多源证据明细")
    _configure_sheet_view(ws5, landscape=True, fit_to_width=1, active=False)
    ws5.freeze_panes = "A2"
    ev_headers = ["候选编号", "企业名称", "匹配分档", "数据来源通道", "证据类型", "证据内容（结构化事实或带URL网页摘要）", "观测/发布日期"]
    ev_widths = {1: 12, 2: 30, 3: 20, 4: 26, 5: 20, 6: 58, 7: 15}
    for col, text in enumerate(ev_headers, 1):
        ws5.cell(1, col, text)
    _style_header_row(ws5, 1, len(ev_headers))
    for idx, ev in enumerate(evidence_list, start=2):
        for col, val in enumerate([
            ev["candidate_id"], ev["name"], ev["tier"],
            format_filter_group(ev["source_channel"], custom_map=gmap),
            ev["evidence_type"],
            humanize_signal_text(ev["evidence_text"], custom_map=gmap),
            ev["observed_date"],
        ], 1):
            ws5.cell(idx, col, scrub_public_copy(val) if isinstance(val, str) else val)
    if evidence_list:
        _style_data_rows(
            ws5,
            2,
            len(evidence_list) + 1,
            len(ev_headers),
            wrap_cols={2, 4, 6},
            col_widths=ev_widths,
            center_cols={1, 7},
        )
    ws5.auto_filter.ref = f"A1:{get_column_letter(len(ev_headers))}{max(2, len(evidence_list) + 1)}"
    _auto_fit(ws5, ev_widths)

    # =========================================================================
    # Sheet 6: 筛选条件与采集口径
    # =========================================================================
    ws6 = wb.create_sheet("筛选条件与采集口径")
    _configure_sheet_view(ws6, landscape=True, fit_to_width=1, active=False)
    cal_headers = ["配置项", "内容明细"]
    cal_widths = {1: 36, 2: 96}
    for col, text in enumerate(cal_headers, 1):
        ws6.cell(1, col, text)
    _style_header_row(ws6, 1, 2)

    prod_labels = [
        "离线演练演示样本（未调用上游接口）"
        if pid == "dry_run_synthetic_sample"
        else (f"{ROUTES[pid]['name']} ({pid})" if pid in ROUTES else pid)
        for pid in (analysis.get("products_called") or [])
    ]
    led = analysis.get("ledger_stats") or {}
    tot_d = int(led.get("total_dispatched", 0))
    ok_d = int(led.get("succeeded", led.get("completed", 0)))
    emp_d = int(led.get("empty", 0))
    max_c = int(led.get("max_calls", 0))
    led_txt = f"累计查询 {tot_d} 次（有效返回 {ok_d} 次 / 无命中 {emp_d} 次 / 预算上限 {max_c} 次）"
    if led.get("error"):
        led_txt += f"；接口异常 {int(led['error'])} 次"
    if led.get("billing_unknown"):
        led_txt += f"；计费未知锁定 {int(led['billing_unknown'])} 次"
    cal_rows = [
        ("目标业务/产品输入", brief.get("user_business") or "-"),
        ("执行策略档位与多维筛选模式", f"{tier_cn} / {comp_cn}（正向条件组 {mf_plan.get('positive_group_count', 1)} 个，差集排噪组 {mf_plan.get('negative_group_count', 0)} 个）"),
        ("主条件组中文说明", humanize_signal_text(strategy_bundle["tiers"][selected_tier]["human_summary"], custom_map=gmap)),
    ]
    for grp in mf_plan.get("groups") or []:
        st = mf_stats_by_id.get(grp["group_id"], {})
        role_cn = FILTER_ROLE_LABELS.get(str(grp.get("role") or ""), "正向召回")
        cal_rows.append((
            f"信号通道：{grp['label']}（{role_cn}，权重 {grp['weight']}）",
            f"说明：{grp['rationale']} | 全库匹配：{st.get('pool_total', '-')} 家，本批采样：{st.get('fetched', '-')} 家\n条件结构：{grp['advanced_filter_json']}",
        ))
    if tam_funnel:
        tam_txt = " → ".join(
            f"{st.get('label', '-')}：{int(st['total']):,} 家（{st.get('tier_tag', '')}）"
            for st in tam_funnel
            if isinstance(st.get("total"), int)
        )
        if tam_txt:
            cal_rows.append(("区域行业大盘容量摸底（TAM/SAM）", tam_txt))
    if sourcing_stats:
        src_txt = "；".join(
            f"{st.get('label', '-')}：全库 {int(st.get('pool_total') or 0):,} 家，本批采样 {int(st.get('fetched') or 0)} 家（{st.get('purpose', '')}）"
            for st in sourcing_stats
        )
        cal_rows.append(("多通道定向召回（工厂/渠道/展商）", src_txt))
    if int(risk_summary.get("checked_count") or 0) > 0:
        cal_rows.append((
            "风险时效分层风控（当前/近12月 vs 历史已结）",
            (
                f"切分窗口：{risk_summary.get('cutoff_date') or '近12个月'}；已核验 {int(risk_summary['checked_count'])} 家："
                f"当前高危红线已拦截 {int(risk_summary.get('redline_excluded_count') or 0)} 家（失信/限高/仍在列经营异常/近12月被执行），"
                f"当前/近12月一般涉诉关注 {int(risk_summary.get('current_watch_count') or 0)} 家（保留并提示核验），"
                f"仅存历史已结/已移出风险 {int(risk_summary.get('historical_only_preserved_count') or 0)} 家（保护性保留未误杀），"
                f"低风险清洁 {int(risk_summary.get('clean_count') or 0)} 家。"
            ),
        ))
    cal_rows.extend([
        ("11参数轻量高筛回退参数", json.dumps(strategy_bundle["simple_filter_fallback"], ensure_ascii=False)),
        ("已调用旷湖数据产品", "；".join(prod_labels) or "离线演示模式（未调用上游接口）"),
        ("本批查询账本统计", led_txt),
    ])
    if tag_stats_list:
        tag_parts = []
        for ts in tag_stats_list:
            lbl = humanize_signal_text(str(ts.get("label") or format_filter_group(ts.get("tag_id"), custom_map=gmap)), custom_map=gmap)
            mode_cn = TAG_EXEC_MODE_LABELS.get(str(ts.get("mode") or ""), "集合查询")
            ptot = ts.get("pool_total")
            tot_seg = f"全库 {ptot} 家 / " if ptot is not None else ""
            tag_parts.append(f"{lbl}（{tot_seg}池内打标 {int(ts.get('tagged_count') or 0)} 家，{mode_cn}）")
        cal_rows.append(("高筛条件组集合打标统计", "；".join(tag_parts)))
    async_tasks = analysis.get("async_export_tasks") or []
    if async_tasks:
        async_parts = []
        for t in async_tasks:
            grp_cn = format_filter_group(str(t.get("group_id") or ""), custom_map=gmap)
            st_raw = str(t.get("status") or "-")
            st_upper = st_raw.upper()
            if st_upper in ("SUCCESS", "SUCCEEDED", "COMPLETED", "FINISHED"):
                st_cn = "已完成并下载清单"
            elif st_upper in ("PENDING", "RUNNING", "PROCESSING", "WAITING"):
                st_cn = "导出任务处理中"
            elif st_raw.startswith("error:"):
                st_cn = "未完成（已自动切换同步分片拉取）"
            else:
                st_cn = st_raw
            tid_txt = str(t.get("task_id") or "未分配")
            cnt_txt = int(t.get("parsed_count") or 0)
            async_parts.append(f"{grp_cn}：任务编号 {tid_txt}，状态={st_cn}，已导出解析 {cnt_txt} 家")
        cal_rows.append(("大批量异步导出任务", "；".join(async_parts)))
    cal_rows.append((
        "数据边界与合规声明",
        "1. 旷湖企业数据反映客观工商信息与公开历史记录，不构成已确认采购意向或成交概率预测；2. 联网公开动态信息与旷湖结构化数据分列展示并附 URL 与观测日期。",
    ))
    for idx, (k, v) in enumerate(cal_rows, start=2):
        ws6.cell(idx, 1, scrub_public_copy(k) if isinstance(k, str) else k)
        ws6.cell(idx, 2, scrub_public_copy(v) if isinstance(v, str) else v)
    _style_data_rows(ws6, 2, len(cal_rows) + 1, 2, wrap_cols={1, 2}, col_widths=cal_widths, max_cap_lines=16)
    for r in range(2, len(cal_rows) + 2):
        ws6.cell(r, 1).font = _BOLD_FONT
        ws6.cell(r, 1).fill = _SUBHEADER_FILL
    _auto_fit(ws6, cal_widths)

    wb.active = 0
    wb.save(output_path)
    return output_path
