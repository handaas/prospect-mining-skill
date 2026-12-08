#!/usr/bin/env python3
"""Build the offline HUD battle-map backdrop asset (assets/asia-hud-geo.json).

Inputs (one-off, not shipped):
* --world   Natural Earth 1:50m admin-0 countries GeoJSON (public domain)
* --outline China national outline GeoJSON (single MultiPolygon, adcode 100000)

Output keeps only neighbouring countries intersecting the East-Asia viewport (China / Taiwan /
Hong Kong / Macau are excluded because provinces come from assets/china-geo.json), simplified to
2-decimal coordinates so the HTML stays light and fully offline.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from common import HUD_GEO_PATH  # noqa: E402

BBOX = {"min_lon": 55.0, "max_lon": 160.0, "min_lat": -12.0, "max_lat": 60.0}
EXCLUDE_ISO3 = {"CHN", "TWN", "HKG", "MAC"}


def _ring_bbox(ring: list[list[float]]) -> tuple[float, float, float, float]:
    xs = [p[0] for p in ring]
    ys = [p[1] for p in ring]
    return min(xs), max(xs), min(ys), max(ys)


def _intersects(ring: list[list[float]]) -> bool:
    a, b, c, d = _ring_bbox(ring)
    return not (b < BBOX["min_lon"] or a > BBOX["max_lon"] or d < BBOX["min_lat"] or c > BBOX["max_lat"])


def _simplify(ring: list[list[float]], min_dist: float) -> list[list[float]] | None:
    if not ring or len(ring) < 4:
        return None
    out: list[list[float]] = []
    lx = ly = None
    for idx, pt in enumerate(ring):
        x, y = round(float(pt[0]), 2), round(float(pt[1]), 2)
        if idx in (0, len(ring) - 1) or lx is None or (x - lx) ** 2 + (y - ly) ** 2 >= min_dist * min_dist:
            out.append([x, y])
            lx, ly = x, y
    if len(out) < 4:
        a, b, c, d = _ring_bbox(ring)
        if b - a < min_dist and d - c < min_dist:
            return None
        out = [[round(float(p[0]), 2), round(float(p[1]), 2)] for p in ring]
    return out if len(out) >= 4 else None


def _polygons(geometry: dict, min_dist: float, clip: bool) -> list[list[list[list[float]]]]:
    gtype = (geometry or {}).get("type")
    polys = [geometry["coordinates"]] if gtype == "Polygon" else (geometry["coordinates"] if gtype == "MultiPolygon" else [])
    result = []
    for poly in polys:
        if not poly or (clip and not _intersects(poly[0])):
            continue
        rings = [r for r in (_simplify(ring, min_dist) for ring in poly) if r]
        if rings:
            result.append(rings)
    return result


def build(world_path: Path, outline_path: Path, out_path: Path) -> dict:
    world = json.loads(world_path.read_text(encoding="utf-8"))
    neighbours = []
    for feat in world.get("features") or []:
        if str((feat.get("properties") or {}).get("ADM0_A3") or "") in EXCLUDE_ISO3:
            continue
        neighbours.extend(_polygons(feat.get("geometry") or {}, 0.06, True))

    outline_raw = json.loads(outline_path.read_text(encoding="utf-8"))
    outline = []
    for feat in outline_raw.get("features") or []:
        if str((feat.get("properties") or {}).get("adcode") or "") == "100000_JD":
            continue
        outline.extend(_polygons(feat.get("geometry") or {}, 0.03, False))

    payload = {
        "meta": {
            "purpose": "HUD battle map backdrop (neighbouring countries + China national outline)",
            "sources": ["Natural Earth 1:50m admin-0 countries (public domain)", "China national outline (adcode 100000)"],
            "bbox": BBOX,
        },
        "world": neighbours,
        "china_outline": outline,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return {"world_polygons": len(neighbours), "outline_polygons": len(outline), "bytes": out_path.stat().st_size}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="生成离线 HUD 区域分布地图周边国家与国界轮廓底图资产")
    parser.add_argument("--world", type=Path, required=True, help="Natural Earth 50m 国家边界 GeoJSON")
    parser.add_argument("--outline", type=Path, required=True, help="中国国界轮廓 GeoJSON")
    parser.add_argument("--output", type=Path, default=HUD_GEO_PATH, help="输出路径（默认 assets/asia-hud-geo.json）")
    args = parser.parse_args()
    print(json.dumps(build(args.world, args.outline, args.output), ensure_ascii=False))
