#!/usr/bin/env python3
"""MCP client for prospect-mining-skill (STDIO + Streamable HTTP).

Transport selection:
* PROSPECT_MINING_MCP_URL + PROSPECT_MINING_MCP_TOKEN -> Streamable HTTP
  (token sent strictly in Authorization: Bearer header; never reads HANDAAS_MCP_TOKEN).
* Otherwise -> STDIO via local scripts/mcp_server_wrapper.py with --query-contract v1.

No tokens, secrets, or raw credentials are ever printed or logged.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import sys
import threading
import time
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncIterator, Mapping, Sequence
from urllib.parse import urlsplit

import httpx

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from common import QUERY_CONTRACT, ROUTES, TOOL_TO_PRODUCT, SkillError, digest  # noqa: E402

SERVER_DIR = "prospect-mining-mcp-server"
WRAPPER_PATH = HERE / "mcp_server_wrapper.py"
DEFAULT_CONFIG_PATH = HERE.parent / "assets" / "config.json"

EXPECTED_TOOLS = tuple(TOOL_TO_PRODUCT.keys())
if len(EXPECTED_TOOLS) != len(ROUTES) or not all(
    re.fullmatch(r"prospect_query_[a-z0-9_]+", name) for name in EXPECTED_TOOLS
):
    raise RuntimeError("本地路由目录缺少唯一的 prospect_query_* 查询工具映射。")

_TRANSPORTS = ("auto", "http", "stdio")
_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}
_PLACEHOLDER_MARKERS = (
    "your_",
    "example",
    "placeholder",
    "changeme",
    "change_me",
    "<",
    ">",
    "...",
    "absolute/path",
    "/path/to/",
    "${",
)


class ConfigError(SkillError):
    code = "configuration_error"


class MCPError(SkillError):
    def __init__(self, code: str, message: str, *, retryable: bool = False):
        self.retryable = bool(retryable)
        super().__init__(message, code=code or "tool_error")


@dataclass(frozen=True)
class ConnectionSettings:
    transport: str
    http_url: str | None = None
    http_token: str | None = None
    timeout_seconds: float = 60.0
    connect_timeout_seconds: float = 20.0
    server_path: Path | None = None
    server_root: Path | None = None
    server_python: str | None = None
    wrapper_path: Path | None = None
    unified_env: Path | None = None
    integrator_id: str | None = None
    config_path: Path | None = None

    def safe_info(self) -> dict[str, Any]:
        info: dict[str, Any] = {
            "mode": self.transport,
            "timeout_seconds": self.timeout_seconds,
            "connect_timeout_seconds": self.connect_timeout_seconds,
            "config_file": str(self.config_path) if self.config_path else None,
        }
        if self.transport == "http":
            info.update(url=self.http_url, token_configured=bool(self.http_token))
        else:
            info.update(
                server_path=str(self.server_path) if self.server_path else None,
                server_root=str(self.server_root) if self.server_root else None,
                server_python=self.server_python,
                wrapper_path=str(self.wrapper_path) if self.wrapper_path else None,
                unified_env=str(self.unified_env) if self.unified_env else None,
                integrator_id=self.integrator_id,
            )
        return info

    def backend_identity(self) -> str:
        if self.transport == "http":
            payload: dict[str, Any] = {
                "mode": "http",
                "url": self.http_url,
                "token": digest({"token": self.http_token or ""}),
            }
        else:
            payload = {
                "mode": "stdio",
                "server_path": str(self.server_path) if self.server_path else None,
                "server_python": self.server_python,
                "wrapper_path": str(self.wrapper_path) if self.wrapper_path else None,
                "unified_env": str(self.unified_env) if self.unified_env else None,
                "integrator_id": self.integrator_id,
            }
        return digest(payload)



def _make_sse_safe_http_client(httpx_mod: Any, **kwargs: Any) -> Any:
    """Create an httpx.AsyncClient whose SSE aiter_lines splits ONLY on CR/LF (immune to U+2028/U+2029)."""
    class _SseSafeAsyncClient(httpx_mod.AsyncClient):
        async def send(self, request: Any, *args: Any, **send_kwargs: Any) -> Any:
            resp = await super().send(request, *args, **send_kwargs)
            ctype = (resp.headers.get("content-type") or "").lower()
            if "text/event-stream" in ctype:
                orig_aiter_text = resp.aiter_text

                async def _safe_aiter_lines():
                    buf = ""
                    async for chunk in orig_aiter_text():
                        buf += chunk
                        start = 0
                        i = 0
                        n = len(buf)
                        while i < n:
                            ch = buf[i]
                            if ch == "\n":
                                yield buf[start:i]
                                i += 1
                                start = i
                            elif ch == "\r":
                                if i + 1 < n:
                                    yield buf[start:i]
                                    i += 2 if buf[i + 1] == "\n" else 1
                                    start = i
                                else:
                                    break
                            else:
                                i += 1
                        buf = buf[start:]
                    if buf:
                        yield buf.rstrip("\r")

                resp.aiter_lines = _safe_aiter_lines  # type: ignore[assignment]
            return resp

    return _SseSafeAsyncClient(**kwargs)


def _env(name: str) -> str:
    return os.environ.get(name, "").strip()


def _is_placeholder(value: str) -> bool:
    text = (value or "").strip()
    if not text:
        return True
    lowered = text.lower()
    if lowered in {"todo", "xxx", "null", "none", "-"}:
        return True
    return any(marker in lowered for marker in _PLACEHOLDER_MARKERS)


def _read_config(config: Any) -> tuple[dict[str, Any], Path | None]:
    if isinstance(config, ConnectionSettings):
        return {}, None
    if isinstance(config, Mapping):
        return dict(config), None
    if config is not None:
        path = Path(config).expanduser()
    else:
        explicit = _env("PROSPECT_MINING_CONFIG")
        path = Path(explicit).expanduser() if explicit else DEFAULT_CONFIG_PATH
    if not path.exists():
        if config is not None or _env("PROSPECT_MINING_CONFIG"):
            raise ConfigError("找不到指定的配置文件；请检查路径。")
        return {}, None
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        raise ConfigError("配置文件无法读取或不是合法 JSON。") from None
    if not isinstance(payload, dict):
        raise ConfigError("配置文件顶层必须是 JSON 对象。")
    return payload, path


def _candidate_server_paths(roots: list[Path]) -> list[Path]:
    candidates: list[Path] = []
    seen: set[Path] = set()

    def add(p: Path) -> None:
        try:
            r = p.expanduser().resolve()
        except OSError:
            r = p.expanduser()
        if r not in seen:
            seen.add(r)
            candidates.append(r)

    for root in roots:
        add(root / SERVER_DIR / "server" / "mcp_server.py")
        add(root / "server" / "mcp_server.py")
    home = Path.home()
    for root in (
        HERE.parents[2] / "handaas-mcp-server",
        HERE.parents[1].parent / "handaas-mcp-server",
        Path.cwd().parent / "handaas-mcp-server",
        Path.cwd(),
        home / "Project" / "handaas-mcp-server",
    ):
        add(root / SERVER_DIR / "server" / "mcp_server.py")
        if root.name == SERVER_DIR:
            add(root / "server" / "mcp_server.py")
    return candidates


def _resolve_server_path(root_value: str) -> Path | None:
    roots = [Path(root_value).expanduser().resolve()] if root_value else []
    for candidate in _candidate_server_paths(roots):
        if candidate.is_file():
            return candidate
    return None


def _which_or_path(value: str) -> tuple[str, bool]:
    # Never call Path.resolve() on venv/bin/python (symlink to base interpreter breaks pyvenv.cfg).
    candidate = Path(os.path.abspath(os.path.expanduser(value)))
    if candidate.is_file() and os.access(candidate, os.X_OK):
        return str(candidate), True
    found = shutil.which(value)
    if found:
        return os.path.abspath(found), True
    return value, False


def _validate_http_url(url: str) -> tuple[str | None, str | None]:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None, "PROSPECT_MINING_MCP_URL 必须是合法的 http/https 地址。"
    if parts.username or parts.password or parts.query or parts.fragment:
        return None, "PROSPECT_MINING_MCP_URL 禁止携带用户信息、查询参数或令牌。"
    if parts.scheme == "http" and parts.hostname not in _LOOPBACK_HOSTS:
        return None, "非本机 Streamable HTTP 端点必须使用 https://。"
    return url, None


def inspect_config(
    config: Any = None, *, allow_placeholders: bool = False,
) -> tuple[ConnectionSettings | None, list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    if isinstance(config, ConnectionSettings):
        return config, errors, warnings

    raw, config_path = _read_config(config)
    transport_pref = (_env("PROSPECT_MINING_TRANSPORT") or str(raw.get("transport") or "auto")).lower()
    if transport_pref not in _TRANSPORTS:
        errors.append("transport 仅支持 auto、http 或 stdio。")
        transport_pref = "auto"

    timeout = float(raw.get("timeout_seconds") or 60.0)
    connect_timeout = float(raw.get("connect_timeout_seconds") or 20.0)

    http_url = _env("PROSPECT_MINING_MCP_URL") or str(raw.get("http_url") or "").strip()
    http_token = _env("PROSPECT_MINING_MCP_TOKEN")

    use_http = transport_pref == "http" or (transport_pref == "auto" and bool(http_url))
    if use_http:
        if not http_url or _is_placeholder(http_url):
            if allow_placeholders:
                warnings.append("HTTP URL 为空或占位值（allow-placeholders 模式放行）。")
            else:
                errors.append("HTTP 模式需要配置有效的 PROSPECT_MINING_MCP_URL。")
        else:
            _, url_err = _validate_http_url(http_url)
            if url_err:
                errors.append(url_err)
        if not http_token or _is_placeholder(http_token):
            if allow_placeholders:
                warnings.append("未配置 PROSPECT_MINING_MCP_TOKEN（allow-placeholders 模式放行）。")
            else:
                errors.append("HTTP 模式需要配置本 Skill 专属的 PROSPECT_MINING_MCP_TOKEN（至少 32 位非空白 ASCII）。")
        elif (
            not http_token.isascii()
            or not http_token.isprintable()
            or any(ch.isspace() for ch in http_token)
            or len(http_token) < 32
        ):
            errors.append("PROSPECT_MINING_MCP_TOKEN 须为至少 32 个非空白可打印 ASCII 字符。")
        if errors:
            return None, errors, warnings
        return (
            ConnectionSettings(
                transport="http",
                http_url=http_url or None,
                http_token=http_token or None,
                timeout_seconds=timeout,
                connect_timeout_seconds=connect_timeout,
                config_path=config_path,
            ),
            errors,
            warnings,
        )

    # STDIO mode
    root_val = _env("HANDAAS_MCP_SERVER_ROOT") or str(raw.get("mcp_server_root") or "").strip()
    server_path = _resolve_server_path(root_val)
    if server_path is None:
        msg = "未找到 prospect-mining-mcp-server/server/mcp_server.py；请设置 HANDAAS_MCP_SERVER_ROOT 或改用 HTTP 模式。"
        if allow_placeholders:
            warnings.append(msg)
        else:
            errors.append(msg)

    server_root = server_path.parent.parent if server_path and server_path.parent.name == "server" else (
        server_path.parent if server_path else None
    )

    py_pref = _env("PROSPECT_MINING_MCP_PYTHON") or str(raw.get("server_python") or "").strip()
    if not py_pref and server_root:
        venv_py = server_root / "mcp_env" / "bin" / "python"
        if venv_py.is_file() and os.access(venv_py, os.X_OK):
            py_pref = str(venv_py)
    if not py_pref:
        py_pref = sys.executable

    py_resolved, py_ok = _which_or_path(py_pref)
    if not py_ok:
        errors.append("无法执行配置的 MCP Python 解释器。")

    if not WRAPPER_PATH.is_file():
        errors.append("缺少本地 STDIO 启动包装器 scripts/mcp_server_wrapper.py。")

    unified_env_raw = _env("HANDAAS_UNIFIED_ENV")
    unified_env = Path(unified_env_raw).expanduser().resolve() if unified_env_raw else None
    if unified_env is not None and not unified_env.is_file():
        errors.append("HANDAAS_UNIFIED_ENV 指向的文件不存在。")

    integrator_id = _env("HANDAAS_INTEGRATOR_ID") or None
    if integrator_id and not re.fullmatch(r"[0-9a-fA-F]{24}", integrator_id):
        errors.append("HANDAAS_INTEGRATOR_ID 必须为 24 位十六进制 ID。")

    if errors:
        return None, errors, warnings

    return (
        ConnectionSettings(
            transport="stdio",
            timeout_seconds=timeout,
            connect_timeout_seconds=connect_timeout,
            server_path=server_path,
            server_root=server_root,
            server_python=py_resolved,
            wrapper_path=WRAPPER_PATH,
            unified_env=unified_env,
            integrator_id=integrator_id,
            config_path=config_path,
        ),
        errors,
        warnings,
    )


def resolve_settings(config: Any = None) -> ConnectionSettings:
    settings, errors, _ = inspect_config(config, allow_placeholders=False)
    if errors or settings is None:
        raise ConfigError("；".join(errors) if errors else "连接配置无效。")
    return settings


def _extract_http_status(exc: BaseException) -> int | None:
    """Recursively unwrap ExceptionGroup / __cause__ / __context__ to find httpx.HTTPStatusError."""
    seen: set[int] = set()
    stack: list[BaseException] = [exc]
    while stack:
        curr = stack.pop()
        if id(curr) in seen:
            continue
        seen.add(id(curr))
        if isinstance(curr, httpx.HTTPStatusError) and curr.response is not None:
            return curr.response.status_code
        sub = getattr(curr, "exceptions", None)
        if isinstance(sub, (tuple, list)):
            stack.extend(e for e in sub if isinstance(e, BaseException))
        if isinstance(curr.__cause__, BaseException):
            stack.append(curr.__cause__)
        if isinstance(curr.__context__, BaseException):
            stack.append(curr.__context__)
    return None


def _parse_tool_error(result: Any) -> MCPError:
    text = ""
    for block in getattr(result, "content", None) or ():
        if getattr(block, "type", None) == "text":
            text = getattr(block, "text", "") or ""
            break
    try:
        payload = json.loads(text)
    except Exception:
        return MCPError("tool_error", "MCP 工具返回了错误响应。")
    if isinstance(payload, dict):
        code = str(payload.get("code") or "tool_error")
        msg = str(payload.get("message") or "MCP 工具调用失败。")
        return MCPError(code, msg, retryable=code in {"upstream_unavailable"})
    return MCPError("tool_error", "MCP 工具返回了错误响应。")


DEFAULT_PRODUCT_QPS = 5.0


def _resolve_product_qps(default: float = DEFAULT_PRODUCT_QPS) -> float:
    raw = os.environ.get("HANDAAS_PRODUCT_QPS")
    if raw is None or not str(raw).strip():
        return default
    try:
        val = float(str(raw).strip())
    except ValueError:
        return default
    if val != val or val == float("inf") or val == float("-inf"):
        return default
    return val


class _AsyncProductRateLimiter:
    """相同 product_id 的异步频率限制器（默认 5 QPS，不同商品互不阻塞）。"""

    def __init__(self, qps: float | None = None) -> None:
        self._fixed_qps = qps
        self._lock = threading.Lock()
        self._next_allowed: dict[str, float] = {}

    def _qps(self) -> float:
        return _resolve_product_qps() if self._fixed_qps is None else self._fixed_qps

    def _reserve_wait(self, product_ids: Sequence[str]) -> float:
        qps = self._qps()
        keys = tuple(dict.fromkeys(pid for pid in product_ids if pid))
        if qps <= 0 or not keys:
            return 0.0
        interval = 1.0 / qps
        with self._lock:
            now = time.monotonic()
            if len(self._next_allowed) > 1024:
                self._next_allowed = {k: v for k, v in self._next_allowed.items() if v > now}
            scheduled = max([now, *(self._next_allowed.get(k, now) for k in keys)])
            next_slot = scheduled + interval
            for k in keys:
                self._next_allowed[k] = next_slot
            return max(0.0, scheduled - now)

    async def acquire(self, *product_ids: str) -> float:
        wait = self._reserve_wait(product_ids)
        if wait > 0:
            await asyncio.sleep(wait)
        return wait

    def reset(self, product_id: str | None = None) -> None:
        with self._lock:
            if product_id is None:
                self._next_allowed.clear()
            else:
                self._next_allowed.pop(product_id, None)


_PRODUCT_RATE_LIMITER = _AsyncProductRateLimiter()


class ProspectMCPClient:
    def __init__(self, session: Any, settings: ConnectionSettings):
        self.session = session
        self.settings = settings
        self._verified_tools: dict[str, dict[str, Any]] | None = None

    async def list_tools(self) -> list[dict[str, Any]]:
        resp = await self.session.list_tools()
        tools = []
        for tool in getattr(resp, "tools", None) or ():
            meta = getattr(tool, "meta", None) or {}
            tools.append({
                "name": tool.name,
                "title": getattr(tool, "title", None) or tool.name,
                "meta": dict(meta) if isinstance(meta, Mapping) else {},
            })
        return tools

    async def verify_tools(self) -> list[dict[str, Any]]:
        tools = await self.list_tools()
        by_name = {t["name"]: t for t in tools}
        missing = [name for name in EXPECTED_TOOLS if name not in by_name]
        if missing:
            raise MCPError(
                "contract_mismatch",
                f"MCP 服务缺少预期工具（共缺失 {len(missing)} 个，例如 {missing[0]}）。",
            )
        for name in EXPECTED_TOOLS:
            meta = by_name[name]["meta"]
            if meta.get("prospect_query_contract") != QUERY_CONTRACT:
                raise MCPError("contract_mismatch", f"工具 {name} 缺少有效的查询契约版本 {QUERY_CONTRACT}。")
            expected_pid = TOOL_TO_PRODUCT[name]
            if meta.get("prospect_product_id") != expected_pid:
                raise MCPError("contract_mismatch", f"工具 {name} 绑定的产品 ID 与本地目录不一致。")
        self._verified_tools = by_name
        return [by_name[name] for name in EXPECTED_TOOLS]

    async def call(self, tool_name: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
        if tool_name not in TOOL_TO_PRODUCT:
            raise MCPError("unknown_tool", f"未登记的查询工具：{tool_name}。")
        if self._verified_tools is None:
            await self.verify_tools()
        await _PRODUCT_RATE_LIMITER.acquire(TOOL_TO_PRODUCT[tool_name])
        try:
            result = await asyncio.wait_for(
                self.session.call_tool(tool_name, dict(arguments)),
                timeout=self.settings.timeout_seconds,
            )
        except asyncio.TimeoutError:
            raise MCPError("billing_unknown", "MCP 工具调用超时；是否计费待核，不得自动重发。") from None
        except MCPError:
            raise
        except BaseException as exc:
            status = _extract_http_status(exc)
            if status in (401, 403):
                raise MCPError("unauthorized", f"MCP HTTP 鉴权失败（HTTP {status}），请检查 PROSPECT_MINING_MCP_TOKEN。") from None
            raise MCPError("billing_unknown", "MCP 调用通道中断；是否计费待核，不得自动重发。") from None

        if getattr(result, "isError", False):
            raise _parse_tool_error(result)

        structured = getattr(result, "structuredContent", None)
        if isinstance(structured, Mapping) and isinstance(structured.get("data"), Mapping):
            data = dict(structured["data"])
            try:
                json.dumps(data, ensure_ascii=False, allow_nan=False)
            except (TypeError, ValueError):
                raise MCPError("invalid_response", "MCP 已返回响应但包含非 JSON 数值（非计费未知），未按空结果处理。") from None
            return data

        for block in getattr(result, "content", None) or ():
            if getattr(block, "type", None) == "text":
                try:
                    parsed = json.loads(getattr(block, "text", "") or "")
                    if isinstance(parsed, Mapping) and isinstance(parsed.get("data"), Mapping):
                        data = dict(parsed["data"])
                        json.dumps(data, ensure_ascii=False, allow_nan=False)
                        return data
                except Exception:
                    break
        raise MCPError("invalid_response", "MCP 已返回响应但缺少可解析的 data 对象（非计费未知），未按空结果处理。")


def _translate_connect_exc(*excs: BaseException | None) -> MCPError:
    for exc in excs:
        if exc is None:
            continue
        status = _extract_http_status(exc)
        if status == 401:
            return MCPError("unauthorized", "MCP HTTP 鉴权被拒（HTTP 401），请检查 PROSPECT_MINING_MCP_TOKEN。")
        if status == 403:
            return MCPError("forbidden", "MCP HTTP 请求被拒（HTTP 403），请检查 Origin/权限配置。")
        if status == 421:
            return MCPError("misdirected", "MCP HTTP Host 校验失败（HTTP 421），请检查 PROSPECT_ALLOWED_HOSTS。")
    for exc in excs:
        if isinstance(exc, asyncio.TimeoutError):
            return MCPError("connect_timeout", "连接 prospect-mining-mcp-server 超时。")
        if isinstance(exc, MCPError):
            return exc
    first = next((e for e in excs if e is not None), None)
    return MCPError("connect_failed", f"无法连接 prospect-mining-mcp-server（{type(first).__name__ if first else 'unknown'}）。")


@asynccontextmanager
async def connect(config: Any = None) -> AsyncIterator[ProspectMCPClient]:
    settings = resolve_settings(config)
    from mcp import ClientSession

    stack = AsyncExitStack()
    try:
        if settings.transport == "http":
            from mcp.client.streamable_http import streamable_http_client

            headers = {"Authorization": f"Bearer {settings.http_token}"}
            http_client = await stack.enter_async_context(
                _make_sse_safe_http_client(httpx, 
                    headers=headers,
                    timeout=httpx.Timeout(settings.timeout_seconds, connect=settings.connect_timeout_seconds),
                    follow_redirects=False,
                    trust_env=False,
                )
            )
            read_stream, write_stream, _ = await stack.enter_async_context(
                streamable_http_client(settings.http_url, http_client=http_client)
            )
        else:
            from mcp.client.stdio import StdioServerParameters, stdio_client

            child_env = {
                key: os.environ[key]
                for key in (
                    "PATH", "HOME", "LANG", "LC_ALL", "PYTHONPATH", "SSL_CERT_FILE",
                    "PROSPECT_LIVE", "HANDAAS_UNIFIED_ENV", "HANDAAS_INTEGRATOR_ID",
                    "HANDAAS_MCP_SERVER_ROOT", "INTEGRATOR_ID", "SECRET_ID", "SECRET_KEY",
                )
                if key in os.environ
            }
            server_params = StdioServerParameters(
                command=str(settings.server_python),
                args=[
                    str(settings.wrapper_path),
                    str(settings.server_path),
                    "stdio",
                    "--query-contract",
                    QUERY_CONTRACT,
                ],
                env=child_env,
            )
            read_stream, write_stream = await stack.enter_async_context(stdio_client(server_params))

        session = await stack.enter_async_context(ClientSession(read_stream, write_stream))
        await asyncio.wait_for(session.initialize(), timeout=settings.connect_timeout_seconds)
    except ConfigError:
        try:
            await stack.aclose()
        except BaseException:
            pass
        raise
    except BaseException as exc:
        close_exc: BaseException | None = None
        try:
            await stack.aclose()
        except BaseException as c_exc:
            close_exc = c_exc
        raise _translate_connect_exc(exc, close_exc) from None

    try:
        yield ProspectMCPClient(session, settings)
    finally:
        try:
            await stack.aclose()
        except BaseException as close_exc:
            status = _extract_http_status(close_exc)
            if status in (401, 403, 421):
                raise _translate_connect_exc(close_exc) from None


async def _cli_ping(config_path: str | None, show_tools: bool) -> int:
    async with connect(config_path) as client:
        tools = await client.verify_tools()
        payload: dict[str, Any] = {
            "ok": True,
            "query_contract": QUERY_CONTRACT,
            "tool_count": len(tools),
            "connection": client.settings.safe_info(),
        }
        if show_tools:
            payload["tools"] = [{"name": t["name"], "title": t["title"]} for t in tools]
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="prospect-mining-skill MCP 客户端诊断工具")
    parser.add_argument("action", choices=["ping", "tools"], help="ping 校验连通性与 29 个工具契约；tools 额外输出工具清单")
    parser.add_argument("--config", default=None, help="可选配置文件路径")
    args = parser.parse_args()
    try:
        rc = asyncio.run(_cli_ping(args.config, show_tools=args.action == "tools"))
        raise SystemExit(rc)
    except SkillError as exc:
        print(json.dumps({"ok": False, "code": exc.code, "message": str(exc)}, ensure_ascii=False, indent=2))
        raise SystemExit(1)


if __name__ == "__main__":
    main()
