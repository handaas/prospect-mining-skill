#!/usr/bin/env python3
"""Render prospect-mining report JSON into an offline Big-Screen Tactical War-Room HTML & Markdown."""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from common import (  # noqa: E402
    CHINA_GEO_PATH,
    COMPOSITE_MODE_LABELS,
    ECHARTS_BUNDLE,
    FILTER_ROLE_LABELS,
    HUD_GEO_PATH,
    MCP_SERVER_LABELS,
    STRATEGY_TIER_LABELS,
    TAG_EXEC_MODE_LABELS,
    SkillError,
    format_filter_group,
    highlight_conclusion_html,
    humanize_signal_text,
    scrub_public_copy,
)
from follow_up_scope import (  # noqa: E402
    EVIDENCE_BOUNDARY,
    analyze_follow_up_scope,
    follow_up_copy,
    follow_up_status,
    refresh_follow_up_summary,
)
from hud_map_js import HUD_MAP_JS  # noqa: E402
from static_charts import embed_static_charts  # noqa: E402


_CAP_NUM_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*(亿|万)?")


def _extract_capital_wan(rec: dict[str, Any]) -> float | None:
    """Normalize registered capital strictly into 万元 for range filtering (display strings remain untouched)."""
    disp = str(rec.get("reg_capital_display") or "").replace(",", "").replace("，", "").strip()
    if disp and disp not in {"-", "--", "null", "None"}:
        m = _CAP_NUM_RE.search(disp)
        if m:
            try:
                val = float(m.group(1))
            except ValueError:
                val = None
            if val is not None:
                unit = m.group(2) or ""
                if unit == "亿":
                    wan = round(val * 10000.0, 4)
                elif unit == "万":
                    wan = round(val, 4)
                else:
                    wan = round(val / 10000.0, 4) if val >= 100000 else round(val, 4)
                if "以下" in disp and not any(sep in disp for sep in ("-", "至", "—", "–")):
                    return round(max(0.0, wan - 0.01), 4)
                return wan

    raw_num = rec.get("reg_capital_num")
    if raw_num is not None and raw_num != "" and raw_num != "-":
        try:
            num = float(raw_num)
        except (TypeError, ValueError):
            return None
        if num <= 0:
            return 0.0
        # enterprise_base upstream returns Yuan (e.g. 50000000.0 = 5000万元); dry-run samples may store 万元 directly
        return round(num / 10000.0, 4) if num >= 100000 else round(num, 4)
    return None


def _scale_bucket(raw_scale: Any) -> str:
    s = str(raw_scale or "").strip()
    if not s or s in {"-", "--", "null", "None"}:
        return "未补全"
    for label in ("大型企业", "中型企业", "小型企业", "微型企业"):
        if label[:2] in s:
            return label
    return s


def _infer_enrich_level(rec: dict[str, Any]) -> str:
    lvl = str(rec.get("enrichment_level") or "").strip().lower()
    if lvl in {"standard", "deep", "light", "base_only", "filter_tagged", "recall_only"}:
        return lvl
    has_base = (str(rec.get("scale") or "-") not in {"", "-"}) or (str(rec.get("reg_capital_display") or "-") not in {"", "-"})
    return "standard" if has_base else "recall_only"


_SCALE_TAG_EXCLUDE = frozenset({"大型企业", "中型企业", "小型企业", "微型企业"})


def _merged_filter_tags(rec: dict[str, Any]) -> list[str]:
    """Combine verified qualifications and controlled high-filter attribute tags for #flt-qual filtering."""
    out: list[str] = []
    for item in rec.get("qualifications") or []:
        s = str(item or "").strip()
        if s and s not in out:
            out.append(s)
    lvl = _infer_enrich_level(rec)
    for src_key in ("filter_tags", "business_tags"):
        if src_key == "business_tags" and lvl not in ("filter_tagged", "recall_only"):
            continue
        for item in rec.get(src_key) or []:
            s = str(item or "").strip()
            if not s or s in _SCALE_TAG_EXCLUDE or "（高筛分档）" in s:
                continue
            if s not in out:
                out.append(s)
    return out


def _format_scale_cap(scale: Any, cap_disp: Any) -> str:
    sc = str(scale or "").strip()
    cp = str(cap_disp or "").strip()
    parts = [x for x in (sc, cp) if x and x not in {"-", "--", "null", "None"}]
    return " / ".join(parts) if parts else "-"


def _esc(value: Any) -> str:
    if value is None or value == "":
        return "-"
    return html.escape(scrub_public_copy(str(value)), quote=True)


def _eh(value: Any) -> str:
    if value is None or value == "":
        return "-"
    return highlight_conclusion_html(_esc(value))


def _safe_http_url(url: Any) -> str | None:
    s = str(url or "").strip()
    if s.startswith("https://") or s.startswith("http://"):
        return s
    return None


def _chart_box(title: str, spec: dict[str, Any], subtitle: str = "", *, role: str = "") -> str:
    spec_attr = html.escape(json.dumps(spec, ensure_ascii=False, separators=(",", ":")), quote=True)
    sub_html = f'<p class="chart-sub">{_esc(subtitle)}</p>' if subtitle else ""
    role_attr = f' data-role="{_esc(role)}"' if role else ""
    return (
        f'<div class="chart-card">'
        f'<div class="chart-head"><h4 class="chart-title">{_esc(title)}</h4>{sub_html}</div>'
        f'<div class="chart-canvas" data-chart="{_esc(spec["type"])}" data-spec="{spec_attr}"{role_attr}></div>'
        f"</div>"
    )


def _html_table(
    headers: list[str],
    rows: list[list[Any]],
    *,
    table_id: str = "",
    row_attrs: list[dict[str, str]] | None = None,
) -> str:
    if not rows:
        return ""
    thead = "".join(f"<th>{_esc(h)}</th>" for h in headers)
    body_rows = []
    for idx, r in enumerate(rows):
        attrs_str = ""
        if row_attrs and idx < len(row_attrs):
            attrs_str = "".join(f' {k}="{_esc(v)}"' for k, v in row_attrs[idx].items())
        tds = "".join(f"<td>{_esc(cell)}</td>" for cell in r)
        body_rows.append(f"<tr{attrs_str}>{tds}</tr>")
    tid = f' id="{_esc(table_id)}"' if table_id else ""
    return f'<div class="table-wrap"><table{tid} class="data-table"><thead><tr>{thead}</tr></thead><tbody>{"".join(body_rows)}</tbody></table></div>'


def _load_china_geo(china_geo_path: Path | None = None) -> dict[str, Any]:
    geo_file = Path(china_geo_path) if china_geo_path else CHINA_GEO_PATH
    if not geo_file.is_file():
        raise RuntimeError(f"缺少离线中国地图地理数据：{geo_file}；无法渲染区域分布地图。")
    try:
        data = json.loads(geo_file.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("china"), dict):
            raise ValueError("missing china key")
        return data
    except Exception as exc:
        raise RuntimeError(f"离线中国地图地理数据无效：{geo_file}（{exc}）。") from exc


def _normalize_province(raw_prov: Any, geo_db: dict[str, Any]) -> str:
    p = str(raw_prov or "").strip()
    if not p or p == "-":
        return ""
    aliases = geo_db.get("province_aliases") or {}
    if p in aliases:
        return aliases[p]
    for suf in ("省", "市", "自治区", "特别行政区"):
        if p.endswith(suf) and p[: -len(suf)] in aliases:
            return aliases[p[: -len(suf)]]
    return p


_SHORT_CITY_EXCLUDES = frozenset({
    "海南", "吉林", "大同", "和平", "兴安", "朝阳", "光明", "长治", "白银", "黑河",
    "黄山", "丽水", "新余", "吉安", "鹰潭", "上饶", "南平", "三明", "龙岩", "宣城",
    "六安", "中卫", "固原", "海东", "海西", "海北", "黄南", "果洛", "玉树", "日照", "商丘",
})


def _resolve_geo_point(rec: dict[str, Any], geo_db: dict[str, Any]) -> tuple[str, str, list[float] | None]:
    cities_db: dict[str, list[float]] = geo_db.get("cities") or {}
    prov_db: dict[str, list[float]] = geo_db.get("provinces") or {}

    norm_prov = _normalize_province(rec.get("province"), geo_db)
    raw_city = str(rec.get("city") or "").strip()
    if raw_city in {"-", "无", "未知", "市辖区", "省直辖县级行政区划", "自治区直辖县级行政区划"}:
        raw_city = ""

    # 1. Exact city or +市
    for cand in ([raw_city, f"{raw_city}市"] if raw_city else []):
        if cand in cities_db and isinstance(cities_db[cand], list):
            disp = cand if (cand.endswith(("市", "州", "盟", "地区")) or len(cand) >= 4) else f"{cand}市"
            return norm_prov, disp, cities_db[cand]

    # 2. Municipality direct mapping (北京/上海/天津/重庆)
    if norm_prov in {"北京市", "上海市", "天津市", "重庆市"}:
        pt = cities_db.get(norm_prov) or prov_db.get(norm_prov)
        return norm_prov, norm_prov, pt

    # 3. Scan office_address or enterprise name for explicit city/prefecture suffix
    hay = f"{rec.get('office_address') or ''} {rec.get('name') or ''}"
    for m in re.findall(r"([\u4e00-\u9fa5]{2,5}(?:市|自治州|地区|盟))", hay):
        if m in cities_db:
            return norm_prov, m, cities_db[m]

    # 3b. Scan leading characters of enterprise name for common short city stems (e.g. 惠州亿纬锂能)
    lead_name = str(rec.get("name") or "")[:8]
    if lead_name:
        short_matches = sorted(
            (k for k in cities_db.keys() if 2 <= len(k) <= 4 and not k.endswith(("市", "区", "县", "州", "盟")) and k not in _SHORT_CITY_EXCLUDES),
            key=len,
            reverse=True,
        )
        for sk in short_matches:
            if sk in lead_name:
                full_disp = f"{sk}市" if f"{sk}市" in cities_db else sk
                return norm_prov, full_disp, cities_db.get(full_disp) or cities_db[sk]

    # 4. Fallback to province centroid
    if norm_prov and norm_prov in prov_db:
        return norm_prov, raw_city or norm_prov, prov_db[norm_prov]

    return norm_prov or "其他地区", raw_city or norm_prov or "待定区域", None


def _build_battle_map_spec(core: dict[str, Any], geo_db: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], dict[str, tuple[str, str, list[float] | None]]]:
    core_list = core.get("core_prospects") or []
    isolated_list = core.get("isolated_peers_channels") or []

    all_records: list[tuple[dict[str, Any], bool]] = [
        *[(c, False) for c in core_list],
        *[(c, True) for c in isolated_list],
    ]

    city_buckets: dict[str, dict[str, Any]] = {}
    prov_stats: dict[str, dict[str, Any]] = {}
    resolved_by_id: dict[str, tuple[str, str, list[float] | None]] = {}

    for rec, is_isolated in all_records:
        cid = str(rec.get("candidate_id") or "")
        prov, city, coord = _resolve_geo_point(rec, geo_db)
        resolved_by_id[cid] = (prov, city, coord)
        if not coord:
            continue

        bucket_key = f"{prov}::{city}"
        if bucket_key not in city_buckets:
            city_buckets[bucket_key] = {
                "city": city,
                "province": prov,
                "coord": coord,
                "total_core": 0,
                "tier_a": 0,
                "tier_b": 0,
                "isolated": 0,
                "companies": [],
            }
        b = city_buckets[bucket_key]
        tier = str(rec.get("tier") or "")
        prio = str(rec.get("priority") or ("P3" if is_isolated else "-"))
        if is_isolated:
            b["isolated"] += 1
        else:
            b["total_core"] += 1
            if tier == "A":
                b["tier_a"] += 1
            else:
                b["tier_b"] += 1
        b["companies"].append({
            "candidate_id": cid,
            "name": rec.get("name") or "-",
            "priority": prio,
            "tier": tier,
            "commercial_role_cn": rec.get("commercial_role_cn") or "-",
            "composite_score": rec.get("composite_score") or 0,
            "is_isolated": is_isolated,
        })

        if prov and prov in (geo_db.get("provinces") or {}):
            ps = prov_stats.setdefault(prov, {"total_core": 0, "tier_a": 0, "isolated": 0, "cities": set()})
            if is_isolated:
                ps["isolated"] += 1
            else:
                ps["total_core"] += 1
                if tier == "A":
                    ps["tier_a"] += 1
            ps["cities"].add(city)

    # Sort cities by operational weight
    sorted_cities = sorted(
        city_buckets.values(),
        key=lambda x: (x["total_core"], x["tier_a"], x["isolated"], x["city"]),
        reverse=True,
    )

    # Compute smart centroid and non-overlapping label positions
    coords = [c["coord"] for c in sorted_cities]
    if coords:
        lons = [pt[0] for pt in coords]
        lats = [pt[1] for pt in coords]
        min_lon, max_lon = min(lons), max(lons)
        min_lat, max_lat = min(lats), max(lats)
        mean_lon = sum(lons) / len(lons)
        mean_lat = sum(lats) / len(lats)
        lon_span = max_lon - min_lon
        lat_span = max_lat - min_lat
        max_span = max(lon_span, lat_span * 1.3)
    else:
        min_lon = max_lon = mean_lon = 104.5
        min_lat = max_lat = mean_lat = 35.8
        lon_span = lat_span = max_span = 25.0

    # Assign label directions to avoid overlaps in tight regional clusters
    for c in sorted_cities:
        c["companies"].sort(key=lambda item: (item["is_isolated"], item["tier"] != "A", -(float(item["composite_score"] or 0))))
        if len(sorted_cities) == 1:
            c["label_pos"] = "right"
        elif max_span < 12.0:
            dx = c["coord"][0] - mean_lon
            dy = c["coord"][1] - mean_lat
            if abs(dx) >= abs(dy) * 0.9:
                c["label_pos"] = "right" if dx >= 0 else "left"
            else:
                c["label_pos"] = "top" if dy >= 0 else "bottom"
        else:
            c["label_pos"] = "right"

    beacons: list[dict[str, Any]] = []
    for c in sorted_cities:
        total_all = c["total_core"] + c["isolated"]
        if c["tier_a"] > 0:
            color = "#ff9224"
        elif c["total_core"] > 0:
            color = "#d8e2ec"
        else:
            color = "#ff2a3a"
        if c["total_core"] > 0:
            lbl = f"{c['city']} · {c['total_core']}家"
            if c["tier_a"] > 0:
                lbl += f" ({c['tier_a']}A)"
            if c["isolated"] > 0:
                lbl += f"+{c['isolated']}隔离"
        else:
            lbl = f"{c['city']} · 隔离{c['isolated']}家"
        beacons.append({
            "name": c["city"],
            "city": c["city"],
            "province": c["province"],
            "value": [c["coord"][0], c["coord"][1], total_all],
            "symbolSize": min(32, int(16 + total_all * 2.5 + (2 if c["tier_a"] > 0 else 0))),
            "color": color,
            "total_core": c["total_core"],
            "tier_a": c["tier_a"],
            "tier_b": c["tier_b"],
            "isolated": c["isolated"],
            "label_text": lbl,
            "label_pos": c["label_pos"],
            "companies": c["companies"][:12],
        })

    arcs: list[dict[str, Any]] = []
    if len(sorted_cities) >= 2:
        hub = sorted_cities[0]
        for peer in sorted_cities[1:13]:
            arcs.append({
                "coords": [hub["coord"], peer["coord"]],
                "fromName": hub["city"],
                "toName": peer["city"],
                "color": "#d8e2ec",
                "width": 1.4,
                "curveness": 0.22,
            })
        if len(sorted_cities) == 3 and max_span < 12.0:
            arcs.append({
                "coords": [sorted_cities[1]["coord"], sorted_cities[2]["coord"]],
                "fromName": sorted_cities[1]["city"],
                "toName": sorted_cities[2]["city"],
                "color": "#9aa7b6",
                "width": 1.1,
                "curveness": 0.18,
            })

    # Choropleth styling for active provinces
    max_p_val = max((ps["total_core"] + ps["isolated"] for ps in prov_stats.values()), default=1)
    province_regions: list[dict[str, Any]] = []
    province_data: list[dict[str, Any]] = []
    for pname, ps in sorted(prov_stats.items(), key=lambda kv: kv[1]["total_core"], reverse=True):
        tot = ps["total_core"] + ps["isolated"]
        ratio = tot / max(1, max_p_val)
        fill = "#5a4a3a" if ratio >= 0.66 else ("#4a4238" if ratio >= 0.33 else "#3d3b38")
        province_regions.append({"name": pname, "areaColor": fill, "borderColor": "#ffb868", "borderWidth": 1.3})
        province_data.append({
            "name": pname,
            "value": ps["total_core"],
            "tier_a": ps["tier_a"],
            "isolated": ps["isolated"],
            "cities_text": "、".join(sorted(ps["cities"])),
        })

    national_view = {"center": [104.5, 35.8], "zoom": 1.22}
    if coords and max_span < 1.2:
        focus_zoom = 8.2
        focus_center = [round((min_lon + max_lon) / 2.0, 3), round((min_lat + max_lat) / 2.0, 3)]
    elif coords and max_span < 14.0:
        focus_zoom = round(max(1.85, min(8.2, 8.8 / max(max_span, 1.0) * 1.05)), 2)
        focus_center = [round((min_lon + max_lon) / 2.0, 3), round((min_lat + max_lat) / 2.0, 3)]
    else:
        focus_zoom = 1.35
        focus_center = [104.5, 35.8]
    focus_view = {"center": focus_center, "zoom": focus_zoom}
    default_view_mode = "focus" if (coords and focus_zoom >= 1.8) else "national"
    active_view = focus_view if default_view_mode == "focus" else national_view

    spec = {
        "type": "china_map",
        "theme": "dark",
        "width": 780,
        "height": 495,
        "center": active_view["center"],
        "zoom": active_view["zoom"],
        "default_view": default_view_mode,
        "views": {"focus": focus_view, "national": national_view},
        "province_regions": province_regions,
        "province_data": province_data,
        "beacons": beacons,
        "arcs": arcs,
    }

    active_provs = list(prov_stats.keys())
    city_names = [c["city"] for c in sorted_cities]
    if len(active_provs) == 1 and city_names:
        theater_label = f"{active_provs[0]}（{'、'.join(city_names[:5])}）"
    elif active_provs:
        theater_label = f"{len(active_provs)} 个省级地区、{len(city_names)} 座城市"
    else:
        theater_label = "全国分布"

    map_meta = {
        "theater_label": theater_label,
        "province_count": len(active_provs),
        "city_count": len(sorted_cities),
        "cities": [
            {
                "city": c["city"],
                "province": c["province"],
                "total_core": c["total_core"],
                "tier_a": c["tier_a"],
                "tier_b": c["tier_b"],
                "isolated": c["isolated"],
                "total_all": c["total_core"] + c["isolated"],
            }
            for c in sorted_cities
        ],
    }
    return spec, map_meta, resolved_by_id


def _group_label_map(core: dict[str, Any]) -> dict[str, str]:
    gmap: dict[str, str] = {}
    for st in core.get("multi_filter_stats") or []:
        if isinstance(st, dict) and st.get("group_id") and st.get("label"):
            gmap[str(st["group_id"])] = str(st["label"])
    for st in core.get("tag_filter_stats") or []:
        if isinstance(st, dict) and st.get("tag_id") and st.get("label"):
            gmap[str(st["tag_id"])] = str(st["label"])
    return gmap


def _localize_group_list(groups: list[Any], gmap: dict[str, str] | None = None) -> list[str]:
    out: list[str] = []
    for g in groups or []:
        lbl = format_filter_group(g, custom_map=gmap)
        if lbl and lbl != "-" and lbl not in out:
            out.append(lbl)
    return out


def _build_rail_charts(core: dict[str, Any]) -> tuple[list[tuple[str, dict[str, Any], str]], tuple[str, dict[str, Any], str] | None]:
    left_charts: list[tuple[str, dict[str, Any], str]] = []
    gmap = _group_label_map(core)
    funnel = core.get("funnel") or {}
    if funnel.get("unique_fetched"):
        f_names = ["去重目标池", "核心可拓客户", "A 级优先跟进", "B级潜力培育", "同业渠道隔离", "风险老客过滤"]
        f_vals = [
            int(funnel.get("unique_fetched") or 0),
            int(funnel.get("core_prospect_count") or 0),
            int(funnel.get("tier_a_count") or 0),
            int(funnel.get("tier_b_count") or 0),
            int(funnel.get("isolated_count") or 0),
            int(funnel.get("excluded_count") or 0),
        ]
        f_colors = ["#d8e2ec", "#ff9224", "#ffb868", "#9aa7b6", "#ff2a3a", "#6b7787"]
        pool_tot = funnel.get("pool_total")
        rem_tot = funnel.get("unfetched_remainder")
        if rem_tot == 0:
            f_sub = f"市场池容量 {pool_tot:,} 家 · 已全量覆盖" if isinstance(pool_tot, int) else "本批筛查条件下已完成导出"
        else:
            f_sub = f"市场池容量 {pool_tot if pool_tot is not None else '-'} 家 · 待扩采余量 {rem_tot if rem_tot is not None else '-'} 家"
        left_charts.append((
            "潜在客户筛选漏斗",
            {"type": "bar", "theme": "dark", "compact": True, "orient": "h", "names": f_names, "values": f_vals, "colors": f_colors, "value_unit": " 家", "width": 340, "height": 205},
            f_sub,
        ))

    dists = core.get("distributions") or {}
    roles = dists.get("roles") or []
    if roles:
        left_charts.append((
            "客户商业角色分布",
            {"type": "pie", "theme": "dark", "compact": True, "donut": True, "data": [{"name": x["name"], "value": int(x["count"])} for x in roles], "width": 340, "height": 215},
            "区分终端直客、整线配套伙伴与同业隔离",
        ))

    fgroups = dists.get("filter_groups") or []
    if len(fgroups) >= 2:
        left_charts.append((
            "多维商机信号命中分布",
            {
                "type": "bar",
                "theme": "dark",
                "compact": True,
                "orient": "h",
                "names": [format_filter_group(x["name"], short=True, custom_map=gmap) for x in fgroups[:8]],
                "values": [int(x["count"]) for x in fgroups[:8]],
                "value_unit": " 次",
                "width": 340,
                "height": max(185, min(250, len(fgroups[:8]) * 28 + 45)),
            },
            f"跨维强匹配客户 {funnel.get('multi_group_hit_count', 0)} 家",
        ))
    else:
        regions = dists.get("regions") or []
        if regions:
            left_charts.append((
                "区域分布排行",
                {"type": "bar", "theme": "dark", "compact": True, "orient": "h", "names": [x["name"] for x in regions[:8]], "values": [int(x["count"]) for x in regions[:8]], "value_unit": " 家", "width": 340, "height": 205},
                "可拓展核心客户（A+B）地域聚类",
            ))

    industry_chart = None
    industries = dists.get("industries") or []
    if industries:
        industry_chart = (
            "核心客户行业分布",
            {"type": "bar", "theme": "dark", "compact": True, "orient": "h", "names": [x["name"] for x in industries[:8]], "values": [int(x["count"]) for x in industries[:8]], "value_unit": " 家", "width": 540, "height": max(185, min(250, len(industries[:8]) * 28 + 40))},
            "统计口径：可拓展核心客户（A级 + B级）国标行业分类",
        )

    return left_charts, industry_chart


def _build_target_payload(
    rec: dict[str, Any],
    resolved_loc: tuple[str, str, list[float] | None],
    *,
    is_isolated: bool,
    gmap: dict[str, str] | None = None,
) -> dict[str, Any]:
    prov, city, coord = resolved_loc
    tier = str(rec.get("tier") or "")
    prio = str(rec.get("priority") or ("P3" if is_isolated else "-"))
    prio_cn = str(rec.get("priority_cn") or ("P3-隔离暂缓" if is_isolated else "-"))
    raw_groups = rec.get("matched_filter_groups") or rec.get("recall_channels") or []
    dr = rec.get("risk_dual_track") if isinstance(rec.get("risk_dual_track"), dict) else {}
    risk_checked = bool(dr.get("risk_checked"))
    risk_tier = str(dr.get("risk_tier") or "unchecked") if risk_checked else "unchecked"
    risk_tier_cn = str(dr.get("risk_tier_cn") or "未触发单企风险核验") if risk_checked else "未触发单企风险核验"
    risk_cur = str(dr.get("current_summary") or "当前存续及近12个月未检出新增实质风险") if risk_checked else "-"
    risk_hist = str(dr.get("historical_summary") or "未检出12个月前历史风险记录") if risk_checked else "-"
    return {
        "candidate_id": rec.get("candidate_id") or "-",
        "name": rec.get("name") or "-",
        "priority": prio,
        "priority_cn": prio_cn,
        "tier": tier,
        "tier_cn": rec.get("tier_cn") or ("疑似同行/渠道隔离" if is_isolated else "-"),
        "is_isolated": is_isolated,
        "commercial_role_cn": rec.get("commercial_role_cn") or "-",
        "province": prov or rec.get("province") or "-",
        "city": city or rec.get("city") or "-",
        "coord": coord,
        "industry": rec.get("industry") or "-",
        "scale": rec.get("scale") or "-",
        "scale_bucket": _scale_bucket(rec.get("scale")),
        "cap_wan": _extract_capital_wan(rec),
        "reg_capital_display": rec.get("reg_capital_display") or "-",
        "enrichment_level": _infer_enrich_level(rec),
        "found_time": rec.get("found_time") or "-",
        "socialCreditCode": rec.get("socialCreditCode") or "-",
        "matched_group_count": rec.get("matched_group_count") or len(rec.get("matched_filter_groups") or []),
        "composite_score": rec.get("composite_score") if rec.get("composite_score") is not None else "-",
        "matched_filter_groups": _localize_group_list(raw_groups, gmap),
        "qualifications": _merged_filter_tags(rec),
        "ai_business_summary": humanize_signal_text(rec.get("ai_business_summary") or "-", custom_map=gmap),
        "match_reason": humanize_signal_text(rec.get("match_reason") or "-", custom_map=gmap),
        "scenario_pain_fit": rec.get("scenario_pain_fit") or "-",
        "target_department": rec.get("target_department") or "-",
        "active_signals_summary": humanize_signal_text(rec.get("active_signals_summary") or "-", custom_map=gmap),
        "first_call_questions": rec.get("first_call_questions") or [],
        "watchouts": rec.get("watchouts") or "-",
        "risk_tier": risk_tier,
        "risk_tier_cn": risk_tier_cn,
        "risk_current_summary": risk_cur,
        "risk_historical_summary": risk_hist,
        "web_intel_summary": rec.get("web_intel_summary") or "-",
        "web_intel_urls": [u for u in (rec.get("web_intel_urls") or []) if _safe_http_url(u)],
        "web_intel_date": rec.get("web_intel_date") or "-",
        "homepage": _safe_http_url(rec.get("homepage")) or "-",
        "office_address": rec.get("office_address") or "-",
    }


def _build_filter_bar_html(all_records: list[dict[str, Any]]) -> str:
    total = len(all_records)
    core_cnt = sum(1 for r in all_records if not r["iso"])
    tier_a_cnt = sum(1 for r in all_records if not r["iso"] and r["tier"] == "A")

    scale_counts: dict[str, int] = {}
    cap_counts = {"known": 0, "ge10000": 0, "5000_10000": 0, "1000_5000": 0, "lt1000": 0, "unknown": 0}
    ind_counts: dict[str, int] = {}
    qual_counts: dict[str, int] = {}
    role_counts: dict[str, int] = {}
    hits_counts = {2: 0, 3: 0, 4: 0}
    enrich_counts = {"enriched": 0, "filter_tagged": 0, "recall_only": 0}

    for r in all_records:
        sb = r["scale_bucket"]
        scale_counts[sb] = scale_counts.get(sb, 0) + 1
        cw = r["cap_wan"]
        if cw is None:
            cap_counts["unknown"] += 1
        else:
            cap_counts["known"] += 1
            if cw >= 10000:
                cap_counts["ge10000"] += 1
            elif cw >= 5000:
                cap_counts["5000_10000"] += 1
            elif cw >= 1000:
                cap_counts["1000_5000"] += 1
            else:
                cap_counts["lt1000"] += 1
        ind = r["industry"] if r["industry"] not in {"", "-"} else "未补全"
        ind_counts[ind] = ind_counts.get(ind, 0) + 1
        for q in r["quals"]:
            qual_counts[q] = qual_counts.get(q, 0) + 1
        rl = r["role"] if r["role"] not in {"", "-"} else "其他"
        role_counts[rl] = role_counts.get(rl, 0) + 1
        hc = int(r["hits_count"] or 0)
        for thr in (2, 3, 4):
            if hc >= thr:
                hits_counts[thr] += 1
        if r["enrich"] == "recall_only":
            enrich_counts["recall_only"] += 1
        elif r["enrich"] == "filter_tagged":
            enrich_counts["filter_tagged"] += 1
        else:
            enrich_counts["enriched"] += 1

    scale_opts = ['<option value="all">全部规模 (' + str(total) + ')</option>']
    known_scale = total - scale_counts.get("未补全", 0)
    if known_scale > 0:
        scale_opts.append(f'<option value="known">已核实规模 ({known_scale})</option>')
    for label in ("大型企业", "中型企业", "小型企业", "微型企业"):
        cnt = scale_counts.get(label, 0)
        if cnt or label in ("大型企业", "中型企业", "小型企业"):
            scale_opts.append(f'<option value="{_esc(label)}">{_esc(label)} ({cnt})</option>')
    for label, cnt in sorted(scale_counts.items()):
        if label not in {"大型企业", "中型企业", "小型企业", "微型企业", "未补全"} and cnt > 0:
            scale_opts.append(f'<option value="{_esc(label)}">{_esc(label)} ({cnt})</option>')
    if scale_counts.get("未补全", 0) > 0:
        scale_opts.append(f'<option value="未补全">待补充规模 ({scale_counts["未补全"]})</option>')

    cap_opts = [
        f'<option value="all">全部注资 ({total})</option>',
        f'<option value="known">已核实注资 ({cap_counts["known"]})</option>',
        f'<option value="ge10000">≥ 1 亿元 ({cap_counts["ge10000"]})</option>',
        f'<option value="5000_10000">5000万 – 1亿元 ({cap_counts["5000_10000"]})</option>',
        f'<option value="1000_5000">1000万 – 5000万 ({cap_counts["1000_5000"]})</option>',
        f'<option value="lt1000">&lt; 1000万 ({cap_counts["lt1000"]})</option>',
    ]
    if cap_counts["unknown"] > 0:
        cap_opts.append(f'<option value="unknown">待补充注资 ({cap_counts["unknown"]})</option>')

    ind_opts = [f'<option value="all">全部行业 ({total})</option>']
    for ind, cnt in sorted(ind_counts.items(), key=lambda kv: (kv[0] == "未补全", -kv[1], kv[0])):
        disp_ind = "待补充行业" if ind == "未补全" else ind
        ind_opts.append(f'<option value="{_esc(ind)}">{_esc(disp_ind)} ({cnt})</option>')

    qual_opts = ['<option value="all">全部资质与标签</option>']
    for q, cnt in sorted(qual_counts.items(), key=lambda kv: (-kv[1], kv[0])):
        qual_opts.append(f'<option value="{_esc(q)}">{_esc(q)} ({cnt})</option>')

    role_opts = [f'<option value="all">全部角色 ({total})</option>']
    for rl, cnt in sorted(role_counts.items(), key=lambda kv: (-kv[1], kv[0])):
        role_opts.append(f'<option value="{_esc(rl)}">{_esc(rl)} ({cnt})</option>')

    hits_opts = [
        f'<option value="0">全部信号 ({total})</option>',
        f'<option value="2">≥ 2 维交叉信号 ({hits_counts[2]})</option>',
        f'<option value="3">≥ 3 维强信号 ({hits_counts[3]})</option>',
        f'<option value="4">≥ 4 维核心信号 ({hits_counts[4]})</option>',
    ]

    enrich_opts = [
        f'<option value="all">全部客户 ({total})</option>',
        f'<option value="enriched">含企业资料和风险记录 ({enrich_counts["enriched"]})</option>',
    ]
    if enrich_counts["filter_tagged"] > 0:
        enrich_opts.append(
            f'<option value="filter_tagged">含资质与规模分组 ({enrich_counts["filter_tagged"]})</option>'
        )
    if enrich_counts["recall_only"] > 0:
        enrich_opts.append(f'<option value="recall_only">仅有基础资料 ({enrich_counts["recall_only"]})</option>')

    if enrich_counts["filter_tagged"] > 0 and enrich_counts["recall_only"] > 0:
        cov_note = (
            f'其中 {enrich_counts["enriched"]} 家已完成单企深度画像；'
            f'{enrich_counts["filter_tagged"]} 家已补充资质、规模与注册资本分组；'
            f'其余 {enrich_counts["recall_only"]} 家为基础名录覆盖。'
        )
    elif enrich_counts["filter_tagged"] > 0:
        if enrich_counts["enriched"] > 0:
            cov_note = (
                f'其中 {enrich_counts["enriched"]} 家已完成单企深度画像，其余 {enrich_counts["filter_tagged"]} 家'
                f'已补充资质、经营属性、规模与注册资本分组，可按上方条件筛选。'
            )
        else:
            cov_note = (
                f'本批 {total} 家企业已补充资质、经营属性、规模与注册资本分组'
                f'，可按上方条件筛选。'
            )
    elif enrich_counts["recall_only"] > 0:
        cov_note = (
            f'其中 {enrich_counts["enriched"]} 家重点客户已核验企业规模、注册资本与资质标签；'
            f'其余 {enrich_counts["recall_only"]} 家为基础名录覆盖，可按需定向补充经营详情。'
        )
    else:
        cov_note = f'本批 {total} 家企业均有基础资料，可按规模、注册资本与行业筛选。'

    return (
        f'<section id="sec-filter-bar" class="tac-panel filter-bar">'
        f'  <div class="filter-head">'
        f'    <div class="filter-title-wrap">'
        f'      <h3 class="panel-title">目标客户分层筛选工作台</h3>'
        f'      <span id="flt-match-summary" class="flt-summary-pill">当前命中：{total} / {total} 家（直客候选 {core_cnt} · A 级 {tier_a_cnt}）</span>'
        f'    </div>'
        f'    <div class="flt-actions">'
        f'      <input id="flt-search" class="search-input flt-search-box" type="search" placeholder="搜索企业名称 / 城市 / 行业 / 推荐理由..." />'
        f'      <button type="button" id="flt-reset" class="ctrl-btn">重置条件</button>'
        f'      <button type="button" id="flt-export-csv" class="ctrl-btn flt-export-btn">导出目标名单 CSV</button>'
        f'      <button type="button" class="ctrl-btn hud-only" data-hud-toggle="filter" title="收起筛选浮窗">收起</button>'
        f'    </div>'
        f'  </div>'
        f'  <div class="filter-grid">'
        f'    <label class="flt-field"><span>企业规模</span><select id="flt-scale" class="flt-select">{"".join(scale_opts)}</select></label>'
        f'    <label class="flt-field"><span>注册资本</span><select id="flt-capital" class="flt-select">{"".join(cap_opts)}</select></label>'
        f'    <label class="flt-field"><span>所属行业</span><select id="flt-industry" class="flt-select">{"".join(ind_opts)}</select></label>'
        f'    <label class="flt-field"><span>企业资质与标签</span><select id="flt-qual" class="flt-select">{"".join(qual_opts)}</select></label>'
        f'    <label class="flt-field"><span>商业角色</span><select id="flt-role" class="flt-select">{"".join(role_opts)}</select></label>'
        f'    <label class="flt-field"><span>商机信号强度</span><select id="flt-hits" class="flt-select">{"".join(hits_opts)}</select></label>'
        f'    <label class="flt-field"><span>画像完整度</span><select id="flt-enrich" class="flt-select">{"".join(enrich_opts)}</select></label>'
        f'  </div>'
        f'  <div id="flt-coverage-note" class="flt-note">{_esc(cov_note)}</div>'
        f'</section>'
    )


def _priority_badge_class(prio: str, tier: str, is_isolated: bool) -> str:
    if is_isolated:
        return "badge-iso"
    if prio.startswith("P0") or tier == "A":
        return "badge-p0"
    if prio.startswith("P1"):
        return "badge-p1"
    return "badge-p2"


def _render_static_dossier(t: dict[str, Any] | None) -> str:
    if not t:
        return '<div class="dossier-empty">暂无可展示的目标企业详情。</div>'
    badge_cls = _priority_badge_class(t["priority"], t["tier"], t["is_isolated"])
    groups_txt = " / ".join(t["matched_filter_groups"]) if t["matched_filter_groups"] else "-"
    quals_txt = "、".join(t["qualifications"]) if t["qualifications"] else "-"
    q_items = "".join(f"<li>{_esc(q)}</li>" for q in (t["first_call_questions"] or [])) or "<li>-</li>"
    url_links = "".join(
        f'<a class="intel-link" href="{_esc(u)}" target="_blank" rel="noopener noreferrer">{_esc(u)}</a>'
        for u in (t["web_intel_urls"] or [])
    )
    return (
        f'<div id="dossier-card" class="dossier-body">'
        f'  <div class="dossier-top">'
        f'    <div class="dossier-badges">'
        f'      <span id="dos-cid" class="cid-chip">{_esc(t["candidate_id"])}</span>'
        f'      <span id="dos-badge" class="t-badge {badge_cls}">{_esc(t["priority_cn"])} · {_esc(t["tier_cn"])}</span>'
        f'      <span id="dos-role" class="role-chip">{_esc(t["commercial_role_cn"])}</span>'
        f'    </div>'
        f'    <h4 id="dos-name" class="dossier-name">{_esc(t["name"])}</h4>'
        f'    <div id="dos-meta" class="dossier-meta">{_esc(t["province"])}/{_esc(t["city"])} · {_esc(t["industry"])} · 规模：{_esc(t["scale"])} · 注册资本：{_esc(t["reg_capital_display"])}</div>'
        f'  </div>'
        f'  <div class="dossier-metrics">'
        f'    <div class="dm-item"><span>多高筛命中</span><strong id="dos-groups-count">{_esc(t["matched_group_count"])} 组</strong></div>'
        f'    <div class="dm-item"><span>准确度评分</span><strong id="dos-score">{_esc(t["composite_score"])}</strong></div>'
        f'    <div class="dm-item"><span>成立日期</span><strong id="dos-found">{_esc(t["found_time"])}</strong></div>'
        f'  </div>'
        f'  <div class="dossier-grid">'
        f'    <div class="df-block"><label>核心推荐匹配原因</label><p id="dos-reason">{_eh(t["match_reason"])}</p></div>'
        f'    <div class="df-block"><label>场景与痛点契合点</label><p id="dos-pain">{_eh(t["scenario_pain_fit"])}</p></div>'
        f'    <div class="df-block"><label>建议切入部门 / 角色</label><p id="dos-dept" class="accent-cyan">{_esc(t["target_department"])}</p></div>'
        f'    <div class="df-block"><label>近期活跃与扩产信号</label><p id="dos-signals">{_eh(t["active_signals_summary"])}</p></div>'
        f'    <div class="df-block"><label>初次联系需核实的问题</label><ol id="dos-questions" class="q-list">{q_items}</ol></div>'
        f'    <div class="df-block warn-block"><label>核实注意点 / 潜在障碍</label><p id="dos-watchouts">{_eh(t["watchouts"])}</p></div>'
        f'    <div class="df-block"><label>风险时效分层（当前/近12月 vs 历史已结）</label><p id="dos-risk">{_esc(t.get("risk_tier_cn") or "未触发单企风险核验")} ｜ 当前：{ _esc(t.get("risk_current_summary") or "-") } ｜ 历史：{ _esc(t.get("risk_historical_summary") or "-") }</p></div>'
        f'    <div class="df-block"><label>主营业务画像</label><p id="dos-biz">{_eh(t["ai_business_summary"])}</p></div>'
        f'    <div class="df-block"><label>联网公开动态核验（{_esc(t["web_intel_date"])}）</label><p id="dos-web">{_esc(t["web_intel_summary"])}</p><div id="dos-urls" class="url-list">{url_links}</div></div>'
        f'    <div class="df-block"><label>资质与信号维度</label><p id="dos-quals" class="muted-small">资质：{_esc(quals_txt)} | 信号维度：{_esc(groups_txt)} | 信用代码：{_esc(t["socialCreditCode"])}</p></div>'
        f'  </div>'
        f'</div>'
    )


_CSS = """
:root {
  color-scheme: dark;
  --bg: #05070a;
  --bg-grid: rgba(140, 170, 205, 0.035);
  --bg-radial: #121820;
  --panel: rgba(12, 16, 22, 0.88);
  --panel-alt: rgba(18, 24, 32, 0.82);
  --panel-deep: rgba(8, 12, 18, 0.72);
  --panel-solid: #030508;
  --header-bg: linear-gradient(180deg, rgba(18, 24, 32, 0.92) 0%, rgba(10, 14, 20, 0.9) 100%);
  --glass-bg: linear-gradient(155deg, rgba(16, 24, 34, 0.48) 0%, rgba(9, 14, 21, 0.36) 100%);
  --glass-card: rgba(10, 16, 24, 0.24);
  --glass-item: rgba(18, 28, 40, 0.30);
  --glass-card-sel: rgba(255, 148, 42, 0.20);
  --glass-input: rgba(12, 18, 28, 0.42);
  --glass-btn: rgba(12, 18, 28, 0.40);
  --border: rgba(195, 210, 226, 0.22);
  --border-glass: rgba(212, 226, 242, 0.28);
  --border-bright: rgba(216, 224, 232, 0.52);
  --line: rgba(195, 210, 226, 0.12);
  --silver: #d8e2ec;
  --accent: #ff9224;
  --accent-soft: #ffb868;
  --accent-text: #ffd59c;
  --accent-rgb: 255, 148, 42;
  --alert: #ff2a3a;
  --alert-soft: #ffb3b9;
  --alert-label: #ff8a96;
  --alert-rgb: 255, 42, 58;
  --orange: var(--accent);
  --orange-soft: var(--accent-soft);
  --red: var(--alert);
  --green: #8fd14f;
  --text: #e4e9ef;
  --text-strong: #eef4fa;
  --muted: #97a3b1;
  --muted-alt: #c6d2de;
  --title-pill-bg: rgba(216, 224, 232, 0.92);
  --title-pill-text: #090d12;
  --ctrl-bg: rgba(16, 22, 30, 0.85);
  --ctrl-active-bg: rgba(220, 232, 245, 0.92);
  --ctrl-active-text: #0b1016;
  --ctrl-hover-bg: rgba(220, 232, 245, 0.9);
  --ctrl-hover-text: #0b1016;
  --option-bg: #0c1118;
  --table-head-bg: rgba(26, 32, 42, 0.96);
  --table-head-text: #d8e2ec;
  --table-stripe: rgba(24, 32, 42, 0.42);
  --hud-stage-bg: #05070a;
  --hud-label-bg: rgba(8, 12, 18, 0.80);
  --hud-label-hover: rgba(26, 32, 42, 0.92);
  --hud-label-sel: rgba(58, 34, 12, 0.90);
  --hud-scan-opacity: 0.22;
  --hud-vig-opacity: 1;
  --corner-stroke: rgba(222, 232, 242, 0.7);
  --warn-bg: rgba(60, 14, 18, 0.28);
  --warn-glass-bg: rgba(68, 16, 22, 0.30);
  --mono: "SF Mono", Menlo, Monaco, Consolas, "PingFang SC", monospace;
  --sans: -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", "Segoe UI", sans-serif;
  --chamfer: polygon(0 0, calc(100% - 12px) 0, 100% 12px, 100% 100%, 12px 100%, 0 calc(100% - 12px));
}
body[data-theme="cyber-cyan"] {
  --bg: #040a14;
  --bg-grid: rgba(56, 189, 248, 0.045);
  --bg-radial: #0c1d36;
  --panel: rgba(8, 18, 34, 0.88);
  --panel-alt: rgba(13, 27, 48, 0.82);
  --panel-deep: rgba(6, 14, 28, 0.72);
  --panel-solid: #030812;
  --header-bg: linear-gradient(180deg, rgba(14, 29, 52, 0.92) 0%, rgba(7, 15, 30, 0.9) 100%);
  --glass-bg: linear-gradient(155deg, rgba(12, 28, 52, 0.48) 0%, rgba(7, 15, 28, 0.36) 100%);
  --glass-card: rgba(8, 20, 38, 0.26);
  --glass-item: rgba(14, 30, 54, 0.32);
  --glass-card-sel: rgba(34, 211, 238, 0.20);
  --glass-input: rgba(8, 20, 38, 0.44);
  --glass-btn: rgba(10, 22, 42, 0.42);
  --border: rgba(125, 211, 252, 0.24);
  --border-glass: rgba(125, 211, 252, 0.30);
  --border-bright: rgba(186, 230, 253, 0.56);
  --line: rgba(125, 211, 252, 0.14);
  --silver: #bae6fd;
  --accent: #22d3ee;
  --accent-soft: #67e8f9;
  --accent-text: #a5f3fc;
  --accent-rgb: 34, 211, 238;
  --alert: #f43f5e;
  --alert-soft: #fda4af;
  --alert-label: #fb7185;
  --alert-rgb: 244, 63, 94;
  --option-bg: #081222;
  --table-head-bg: rgba(12, 26, 48, 0.96);
  --table-stripe: rgba(14, 30, 54, 0.44);
  --hud-stage-bg: #040a14;
  --hud-label-bg: rgba(6, 15, 29, 0.82);
  --hud-label-hover: rgba(15, 34, 62, 0.92);
  --hud-label-sel: rgba(10, 52, 72, 0.90);
}
body[data-theme="emerald-radar"] {
  --bg: #040d0a;
  --bg-grid: rgba(52, 211, 153, 0.042);
  --bg-radial: #0a241b;
  --panel: rgba(8, 20, 16, 0.88);
  --panel-alt: rgba(12, 30, 24, 0.82);
  --panel-deep: rgba(6, 15, 12, 0.72);
  --panel-solid: #030907;
  --header-bg: linear-gradient(180deg, rgba(12, 30, 24, 0.92) 0%, rgba(6, 16, 12, 0.9) 100%);
  --glass-bg: linear-gradient(155deg, rgba(11, 30, 24, 0.48) 0%, rgba(6, 16, 12, 0.36) 100%);
  --glass-card: rgba(7, 20, 16, 0.26);
  --glass-item: rgba(12, 32, 24, 0.32);
  --glass-card-sel: rgba(16, 185, 129, 0.22);
  --glass-input: rgba(7, 20, 16, 0.44);
  --glass-btn: rgba(8, 22, 18, 0.42);
  --border: rgba(110, 231, 183, 0.22);
  --border-glass: rgba(110, 231, 183, 0.28);
  --border-bright: rgba(167, 243, 208, 0.54);
  --line: rgba(110, 231, 183, 0.13);
  --silver: #a7f3d0;
  --accent: #10b981;
  --accent-soft: #6ee7b7;
  --accent-text: #a7f3d0;
  --accent-rgb: 16, 185, 129;
  --alert: #fb7185;
  --alert-soft: #fecdd3;
  --alert-label: #fda4af;
  --alert-rgb: 251, 113, 133;
  --option-bg: #071410;
  --table-head-bg: rgba(10, 28, 22, 0.96);
  --table-stripe: rgba(12, 32, 25, 0.44);
  --hud-stage-bg: #040d0a;
  --hud-label-bg: rgba(6, 18, 14, 0.82);
  --hud-label-hover: rgba(14, 38, 30, 0.92);
  --hud-label-sel: rgba(10, 56, 40, 0.90);
}
body[data-theme="royal-gold"] {
  --bg: #090714;
  --bg-grid: rgba(196, 181, 253, 0.04);
  --bg-radial: #1c1438;
  --panel: rgba(16, 13, 30, 0.88);
  --panel-alt: rgba(25, 20, 44, 0.82);
  --panel-deep: rgba(12, 9, 24, 0.72);
  --panel-solid: #06040e;
  --header-bg: linear-gradient(180deg, rgba(26, 20, 46, 0.92) 0%, rgba(14, 11, 26, 0.9) 100%);
  --glass-bg: linear-gradient(155deg, rgba(24, 18, 46, 0.48) 0%, rgba(13, 10, 26, 0.36) 100%);
  --glass-card: rgba(16, 12, 32, 0.26);
  --glass-item: rgba(26, 20, 50, 0.32);
  --glass-card-sel: rgba(245, 185, 66, 0.22);
  --glass-input: rgba(16, 12, 32, 0.44);
  --glass-btn: rgba(18, 14, 36, 0.42);
  --border: rgba(216, 202, 255, 0.22);
  --border-glass: rgba(245, 208, 128, 0.28);
  --border-bright: rgba(253, 230, 138, 0.56);
  --line: rgba(216, 202, 255, 0.13);
  --silver: #ddd6fe;
  --accent: #f5b942;
  --accent-soft: #fde68a;
  --accent-text: #fef3c7;
  --accent-rgb: 245, 185, 66;
  --alert: #fb7185;
  --alert-soft: #fecdd3;
  --alert-label: #fda4af;
  --alert-rgb: 251, 113, 133;
  --option-bg: #120e22;
  --table-head-bg: rgba(24, 18, 44, 0.96);
  --table-stripe: rgba(26, 20, 48, 0.44);
  --hud-stage-bg: #090714;
  --hud-label-bg: rgba(14, 10, 28, 0.82);
  --hud-label-hover: rgba(30, 22, 54, 0.92);
  --hud-label-sel: rgba(62, 42, 16, 0.90);
}
body[data-theme="porcelain-light"] {
  color-scheme: light;
  --bg: #edf2f7;
  --bg-grid: rgba(15, 41, 72, 0.045);
  --bg-radial: #ffffff;
  --panel: rgba(255, 255, 255, 0.92);
  --panel-alt: rgba(241, 246, 252, 0.94);
  --panel-deep: rgba(248, 250, 252, 0.92);
  --panel-solid: #f1f5f9;
  --header-bg: linear-gradient(180deg, rgba(255, 255, 255, 0.96) 0%, rgba(243, 247, 252, 0.94) 100%);
  --glass-bg: linear-gradient(155deg, rgba(255, 255, 255, 0.78) 0%, rgba(240, 246, 252, 0.68) 100%);
  --glass-card: rgba(255, 255, 255, 0.62);
  --glass-item: rgba(248, 251, 255, 0.72);
  --glass-card-sel: rgba(11, 92, 168, 0.14);
  --glass-input: rgba(255, 255, 255, 0.82);
  --glass-btn: rgba(255, 255, 255, 0.74);
  --border: rgba(15, 41, 72, 0.15);
  --border-glass: rgba(15, 41, 72, 0.18);
  --border-bright: rgba(11, 92, 168, 0.45);
  --line: rgba(15, 41, 72, 0.10);
  --silver: #0f2942;
  --accent: #0b5ca8;
  --accent-soft: #ea580c;
  --accent-text: #0b4a82;
  --accent-rgb: 11, 92, 168;
  --alert: #dc2626;
  --alert-soft: #991b1b;
  --alert-label: #b91c1c;
  --alert-rgb: 220, 38, 38;
  --green: #16a34a;
  --text: #1e293b;
  --text-strong: #0f172a;
  --muted: #475569;
  --muted-alt: #334155;
  --title-pill-bg: #0b4a82;
  --title-pill-text: #ffffff;
  --ctrl-bg: rgba(255, 255, 255, 0.92);
  --ctrl-active-bg: #0b5ca8;
  --ctrl-active-text: #ffffff;
  --ctrl-hover-bg: #0f2942;
  --ctrl-hover-text: #ffffff;
  --option-bg: #ffffff;
  --table-head-bg: #0b3768;
  --table-head-text: #ffffff;
  --table-stripe: rgba(241, 246, 252, 0.85);
  --hud-stage-bg: #dfeaf4;
  --hud-label-bg: rgba(255, 255, 255, 0.90);
  --hud-label-hover: rgba(235, 244, 255, 0.98);
  --hud-label-sel: rgba(219, 234, 254, 0.98);
  --hud-scan-opacity: 0.03;
  --hud-vig-opacity: 0.12;
  --corner-stroke: rgba(11, 74, 130, 0.45);
  --warn-bg: rgba(254, 226, 226, 0.65);
  --warn-glass-bg: rgba(254, 226, 226, 0.72);
}
* { box-sizing: border-box; }
html { scroll-behavior: smooth; }
html, body { margin: 0; padding: 0; background: var(--bg); color: var(--text); font-family: var(--sans); line-height: 1.55; }
body {
  background-color: var(--bg);
  background-image:
    linear-gradient(var(--bg-grid) 1px, transparent 1px),
    linear-gradient(90deg, var(--bg-grid) 1px, transparent 1px),
    radial-gradient(ellipse 90% 70% at 50% 0%, var(--bg-radial) 0%, var(--bg) 70%);
  background-size: 40px 40px, 40px 40px, 100% 100%;
}
body::before {
  content: ""; position: fixed; inset: 0; pointer-events: none; z-index: 60;
  background: repeating-linear-gradient(to bottom, rgba(255,255,255,0) 0px, rgba(255,255,255,0) 2px, rgba(0,0,0,0.16) 3px, rgba(0,0,0,0.16) 4px);
  opacity: var(--hud-scan-opacity);
}
body::after {
  content: ""; position: fixed; inset: 0; pointer-events: none; z-index: 59;
  background: radial-gradient(ellipse 92% 88% at 50% 50%, rgba(0,0,0,0) 55%, rgba(2,4,7,0.35) 82%, rgba(0,0,0,0.7) 100%);
  opacity: var(--hud-vig-opacity);
}
.hud-corner { position: fixed; width: 26px; height: 26px; pointer-events: none; z-index: 61; border-color: var(--corner-stroke); border-style: solid; border-width: 0; }
.hud-corner.tl { left: 10px; top: 10px; border-left-width: 2px; border-top-width: 2px; }
.hud-corner.tr { right: 10px; top: 10px; border-right-width: 2px; border-top-width: 2px; }
.hud-corner.bl { left: 10px; bottom: 10px; border-left-width: 2px; border-bottom-width: 2px; }
.hud-corner.br { right: 10px; bottom: 10px; border-right-width: 2px; border-bottom-width: 2px; }
.war-shell { max-width: 1920px; margin: 0 auto; padding: 12px 22px 40px; position: relative; }
#sec-filter-bar, #sec-warroom, #sec-follow-up, #sec-core, #sec-insights, #sec-caliber { scroll-margin-top: 64px; }

/* Sticky Report Mode Top Navigation */
.report-sticky-nav {
  position: sticky; top: 0; z-index: 48; margin: 0 0 12px; padding: 7px 14px;
  display: flex; flex-wrap: nowrap; justify-content: space-between; align-items: center; gap: 10px;
  background: var(--glass-bg); backdrop-filter: blur(16px) saturate(135%); -webkit-backdrop-filter: blur(16px) saturate(135%);
  border: 1px solid var(--border-glass); border-top: 2px solid var(--accent);
  box-shadow: 0 8px 24px rgba(0, 0, 0, 0.22); clip-path: var(--chamfer);
}
.sticky-brand {
  display: inline-flex; align-items: center; gap: 8px; min-width: 0; flex: 0 1 360px;
  text-decoration: none; color: var(--text-strong); font-size: 13px; font-weight: 700; letter-spacing: 0.04em;
}
.sticky-brand span:last-child { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.sticky-links { display: flex; flex-wrap: nowrap; align-items: center; gap: 5px; overflow-x: auto; scrollbar-width: none; }
.sticky-links::-webkit-scrollbar { display: none; }
.sticky-links .cmd-nav { padding: 4px 10px; font-size: 11px; white-space: nowrap; }
.sticky-links .cmd-nav.is-current {
  background: rgba(var(--accent-rgb), 0.18); color: var(--accent-text); border-color: rgba(var(--accent-rgb), 0.65);
}
.sticky-tools { display: flex; align-items: center; gap: 5px; flex-shrink: 0; }
.sticky-top-btn {
  text-decoration: none; display: inline-flex; align-items: center; justify-content: center;
  color: var(--accent-text) !important; border-color: rgba(var(--accent-rgb), 0.55) !important;
}

/* Multi-Theme Switcher & Global Floating Popover */
.theme-picker { display: inline-flex; align-items: stretch; }
.theme-cycle-btn { display: inline-flex; align-items: center; gap: 6px; padding-right: 8px !important; }
.theme-drop-btn { padding: 4px 7px !important; border-left: 0 !important; }
.theme-dot {
  width: 8px; height: 8px; border-radius: 50%; flex: 0 0 auto;
  background: var(--accent); box-shadow: 0 0 6px var(--accent);
}
.theme-popover {
  position: fixed; z-index: 95; width: 232px; padding: 6px;
  display: flex; flex-direction: column; gap: 4px;
  background: var(--glass-bg); backdrop-filter: blur(18px) saturate(140%); -webkit-backdrop-filter: blur(18px) saturate(140%);
  border: 1px solid var(--border-bright); box-shadow: 0 12px 32px rgba(0, 0, 0, 0.36);
  clip-path: var(--chamfer);
}
.theme-opt {
  appearance: none; width: 100%; display: flex; align-items: center; gap: 8px; cursor: pointer; font-family: inherit;
  padding: 6px 9px; border: 1px solid transparent; background: transparent; color: var(--text); text-align: left; font-size: 12px;
}
.theme-opt:hover { background: rgba(var(--accent-rgb), 0.14); border-color: rgba(var(--accent-rgb), 0.42); color: var(--text-strong); }
.theme-opt.is-active { background: rgba(var(--accent-rgb), 0.22); border-color: rgba(var(--accent-rgb), 0.72); color: var(--text-strong); font-weight: 700; }
.tp-swatch { display: inline-flex; border: 1px solid rgba(180, 195, 215, 0.35); overflow: hidden; flex: 0 0 auto; }
.tp-swatch i { display: block; width: 9px; height: 14px; }
.tp-name { flex: 1 1 auto; }
.tp-tag { font-size: 10px; color: var(--muted); font-family: var(--mono); }

/* Command Header */
.cmd-header {
  display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 12px 20px;
  padding: 14px 22px 12px; position: relative;
  background: var(--header-bg); border: 1px solid var(--border); clip-path: var(--chamfer);
}
.cmd-header::before {
  content: ""; position: absolute; top: 0; right: 0; width: 30px; height: 28px; background: var(--alert);
  clip-path: polygon(0 0, 18px 0, 30px 12px, 30px 28px);
}
.cmd-title-wrap { min-width: 280px; flex: 1 1 560px; }
.cmd-badges { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-bottom: 7px; }
.kicker-pill, .ai-pill-ok, .ai-pill-pend, .demo-pill {
  display: inline-flex; align-items: center; gap: 7px; position: relative;
  padding: 2px 14px 2px 18px; font-size: 10.5px; font-weight: 700; letter-spacing: 0.08em;
  background: var(--panel-alt); border: 1px solid var(--border); color: var(--muted-alt);
  clip-path: polygon(0 0, 100% 0, calc(100% - 8px) 100%, 0 100%);
}
.kicker-pill::before, .ai-pill-ok::before, .ai-pill-pend::before, .demo-pill::before {
  content: ""; position: absolute; left: 6px; top: 50%; margin-top: -4px; width: 0; height: 0;
  border-left: 5px solid var(--alert); border-top: 4px solid transparent; border-bottom: 4px solid transparent;
}
.ai-pill-ok { color: var(--accent-text); border-color: rgba(var(--accent-rgb), 0.55); }
.ai-pill-pend { color: var(--muted-alt); }
.demo-pill { color: var(--accent-text); border-color: rgba(var(--accent-rgb), 0.55); }
.live-dot { width: 6px; height: 6px; background: var(--green); box-shadow: 0 0 6px var(--green); display: inline-block; flex: 0 0 auto; }
.cmd-title-wrap h1 { margin: 0; font-size: 21px; font-weight: 700; color: var(--text-strong); letter-spacing: 0.06em; line-height: 1.3; }
.cmd-abstract { margin: 5px 0 0; font-size: 12.5px; color: var(--muted-alt); max-width: 1080px; }
.cmd-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
.cmd-nav {
  color: var(--muted-alt); text-decoration: none; font-size: 11.5px; font-weight: 600; letter-spacing: 0.06em; padding: 5px 12px;
  background: var(--ctrl-bg); border: 1px solid var(--border); transition: all 0.15s ease;
}
.cmd-nav:hover { color: var(--ctrl-hover-text); background: var(--ctrl-hover-bg); border-color: var(--border-bright); }
.cmd-meta {
  font-family: var(--mono); font-size: 10.5px; color: var(--muted); width: 100%; display: flex; flex-wrap: wrap; gap: 18px;
  margin-top: 4px; padding-top: 10px; position: relative; letter-spacing: 0.04em;
}
.cmd-meta::before {
  content: ""; position: absolute; left: 0; right: 0; top: 0; height: 5px;
  border-top: 1px solid var(--border-bright); border-bottom: 1px solid var(--border);
}
.cmd-meta::after {
  content: ""; position: absolute; left: 50%; top: -1px; width: 62px; height: 7px; margin-left: -31px;
  background: linear-gradient(90deg, var(--silver) 0 6px, transparent 6px 14px, var(--accent) 14px 20px, transparent 20px 28px, var(--silver) 28px 34px, transparent 34px 42px, var(--silver) 42px 48px, transparent 48px 56px, var(--silver) 56px 62px);
}

/* KPI Telemetry Strip */
.kpi-strip { display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); gap: 10px; margin: 12px 0; }
.kpi-card {
  background: var(--panel); border: 1px solid var(--border); padding: 10px 16px 9px;
  position: relative; overflow: hidden; clip-path: var(--chamfer);
}
.kpi-card::before { content: ""; position: absolute; left: 0; top: 0; bottom: 0; width: 3px; background: var(--silver); }
.kpi-card::after { content: ""; position: absolute; left: 16px; right: 16px; bottom: 26px; height: 1px; background: var(--line); }
.kpi-card:nth-child(2)::before { background: var(--accent); }
.kpi-card:nth-child(3)::before { background: var(--accent-soft); }
.kpi-card:nth-child(4)::before { background: var(--alert); }
.kpi-card:nth-child(5)::before { background: var(--muted); }
.kpi-label { font-size: 11px; color: var(--muted); letter-spacing: 0.08em; }
.kpi-value { font-family: var(--mono); font-style: italic; font-size: 26px; font-weight: 700; color: var(--text-strong); margin: 1px 0 6px; font-variant-numeric: tabular-nums; letter-spacing: 0.02em; }
.kpi-card:nth-child(2) .kpi-value { color: var(--accent-text); text-shadow: 0 0 10px rgba(var(--accent-rgb), 0.30); }
.kpi-hint { font-size: 10.5px; color: var(--muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }

/* Filter Bar Workbench */
.filter-bar { margin-bottom: 12px; padding: 11px 16px; }
.filter-head { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 10px; margin-bottom: 9px; }
.filter-title-wrap { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; }
.flt-summary-pill {
  font-family: var(--mono); font-size: 11px; font-weight: 700; color: var(--accent-text); letter-spacing: 0.04em;
  background: rgba(var(--accent-rgb), 0.14); border: 1px solid rgba(var(--accent-rgb), 0.55); padding: 3px 12px; font-variant-numeric: tabular-nums;
}
.flt-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.flt-search-box { width: 240px !important; padding: 5px 10px !important; }
.flt-export-btn { background: rgba(var(--accent-rgb), 0.16) !important; color: var(--accent-text) !important; border-color: rgba(var(--accent-rgb), 0.6) !important; }
.flt-export-btn:hover { background: rgba(var(--accent-rgb), 0.3) !important; color: var(--text-strong) !important; }
.filter-grid { display: grid; grid-template-columns: repeat(7, minmax(0, 1fr)); gap: 8px; }
.flt-field { display: flex; flex-direction: column; gap: 3px; min-width: 0; }
.flt-field span { font-size: 10.5px; color: var(--muted); font-weight: 600; letter-spacing: 0.06em; }
.flt-select {
  appearance: auto; width: 100%; font-family: inherit; font-size: 11.5px; color: var(--text);
  background: var(--ctrl-bg); border: 1px solid var(--border); border-radius: 0;
  padding: 5px 7px; outline: none; cursor: pointer;
}
.flt-select:focus, .flt-select.is-filtered { border-color: var(--accent); box-shadow: 0 0 0 1px rgba(var(--accent-rgb), 0.35); color: var(--accent-text); }
.flt-note { margin-top: 7px; font-size: 11px; color: var(--muted); }

/* Tactical Panel */
.tac-panel {
  background: var(--panel); border: 1px solid var(--border);
  padding: 13px 15px; position: relative; clip-path: var(--chamfer);
}
.tac-panel::before {
  content: ""; position: absolute; top: 0; right: 0; width: 28px; height: 26px; background: var(--alert);
  clip-path: polygon(0 0, 16px 0, 28px 12px, 28px 26px); pointer-events: none;
}
.tac-panel::after {
  content: ""; position: absolute; right: 0; bottom: 0; width: 16px; height: 16px; pointer-events: none;
  border-right: 1.5px solid var(--border-bright); border-bottom: 1.5px solid var(--border-bright);
}
.panel-head { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 8px; margin-bottom: 10px; border-bottom: 1px solid var(--line); padding-bottom: 8px; padding-right: 22px; }
.panel-title {
  margin: 0; font-size: 12.5px; font-weight: 700; color: var(--title-pill-text); letter-spacing: 0.08em;
  display: inline-flex; align-items: center; gap: 7px; padding: 2px 12px 2px 8px;
  background: var(--title-pill-bg); clip-path: polygon(0 0, 100% 0, calc(100% - 8px) 100%, 0 100%);
}
.panel-title::before { content: ""; width: 6px; height: 6px; background: var(--alert); flex: 0 0 auto; }
.panel-sub { font-size: 11px; color: var(--muted); letter-spacing: 0.04em; }

/* 3-Column Hero Command Deck */
.command-deck { display: grid; grid-template-columns: 355px minmax(0, 1fr) 405px; gap: 12px; align-items: start; }
.deck-rail { display: flex; flex-direction: column; gap: 12px; min-width: 0; }
.deck-center { display: flex; flex-direction: column; gap: 12px; min-width: 0; }

/* Chart Cards inside Panels */
.chart-card { background: var(--panel-deep); border: 1px solid var(--line); padding: 10px 12px; position: relative; }
.chart-card::before { content: ""; position: absolute; left: -1px; top: -1px; width: 12px; height: 12px; border-left: 1.5px solid var(--border-bright); border-top: 1.5px solid var(--border-bright); }
.chart-head { margin-bottom: 4px; }
.chart-title { margin: 0; font-size: 12.5px; color: var(--text-strong); font-weight: 700; letter-spacing: 0.06em; }
.chart-sub { margin: 2px 0 0; font-size: 10.5px; color: var(--muted); font-family: var(--mono); }
.map-stage .chart-card { padding: 4px; background: var(--hud-stage-bg); border-color: var(--border); }
.map-stage .chart-head { display: none; }

/* HUD perspective battle map */
.map-viewport { position: relative; width: 100%; }
.hud-map-stage {
  display: none; position: relative; width: 100%; height: 540px; overflow: hidden;
  background: var(--hud-stage-bg); border: 1px solid var(--border);
  cursor: grab; touch-action: none; user-select: none;
}
.hud-map-stage.is-dragging { cursor: grabbing; }
.map-viewport[data-map-mode="hud"] .chart-card { display: none; }
.map-viewport[data-map-mode="hud"] .hud-map-stage { display: block; }
#hud-camera { position: absolute; inset: 0; perspective-origin: 50% 50%; pointer-events: none; }
#hud-plane { position: absolute; left: 50%; top: 50%; transform-style: preserve-3d; will-change: transform; }
#hud-plane canvas { position: absolute; left: 0; top: 0; display: block; }
#hud-cols { position: absolute; left: 0; top: 0; transform-style: preserve-3d; pointer-events: none; }
.hud-col { position: absolute; left: 0; top: 0; transform-style: preserve-3d; }
.hud-ring { position: absolute; border-radius: 50%; border-style: solid; box-sizing: border-box; will-change: transform, opacity; }
#hud-overlay { position: absolute; left: 0; top: 0; pointer-events: none; }
.hud-scan { position: absolute; inset: 0; pointer-events: none; opacity: 0.28;
  background: repeating-linear-gradient(to bottom, rgba(255,255,255,0) 0px, rgba(255,255,255,0) 2px, rgba(0,0,0,0.2) 3px, rgba(0,0,0,0.2) 4px); }
body[data-theme="porcelain-light"] .hud-scan { opacity: 0.03; }
.hud-vig { position: absolute; inset: 0; pointer-events: none;
  background: radial-gradient(ellipse 86% 84% at 50% 50%, rgba(0,0,0,0) 46%, rgba(2,4,7,0.45) 78%, rgba(0,0,0,0.88) 100%); }
body[data-theme="porcelain-light"] .hud-vig {
  background: radial-gradient(ellipse 92% 88% at 50% 50%, rgba(255,255,255,0) 64%, rgba(15,41,72,0.12) 100%);
}
.hud-labels { position: absolute; inset: 0; pointer-events: none; overflow: hidden; }
.hud-label {
  position: absolute; transform: translate(-50%, 0); min-width: 158px; padding: 4px 14px 5px; font-family: inherit;
  background: var(--hud-label-bg); color: var(--text); text-align: center; cursor: pointer; pointer-events: auto;
  border: 0; border-top: 1px solid var(--border-bright); border-bottom: 1px solid var(--border);
  letter-spacing: 0.06em; transition: background 0.12s ease;
}
.hud-label::before, .hud-label::after { content: ""; position: absolute; top: 50%; width: 4px; height: 4px; margin-top: -2px; background: var(--alert); }
.hud-label::before { left: 6px; }
.hud-label::after { right: 6px; }
.hud-label-t { font-size: 11.5px; font-weight: 700; letter-spacing: 0.12em; color: var(--text-strong); white-space: nowrap; }
.hud-label-s { margin-top: 1px; font-family: var(--mono); font-size: 9.5px; color: var(--muted); letter-spacing: 0.06em; white-space: nowrap; }
.hud-label.primary { border-top-color: rgba(var(--accent-rgb), 0.85); border-bottom-color: rgba(var(--accent-rgb), 0.5); }
.hud-label.primary .hud-label-t { color: var(--accent-text); text-shadow: 0 0 10px rgba(var(--accent-rgb), 0.35); }
body[data-theme="porcelain-light"] .hud-label.primary .hud-label-t { text-shadow: none; }
.hud-label.iso { border-top-color: rgba(var(--alert-rgb), 0.85); border-bottom-color: rgba(var(--alert-rgb), 0.5); }
.hud-label.iso .hud-label-t { color: var(--alert-soft); }
.hud-label:hover { background: var(--hud-label-hover); }
.hud-label.selected { background: var(--hud-label-sel); box-shadow: 0 0 14px rgba(var(--accent-rgb), 0.35); }
.hud-tooltip {
  position: absolute; z-index: 8; pointer-events: none; max-width: 320px;
  background: var(--panel); border: 1px solid var(--border-bright); border-left: 3px solid var(--accent);
  padding: 8px 10px; font-size: 11.5px; color: var(--text); backdrop-filter: blur(10px);
}
.hud-tip-h { font-weight: 700; color: var(--accent-text); margin-bottom: 3px; letter-spacing: 0.06em; }
.hud-tip-s { font-family: var(--mono); font-size: 10.5px; color: var(--muted-alt); }
.hud-tip-l { margin-top: 2px; font-size: 11px; color: var(--muted-alt); }

/* Toolbar Controls */
.ctrl-group { display: flex; flex-wrap: wrap; align-items: center; gap: 4px; }
.ctrl-btn {
  appearance: none; cursor: pointer; font-family: inherit; position: relative;
  background: var(--ctrl-bg); color: var(--muted-alt); border: 1px solid var(--border); border-radius: 0;
  padding: 4px 11px; font-size: 11px; font-weight: 700; letter-spacing: 0.06em; transition: all 0.14s ease;
}
.ctrl-btn:hover { border-color: var(--border-bright); color: var(--text-strong); }
.ctrl-btn.is-active { background: var(--ctrl-active-bg); color: var(--ctrl-active-text); border-color: var(--ctrl-active-bg); }
.ctrl-btn.is-active::after { content: ""; position: absolute; left: 6px; right: 6px; bottom: -4px; height: 2px; background: var(--alert); }
.ctrl-btn:disabled { opacity: 0.4; cursor: not-allowed; }

.map-footer { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 8px; margin-top: 9px; padding-top: 8px; border-top: 1px solid var(--line); }
.legend-bar { display: flex; flex-wrap: wrap; align-items: center; gap: 14px; font-size: 10.5px; color: var(--muted); letter-spacing: 0.04em; }
.lg-dot { display: inline-block; width: 8px; height: 8px; margin-right: 5px; vertical-align: 0; }
.lg-dot.lg-primary { background: var(--accent); box-shadow: 0 0 6px var(--accent); }
.lg-dot.lg-normal { background: var(--silver); }
.lg-dot.lg-iso { background: var(--alert); box-shadow: 0 0 6px var(--alert); }
.lg-dot.lg-arc { background: transparent; border-top: 1px dashed var(--silver); height: 0; width: 14px; }
.city-chips { display: flex; flex-wrap: wrap; gap: 5px; }
.city-chip {
  appearance: none; cursor: pointer; font-family: var(--mono); border-radius: 0;
  background: var(--ctrl-bg); color: var(--muted-alt); border: 1px solid var(--border);
  padding: 3px 9px; font-size: 10.5px; transition: all 0.14s ease;
}
.city-chip:hover { border-color: var(--border-bright); color: var(--text-strong); }
.city-chip.is-active { background: rgba(var(--accent-rgb), 0.18); color: var(--accent-text); border-color: rgba(var(--accent-rgb), 0.75); font-weight: 700; }
.city-chip.is-dimmed { opacity: 0.4; }

/* Center Bottom Sub-grid */
.center-subgrid { display: grid; grid-template-columns: minmax(0, 1.25fr) minmax(0, 1fr); gap: 12px; align-items: stretch; }
.brief-box { display: flex; flex-direction: column; gap: 8px; font-size: 12px; }
.brief-kv { background: var(--panel-deep); border: 1px solid var(--line); border-left: 2px solid var(--accent); padding: 8px 10px; }
.brief-kv label { display: block; font-size: 10.5px; color: var(--accent-text); font-weight: 700; margin-bottom: 2px; letter-spacing: 0.06em; }
.brief-kv span { color: var(--text); display: block; }

/* Right Rail Queue & Target Dossier */
.queue-list { display: flex; flex-direction: column; gap: 6px; max-height: 235px; overflow-y: auto; padding-right: 4px; }
.queue-item {
  width: 100%; text-align: left; cursor: pointer; font-family: inherit; border-radius: 0;
  background: var(--panel-alt); border: 1px solid var(--border); padding: 7px 10px;
  color: var(--text); transition: all 0.14s ease; position: relative;
}
.queue-item:hover { border-color: var(--border-bright); }
.queue-item.is-selected { border-color: rgba(var(--accent-rgb), 0.72); background: rgba(var(--accent-rgb), 0.14); }
.queue-item.is-selected::before { content: ""; position: absolute; left: 0; top: 0; bottom: 0; width: 3px; background: var(--accent); }
.qi-top { display: flex; justify-content: space-between; align-items: center; gap: 6px; margin-bottom: 3px; }
.qi-name { font-size: 12.5px; font-weight: 700; color: var(--text-strong); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.qi-meta { font-size: 10.5px; color: var(--muted); display: flex; flex-wrap: wrap; gap: 8px; font-family: var(--mono); }

.t-badge { display: inline-block; padding: 1px 7px; font-size: 10px; font-weight: 700; white-space: nowrap; font-family: var(--mono); letter-spacing: 0.04em; }
.badge-p0 { background: rgba(var(--accent-rgb), 0.18); color: var(--accent-text); border: 1px solid rgba(var(--accent-rgb), 0.6); }
.badge-p1 { background: rgba(150, 170, 195, 0.14); color: var(--text); border: 1px solid var(--border-bright); }
.badge-p2 { background: rgba(150, 165, 182, 0.12); color: var(--muted); border: 1px solid var(--border); }
.badge-iso { background: rgba(var(--alert-rgb), 0.16); color: var(--alert-soft); border: 1px solid rgba(var(--alert-rgb), 0.55); }
.cid-chip { font-family: var(--mono); font-size: 10px; font-weight: 700; color: var(--title-pill-text); background: var(--title-pill-bg); padding: 1px 6px; }
.role-chip { font-size: 10.5px; color: var(--muted-alt); background: rgba(150, 165, 182, 0.14); padding: 1px 7px; }

.dossier-body { display: flex; flex-direction: column; gap: 10px; }
.dossier-badges { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; margin-bottom: 5px; }
.dossier-name { margin: 0; font-size: 16px; font-weight: 700; color: var(--text-strong); line-height: 1.3; letter-spacing: 0.04em; }
.dossier-meta { font-size: 11px; color: var(--muted); margin-top: 2px; }
.dossier-metrics { display: grid; grid-template-columns: repeat(3, 1fr); gap: 8px; }
.dm-item { background: var(--panel-deep); border: 1px solid var(--line); padding: 6px 8px; text-align: center; }
.dm-item span { display: block; font-size: 10px; color: var(--muted); letter-spacing: 0.06em; }
.dm-item strong { display: block; font-family: var(--mono); font-style: italic; font-size: 14px; color: var(--accent-text); margin-top: 1px; }
.dossier-grid { display: flex; flex-direction: column; gap: 7px; max-height: 415px; overflow-y: auto; padding-right: 4px; }
.df-block { background: var(--panel-deep); border: 1px solid var(--line); border-left: 2px solid var(--border-bright); padding: 7px 10px; }
.df-block.warn-block { border-left-color: var(--alert); background: var(--warn-bg); }
.df-block label { display: block; font-size: 10.5px; color: var(--accent-text); font-weight: 700; margin-bottom: 3px; letter-spacing: 0.06em; }
.df-block.warn-block label { color: var(--alert-label); }
.df-block p { margin: 0; font-size: 12px; color: var(--text); }
.accent-cyan { color: var(--accent-text) !important; font-weight: 600; }
.muted-small { font-size: 11px !important; color: var(--muted) !important; }
.q-list { margin: 0; padding-left: 18px; font-size: 12px; color: var(--text); }
.q-list li { margin-bottom: 3px; }
.url-list { display: flex; flex-direction: column; gap: 3px; margin-top: 4px; }
.intel-link { color: var(--accent-text); font-size: 11px; text-decoration: none; word-break: break-all; }
.intel-link:hover { text-decoration: underline; color: var(--accent); }

/* Lower Full-Width Sections */
.ops-stack { display: flex; flex-direction: column; gap: 12px; margin-top: 12px; }
.ops-toolbar { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 10px; margin-bottom: 8px; }
.search-input {
  background: var(--ctrl-bg); border: 1px solid var(--border); color: var(--text-strong); border-radius: 0;
  padding: 6px 11px; font-size: 12px; width: 280px; outline: none; font-family: inherit;
}
.search-input:focus { border-color: var(--accent); box-shadow: 0 0 0 1px rgba(var(--accent-rgb), 0.3); }
.table-wrap { overflow-x: auto; border: 1px solid var(--line); }
.data-table { width: 100%; border-collapse: collapse; font-size: 12px; }
.data-table th {
  background: var(--table-head-bg); color: var(--table-head-text); text-align: left; letter-spacing: 0.06em;
  padding: 9px 10px; font-weight: 700; white-space: nowrap; border-bottom: 2px solid rgba(var(--accent-rgb), 0.55);
}
.data-table td { padding: 8px 10px; border-bottom: 1px solid var(--line); vertical-align: top; color: var(--text); }
.data-table tbody tr:nth-child(even) { background: var(--table-stripe); }
.data-table tbody tr:hover { background: rgba(var(--accent-rgb), 0.08); cursor: pointer; }
.data-table tbody tr.is-selected-row { background: rgba(var(--accent-rgb), 0.14); }
.ops-pager { display: flex; flex-wrap: wrap; justify-content: flex-end; align-items: center; gap: 10px; margin-top: 10px; }

.two-col-grid { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 12px; align-items: start; }
.summary-lead { margin: 0 0 8px; font-size: 13px; color: var(--text); }
.summary-list { margin: 8px 0 12px; padding-left: 18px; font-size: 12.5px; color: var(--muted-alt); }
.summary-list li { margin-bottom: 5px; }
.insight-card { border-left: 2px solid var(--accent); background: var(--panel-deep); padding: 10px 12px; margin-bottom: 8px; font-size: 12px; }
.insight-card strong { color: var(--accent-text); display: block; margin-bottom: 3px; letter-spacing: 0.04em; }
.insight-interp { color: var(--muted); margin-top: 2px; }
.tam-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 10px; margin-bottom: 12px; }
.tam-card { background: var(--panel-deep); border: 1px solid var(--border); border-left: 3px solid var(--accent); padding: 10px 12px; }
.tam-card.is-channel { border-left-color: var(--silver); }
.tam-tag { font-size: 10.5px; color: var(--accent-text); font-weight: 700; letter-spacing: 0.05em; }
.tam-val { font-family: var(--mono); font-size: 22px; font-weight: 700; color: var(--text-strong); margin: 2px 0 4px; }
.tam-lbl { font-size: 12px; font-weight: 600; color: var(--text); }
.tam-desc { font-size: 11px; color: var(--muted); margin-top: 2px; }
.risk-kpi-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); gap: 10px; margin-bottom: 12px; }
.risk-kpi-card { background: var(--panel-deep); border: 1px solid var(--border); border-left: 3px solid var(--silver); padding: 9px 12px; }
.risk-kpi-card.is-redline { border-left-color: var(--alert); background: var(--warn-bg); }
.risk-kpi-card.is-watch { border-left-color: var(--accent); }
.risk-kpi-card.is-hist { border-left-color: var(--green); }
.risk-kpi-card.is-clean { border-left-color: var(--silver); }
.risk-kpi-lbl { font-size: 11px; color: var(--muted); font-weight: 600; }
.risk-kpi-val { font-family: var(--mono); font-size: 22px; font-weight: 700; color: var(--text-strong); margin: 2px 0; }
.risk-kpi-sub { font-size: 10.5px; color: var(--muted-alt); }
.dsl-details summary { cursor: pointer; color: var(--accent-text); font-size: 12px; font-weight: 600; margin-top: 10px; }
.dsl-box { background: var(--panel-solid); color: var(--muted-alt); border: 1px solid var(--line); padding: 12px 14px; font-family: var(--mono); font-size: 11px; overflow-x: auto; white-space: pre-wrap; word-break: break-all; margin-top: 8px; }
.is-hidden { display: none !important; }

/* Scrollbars */
::-webkit-scrollbar { width: 4px; height: 4px; }
::-webkit-scrollbar-track { background: transparent; }
::-webkit-scrollbar-thumb { background: rgba(180, 198, 218, 0.22); border-radius: 2px; }
::-webkit-scrollbar-thumb:hover { background: rgba(var(--accent-rgb), 0.52); }
.flt-select option { background: var(--option-bg); color: var(--text); }

.hud-only { display: none; }
.layout-toggle-btn {
  background: rgba(var(--accent-rgb), 0.16) !important; color: var(--accent-text) !important;
  border-color: rgba(var(--accent-rgb), 0.72) !important;
}
.layout-toggle-btn:hover { background: rgba(var(--accent-rgb), 0.30) !important; color: var(--text-strong) !important; }
.layout-toggle-btn.is-active {
  background: rgba(var(--accent-rgb), 0.24) !important; color: var(--text-strong) !important;
  border-color: rgba(var(--accent-rgb), 0.90) !important;
}
.hud-top-dock { display: block; }
@media (max-width: 1440px) {
  .filter-grid { grid-template-columns: repeat(4, minmax(0, 1fr)); }
}
@media (max-width: 1280px) {
  .kpi-strip { grid-template-columns: repeat(3, minmax(0, 1fr)); }
  .command-deck { grid-template-columns: 1fr; }
  .center-subgrid, .two-col-grid { grid-template-columns: 1fr; }
}
@media (max-width: 720px) {
  .kpi-strip { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .filter-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .search-input { width: 100%; }
  .hud-map-stage { height: 420px; }
}

/* Full-Viewport HUD Big-Screen Layout (Default JS Mode; No-JS & Print stay in Report View) */
body[data-view-layout="hud-screen"] { height: 100vh; overflow: hidden; }
body[data-view-layout="hud-screen"] .hud-only { display: inline-flex; align-items: center; }
body[data-view-layout="hud-screen"] .report-only { display: none !important; }
body[data-view-layout="hud-screen"] .hud-corner { width: 16px; height: 16px; z-index: 61; }
body[data-view-layout="hud-screen"] .hud-corner.tl { left: 5px; top: 4px; }
body[data-view-layout="hud-screen"] .hud-corner.tr { right: 5px; top: 4px; }
body[data-view-layout="hud-screen"] .hud-corner.bl { left: 5px; bottom: 4px; }
body[data-view-layout="hud-screen"] .hud-corner.br { right: 5px; bottom: 4px; }
body[data-view-layout="hud-screen"] .war-shell,
body[data-view-layout="hud-screen"] #sec-warroom,
body[data-view-layout="hud-screen"] .deck-center { position: static; max-width: none; margin: 0; padding: 0; }
body[data-view-layout="hud-screen"] .map-stage {
  position: static !important; clip-path: none !important; padding: 0 !important; margin: 0 !important;
  border: 0 !important; background: transparent !important;
}
body[data-view-layout="hud-screen"] .map-stage::before,
body[data-view-layout="hud-screen"] .map-stage::after { display: none !important; }
body[data-view-layout="hud-screen"] #map-viewport { position: fixed; inset: 0; width: 100vw; height: 100vh; z-index: 1; }
body[data-view-layout="hud-screen"] .hud-map-stage { width: 100%; height: 100%; border: 0; }
body[data-view-layout="hud-screen"] .map-stage .chart-card { width: 100%; height: 100%; margin: 0; padding: 0; border: 0; background: var(--hud-stage-bg); }
body[data-view-layout="hud-screen"] .map-stage .chart-frame { --chart-height: 100vh !important; height: 100vh !important; }

/* Frosted glass surface & translucent inner controls */
body[data-view-layout="hud-screen"] .cmd-header,
body[data-view-layout="hud-screen"] .kpi-card,
body[data-view-layout="hud-screen"] #sec-filter-bar,
body[data-view-layout="hud-screen"] .map-stage > .panel-head,
body[data-view-layout="hud-screen"] .rail-left .tac-panel,
body[data-view-layout="hud-screen"] .rail-right .tac-panel,
body[data-view-layout="hud-screen"] .map-stage > .map-footer {
  background: var(--glass-bg);
  backdrop-filter: blur(16px) saturate(135%);
  -webkit-backdrop-filter: blur(16px) saturate(135%);
  border-color: var(--border-glass);
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.08), 0 8px 26px rgba(0, 0, 0, 0.22);
}
body[data-view-layout="hud-screen"] .flt-select,
body[data-view-layout="hud-screen"] .search-input,
body[data-view-layout="hud-screen"] .ctrl-btn:not(.is-active):not(.layout-toggle-btn),
body[data-view-layout="hud-screen"] .cmd-nav,
body[data-view-layout="hud-screen"] .city-chip:not(.is-active) {
  background: var(--glass-btn);
  border-color: var(--border-glass);
}
body[data-view-layout="hud-screen"] .kicker-pill,
body[data-view-layout="hud-screen"] .ai-pill-ok,
body[data-view-layout="hud-screen"] .ai-pill-pend,
body[data-view-layout="hud-screen"] .demo-pill {
  background: var(--glass-input);
}

/* Hide outer native scrollbars cleanly while keeping wheel/trackpad scrolling */
body[data-view-layout="hud-screen"] .rail-left,
body[data-view-layout="hud-screen"] .rail-right,
body[data-view-layout="hud-screen"] .map-stage > .map-footer .city-chips {
  scrollbar-width: none;
  -ms-overflow-style: none;
}
body[data-view-layout="hud-screen"] .rail-left::-webkit-scrollbar,
body[data-view-layout="hud-screen"] .rail-right::-webkit-scrollbar,
body[data-view-layout="hud-screen"] .map-stage > .map-footer .city-chips::-webkit-scrollbar {
  width: 0;
  height: 0;
  display: none;
}

body[data-view-layout="hud-screen"] .hud-top-dock {
  position: fixed; top: 8px; left: 14px; right: 14px; z-index: 32;
  display: flex; flex-direction: column; gap: 6px; pointer-events: none;
}
body[data-view-layout="hud-screen"] .cmd-header,
body[data-view-layout="hud-screen"] .kpi-strip,
body[data-view-layout="hud-screen"] #sec-filter-bar { pointer-events: auto; }
body[data-view-layout="hud-screen"] .cmd-header {
  padding: 6px 14px; flex-wrap: nowrap; gap: 10px;
}
body[data-view-layout="hud-screen"] .cmd-title-wrap {
  min-width: 0; flex: 1 1 auto; display: flex; align-items: center; gap: 10px; overflow: hidden;
}
body[data-view-layout="hud-screen"] .cmd-badges { margin-bottom: 0; flex-shrink: 0; flex-wrap: nowrap; }
body[data-view-layout="hud-screen"] .kicker-pill,
body[data-view-layout="hud-screen"] .ai-pill-ok,
body[data-view-layout="hud-screen"] .ai-pill-pend,
body[data-view-layout="hud-screen"] .demo-pill { font-size: 10px; padding: 2px 10px 2px 14px; }
body[data-view-layout="hud-screen"] .cmd-title-wrap h1 {
  font-size: 14.5px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; letter-spacing: 0.04em;
}
body[data-view-layout="hud-screen"] .cmd-abstract,
body[data-view-layout="hud-screen"] .cmd-meta { display: none; }
body[data-view-layout="hud-screen"] .cmd-actions { flex-shrink: 0; flex-wrap: nowrap; gap: 5px; }
body[data-view-layout="hud-screen"] .cmd-actions .ctrl-btn,
body[data-view-layout="hud-screen"] .cmd-actions .cmd-nav { padding: 4px 9px; font-size: 11px; white-space: nowrap; }

body[data-view-layout="hud-screen"] .kpi-strip {
  margin: 0; gap: 8px; grid-template-columns: repeat(5, minmax(0, 1fr));
}
body[data-view-layout="hud-screen"] .kpi-card {
  display: flex; align-items: baseline; justify-content: space-between; gap: 8px; padding: 4px 12px;
}
body[data-view-layout="hud-screen"] .kpi-card::after,
body[data-view-layout="hud-screen"] .kpi-hint { display: none; }
body[data-view-layout="hud-screen"] .kpi-label { font-size: 10.5px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
body[data-view-layout="hud-screen"] .kpi-value { font-size: 17px; margin: 0; white-space: nowrap; }

body[data-view-layout="hud-screen"] #sec-filter-bar { margin: 0; padding: 6px 14px; }
body[data-view-layout="hud-screen"] .filter-head { margin-bottom: 5px; padding-right: 18px; }
body[data-view-layout="hud-screen"] .filter-grid { grid-template-columns: repeat(7, minmax(0, 1fr)); gap: 6px; }
body[data-view-layout="hud-screen"] .flt-select { padding: 3px 6px; font-size: 11px; height: 25px; }
body[data-view-layout="hud-screen"] .flt-search-box { width: 205px !important; padding: 4px 8px !important; }
body[data-view-layout="hud-screen"] .flt-note { display: none; }
body[data-view-layout="hud-screen"][data-hud-filter="closed"] #sec-filter-bar { display: none !important; }

body[data-view-layout="hud-screen"] .map-stage > .panel-head {
  position: fixed; top: var(--hud-top-offset, 182px); left: 50%; transform: translateX(-50%); z-index: 28;
  margin: 0; padding: 5px 10px;
  width: max-content; max-width: calc(100vw - 40px); clip-path: var(--chamfer);
}
body[data-view-layout="hud-screen"] .map-head-title { display: none; }

body[data-view-layout="hud-screen"] .rail-left {
  position: fixed; left: 14px; top: var(--hud-top-offset, 182px); bottom: 14px; width: 304px; z-index: 25;
  overflow-y: auto; padding-right: 2px;
}
body[data-view-layout="hud-screen"] .rail-left .tac-panel { padding: 8px 10px; }
body[data-view-layout="hud-screen"] .rail-left .panel-head { margin-bottom: 6px; padding-bottom: 5px; }
body[data-view-layout="hud-screen"] .rail-left .chart-card {
  padding: 7px 9px; background: var(--glass-card); border-color: var(--line);
}
body[data-view-layout="hud-screen"] .rail-left .chart-frame { --chart-height: 152px !important; height: 152px !important; }
body[data-view-layout="hud-screen"][data-hud-left="closed"] .rail-left { display: none !important; }

body[data-view-layout="hud-screen"] .rail-right {
  position: fixed; right: 14px; top: var(--hud-top-offset, 182px); bottom: 14px; width: 336px; z-index: 25;
  overflow-y: auto; gap: 9px; padding-left: 2px;
}
body[data-view-layout="hud-screen"] .rail-right .tac-panel { padding: 9px 10px; }
body[data-view-layout="hud-screen"] .rail-right .panel-title { font-size: 11.5px; white-space: nowrap; }
body[data-view-layout="hud-screen"] .rail-right .queue-list { max-height: 170px; }
body[data-view-layout="hud-screen"] .rail-right .queue-item {
  background: var(--glass-item); border-color: var(--line);
}
body[data-view-layout="hud-screen"] .rail-right .queue-item.is-selected {
  background: var(--glass-card-sel); border-color: rgba(var(--accent-rgb), 0.72);
}
body[data-view-layout="hud-screen"] .rail-right .dossier-grid { max-height: 300px; }
body[data-view-layout="hud-screen"] .rail-right .dm-item,
body[data-view-layout="hud-screen"] .rail-right .df-block {
  background: var(--glass-card); border-color: var(--line);
}
body[data-view-layout="hud-screen"] .rail-right .df-block.warn-block {
  background: var(--warn-glass-bg);
}
body[data-view-layout="hud-screen"][data-hud-right="closed"] .rail-right { display: none !important; }

body[data-view-layout="hud-screen"] .map-stage > .map-footer {
  position: fixed; bottom: 12px; left: 328px; right: 360px; z-index: 26;
  margin: 0; padding: 6px 12px;
  flex-direction: column; align-items: stretch; gap: 5px;
}
body[data-view-layout="hud-screen"] .map-stage > .map-footer .city-chips { flex-wrap: nowrap; overflow-x: auto; padding-bottom: 2px; }
body[data-view-layout="hud-screen"] .map-stage > .map-footer .city-chip { flex: 0 0 auto; }
body[data-view-layout="hud-screen"][data-hud-left="closed"] .map-stage > .map-footer { left: 14px; }
body[data-view-layout="hud-screen"][data-hud-right="closed"] .map-stage > .map-footer { right: 14px; }

body[data-view-layout="hud-screen"][data-hud-clean="1"] .kpi-strip,
body[data-view-layout="hud-screen"][data-hud-clean="1"] #sec-filter-bar,
body[data-view-layout="hud-screen"][data-hud-clean="1"] .rail-left,
body[data-view-layout="hud-screen"][data-hud-clean="1"] .rail-right,
body[data-view-layout="hud-screen"][data-hud-clean="1"] .map-stage > .map-footer { display: none !important; }

body[data-view-layout="hud-screen"] .center-icp-panel,
body[data-view-layout="hud-screen"] .ops-stack { display: none; }

@media (max-width: 1520px) {
  body[data-view-layout="hud-screen"] .cmd-badges .ai-pill-ok,
  body[data-view-layout="hud-screen"] .cmd-badges .ai-pill-pend { display: none; }
}
@media (max-width: 1320px) {
  body[data-view-layout="hud-screen"] .cmd-actions .cmd-nav[href="#sec-insights"],
  body[data-view-layout="hud-screen"] .cmd-actions .cmd-nav[href="#sec-caliber"] { display: none; }
}
@media (prefers-reduced-motion: reduce) {
  * { transition: none !important; }
  html { scroll-behavior: auto; }
}
.hl-tag, .hl-num, .hl-kw, .hl-up, .hl-warn, .hl-risk, .hl-act {
  padding: 0 4px;
  border-radius: 3px;
  font-weight: 700;
  -webkit-print-color-adjust: exact;
  print-color-adjust: exact;
}
.hl-tag { background: rgba(var(--accent-rgb), 0.22); color: var(--accent-text); }
.hl-num { background: rgba(216, 226, 236, 0.16); color: var(--text-strong); font-variant-numeric: tabular-nums; }
.hl-kw { background: rgba(56, 189, 248, 0.18); color: #bae6fd; }
.hl-up { background: rgba(34, 197, 94, 0.20); color: #bbf7d0; }
.hl-warn { background: rgba(245, 158, 11, 0.22); color: #fde68a; }
.hl-risk { background: rgba(var(--alert-rgb), 0.22); color: var(--alert-soft); }
.hl-act { background: rgba(167, 139, 250, 0.22); color: #ddd6fe; }
body[data-theme="porcelain-light"] .hl-tag { background: #e6f0fa; color: #0b4a82; }
body[data-theme="porcelain-light"] .hl-num { background: #eef4fb; color: #0c2d52; }
body[data-theme="porcelain-light"] .hl-kw { background: #e6f6f5; color: #0e5f5c; }
body[data-theme="porcelain-light"] .hl-up { background: #e7f6ee; color: #0c6b3f; }
body[data-theme="porcelain-light"] .hl-warn { background: #fef5e6; color: #93570b; }
body[data-theme="porcelain-light"] .hl-risk { background: #fdecec; color: #9b1c1c; }
body[data-theme="porcelain-light"] .hl-act { background: #f0ecfe; color: #4c2889; }

@page {
  size: A4 portrait;
  margin: 12mm 10mm 13mm;
}
@media print {
  html, body, body[data-view-layout="hud-screen"] { height: auto !important; overflow: visible !important; background: #fff !important; color: #0f172a !important; font-size: 9pt; }
  body::before, body::after, .hud-corner, .hud-only, .report-sticky-nav, .theme-popover { display: none !important; }
  .war-shell, body[data-view-layout="hud-screen"] .war-shell { max-width: 100%; padding: 0; position: static; }
  .hud-top-dock, body[data-view-layout="hud-screen"] .hud-top-dock { position: static !important; display: block !important; }
  body[data-view-layout="hud-screen"] .cmd-header,
  body[data-view-layout="hud-screen"] .rail-left,
  body[data-view-layout="hud-screen"] .rail-right,
  body[data-view-layout="hud-screen"] .map-stage > .panel-head,
  body[data-view-layout="hud-screen"] .map-stage > .map-footer,
  body[data-view-layout="hud-screen"] #map-viewport { position: static !important; width: auto !important; height: auto !important; transform: none !important; }
  body[data-view-layout="hud-screen"] .center-icp-panel,
  body[data-view-layout="hud-screen"] .ops-stack,
  body[data-view-layout="hud-screen"] .cmd-abstract,
  body[data-view-layout="hud-screen"] .cmd-meta,
  body[data-view-layout="hud-screen"] .kpi-hint { display: block !important; }
  body[data-view-layout="hud-screen"] .kpi-strip { display: grid !important; }
  .cmd-header, .tac-panel, .kpi-card { clip-path: none !important; -webkit-print-color-adjust: exact; print-color-adjust: exact; }
  .cmd-header { background: #0f2942 !important; color: #fff !important; padding: 14px 16px !important; border-radius: 6px; margin-bottom: 10px; }
  .cmd-title-wrap h1, .cmd-abstract, .cmd-meta { color: #f8fafc !important; }
  .cmd-header .hl-tag, .cmd-header .hl-num, .cmd-header .hl-kw, .cmd-header .hl-up, .cmd-header .hl-warn, .cmd-header .hl-risk, .cmd-header .hl-act { background: rgba(255,255,255,0.18) !important; color: #fff !important; }
  .cmd-actions, .ctrl-group, .city-chips, .ops-toolbar, .queue-list, .filter-bar, .hud-map-stage, .ops-pager, .dsl-details { display: none !important; }
  .map-viewport .chart-card { display: block !important; }
  .command-deck, .center-subgrid, .two-col-grid { display: block !important; }
  .tac-panel, .chart-card, .kpi-card, .insight-card, .df-block { background: #fff !important; color: #0f172a !important; border: 1px solid #cbd5e1 !important; box-shadow: none !important; margin-bottom: 10px; break-inside: avoid; }
  #sec-follow-up, #sec-core, #sec-caliber { break-inside: auto !important; }
  .tac-panel::before, .tac-panel::after { display: none !important; }
  .panel-title { background: #0f2942 !important; color: #fff !important; }
  .panel-sub, .kpi-label, .kpi-hint, .dossier-meta, .df-block label, .muted-small { color: #475569 !important; }
  .kpi-value, .dossier-name, .df-block p, .summary-lead, .summary-list li, .insight-card, .insight-interp { color: #0f172a !important; text-shadow: none !important; }
  .hl-tag { background: #e6f0fa !important; color: #0b4a82 !important; }
  .hl-num { background: #eef4fb !important; color: #0c2d52 !important; }
  .hl-kw { background: #e6f6f5 !important; color: #0e5f5c !important; }
  .hl-up { background: #e7f6ee !important; color: #0c6b3f !important; }
  .hl-warn { background: #fef5e6 !important; color: #93570b !important; }
  .hl-risk { background: #fdecec !important; color: #9b1c1c !important; }
  .hl-act { background: #f0ecfe !important; color: #4c2889 !important; }
  .table-wrap { overflow: visible !important; }
  .chart-card { overflow: hidden !important; }
  .rail-right > .tac-panel:first-child { display: none !important; }
  .chart-static { display: block !important; text-align: center !important; }
  .chart-static svg { width: 100% !important; max-width: 680px !important; max-height: 300px !important; height: auto !important; }
  .map-viewport .chart-static svg { max-height: 440px !important; }
  .rail-left .chart-static svg text, .rail-left .chart-static svg tspan,
  .center-icp-panel .chart-static svg text, .center-icp-panel .chart-static svg tspan { fill: #1e293b !important; }
  .data-table { font-size: 7.4pt !important; width: 100% !important; border-collapse: collapse; }
  .data-table th { background: #0f2942 !important; color: #fff !important; padding: 4px 5px !important; -webkit-print-color-adjust: exact; print-color-adjust: exact; }
  .data-table td { color: #0f172a !important; border-color: #cbd5e1 !important; padding: 4px 5px !important; word-break: break-word; overflow-wrap: anywhere; }
  .data-table tr { break-inside: avoid; }
}
.prospect-overview { display:grid; grid-template-columns: 1.05fr 1fr; gap:20px 40px; padding:18px 28px; margin:0 0 16px; background:var(--panel); }
.prospect-overview dl { display:flex; flex-wrap:wrap; gap:16px 32px; align-items:center; margin:0; }
.prospect-overview dt { color:var(--muted-alt); font-size:.81rem; }
.prospect-overview dd { margin:1px 0 0; color:var(--text-strong); font-size:1.45rem; font-weight:700; font-variant-numeric:tabular-nums; white-space:nowrap; }
.prospect-guide { align-self:center; color:var(--muted-alt); font-size:.88rem; }
.prospect-guide p { margin:0 0 8px; }
.prospect-guide a { display:inline-block; margin:0 18px 4px 0; color:var(--accent-text); font-weight:700; text-decoration:underline; text-underline-offset:4px; }
#sec-tam-sourcing { scroll-margin-top:80px; }
@media screen {
  body[data-view-layout="report"]::before, body[data-view-layout="report"]::after,
  body[data-view-layout="report"] .hud-corner { display:none; }
  body[data-view-layout="report"] .cmd-header { clip-path:none; padding:clamp(16px, 4vw, 40px) clamp(14px, 5vw, 58px) 20px; border:0; }
  body[data-view-layout="report"] .cmd-header::before,
  body[data-view-layout="report"] .kicker-pill::before { display:none; }
  body[data-view-layout="report"] .cmd-title-wrap { min-width:0; }
  body[data-view-layout="report"] .cmd-title-wrap h1 { font-size:clamp(1.5rem, 3vw, 2.65rem); letter-spacing:0; overflow-wrap:anywhere; max-width:30em; }
  body[data-view-layout="report"] .cmd-abstract { font-size:clamp(.91rem, 1.2vw, 1.06rem); margin-top:9px; }
  body[data-view-layout="report"] .kicker-pill { clip-path:none; padding:0; background:transparent; border:none; font-size:.79rem; }
  body[data-view-layout="report"] .report-sticky-nav { clip-path:none; box-shadow:none; border:0; border-bottom:1px solid var(--border); }
  body[data-view-layout="report"] .sticky-brand { flex:0 0 auto; padding-right:12px; }
  body[data-theme="porcelain-light"][data-view-layout="report"] { background-image:none; }
  body[data-theme="porcelain-light"][data-view-layout="report"][data-prospect-scene="channels"] .cmd-header {
    background:#f6ede4; border-top:4px solid #a46138;
  }
  body[data-theme="porcelain-light"][data-view-layout="report"][data-prospect-scene="channels"] .prospect-overview {
    background:#fffaf5; border-bottom:1px solid #dac8b9;
  }
  body[data-theme="porcelain-light"][data-view-layout="report"][data-prospect-scene="region"] .cmd-header {
    background:#183c3a; color:#f0f7f4;
  }
  body[data-theme="porcelain-light"][data-view-layout="report"][data-prospect-scene="region"] .cmd-header :is(h1,.cmd-abstract,.cmd-meta,.kicker-pill) {
    color:#f0f7f4;
  }
  body[data-theme="porcelain-light"][data-view-layout="report"][data-prospect-scene="region"] .prospect-overview {
    background:#edf5f0; border-bottom:1px solid #c3dcd3;
  }
}
@media screen and (max-width:760px) {
  .prospect-overview { grid-template-columns:1fr; gap:12px; padding:14px; }
  .prospect-overview dl { gap:8px 18px; }
  body[data-view-layout="report"] .sticky-brand { display:none; }
}
@media print {
  .prospect-guide { display:none; }
  .prospect-overview { display:block; padding:8px 0; background:#fff; break-inside:avoid; }
  .prospect-overview :is(dt,dd) { color:#0f172a; }
}
"""

_BOOTSTRAP_JS = r"""(function(){
  if(typeof echarts!=='undefined' && typeof HANDAAS_CHINA_GEO!=='undefined'){
    try{echarts.registerMap('china', HANDAAS_CHINA_GEO);}catch(ignored){}
  }

  var mapChart=null;
  var allCharts=[];
  var chartEntries=[];
  var lastMapGeo=null;
  if(typeof echarts!=='undefined' && typeof handaasChartOption==='function'){
    var frames=document.querySelectorAll('.chart-frame');
    for(var i=0;i<frames.length;i++){
      var frame=frames[i];
      var canvas=frame.querySelector('.chart-canvas');
      if(!canvas){continue;}
      try{
        var spec=JSON.parse(canvas.getAttribute('data-spec')||'{}');
        var opt=handaasChartOption(spec, true);
        if(!opt){continue;}
        var chart=echarts.init(canvas,null,{renderer:'svg'});
        chart.setOption(opt);
        frame.setAttribute('data-chart-state','ready');
        var isMapCanvas=(canvas.getAttribute('data-role')==='battle-map' || spec.type==='china_map');
        allCharts.push(chart);
        chartEntries.push({chart:chart, spec:spec, isMap:isMapCanvas});
        if(isMapCanvas){
          mapChart=chart;
        }
      }catch(err){
        var st=frame.querySelector('.chart-status');
        if(st){st.textContent='交互层未启用，已保留静态矢量地图与图表';}
      }
    }
  }

  var D=(typeof WAR_ROOM_DATA!=='undefined' && WAR_ROOM_DATA)?WAR_ROOM_DATA:{};
  var ALL_RECS=Array.isArray(D.all_records)?D.all_records:[];
  var state={
    theme: 'hud-obsidian',
    layout: 'report',
    hudPanels: {filter: true, left: true, right: true, clean: false},
    dim: '2d',
    view: D.default_view || 'focus',
    tier: 'all',
    city: 'all',
    scale: 'all',
    capital: 'all',
    industry: 'all',
    qual: 'all',
    role: 'all',
    hits: 0,
    enrich: 'all',
    search: '',
    page: 1,
    pageSize: 50,
    selectedId: D.default_target_id || ''
  };
  var activeFilteredRecs=ALL_RECS;

  var THEME_ORDER=['hud-obsidian','cyber-cyan','emerald-radar','royal-gold','porcelain-light'];
  var THEMES={
    'hud-obsidian':{
      label:'深色橙', dot:'#ff9224', isLight:false,
      chartPalette:['#ff9224','#d8e2ec','#9aa7b6','#ff2a3a','#64748b','#ffb868'],
      funnelColors:['#d8e2ec','#ff9224','#ff6f1e','#9aa7b6','#ff2a3a','#475569'],
      map2d:{
        land:'#2b3440', land_border:'rgba(195,212,232,0.34)', emphasis_label:'#f8fafc', hover:'#3a4656',
        active_land:'#4a3822', active_border:'#ffb868',
        beacon_map:'#ff9224', beacon_ring:'#ff9224', halo_fill:'rgba(255,146,36,0.28)',
        arc_color:'#d8e2ec', arc_effect:'#ffb868',
        beacon_text:'#eef4fa', beacon_bg:'rgba(12,18,24,0.88)', beacon_border:'rgba(220,232,244,0.45)',
        beacon_a:'#ff9224', beacon_b:'#d8e2ec', beacon_iso:'#ff2a3a',
        arc_primary:'#d8e2ec', arc_secondary:'#9aa7b6',
        prov_hi:'#5a4a3a', prov_mid:'#4a4238', prov_lo:'#3d3b38', prov_border:'#ffb868'
      },
      hud:{
        isLight:false,
        ocean:'#06080b', oceanInner:'rgba(30,42,56,0.32)', oceanMid:'rgba(14,20,28,0.14)', oceanOuter:'rgba(3,5,8,0.7)',
        grid:'rgba(140,170,205,0.08)', dotRGB:'218,232,248',
        worldGrad:['#222830','#2b333d','#20262e'], worldStroke:'rgba(170,190,210,0.40)',
        chinaGrad:['#2b3440','#364150','#2c3542'], provStroke:'rgba(195,212,232,0.34)',
        activeRGB:'255,146,36', activeStrokeRGB:'255,170,80',
        outlineOuter:'rgba(160,195,228,0.25)', outlineInner:'rgba(215,230,245,0.78)',
        dashFill:'rgba(205,224,242,0.75)', dashStroke:'rgba(215,232,248,0.85)',
        primaryRGB:'255,148,42', primarySoftRGB:'255,185,95', accentHex:'#ff9224', accentSoft:'#ffd296',
        alertRGB:'255,42,58', alertSoftHex:'#ff8a96', alertHex:'#ff2a3a',
        silverRGB:'216,226,236', arcColor:'rgba(216,226,236,0.38)',
        tabBg:'rgba(18,24,32,0.72)', tabBorder:'rgba(190,206,224,0.45)', tabText:'#d8e2ec', tabSub:'rgba(180,195,212,0.78)',
        bracketStroke:'rgba(222,232,242,0.82)', rulerColor:'rgba(220,232,244,0.78)', rulerMuted:'rgba(205,220,235,0.75)',
        boxBg:'rgba(12,18,24,0.88)', boxStroke:'rgba(220,232,244,0.65)', boxText:'#eef4fa',
        hintColor:'rgba(174,184,196,0.62)', gaugeTrack:'rgba(170,188,206,0.22)',
        gaugeText:'#e8eef5', gaugeSub:'rgba(180,194,210,0.82)', pingText:'rgba(255,196,202,0.85)',
        selBracket:'#eef4fa', dotCenter:'#ffb868'
      }
    },
    'cyber-cyan':{
      label:'深色蓝', dot:'#22d3ee', isLight:false,
      chartPalette:['#22d3ee','#38bdf8','#a5f3fc','#f43f5e','#64748b','#818cf8'],
      funnelColors:['#bae6fd','#22d3ee','#0284c7','#7dd3fc','#f43f5e','#475569'],
      map2d:{
        land:'#102238', land_border:'rgba(125,211,252,0.34)', emphasis_label:'#f0f9ff', hover:'#163252',
        active_land:'#103858', active_border:'#67e8f9',
        beacon_map:'#22d3ee', beacon_ring:'#22d3ee', halo_fill:'rgba(34,211,238,0.28)',
        arc_color:'#bae6fd', arc_effect:'#67e8f9',
        beacon_text:'#ecfeff', beacon_bg:'rgba(6,15,29,0.90)', beacon_border:'rgba(125,211,252,0.48)',
        beacon_a:'#22d3ee', beacon_b:'#bae6fd', beacon_iso:'#f43f5e',
        arc_primary:'#bae6fd', arc_secondary:'#7dd3fc',
        prov_hi:'#174970', prov_mid:'#133b5b', prov_lo:'#0e2c44', prov_border:'#67e8f9'
      },
      hud:{
        isLight:false,
        ocean:'#040a14', oceanInner:'rgba(20,56,96,0.34)', oceanMid:'rgba(10,28,54,0.16)', oceanOuter:'rgba(2,6,14,0.75)',
        grid:'rgba(56,189,248,0.10)', dotRGB:'165,243,252',
        worldGrad:['#0e1b2d','#152740','#0d192b'], worldStroke:'rgba(125,211,252,0.36)',
        chinaGrad:['#10233a','#173252','#11263f'], provStroke:'rgba(125,211,252,0.34)',
        activeRGB:'34,211,238', activeStrokeRGB:'103,232,249',
        outlineOuter:'rgba(125,211,252,0.28)', outlineInner:'rgba(186,230,253,0.82)',
        dashFill:'rgba(186,230,253,0.75)', dashStroke:'rgba(186,230,253,0.85)',
        primaryRGB:'34,211,238', primarySoftRGB:'125,211,252', accentHex:'#22d3ee', accentSoft:'#a5f3fc',
        alertRGB:'244,63,94', alertSoftHex:'#fda4af', alertHex:'#f43f5e',
        silverRGB:'186,230,253', arcColor:'rgba(186,230,253,0.40)',
        tabBg:'rgba(6,16,32,0.78)', tabBorder:'rgba(125,211,252,0.48)', tabText:'#e0f2fe', tabSub:'rgba(165,243,252,0.78)',
        bracketStroke:'rgba(186,230,253,0.82)', rulerColor:'rgba(186,230,253,0.78)', rulerMuted:'rgba(148,210,248,0.74)',
        boxBg:'rgba(6,15,30,0.90)', boxStroke:'rgba(125,211,252,0.65)', boxText:'#ecfeff',
        hintColor:'rgba(165,205,232,0.65)', gaugeTrack:'rgba(125,211,252,0.20)',
        gaugeText:'#ecfeff', gaugeSub:'rgba(165,243,252,0.82)', pingText:'rgba(253,164,175,0.88)',
        selBracket:'#ecfeff', dotCenter:'#67e8f9'
      }
    },
    'emerald-radar':{
      label:'深色绿', dot:'#10b981', isLight:false,
      chartPalette:['#10b981','#34d399','#a7f3d0','#fb7185','#64748b','#6ee7b7'],
      funnelColors:['#a7f3d0','#10b981','#059669','#6ee7b7','#fb7185','#475569'],
      map2d:{
        land:'#0f261e', land_border:'rgba(110,231,183,0.32)', emphasis_label:'#ecfdf5', hover:'#15362b',
        active_land:'#103d2e', active_border:'#6ee7b7',
        beacon_map:'#10b981', beacon_ring:'#10b981', halo_fill:'rgba(16,185,129,0.28)',
        arc_color:'#a7f3d0', arc_effect:'#6ee7b7',
        beacon_text:'#ecfdf5', beacon_bg:'rgba(6,18,14,0.90)', beacon_border:'rgba(110,231,183,0.46)',
        beacon_a:'#10b981', beacon_b:'#a7f3d0', beacon_iso:'#fb7185',
        arc_primary:'#a7f3d0', arc_secondary:'#6ee7b7',
        prov_hi:'#14503c', prov_mid:'#114030', prov_lo:'#0d3024', prov_border:'#6ee7b7'
      },
      hud:{
        isLight:false,
        ocean:'#040d0a', oceanInner:'rgba(16,58,42,0.34)', oceanMid:'rgba(8,30,22,0.16)', oceanOuter:'rgba(2,8,6,0.75)',
        grid:'rgba(52,211,153,0.09)', dotRGB:'167,243,208',
        worldGrad:['#0d1f18','#132c22','#0b1a14'], worldStroke:'rgba(110,231,183,0.34)',
        chinaGrad:['#0f281f','#15382c','#102a20'], provStroke:'rgba(110,231,183,0.32)',
        activeRGB:'16,185,129', activeStrokeRGB:'110,231,183',
        outlineOuter:'rgba(110,231,183,0.25)', outlineInner:'rgba(167,243,208,0.80)',
        dashFill:'rgba(167,243,208,0.75)', dashStroke:'rgba(167,243,208,0.85)',
        primaryRGB:'16,185,129', primarySoftRGB:'110,231,183', accentHex:'#10b981', accentSoft:'#a7f3d0',
        alertRGB:'251,113,133', alertSoftHex:'#fecdd3', alertHex:'#fb7185',
        silverRGB:'167,243,208', arcColor:'rgba(167,243,208,0.38)',
        tabBg:'rgba(6,20,15,0.78)', tabBorder:'rgba(110,231,183,0.46)', tabText:'#ecfdf5', tabSub:'rgba(167,243,208,0.78)',
        bracketStroke:'rgba(167,243,208,0.80)', rulerColor:'rgba(167,243,208,0.78)', rulerMuted:'rgba(134,218,186,0.74)',
        boxBg:'rgba(6,18,14,0.90)', boxStroke:'rgba(110,231,183,0.62)', boxText:'#ecfdf5',
        hintColor:'rgba(155,205,185,0.65)', gaugeTrack:'rgba(110,231,183,0.18)',
        gaugeText:'#ecfdf5', gaugeSub:'rgba(167,243,208,0.82)', pingText:'rgba(254,205,211,0.88)',
        selBracket:'#ecfdf5', dotCenter:'#6ee7b7'
      }
    },
    'royal-gold':{
      label:'深色紫', dot:'#f5b942', isLight:false,
      chartPalette:['#f5b942','#a78bfa','#fde68a','#fb7185','#64748b','#ddd6fe'],
      funnelColors:['#ddd6fe','#f5b942','#d97706','#c4b5fd','#fb7185','#475569'],
      map2d:{
        land:'#1e1836', land_border:'rgba(216,202,255,0.32)', emphasis_label:'#fffbeb', hover:'#2b224c',
        active_land:'#3d2d20', active_border:'#fde68a',
        beacon_map:'#f5b942', beacon_ring:'#f5b942', halo_fill:'rgba(245,185,66,0.28)',
        arc_color:'#ddd6fe', arc_effect:'#fde68a',
        beacon_text:'#fef3c7', beacon_bg:'rgba(14,10,28,0.90)', beacon_border:'rgba(245,208,128,0.48)',
        beacon_a:'#f5b942', beacon_b:'#ddd6fe', beacon_iso:'#fb7185',
        arc_primary:'#ddd6fe', arc_secondary:'#c4b5fd',
        prov_hi:'#4d3b20', prov_mid:'#3c2f36', prov_lo:'#2b2244', prov_border:'#fde68a'
      },
      hud:{
        isLight:false,
        ocean:'#090714', oceanInner:'rgba(48,34,92,0.34)', oceanMid:'rgba(24,18,48,0.16)', oceanOuter:'rgba(5,4,12,0.75)',
        grid:'rgba(196,181,253,0.085)', dotRGB:'221,214,254',
        worldGrad:['#17122b','#211a3d','#151026'], worldStroke:'rgba(216,202,255,0.34)',
        chinaGrad:['#211b3b','#2c234f','#1f1938'], provStroke:'rgba(216,202,255,0.32)',
        activeRGB:'245,185,66', activeStrokeRGB:'253,230,138',
        outlineOuter:'rgba(216,202,255,0.25)', outlineInner:'rgba(237,233,254,0.80)',
        dashFill:'rgba(221,214,254,0.75)', dashStroke:'rgba(221,214,254,0.85)',
        primaryRGB:'245,185,66', primarySoftRGB:'253,230,138', accentHex:'#f5b942', accentSoft:'#fef3c7',
        alertRGB:'251,113,133', alertSoftHex:'#fecdd3', alertHex:'#fb7185',
        silverRGB:'221,214,254', arcColor:'rgba(221,214,254,0.38)',
        tabBg:'rgba(16,12,32,0.78)', tabBorder:'rgba(245,208,128,0.46)', tabText:'#fef3c7', tabSub:'rgba(221,214,254,0.78)',
        bracketStroke:'rgba(237,233,254,0.80)', rulerColor:'rgba(237,233,254,0.78)', rulerMuted:'rgba(196,181,253,0.74)',
        boxBg:'rgba(14,10,28,0.90)', boxStroke:'rgba(253,230,138,0.62)', boxText:'#fef3c7',
        hintColor:'rgba(196,181,253,0.65)', gaugeTrack:'rgba(216,202,255,0.18)',
        gaugeText:'#fef3c7', gaugeSub:'rgba(221,214,254,0.82)', pingText:'rgba(254,205,211,0.88)',
        selBracket:'#fef3c7', dotCenter:'#fde68a'
      }
    },
    'porcelain-light':{
      label:'浅色', dot:'#0b5ca8', isLight:true,
      chartPalette:['#0b5ca8','#ea580c','#0284c7','#dc2626','#64748b','#0f766e'],
      funnelColors:['#0f2942','#0b5ca8','#ea580c','#475569','#dc2626','#94a3b8'],
      map2d:{
        land:'#eef4fa', land_border:'rgba(15,41,72,0.28)', emphasis_label:'#0f172a', hover:'#dce8f5',
        active_land:'#cfe0f2', active_border:'#0b5ca8',
        beacon_map:'#0b5ca8', beacon_ring:'#0b5ca8', halo_fill:'rgba(11,92,168,0.22)',
        arc_color:'#334155', arc_effect:'#0b5ca8',
        beacon_text:'#0f172a', beacon_bg:'rgba(255,255,255,0.94)', beacon_border:'rgba(11,92,168,0.55)',
        beacon_a:'#0b5ca8', beacon_b:'#475569', beacon_iso:'#dc2626',
        arc_primary:'#334155', arc_secondary:'#64748b',
        prov_hi:'#93c5fd', prov_mid:'#bfdbfe', prov_lo:'#dbeafe', prov_border:'#0b5ca8'
      },
      hud:{
        isLight:true,
        ocean:'#dfeaf4', oceanInner:'rgba(255,255,255,0.68)', oceanMid:'rgba(226,237,248,0.45)', oceanOuter:'rgba(186,206,228,0.42)',
        grid:'rgba(15,41,72,0.08)', dotRGB:'15,41,72',
        worldGrad:['#cfdbe8','#dbe6f1','#c7d5e3'], worldStroke:'rgba(51,78,108,0.34)',
        chinaGrad:['#f4f8fc','#ffffff','#e8f0f8'], provStroke:'rgba(15,41,72,0.30)',
        activeRGB:'11,92,168', activeStrokeRGB:'11,92,168',
        outlineOuter:'rgba(11,92,168,0.22)', outlineInner:'rgba(15,41,72,0.72)',
        dashFill:'rgba(15,41,72,0.55)', dashStroke:'rgba(15,41,72,0.68)',
        primaryRGB:'11,92,168', primarySoftRGB:'56,142,218', accentHex:'#0b5ca8', accentSoft:'#0369a1',
        alertRGB:'220,38,38', alertSoftHex:'#991b1b', alertHex:'#dc2626',
        silverRGB:'51,65,85', arcColor:'rgba(15,41,72,0.36)',
        tabBg:'rgba(255,255,255,0.92)', tabBorder:'rgba(15,41,72,0.28)', tabText:'#0f172a', tabSub:'rgba(51,65,85,0.85)',
        bracketStroke:'rgba(15,41,72,0.65)', rulerColor:'rgba(15,41,72,0.72)', rulerMuted:'rgba(71,85,105,0.68)',
        boxBg:'rgba(255,255,255,0.94)', boxStroke:'rgba(11,92,168,0.55)', boxText:'#0f172a',
        hintColor:'rgba(51,65,85,0.72)', gaugeTrack:'rgba(15,41,72,0.14)',
        gaugeText:'#0f172a', gaugeSub:'rgba(51,65,85,0.85)', pingText:'rgba(185,28,28,0.90)',
        selBracket:'#0b5ca8', dotCenter:'#38bdf8'
      }
    }
  };

  function el(id){return document.getElementById(id);}
  function setText(id, val){var n=el(id); if(n){n.textContent=(val===null||val===undefined||val==='')?'-':String(val);}}
  function safeUrl(u){return (typeof u==='string' && (u.indexOf('https://')===0 || u.indexOf('http://')===0))?u:'';}
  function clamp(v, lo, hi){return Math.max(lo, Math.min(hi, v));}

  function findTargetOrFallback(cid){
    var list=D.targets||[];
    for(var i=0;i<list.length;i++){
      if(list[i].candidate_id===cid){return list[i];}
    }
    for(var j=0;j<ALL_RECS.length;j++){
      var r=ALL_RECS[j];
      if(r.cid===cid){
        return {
          candidate_id:r.cid, name:r.name, priority:r.prio, priority_cn:r.prio_cn,
          tier:r.tier, tier_cn:r.tier_cn||(r.iso?'疑似同行/渠道隔离':(r.tier==='A'?'A级-强证据优先核验':'B级-画像匹配待核实')),
          is_isolated:Boolean(r.iso), commercial_role_cn:r.role, province:r.prov, city:r.city, industry:r.industry,
          scale:r.scale||'-', reg_capital_display:r.cap_disp||'-', found_time:'-', socialCreditCode:'-',
          matched_group_count:r.hits_count, composite_score:r.score,
          matched_filter_groups:Array.isArray(r.groups_cn)?r.groups_cn:[], qualifications:r.quals||[], ai_business_summary:r.reason,
          match_reason:r.reason, scenario_pain_fit:r.pain, target_department:r.dept,
          active_signals_summary:(r.enrich==='recall_only'?'基础名录覆盖（可按需补充企业规模、注册资本与经营明细）':(r.enrich==='filter_tagged'?'含资质与规模分组':'已完成基础企业画像对齐')),
          first_call_questions:['确认贵司对应产线/场景当前现有方案及技术对接部门。'],
          watchouts:r.watchouts, web_intel_summary:'-', web_intel_urls:[], web_intel_date:'-'
        };
      }
    }
    return null;
  }

  function renderDossier(cid){
    var target=findTargetOrFallback(cid);
    if(!target){return;}
    state.selectedId=cid;
    setText('dos-cid', target.candidate_id);
    setText('dos-role', target.commercial_role_cn);
    setText('dos-name', target.name);
    setText('dos-meta', target.province+'/'+target.city+' · '+target.industry+' · 规模：'+target.scale+' · 注册资本：'+target.reg_capital_display);
    setText('dos-groups-count', String(target.matched_group_count)+' 组');
    setText('dos-score', String(target.composite_score));
    setText('dos-found', target.found_time);
    setText('dos-reason', target.match_reason);
    setText('dos-pain', target.scenario_pain_fit);
    setText('dos-dept', target.target_department);
    setText('dos-signals', target.active_signals_summary);
    setText('dos-watchouts', target.watchouts);
    setText('dos-risk', (target.risk_tier_cn||'未触发单企风险核验')+' ｜ 当前：'+(target.risk_current_summary||'-')+' ｜ 历史：'+(target.risk_historical_summary||'-'));
    setText('dos-biz', target.ai_business_summary);
    setText('dos-web', target.web_intel_summary);
    var quals=(target.qualifications && target.qualifications.length)?target.qualifications.join('、'):'-';
    var groups=(target.matched_filter_groups && target.matched_filter_groups.length)?target.matched_filter_groups.join(' / '):'-';
    setText('dos-quals', '资质：'+quals+' | 信号维度：'+groups+' | 信用代码：'+target.socialCreditCode);

    var badge=el('dos-badge');
    if(badge){
      badge.className='t-badge '+(target.is_isolated?'badge-iso':((target.priority==='P0'||target.tier==='A')?'badge-p0':(target.priority==='P1'?'badge-p1':'badge-p2')));
      badge.textContent=target.priority_cn+' · '+target.tier_cn;
    }

    var qList=el('dos-questions');
    if(qList){
      while(qList.firstChild){qList.removeChild(qList.firstChild);}
      var qs=target.first_call_questions||[];
      if(!qs.length){qs=['-'];}
      for(var qi=0;qi<qs.length;qi++){
        var li=document.createElement('li');
        li.textContent=qs[qi];
        qList.appendChild(li);
      }
    }

    var uList=el('dos-urls');
    if(uList){
      while(uList.firstChild){uList.removeChild(uList.firstChild);}
      var urls=target.web_intel_urls||[];
      for(var ui=0;ui<urls.length;ui++){
        var su=safeUrl(urls[ui]);
        if(!su){continue;}
        var a=document.createElement('a');
        a.className='intel-link';
        a.href=su;
        a.target='_blank';
        a.rel='noopener noreferrer';
        a.textContent=su;
        uList.appendChild(a);
      }
    }

    var cards=document.querySelectorAll('.queue-item');
    for(var ci=0;ci<cards.length;ci++){
      cards[ci].classList.toggle('is-selected', cards[ci].getAttribute('data-cid')===cid);
    }
    var rows=document.querySelectorAll('#core-ops-table tbody tr, #iso-ops-table tbody tr');
    for(var ri=0;ri<rows.length;ri++){
      rows[ri].classList.toggle('is-selected-row', rows[ri].getAttribute('data-cid')===cid);
    }
  }

  function matchRec(r, ignoreCity){
    var iso=Boolean(r.iso);
    if(state.tier==='A' && (iso || r.tier!=='A')){return false;}
    if(state.tier==='B' && (iso || r.tier!=='B')){return false;}
    if(state.tier==='isolated' && !iso){return false;}
    if(!ignoreCity && state.city!=='all' && r.city!==state.city){return false;}

    if(state.scale!=='all'){
      if(state.scale==='known'){
        if(r.scale_bucket==='未补全'){return false;}
      }else if(r.scale_bucket!==state.scale){
        return false;
      }
    }

    if(state.capital!=='all'){
      var cw=r.cap_wan;
      if(state.capital==='known'){
        if(cw===null || cw===undefined){return false;}
      }else if(state.capital==='unknown'){
        if(cw!==null && cw!==undefined){return false;}
      }else{
        if(cw===null || cw===undefined){return false;}
        if(state.capital==='ge10000' && cw<10000){return false;}
        if(state.capital==='5000_10000' && (cw<5000 || cw>=10000)){return false;}
        if(state.capital==='1000_5000' && (cw<1000 || cw>=5000)){return false;}
        if(state.capital==='lt1000' && cw>=1000){return false;}
      }
    }

    if(state.industry!=='all'){
      var ind=(r.industry && r.industry!=='-')?r.industry:'未补全';
      if(ind!==state.industry){return false;}
    }

    if(state.qual!=='all'){
      if(!Array.isArray(r.quals) || r.quals.indexOf(state.qual)<0){return false;}
    }

    if(state.role!=='all'){
      var rl=(r.role && r.role!=='-')?r.role:'其他';
      if(rl!==state.role){return false;}
    }

    if(state.hits>0 && Number(r.hits_count||0)<state.hits){return false;}

    if(state.enrich!=='all'){
      if(state.enrich==='enriched' && (r.enrich==='recall_only' || r.enrich==='filter_tagged')){return false;}
      if(state.enrich==='filter_tagged' && r.enrich!=='filter_tagged'){return false;}
      if(state.enrich==='recall_only' && r.enrich!=='recall_only'){return false;}
    }

    if(state.search && (r.search||'').indexOf(state.search)<0){return false;}
    return true;
  }

  function computeFilteredGeo(records){
    var cityBuckets={};
    var provStats={};
    var baseProvs=(D.map_spec && D.map_spec.province_regions)?{}:null;
    for(var i=0;i<records.length;i++){
      var r=records[i];
      if(!r.coord || !Array.isArray(r.coord) || r.coord.length<2){continue;}
      var key=(r.prov||'')+'::'+(r.city||'');
      var b=cityBuckets[key];
      if(!b){
        b={
          city:r.city, province:r.prov, coord:r.coord,
          total_core:0, tier_a:0, tier_b:0, isolated:0, companies:[]
        };
        cityBuckets[key]=b;
      }
      if(r.iso){b.isolated++;}
      else{
        b.total_core++;
        if(r.tier==='A'){b.tier_a++;}else{b.tier_b++;}
      }
      b.companies.push({
        candidate_id:r.cid, name:r.name, priority:r.prio, tier:r.tier,
        commercial_role_cn:r.role, composite_score:r.score, scale_cap:r.scale_cap, is_isolated:Boolean(r.iso)
      });
      var pname=r.prov||'';
      if(pname && pname!=='-' && pname!=='其他地区'){
        var ps=provStats[pname];
        if(!ps){ps={total_core:0,tier_a:0,isolated:0,cities:{}};}
        if(r.iso){ps.isolated++;}
        else{
          ps.total_core++;
          if(r.tier==='A'){ps.tier_a++;}
        }
        ps.cities[r.city]=true;
        provStats[pname]=ps;
      }
    }

    var sortedCities=[];
    for(var bk in cityBuckets){
      if(Object.prototype.hasOwnProperty.call(cityBuckets, bk)){
        var cb=cityBuckets[bk];
        cb.companies.sort(function(a,b){
          if(a.is_isolated!==b.is_isolated){return a.is_isolated?1:-1;}
          if((a.tier==='A')!==(b.tier==='A')){return a.tier==='A'?-1:1;}
          return Number(b.composite_score||0)-Number(a.composite_score||0);
        });
        sortedCities.push(cb);
      }
    }
    sortedCities.sort(function(a,b){
      if(b.total_core!==a.total_core){return b.total_core-a.total_core;}
      if(b.tier_a!==a.tier_a){return b.tier_a-a.tier_a;}
      if(b.isolated!==a.isolated){return b.isolated-a.isolated;}
      return a.city<b.city?1:-1;
    });

    var meanLon=0, meanLat=0, minLon=180, maxLon=-180, minLat=90, maxLat=-90;
    for(var ci=0;ci<sortedCities.length;ci++){
      var pt=sortedCities[ci].coord;
      meanLon+=pt[0]; meanLat+=pt[1];
      if(pt[0]<minLon){minLon=pt[0];} if(pt[0]>maxLon){maxLon=pt[0];}
      if(pt[1]<minLat){minLat=pt[1];} if(pt[1]>maxLat){maxLat=pt[1];}
    }
    if(sortedCities.length){meanLon/=sortedCities.length; meanLat/=sortedCities.length;}
    var maxSpan=sortedCities.length?Math.max(maxLon-minLon,(maxLat-minLat)*1.3):25.0;

    var mPal=(THEMES[state.theme]||THEMES['hud-obsidian']).map2d;
    var beacons=[];
    for(var bi=0;bi<sortedCities.length;bi++){
      var c=sortedCities[bi];
      var totAll=c.total_core+c.isolated;
      var color=c.tier_a>0?mPal.beacon_a:(c.total_core>0?mPal.beacon_b:mPal.beacon_iso);
      var lbl=c.total_core>0
        ?(c.city+' · '+c.total_core+'家'+(c.tier_a>0?' ('+c.tier_a+'A)':'')+(c.isolated>0?'+'+c.isolated+'隔离':''))
        :(c.city+' · 隔离'+c.isolated+'家');
      var lpos='right';
      if(sortedCities.length>1 && maxSpan<12.0){
        var dx=c.coord[0]-meanLon, dy=c.coord[1]-meanLat;
        lpos=Math.abs(dx)>=Math.abs(dy)*0.9 ? (dx>=0?'right':'left') : (dy>=0?'top':'bottom');
      }
      beacons.push({
        name:c.city, city:c.city, province:c.province,
        value:[c.coord[0], c.coord[1], totAll],
        symbolSize:Math.min(32, Math.round(16+Math.min(totAll, 20)*0.7+(c.tier_a>0?2:0))),
        color:color, total_core:c.total_core, tier_a:c.tier_a, tier_b:c.tier_b, isolated:c.isolated,
        total_all:totAll, label_text:lbl, label_pos:lpos, companies:c.companies.slice(0, 12)
      });
    }

    var arcs=[];
    if(sortedCities.length>=2){
      var hub=sortedCities[0];
      for(var ai=1;ai<Math.min(13, sortedCities.length);ai++){
        arcs.push({coords:[hub.coord, sortedCities[ai].coord], fromName:hub.city, toName:sortedCities[ai].city, color:mPal.arc_primary, width:1.4, curveness:0.22});
      }
      if(sortedCities.length===3 && maxSpan<12.0){
        arcs.push({coords:[sortedCities[1].coord, sortedCities[2].coord], fromName:sortedCities[1].city, toName:sortedCities[2].city, color:mPal.arc_secondary, width:1.1, curveness:0.18});
      }
    }

    var maxP=1;
    for(var pk in provStats){
      if(Object.prototype.hasOwnProperty.call(provStats, pk)){
        maxP=Math.max(maxP, provStats[pk].total_core+provStats[pk].isolated);
      }
    }
    var provRegions=[], provData=[], provMap={};
    for(var pk2 in provStats){
      if(Object.prototype.hasOwnProperty.call(provStats, pk2)){
        var p=provStats[pk2];
        var ptot=p.total_core+p.isolated;
        var ratio=ptot/Math.max(1, maxP);
        var fill=ratio>=0.66?mPal.prov_hi:(ratio>=0.33?mPal.prov_mid:mPal.prov_lo);
        var cityList=[];
        for(var cn in p.cities){if(Object.prototype.hasOwnProperty.call(p.cities, cn)){cityList.push(cn);}}
        cityList.sort();
        provRegions.push({name:pk2, areaColor:fill, borderColor:mPal.prov_border, borderWidth:1.3});
        provData.push({name:pk2, value:p.total_core, tier_a:p.tier_a, isolated:p.isolated, cities_text:cityList.join('、')});
        provMap[pk2]={total_core:p.total_core, tier_a:p.tier_a, isolated:p.isolated, total:ptot, ratio:ratio};
      }
    }

    return {
      beacons:beacons, arcs:arcs, province_regions:provRegions, province_data:provData,
      prov_map:provMap, max_span:maxSpan
    };
  }

  function update2DMap(geo){
    lastMapGeo=geo;
    if(!mapChart || !D.map_spec){return;}
    var base=D.map_spec;
    var th=THEMES[state.theme]||THEMES['hud-obsidian'];
    var subSpec=Object.assign({}, base, {
      theme: th.isLight?'light':'dark',
      palette: th.chartPalette,
      map_theme: th.map2d,
      beacons:geo.beacons,
      arcs:geo.arcs,
      province_regions:geo.province_regions,
      province_data:geo.province_data
    });
    if(state.city!=='all' && geo.beacons.length===1){
      subSpec.center=[geo.beacons[0].value[0], geo.beacons[0].value[1]];
      subSpec.zoom=Math.max(base.zoom||1.22, 6.5);
    }else if(state.view==='national' && base.views && base.views.national){
      subSpec.center=base.views.national.center;
      subSpec.zoom=base.views.national.zoom;
    }else if(base.views && base.views[state.view]){
      subSpec.center=base.views[state.view].center;
      subSpec.zoom=base.views[state.view].zoom;
    }
    var newOpt=handaasChartOption(subSpec, true);
    if(newOpt){mapChart.setOption(newOpt, {notMerge:true});}
  }

/*HUD_MAP_ENGINE*/

  function selectCityFromMap(cityName){
    state.city=(state.city===cityName)?'all':cityName;
    var chips=document.querySelectorAll('[data-city-chip]');
    for(var k=0;k<chips.length;k++){
      chips[k].classList.toggle('is-active', chips[k].getAttribute('data-city-chip')===state.city);
    }
    applyFilters(true);
  }

  function refreshCityChips(noCityRecs){
    var counts={};
    for(var i=0;i<noCityRecs.length;i++){
      var c=noCityRecs[i].city||'';
      if(c){counts[c]=(counts[c]||0)+1;}
    }
    var chips=document.querySelectorAll('[data-city-chip]');
    for(var k=0;k<chips.length;k++){
      var chip=chips[k];
      var cname=chip.getAttribute('data-city-chip')||'all';
      if(cname==='all'){
        chip.textContent='全部地区 ('+noCityRecs.length+')';
        chip.classList.toggle('is-active', state.city==='all');
      }else{
        var cnt=counts[cname]||0;
        chip.textContent=cname+' ('+cnt+')';
        chip.classList.toggle('is-active', state.city===cname);
        chip.classList.toggle('is-dimmed', cnt===0 && state.city!==cname);
      }
    }
  }

  function rebuildQueue(matchedRecs){
    var listEl=document.querySelector('.queue-list');
    if(!listEl){return null;}
    var sorted=matchedRecs.slice().sort(function(a,b){
      if(a.iso!==b.iso){return a.iso-b.iso;}
      if((a.tier==='A')!==(b.tier==='A')){return a.tier==='A'?-1:1;}
      return Number(b.score||0)-Number(a.score||0);
    });
    var slice=sorted.slice(0, 80);
    while(listEl.firstChild){listEl.removeChild(listEl.firstChild);}
    if(!slice.length){
      var empty=document.createElement('p');
      empty.className='panel-sub';
      empty.textContent='当前筛选条件下暂无匹配企业，可点击「重置条件」放宽条件。';
      listEl.appendChild(empty);
      setText('queue-title', '筛查对象速览（0 家）');
      return {firstCid:null, hasSelected:false};
    }
    var firstCid=slice[0].cid;
    var hasSelected=false;
    for(var i=0;i<slice.length;i++){
      var t=slice[i];
      if(t.cid===state.selectedId){hasSelected=true;}
      var btn=document.createElement('button');
      btn.type='button';
      var bCls=t.iso?'badge-iso':((t.prio==='P0'||t.tier==='A')?'badge-p0':(t.prio==='P1'?'badge-p1':'badge-p2'));
      btn.className='queue-item'+(t.cid===state.selectedId?' is-selected':'');
      btn.setAttribute('data-cid', t.cid);

      var top=document.createElement('div');
      top.className='qi-top';
      var nameSpan=document.createElement('span');
      nameSpan.className='qi-name';
      nameSpan.textContent=t.name;
      var badge=document.createElement('span');
      badge.className='t-badge '+bCls;
      badge.textContent=t.prio+' · '+(t.tier||'隔离');
      top.appendChild(nameSpan);
      top.appendChild(badge);

      var meta=document.createElement('div');
      meta.className='qi-meta';
      var s1=document.createElement('span'); s1.textContent=t.city;
      var s2=document.createElement('span'); s2.textContent=t.scale_cap && t.scale_cap!=='-' ? t.scale_cap : t.industry;
      var s3=document.createElement('span'); s3.textContent='命中 '+t.hits_count+' 组 / '+t.score+' 分';
      meta.appendChild(s1); meta.appendChild(s2); meta.appendChild(s3);

      btn.appendChild(top);
      btn.appendChild(meta);
      btn.addEventListener('click', (function(cidVal){return function(){renderDossier(cidVal);};})(t.cid));
      listEl.appendChild(btn);
    }
    setText('queue-title', sorted.length>slice.length?('筛查对象速览（前 '+slice.length+' / 共 '+sorted.length+' 家）'):('筛查对象速览（'+sorted.length+' 家）'));
    return {firstCid:firstCid, hasSelected:hasSelected};
  }

  function renderOpsTablePage(matchedRecs){
    var table=el('core-ops-table');
    if(!table){return;}
    var tbody=table.querySelector('tbody');
    if(!tbody){return;}
    var showIsoOnly=(state.tier==='isolated' || state.role==='疑似同行/竞品');
    var tableRows=[];
    for(var i=0;i<matchedRecs.length;i++){
      if(showIsoOnly){tableRows.push(matchedRecs[i]);}
      else if(!matchedRecs[i].iso){tableRows.push(matchedRecs[i]);}
    }
    var totalPages=Math.max(1, Math.ceil(tableRows.length/state.pageSize));
    if(state.page>totalPages){state.page=totalPages;}
    if(state.page<1){state.page=1;}
    var start=(state.page-1)*state.pageSize;
    var slice=tableRows.slice(start, start+state.pageSize);

    while(tbody.firstChild){tbody.removeChild(tbody.firstChild);}
    for(var j=0;j<slice.length;j++){
      var item=slice[j];
      var tr=document.createElement('tr');
      tr.setAttribute('data-cid', item.cid);
      if(item.cid===state.selectedId){tr.className='is-selected-row';}
      var cells=[item.cid, item.prio_cn, item.hits_txt, item.name, item.role, item.region, item.industry, item.scale_cap, item.reason, item.pain, item.dept, item.watchouts];
      for(var ci=0;ci<cells.length;ci++){
        var td=document.createElement('td');
        td.textContent=(cells[ci]===null||cells[ci]===undefined||cells[ci]==='')?'-':String(cells[ci]);
        tr.appendChild(td);
      }
      tr.addEventListener('click', (function(cidVal){return function(){renderDossier(cidVal);};})(item.cid));
      tbody.appendChild(tr);
    }

    setText('core-table-title', (showIsoOnly?'同业与筛选命中清单（共 ':'筛后直客候选名录（匹配 ')+tableRows.length+' 家）');
    setText('ops-filter-status',
      '当前地区：'+(state.city==='all'?'全部城市':state.city)
      +' | 分档：'+(state.tier==='all'?'全部':(state.tier==='isolated'?'另列企业':state.tier+'级'))
      +(state.scale!=='all'?' | 规模：'+state.scale:'')
      +(state.capital!=='all'?' | 注资筛选已激活':'')
      +' | 清单命中：'+tableRows.length+' 家（当前显示 '+(slice.length?(start+1)+'–'+(start+slice.length):'0')+'）');

    var pager=el('ops-pager');
    if(pager){
      pager.classList.toggle('is-hidden', tableRows.length<=state.pageSize);
      setText('ops-page-info', '第 '+state.page+' / '+totalPages+' 页（共 '+tableRows.length+' 家）');
      var prevBtn=el('ops-prev'), nextBtn=el('ops-next');
      if(prevBtn){prevBtn.disabled=(state.page<=1);}
      if(nextBtn){nextBtn.disabled=(state.page>=totalPages);}
    }
  }

  function updateFilterTelemetry(matchedRecs){
    var coreCnt=0, tierACnt=0, recallCnt=0;
    for(var i=0;i<matchedRecs.length;i++){
      if(!matchedRecs[i].iso){
        coreCnt++;
        if(matchedRecs[i].tier==='A'){tierACnt++;}
      }
      if(matchedRecs[i].enrich==='recall_only'){recallCnt++;}
    }
    setText('flt-match-summary', '当前命中：'+matchedRecs.length+' / '+ALL_RECS.length+' 家（直客候选 '+coreCnt+' · A 级 '+tierACnt+'）');
    var noteEl=el('flt-coverage-note');
    if(noteEl){
      var totalRecall=0, totalTagged=0, totalEnriched=0;
      for(var j=0;j<ALL_RECS.length;j++){
        if(ALL_RECS[j].enrich==='recall_only'){totalRecall++;}
        else if(ALL_RECS[j].enrich==='filter_tagged'){totalTagged++;}
        else{totalEnriched++;}
      }
      if((state.scale!=='all' && state.scale!=='未补全') || (state.capital!=='all' && state.capital!=='unknown') || (state.industry!=='all' && state.industry!=='未补全') || state.qual!=='all'){
        if(totalRecall>0){
          noteEl.textContent='按当前规模及资质条件找到 '+matchedRecs.length+'  家企业。另有 '+totalRecall+'  家暂缺相关资料，可切换至「仅有基础资料」查看。';
          noteEl.style.color='var(--accent-text)';
        }else{
          noteEl.textContent='当前条件下找到 '+matchedRecs.length+' 家企业。地图和名单已更新。';
          noteEl.style.color='var(--accent-text)';
        }
      }else{
        if(totalTagged>0 && totalRecall===0){
          noteEl.textContent=totalEnriched>0
            ?('其中 '+totalEnriched+' 家已完成单企深度画像，其余 '+totalTagged+' 家已补充资质、经营属性、规模与注册资本分组，可按上方条件筛选。')
            :('本批 '+ALL_RECS.length+' 家企业已补充资质、经营属性、规模与注册资本分组，可按上方条件筛选。');
        }else if(totalTagged>0 && totalRecall>0){
          noteEl.textContent='其中 '+totalEnriched+' 家单企深度画像；'+totalTagged+' 家已补充筛选字段；其余 '+totalRecall+' 家为基础名录覆盖。';
        }else{
          noteEl.textContent=totalRecall>0
            ?('其中 '+(ALL_RECS.length-totalRecall)+' 家重点客户已核验企业规模、注册资本与资质标签；其余 '+totalRecall+' 家为基础名录覆盖，可按需定向补充经营详情。')
            :('本批 '+ALL_RECS.length+' 家企业均有基础资料，可按规模、注册资本与行业筛选。');
        }
        noteEl.style.color='';
      }
    }
  }

  function highlightSelects(){
    var specs=[
      ['flt-scale', state.scale!=='all'],
      ['flt-capital', state.capital!=='all'],
      ['flt-industry', state.industry!=='all'],
      ['flt-qual', state.qual!=='all'],
      ['flt-role', state.role!=='all'],
      ['flt-hits', state.hits>0],
      ['flt-enrich', state.enrich!=='all']
    ];
    var activeCnt=0;
    for(var i=0;i<specs.length;i++){
      var node=el(specs[i][0]);
      if(node){node.classList.toggle('is-filtered', specs[i][1]);}
      if(specs[i][1]){activeCnt++;}
    }
    if(state.search){activeCnt++;}
    var fltBtn=document.querySelector('[data-hud-toggle="filter"]');
    if(fltBtn){fltBtn.textContent=activeCnt?('筛选台 ('+activeCnt+')'):'筛选台';}
  }

  var lastMatched=[];
  function applyFilters(updateMaps){
    state.page=1;
    var noCity=[];
    var matched=[];
    for(var i=0;i<ALL_RECS.length;i++){
      var r=ALL_RECS[i];
      if(matchRec(r, true)){
        noCity.push(r);
        if(state.city==='all' || r.city===state.city){matched.push(r);}
      }
    }
    lastMatched=matched;
    activeFilteredRecs=matched;
    highlightSelects();
    refreshCityChips(noCity);
    updateFilterTelemetry(matched);
    var qRes=rebuildQueue(matched);
    renderOpsTablePage(matched);
    if(qRes && !qRes.hasSelected && qRes.firstCid){
      renderDossier(qRes.firstCid);
    }
    if(updateMaps){
      var geo=computeFilteredGeo(matched);
      update2DMap(geo);
      if(hudCtrl){hudCtrl.updateData(geo, matched);}
    }
  }

  function exportFilteredCSV(){
    var headers=['编号','优先级','分档','企业名称','商业角色','省份','城市','国标行业','企业规模','注册资本','资质标签','命中信号组数','综合评分','风险时效分层','核心推荐原因','场景与痛点契合点','建议切入部门','核实注意点','画像覆盖深度'];
    var ENRICH_CN={standard:'深度画像',deep:'全景深度画像',light:'轻量画像',base_only:'工商照面核验',filter_tagged:'已补充筛选字段',recall_only:'基础名录覆盖',none:'基础名录覆盖'};
    function csvCell(v){
      var s=(v===null||v===undefined)?'':String(v);
      if(/^[=+\-@\t\r]/.test(s)){s="'"+s;}
      if(/[",\r\n]/.test(s)){s='"'+s.replace(/"/g,'""')+'"';}
      return s;
    }
    var lines=[headers.map(csvCell).join(',')];
    for(var i=0;i<lastMatched.length;i++){
      var r=lastMatched[i];
      lines.push([
        r.cid, r.prio_cn, r.tier_cn||r.tier, r.name, r.role, r.prov, r.city,
        r.industry, r.scale, r.cap_disp, (r.quals||[]).join(' / '), r.hits_count,
        r.score, r.risk_tier_cn||'未触发单企风险核验', r.reason, r.pain, r.dept, r.watchouts, ENRICH_CN[r.enrich]||'基础名录覆盖'
      ].map(csvCell).join(','));
    }
    var blob=new Blob(['\uFEFF'+lines.join('\r\n')], {type:'text/csv;charset=utf-8;'});
    var url=URL.createObjectURL(blob);
    var a=document.createElement('a');
    a.href=url;
    a.download='潜在客户筛选结果_'+lastMatched.length+'家.csv';
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    setTimeout(function(){URL.revokeObjectURL(url);}, 1500);
  }

  function syncTopOffset(){
    if(state.layout!=='hud-screen'){
      document.body.style.removeProperty('--hud-top-offset');
      return;
    }
    var dock=document.querySelector('.hud-top-dock');
    if(dock){
      var rc=dock.getBoundingClientRect();
      document.body.style.setProperty('--hud-top-offset', Math.max(52, Math.round(rc.bottom+6))+'px');
    }
  }
  var layoutSyncTimer=null;
  function syncLayoutSizes(){
    syncTopOffset();
    for(var j=0;j<allCharts.length;j++){try{allCharts[j].resize();}catch(_){}}
    if(hudCtrl){hudCtrl.resize();}
    clearTimeout(layoutSyncTimer);
    layoutSyncTimer=setTimeout(function(){
      syncTopOffset();
      for(var k=0;k<allCharts.length;k++){try{allCharts[k].resize();}catch(_){}}
      if(hudCtrl){hudCtrl.resize();}
    }, 65);
  }
  function refreshHudButtons(){
    var isHudScreen=(state.layout==='hud-screen');
    var tBtns=document.querySelectorAll('[data-layout-toggle]');
    for(var i=0;i<tBtns.length;i++){
      tBtns[i].textContent=isHudScreen?'缩小为报告视图':'全屏地图';
      tBtns[i].setAttribute('aria-pressed', isHudScreen?'true':'false');
      tBtns[i].classList.toggle('is-active', isHudScreen);
    }
    var pBtns=document.querySelectorAll('[data-hud-toggle]');
    for(var j=0;j<pBtns.length;j++){
      var pk=pBtns[j].getAttribute('data-hud-toggle');
      if(pk){pBtns[j].classList.toggle('is-active', !state.hudPanels.clean && !!state.hudPanels[pk]);}
    }
    var cleanBtn=el('hud-clean-toggle');
    if(cleanBtn){
      cleanBtn.classList.toggle('is-active', !!state.hudPanels.clean);
      cleanBtn.textContent=state.hudPanels.clean?'显示工具栏':'收起工具栏';
    }
  }
  function setHudPanel(key, open){
    if(!Object.prototype.hasOwnProperty.call(state.hudPanels, key)){return;}
    var next=(open===undefined)?(!state.hudPanels[key]):Boolean(open);
    if(state.hudPanels.clean && next){
      state.hudPanels.clean=false;
      document.body.setAttribute('data-hud-clean','0');
    }
    state.hudPanels[key]=next;
    document.body.setAttribute('data-hud-'+key, next?'open':'closed');
    refreshHudButtons();
    syncLayoutSizes();
  }
  function setHudClean(clean){
    var next=(clean===undefined)?(!state.hudPanels.clean):Boolean(clean);
    state.hudPanels.clean=next;
    document.body.setAttribute('data-hud-clean', next?'1':'0');
    refreshHudButtons();
    syncLayoutSizes();
  }
  function rethemeCharts(themeObj, geoOverride){
    for(var i=0;i<chartEntries.length;i++){
      var entry=chartEntries[i];
      if(!entry || !entry.chart){continue;}
      if(entry.isMap){
        update2DMap(geoOverride || lastMapGeo || computeFilteredGeo(activeFilteredRecs));
        continue;
      }
      var nextSpec=Object.assign({}, entry.spec, {
        theme: themeObj.isLight?'light':'dark',
        palette: themeObj.chartPalette
      });
      if(Array.isArray(nextSpec.colors) && themeObj.funnelColors){
        var remappedCols=[];
        for(var ci=0;ci<nextSpec.colors.length;ci++){
          remappedCols.push(themeObj.funnelColors[ci % themeObj.funnelColors.length]);
        }
        nextSpec.colors=remappedCols;
      }
      if(Array.isArray(nextSpec.stages) && themeObj.funnelColors){
        var remapped=[];
        for(var si=0;si<nextSpec.stages.length;si++){
          remapped.push(Object.assign({}, nextSpec.stages[si], {
            color: themeObj.funnelColors[si % themeObj.funnelColors.length]
          }));
        }
        nextSpec.stages=remapped;
      }
      var nextOpt=handaasChartOption(nextSpec, true);
      if(nextOpt){try{entry.chart.setOption(nextOpt, {notMerge:true});}catch(_){}}
    }
  }
  function closeThemePopover(){
    var pop=el('hud-theme-popover');
    if(pop){pop.classList.add('is-hidden');}
    var mBtns=document.querySelectorAll('[data-theme-menu-toggle]');
    for(var i=0;i<mBtns.length;i++){mBtns[i].setAttribute('aria-expanded','false');}
  }
  function openThemePopover(anchorBtn){
    var pop=el('hud-theme-popover');
    if(!pop || !anchorBtn){return;}
    var wasOpen=!pop.classList.contains('is-hidden');
    closeThemePopover();
    if(wasOpen){return;}
    var rc=anchorBtn.getBoundingClientRect();
    var popW=232;
    var left=Math.max(12, Math.min(window.innerWidth-popW-12, Math.round(rc.right-popW)));
    var top=Math.max(12, Math.min(window.innerHeight-240, Math.round(rc.bottom+6)));
    pop.style.left=left+'px';
    pop.style.top=top+'px';
    pop.classList.remove('is-hidden');
    anchorBtn.setAttribute('aria-expanded','true');
  }
  function applyTheme(themeId, persist){
    var tid=(themeId && THEMES[themeId])?themeId:'hud-obsidian';
    var tObj=THEMES[tid];
    state.theme=tid;
    document.body.setAttribute('data-theme', tid);
    var dots=document.querySelectorAll('[data-theme-dot]');
    for(var di=0;di<dots.length;di++){
      dots[di].style.background=tObj.dot;
      dots[di].style.boxShadow='0 0 6px '+tObj.dot;
    }
    var lbls=document.querySelectorAll('[data-theme-label]');
    for(var li=0;li<lbls.length;li++){lbls[li].textContent=tObj.label;}
    var opts=document.querySelectorAll('[data-theme-select]');
    for(var oi=0;oi<opts.length;oi++){
      opts[oi].classList.toggle('is-active', opts[oi].getAttribute('data-theme-select')===tid);
    }
    var geo=computeFilteredGeo(activeFilteredRecs);
    rethemeCharts(tObj, geo);
    if(hudCtrl && hudCtrl.setTheme){
      hudCtrl.setTheme(tObj.hud);
      if(hudCtrl.updateData){hudCtrl.updateData(geo, activeFilteredRecs);}
    }
    if(persist!==false){
      try{localStorage.setItem('handaas_warroom_theme', tid);}catch(_){}
    }
  }
  function syncStickyNavSpy(){
    if(state.layout!=='report'){return;}
    var links=document.querySelectorAll('.report-sticky-nav .cmd-nav');
    if(!links.length){return;}
    var secIds=['#sec-filter-bar','#sec-warroom','#sec-follow-up','#sec-core','#sec-insights','#sec-caliber'];
    var activeHref=secIds[0];
    var probe=window.scrollY+110;
    for(var i=0;i<secIds.length;i++){
      var node=document.querySelector(secIds[i]);
      if(node && node.offsetTop<=probe){activeHref=secIds[i];}
    }
    for(var j=0;j<links.length;j++){
      links[j].classList.toggle('is-current', links[j].getAttribute('href')===activeHref);
    }
  }
  function setLayoutMode(mode, scrollTargetSel){
    closeThemePopover();
    var next=(mode==='hud-screen')?'hud-screen':'report';
    state.layout=next;
    document.body.setAttribute('data-view-layout', next);
    if(next==='hud-screen'){
      document.body.setAttribute('data-hud-filter', state.hudPanels.filter?'open':'closed');
      document.body.setAttribute('data-hud-left', state.hudPanels.left?'open':'closed');
      document.body.setAttribute('data-hud-right', state.hudPanels.right?'open':'closed');
      document.body.setAttribute('data-hud-clean', state.hudPanels.clean?'1':'0');
      window.scrollTo(0, 0);
    }else{
      if(scrollTargetSel){
        setTimeout(function(){
          var tgt=document.querySelector(scrollTargetSel);
          if(tgt && tgt.scrollIntoView){tgt.scrollIntoView({behavior:'smooth', block:'start'});}
          syncStickyNavSpy();
        }, 35);
      }else{
        window.scrollTo(0, 0);
        syncStickyNavSpy();
      }
    }
    refreshHudButtons();
    syncLayoutSizes();
  }

  var initTheme=document.body.getAttribute('data-theme') || 'porcelain-light';
  try{
    var savedTheme=localStorage.getItem('handaas_warroom_theme');
    if(savedTheme && THEMES[savedTheme]){initTheme=savedTheme;}
  }catch(_){}
  state.theme=initTheme;
  document.body.setAttribute('data-theme', initTheme);

  if(window.innerWidth<1180){
    state.hudPanels.left=false; state.hudPanels.right=false;
  }
  document.body.setAttribute('data-hud-filter', state.hudPanels.filter?'open':'closed');
  document.body.setAttribute('data-hud-left', state.hudPanels.left?'open':'closed');
  document.body.setAttribute('data-hud-right', state.hudPanels.right?'open':'closed');
  document.body.setAttribute('data-hud-clean','0');
  syncTopOffset();

  // Keep the planar report map visible on open. The perspective map is optional.
  var initGeo=computeFilteredGeo(ALL_RECS);
  hudCtrl=initHudMap(initGeo, ALL_RECS);
  applyTheme(initTheme, false);
  if(!hudCtrl){
    var d3Btn=document.querySelector('[data-dim-btn="hud"]');
    if(d3Btn){d3Btn.style.display='none';}
  }
  setMapDimension('2d');
  refreshHudButtons();

  var resizeTimer=null;
  window.addEventListener('resize',function(){
    clearTimeout(resizeTimer);
    closeThemePopover();
    resizeTimer=setTimeout(syncLayoutSizes, 100);
  });
  window.addEventListener('scroll', syncStickyNavSpy, {passive:true});

  // Bind Theme Switcher, Sticky Return-to-Top, Layout Mode & Floating HUD Overlay Toggles
  var cycleBtns=document.querySelectorAll('[data-theme-cycle]');
  for(var tci=0;tci<cycleBtns.length;tci++){
    cycleBtns[tci].addEventListener('click',function(){
      var idx=THEME_ORDER.indexOf(state.theme);
      var nextTid=THEME_ORDER[(idx+1)%THEME_ORDER.length];
      applyTheme(nextTid, true);
      closeThemePopover();
    });
  }
  var menuBtns=document.querySelectorAll('[data-theme-menu-toggle]');
  for(var tmi=0;tmi<menuBtns.length;tmi++){
    menuBtns[tmi].addEventListener('click',function(ev){
      ev.stopPropagation();
      openThemePopover(this);
    });
  }
  var optBtns=document.querySelectorAll('[data-theme-select]');
  for(var toi=0;toi<optBtns.length;toi++){
    optBtns[toi].addEventListener('click',function(){
      var tid=this.getAttribute('data-theme-select');
      if(tid){applyTheme(tid, true);}
      closeThemePopover();
    });
  }
  document.addEventListener('click',function(ev){
    var pop=el('hud-theme-popover');
    if(!pop || pop.classList.contains('is-hidden')){return;}
    var t=ev.target;
    if(pop.contains(t) || (t && t.closest && t.closest('.theme-picker'))){return;}
    closeThemePopover();
  });
  var topBtns=document.querySelectorAll('[data-scroll-top], .sticky-brand');
  for(var sbi=0;sbi<topBtns.length;sbi++){
    topBtns[sbi].addEventListener('click',function(ev){
      ev.preventDefault();
      window.scrollTo({top:0, behavior:REDUCED_MOTION?'auto':'smooth'});
    });
  }
  var layoutBtns=document.querySelectorAll('[data-layout-toggle]');
  for(var li=0;li<layoutBtns.length;li++){
    layoutBtns[li].addEventListener('click',function(){
      var entering=state.layout!=='hud-screen';
      if(entering && hudCtrl){setMapDimension('hud');}
      setLayoutMode(entering?'hud-screen':'report');
    });
  }
  var hudPanelBtns=document.querySelectorAll('[data-hud-toggle]');
  for(var hi=0;hi<hudPanelBtns.length;hi++){
    hudPanelBtns[hi].addEventListener('click',function(){
      var key=this.getAttribute('data-hud-toggle');
      if(key){setHudPanel(key);}
    });
  }
  var cleanToggleBtn=el('hud-clean-toggle');
  if(cleanToggleBtn){cleanToggleBtn.addEventListener('click',function(){setHudClean();});}
  var navLinks=document.querySelectorAll('.cmd-nav');
  for(var ni=0;ni<navLinks.length;ni++){
    navLinks[ni].addEventListener('click',function(ev){
      var href=this.getAttribute('href')||'';
      if(state.layout==='hud-screen' && href.indexOf('#')===0){
        ev.preventDefault();
        setLayoutMode('report', href);
      }
    });
  }
  document.addEventListener('keydown',function(ev){
    if(ev.key==='Escape'){
      var pop=el('hud-theme-popover');
      if(pop && !pop.classList.contains('is-hidden')){closeThemePopover(); return;}
      if(state.layout==='hud-screen'){
        var tag=(document.activeElement && document.activeElement.tagName)?document.activeElement.tagName.toLowerCase():'';
        if(tag==='input'||tag==='select'||tag==='textarea'){document.activeElement.blur(); return;}
        setLayoutMode('report');
      }
    }
  });

  // Bind Pager
  var prevBtn=el('ops-prev'), nextBtn=el('ops-next');
  if(prevBtn){prevBtn.addEventListener('click',function(){if(state.page>1){state.page--;renderOpsTablePage(lastMatched);}});}
  if(nextBtn){nextBtn.addEventListener('click',function(){state.page++;renderOpsTablePage(lastMatched);});}

  // Bind Dimension Switcher (3D / 2D) & Camera Reset
  var dimBtns=document.querySelectorAll('[data-dim-btn]');
  for(var di=0;di<dimBtns.length;di++){
    dimBtns[di].addEventListener('click',function(){
      setMapDimension(this.getAttribute('data-dim-btn')||'2d');
    });
  }
  var resetCamBtn=el('map-reset-cam');
  if(resetCamBtn){
    resetCamBtn.addEventListener('click',function(){
      if(hudCtrl){hudCtrl.fly(state.view, state.city);}
    });
  }

  // Bind View Buttons (Focus / National)
  var viewBtns=document.querySelectorAll('[data-view-btn]');
  for(var vi=0;vi<viewBtns.length;vi++){
    viewBtns[vi].addEventListener('click',function(){
      state.view=this.getAttribute('data-view-btn')||'focus';
      state.city='all';
      for(var k=0;k<viewBtns.length;k++){viewBtns[k].classList.toggle('is-active', viewBtns[k]===this);}
      applyFilters(true);
    });
  }

  // Bind Tier Buttons
  var tierBtns=document.querySelectorAll('[data-tier-btn]');
  for(var ti=0;ti<tierBtns.length;ti++){
    tierBtns[ti].addEventListener('click',function(){
      state.tier=this.getAttribute('data-tier-btn')||'all';
      for(var k=0;k<tierBtns.length;k++){tierBtns[k].classList.toggle('is-active', tierBtns[k]===this);}
      applyFilters(true);
    });
  }

  // Bind City Chips
  var cityChips=document.querySelectorAll('[data-city-chip]');
  for(var ci=0;ci<cityChips.length;ci++){
    cityChips[ci].addEventListener('click',function(){
      selectCityFromMap(this.getAttribute('data-city-chip')||'all');
    });
  }

  // Bind Workbench Dropdowns
  var selectBindings=[
    ['flt-scale', 'scale', false],
    ['flt-capital', 'capital', false],
    ['flt-industry', 'industry', false],
    ['flt-qual', 'qual', false],
    ['flt-role', 'role', false],
    ['flt-hits', 'hits', true],
    ['flt-enrich', 'enrich', false]
  ];
  for(var sb=0;sb<selectBindings.length;sb++){
    (function(domId, key, isInt){
      var sNode=el(domId);
      if(!sNode){return;}
      sNode.addEventListener('change',function(){
        state[key]=isInt?(parseInt(this.value||'0', 10)||0):(this.value||'all');
        applyFilters(true);
      });
    })(selectBindings[sb][0], selectBindings[sb][1], selectBindings[sb][2]);
  }

  // Bind Synced Search Inputs (Filter Bar + Lower Table)
  function handleSearchChange(val){
    state.search=(val||'').trim().toLowerCase();
    var s1=el('flt-search'), s2=el('ops-search');
    if(s1 && s1.value!==val){s1.value=val;}
    if(s2 && s2.value!==val){s2.value=val;}
    applyFilters(true);
  }
  if(el('flt-search')){el('flt-search').addEventListener('input',function(){handleSearchChange(this.value);});}
  if(el('ops-search')){el('ops-search').addEventListener('input',function(){handleSearchChange(this.value);});}

  // Bind Reset & CSV Export
  var resetBtn=el('flt-reset');
  if(resetBtn){
    resetBtn.addEventListener('click',function(){
      state.tier='all'; state.city='all'; state.scale='all'; state.capital='all';
      state.industry='all'; state.qual='all'; state.role='all'; state.hits=0; state.enrich='all'; state.search='';
      for(var k=0;k<tierBtns.length;k++){tierBtns[k].classList.toggle('is-active', tierBtns[k].getAttribute('data-tier-btn')==='all');}
      for(var sb2=0;sb2<selectBindings.length;sb2++){
        var sn=el(selectBindings[sb2][0]);
        if(sn){sn.value=selectBindings[sb2][2]?'0':'all';}
      }
      if(el('flt-search')){el('flt-search').value='';}
      if(el('ops-search')){el('ops-search').value='';}
      applyFilters(true);
    });
  }
  var exportBtn=el('flt-export-csv');
  if(exportBtn){exportBtn.addEventListener('click', exportFilteredCSV);}

  // Bind Initial Static Queue / Table Rows
  var cards=document.querySelectorAll('.queue-item');
  for(var qi=0;qi<cards.length;qi++){
    cards[qi].addEventListener('click',function(){renderDossier(this.getAttribute('data-cid'));});
  }
  var allRows=document.querySelectorAll('#core-ops-table tbody tr, #iso-ops-table tbody tr');
  for(var ri=0;ri<allRows.length;ri++){
    allRows[ri].addEventListener('click',function(){renderDossier(this.getAttribute('data-cid'));});
  }

  // Bind 2D Map Beacon Click
  if(mapChart){
    mapChart.on('click',function(params){
      if(params && params.componentType==='series' && params.seriesName==='城市潜客信标' && params.data && params.data.city){
        selectCityFromMap(params.data.city);
      }
    });
  }

  lastMatched=ALL_RECS.slice();

  // HUD decode effect for KPI read-outs (final text is already in the DOM for no-JS / print)
  (function(){
    if(REDUCED_MOTION){return;}
    var nodes=document.querySelectorAll('[data-scramble]');
    var CH='ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789#$%';
    var items=[];
    for(var i=0;i<nodes.length;i++){items.push({el:nodes[i], text:nodes[i].textContent||''});}
    if(!items.length){return;}
    var t0=performance.now();
    function tick(){
      var p=Math.min(1,(performance.now()-t0)/950);
      for(var k=0;k<items.length;k++){
        var it=items[k], out='';
        if(p>=1){it.el.textContent=it.text; continue;}
        for(var j=0;j<it.text.length;j++){
          var ch=it.text.charAt(j);
          if(ch===','||ch==='.'||ch===' '||p>=(j+1)/(it.text.length+1)+0.15){out+=ch;}
          else{out+=CH.charAt(Math.floor(Math.random()*CH.length));}
        }
        it.el.textContent=out;
      }
      if(p<1){requestAnimationFrame(tick);}
    }
    requestAnimationFrame(tick);
  })();
})();"""


def _build_pm_data_insights(
    report: Mapping[str, Any],
    core: Mapping[str, Any],
    gmap: Mapping[str, str],
) -> list[dict[str, str]]:
    """Build strictly evidence-first (先讲依据，再说结论) insights for prospect-mining reports."""
    items: list[dict[str, str]] = []
    scope, _ = analyze_follow_up_scope(core)
    coverage, priority, review = follow_up_copy(scope)
    items.append({
        "index": "01",
        "topic": "候选覆盖、跟进分档与复核进度",
        "tag": "跟进分档",
        "tone": "info",
        "evidence": coverage + priority,
        "conclusion": review + EVIDENCE_BOUNDARY,
    })

    # 2. TAM/SAM & Multi-channel sourcing headroom (when available)
    tam_funnel = core.get("tam_funnel") or []
    sourcing_stats = core.get("sourcing_channel_stats") or []
    if tam_funnel or sourcing_stats:
        tam_bits = [
            f"{st.get('tier_tag') or st.get('label')} {int(st['total']):,} 家"
            for st in tam_funnel[:3]
            if isinstance(st, Mapping) and isinstance(st.get("total"), int)
        ]
        src_bits = [
            f"{sst.get('label')}全库 {int(sst['pool_total']):,} 家（本批采样 {int(sst.get('fetched') or 0)} 家）"
            for sst in sourcing_stats[:3]
            if isinstance(sst, Mapping) and isinstance(sst.get("pool_total"), int)
        ]
        ev_parts = []
        if tam_bits:
            ev_parts.append("，".join(tam_bits))
        if src_bits:
            ev_parts.append("各来源的候选数量如下。" + "；".join(src_bits))
        if ev_parts:
            items.append({
                "index": f"{len(items) + 1:02d}",
                "topic": "各地区、行业和渠道的候选企业数",
                "tag": "增量空间",
                "tone": "opportunity",
                "evidence": "；".join(ev_parts) + "。",
                "conclusion": "继续补充名单时，分别核对生产工厂、区域经销商和参展企业，并按统一社会信用代码去重。",
            })

    # 3. Regional & Industry concentration from real insights/records
    raw_ins = [it for it in (report.get("insights") or []) if isinstance(it, Mapping)]
    for it in raw_ins[:4]:
        feat = humanize_signal_text(str(it.get("feature") or "").strip(), custom_map=gmap)
        ev_t = humanize_signal_text(str(it.get("evidence") or "").strip(), custom_map=gmap)
        co_t = humanize_signal_text(str(it.get("interpretation") or "").strip(), custom_map=gmap)
        if not ev_t or not co_t or not re.search(r"\d", ev_t):
            continue
        if len(ev_t) < 16 or ev_t == co_t:
            continue
        co_clean = co_t.strip()
        if not co_clean.endswith(("。", "！", "?")):
            co_clean += "。"
        if not ev_t.endswith(("。", "！", "?")):
            ev_t += "。"
        items.append({
            "index": f"{len(items) + 1:02d}",
            "topic": feat or "核心客群分布洞察",
            "tag": "结构聚焦",
            "tone": "info",
            "evidence": ev_t,
            "conclusion": co_clean,
        })
        if len(items) >= 4:
            break

    # 4. Risk dual-track stratification (when available)
    rs = core.get("risk_stratification_summary") if isinstance(core.get("risk_stratification_summary"), Mapping) else {}
    checked_n = int(rs.get("checked_count") or 0)
    if checked_n > 0:
        red_n = int(rs.get("redline_excluded_count") or 0)
        watch_n = int(rs.get("current_watch_count") or 0)
        hist_n = int(rs.get("historical_only_preserved_count") or 0)
        clean_n = int(rs.get("clean_count") or 0)
        cutoff = str(rs.get("cutoff_date") or "近12个月")
        ev = (
            f"以 {cutoff} 为时效切分点对 {checked_n} 家重点目标客户核查风险记录："
            f"当前高风险事项 {red_n} 家、近期事项待核 {watch_n} 家、仅有历史已结记录 {hist_n} 家、核查范围内未发现所列事项 {clean_n} 家。"
        )
        conc = (
            f"对当前高风险事项按案号复核，历史已结事项另列。"
            f"涉及账期或预付款时，逐户核实近期履行状态。"
        )
        items.append({
            "index": f"{len(items) + 1:02d}",
            "topic": "重点客群风险核查（当前与历史事项）",
            "tag": "近期事项待核" if red_n > 0 or watch_n > 0 else "风险记录",
            "tone": "warn" if (red_n > 0 or watch_n > 0) else "info",
            "evidence": ev,
            "conclusion": conc,
        })

    # Re-index cleanly
    for idx, x in enumerate(items, 1):
        x["index"] = f"{idx:02d}"
    return items


_PM_HL_RE = re.compile(
    r"(?P<logic>(?:^|[，,；;])(?:基于|根据|依据|结合|对照|可以看出|可以分析出|可以判断|由此可见|说明))"
    r"|(?P<risk>高危红线|坏账隐患|泄密风险|风控隔离|拦截)"
    r"|(?P<pos>客群纯度高|精准分层|保护性保留|当期与历史双清洁|当期清洁|优质潜客|避免误杀|避免了误杀)"
    r"|(?P<opp>优先攻坚|滚雪球扩样|规模触达效应|高转化细分场景|属地化陌拜|三通道并行|增量空间)"
    r"|(?P<num>(?:约\s*)?\d[\d,]*(?:\.\d+)?\s*(?:%|％|家|组|条|项)|\d{4}-\d{2}-\d{2}|近\s*12\s*个月|[AB]\s*级)"
    r"|(?P<ent>「[^」]{2,26}」)"
)


def _highlight_pm_sentence_html(sentence: str) -> str:
    cls_map = {
        "logic": "hl-logic",
        "risk": "hl-risk",
        "pos": "hl-pos",
        "opp": "hl-opp",
        "num": "hl-num",
        "ent": "hl-ent",
    }
    out = []
    pos = 0
    for m in _PM_HL_RE.finditer(sentence):
        if m.start() > pos:
            out.append(_esc(sentence[pos : m.start()]))
        k = m.lastgroup or ""
        t = m.group(0)
        if k == "logic" and t[0] in "，,；;":
            out.append(_esc(t[0]))
            out.append(f'<span class="hl-logic">{_esc(t[1:])}</span>')
        elif k in cls_map:
            out.append(f'<span class="{cls_map[k]}">{_esc(t)}</span>')
        else:
            out.append(_esc(t))
        pos = m.end()
    if pos < len(sentence):
        out.append(_esc(sentence[pos:]))
    return "".join(out)


def _highlight_pm_sentence_md(sentence: str) -> str:
    out = []
    pos = 0
    for m in _PM_HL_RE.finditer(sentence):
        if m.start() > pos:
            out.append(sentence[pos : m.start()])
        k = m.lastgroup or ""
        t = m.group(0)
        if k == "logic" and t[0] in "，,；;":
            out.append(t[0])
            out.append(f"**{t[1:]}**")
        elif k in ("logic", "risk", "pos", "opp", "num"):
            out.append(f"**{t}**")
        else:
            out.append(t)
        pos = m.end()
    if pos < len(sentence):
        out.append(sentence[pos:])
    return "".join(out)


def _fuse_pm_sentence(ev: str, co: str, _idx_zero: int) -> str:
    ev = scrub_public_copy(ev).strip("。；;，, ")
    co = scrub_public_copy(co).strip("。；;，, ")
    return "。".join(part for part in (ev, co) if part) + "。"


def _render_pm_data_insights_html(items: Sequence[Mapping[str, str]]) -> str:
    if not items:
        return ""
    rows = []
    for i, it in enumerate(items):
        tone = _esc(it.get("tone") or "info")
        sent = _fuse_pm_sentence(it["evidence"], it["conclusion"], i)
        rows.append(
            f'<div class="pm-ins-item tone-{tone}">'
            f'<span class="pm-ins-num">{_esc(it["index"])}</span>'
            f'<div class="pm-ins-body">'
            f'<div class="pm-ins-top">'
            f'<span class="pm-ins-topic">{_esc(it["topic"])}</span>'
            f'<span class="pm-ins-tag">{_esc(it["tag"])}</span>'
            f'</div>'
            f'<p class="pm-ins-sent">{_highlight_pm_sentence_html(sent)}</p>'
            f'</div>'
            f'</div>'
        )
    return (
        '<section id="v2-data-insights" class="tac-panel pm-insights-panel">'
        '<div class="panel-head" style="margin-bottom:10px;">'
        '<h3 class="panel-title">本批筛选结果</h3>'
        '</div>'
        f'<div class="pm-ins-list">{"".join(rows)}</div>'
        '</section>'
    )


def _render_pm_data_insights_md(items: Sequence[Mapping[str, str]]) -> str:
    if not items:
        return ""
    lines = ["## 数据洞察", ""]
    for i, it in enumerate(items, 1):
        sent = _fuse_pm_sentence(it["evidence"], it["conclusion"], i - 1)
        lines.append(f"{i}. **{it['index']}｜{it['topic']}**（{it['tag']}）：{_highlight_pm_sentence_md(sent)}")
    lines.append("")
    return "\n".join(lines)


def _market_scope_label(text: str) -> str:
    return (
        text.replace("大盘（在营）", "（在营）")
        .replace("在营大盘", "在营企业")
        .replace("零导出即时摸底 ", "")
        .replace("存续在营企业总盘", "在营企业")
    )


def render_html(
    report: dict[str, Any],
    *,
    vendor_path: Path | None = None,
    china_geo_path: Path | None = None,
    hud_geo_path: Path | None = None,
) -> str:
    """Render a standalone prospect report with a static map and optional filters."""
    report = refresh_follow_up_summary(report)
    core = report.get("core_analysis") or {}
    scope, shortlist = analyze_follow_up_scope(core)
    caliber = report.get("caliber") or {}
    ds = report.get("data_source") or {}
    qr = ds.get("quality_report") or {}
    brief = core.get("targeting_brief") or report.get("subject") or {}
    disc = (brief.get("discovery_context") if isinstance(brief, dict) else None) or {}
    synthetic_demo = bool(core.get("synthetic_demo"))

    geo_db = _load_china_geo(china_geo_path)
    map_spec, map_meta, resolved_by_id = _build_battle_map_spec(core, geo_db)
    left_charts, industry_chart = _build_rail_charts(core)
    gmap = _group_label_map(core)

    core_prospects = core.get("core_prospects") or []
    isolated = core.get("isolated_peers_channels") or []

    # Build unified target dossiers for right rail + JS interactivity
    targets_payload: list[dict[str, Any]] = []
    shortlist_ids = set(scope["shortlist_candidate_ids"])
    queue_prospects = list(shortlist) + [c for c in core_prospects if c.get("candidate_id") not in shortlist_ids]
    for c in queue_prospects[:80]:
        cid = str(c.get("candidate_id") or "")
        targets_payload.append(_build_target_payload(c, resolved_by_id.get(cid, (c.get("province") or "-", c.get("city") or "-", None)), is_isolated=False, gmap=gmap))
    for c in isolated[:40]:
        cid = str(c.get("candidate_id") or "")
        targets_payload.append(_build_target_payload(c, resolved_by_id.get(cid, (c.get("province") or "-", c.get("city") or "-", None)), is_isolated=True, gmap=gmap))

    default_target = targets_payload[0] if targets_payload else None

    # Top KPI Strip
    metrics = report.get("metrics") or []
    kpi_html = "".join(
        f'<div class="kpi-card"><div class="kpi-label">{_esc(m.get("label"))}</div>'
        f'<div class="kpi-value" data-scramble="1">{_esc(m.get("value"))}</div>'
        f'<div class="kpi-hint">{_esc(m.get("hint"))}</div></div>'
        for m in metrics
    )

    # Left Rail charts
    left_rail_html = "".join(_chart_box(t, s, sub) for t, s, sub in left_charts)

    # Center Map + City chips (cap chip strip at top 18 active cities so layout stays crisp)
    default_view = map_spec["default_view"]
    focus_active = " is-active" if default_view == "focus" else ""
    nat_active = " is-active" if default_view == "national" else ""
    total_all_city_recs = sum(cm["total_all"] for cm in map_meta["cities"])
    city_chips_html = f'<button type="button" class="city-chip is-active" data-city-chip="all">全部地区 ({total_all_city_recs})</button>' + "".join(
        f'<button type="button" class="city-chip" data-city-chip="{_esc(cm["city"])}">{_esc(cm["city"])} ({cm["total_all"]})</button>'
        for cm in map_meta["cities"][:18]
    )
    map_box_html = _chart_box("潜在客户区域分布地图", map_spec, "", role="battle-map")
    map_viewport_html = (
        f'<div id="map-viewport" class="map-viewport" data-map-mode="2d">'
        f'  {map_box_html}'
        f'  <div id="hud-map-stage" class="hud-map-stage" data-theater="{_esc(map_meta["theater_label"])}">'
        f'    <div id="hud-camera"><div id="hud-plane">'
        f'      <canvas id="hud-map-canvas"></canvas><canvas id="hud-fx-canvas"></canvas><div id="hud-cols"></div>'
        f'    </div></div>'
        f'    <div class="hud-scan"></div><div class="hud-vig"></div>'
        f'    <canvas id="hud-overlay"></canvas>'
        f'    <div id="hud-labels" class="hud-labels"></div>'
        f'    <div id="hud-tooltip" class="hud-tooltip is-hidden"></div>'
        f'  </div>'
        f'</div>'
    )

    # Center Bottom sub-grid: Industry Chart + Discovery Direction Brief
    ind_box_html = _chart_box(*industry_chart) if industry_chart else ""
    strategy_summary_txt = str((core.get("active_strategy") or {}).get("human_summary") or "")
    scenarios_txt = "、".join(disc.get("priority_scenarios") or []) or (caliber.get("match_target") or "-")
    scales_found = []
    for c in core_prospects:
        sc = str(c.get("scale") or "").strip()
        if sc and sc != "-" and sc not in scales_found:
            scales_found.append(sc)
    size_txt = disc.get("target_size_preference") or (
        f"覆盖{' / '.join(scales_found[:3])}等核心制造业主体，支持按规模与注资动态分层"
        if scales_found else "覆盖大/中/小企业全梯队，支持在上方工作台按规模注资动态分层"
    )
    depts_found = []
    for c in core_prospects:
        dp = str(c.get("target_department") or "").strip()
        if dp and dp != "-" and dp not in depts_found:
            depts_found.append(dp)
    depts_txt = "、".join(disc.get("typical_decision_depts") or []) or (
        "；".join(depts_found[:2]) if depts_found else "按企业体量动态适配关键决策链"
    )
    bench_txt = "、".join(disc.get("benchmark_customers") or [])
    kw_match = re.search(r"核心业务词：([^；]+)", strategy_summary_txt)
    kw_line = f" · 重点领域：{kw_match.group(1)}" if kw_match else ""
    target_pos_value = f"{size_txt}（参考生态：{bench_txt}）" if bench_txt else f"{size_txt}{kw_line}"
    dir_box_html = (
        f'<div class="chart-card">'
        f'  <div class="chart-head"><h4 class="chart-title">目标客户画像定位</h4><p class="chart-sub">提供首通沟通的场景与部门参考</p></div>'
        f'  <div class="brief-box">'
        f'    <div class="brief-kv"><label>核心落地场景</label><span>{_esc(scenarios_txt)}</span></div>'
        f'    <div class="brief-kv"><label>目标客群画像</label><span>{_esc(target_pos_value)}</span></div>'
        f'    <div class="brief-kv"><label>关键切入部门</label><span>{_esc(depts_txt)}</span></div>'
        f'  </div>'
        f'</div>'
    )

    # Right Rail Queue Items
    queue_items_html = []
    for idx, t in enumerate(targets_payload):
        sel_cls = " is-selected" if idx == 0 else ""
        b_cls = _priority_badge_class(t["priority"], t["tier"], t["is_isolated"])
        search_blob = f"{t['candidate_id']} {t['name']} {t['city']} {t['industry']} {t['match_reason']}".lower()
        sc_meta = _format_scale_cap(t["scale"], t["reg_capital_display"])
        meta_mid = sc_meta if sc_meta != "-" else t["industry"]
        queue_items_html.append(
            f'<button type="button" class="queue-item{sel_cls}" data-cid="{_esc(t["candidate_id"])}" '
            f'data-tier="{_esc(t["tier"])}" data-isolated="{"1" if t["is_isolated"] else "0"}" '
            f'data-city="{_esc(t["city"])}" data-search="{_esc(search_blob)}">'
            f'  <div class="qi-top">'
            f'    <span class="qi-name">{_esc(t["name"])}</span>'
            f'    <span class="t-badge {b_cls}">{_esc(t["priority"])} · {_esc(t["tier"] or "隔离")}</span>'
            f'  </div>'
            f'  <div class="qi-meta">'
            f'    <span>{_esc(t["city"])}</span>'
            f'    <span>{_esc(meta_mid)}</span>'
            f'    <span>命中 {t["matched_group_count"]} 组 / {t["composite_score"]} 分</span>'
            f'  </div>'
            f'</button>'
        )

    # Unified Full Dataset + Core Prospects Initial Table (first 50 static rows)
    core_rows = []
    core_row_attrs = []
    all_records_data: list[dict[str, Any]] = []

    def _to_record_entry(c: dict[str, Any], *, is_isolated: bool) -> dict[str, Any]:
        cid = str(c.get("candidate_id") or "")
        prov, city, coord = resolved_by_id.get(cid, (c.get("province") or "-", c.get("city") or "-", None))
        tier = str(c.get("tier") or "")
        prio = str(c.get("priority") or ("P3" if is_isolated else "-"))
        prio_cn = str(c.get("priority_cn") or c.get("tier_cn") or ("P3-隔离暂缓" if is_isolated else "-"))
        hits_count = c.get("matched_group_count")
        if hits_count is None or hits_count == "":
            hits_count = len(c.get("matched_filter_groups") or [])
        score_val = c.get("composite_score") if c.get("composite_score") is not None else 0
        hits_txt = f"{hits_count}组 / {score_val}"
        if prov and prov != "-" and city and city != "-":
            region_txt = f"{prov}/{city}"
        elif prov and prov != "-":
            region_txt = prov
        else:
            region_txt = city or "-"
        scale_raw = str(c.get("scale") or "-")
        cap_disp = str(c.get("reg_capital_display") or "-")
        scale_cap = _format_scale_cap(scale_raw, cap_disp)
        quals = _merged_filter_tags(c)
        reason_cn = humanize_signal_text(c.get("match_reason") or "-", custom_map=gmap)
        groups_cn = _localize_group_list(c.get("matched_filter_groups") or c.get("recall_channels") or [], gmap)
        s_blob = f"{cid} {c.get('name','')} {prov} {city} {c.get('industry','')} {scale_cap} {' '.join(quals)} {' '.join(groups_cn)} {reason_cn}".lower()
        dr = c.get("risk_dual_track") if isinstance(c.get("risk_dual_track"), dict) else {}
        risk_tier_cn = str(dr.get("risk_tier_cn") or "未触发单企风险核验") if dr.get("risk_checked") else "未触发单企风险核验"
        return {
            "cid": cid,
            "prio": prio,
            "prio_cn": prio_cn,
            "tier": tier,
            "tier_cn": c.get("tier_cn") or ("疑似同行/渠道隔离" if is_isolated else "-"),
            "iso": 1 if is_isolated else 0,
            "hits_count": int(hits_count or 0),
            "score": score_val,
            "hits_txt": hits_txt,
            "name": c.get("name") or "-",
            "role": c.get("commercial_role_cn") or "-",
            "prov": prov,
            "city": city,
            "coord": coord,
            "region": region_txt,
            "industry": c.get("industry") or "-",
            "scale": scale_raw,
            "scale_bucket": _scale_bucket(scale_raw),
            "cap_wan": _extract_capital_wan(c),
            "cap_disp": cap_disp,
            "scale_cap": scale_cap,
            "quals": quals,
            "groups_cn": groups_cn,
            "enrich": _infer_enrich_level(c),
            "risk_tier_cn": risk_tier_cn,
            "reason": reason_cn,
            "pain": c.get("scenario_pain_fit") or "-",
            "dept": c.get("target_department") or "-",
            "watchouts": c.get("watchouts") or "-",
            "search": s_blob,
        }

    for idx_c, c in enumerate(core_prospects[:5000]):
        entry = _to_record_entry(c, is_isolated=False)
        all_records_data.append(entry)
        if idx_c < 50:
            core_rows.append([
                entry["cid"],
                entry["prio_cn"],
                entry["hits_txt"],
                entry["name"],
                entry["role"],
                entry["region"],
                entry["industry"],
                entry["scale_cap"],
                entry["reason"],
                entry["pain"],
                entry["dept"],
                entry["watchouts"],
            ])
            core_row_attrs.append({
                "data-cid": entry["cid"],
                "data-tier": entry["tier"],
                "data-isolated": "0",
                "data-city": entry["city"],
                "data-search": entry["search"],
            })

    for c in isolated[:500]:
        all_records_data.append(_to_record_entry(c, is_isolated=True))

    filter_bar_html = _build_filter_bar_html(all_records_data)

    core_table_html = _html_table(
        ["编号", "推进优先级", "信号 / 评分", "企业名称", "商业角色", "所在区域", "所属行业", "规模 / 注册资本", "核心推荐理由", "场景痛点契合点", "建议切入部门", "跟进注意事项"],
        core_rows,
        table_id="core-ops-table",
        row_attrs=core_row_attrs,
    )

    priority_table_html = _html_table(
        ["顺序", "编号", "企业名称", "跟进分档", "排序依据", "复核进度"],
        [
            [
                index,
                c.get("candidate_id"),
                c.get("name"),
                c.get("priority") or "-",
                "、".join(_localize_group_list(c.get("matched_filter_groups") or [], gmap))
                or humanize_signal_text(c.get("match_reason") or "-", custom_map=gmap),
                follow_up_status(c),
            ]
            for index, c in enumerate(shortlist, 1)
        ],
        table_id="follow-up-shortlist",
    )
    _, priority_text, review_text = follow_up_copy(scope)

    # Insights & Summary
    summary_text = humanize_signal_text(report.get("summary") or "", custom_map=gmap)
    exec_points = [humanize_signal_text(p, custom_map=gmap) for p in (report.get("executive_summary") or [])]
    pts_html = "".join(f"<li>{_eh(p)}</li>" for p in exec_points)
    insights = report.get("insights") or []
    insight_cards = []
    for it in insights:
        feature = humanize_signal_text(it.get("feature"), custom_map=gmap)
        evidence = humanize_signal_text(it.get("evidence"), custom_map=gmap)
        interpretation = humanize_signal_text(it.get("interpretation"), custom_map=gmap)
        if feature == "大盘容量摸底与多通道获客渗透空间":
            feature = "区域企业规模与渠道检索"
            evidence = _market_scope_label(evidence)
            if interpretation == (
                "先以零导出即时容量摸底校准区域与行业大盘，再联动工厂/渠道/展商多通道精准补召回，"
                "既能把握宏观市场天花板，也能快速锁定高活跃度目标企业。"
            ):
                interpretation = "先对照区域及行业企业数量，再分别核对各渠道的本批样本。"
        insight_cards.append(
            f'<div class="insight-card"><strong>{_esc(feature)}</strong>'
            f'<div>依据：{_eh(evidence)}</div>'
            f'<div class="insight-interp">{_eh(interpretation)}</div></div>'
        )

    pm_insights_items = _build_pm_data_insights(report, core, gmap)
    pm_insights_html = _render_pm_data_insights_html(pm_insights_items)

    # TAM/SAM Macro Sizing & Multi-Channel Sourcing section (only rendered when populated)
    tam_funnel = core.get("tam_funnel") or []
    sourcing_stats = core.get("sourcing_channel_stats") or []
    tam_sourcing_html = ""
    if tam_funnel or sourcing_stats:
        cards: list[str] = []
        for st in tam_funnel:
            if isinstance(st.get("total"), int):
                cards.append(
                    f'<div class="tam-card">'
                    f'<div class="tam-tag">企业范围</div>'
                    f'<div class="tam-val">{int(st["total"]):,} 家</div>'
                    f'<div class="tam-lbl">{_esc(_market_scope_label(st.get("label") or "-"))}</div>'
                    f'<div class="tam-desc">{_esc(_market_scope_label(st.get("rationale") or ""))}</div>'
                    f'</div>'
                )
        for sst in sourcing_stats:
            pt = sst.get("pool_total")
            pt_disp = f"{int(pt):,} 家" if isinstance(pt, int) else "-"
            cards.append(
                f'<div class="tam-card is-channel">'
                f'<div class="tam-tag">本批查看 {int(sst.get("fetched") or 0)} 家</div>'
                f'<div class="tam-val">{_esc(pt_disp)}</div>'
                f'<div class="tam-lbl">{_esc(sst.get("label") or "-")}</div>'
                f'<div class="tam-desc">{_esc(sst.get("purpose") or "")}</div>'
                f'</div>'
            )
        if cards:
            tam_sourcing_html = (
                f'<section id="sec-tam-sourcing" class="tac-panel">'
                f'  <div class="panel-head">'
                f'    <h3 class="panel-title">各渠道检索范围和样本数</h3>'
                f'    <span class="panel-sub">企业可能同时出现在多个渠道，各渠道数量分别统计</span>'
                f'  </div>'
                f'  <div class="tam-grid">{"".join(cards)}</div>'
                f'</section>'
            )

    # Current vs Historical Risk Stratification section (only rendered when >=1 enterprise risk-checked)
    risk_summary = core.get("risk_stratification_summary") or {}
    risk_section_html = ""
    if int(risk_summary.get("checked_count") or 0) > 0:
        r_checked = int(risk_summary.get("checked_count") or 0)
        r_red = int(risk_summary.get("redline_excluded_count") or 0)
        r_watch = int(risk_summary.get("current_watch_count") or 0)
        r_hist = int(risk_summary.get("historical_only_preserved_count") or 0)
        r_clean = int(risk_summary.get("clean_count") or 0)
        r_cut = str(risk_summary.get("cutoff_date") or "近12个月")
        audit_rows_raw = risk_summary.get("audit_rows") or []
        audit_table_rows = [
            [
                row.get("candidate_id", "-"),
                row.get("name", "-"),
                row.get("risk_tier_cn", "-"),
                row.get("current_summary", "-"),
                row.get("historical_summary", "-"),
                row.get("disposition", "-"),
            ]
            for row in audit_rows_raw[:20]
        ]
        audit_tbl_html = _html_table(
            ["编号", "企业名称", "风险时效分层", "当前存续 / 近12个月风险", "12个月前历史 / 已移出风险", "核查结果"],
            audit_table_rows,
            table_id="risk-dual-table",
        ) if audit_table_rows else '<p class="panel-sub">本次核验企业当前及历史维度均未检出异常或涉诉记录。</p>'
        risk_section_html = (
            f'<section id="sec-risk-dual" class="tac-panel">'
            f'  <div class="panel-head">'
            f'    <h3 class="panel-title">客户风险核查</h3>'
            f'    <span class="panel-sub">时间切分点：{_esc(r_cut)} · 已核验 {r_checked} 家 · 分别记录当前和历史事项</span>'
            f'  </div>'
            f'  <div class="risk-kpi-grid">'
            f'    <div class="risk-kpi-card is-redline"><div class="risk-kpi-lbl">当前高风险（已剔除）</div><div class="risk-kpi-val">{r_red} 家</div><div class="risk-kpi-sub">失信 / 限高 / 仍在列经营异常 / 近12月被执行</div></div>'
            f'    <div class="risk-kpi-card is-watch"><div class="risk-kpi-lbl">当前/近12月一般关注（保留跟进）</div><div class="risk-kpi-val">{r_watch} 家</div><div class="risk-kpi-sub">近12月一般涉诉/公告，提示首次联系时核实</div></div>'
            f'    <div class="risk-kpi-card is-hist"><div class="risk-kpi-lbl">仅有历史记录（保留）</div><div class="risk-kpi-val">{r_hist} 家</div><div class="risk-kpi-sub">12 个月前事项或已移出的异常记录</div></div>'
            f'    <div class="risk-kpi-card is-clean"><div class="risk-kpi-lbl">未发现相关风险记录</div><div class="risk-kpi-val">{r_clean} 家</div><div class="risk-kpi-sub">涉诉与经营异常维度均无风险记录</div></div>'
            f'  </div>'
            f'  {audit_tbl_html}'
            f'</section>'
        )

    # Isolated Peers & Channels
    iso_rows = []
    iso_attrs = []
    for c in isolated[:30]:
        cid = str(c.get("candidate_id") or "")
        prov, city, _ = resolved_by_id.get(cid, (c.get("province") or "-", c.get("city") or "-", None))
        iso_rows.append([cid, c.get("commercial_role_cn"), c.get("name"), f"{prov}/{city}", humanize_signal_text(c.get("match_reason", "-"), custom_map=gmap)])
        iso_attrs.append({"data-cid": cid})
    iso_table_html = _html_table(
        ["编号", "企业角色", "企业名称", "地区", "单列原因"],
        iso_rows,
        table_id="iso-ops-table",
        row_attrs=iso_attrs,
    ) if iso_rows else '<p class="panel-sub">本批没有另列的同行或渠道企业。</p>'

    # Caliber & Multi-filter audit
    strategy = core.get("active_strategy") or {}
    mf_stats = core.get("multi_filter_stats") or []
    tag_stats = core.get("tag_filter_stats") or []
    dsl_pretty = json.dumps(strategy.get("advanced_filter") or {}, ensure_ascii=False, indent=2)
    tier_code = str(core.get("selected_tier") or "balanced")
    comp_code = str(core.get("composite_mode") or "weighted_overlap")
    tier_disp = STRATEGY_TIER_LABELS.get(tier_code, tier_code)
    comp_disp = COMPOSITE_MODE_LABELS.get(comp_code, comp_code)
    gen_at_raw = str(ds.get("generated_at") or "-")
    gen_at_disp = gen_at_raw.replace("T", " ").replace("+00:00", "")[:19] if "T" in gen_at_raw else gen_at_raw
    srv_raw = str(ds.get("mcp_server") or "prospect-mining-mcp-server")
    srv_disp = MCP_SERVER_LABELS.get(srv_raw, srv_raw)
    caliber_rows = [
        ["目标业务描述", caliber.get("match_target", "-")],
        ["筛选策略与覆盖模式", f"{tier_disp} / {comp_disp}"],
        ["主画像规则摘要", humanize_signal_text(strategy.get("human_summary", "-"), custom_map=gmap)],
        ["数据范围与余量", caliber.get("data_scope", "-")],
        *(
            [[
                "已补充筛选字段",
                "共完成 "
                + str(len(tag_stats))
                + " 项集合标签/分档核验（"
                + "；".join(
                    f"{humanize_signal_text(t.get('label'), custom_map=gmap)} {t.get('tagged_count', 0)}家/"
                    f"{TAG_EXEC_MODE_LABELS.get(str(t.get('mode') or ''), '集合查询')}"
                    for t in tag_stats[:6]
                )
                + (" 等" if len(tag_stats) > 6 else "")
                + "）",
            ]]
            if tag_stats
            else []
        ),
        ["章节完整度", f"{qr.get('populated_sections', 0)}/{qr.get('total_sections', 0)} 章节 ({qr.get('coverage_pct', 0)}%)"],
        ["数据服务标识", srv_disp],
        [
            "数据参考维度",
            "、".join(
                dict.fromkeys(
                    re.sub(r"\s*[（(][0-9a-f]{24}[）)]", "", str(p), flags=re.I).strip()
                    for p in (caliber.get("products") or [])
                    if str(p).strip()
                )
            ) or "-",
        ],
        ["数据边界与合规声明", caliber.get("limit", "-")],
    ]
    mf_table = ""
    if mf_stats:
        mf_rows = [
            [
                format_filter_group(s.get("group_id"), short=True, custom_map=gmap),
                s.get("label") or format_filter_group(s.get("group_id"), custom_map=gmap),
                FILTER_ROLE_LABELS.get(str(s.get("role") or ""), "差集排噪"),
                s.get("weight"),
                s.get("pool_total") if s.get("pool_total") is not None else "-",
                s.get("fetched", "-"),
            ]
            for s in mf_stats
        ]
        mf_table = _html_table(["信号维度", "通道名称", "作用", "权重", "全库匹配数", "纳入分析数"], mf_rows)

    demo_badge = '<span class="demo-pill">演示样本</span>' if synthetic_demo else ""
    is_channels = bool(sourcing_stats)
    scene = "channels" if is_channels else "region"
    scene_label = "多渠道企业筛选" if is_channels else "区域客户名录"
    report_title = report.get("title") or "目标客户筛选与拓展清单"
    cover_title = scene_label if is_channels else report_title
    business = brief.get("user_business") if isinstance(brief, dict) else ""
    region_label = map_meta["theater_label"]
    cover_facts = [("直客候选", f'{len(core_prospects):,} 家')]
    if is_channels:
        cover_facts.append(("检索渠道", f"{len(sourcing_stats):,} 类"))
    elif map_meta["city_count"]:
        cover_facts.append(("候选所在城市", f'{map_meta["city_count"]:,} 座'))
    if scope["shortlist_count"]:
        cover_facts.append(("优先联系名单", f'{scope["shortlist_count"]:,} 家'))
    cover_stats = "".join(
        f"<div><dt>{label}</dt><dd>{value}</dd></div>" for label, value in cover_facts
    )
    if is_channels:
        overview_text = "先比较各渠道的检索范围和抽查数量，再查看本批候选企业。"
        overview_link = '<a href="#sec-tam-sourcing">查看各渠道检索情况</a>'
    else:
        overview_text = (
            "在地图上选择城市，查看分布和对应企业。"
            if map_meta["city_count"] else "按行业或企业名称查阅候选名录。"
        )
        overview_link = '<a href="#sec-warroom">按地区查看候选</a>'
    if scope["shortlist_count"]:
        overview_link += '<a href="#sec-follow-up">查看优先联系名单</a>'
    else:
        overview_link += '<a href="#sec-core">查看候选名录</a>'

    vendor = Path(vendor_path) if vendor_path else ECHARTS_BUNDLE
    hud_geo_file = Path(hud_geo_path) if hud_geo_path else HUD_GEO_PATH
    hud_geo_json = ""
    if hud_geo_file.is_file():
        try:
            hud_raw = json.loads(hud_geo_file.read_text(encoding="utf-8"))
            if isinstance(hud_raw, dict) and isinstance(hud_raw.get("world"), list):
                hud_geo_json = json.dumps(
                    {"world": hud_raw.get("world") or [], "china_outline": hud_raw.get("china_outline") or []},
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).replace("</", "<\\/")
        except (OSError, ValueError):
            hud_geo_json = ""
    has_hud_world = bool(hud_geo_json)

    war_room_json = json.dumps(
        {
            "default_view": default_view,
            "default_target_id": default_target["candidate_id"] if default_target else "",
            "has_hud_world": has_hud_world,
            "map_spec": map_spec,
            "targets": targets_payload,
            "all_records": all_records_data,
        },
        ensure_ascii=False,
        separators=(",", ":"),
    ).replace("</", "<\\/")

    echarts_inline = ""
    if vendor.is_file():
        hud_tag = f"<script>var HANDAAS_HUD_GEO={hud_geo_json};</script>\n" if hud_geo_json else ""
        bootstrap_js = _BOOTSTRAP_JS.replace("/*HUD_MAP_ENGINE*/", HUD_MAP_JS)
        echarts_inline = (
            f"<script>var WAR_ROOM_DATA={war_room_json};</script>\n"
            f"{hud_tag}"
            f"<script>{vendor.read_text(encoding='utf-8')}</script>\n"
            f"<script>{bootstrap_js}</script>"
        )

    theme_picker_html = (
        '<div class="theme-picker">'
        '  <button type="button" class="ctrl-btn theme-cycle-btn" data-theme-cycle title="一键切换配色风格">'
        '    <span class="theme-dot" data-theme-dot></span>'
        '    <span data-theme-label>浅色</span>'
        '  </button>'
        '  <button type="button" class="ctrl-btn theme-drop-btn" data-theme-menu-toggle aria-haspopup="menu" aria-expanded="false" title="展开全部配色风格">▾</button>'
        '</div>'
    )

    dim_controls_html = (
        '<div class="ctrl-group">'
        '  <button type="button" class="ctrl-btn" data-dim-btn="hud">透视地图</button>'
        '  <button type="button" class="ctrl-btn is-active" data-dim-btn="2d">平面地图</button>'
        '  <button type="button" class="ctrl-btn is-hidden" id="map-reset-cam">重置视角</button>'
        '</div>'
    )

    doc = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>{_esc(report.get('title') or '目标客户筛选与拓展清单')}</title>
<style>{_CSS}</style>
</head>
<body data-view-layout="report" data-theme="porcelain-light" data-prospect-scene="{scene}" data-hud-filter="open" data-hud-left="open" data-hud-right="open" data-hud-clean="0">
<div class="hud-corner tl"></div><div class="hud-corner tr"></div><div class="hud-corner bl"></div><div class="hud-corner br"></div>
<div class="war-shell">
  <div id="top"></div>
  <nav class="report-sticky-nav report-only" aria-label="报告快速导航">
    <a class="sticky-brand" href="#top" title="回到顶部">
      <span>{scene_label}</span>
    </a>
    <div class="sticky-links">
      <a class="cmd-nav" href="#sec-filter-bar">筛选工作台</a>
      <a class="cmd-nav" href="#sec-warroom">区域分布地图</a>
      <a class="cmd-nav" href="#sec-follow-up">优先跟进</a>
      <a class="cmd-nav" href="#sec-core">候选名录</a>
      <a class="cmd-nav" href="#sec-insights">拓客策略</a>
      <a class="cmd-nav" href="#sec-caliber">口径说明</a>
    </div>
    <div class="sticky-tools">
      {theme_picker_html}
      <button type="button" class="ctrl-btn sticky-top-btn" data-scroll-top title="返回页面顶部">↑ 顶部</button>
      <button type="button" class="ctrl-btn" onclick="window.print()">打印报告</button>
      <button type="button" class="ctrl-btn layout-toggle-btn" data-layout-toggle title="切换全屏地图 / 标准报告视图 (Esc)">全屏地图</button>
    </div>
  </nav>
  <div class="hud-top-dock">
    <header class="cmd-header">
      <div class="cmd-title-wrap">
        <div class="cmd-badges">
          <span class="kicker-pill">{'企业拓展' if is_channels else '区域拓展'}</span>
          {demo_badge}
        </div>
        <h1>{_esc(cover_title)}</h1>
        {f'<p class="cmd-abstract">{_esc(business)}</p>' if business else ''}
      </div>
      <div class="cmd-actions hud-only">
        <button type="button" class="ctrl-btn is-active hud-only" data-hud-toggle="filter">筛选台</button>
        <button type="button" class="ctrl-btn is-active hud-only" data-hud-toggle="left">漏斗图</button>
        <button type="button" class="ctrl-btn is-active hud-only" data-hud-toggle="right">客户队列</button>
        <button type="button" class="ctrl-btn hud-only" id="hud-clean-toggle">收起工具栏</button>
        <a class="cmd-nav report-only" href="#sec-filter-bar">筛选工作台</a>
        <a class="cmd-nav report-only" href="#sec-warroom">区域分布地图</a>
        <a class="cmd-nav" href="#sec-follow-up">优先跟进</a>
      <a class="cmd-nav" href="#sec-core">候选名录</a>
        <a class="cmd-nav" href="#sec-insights">拓客策略</a>
        <a class="cmd-nav" href="#sec-caliber">口径说明</a>
        {theme_picker_html}
        <button type="button" class="ctrl-btn" onclick="window.print()">打印报告</button>
        <button type="button" class="ctrl-btn layout-toggle-btn" data-layout-toggle title="切换全屏地图 / 标准报告视图 (Esc)">全屏地图</button>
      </div>
      <div class="cmd-meta">
        <span>查询地区　{_esc(region_label)}</span>
        <span>报告日期　{_esc(gen_at_disp)}</span>
      </div>
    </header>
    <section class="prospect-overview report-only" aria-label="本次筛选概要">
      <dl>{cover_stats}</dl>
      <div class="prospect-guide">
        <p>{overview_text}</p>
        <nav aria-label="快速查看">{overview_link}</nav>
      </div>
    </section>

    <style>
    .pm-insights-panel{{margin:10px 0 12px;border-top:2.5px solid var(--accent,#f59e0b);}}
    .pm-ins-list{{display:flex;flex-direction:column;gap:8px;}}
    .pm-ins-item{{display:grid;grid-template-columns:28px 1fr;gap:10px;align-items:start;padding:9px 12px;border-radius:8px;background:rgba(148,163,184,.07);border:1px solid var(--border-glass,rgba(148,163,184,.2));border-left:3px solid var(--accent,#f59e0b);}}
    .pm-ins-item.tone-positive{{border-left-color:#10b981;}}
    .pm-ins-item.tone-warn{{border-left-color:#f59e0b;}}
    .pm-ins-item.tone-risk{{border-left-color:#ef4444;}}
    .pm-ins-num{{display:inline-flex;align-items:center;justify-content:center;width:24px;height:20px;margin-top:2px;border-radius:4px;background:var(--accent,#f59e0b);color:#0f172a;font-size:11px;font-weight:800;}}
    .pm-ins-body{{display:flex;flex-direction:column;gap:4px;}}
    .pm-ins-top{{display:flex;align-items:center;gap:7px;flex-wrap:wrap;}}
    .pm-ins-topic{{font-size:12.5px;font-weight:800;color:var(--text,#f8fafc);}}
    .pm-ins-tag{{font-size:10px;font-weight:700;padding:1px 6px;border-radius:4px;background:rgba(148,163,184,.18);color:var(--text,#e2e8f0);}}
    .pm-ins-sent{{margin:0;font-size:12.5px;line-height:1.68;color:var(--text,#e2e8f0);}}
    .pm-ins-sent .hl-logic{{color:var(--accent,#fbbf24);font-weight:800;}}
    .pm-ins-sent .hl-num{{color:#60a5fa;background:rgba(59,130,246,.18);padding:0 4px;border-radius:3px;font-weight:700;}}
    .pm-ins-sent .hl-ent{{color:#c7d2fe;font-weight:700;}}
    .pm-ins-sent .hl-pos{{color:#34d399;background:rgba(16,185,129,.2);padding:0 4px;border-radius:3px;font-weight:700;}}
    .pm-ins-sent .hl-risk{{color:#fca5a5;background:rgba(239,68,68,.22);padding:0 4px;border-radius:3px;font-weight:700;}}
    .pm-ins-sent .hl-opp{{color:#38bdf8;background:rgba(14,165,233,.2);padding:0 4px;border-radius:3px;font-weight:700;}}
    body[data-theme="porcelain-light"] .pm-ins-sent .hl-logic{{color:#0f3a6e;}}
    body[data-theme="porcelain-light"] .pm-ins-sent .hl-num{{color:#1d4ed8;background:#eff6ff;}}
    body[data-theme="porcelain-light"] .pm-ins-sent .hl-ent{{color:#312e81;}}
    body[data-theme="porcelain-light"] .pm-ins-sent .hl-pos{{color:#065f46;background:#d1fae5;}}
    body[data-theme="porcelain-light"] .pm-ins-sent .hl-risk{{color:#b91c1c;background:#fee2e2;}}
    body[data-theme="porcelain-light"] .pm-ins-sent .hl-opp{{color:#075985;background:#e0f2fe;}}
    </style>

    <section class="kpi-strip">{kpi_html}</section>

    {filter_bar_html}
  </div>

  <section id="sec-warroom" class="command-deck">
    <aside class="deck-rail rail-left">
      <div class="tac-panel">
        <div class="panel-head">
          <h3 class="panel-title">拓客漏斗与客群结构</h3>
          <span class="panel-sub">按跟进顺序分组</span>
        </div>
        <div style="display:flex;flex-direction:column;gap:10px;">
          {left_rail_html}
        </div>
      </div>
    </aside>

    <div class="deck-center">
      <div class="tac-panel map-stage">
        <div class="panel-head">
          <div class="map-head-title">
            <h3 class="panel-title">客户覆盖区域分布地图</h3>
            <div class="panel-sub">{_esc(region_label)} · 点击地图标记查看企业</div>
          </div>
          <div style="display:flex;flex-wrap:wrap;gap:6px;align-items:center;">
            {dim_controls_html}
            <div class="ctrl-group">
              <button type="button" class="ctrl-btn{focus_active}" data-view-btn="focus">地区聚焦</button>
              <button type="button" class="ctrl-btn{nat_active}" data-view-btn="national">全国分布</button>
            </div>
            <div class="ctrl-group">
              <button type="button" class="ctrl-btn is-active" data-tier-btn="all">全部</button>
              <button type="button" class="ctrl-btn" data-tier-btn="A">A级优先</button>
              <button type="button" class="ctrl-btn" data-tier-btn="B">B级核实</button>
              <button type="button" class="ctrl-btn" data-tier-btn="isolated">另列企业</button>
            </div>
          </div>
        </div>
        {map_viewport_html}
        <div class="map-footer">
          <div class="legend-bar">
            <span><i class="lg-dot lg-primary"></i>A 级候选企业</span>
            <span><i class="lg-dot lg-normal"></i>B 级潜力覆盖区</span>
            <span><i class="lg-dot lg-iso"></i>同业/渠道隔离</span>
            <span><i class="lg-dot lg-arc"></i>区域联动走廊</span>
          </div>
          <div class="city-chips">{city_chips_html}</div>
        </div>
      </div>

      <div class="tac-panel center-icp-panel">
        <div class="center-subgrid">
          {ind_box_html}
          {dir_box_html}
        </div>
      </div>
    </div>

    <aside class="deck-rail rail-right">
      <div class="tac-panel">
        <div class="panel-head">
          <h3 id="queue-title" class="panel-title">筛查对象速览（{f'前 {len(targets_payload)} / 共 {len(core_prospects) + len(isolated)} 家' if len(core_prospects) + len(isolated) > len(targets_payload) else f'{len(targets_payload)} 家'}）</h3>
          <span class="panel-sub">点击切换客户档案与话术</span>
        </div>
        <div class="queue-list">{"".join(queue_items_html) or '<p class="panel-sub">暂无候选目标</p>'}</div>
      </div>

      <div class="tac-panel">
        <div class="panel-head">
          <h3 class="panel-title">目标企业详情</h3>
          <span class="panel-sub">匹配依据 · 切入点 · 首通话术</span>
        </div>
        {_render_static_dossier(default_target)}
      </div>
    </aside>
  </section>

  <div class="ops-stack">
    {tam_sourcing_html}
    {risk_section_html}
    <section id="sec-follow-up" class="tac-panel">
      <div class="panel-head">
        <div>
          <h3 class="panel-title">优先联系名单</h3>
          <div class="panel-sub">{_esc(scope["selection_basis"])}</div>
        </div>
      </div>
      <p class="summary-lead">{_esc(priority_text)}{_esc(review_text)}</p>
      {priority_table_html}
    </section>
    <section id="sec-core" class="tac-panel">
      <div class="panel-head">
        <div>
          <h3 id="core-table-title" class="panel-title">筛后直客候选名录（共 {len(core_prospects)} 家）</h3>
          <div id="ops-filter-status" class="panel-sub">当前地区：全部城市 | 分档：全部 | 清单命中：{len(core_prospects)} 家（当前展示 {min(50, len(core_prospects))} 条，可按上方条件实时筛选并导出 CSV，管理汇报版见配套 Word 专报）</div>
        </div>
        <div class="ops-toolbar" style="margin:0;">
          <input id="ops-search" class="search-input" type="search" placeholder="搜索企业名称 / 城市 / 行业 / 推荐理由..." />
        </div>
      </div>
      {core_table_html or '<p class="panel-sub">本批未检出符合条件的目标客户。</p>'}
      <div id="ops-pager" class="ops-pager{' is-hidden' if len(core_prospects) <= 50 else ''}">
        <button type="button" class="ctrl-btn" id="ops-prev" disabled>上一页</button>
        <span id="ops-page-info" class="panel-sub">第 1 / {max(1, (len(core_prospects) + 49) // 50)} 页（共 {len(core_prospects)} 家）</span>
        <button type="button" class="ctrl-btn" id="ops-next">下一页</button>
      </div>
    </section>

    {pm_insights_html}
    <div id="sec-insights" class="two-col-grid">
      <section class="tac-panel">
        <div class="panel-head">
          <h3 class="panel-title">地区分布与跟进建议</h3>
          <span class="panel-sub">按已采集的企业记录统计</span>
        </div>
        <p class="summary-lead">{_eh(summary_text)}</p>
        {f'<ul class="summary-list">{pts_html}</ul>' if pts_html else ''}
        {"".join(insight_cards)}
      </section>

      <section class="tac-panel">
        <div class="panel-head">
          <h3 class="panel-title">同业及渠道企业（{len(isolated)} 家）</h3>
          <span class="panel-sub">此表单列同业企业和经销商</span>
        </div>
        {iso_table_html}
      </section>
    </div>

    <section id="sec-caliber" class="tac-panel" style="padding:0;overflow:hidden;">
      <div class="v2-appendix-box" id="v2-appendix" aria-label="附录备注">
        <div style="padding:12px 16px;display:flex;align-items:center;justify-content:space-between;gap:10px;font-size:12.5px;font-weight:700;">
          <span>附录备注 · 口径与边界及专业术语注释（数据范围 · 规则说明 · 合规边界）</span>
        </div>
        <div style="padding:12px 16px 16px;border-top:1px solid var(--border-glass);">
          <div class="two-col-grid">
            <div>{_html_table(["口径维度", "说明"], caliber_rows)}</div>
            <div>{mf_table or '<p class="panel-sub">单通道精准筛选模式</p>'}</div>
          </div>
          <div style="margin-top:12px;">
            {_html_table(
                ["专业术语 / 指标", "口径定义与业务解读"],
                [
                    ["目标市场池规模（TAM/SAM）", "依据目标地域、国标行业及业务词在公开企业库命中的在营主体总量，用于衡量区域赛道天花板与扩采空间。"],
                    ["综合判断依据", "将核心行业主营、历史招采甲方、扩产招聘、资质专利、官网展商及工厂/渠道定向信号交叉叠加；命中 ≥2 维优先级更高。"],
                    ["联系顺序", "报告将 A 级用于优先跟进，先安排 P0，再安排 P1。B 级用于常规培育，联系前核实主营与应用场景。"],
                    ["同业与渠道企业识别", "根据主营业务和企业角色，将同行设备商及非目标贸易商单列。"],
                    ["近期与历史风险核查", "分别核查当前存续、近 12 个月新增、已结案或已移出的记录。"],
                ],
            )}
          </div>
        </div>
      </div>
    </section>
  </div>
</div>
<div id="hud-theme-popover" class="theme-popover is-hidden" role="menu" aria-label="切换配色风格">
  <button type="button" class="theme-opt" data-theme-select="hud-obsidian" role="menuitem"><span class="tp-swatch"><i style="background:#0e1217"></i><i style="background:#ff9224"></i><i style="background:#ff2a3a"></i></span><span class="tp-name">深色橙</span></button>
  <button type="button" class="theme-opt" data-theme-select="cyber-cyan" role="menuitem"><span class="tp-swatch"><i style="background:#08101c"></i><i style="background:#38bdf8"></i><i style="background:#f43f5e"></i></span><span class="tp-name">深色蓝</span></button>
  <button type="button" class="theme-opt" data-theme-select="emerald-radar" role="menuitem"><span class="tp-swatch"><i style="background:#081310"></i><i style="background:#10b981"></i><i style="background:#fb7185"></i></span><span class="tp-name">深色绿</span></button>
  <button type="button" class="theme-opt" data-theme-select="royal-gold" role="menuitem"><span class="tp-swatch"><i style="background:#12101a"></i><i style="background:#f59e0b"></i><i style="background:#a78bfa"></i></span><span class="tp-name">深色紫</span></button>
  <button type="button" class="theme-opt is-active" data-theme-select="porcelain-light" role="menuitem"><span class="tp-swatch"><i style="background:#f3f6fa"></i><i style="background:#0b5ca8"></i><i style="background:#ea580c"></i></span><span class="tp-name">浅色</span></button>
</div>
{echarts_inline}
</body>
</html>
"""
    from report_layout_flow import ensure_html_print_parity

    return ensure_html_print_parity(embed_static_charts(doc, vendor, china_geo_path=china_geo_path))


def render_markdown(report: dict[str, Any]) -> str:
    """Render report JSON into clean GitHub-Flavored Markdown (requires no Node.js)."""
    report = refresh_follow_up_summary(report)
    core = report.get("core_analysis") or {}
    gmap = _group_label_map(core)
    caliber = report.get("caliber") or {}
    ds = report.get("data_source") or {}
    qr = ds.get("quality_report") or {}
    lines: list[str] = [
        f"# {report.get('title') or '潜在客户挖掘分析报告'}",
        "",
        f"> {report.get('abstract') or ''}",
        "",
    ]
    if core.get("synthetic_demo"):
        lines.extend(["> **说明**：本报告基于演示样本生成，仅用于流程展示。", ""])

    pm_ins_md = _render_pm_data_insights_md(_build_pm_data_insights(report, core, gmap))
    if pm_ins_md:
        lines.extend([pm_ins_md.rstrip(), ""])

    lines.append("## 核心指标")
    lines.append("")
    lines.append("| 指标 | 数值 | 说明 |")
    lines.append("| --- | --- | --- |")
    for m in report.get("metrics") or []:
        lines.append(f"| {m.get('label', '-')} | **{m.get('value', '-')}** | {m.get('hint', '-')} |")
    lines.append("")

    if report.get("summary") or report.get("executive_summary"):
        lines.extend(["## 一、核心洞察与拓客总结", "", str(report.get("summary") or ""), ""])
        for pt in report.get("executive_summary") or []:
            lines.append(f"- {pt}")
        lines.append("")

    tam_funnel = core.get("tam_funnel") or []
    sourcing_stats = core.get("sourcing_channel_stats") or []
    if tam_funnel or sourcing_stats:
        lines.extend(["## 一(补)、区域行业大盘摸底（TAM/SAM）与多通道召回", ""])
        if tam_funnel:
            lines.append("| 漏斗层级 | 口径说明 | 全库匹配企业数 |")
            lines.append("| --- | --- | --- |")
            for st in tam_funnel:
                if isinstance(st.get("total"), int):
                    lines.append(f"| {st.get('tier_tag', '-')} | {st.get('label', '-')} | **{int(st['total']):,}** |")
            lines.append("")
        if sourcing_stats:
            lines.append("| 定向获客通道 | 全库命中规模 | 本批采样 | 检索说明 |")
            lines.append("| --- | --- | --- | --- |")
            for sst in sourcing_stats:
                pt = f"{int(sst['pool_total']):,}" if isinstance(sst.get("pool_total"), int) else "-"
                lines.append(f"| {sst.get('label', '-')} | **{pt}** | {int(sst.get('fetched') or 0)} 家 | {sst.get('purpose', '-')} |")
            lines.append("")

    risk_summary = core.get("risk_stratification_summary") or {}
    if int(risk_summary.get("checked_count") or 0) > 0:
        lines.extend([
            f"## 一(风控)、风险时效分层核验（当前存续/近12个月 vs 历史已结，切分点 {risk_summary.get('cutoff_date') or '近12个月'}）",
            "",
            f"- **已核验企业**：{int(risk_summary['checked_count'])} 家",
            f"- **当前高危红线（已拦截防坏账）**：{int(risk_summary.get('redline_excluded_count') or 0)} 家（当前失信/限高/仍在列经营异常/近12月新增被执行）",
            f"- **当前/近12月一般关注（保留跟进）**：{int(risk_summary.get('current_watch_count') or 0)} 家",
            f"- **仅存历史已结记录（保护性保留未误杀）**：{int(risk_summary.get('historical_only_preserved_count') or 0)} 家",
            f"- **当前及历史低风险清洁**：{int(risk_summary.get('clean_count') or 0)} 家",
            "",
        ])
        audit_rows_md = risk_summary.get("audit_rows") or []
        if audit_rows_md:
            lines.append("| 编号 | 企业名称 | 风险时效分层 | 当前/近12月风险 | 12月前历史/已移出风险 | 处置结果 |")
            lines.append("| --- | --- | --- | --- | --- | --- |")
            for row in audit_rows_md[:20]:
                lines.append(
                    f"| {row.get('candidate_id', '-')} | {row.get('name', '-')} | {row.get('risk_tier_cn', '-')} "
                    f"| {row.get('current_summary', '-')} | {row.get('historical_summary', '-')} | {row.get('disposition', '-')} |"
                )
            lines.append("")

    core_prospects = core.get("core_prospects") or []
    if core_prospects:
        lines.extend([f"## 二、筛后直客候选名录（共 {len(core_prospects)} 家，展示前 50 家）", ""])
        lines.append("| 编号 | 分档 | 商业角色 | 企业名称 | 所在区域 | 所属行业 | 注册资本 | 业务画像 | 推荐理由 |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- |")
        for c in core_prospects[:50]:
            lines.append(
                f"| {c.get('candidate_id','-')} | {c.get('tier_cn','-')} | {c.get('commercial_role_cn','-')} "
                f"| {c.get('name','-')} | {c.get('province','-')}/{c.get('city','-')} | {c.get('industry','-')} "
                f"| {c.get('reg_capital_display','-')} | {humanize_signal_text(c.get('ai_business_summary','-'), custom_map=gmap)} | {humanize_signal_text(c.get('match_reason','-'), custom_map=gmap)} |"
            )
        lines.append("")

    isolated = core.get("isolated_peers_channels") or []
    if isolated:
        lines.extend([f"## 三、同业竞品与渠道隔离名单（{len(isolated)} 家）", ""])
        for c in isolated[:30]:
            lines.append(f"- **{c.get('name')}**（{c.get('commercial_role_cn')}，{c.get('province')}/{c.get('city')}）：{humanize_signal_text(c.get('match_reason'), custom_map=gmap)}")
        lines.append("")

    insights = report.get("insights") or []
    if insights:
        lines.extend(["## 四、分阶段拓客策略建议", ""])
        for it in insights:
            lines.append(f"- **{it.get('feature')}**：{it.get('evidence')}。{it.get('interpretation')}")
        lines.append("")

    strategy = core.get("active_strategy") or {}
    tag_stats = core.get("tag_filter_stats") or []
    tag_line = (
        [
            "- **集合打标核验**：共完成 "
            + str(len(tag_stats))
            + " 组高筛集合标签/体量分档（"
            + "；".join(
                f"{humanize_signal_text(t.get('label'), custom_map=gmap)} {t.get('tagged_count', 0)} 家〔{TAG_EXEC_MODE_LABELS.get(str(t.get('mode') or ''), '集合查询')}〕"
                for t in tag_stats[:10]
            )
            + (" 等" if len(tag_stats) > 10 else "")
            + "）"
        ]
        if tag_stats
        else []
    )
    lines.extend([
        "## 五、数据口径与方法说明",
        "",
        f"- **目标业务**：{caliber.get('match_target', '-')}",
        f"- **定位口径**：{humanize_signal_text(strategy.get('human_summary', '-'), custom_map=gmap)}",
        f"- **数据范围**：{caliber.get('data_scope', '-')}",
        *tag_line,
        f"- **数据边界**：{caliber.get('limit', '-')}",
        f"- **质量覆盖**：{qr.get('populated_sections', 0)}/{qr.get('total_sections', 0)} 章节（{qr.get('coverage_pct', 0)}%）",
        "",
        "```json",
        json.dumps(strategy.get("advanced_filter") or {}, ensure_ascii=False, indent=2),
        "```",
        "",
    ])
    return scrub_public_copy("\n".join(lines))


def _find_chromium() -> str | None:
    for env_key in ("PROSPECT_CHROMIUM_PATH", "CHROME_PATH", "CHROMIUM_PATH", "GOOGLE_CHROME_PATH"):
        val = os.environ.get(env_key)
        if val and Path(val).is_file():
            return val
    for cmd in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable", "microsoft-edge"):
        found = shutil.which(cmd)
        if found:
            return found
    for candidate in (
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        "/usr/bin/chromium",
        "/usr/bin/google-chrome",
    ):
        if Path(candidate).is_file():
            return candidate
    return None


def html_to_pdf(document: str, target: Path) -> Path:
    """Export rendered war-room HTML into a publication-grade A4 PDF (requires Playwright or Chromium)."""
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=".writing-", suffix=".pdf")
    os.close(fd)
    tmp = Path(tmp_name)
    footer_tpl = (
        '<div style="width:100%;font-size:8px;color:#64748b;padding:0 10mm;'
        'font-family:-apple-system,BlinkMacSystemFont,PingFang SC,Microsoft YaHei,sans-serif;">'
        '<span style="float:left">B2B 目标客户筛选与拓展分析报告</span>'
        '<span style="float:right">第 <span class="pageNumber"></span> / <span class="totalPages"></span> 页</span></div>'
    )
    try:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            sync_playwright = None
        if sync_playwright is not None:
            with sync_playwright() as pw:
                launch_kwargs: dict[str, Any] = {"args": ["--no-sandbox"]}
                sys_browser = _find_chromium()
                if sys_browser:
                    launch_kwargs["executable_path"] = sys_browser
                browser = pw.chromium.launch(**launch_kwargs)
                try:
                    page = browser.new_page(viewport={"width": 820, "height": 1160})
                    page.set_content(document, wait_until="load", timeout=90_000)
                    page.wait_for_timeout(350)
                    page.evaluate(
                        """() => {
                            const lt = document.querySelector('[data-layout-toggle]');
                            if (document.body.getAttribute('data-view-layout') === 'hud-screen' && lt) {
                                lt.click();
                            }
                            const themeBtn = document.querySelector('[data-theme-select="porcelain-light"]');
                            if (themeBtn) {
                                themeBtn.click();
                            } else {
                                document.body.setAttribute('data-theme', 'porcelain-light');
                            }
                            const dim2d = document.querySelector('[data-dim-btn="2d"]');
                            if (dim2d) dim2d.click();
                            window.dispatchEvent(new Event('resize'));
                        }"""
                    )
                    page.wait_for_timeout(500)
                    page.emulate_media(media="print")
                    page.wait_for_timeout(300)
                    page.pdf(
                        path=str(tmp),
                        format="A4",
                        print_background=True,
                        display_header_footer=True,
                        header_template="<span></span>",
                        footer_template=footer_tpl,
                        margin={"top": "11mm", "bottom": "14mm", "left": "9mm", "right": "9mm"},
                    )
                finally:
                    browser.close()
            if tmp.exists() and tmp.stat().st_size > 0:
                os.replace(tmp, target)
                return target
        browser_bin = _find_chromium()
        if browser_bin:
            workdir = Path(tempfile.mkdtemp(prefix=".printing-", dir=target.parent))
            try:
                html_file = workdir / "report.html"
                html_file.write_text(document, encoding="utf-8")
                cmd = [
                    browser_bin, "--headless=new", "--disable-gpu", "--no-sandbox",
                    "--run-all-compositor-stages-before-draw", "--virtual-time-budget=5000",
                    "--no-pdf-header-footer", f"--print-to-pdf={tmp}", html_file.resolve().as_uri(),
                ]
                done = subprocess.run(cmd, capture_output=True, timeout=120)
                if done.returncode == 0 and tmp.exists() and tmp.stat().st_size > 0:
                    os.replace(tmp, target)
                    return target
            finally:
                shutil.rmtree(workdir, ignore_errors=True)
        raise SkillError("生成 PDF 需要本机可用的 Playwright Chromium 或 Chrome/Chromium；当前未找到可用浏览器。")
    finally:
        tmp.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="将潜在客户挖掘 report.json 独立重渲染为离线交互看板 HTML 与机构级 Word (.docx) 专报")
    parser.add_argument("input_json", type=Path, help="已生成的 report.json 路径")
    parser.add_argument("--html", type=Path, default=None, help="HTML 输出路径（默认同目录 report.html）")
    parser.add_argument("--docx", type=Path, default=None, help="Word (.docx) 专报输出路径（默认同目录自动中文命名）")
    parser.add_argument("--report-output", type=Path, help="将更新后的报告 JSON 写到独立路径")
    parser.add_argument("--no-docx", action="store_true", help="跳过 Word (.docx) 专报生成")
    parser.add_argument("--md", type=Path, default=None, help="可选：显式导出 Markdown 输出路径（默认不再生成）")
    parser.add_argument("--pdf", type=Path, default=None, help="可选：显式导出 A4 PDF 输出路径（默认不再生成）")
    parser.add_argument("--markdown-only", action="store_true", help="兼容模式：仅生成 Markdown（不需要 Node.js 或 ECharts）")
    args = parser.parse_args()

    if not args.input_json.is_file():
        raise SystemExit(f"找不到报告 JSON：{args.input_json}")
    report = json.loads(args.input_json.read_text(encoding="utf-8-sig"))

    if args.report_output and args.report_output.resolve() == args.input_json.resolve():
        parser.error("--report-output 须指定与输入报告不同的路径")

    outputs: dict[str, str] = {}
    if args.markdown_only or args.md:
        md_path = args.md or args.input_json.with_suffix(".md")
        md_path.parent.mkdir(parents=True, exist_ok=True)
        md_path.write_text(render_markdown(report), encoding="utf-8")
        outputs["md"] = str(md_path.resolve())

    if not args.markdown_only:
        html_path = args.html or args.input_json.with_suffix(".html")
        html_path.parent.mkdir(parents=True, exist_ok=True)
        html_doc = render_html(report)
        html_path.write_text(html_doc, encoding="utf-8")
        outputs["html"] = str(html_path.resolve())
        if not args.no_docx:
            from deliver_prospect_docx import build_prospect_docx, default_docx_filename

            docx_target = args.docx or (html_path.parent / default_docx_filename(report))
            saved_docx = build_prospect_docx(report, docx_target)
            outputs["docx"] = str(saved_docx.resolve())
        if args.pdf:
            pdf_path = html_to_pdf(html_doc, args.pdf)
            outputs["pdf"] = str(pdf_path.resolve())

    if args.report_output:
        args.report_output.parent.mkdir(parents=True, exist_ok=True)
        args.report_output.write_text(json.dumps(refresh_follow_up_summary(report), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        outputs["report"] = str(args.report_output.resolve())

    print(json.dumps({"ok": True, "outputs": outputs}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (SkillError, RuntimeError) as exc:
        raise SystemExit(f"渲染失败：{exc}")
