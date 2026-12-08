#!/usr/bin/env python3
"""Shared utilities, route registry, and exact ratio formatting for prospect-mining-skill."""

from __future__ import annotations

import hashlib
import json
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
ASSETS_DIR = ROOT / "assets"
ROUTES_PATH = ASSETS_DIR / "product-routes.json"
CHINA_GEO_PATH = ASSETS_DIR / "china-geo.json"
HUD_GEO_PATH = ASSETS_DIR / "asia-hud-geo.json"
VENDOR_DIR = ASSETS_DIR / "vendor"
ECHARTS_BUNDLE = VENDOR_DIR / "echarts.min.js"
OUTPUT_ROOT = ROOT / "output"


class SkillError(RuntimeError):
    """Domain error with a safe, user-facing message (never contains secrets)."""

    code = "skill_error"

    def __init__(self, message: str, *, code: str | None = None):
        super().__init__(message)
        if code:
            self.code = code


def _load_route_catalog() -> dict[str, Any]:
    if not ROUTES_PATH.is_file():
        raise SkillError("缺少产品路由定义 assets/product-routes.json。")
    data = json.loads(ROUTES_PATH.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("routes"), dict):
        raise SkillError("assets/product-routes.json 格式无效。")
    return data


_CATALOG = _load_route_catalog()
QUERY_CONTRACT: str = str(_CATALOG.get("query_contract") or "v1")
ROUTES: dict[str, dict[str, Any]] = _CATALOG["routes"]
ALLOW_FIELDS: frozenset[str] = frozenset(_CATALOG.get("allow_fields") or [])
TOOL_TO_PRODUCT: dict[str, str] = {
    route["tool_name"]: pid for pid, route in ROUTES.items()
}


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value: Any) -> str:
    """Stable SHA-256 hex digest for canonical JSON payloads."""
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def sanitize_slug(value: str, fallback: str = "run") -> str:
    cleaned = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", (value or "").strip()).strip("_")
    return cleaned[:48] or fallback


def ensure_output_path(path: Path | None, default_rel: str) -> Path:
    """Ensure generated artifacts stay under skill output/ unless explicitly overridden safely."""
    target = path.expanduser().resolve() if path else (OUTPUT_ROOT / default_rel).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    return target


# ==============================================================================
# B2B 商业展示口径映射（避免内部参数/工程字段直接暴露于交付文档）
# ==============================================================================
STRATEGY_TIER_LABELS: dict[str, str] = {
    "precision": "精准聚焦",
    "balanced": "均衡覆盖",
    "broad": "广域拓面",
}

COMPOSITE_MODE_LABELS: dict[str, str] = {
    "weighted_overlap": "多维信号加权精选",
    "anchor_weighted": "主画像全量覆盖 + 多维信号分层",
    "anchor_intersection": "主画像强交叉验证",
    "intersection": "多维强信号交集",
    "union": "多通道联合拓面",
}

EXPORT_MODE_LABELS: dict[str, str] = {
    "export_all": "全量客户导出",
    "sampled": "重点分层抽样",
}

SEMANTIC_STATUS_LABELS: dict[str, str] = {
    "reviewed": "全量已完成重点客户画像核查",
    "partial": "头部重点客户已完成重点客户画像核查与跟进建议",
    "pending": "已完成结构化商机初筛",
}

ROLE_CN_LABELS: dict[str, str] = {
    "target_end_user": "目标终端客户",
    "oem_odm_manufacturer": "代工/制造配套",
    "channel_distributor": "渠道/经销/代理",
    "competitor_peer": "疑似同行/竞品",
    "trading_shell_or_irrelevant": "商贸空壳/不相关",
}

FILTER_GROUP_LABELS: dict[str, str] = {
    "G1_core_scene": "核心行业与主营业务",
    "G2_bidding_buyer": "历史招标采购甲方",
    "G3_hiring_expansion": "近期扩产与岗位招聘",
    "G4_tech_cert_patent": "资质专利与技术门槛",
    "G5_digital_fair": "官网自述与展商活跃",
    "G_neg_peer_diff": "疑似同行/竞品排噪",
    "T_high_tech": "高新技术企业",
    "T_tech_sme": "科技型中小企业",
    "T_iso9001": "ISO9001认证",
    "T_listed": "上市企业",
    "T_tax_a": "A级纳税",
    "T_export": "外贸/海关备案",
    "T_financed": "已获融资",
    "T_patent_5plus": "专利≥5件",
    "T_manufacturer": "生产制造型",
    "T_to_b": "ToB企业",
    "T_scale_large": "大型企业(规模分档)",
    "T_scale_medium": "中型企业(规模分档)",
    "T_scale_small": "小型企业(规模分档)",
    "T_scale_micro": "微型企业(规模分档)",
    "T_cap_100m": "注册资本≥1亿元",
    "T_cap_50m": "注册资本5000万-1亿元",
    "T_cap_10m": "注册资本1000万-5000万元",
    "T_cap_lt10m": "注册资本1000万元以下",
    "downstream_products": "产业链下游产品拓展",
    "downstream_enterprises": "产业链下游直推",
    "search_by_product": "主营产品反查",
    "search_by_job": "关键岗位招聘反查",
    "search_bidding": "招投标采购反查",
    "search_by_patent": "核心专利技术反查",
    "search_by_certificate": "行业资质证书反查",
}

FILTER_GROUP_SHORT_LABELS: dict[str, str] = {
    "G1_core_scene": "核心行业主营",
    "G2_bidding_buyer": "招标采购甲方",
    "G3_hiring_expansion": "扩产岗位招聘",
    "G4_tech_cert_patent": "资质专利门槛",
    "G5_digital_fair": "官网展商活跃",
    "G_neg_peer_diff": "同业差集排噪",
    "T_high_tech": "高新技术企业",
    "T_tech_sme": "科技型中小企业",
    "T_iso9001": "ISO9001认证",
    "T_listed": "上市企业",
    "T_tax_a": "A级纳税",
    "T_export": "外贸/海关备案",
    "T_financed": "已获融资",
    "T_patent_5plus": "专利≥5件",
    "T_manufacturer": "生产制造型",
    "T_to_b": "ToB企业",
    "T_scale_large": "大型企业",
    "T_scale_medium": "中型企业",
    "T_scale_small": "小型企业",
    "T_scale_micro": "微型企业",
    "T_cap_100m": "注册资本≥1亿元",
    "T_cap_50m": "注册资本5000万-1亿元",
    "T_cap_10m": "注册资本1000万-5000万元",
    "T_cap_lt10m": "注册资本1000万元以下",
    "downstream_products": "下游产品拓展",
    "downstream_enterprises": "下游潜客直推",
    "search_by_product": "产品词反查",
    "search_by_job": "岗位招聘反查",
    "search_bidding": "招投标反查",
    "search_by_patent": "专利技术反查",
    "search_by_certificate": "资质证书反查",
}

FILTER_ROLE_LABELS: dict[str, str] = {
    "positive": "正向召回",
    "exclude_diff": "差集排噪",
    "tag": "集合打标",
}

ENRICH_LEVEL_LABELS: dict[str, str] = {
    "standard": "深度画像",
    "deep": "全景深度画像",
    "light": "轻量画像",
    "base_only": "工商照面核验",
    "filter_tagged": "高筛集合打标",
    "recall_only": "基础名录覆盖",
    "none": "基础名录覆盖",
}

TAG_EXEC_MODE_LABELS: dict[str, str] = {
    "inherited": "零调用继承",
    "empty_skip": "空集快跳",
    "full_pool_shortcut": "全池短接",
    "sync_paged": "同步翻页",
    "sharded_sync": "互斥分片拉取",
    "async_export": "异步任务导出",
}

MCP_SERVER_LABELS: dict[str, str] = {
    "prospect-mining-mcp-server": "旷湖潜在客户挖掘数据服务",
}


def format_role_list(roles: list[str] | tuple[str, ...] | None) -> str:
    items = [ROLE_CN_LABELS.get(str(r), str(r)) for r in (roles or []) if str(r).strip()]
    return "、".join(items) if items else ROLE_CN_LABELS["target_end_user"]


def format_filter_group(
    code: Any,
    *,
    short: bool = False,
    custom_map: dict[str, str] | None = None,
) -> str:
    """Convert internal signal/channel codes (e.g., G1_core_scene, AUX_*) to readable Chinese labels."""
    raw = str(code or "").strip()
    if not raw or raw == "-":
        return "-"
    cleaned = raw
    for prefix in ("高筛条件组:", "高筛条件组：", "AUX_"):
        if cleaned.startswith(prefix):
            cleaned = cleaned[len(prefix):].strip()
    if short and cleaned in FILTER_GROUP_SHORT_LABELS:
        return FILTER_GROUP_SHORT_LABELS[cleaned]
    if custom_map and cleaned in custom_map and str(custom_map[cleaned]).strip():
        lbl = str(custom_map[cleaned]).strip()
        return lbl[:-1] if (short and lbl.endswith("组") and len(lbl) > 4) else lbl
    if cleaned in FILTER_GROUP_LABELS:
        return FILTER_GROUP_LABELS[cleaned]
    m_custom = re.match(r"^G_custom_(\d+)$", cleaned)
    if m_custom:
        return f"自定义信号组 {m_custom.group(1)}"
    m_tcustom = re.match(r"^T_custom_(\d+)$", cleaned)
    if m_tcustom:
        return f"自定义标签组 {m_tcustom.group(1)}"
    return cleaned


def humanize_signal_text(text: Any, *, custom_map: dict[str, str] | None = None) -> str:
    """Replace embedded internal signal/tier codes inside user-facing text with clean Chinese labels."""
    s = str(text or "")
    if not s or s == "-":
        return s or "-"
    replacements: dict[str, str] = {}
    all_keys = set(FILTER_GROUP_LABELS.keys()) | set(custom_map.keys() if custom_map else ())
    for key in all_keys:
        cn = format_filter_group(key, custom_map=custom_map)
        replacements[f"高筛条件组:{key}"] = f"信号通道：{cn}"
        replacements[f"AUX_{key}"] = cn
        replacements[key] = cn
    replacements.update({
        "precision 档": "精准聚焦档",
        "balanced 档": "均衡覆盖档",
        "broad 档": "广域拓面档",
        "公开联网检索（Web Search）": "公开联网动态核验",
    })
    for src in sorted(replacements.keys(), key=len, reverse=True):
        if src in s:
            s = s.replace(src, replacements[src])
    s = re.sub(r"\bT_custom_(\d+)\b", r"自定义标签组 \1", s)
    s = re.sub(r"\bG_custom_(\d+)\b", r"自定义信号组 \1", s)
    return scrub_public_copy(s)


_PUBLIC_COPY_SUBS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"prospect-mining-mcp-server", re.I), "旷湖潜在客户挖掘数据服务"),
    (re.compile(r"[a-z0-9_-]+-mcp-server", re.I), "公开企业数据服务"),
    (re.compile(r"MCP\s*服务", re.I), "数据服务"),
    (re.compile(r"跨\s*MCP", re.I), "跨业务域"),
    (re.compile(r"单\s*MCP", re.I), "单业务域"),
    (re.compile(r"(?<![A-Za-z0-9_])MCP(?![A-Za-z0-9_])", re.I), "企业数据服务"),
    (re.compile(r"立体作战大屏"), "交互筛选看板"),
    (re.compile(r"作战大屏"), "交互筛选看板"),
    (re.compile(r"拓展作战图谱"), "拓展分析报告"),
    (re.compile(r"作战图谱"), "分析报告"),
    (re.compile(r"拓展拓展"), "拓展"),
    (re.compile(r"作战地图"), "分布地图"),
    (re.compile(r"作战台账"), "跟进台账"),
)


def scrub_public_copy(text: Any) -> str:
    """Scrub internal protocol/MCP jargon from business-facing deliverables."""
    if text is None:
        return ""
    out = str(text)
    if not out:
        return ""
    for pattern, repl in _PUBLIC_COPY_SUBS:
        out = pattern.sub(lambda _m, r=repl: r, out)
    return out


_HL_TOKEN_RE = re.compile(
    r"(?P<tag>A级优先攻坚|A级-强证据优先攻坚|A级重点攻坚|A级|B级潜力培育|B级-画像契合潜力培育|B级|P0-立即推进|P0|P1-重点跟进|P1|核心可拓客户|核心潜客|终端直客|整线配套伙伴|头部核心客户|标杆客户|重点客户)"
    r"|(?P<risk>同业竞品|疑似同行|渠道隔离|风险老客|异常/吊销|需隔离|严禁|禁止|高风险|失信|经营异常|误触竞品)"
    r"|(?P<up>全量覆盖|高度集中|交叉强匹配|强证据|高契合|扩产信号|活跃扩产|优先攻坚|优先推进|高意向|多维信号交叉|核心战区|重点集群)"
    r"|(?P<warn>待核实|待扩采|未采集余量|部分覆盖|潜力培育|边界|局限|需核实|潜在障碍|暂缓|基础名录|仅作线索)"
    r"|(?P<act>建议优先|优先切入|首轮重点|分层推进|重点跟进|首通破冰|建议切入|定向补充|按需深挖|优先对接|建议先)"
    r"|(?P<kw>工业视觉|视觉质检|动力电池|锂电池|高新技术企业|专精特新|招投标|招聘扩产|专利技术|产业链|多高筛|注册资本|决策部门|商业角色)"
    r"|(?P<num>(?<![A-Za-z0-9_])\d[\d,]*(?:\.\d+)?(?:\s*(?:[%％]|家|组|省|城|项|件|条|个|次|人|年|亿元|万元|倍|分|维|轮))(?![A-Za-z0-9_]))"
)
_HTML_TAG_SPLIT_RE = re.compile(r"(<[^>]+>)")


def highlight_conclusion_html(escaped_html: str) -> str:
    """Apply 7-class semantic conclusion highlighting to already-escaped HTML."""
    if not escaped_html:
        return ""
    parts = _HTML_TAG_SPLIT_RE.split(escaped_html)
    out: list[str] = []
    for part in parts:
        if not part:
            continue
        if part.startswith("<") and part.endswith(">"):
            out.append(part)
            continue
        out.append(
            _HL_TOKEN_RE.sub(
                lambda m: f'<span class="hl-{m.lastgroup}">{m.group(0)}</span>',
                part,
            )
        )
    return "".join(out)


# ==============================================================================
# 数值与比例纪律（严格遵循 AGENTS.md：保留接口原始精度，禁止固定小数位补零/四舍五入）
# ==============================================================================
def _decimal_to_plain(dec: Decimal) -> str:
    if dec == 0:
        return "0"
    normalized = dec.normalize()
    text = format(normalized, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def source_ratio_percent(value: Any) -> float | None:
    """Parse upstream ratio (e.g., '12.3400%', 0.1234, 12.34) into numeric percentage value for charts only."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            dec = Decimal(str(value))
        except InvalidOperation:
            return None
        if not dec.is_finite():
            return None
        return float(dec)
    if isinstance(value, str):
        raw = value.strip()
        if not raw or raw in {"-", "--", "null", "None"}:
            return None
        has_pct = raw.endswith("%")
        num_str = raw[:-1].strip() if has_pct else raw
        try:
            dec = Decimal(num_str)
        except InvalidOperation:
            return None
        if not dec.is_finite():
            return None
        return float(dec)
    return None


def format_source_ratio(value: Any) -> str:
    """Format upstream ratio preserving exact source precision; 0 -> '0%', missing -> '-'."""
    if value is None or isinstance(value, bool):
        return "-"
    if isinstance(value, str):
        raw = value.strip()
        if not raw or raw in {"-", "--", "null", "None"}:
            return "-"
        if raw.endswith("%"):
            num_str = raw[:-1].strip()
            try:
                dec = Decimal(num_str)
            except InvalidOperation:
                return "-"
            if not dec.is_finite():
                return "-"
            if dec == 0:
                return "0%"
            return raw
        try:
            dec = Decimal(raw)
        except InvalidOperation:
            return "-"
        if not dec.is_finite():
            return "-"
        return f"{_decimal_to_plain(dec)}%"
    if isinstance(value, (int, float)):
        try:
            dec = Decimal(str(value))
        except InvalidOperation:
            return "-"
        if not dec.is_finite():
            return "-"
        return f"{_decimal_to_plain(dec)}%"
    return "-"


def format_derived_pct(numerator: int | float, denominator: int | float) -> str:
    """Format derived ratio (coverage, share, conversion) explicitly marked as derived/approx when needed."""
    if not denominator or denominator <= 0:
        return "-"
    if numerator == 0:
        return "0%"
    pct = (Decimal(str(numerator)) * Decimal("100")) / Decimal(str(denominator))
    rounded = pct.quantize(Decimal("0.1"))
    return f"{_decimal_to_plain(rounded)}%"
