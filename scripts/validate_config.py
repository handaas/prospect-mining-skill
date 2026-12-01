#!/usr/bin/env python3
"""Validate prospect-mining-skill configuration, routes, Node.js, and offline ECharts."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from common import ALLOW_FIELDS, ECHARTS_BUNDLE, HUD_GEO_PATH, QUERY_CONTRACT, ROUTES, SkillError  # noqa: E402
from mcp_client import connect, inspect_config  # noqa: E402

ECHARTS_SHA256 = "42f8329d989b6f6539dd2b15bbdf0d82025762ac112fbb60dc57b27d7bcf3946"


def check_environment(config_path: str | None = None, *, allow_placeholders: bool = False) -> dict:
    errors: list[str] = []
    warnings: list[str] = []

    if len(ROUTES) != 30:
        errors.append(f"产品路由数应为 30，当前为 {len(ROUTES)}。")
    if len(ALLOW_FIELDS) != 236:
        errors.append(f"高筛白名单字段数应为 236，当前为 {len(ALLOW_FIELDS)}。")

    settings, cfg_errors, cfg_warnings = inspect_config(config_path, allow_placeholders=allow_placeholders)
    errors.extend(cfg_errors)
    warnings.extend(cfg_warnings)

    node_bin = shutil.which("node")
    if not node_bin:
        warnings.append("未检测到 node，生成含图表的 HTML 时将报错（仅 Markdown 模式不受影响）。")

    echarts_ok = False
    if ECHARTS_BUNDLE.is_file():
        actual = hashlib.sha256(ECHARTS_BUNDLE.read_bytes()).hexdigest()
        if actual == ECHARTS_SHA256:
            echarts_ok = True
        else:
            errors.append("assets/vendor/echarts.min.js SHA-256 校验失败，请重新运行 scripts/install_charts.py。")
    else:
        warnings.append("尚未安装离线 ECharts（运行 python scripts/install_charts.py）；HTML 静态图表渲染需要该文件。")

    hud_ok = HUD_GEO_PATH.is_file()
    if not hud_ok:
        warnings.append("缺少 assets/asia-hud-geo.json（周边国家底图）；HUD 作战地图将仅绘制中国区域。")

    return {
        "ok": not errors,
        "query_contract": QUERY_CONTRACT,
        "route_count": len(ROUTES),
        "allow_fields_count": len(ALLOW_FIELDS),
        "connection": settings.safe_info() if settings else None,
        "node_available": bool(node_bin),
        "echarts_ready": echarts_ok,
        "hud_geo_ready": hud_ok,
        "errors": errors,
        "warnings": warnings,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="校验 prospect-mining-skill 配置与离线图表依赖")
    parser.add_argument("--config", default=None, help="可选配置文件路径")
    parser.add_argument("--allow-placeholders", action="store_true", help="允许占位值或未就绪的远端凭据（dry-run 预检）")
    parser.add_argument("--ping", action="store_true", help="同时连接 MCP 并校验 30 个工具契约")
    args = parser.parse_args()

    result = check_environment(args.config, allow_placeholders=args.allow_placeholders)
    if args.ping and result["ok"]:
        async def _do_ping() -> dict:
            async with connect(args.config) as client:
                tools = await client.verify_tools()
                return {"tool_count": len(tools), "verified": True}
        try:
            result["ping"] = asyncio.run(_do_ping())
        except SkillError as exc:
            result["ok"] = False
            result["errors"].append(f"MCP ping 失败（{exc.code}）：{exc}")

    print(json.dumps(result, ensure_ascii=False, indent=2))
    raise SystemExit(0 if result["ok"] else 1)


if __name__ == "__main__":
    main()
