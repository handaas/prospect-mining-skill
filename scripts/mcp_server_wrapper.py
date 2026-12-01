#!/usr/bin/env python3
"""Launch prospect-mining-mcp-server over STDIO without corrupting JSON-RPC.

Responsibilities:
1. Redirect builtins.print -> stderr so startup logs never pollute stdout JSON-RPC.
2. When credentials are configured via HANDAAS_UNIFIED_ENV or the server's .env,
   load one indivisible INTEGRATOR_ID / SECRET_ID / SECRET_KEY bundle atomically
   (never mixing credential fields across files or logging secret values).
3. Allow starting cleanly for tool discovery / PROSPECT_LIVE=0 ping even before
   real gateway credentials are populated; actual paid tool calls are still
   strictly guarded inside mcp_server.py.
"""

from __future__ import annotations

import builtins
import os
import re
import runpy
import sys
from io import StringIO
from pathlib import Path

from dotenv import dotenv_values

CREDENTIAL_KEYS = ("INTEGRATOR_ID", "SECRET_ID", "SECRET_KEY")


class CredentialConfigError(RuntimeError):
    """Raised when an explicit credential override is invalid or inconsistent."""


def _is_placeholder(value: str) -> bool:
    text = value.strip().lower()
    return (
        not text
        or "your_" in text
        or "example" in text
        or bool(re.search(r"\$\{[^}]*\}|\$[a-z_]\w*", text))
        or text in {"todo", "xxx", "placeholder", "change_me", "changeme"}
    )


def _read_bundle(env_path: Path) -> dict[str, str]:
    try:
        contents = env_path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise CredentialConfigError("无法读取指定凭证文件") from exc
    parsed = dotenv_values(stream=StringIO(contents), interpolate=False)
    bundle = {key: str(parsed.get(key) or "").strip() for key in CREDENTIAL_KEYS}
    if any(_is_placeholder(bundle[key]) for key in CREDENTIAL_KEYS):
        raise CredentialConfigError("凭证字段缺失、为空或仍为占位值")
    return bundle


def _server_root(server_path: Path) -> Path:
    parent = server_path.parent
    return parent.parent if parent.name == "server" else parent


def _configure_credentials(server_path: Path) -> None:
    target_id = os.environ.get("HANDAAS_INTEGRATOR_ID", "").strip()
    if target_id and not re.fullmatch(r"[0-9a-fA-F]{24}", target_id):
        raise CredentialConfigError("HANDAAS_INTEGRATOR_ID 必须为 24 位十六进制 ID")

    explicit = os.environ.get("HANDAAS_UNIFIED_ENV", "").strip()
    if explicit:
        bundle = _read_bundle(Path(explicit).expanduser())
        if target_id and bundle["INTEGRATOR_ID"] != target_id:
            raise CredentialConfigError("HANDAAS_UNIFIED_ENV 的对接器 ID 与目标不一致")
        for key in CREDENTIAL_KEYS:
            os.environ.pop(key, None)
        os.environ.update(bundle)
        return

    # If the server's own .env has a complete bundle, load it atomically.
    server_env = _server_root(server_path) / ".env"
    if server_env.is_file() and not server_env.is_symlink():
        try:
            bundle = _read_bundle(server_env)
            if not target_id or bundle["INTEGRATOR_ID"] == target_id:
                for key in CREDENTIAL_KEYS:
                    os.environ.pop(key, None)
                os.environ.update(bundle)
                return
        except CredentialConfigError:
            pass

    # If target_id was explicitly requested, search sibling *-mcp-server/.env inside MCP root.
    if target_id:
        configured_root = os.environ.get("HANDAAS_MCP_SERVER_ROOT", "").strip()
        root = Path(configured_root).expanduser().resolve() if configured_root else _server_root(server_path).parent
        bundles: set[tuple[str, ...]] = set()
        for path in sorted(root.glob("*-mcp-server/.env")):
            if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(root):
                continue
            try:
                bundle = _read_bundle(path)
            except CredentialConfigError:
                continue
            if bundle["INTEGRATOR_ID"] == target_id:
                bundles.add(tuple(bundle[k] for k in CREDENTIAL_KEYS))
        if not bundles:
            raise CredentialConfigError("未找到与 HANDAAS_INTEGRATOR_ID 匹配的完整 MCP 凭证")
        if len(bundles) != 1:
            raise CredentialConfigError("目标对接器存在多组不同凭证，请显式指定 HANDAAS_UNIFIED_ENV")
        chosen = dict(zip(CREDENTIAL_KEYS, next(iter(bundles))))
        for key in CREDENTIAL_KEYS:
            os.environ.pop(key, None)
        os.environ.update(chosen)


def main() -> None:
    if len(sys.argv) < 2:
        sys.stderr.write("usage: mcp_server_wrapper.py <server_path.py> [args...]\n")
        raise SystemExit(2)
    server_path = Path(sys.argv[1]).expanduser().resolve()
    extra = sys.argv[2:]

    try:
        _configure_credentials(server_path)
    except CredentialConfigError as exc:
        sys.stderr.write(f"[wrapper] MCP 凭证配置无效（{exc}），已停止启动\n")
        raise SystemExit(2) from None

    real_print = builtins.print

    def quiet_print(*args, **kwargs):
        kwargs.setdefault("file", sys.stderr)
        return real_print(*args, **kwargs)

    builtins.print = quiet_print
    original_cwd = Path.cwd()
    original_argv = sys.argv
    try:
        os.chdir(_server_root(server_path))
        sys.argv = [str(server_path)] + extra
        runpy.run_path(str(server_path), run_name="__main__")
    finally:
        sys.argv = original_argv
        os.chdir(original_cwd)
        builtins.print = real_print


if __name__ == "__main__":
    main()
