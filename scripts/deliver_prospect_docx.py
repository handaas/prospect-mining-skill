#!/usr/bin/env python3
"""Institutional Word (.docx) Report Generator for prospect-mining-skill (V3).

Builds an executive-grade, 2x-Retina-chart-embedded Word decision report from any
prospect-mining structured report JSON (`report.json`):
  - Page 1: Deep-navy (#0F2744) executive cover card + Core KPI & Filtering Funnel table
  - Page 2 Top: Colored one-sentence 「数据洞察」 with native Word RGBColor semantic runs
  - Chapter 1: 2x Retina light-theme embedded ECharts figures (China Battle Map, Funnel,
    Multi-Channel Signal Distribution, Industry Top 8, Composite Score Distribution)
  - Chapter 2: TAM/SAM Macro Sizing (when available), Regional/City Battleground Breakdown,
    Multi-Channel Hit Matrix & Full-Pool Tagging Summary
  - Chapter 3: Tier A (核心高优直客) Detailed Target List & Flagship Outreach Cue Table
  - Chapter 4: Tier B (潜力跟进客群) Key Candidates Table
  - Chapter 5: Peer Competitors & Channel Isolation List, Dual-Track Risk Stratification,
    and Phased Outreach Roadmap
  - Bottom Appendices: strictly 「附录一：口径与边界」 & 「附录二：指标口径与专业术语注释」
    (ZERO hygiene section, ZERO MCP / Skill / internal DSL leaks)
"""

from __future__ import annotations

import argparse
import copy
import io
import json
import re
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import docx
from docx.enum.table import WD_ALIGN_VERTICAL, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Cm, Pt, RGBColor

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from common import (  # noqa: E402
    CHINA_GEO_PATH,
    COMPOSITE_MODE_LABELS,
    ECHARTS_BUNDLE,
    EXPORT_MODE_LABELS,
    FILTER_ROLE_LABELS,
    STRATEGY_TIER_LABELS,
    TAG_EXEC_MODE_LABELS,
    format_derived_pct,
    format_filter_group,
    humanize_signal_text,
    sanitize_slug,
    scrub_public_copy,
)
from follow_up_scope import (  # noqa: E402
    EVIDENCE_BOUNDARY,
    analyze_follow_up_scope,
    follow_up_copy,
    follow_up_status,
    has_profile_review,
    has_public_evidence,
    refresh_follow_up_summary,
)
from render_report import (  # noqa: E402
    _PM_HL_RE,
    _build_battle_map_spec,
    _build_pm_data_insights,
    _format_scale_cap,
    _fuse_pm_sentence,
    _group_label_map,
    _load_china_geo,
    _localize_group_list,
    _merged_filter_tags,
)
from static_charts import _render_svg_batch  # noqa: E402

# --------------------------------------------------------------------------- #
# Institutional Palette & Typography Constants
# --------------------------------------------------------------------------- #

_COVER_HEX = "0F2744"
_GOLD_HEX = "E2C17A"
_NAVY_HEX = "0F3A6E"
_SUB_HEX = "1E5A9C"
_ZEBRA_HEX = "F4F8FD"
_CARD_BG_HEX = "F8FAFC"
_INK_HEX = "0F172A"
_SLATE_HEX = "334155"
_MUTED_HEX = "64748B"
_ACCENT_HEX = "0284C7"
_OK_HEX = "047857"
_WARN_HEX = "B45309"
_RISK_HEX = "B91C1C"

_FONT_CN = "微软雅黑"

_INSIGHT_RUN_COLORS: dict[str, tuple[RGBColor, bool]] = {
    "logic": (RGBColor(0x0F, 0x3A, 0x6E), True),
    "num": (RGBColor(0x1D, 0x4E, 0xD8), True),
    "ent": (RGBColor(0x31, 0x2E, 0x81), True),
    "pos": (RGBColor(0x04, 0x78, 0x57), True),
    "risk": (RGBColor(0xB9, 0x1C, 0x1C), True),
    "opp": (RGBColor(0x03, 0x69, 0xA1), True),
    "plain": (RGBColor(0x1E, 0x29, 0x3B), False),
}

_TONE_BORDER: dict[str, tuple[str, str]] = {
    "positive": (_OK_HEX, "ECFDF5"),
    "opportunity": (_ACCENT_HEX, "F0F9FF"),
    "warn": (_WARN_HEX, "FFFBEB"),
    "risk": (_RISK_HEX, "FEF2F2"),
    "info": (_NAVY_HEX, "F4F8FD"),
}

_PROSPECT_GLOSSARY: list[tuple[str, str]] = [
    (
        "目标市场池规模（TAM / SAM）",
        "依据目标地域、国标行业及核心业务关键词在公开企业数据库中命中的在营主体总量，用于衡量区域细分赛道的可触达市场天花板与下轮扩采空间。",
    ),
    (
        "多维商机信号共振",
        "评分参考主营业务、历史采购、近期扩产或招聘、资质或专利、官网及参展记录等。符合至少两类条件的企业优先核实。",
    ),
    (
        "客户分层（A 级核心高优 vs B 级潜力培育）",
        "结合商业角色与业务信号分档。A 级优先跟进，先安排 P0，再安排 P1。B 级常规培育，联系前核实主营与应用场景。",
    ),
    (
        "同业竞品与渠道隔离机制",
        "通过同业特征排噪规则与商业角色分类，将同业设备/方案竞争对手及未定向开发的贸易代理主体自动剥离至独立隔离清单，防止销售团队在首轮直客外联中误触竞品。",
    ),
    (
        "高筛集合全池打标",
        "面向中大规模候选企业池，通过多组高筛交集条件批量核验并标注高新技术企业、专精特新、ISO9001 认证、上市状态、A 级纳税、外贸备案、专利门槛及人员规模/注册资本分档，在严控单企明细核查成本的同时实现全池精准分层。",
    ),
    (
        "近期与历史风险核查",
        "分别统计当前存续、近 12 个月新增及历史已结事项。当前失信、限制高消费、仍在列的经营异常及新增执行记录优先复核，历史已结或已移出记录单列。",
    ),
    (
        "公开动态核验分列口径",
        "针对头部重点客户检索到的官网产线动态、扩产公告与投建新闻，均严格与结构化工商数据分列呈现，并附原始可核验来源链接及观测日期，确保业务研判可追溯。",
    ),
    (
        "客观事实与合规边界",
        "本报告所有企业画像、资质标签、招投标与招聘动态均源于公开客观商业记录，仅用于辅助 B2B 客户筛选与首通切入准备，不构成对任何企业已确认采购意向或成交概率的承诺与预测。",
    ),
]

_WORD_EXTRA_SUBS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"[；;]\s*命中实测白名单字段[：:][^。；;]*"), ""),
    (re.compile(r"\s*[（(][0-9a-f]{24}[）)]", re.I), ""),
    (re.compile(r"同步交付可分配跟进的\s*B2B\s*目标客户拓展清单\s*Excel[。.]?"), "同步交付交互式区域分布看板、Word 专项分析报告与结构化客户数据。"),
    (re.compile(r"完整跟进台账见配套\s*Excel"), "全量明细支持在交互式看板按条件实时筛选与导出"),
    (re.compile(r"\b(?:anchor_weighted|weighted_overlap|anchor_intersection|filter_tagged|recall_only|target_end_user|oem_odm_manufacturer|channel_distributor|competitor_peer)\b"), "结构化分层"),
    (re.compile(r"\bDSL\b[：:]?"), "筛选规则"),
    (re.compile(r"数据问题发现以及处理方式"), "口径核验说明"),
    (re.compile(r"待\s*AI\s*复核"), "结构化初筛"),
)


# --------------------------------------------------------------------------- #
# Text Cleaning & Filename Helpers
# --------------------------------------------------------------------------- #

def _clean_text(
    val: Any,
    *,
    gmap: Mapping[str, str] | None = None,
    default: str = "-",
    max_len: int | None = None,
) -> str:
    if val in (None, "", [], {}):
        return default
    if isinstance(val, (list, tuple)):
        raw = "、".join(str(x).strip() for x in val if x not in (None, "", [], {}))
    else:
        raw = str(val)
    txt = humanize_signal_text(raw, custom_map=dict(gmap) if gmap else None)
    txt = scrub_public_copy(txt)
    for pat, repl in _WORD_EXTRA_SUBS:
        txt = pat.sub(repl, txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    if not txt:
        return default
    if max_len and len(txt) > max_len:
        from docx_report_kit import _fit_complete_clauses

        txt = _fit_complete_clauses(txt, max_chars=max(max_len, 160), end_period=False)
    return txt


def _clean_cover_title(report: Mapping[str, Any]) -> str:
    """Return a polished, never mid-word-truncated Chinese title for the Word cover."""
    raw_title = str(report.get("title") or "").strip()
    subj = report.get("subject") if isinstance(report.get("subject"), Mapping) else {}
    biz = str(subj.get("enterprise") or subj.get("matchKeyword") or "").strip()
    # Detect old compose_report 28-char slice truncation (e.g. "...提供精密检")
    if raw_title.startswith("B2B 目标客户拓展分析报告：") and biz and len(biz) > 28:
        tail = raw_title.split("：", 1)[1].strip()
        if biz.startswith(tail) and len(tail) < len(biz):
            # Extract clean target-customer clause before "提供" when natural
            if "提供" in biz:
                pre = biz.split("提供", 1)[0].strip()
                pre = re.sub(r"^(?:面向|为)", "", pre).strip()
                if len(pre) >= 6:
                    return f"{pre} · 目标客户挖掘与拓展专报"
            return f"B2B 目标客户拓展专报：{__import__('docx_report_kit')._fit_complete_clauses(biz, max_chars=48, end_period=False)}"
    return _clean_text(raw_title or biz or "B2B 目标客户挖掘与拓展专报")


def default_docx_filename(report: Mapping[str, Any]) -> str:
    """Deterministic clean Chinese filename: 潜在客户挖掘与拓展专报_<精简主题>.docx."""
    raw_title = str(report.get("title") or "").strip()
    subj = report.get("subject") if isinstance(report.get("subject"), Mapping) else {}
    biz = str(subj.get("enterprise") or subj.get("matchKeyword") or "").strip()
    base = raw_title or biz or "目标客群"

    for pref in (
        "B2B 目标客户拓展分析报告：",
        "B2B目标客户拓展分析报告：",
        "目标客户拓展分析报告：",
        "潜在客户挖掘分析报告：",
        "潜在客户挖掘与拓展专报：",
    ):
        if base.startswith(pref):
            base = base[len(pref) :].strip()
    # If truncated vs full subject, use the full subject before extracting target segment
    if biz and biz.startswith(base) and len(base) < len(biz):
        base = biz
    if "提供" in base:
        left = base.split("提供", 1)[0].strip()
        if len(left) >= 4:
            base = left
    base = re.sub(r"^(?:面向|为|针对)", "", base).strip()
    for suf in ("目标客户拓展分析报告", "拓展分析报告", "潜在客户挖掘报告", "分析报告", "专报", "报告"):
        if base.endswith(suf) and len(base) > len(suf) + 2:
            base = base[: -len(suf)].strip()
    base = _clean_text(base, default="目标客群")
    slug = sanitize_slug(base, fallback="目标客群")[:28].strip("_")
    return f"潜在客户挖掘与拓展专报_{slug}.docx"


def _fmt_int(val: Any) -> str:
    if val is None or val == "" or val == "-":
        return "-"
    try:
        return f"{int(val):,}"
    except (TypeError, ValueError):
        return _clean_text(val)


def _fmt_score(val: Any) -> str:
    if val is None or val == "" or val == "-":
        return "-"
    try:
        f = float(val)
        return f"{f:.1f}" if abs(f - round(f)) > 1e-6 else f"{int(round(f))}.0"
    except (TypeError, ValueError):
        return str(val)


# --------------------------------------------------------------------------- #
# python-docx Low-Level Styling Helpers
# --------------------------------------------------------------------------- #

def _set_shading(cell: Any, fill_hex: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    for old in tc_pr.findall(qn("w:shd")):
        tc_pr.remove(old)
    shd = parse_xml(f'<w:shd {nsdecls("w")} w:val="clear" w:color="auto" w:fill="{fill_hex}"/>')
    tc_pr.append(shd)


def _set_margins(cell: Any, *, top: int = 65, bottom: int = 65, left: int = 90, right: int = 90) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    for old in tc_pr.findall(qn("w:tcMar")):
        tc_pr.remove(old)
    tc_mar = OxmlElement("w:tcMar")
    for side, val in (("top", top), ("left", left), ("bottom", bottom), ("right", right)):
        n = OxmlElement(f"w:{side}")
        n.set(qn("w:w"), str(val))
        n.set(qn("w:type"), "dxa")
        tc_mar.append(n)
    tc_pr.append(tc_mar)


def _set_table_borders(table: Any, border_hex: str = "CBD5E1") -> None:
    tbl_pr = table._tbl.tblPr
    for old in tbl_pr.findall(qn("w:tblBorders")):
        tbl_pr.remove(old)
    bdr = parse_xml(
        f'<w:tblBorders {nsdecls("w")}>'
        f'<w:top w:val="single" w:sz="8" w:space="0" w:color="{_NAVY_HEX}"/>'
        '<w:left w:val="none"/>'
        f'<w:bottom w:val="single" w:sz="8" w:space="0" w:color="{_NAVY_HEX}"/>'
        '<w:right w:val="none"/>'
        f'<w:insideH w:val="single" w:sz="4" w:space="0" w:color="{border_hex}"/>'
        f'<w:insideV w:val="single" w:sz="4" w:space="0" w:color="{border_hex}"/>'
        "</w:tblBorders>"
    )
    tbl_pr.append(bdr)


def _style_run(
    run: Any,
    *,
    size: float = 9.0,
    bold: bool = False,
    color: str | RGBColor = _INK_HEX,
) -> None:
    run.font.name = _FONT_CN
    r_pr = run._r.get_or_add_rPr()
    r_fonts = r_pr.find(qn("w:rFonts"))
    if r_fonts is None:
        r_fonts = OxmlElement("w:rFonts")
        r_pr.insert(0, r_fonts)
    for attr in ("ascii", "hAnsi", "eastAsia", "cs"):
        r_fonts.set(qn(f"w:{attr}"), _FONT_CN)
    run.font.size = Pt(size)
    run.bold = bold
    if isinstance(color, RGBColor):
        run.font.color.rgb = color
    else:
        run.font.color.rgb = RGBColor.from_string(color)


def _add_page_number_field(paragraph: Any, field_name: str) -> None:
    run = paragraph.add_run()
    _style_run(run, size=8.0, color=_MUTED_HEX)
    fld_begin = parse_xml(f'<w:fldChar {nsdecls("w")} w:fldCharType="begin"/>')
    instr = parse_xml(f'<w:instrText {nsdecls("w")} xml:space="preserve"> {field_name} </w:instrText>')
    fld_sep = parse_xml(f'<w:fldChar {nsdecls("w")} w:fldCharType="separate"/>')
    fld_end = parse_xml(f'<w:fldChar {nsdecls("w")} w:fldCharType="end"/>')
    run._r.append(fld_begin)
    run._r.append(instr)
    run._r.append(fld_sep)
    run._r.append(fld_end)


def _init_a4_doc(header_title: str) -> docx.Document:
    doc = docx.Document()
    sec0 = doc.sections[0]
    sec0.page_width = Cm(21.0)
    sec0.page_height = Cm(29.7)
    sec0.top_margin = Cm(1.8)
    sec0.bottom_margin = Cm(1.8)
    sec0.left_margin = Cm(1.9)
    sec0.right_margin = Cm(1.9)
    sec0.different_first_page_header_footer = True

    # Running Header (pages 2+)
    p_h = sec0.header.paragraphs[0]
    p_h.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    _style_run(p_h.add_run(f"{__import__('docx_report_kit')._compact_subject_display(header_title, max_chars=36)} · 潜在客户挖掘与拓展专报"), size=8.0, color=_MUTED_HEX)
    p_h._p.get_or_add_pPr().append(
        parse_xml(f'<w:pBdr {nsdecls("w")}><w:bottom w:val="single" w:sz="4" w:space="2" w:color="CBD5E1"/></w:pBdr>')
    )

    # Running Footer (pages 2+)
    p_f = sec0.footer.paragraphs[0]
    p_f.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    _style_run(p_f.add_run("B2B 目标客户拓展决策专报（公开客观数据核验）   ｜   第 "), size=8.0, color=_MUTED_HEX)
    _add_page_number_field(p_f, "PAGE")
    _style_run(p_f.add_run(" / "), size=8.0, color=_MUTED_HEX)
    _add_page_number_field(p_f, "NUMPAGES")
    _style_run(p_f.add_run(" 页"), size=8.0, color=_MUTED_HEX)

    return doc


def _add_section_heading(doc: docx.Document, title: str, subtitle: str = "") -> None:
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(11)
    p.paragraph_format.space_after = Pt(3)
    p.paragraph_format.keep_with_next = True
    _style_run(p.add_run(title), size=12.0, bold=True, color=_NAVY_HEX)
    p._p.get_or_add_pPr().append(
        parse_xml(f'<w:pBdr {nsdecls("w")}><w:bottom w:val="single" w:sz="8" w:space="3" w:color="{_NAVY_HEX}"/></w:pBdr>')
    )
    if subtitle:
        sp = doc.add_paragraph()
        sp.paragraph_format.space_before = Pt(0)
        sp.paragraph_format.space_after = Pt(5)
        sp.paragraph_format.keep_with_next = True
        _style_run(sp.add_run(subtitle), size=8.5, color=_MUTED_HEX)


def _add_sub_heading(doc: docx.Document, title: str, note: str = "") -> None:
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(7)
    p.paragraph_format.space_after = Pt(3)
    p.paragraph_format.keep_with_next = True
    _style_run(p.add_run(title), size=10.0, bold=True, color=_SUB_HEX)
    if note:
        _style_run(p.add_run(f"   {note}"), size=8.3, color=_MUTED_HEX)


def _add_styled_table(
    doc: docx.Document,
    headers: Sequence[str],
    rows: Sequence[Sequence[Any]],
    widths_cm: Sequence[float],
    *,
    bold_first_col: bool = True,
    font_size: float = 8.2,
    gmap: Mapping[str, str] | None = None,
) -> None:
    if not rows:
        return
    tbl = doc.add_table(rows=1 + len(rows), cols=len(headers))
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    tbl.autofit = False
    _set_table_borders(tbl)

    hdr_row = tbl.rows[0]
    hdr_pr = hdr_row._tr.get_or_add_trPr()
    hdr_pr.append(OxmlElement("w:tblHeader"))
    hdr_pr.append(OxmlElement("w:cantSplit"))
    for i, h in enumerate(headers):
        c = hdr_row.cells[i]
        c.width = Cm(widths_cm[i])
        _set_shading(c, _NAVY_HEX)
        _set_margins(c, top=70, bottom=70, left=75, right=75)
        c.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        p = c.paragraphs[0]
        p.paragraph_format.space_after = Pt(0)
        _style_run(p.add_run(str(h)), size=8.5, bold=True, color="FFFFFF")

    for r_i, r_vals in enumerate(rows):
        row = tbl.rows[r_i + 1]
        row._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
        bg = _ZEBRA_HEX if r_i % 2 == 1 else "FFFFFF"
        for c_i, val in enumerate(r_vals):
            c = row.cells[c_i]
            c.width = Cm(widths_cm[c_i])
            _set_shading(c, bg)
            _set_margins(c, top=52, bottom=52, left=75, right=75)
            c.vertical_alignment = WD_ALIGN_VERTICAL.TOP
            p = c.paragraphs[0]
            p.paragraph_format.space_after = Pt(0)
            p.paragraph_format.line_spacing = 1.18
            txt = _clean_text(val, gmap=gmap)
            _style_run(
                p.add_run(txt),
                size=font_size,
                bold=(bold_first_col and c_i == 0),
                color=_INK_HEX if txt != "-" else _MUTED_HEX,
            )

    sp = doc.add_paragraph()
    sp.paragraph_format.space_before = Pt(0)
    sp.paragraph_format.space_after = Pt(4)


def _add_figure_block(doc: docx.Document, caption: str, png_bytes: bytes, *, width_cm: float = 15.8) -> None:
    tbl = doc.add_table(rows=2, cols=1)
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    tbl.autofit = False
    _set_table_borders(tbl)

    r0 = tbl.rows[0]
    r0._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
    c0 = r0.cells[0]
    c0.width = Cm(17.2)
    _set_shading(c0, _CARD_BG_HEX)
    _set_margins(c0, top=55, bottom=55, left=105, right=105)
    p0 = c0.paragraphs[0]
    p0.paragraph_format.space_after = Pt(0)
    p0.paragraph_format.keep_with_next = True
    _style_run(p0.add_run(caption), size=9.0, bold=True, color=_NAVY_HEX)

    r1 = tbl.rows[1]
    r1._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
    c1 = r1.cells[0]
    c1.width = Cm(17.2)
    _set_shading(c1, "FFFFFF")
    _set_margins(c1, top=70, bottom=70, left=65, right=65)
    p1 = c1.paragraphs[0]
    p1.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p1.paragraph_format.space_after = Pt(0)
    p1.add_run().add_picture(io.BytesIO(png_bytes), width=Cm(width_cm))

    sp = doc.add_paragraph()
    sp.paragraph_format.space_before = Pt(0)
    sp.paragraph_format.space_after = Pt(5)


# --------------------------------------------------------------------------- #
# Light-Theme Institutional Charts -> 2x Retina PNG Rasterization
# --------------------------------------------------------------------------- #

def _build_word_chart_jobs(
    core: Mapping[str, Any],
    map_spec: Mapping[str, Any],
    gmap: Mapping[str, str],
) -> list[tuple[str, str, dict[str, Any], int, int]]:
    """Build 4-5 crisp light-theme ECharts specs tailored for white A4 Word layout."""
    jobs: list[tuple[str, str, dict[str, Any], int, int]] = []
    funnel = core.get("funnel") if isinstance(core.get("funnel"), Mapping) else {}
    dists = core.get("distributions") if isinstance(core.get("distributions"), Mapping) else {}
    core_prospects = list(core.get("core_prospects") or [])

    # 1. Light-theme China Regional Battleground Map
    if map_spec.get("beacons"):
        lm = copy.deepcopy(dict(map_spec))
        lm["theme"] = "light"
        lm["width"] = 880
        lm["height"] = 470
        # Soft institutional light-blue choropleth for active provinces
        provs = lm.get("province_regions") or []
        shades = ("#93c5fd", "#bfdbfe", "#dbeafe")
        for idx, rg in enumerate(provs):
            rg["areaColor"] = shades[min(idx, len(shades) - 1)]
            rg["borderColor"] = "#1e5a9c"
            rg["borderWidth"] = 1.3
        lm["map_theme"] = {
            "land": "#f1f5f9",
            "land_border": "#cbd5e1",
            "active_border": "#0f3a6e",
            "hover": "#93c5fd",
            "emphasis_label": "#0f172a",
            "beacon_map": {
                "#ff9224": "#d97706",
                "#d8e2ec": "#0b5ca8",
                "#ff2a3a": "#dc2626",
            },
            "beacon_ring": "#ffffff",
            "halo_fill": "rgba(11, 92, 168, 0.08)",
            "arc_color": "#0284c7",
            "beacon_text": "#0f172a",
            "beacon_bg": "rgba(255, 255, 255, 0.94)",
            "beacon_border": "#64748b",
        }
        jobs.append(("china_map", "目标客户区域分布与重点战区图谱", lm, 880, 470))

    # 2. Candidate Filtering Funnel & Tier Distribution
    if funnel.get("unique_fetched") or core_prospects:
        f_names = [
            "本批去重分析池",
            "可拓展核心潜客",
            "A 级核心高优直客",
            "B 级潜力培育客群",
            "同业与渠道隔离",
            "风险与老客过滤",
        ]
        f_vals = [
            int(funnel.get("unique_fetched") or len(core_prospects)),
            int(funnel.get("core_prospect_count") or len(core_prospects)),
            int(funnel.get("tier_a_count") or 0),
            int(funnel.get("tier_b_count") or 0),
            int(funnel.get("isolated_count") or 0),
            int(funnel.get("excluded_count") or 0),
        ]
        f_colors = ["#0f3a6e", "#0b5ca8", "#d97706", "#0284c7", "#dc2626", "#64748b"]
        jobs.append((
            "funnel_bar",
            "潜在客户筛选漏斗与分层结构（A 级 / B 级 / 隔离 / 过滤）",
            {
                "type": "bar",
                "theme": "light",
                "orient": "h",
                "names": f_names,
                "values": f_vals,
                "colors": f_colors,
                "value_unit": " 家",
                "width": 860,
                "height": 270,
            },
            860,
            270,
        ))

    # 3. Multi-Channel Signal Hit Matrix (clean localized Chinese names)
    fgroups = dists.get("filter_groups") or []
    channels = dists.get("channels") or []
    ch_src = fgroups if len(fgroups) >= 2 else channels
    if ch_src:
        c_names = [format_filter_group(x.get("name"), short=True, custom_map=dict(gmap)) for x in ch_src[:8]]
        c_vals = [int(x.get("count") or 0) for x in ch_src[:8]]
        c_palette = ["#0f3a6e", "#0b5ca8", "#0284c7", "#0891b2", "#059669", "#d97706", "#6366f1", "#64748b"]
        h_ch = max(220, min(310, len(c_names) * 38 + 56))
        jobs.append((
            "channel_matrix",
            "多维商机信号与获客通道命中分布",
            {
                "type": "bar",
                "theme": "light",
                "orient": "h",
                "names": c_names,
                "values": c_vals,
                "colors": [c_palette[i % len(c_palette)] for i in range(len(c_names))],
                "value_unit": " 家",
                "width": 860,
                "height": h_ch,
            },
            860,
            h_ch,
        ))

    # 4. Core Prospects Score Distribution (vertical bar)
    scores: list[float] = []
    for c in core_prospects:
        try:
            if c.get("composite_score") not in (None, "", "-"):
                scores.append(float(c["composite_score"]))
        except (TypeError, ValueError):
            pass
    if scores:
        max_sc = max(scores)
        if max_sc > 6.0:
            bins = [
                ("≥ 8.0 分", lambda s: s >= 8.0, "#0f3a6e"),
                ("6.0–7.9 分（高匹配）", lambda s: 6.0 <= s < 8.0, "#0b5ca8"),
                ("4.0–5.9 分（中高匹配）", lambda s: 4.0 <= s < 6.0, "#0284c7"),
                ("2.0–3.9 分（标准匹配）", lambda s: 2.0 <= s < 4.0, "#059669"),
                ("< 2.0 分（基础覆盖）", lambda s: s < 2.0, "#64748b"),
            ]
        else:
            bins = [
                ("≥ 4.0 分", lambda s: s >= 4.0, "#d97706"),
                ("2.5–3.9 分（较强匹配）", lambda s: 2.5 <= s < 4.0, "#0f3a6e"),
                ("2.0–2.4 分（标准匹配）", lambda s: 2.0 <= s < 2.5, "#0b5ca8"),
                ("1.5–1.9 分（潜力线索）", lambda s: 1.5 <= s < 2.0, "#0284c7"),
                ("< 1.5 分（待深挖）", lambda s: s < 1.5, "#64748b"),
            ]
        b_names = [lbl for lbl, _, _ in bins]
        b_vals = [sum(1 for s in scores if fn(s)) for _, fn, _ in bins]
        b_cols = [col for _, _, col in bins]
        jobs.append((
            "score_dist",
            "核心潜客综合匹配分值区间分布",
            {
                "type": "bar",
                "theme": "light",
                "orient": "v",
                "names": b_names,
                "values": b_vals,
                "colors": b_cols,
                "value_unit": " 家",
                "width": 860,
                "height": 270,
            },
            860,
            270,
        ))

    # 5. Core Prospects Industry Breakdown (Top 8) OR Commercial Role Donut
    industries = dists.get("industries") or []
    if len(industries) >= 2:
        i_names = [_clean_text(x.get("name"), max_len=18) for x in industries[:8]]
        i_vals = [int(x.get("count") or 0) for x in industries[:8]]
        h_ind = max(230, min(310, len(i_names) * 34 + 54))
        jobs.append((
            "industry_top",
            "核心潜在客户国标行业 Top 分布",
            {
                "type": "bar",
                "theme": "light",
                "orient": "h",
                "names": i_names,
                "values": i_vals,
                "colors": ["#0f3a6e", "#0b5ca8", "#0284c7", "#0891b2", "#059669", "#d97706", "#7c3aed", "#64748b"][: len(i_names)],
                "value_unit": " 家",
                "width": 860,
                "height": h_ind,
            },
            860,
            h_ind,
        ))

    return jobs


def _rasterize_svgs_png(items: Sequence[tuple[str, str, int]]) -> dict[str, bytes]:
    """Rasterize SVGs to crisp 2x Retina PNGs via cross-platform multi-tier engine."""
    if not items:
        return {}
    from docx_report_kit import rasterize_svgs_cross_platform

    return rasterize_svgs_cross_platform(items)


# --------------------------------------------------------------------------- #
# Section Builders
# --------------------------------------------------------------------------- #

def _add_cover_and_kpi_page(
    doc: docx.Document,
    report: Mapping[str, Any],
    core: Mapping[str, Any],
    *,
    cover_title: str,
    gmap: Mapping[str, str],
) -> None:
    subj = report.get("subject") if isinstance(report.get("subject"), Mapping) else {}
    ds = report.get("data_source") if isinstance(report.get("data_source"), Mapping) else {}
    funnel = core.get("funnel") if isinstance(core.get("funnel"), Mapping) else {}
    brief = core.get("targeting_brief") if isinstance(core.get("targeting_brief"), Mapping) else {}

    biz = _clean_text(brief.get("user_business") or subj.get("enterprise") or cover_title, gmap=gmap)
    regions_txt = "、".join(str(x).replace(",", "/") for x in (brief.get("regions") or [])) or "全国目标区域"
    inds_txt = "、".join(str(x) for x in (brief.get("industries") or [])) or "核心细分目标行业"
    gen_date = str(ds.get("generated_at") or "")[:10] or "-"
    tier_cn = STRATEGY_TIER_LABELS.get(str(core.get("selected_tier") or "balanced"), "均衡覆盖")
    comp_cn = COMPOSITE_MODE_LABELS.get(str(core.get("composite_mode") or "weighted_overlap"), "多维信号加权精选")
    exp_cn = EXPORT_MODE_LABELS.get(str(funnel.get("export_mode") or "sampled"), "重点分层抽样")

    pool_total = funnel.get("pool_total")
    uniq = int(funnel.get("unique_fetched") or 0)
    core_cnt = int(funnel.get("core_prospect_count") or 0)
    tier_a = int(funnel.get("tier_a_count") or 0)
    tier_b = int(funnel.get("tier_b_count") or 0)
    iso_cnt = int(funnel.get("isolated_count") or 0)
    excl_cnt = int(funnel.get("excluded_count") or 0)
    multi_hit = int(funnel.get("multi_group_hit_count") or 0)
    enriched_cnt = int(funnel.get("enriched_count") or 0)
    ft_cnt = int(funnel.get("filter_tagged_count") or 0)
    scope = core["follow_up_scope"]

    # Deep Navy Executive Cover Block (#0F2744)
    cov_tbl = doc.add_table(rows=1, cols=1)
    cov_tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    cov_tbl.autofit = False
    cov_cell = cov_tbl.rows[0].cells[0]
    cov_cell.width = Cm(17.2)
    _set_shading(cov_cell, _COVER_HEX)
    _set_margins(cov_cell, top=460, bottom=440, left=320, right=320)

    p_tag = cov_cell.paragraphs[0]
    p_tag.paragraph_format.space_after = Pt(10)
    _style_run(p_tag.add_run("B2B 潜在客户挖掘与精准拓展 · 专项决策报告"), size=10.5, bold=True, color=_GOLD_HEX)

    p_title = cov_cell.add_paragraph()
    p_title.paragraph_format.space_after = Pt(8)
    t_sz = 18.5 if len(cover_title) > 22 else 22.0
    _style_run(p_title.add_run(cover_title), size=t_sz, bold=True, color="FFFFFF")

    p_sub = cov_cell.add_paragraph()
    p_sub.paragraph_format.space_after = Pt(16)
    _style_run(
        p_sub.add_run("目标市场容量摸底 × 多维商机信号交叉分层 × A/B 级客群作战清单 × 同业隔离与双轨风控"),
        size=10.0,
        color="BFDBFE",
    )

    meta_lines = [
        f"拓展业务方向：{biz}",
        f"覆盖区域与行业：{regions_txt}  ｜  {inds_txt}",
        f"筛选池与分层概览：目标市场池 {_fmt_int(pool_total)} 家 · 纳入分析 {uniq:,} 家 · 核心潜客 {core_cnt:,} 家（A 级 {tier_a:,} / B 级 {tier_b:,}）· 隔离/过滤 {iso_cnt + excl_cnt:,} 家",
        f"策略口径：{tier_cn} / {exp_cn} / {comp_cn}   ｜   报告日期：{gen_date}",
    ]
    for ml in meta_lines:
        pm = cov_cell.add_paragraph()
        pm.paragraph_format.space_after = Pt(3)
        _style_run(pm.add_run(_clean_text(ml, gmap=gmap)), size=8.8, color="CBD5E1")

    sp = doc.add_paragraph()
    sp.paragraph_format.space_before = Pt(4)
    sp.paragraph_format.space_after = Pt(4)

    # Table 1: Core KPI & Filtering Funnel Overview Table
    _add_sub_heading(doc, "核心量化指标与筛选漏斗总览", "涵盖目标池容量、候选分档及核验覆盖度")
    rem_num = funnel.get("unfetched_remainder")
    rem_note = "已实现目标池全量覆盖（待扩采余量 0 家）" if rem_num == 0 else (f"本次筛查条件下尚有约 {_fmt_int(rem_num)} 家待采集" if isinstance(rem_num, int) else "待采集数量未记录")
    kpi_rows = [
        ["目标市场池规模", f"{_fmt_int(pool_total)} 家", "100% 基准池", "目标区域与行业生态在营主体全量匹配基数"],
        ["本批纳入分析主体", f"{uniq:,} 家", format_derived_pct(uniq, pool_total) if isinstance(pool_total, int) and pool_total > 0 else "—", rem_note],
        ["筛后直客候选", f"{core_cnt:,} 家", f"占分析池约 {format_derived_pct(core_cnt, uniq)}", "在本次排查范围内已分开列示同业、渠道、老客和有风险标记的主体"],
        ["A 级优先跟进", f"{scope['priority_count']:,} 家", f"P0 {scope['priority_p0_count']:,} / P1 {scope['priority_p1_count']:,}", "依据候选分档安排外联顺序"],
        ["B 级常规培育客群", f"{tier_b:,} 家", f"占核心客群约 {format_derived_pct(tier_b, core_cnt)}", "主营业务符合筛选条件，建议按产品和地区分批联系"],
        ["多维商机信号强匹配", f"{multi_hit:,} 家", f"占核心客群约 {format_derived_pct(multi_hit, core_cnt)}", "同时命中 ≥2 项独立业务/扩产/招采/资质/活跃信号"],
        ["同业竞品与渠道隔离", f"{iso_cnt:,} 家", f"占分析池约 {format_derived_pct(iso_cnt, uniq)}", "自动分离潜在同行及非目标贸易主体，防范外联误触"],
        ["老客去重与风险过滤", f"{excl_cnt:,} 家", f"占分析池约 {format_derived_pct(excl_cnt, uniq)}", "自动排除已合作存量老客、重复主体及当期高危红线企业"],
        [
            "画像核验与标签覆盖",
            f"单企画像 {enriched_cnt:,} 家" + (f" / 打标 {ft_cnt:,} 家" if ft_cnt > 0 else ""),
            f"有公开动态记录 {scope['eligible_public_evidence_count']:,} 家",
            "画像与标签数包含同业及渠道隔离对象。公开动态数限于直客候选。",
        ],
    ]
    _add_styled_table(
        doc,
        ["核心量化维度", "统计结果", "占比 / 结构", "口径说明与业务意义"],
        kpi_rows,
        [3.7, 3.0, 3.3, 7.2],
        gmap=gmap,
    )
    doc.add_page_break()


def _add_colored_data_insights(
    doc: docx.Document,
    report: Mapping[str, Any],
    core: Mapping[str, Any],
    gmap: Mapping[str, str],
) -> int:
    """Render unified executive-grade 2-tier 「数据洞察」 cards at top of Page 2."""
    from report_layout_flow import render_docx_data_insights_section

    items = _build_pm_data_insights(report, core, gmap)
    if not items:
        return 0

    prepared: list[dict[str, str]] = []
    for i, it in enumerate(items):
        prepared.append({
            "index": str(it.get("index") or f"{i + 1:02d}"),
            "topic": _clean_text(it.get("topic"), gmap=gmap),
            "tag": _clean_text(it.get("tag"), gmap=gmap),
            "tone": str(it.get("tone") or "info"),
            "sentence": _clean_text(_fuse_pm_sentence(it["evidence"], it["conclusion"], i), gmap=gmap),
        })

    def _pm_tokenize(sent: str) -> list[tuple[str, str]]:
        toks: list[tuple[str, str]] = []
        pos = 0
        for m in _PM_HL_RE.finditer(sent):
            if m.start() > pos:
                toks.append(("plain", sent[pos : m.start()]))
            k = m.lastgroup or "plain"
            t = m.group(0)
            if k == "logic" and t and t[0] in "，,；;":
                toks.append(("plain", t[0]))
                toks.append(("logic", t[1:]))
            else:
                toks.append((k, t))
            pos = m.end()
        if pos < len(sent):
            toks.append(("plain", sent[pos:]))
        return toks

    render_docx_data_insights_section(
        doc,
        prepared,
        tokenizer=_pm_tokenize,
        subtitle="",
        content_width_cm=17.2,
    )
    return len(prepared)


def _add_charts_chapter(
    doc: docx.Document,
    core: Mapping[str, Any],
    map_spec: Mapping[str, Any],
    gmap: Mapping[str, str],
    *,
    vendor_path: Path | None = None,
    china_geo_path: Path | None = None,
) -> int:
    jobs_meta = _build_word_chart_jobs(core, map_spec, gmap)
    if not jobs_meta:
        return 0
    vendor = Path(vendor_path) if vendor_path else ECHARTS_BUNDLE
    geo_path = Path(china_geo_path) if china_geo_path else CHINA_GEO_PATH
    batch_jobs = [{"spec": spec, "width": w, "height": h} for _k, _title, spec, w, h in jobs_meta]
    svgs, _ = _render_svg_batch(batch_jobs, vendor, geo_path)
    png_map = _rasterize_svgs_png([(jobs_meta[i][0], svgs[i], jobs_meta[i][3]) for i in range(len(jobs_meta))])
    if not png_map:
        return 0

    _add_section_heading(
        doc,
        "一、目标客群空间分布与多维结构可视化图谱",
        "高分辨率离线渲染图谱，直观呈现区域战区分布、筛选漏斗、多通道命中强度与综合评分结构",
    )
    embedded = 0
    for idx, (k, title, _spec, _w, _h) in enumerate(jobs_meta, start=1):
        png = png_map.get(k)
        if png:
            _add_figure_block(doc, f"图 {idx}：{title}", png, width_cm=15.6)
            embedded += 1
    return embedded


def _add_regional_and_channel_chapter(
    doc: docx.Document,
    core: Mapping[str, Any],
    map_meta: Mapping[str, Any],
    resolved_by_id: Mapping[str, tuple[str, str, list[float] | None]],
    core_prospects: Sequence[Mapping[str, Any]],
    gmap: Mapping[str, str],
) -> None:
    _add_section_heading(
        doc,
        "二、区域战区格局与多通道商机命中矩阵",
        "按省市统计候选企业，列明各筛选条件的命中情况",
    )

    sub_idx = 0
    # TAM/SAM Macro Sizing & Dedicated Multi-Channel Sourcing (when populated)
    tam_funnel = core.get("tam_funnel") or []
    sourcing_stats = core.get("sourcing_channel_stats") or []
    if tam_funnel or sourcing_stats:
        sub_idx += 1
        _add_sub_heading(doc, f"2.{sub_idx} 区域行业大盘容量摸底（TAM/SAM）与定向获客通道总览")
        ts_rows: list[list[str]] = []
        for st in tam_funnel:
            if isinstance(st, Mapping) and isinstance(st.get("total"), int):
                ts_rows.append([
                    _clean_text(st.get("tier_tag") or "TAM/SAM 容量摸底", gmap=gmap),
                    _clean_text(st.get("label"), gmap=gmap),
                    f"{int(st['total']):,} 家",
                    "容量校准",
                    _clean_text(st.get("rationale"), gmap=gmap, max_len=64),
                ])
        for sst in sourcing_stats:
            if isinstance(sst, Mapping):
                pt = f"{int(sst['pool_total']):,} 家" if isinstance(sst.get("pool_total"), int) else "-"
                ts_rows.append([
                    "定向获客通道",
                    _clean_text(sst.get("label"), gmap=gmap),
                    pt,
                    f"采样 {int(sst.get('fetched') or 0)} 家",
                    _clean_text(sst.get("purpose"), gmap=gmap, max_len=64),
                ])
        if ts_rows:
            _add_styled_table(
                doc,
                ["层级 / 类型", "通道与口径名称", "全库匹配总量", "本批覆盖", "业务用途说明"],
                ts_rows,
                [2.8, 3.6, 2.3, 2.0, 6.5],
                gmap=gmap,
            )

    # Regional / City Battleground Breakdown Table
    sub_idx += 1
    _add_sub_heading(doc, f"2.{sub_idx} 区域 / 城市重点战区客群分布矩阵", f"覆盖 {map_meta.get('province_count', 0)} 省 / {map_meta.get('city_count', 0)} 城")
    city_reps: dict[str, list[str]] = {}
    city_ht: Counter[str] = Counter()
    for c in core_prospects:
        cid = str(c.get("candidate_id") or "")
        _p, city, _ = resolved_by_id.get(cid, (c.get("province") or "-", c.get("city") or "-", None))
        city_reps.setdefault(city, [])
        nm = str(c.get("name") or "").strip()
        if nm and len(city_reps[city]) < 3 and nm not in city_reps[city]:
            city_reps[city].append(nm)
        quals = _merged_filter_tags(dict(c))
        if any("高新技术" in q or "专精特新" in q or "上市" in q for q in quals):
            city_ht[city] += 1

    city_rows: list[list[str]] = []
    for idx, cm in enumerate((map_meta.get("cities") or [])[:15], start=1):
        city = str(cm.get("city") or "-")
        prov = str(cm.get("province") or "-")
        loc = city if prov in ("", "-", city) else f"{prov} · {city}"
        reps = "、".join(city_reps.get(city) or []) or "-"
        city_rows.append([
            f"#{idx}",
            loc,
            f"{int(cm.get('total_core') or 0):,}",
            f"{int(cm.get('tier_a') or 0):,}",
            f"{int(cm.get('tier_b') or 0):,}",
            f"{int(cm.get('isolated') or 0):,}",
            f"{city_ht.get(city, 0):,}",
            reps,
        ])
    if city_rows:
        _add_styled_table(
            doc,
            ["排名", "重点战区（省/市）", "核心潜客", "A 级优先", "B 级潜力", "同业隔离", "高企/名企", "代表重点企业"],
            city_rows,
            [1.1, 2.7, 1.5, 1.4, 1.4, 1.4, 1.5, 6.2],
            gmap=gmap,
        )

    # Multi-Channel Hit Matrix
    mf_stats = core.get("multi_filter_stats") or []
    dists = core.get("distributions") if isinstance(core.get("distributions"), Mapping) else {}
    ch_dists = dists.get("channels") or []
    sub_idx += 1
    _add_sub_heading(doc, f"2.{sub_idx} 多维商机信号通道命中矩阵")
    ch_rows: list[list[str]] = []
    if mf_stats:
        for s in mf_stats:
            gid = str(s.get("group_id") or "")
            dim_cn = format_filter_group(gid, short=True, custom_map=dict(gmap))
            lbl_cn = _clean_text(s.get("label") or format_filter_group(gid, custom_map=dict(gmap)), gmap=gmap)
            role_cn = FILTER_ROLE_LABELS.get(str(s.get("role") or ""), "差集排噪")
            wt = s.get("weight")
            wt_disp = f"+{wt}" if isinstance(wt, (int, float)) and wt > 0 else (str(wt) if wt is not None else "-")
            pt = _fmt_int(s.get("pool_total")) if s.get("pool_total") is not None else "分片/异步全量"
            ft = _fmt_int(s.get("fetched"))
            ch_rows.append([dim_cn, lbl_cn, role_cn, wt_disp, pt, ft])
    if sourcing_stats:
        for sst in sourcing_stats:
            ch_rows.append([
                format_filter_group(sst.get("channel"), short=True, custom_map=dict(gmap)),
                _clean_text(sst.get("label"), gmap=gmap),
                "定向补召回",
                "专项加权",
                _fmt_int(sst.get("pool_total")),
                _fmt_int(sst.get("fetched")),
            ])
    if not ch_rows and ch_dists:
        for ch in ch_dists[:10]:
            ch_rows.append([
                format_filter_group(ch.get("name"), short=True, custom_map=dict(gmap)),
                _clean_text(ch.get("name"), gmap=gmap),
                "正向召回",
                "-",
                "-",
                _fmt_int(ch.get("count")),
            ])
    if ch_rows:
        _add_styled_table(
            doc,
            ["信号维度", "通道名称", "作用机制", "权重", "全库匹配量", "纳入分析数"],
            ch_rows,
            [2.8, 4.4, 2.2, 1.8, 3.0, 3.0],
            gmap=gmap,
        )

    # Full-Pool Tagging Summary (when tag_filter_stats populated, e.g. live_battery_vision_full)
    tag_stats = [t for t in (core.get("tag_filter_stats") or []) if int(t.get("tagged_count") or 0) > 0]
    if tag_stats:
        sub_idx += 1
        _add_sub_heading(
            doc,
            f"2.{sub_idx} 全池资质与体量分档集合打标统计",
            f"共完成 {len(tag_stats)} 项高筛集合属性标定，支撑大规模客群零盲区精细分层",
        )
        t_rows = []
        pool_base = max(1, int((core.get("funnel") or {}).get("unique_fetched") or len(core_prospects) or 1))
        for t in tag_stats[:16]:
            cnt = int(t.get("tagged_count") or 0)
            t_rows.append([
                _clean_text(t.get("label"), gmap=gmap),
                f"{cnt:,} 家",
                f"约 {format_derived_pct(cnt, pool_base)}",
                TAG_EXEC_MODE_LABELS.get(str(t.get("mode") or ""), "集合核验"),
            ])
        _add_styled_table(
            doc,
            ["资质 / 属性 / 体量标签", "全池命中企业数", "占分析池比例", "核验方式"],
            t_rows,
            [5.8, 3.2, 3.2, 5.0],
            gmap=gmap,
        )


def _add_tier_a_chapter(
    doc: docx.Document,
    core_prospects: Sequence[Mapping[str, Any]],
    resolved_by_id: Mapping[str, tuple[str, str, list[float] | None]],
    gmap: Mapping[str, str],
) -> None:
    scope, show_a = analyze_follow_up_scope({"core_prospects": core_prospects})
    _, priority, review = follow_up_copy(scope)
    _add_section_heading(
        doc, "三、A 级优先跟进名单与复核进度", priority + review,
    )
    if not show_a:
        return
    _add_sub_heading(doc, "3.1 首批优先跟进明细", scope["selection_basis"] + EVIDENCE_BOUNDARY)

    a_rows: list[list[str]] = []
    for c in show_a:
        cid = str(c.get("candidate_id") or "-")
        prov, city, _ = resolved_by_id.get(cid, (c.get("province") or "-", c.get("city") or "-", None))
        loc = city if city and city != "-" else prov
        sc_cap = _format_scale_cap(c.get("scale"), c.get("reg_capital_display"))
        ent_block = f"{_clean_text(c.get('name'), gmap=gmap)}\n{loc} · {_clean_text(c.get('industry'), gmap=gmap, max_len=14)}"
        if sc_cap != "-":
            ent_block += f"\n{sc_cap}"

        prio = str(c.get("priority") or "-")
        hits = int(c.get("matched_group_count") or len(c.get("matched_filter_groups") or []))
        score_s = _fmt_score(c.get("composite_score"))
        tier_block = f"{prio} / A 级\n{score_s} 分 · 命中 {hits} 类记录"

        raw_groups = c.get("matched_filter_groups") or c.get("recall_channels") or []
        ch_list = _localize_group_list(list(raw_groups), dict(gmap))
        ch_block = "、".join(ch_list[:4]) or "-"
        quals = _merged_filter_tags(dict(c))
        if quals:
            ch_block += f"\n标签：{'、'.join(quals[:3])}"

        reason = _clean_text(c.get("match_reason"), gmap=gmap, max_len=78)
        pain = _clean_text(c.get("scenario_pain_fit"), gmap=gmap, default="", max_len=58)
        rationale_block = f"{reason}\n{follow_up_status(c)}" + (f"\n待核实场景：{pain}" if pain and pain != "-" else "")

        dept = _clean_text(c.get("target_department"), gmap=gmap, max_len=32)
        fcq = [str(q).strip() for q in (c.get("first_call_questions") or []) if str(q).strip()]
        web_sum = _clean_text(c.get("web_intel_summary"), gmap=gmap, default="", max_len=48)
        watch = _clean_text(c.get("watchouts"), gmap=gmap, default="", max_len=46)
        outreach_parts = [f"切入部门：{dept}"]
        if fcq:
            outreach_parts.append(f"首通核实：{_clean_text(fcq[0], gmap=gmap, max_len=46)}")
        elif has_public_evidence(c):
            outreach_parts.append(f"公开动态：{web_sum}")
        if watch and watch != "-" and len(outreach_parts) < 3:
            outreach_parts.append(f"注意点：{watch}")
        outreach_block = "\n".join(outreach_parts)

        a_rows.append([cid, ent_block, tier_block, ch_block, rationale_block, outreach_block])

    _add_styled_table(
        doc,
        ["编号", "目标企业与基础体量", "分档 / 评分", "命中信号与资质", "分档依据与复核进度", "建议切入部门与首通线索"],
        a_rows,
        [1.3, 3.2, 1.7, 2.5, 4.5, 4.0],
        font_size=7.8,
        gmap=gmap,
    )

    # Keep the outreach cards within the same shortlist and show sourced cases first.
    flagship = sorted(
        show_a,
        key=lambda c: (not has_public_evidence(c), not has_profile_review(c)),
    )[:10]
    if flagship:
        _add_sub_heading(
            doc,
            "3.2 首通提问与公开动态记录",
            f"从首批名单列示 {len(flagship)} 家沟通示例，优先展示有公开动态记录或已整理画像的企业。",
        )
        f_rows: list[list[str]] = []
        for c in flagship:
            tier_tag = f"{c.get('priority') or '-'} / {c.get('tier') or 'A'} 级"
            biz_sum = _clean_text(c.get("ai_business_summary"), gmap=gmap, default="", max_len=64)
            pain_fit = _clean_text(c.get("scenario_pain_fit"), gmap=gmap, default="", max_len=56)
            card_summary_parts = [f"{_clean_text(c.get('name'), gmap=gmap)}（{tier_tag}）"]
            if biz_sum and biz_sum != "-":
                card_summary_parts.append(f"业务画像：{biz_sum}")
            if pain_fit and pain_fit != "-":
                card_summary_parts.append(f"痛点切入：{pain_fit}")
            fcq = [f"{i}. {_clean_text(q, gmap=gmap, max_len=65)}" for i, q in enumerate((c.get("first_call_questions") or [])[:2], 1)]
            web_block = "未记录公开动态"
            if has_public_evidence(c):
                web_s = _clean_text(c.get("web_intel_summary"), gmap=gmap, max_len=85)
                web_dt = str(c["web_intel_date"]).strip()
                web_block = web_s if web_s.startswith(f"[{web_dt}]") else f"[{web_dt}] {web_s}"
                web_block += f"\n来源：{str(c['web_intel_urls'][0]).strip()}"
            watch = _clean_text(c.get("watchouts"), gmap=gmap, max_len=72)
            f_rows.append([
                "\n".join(card_summary_parts),
                _clean_text(c.get("target_department"), gmap=gmap, max_len=36),
                "\n".join(fcq) or "-",
                f"{web_block}\n核实提醒：{watch}" if watch != "-" else web_block,
            ])
        _add_styled_table(
            doc,
            ["重点候选企业概况", "关键切入部门 / 角色", "初次联系需核实的问题", "公开动态与跟进注意点"],
            f_rows,
            [4.4, 2.4, 5.2, 5.2],
            font_size=7.8,
            gmap=gmap,
        )


def _add_tier_b_chapter(
    doc: docx.Document,
    core_prospects: Sequence[Mapping[str, Any]],
    resolved_by_id: Mapping[str, tuple[str, str, list[float] | None]],
    gmap: Mapping[str, str],
) -> None:
    tier_b = [c for c in core_prospects if str(c.get("tier") or "").upper() != "A"]
    if not tier_b:
        return
    total_core = len(core_prospects)
    total_a = total_core - len(tier_b)
    total_b = len(tier_b)
    # Include ALL Tier B accounts when total roster <= 50 so every target account matches HTML 100%
    b_limit = total_b if total_core <= 50 else max(25, 50 - total_a)
    show_b = tier_b[:b_limit]
    if total_b <= len(show_b):
        sub_note = (
            f"共筛选 B 级潜力培育客群 {total_b:,} 家，本表完整列示全部 {len(show_b)} 家用于二波常规培育与分片跟进"
        )
    else:
        sub_note = (
            f"全池共筛选 B 级潜力培育客群 {total_b:,} 家（总目标客户 {total_core:,} 家），"
            f"本表列示综合排序居前的代表性 Top {len(show_b)} 家用于二波常规培育与分片跟进（全量明细见交互看板与结构化数据）"
        )
    _add_section_heading(doc, "四、B 级潜力跟进客群重点名录", sub_note)

    b_rows: list[list[str]] = []
    for c in show_b:
        cid = str(c.get("candidate_id") or "-")
        prov, city, _ = resolved_by_id.get(cid, (c.get("province") or "-", c.get("city") or "-", None))
        loc = city if city and city != "-" else prov
        hits = int(c.get("matched_group_count") or len(c.get("matched_filter_groups") or []))
        score_s = _fmt_score(c.get("composite_score"))
        role_cn = _clean_text(c.get("commercial_role_cn"), gmap=gmap, max_len=14)
        sc_cap = _format_scale_cap(c.get("scale"), c.get("reg_capital_display"))
        reason = _clean_text(c.get("match_reason"), gmap=gmap, max_len=66)
        dept = _clean_text(c.get("target_department"), gmap=gmap, default="", max_len=28)
        detail_txt = f"[{role_cn}] {reason}" + (f"\n建议切入：{dept}" if dept and dept != "-" else "")
        b_rows.append([
            cid,
            _clean_text(c.get("name"), gmap=gmap),
            loc,
            _clean_text(c.get("industry"), gmap=gmap, max_len=16),
            sc_cap,
            f"{hits} 维 / {score_s} 分",
            detail_txt,
        ])

    _add_styled_table(
        doc,
        ["编号", "企业名称", "所在城市", "所属行业", "规模 / 注册资本", "信号 / 评分", "商业角色、切入部门与培育要点"],
        b_rows,
        [1.3, 3.3, 1.5, 2.2, 2.2, 1.7, 5.0],
        font_size=7.7,
        gmap=gmap,
    )


def _add_isolation_risk_and_roadmap_chapter(
    doc: docx.Document,
    report: Mapping[str, Any],
    core: Mapping[str, Any],
    isolated: Sequence[Mapping[str, Any]],
    resolved_by_id: Mapping[str, tuple[str, str, list[float] | None]],
    gmap: Mapping[str, str],
) -> None:
    _add_section_heading(
        doc,
        "五、同行、渠道商与风险记录核查",
        "分离同业竞品防范误触，严格切分当期坏账红线与历史已结记录，明确分波次外联节奏",
    )

    # Peer Competitors & Channel Isolation List
    sub5 = 1
    _add_sub_heading(doc, f"5.{sub5} 同业竞品与渠道隔离名单（共 {len(isolated):,} 家）", "已与终端直客跟进表分离")
    if isolated:
        iso_rows: list[list[str]] = []
        for c in isolated[:30]:
            cid = str(c.get("candidate_id") or "-")
            prov, city, _ = resolved_by_id.get(cid, (c.get("province") or "-", c.get("city") or "-", None))
            loc = f"{prov}/{city}" if (prov not in ("", "-") and city not in ("", "-") and prov != city) else (city or prov or "-")
            iso_rows.append([
                cid,
                _clean_text(c.get("commercial_role_cn"), gmap=gmap),
                _clean_text(c.get("name"), gmap=gmap),
                loc,
                _clean_text(c.get("match_reason"), gmap=gmap, max_len=90),
            ])
        _add_styled_table(
            doc,
            ["编号", "隔离角色", "企业名称", "所在区域", "隔离依据与防范说明"],
            iso_rows,
            [1.4, 2.4, 3.8, 2.4, 7.2],
            font_size=8.0,
            gmap=gmap,
        )
    else:
        _add_styled_table(
            doc,
            ["隔离核查项", "检出数量", "核验结论与说明"],
            [[
                "同业竞品与非目标渠道主体隔离",
                "0 家",
                "本批候选池经商业角色分类与排噪规则校验，未检出需额外隔离的同业竞品主体（显式定向检索的区域渠道商已归入可拓展客户清单）。",
            ]],
            [4.0, 2.2, 11.0],
            gmap=gmap,
        )

    # Dual-Track Risk Stratification & Excluded Records
    rs = core.get("risk_stratification_summary") if isinstance(core.get("risk_stratification_summary"), Mapping) else {}
    excluded = list(core.get("excluded_records") or [])
    if int(rs.get("checked_count") or 0) > 0:
        sub5 += 1
        cutoff = str(rs.get("cutoff_date") or "近12个月")
        _add_sub_heading(
            doc,
            f"5.{sub5} 重点客户风险核查",
            f"切分窗口：{cutoff} ｜ 已核验 {int(rs['checked_count'])} 家 · 分别记录当前和历史事项",
        )
        r_sum_rows = [
            ["当前高危红线（已拦截剔除）", f"{int(rs.get('redline_excluded_count') or 0)} 家", "当前失信、限高、仍在列经营异常或近 12 个月新增被执行，自动移出跟进表防范坏账"],
            ["当前/近 12 月一般关注（保留跟进）", f"{int(rs.get('current_watch_count') or 0)} 家", "近 12 个月存在一般涉诉或公告记录，保留拓展资格但提示首通做好账期与预付款核验"],
            ["仅存历史已结/已移出风险（保护保留）", f"{int(rs.get('historical_only_preserved_count') or 0)} 家", "12 个月前已结束的事项或已移出经营异常记录"],
            ["当前及历史双清洁（直接放行）", f"{int(rs.get('clean_count') or 0)} 家", "公开涉诉与经营异常维度均无风险记录，可加速商机推进"],
        ]
        _add_styled_table(
            doc,
            ["风险时效分层", "企业数量", "风控处置规则与商业含义"],
            r_sum_rows,
            [4.8, 2.2, 10.2],
            gmap=gmap,
        )
        audit_rows = rs.get("audit_rows") or []
        if audit_rows:
            a_tbl = [
                [
                    _clean_text(r.get("candidate_id"), gmap=gmap),
                    _clean_text(r.get("name"), gmap=gmap),
                    _clean_text(r.get("risk_tier_cn"), gmap=gmap),
                    _clean_text(r.get("current_summary"), gmap=gmap, max_len=54),
                    _clean_text(r.get("historical_summary"), gmap=gmap, max_len=54),
                    _clean_text(r.get("disposition"), gmap=gmap, max_len=36),
                ]
                for r in audit_rows[:30]
            ]
            _add_styled_table(
                doc,
                ["编号", "企业名称", "风险时效分层", "当前存续 / 近 12 月风险", "12 月前历史 / 已移出风险", "处置结果"],
                a_tbl,
                [1.3, 3.2, 2.7, 3.6, 3.6, 2.8],
                font_size=7.7,
                gmap=gmap,
            )
    elif excluded:
        sub5 += 1
        _add_sub_heading(doc, f"5.{sub5} 存量排重与风险排除记录（共 {len(excluded):,} 家）")
        ex_rows = [
            [
                _clean_text(e.get("name"), gmap=gmap),
                _clean_text(e.get("exclude_category"), gmap=gmap),
                _clean_text(e.get("exclude_reason"), gmap=gmap, max_len=95),
            ]
            for e in excluded[:15]
        ]
        _add_styled_table(
            doc,
            ["排除企业名称", "排除类别", "排除依据说明"],
            ex_rows,
            [4.4, 3.6, 9.2],
            font_size=8.0,
            gmap=gmap,
        )

    # Phased Outreach Roadmap
    insights = [it for it in (report.get("insights") or []) if isinstance(it, Mapping)]
    if insights:
        sub5 += 1
        _add_sub_heading(doc, f"5.{sub5} 分阶段拓客推进建议与执行路线")
        road_rows = [
            [
                _clean_text(it.get("feature"), gmap=gmap, max_len=28),
                _clean_text(it.get("evidence"), gmap=gmap, max_len=78),
                _clean_text(it.get("interpretation"), gmap=gmap, max_len=115),
            ]
            for it in insights[:7]
        ]
        _add_styled_table(
            doc,
            ["策略维度 / 推进波次", "客观数据依据", "建议执行动作"],
            road_rows,
            [3.6, 5.4, 8.2],
            font_size=8.1,
            gmap=gmap,
        )


def _add_bottom_appendices(
    doc: docx.Document,
    report: Mapping[str, Any],
    core: Mapping[str, Any],
    gmap: Mapping[str, str],
) -> None:
    caliber = report.get("caliber") if isinstance(report.get("caliber"), Mapping) else {}
    ds = report.get("data_source") if isinstance(report.get("data_source"), Mapping) else {}
    qr = ds.get("quality_report") if isinstance(ds.get("quality_report"), Mapping) else {}
    strategy = core.get("active_strategy") if isinstance(core.get("active_strategy"), Mapping) else {}

    # 附录一：口径与边界 (strictly NO 数据问题发现以及处理方式, ZERO MCP/Skill/DSL leaks)
    _add_section_heading(
        doc,
        "附录一：口径与边界",
        "明确本次潜在客户筛选的数据覆盖范围、多通道交叉规则与客观合规使用边界",
    )
    prods_clean: list[str] = []
    for p in caliber.get("products") or []:
        pc = _clean_text(p, gmap=gmap)
        if pc and pc != "-" and pc not in prods_clean:
            prods_clean.append(pc)
    rule_parts = [
        _clean_text(caliber.get("match_type"), gmap=gmap),
        _clean_text(strategy.get("human_summary"), gmap=gmap),
    ]
    rules_txt = "；".join(x for x in rule_parts if x and x != "-") or "-"

    cal_rows = [
        ["数据范围", _clean_text(caliber.get("data_scope"), gmap=gmap)],
        ["筛选规则与多通道说明", rules_txt],
        ["数据参考维度", "、".join(prods_clean) if prods_clean else "公开企业工商照面、经营标签、招投标与活跃信号数据库"],
        ["章节覆盖完整度", f"{qr.get('populated_sections', 0)}/{qr.get('total_sections', 0)} 核心维度（{qr.get('coverage_pct', 0)}%）"],
        ["合规与使用边界", _clean_text(caliber.get("limit"), gmap=gmap)],
    ]
    _add_styled_table(
        doc,
        ["口径项", "详细说明"],
        cal_rows,
        [3.8, 13.4],
        font_size=8.2,
        gmap=gmap,
    )

    # 附录二：指标口径与专业术语注释
    _add_section_heading(
        doc,
        "附录二：指标口径与专业术语注释",
        "市场规模、跟进分级和风险核查的统计口径",
    )
    _add_styled_table(
        doc,
        ["专业术语 / 指标", "口径定义与业务解读"],
        [[t, d] for t, d in _PROSPECT_GLOSSARY],
        [4.5, 12.7],
        font_size=8.1,
        gmap=gmap,
    )


# --------------------------------------------------------------------------- #
# Public Entrypoint & CLI
# --------------------------------------------------------------------------- #

def build_prospect_docx(
    report: Mapping[str, Any],
    output_path: Path | None = None,
    *,
    vendor_path: Path | None = None,
    china_geo_path: Path | None = None,
) -> Path:
    """Build the institutional V3 Word (.docx) report from a prospect-mining report JSON dict."""
    report = refresh_follow_up_summary(report)
    core = report["core_analysis"]
    gmap = _group_label_map(dict(core))
    geo_db = _load_china_geo(china_geo_path)
    map_spec, map_meta, resolved_by_id = _build_battle_map_spec(dict(core), geo_db)

    core_prospects = list(core.get("core_prospects") or [])
    isolated = list(core.get("isolated_peers_channels") or [])

    cover_title = _clean_cover_title(report)
    doc = _init_a4_doc(cover_title)

    # Page 1: Navy Cover + Core KPI & Funnel Overview Table
    _add_cover_and_kpi_page(doc, report, core, cover_title=cover_title, gmap=gmap)

    # Page 2 Top: Colored One-Sentence 「数据洞察」
    _add_colored_data_insights(doc, report, core, gmap)

    # Chapter 1: 2x Retina High-DPI Visual Charts
    _add_charts_chapter(
        doc,
        core,
        map_spec,
        gmap,
        vendor_path=vendor_path,
        china_geo_path=china_geo_path,
    )

    # Chapter 2: Regional/City Battleground & Multi-Channel Hit Matrix
    _add_regional_and_channel_chapter(doc, core, map_meta, resolved_by_id, core_prospects, gmap)

    # Chapter 3: Tier A Detailed Target List & Outreach Action Plan
    _add_tier_a_chapter(doc, core_prospects, resolved_by_id, gmap)

    # Chapter 4: Tier B Key Candidates
    _add_tier_b_chapter(doc, core_prospects, resolved_by_id, gmap)

    # Chapter 5: Peer Competitors & Channel Isolation + Dual-Track Risk + Phased Roadmap
    _add_isolation_risk_and_roadmap_chapter(doc, report, core, isolated, resolved_by_id, gmap)

    # Bottom Appendices: 附录一：口径与边界 + 附录二：指标口径与专业术语注释
    _add_bottom_appendices(doc, report, core, gmap)

    # Upgrade entire Word report to B2B Enterprise Flagship standard (pure full-page Royal Sapphire cover,
    # Page-2 overview with rescued Funnel matrix, 3-col TOC, framed 3x1 chart exhibit cards with 图表解读, Sapphire-and-Gold tables)
    from docx_report_kit import upgrade_docx_to_b2b_flagship
    from report_layout_flow import audit_docx_quality, normalize_docx_typography

    target = Path(output_path) if output_path else Path(default_docx_filename(report))
    target = target.expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)

    upgrade_docx_to_b2b_flagship(
        doc,
        report if isinstance(report, Mapping) else None,
        docx_path=target,
        extra_meta={
            "en_eyebrow": "PROSPECT MINING & MARKET EXPANSION  ·  EXECUTIVE REPORT",
            "cover_tag": "B2B 潜在客户挖掘与精准拓展 · 专项决策报告",
            "main_title": _clean_cover_title(report),
            "sub_title": "候选企业规模、跟进分级和联系安排",
            "pillars": "市场容量摸底 | 多维商机分层 | 同业隔离与双轨风控",
            "has_xlsx": False,
            "has_html": True,
        },
    )

    # Normalize OOXML typography across docDefaults, styles, theme, fontTable, body, tables, headers & footers
    normalize_docx_typography(doc, font_name=_FONT_CN)

    doc.save(str(target))
    gate = audit_docx_quality(target, has_xlsx=False, has_html=True, payload=report)
    if not gate.get("ok"):
        raise RuntimeError("潜在客户挖掘 Word 质量门禁未通过：" + "；".join(gate.get("errors") or []))
    return target


def _normalize_prospect_docx_typography(doc: Any, font_name: str = "微软雅黑") -> None:
    """Lock OOXML docDefaults, styles, theme, fontTable, and all runs to uniform Simplified Chinese sans-serif."""
    import xml.etree.ElementTree as _ET
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    theme_attrs = (qn("w:asciiTheme"), qn("w:eastAsiaTheme"), qn("w:hAnsiTheme"), qn("w:cstheme"))
    mono_names = ("menlo", "consolas", "courier new", "sf mono", "monaco", "dejavu sans mono")

    def _patch_rf(rpr_el, *, preserve_mono: bool = True) -> None:
        rf = rpr_el.find(qn("w:rFonts"))
        if rf is None:
            rf = OxmlElement("w:rFonts")
            rstyle = rpr_el.find(qn("w:rStyle"))
            if rstyle is not None:
                rstyle.addnext(rf)
            else:
                rpr_el.insert(0, rf)
        for ta in theme_attrs:
            if ta in rf.attrib:
                del rf.attrib[ta]
        cur_ascii = (rf.attrib.get(qn("w:ascii")) or "").strip()
        keep_mono = preserve_mono and cur_ascii.lower() in mono_names
        rf.set(qn("w:ascii"), cur_ascii if keep_mono else font_name)
        rf.set(qn("w:hAnsi"), cur_ascii if keep_mono else font_name)
        rf.set(qn("w:eastAsia"), font_name)
        rf.set(qn("w:cs"), font_name)
        rf.set(qn("w:hint"), "eastAsia")

    def _patch_lang(rpr_el, *, force_create: bool = False) -> None:
        lg = rpr_el.find(qn("w:lang"))
        if lg is None:
            if not force_create:
                return
            lg = OxmlElement("w:lang")
            rpr_el.append(lg)
        lg.set(qn("w:val"), "en-US")
        lg.set(qn("w:eastAsia"), "zh-CN")
        if qn("w:bidi") not in lg.attrib:
            lg.set(qn("w:bidi"), "ar-SA")

    styles_el = getattr(getattr(doc, "styles", None), "element", None)
    if styles_el is not None:
        dd = styles_el.find(qn("w:docDefaults"))
        if dd is None:
            dd = OxmlElement("w:docDefaults")
            styles_el.insert(0, dd)
        rpr_def = dd.find(qn("w:rPrDefault"))
        if rpr_def is None:
            rpr_def = OxmlElement("w:rPrDefault")
            dd.insert(0, rpr_def)
        rpr = rpr_def.find(qn("w:rPr"))
        if rpr is None:
            rpr = OxmlElement("w:rPr")
            rpr_def.append(rpr)
        _patch_rf(rpr, preserve_mono=False)
        _patch_lang(rpr, force_create=True)
        for st in styles_el.findall(qn("w:style")):
            sid = st.attrib.get(qn("w:styleId")) or ""
            srpr = st.find(qn("w:rPr"))
            if sid in ("Normal", "Heading1", "Heading2", "Heading3", "Header", "Footer"):
                if srpr is None:
                    srpr = OxmlElement("w:rPr")
                    st.append(srpr)
                _patch_rf(srpr, preserve_mono=False)
                _patch_lang(srpr, force_create=True)
            elif srpr is not None:
                if srpr.find(qn("w:rFonts")) is not None:
                    _patch_rf(srpr, preserve_mono=True)
                _patch_lang(srpr, force_create=False)

    try:
        A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
        W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
        for rel in doc.part.rels.values():
            rt = (rel.reltype or "").lower()
            if "theme" in rt and getattr(rel.target_part, "_blob", None):
                troot = _ET.fromstring(rel.target_part._blob)
                for tag_name in ("majorFont", "minorFont"):
                    for fn_el in troot.iter(f"{{{A_NS}}}{tag_name}"):
                        for sub in ("latin", "ea"):
                            el = fn_el.find(f"{{{A_NS}}}{sub}")
                            if el is not None:
                                el.set("typeface", font_name)
                        for f_el in fn_el.findall(f"{{{A_NS}}}font"):
                            if f_el.attrib.get("script") in ("Hans", "Hant", "Jpan", "Hang"):
                                f_el.set("typeface", font_name)
                rel.target_part._blob = _ET.tostring(troot, encoding="utf-8", xml_declaration=True)
            elif "fonttable" in rt and getattr(rel.target_part, "_blob", None):
                froot = _ET.fromstring(rel.target_part._blob)
                if font_name not in {el.attrib.get(f"{{{W_NS}}}name") for el in froot.findall(f"{{{W_NS}}}font")}:
                    fe = _ET.SubElement(froot, f"{{{W_NS}}}font", {f"{{{W_NS}}}name": font_name})
                    _ET.SubElement(fe, f"{{{W_NS}}}panose1", {f"{{{W_NS}}}val": "020B0503020204020204"})
                    _ET.SubElement(fe, f"{{{W_NS}}}charset", {f"{{{W_NS}}}val": "86"})
                    _ET.SubElement(fe, f"{{{W_NS}}}family", {f"{{{W_NS}}}val": "swiss"})
                    _ET.SubElement(fe, f"{{{W_NS}}}pitch", {f"{{{W_NS}}}val": "variable"})
                    _ET.SubElement(fe, f"{{{W_NS}}}sig", {
                        f"{{{W_NS}}}usb0": "80000287", f"{{{W_NS}}}usb1": "2ACF3C50",
                        f"{{{W_NS}}}usb2": "00000016", f"{{{W_NS}}}usb3": "00000000",
                        f"{{{W_NS}}}csb0": "0004001F", f"{{{W_NS}}}csb1": "00000000",
                    })
                    rel.target_part._blob = _ET.tostring(froot, encoding="utf-8", xml_declaration=True)
    except Exception:
        pass

    roots = [doc.element.body]
    for sec in doc.sections:
        for hf in (sec.header, sec.footer, sec.first_page_header, sec.first_page_footer):
            if hf is not None and not hf.is_linked_to_previous:
                roots.append(hf._element)
    for root_el in roots:
        for r in root_el.iter(qn("w:r")):
            if r.find(qn("w:t")) is None and r.find(qn("w:fldChar")) is None and r.find(qn("w:instrText")) is None:
                continue
            rpr = r.find(qn("w:rPr"))
            if rpr is None:
                rpr = OxmlElement("w:rPr")
                r.insert(0, rpr)
            _patch_rf(rpr, preserve_mono=True)
            _patch_lang(rpr, force_create=False)
            sz_el = rpr.find(qn("w:sz"))
            if sz_el is not None and sz_el.attrib.get(qn("w:val")):
                szcs = rpr.find(qn("w:szCs"))
                if szcs is None:
                    szcs = OxmlElement("w:szCs")
                    sz_el.addnext(szcs)
                szcs.set(qn("w:val"), sz_el.attrib[qn("w:val")])
            b_el = rpr.find(qn("w:b"))
            if b_el is not None:
                bcs = rpr.find(qn("w:bCs"))
                if bcs is None:
                    bcs = OxmlElement("w:bCs")
                    b_el.addnext(bcs)
                b_val = b_el.attrib.get(qn("w:val"))
                if b_val is not None:
                    bcs.set(qn("w:val"), b_val)
                elif qn("w:val") in bcs.attrib:
                    del bcs.attrib[qn("w:val")]


def main() -> None:
    parser = argparse.ArgumentParser(description="将潜在客户挖掘 report.json 编译为机构级 Word (.docx) 专项决策报告")
    parser.add_argument("input_json", type=Path, help="已生成的 report.json 路径")
    parser.add_argument("--output", "-o", type=Path, default=None, help="Word (.docx) 输出路径（默认同目录自动中文命名）")
    args = parser.parse_args()

    if not args.input_json.is_file():
        raise SystemExit(f"找不到报告 JSON：{args.input_json}")
    report = json.loads(args.input_json.read_text(encoding="utf-8-sig"))
    out_path = args.output or (args.input_json.parent / default_docx_filename(report))
    saved = build_prospect_docx(report, out_path)
    print(json.dumps({"ok": True, "docx": str(saved)}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
