#!/usr/bin/env python3
"""Local SQLite query ledger enforcing idempotency, budget cap, and billing_unknown no-replay lock."""

from __future__ import annotations

import json
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping

from common import ROUTES, TOOL_TO_PRODUCT, SkillError, canonical_json, digest

_DEFINITIVE_NON_BILLING_UNKNOWN_CODES = frozenset({
    "invalid_argument",
    "invalid_arguments",
    "unknown_tool",
    "live_disabled",
    "configuration_error",
    "upstream_unavailable",
    "upstream_denied",
    "upstream_rejected",
    "upstream_schema_error",
    "invalid_response",
    "unauthorized",
    "forbidden",
    "misdirected",
    "contract_mismatch",
})


def _clean_msg(msg: Any, fallback: str = "查询未能完成。") -> str:
    text = " ".join(str(msg or "").replace("\x00", " ").split())
    return (text or fallback)[:500]


def _make_diagnostic(*, error_code: str, error_type: str, duration_ms: int, billing_confirmed: bool) -> str:
    payload = {
        "error_code": str(error_code)[:64],
        "error_type": str(error_type)[:64],
        "duration_ms": max(0, int(duration_ms)),
        "billing_confirmed": bool(billing_confirmed),
    }
    return canonical_json(payload)[:450]


class LedgerMismatchError(SkillError):
    code = "ledger_mismatch"


class BillingUnknownLockError(SkillError):
    code = "billing_unknown"


class BudgetExceededError(SkillError):
    code = "budget_exceeded"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class QueryLedger:
    """Persist every upstream MCP query before dispatch; never replay billing_unknown calls."""

    def __init__(
        self,
        db_path: Path,
        *,
        run_id: str,
        backend_identity: str,
        max_calls: int = 400,
    ):
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.run_id = run_id
        self.backend_identity = backend_identity
        self.catalog_digest = digest({"routes": sorted(ROUTES.keys())})
        self.max_calls = max(1, int(max_calls))
        self._conn = sqlite3.connect(str(self.db_path))
        self._conn.row_factory = sqlite3.Row
        self._init_schema()
        self._bind_metadata()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS ledger_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS queries (
                dispatch_key TEXT PRIMARY KEY,
                tool_name TEXT NOT NULL,
                product_id TEXT NOT NULL,
                params_digest TEXT NOT NULL,
                params_json TEXT NOT NULL,
                status TEXT NOT NULL,
                error_code TEXT,
                error_message TEXT,
                diagnostic_json TEXT,
                response_json TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        cols = {row[1] for row in self._conn.execute("PRAGMA table_info(queries)").fetchall()}
        if "diagnostic_json" not in cols:
            self._conn.execute("ALTER TABLE queries ADD COLUMN diagnostic_json TEXT")
        self._conn.commit()

    def _bind_metadata(self) -> None:
        existing = {
            row["key"]: row["value"]
            for row in self._conn.execute("SELECT key, value FROM ledger_meta").fetchall()
        }
        if not existing:
            now = _utc_now()
            self._conn.executemany(
                "INSERT INTO ledger_meta (key, value) VALUES (?, ?)",
                [
                    ("run_id", self.run_id),
                    ("backend_identity", self.backend_identity),
                    ("catalog_digest", self.catalog_digest),
                    ("created_at", now),
                ],
            )
            self._conn.commit()
            return
        if existing.get("backend_identity") != self.backend_identity:
            raise LedgerMismatchError("当前连接配置与本批次账本绑定不一致，禁止跨连接/跨账户续查。")
        if existing.get("catalog_digest") != self.catalog_digest:
            raise LedgerMismatchError("当前产品目录与本批次账本绑定不一致，请新建批次运行。")

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "QueryLedger":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    @staticmethod
    def make_dispatch_key(tool_name: str, params: Mapping[str, Any]) -> str:
        return digest({"tool": tool_name, "params": dict(params)})

    def dispatched_count(self) -> int:
        row = self._conn.execute("SELECT COUNT(*) AS cnt FROM queries").fetchone()
        return int(row["cnt"]) if row else 0

    def stats(self) -> dict[str, int]:
        rows = self._conn.execute(
            "SELECT status, COUNT(*) AS cnt FROM queries GROUP BY status"
        ).fetchall()
        counts = {row["status"]: int(row["cnt"]) for row in rows}
        counts["total_dispatched"] = sum(counts.values())
        counts["max_calls"] = self.max_calls
        return counts

    def get(self, dispatch_key: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM queries WHERE dispatch_key = ?", (dispatch_key,)
        ).fetchone()
        return dict(row) if row else None

    def list_succeeded(self, tool_name: str, params: Mapping[str, Any]) -> list[dict[str, Any]]:
        """Return all succeeded responses for (tool_name, params), newest first (handles bypassed poll rows)."""
        params_digest = digest(dict(params))
        rows = self._conn.execute(
            """
            SELECT response_json FROM queries
            WHERE tool_name = ? AND params_digest = ? AND status = 'succeeded'
            ORDER BY updated_at DESC, rowid DESC
            """,
            (tool_name, params_digest),
        ).fetchall()
        out: list[dict[str, Any]] = []
        for row in rows:
            try:
                parsed = json.loads(row["response_json"] or "{}")
                if isinstance(parsed, dict):
                    out.append(parsed)
            except Exception:
                continue
        return out

    async def execute(
        self,
        tool_name: str,
        params: Mapping[str, Any],
        caller: Callable[[str, Mapping[str, Any]], Awaitable[dict[str, Any]]],
        *,
        bypass_cache: bool = False,
    ) -> tuple[dict[str, Any], bool]:
        """Run one tool call idempotently (or poll with bypass_cache=True). Returns (data_dict, from_cache)."""
        if tool_name not in TOOL_TO_PRODUCT:
            raise SkillError(f"未登记的工具：{tool_name}。", code="unknown_tool")
        product_id = TOOL_TO_PRODUCT[tool_name]
        clean_params = dict(params)
        key = self.make_dispatch_key(tool_name, clean_params)

        existing = self.get(key)
        if existing is not None:
            status = existing["status"]
            if status in ("dispatched", "billing_unknown"):
                raise BillingUnknownLockError(
                    f"查询 {tool_name} 曾处于 {status} 状态（是否计费待核），账本已锁定禁止自动重发。"
                )
            if status in ("succeeded", "empty"):
                if not bypass_cache:
                    return json.loads(existing["response_json"] or "{}"), True
                key = digest({"tool": tool_name, "params": clean_params, "poll_seq": self.dispatched_count()})
            else:
                # Previously confirmed non-billing error (e.g. invalid_argument / upstream_denied):
                # Do not silently replay automatically in the same run; raise recorded fault.
                raise SkillError(
                    existing.get("error_message") or f"历史查询 {tool_name} 失败。",
                    code=existing.get("error_code") or "tool_error",
                )

        if self.dispatched_count() >= self.max_calls:
            raise BudgetExceededError(
                f"已达到本批次查询调用上限（{self.max_calls} 次），已停止继续发起上游请求。"
            )

        now = _utc_now()
        params_json = canonical_json(clean_params)
        params_digest = digest(clean_params)
        self._conn.execute(
            """
            INSERT INTO queries (
                dispatch_key, tool_name, product_id, params_digest, params_json,
                status, error_code, error_message, response_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, 'dispatched', NULL, NULL, NULL, ?, ?)
            """,
            (key, tool_name, product_id, params_digest, params_json, now, now),
        )
        self._conn.commit()

        started = time.monotonic()
        try:
            data = await caller(tool_name, clean_params)
        except SkillError as exc:
            elapsed_ms = int((time.monotonic() - started) * 1000)
            is_unknown = exc.code == "billing_unknown"
            err_status = "billing_unknown" if is_unknown else "error"
            diag = _make_diagnostic(
                error_code=exc.code or err_status,
                error_type=type(exc).__name__,
                duration_ms=elapsed_ms,
                billing_confirmed=not is_unknown and (exc.code in _DEFINITIVE_NON_BILLING_UNKNOWN_CODES),
            )
            self._conn.execute(
                """
                UPDATE queries
                SET status = ?, error_code = ?, error_message = ?, diagnostic_json = ?, updated_at = ?
                WHERE dispatch_key = ?
                """,
                (err_status, exc.code, _clean_msg(exc), diag, _utc_now(), key),
            )
            self._conn.commit()
            if err_status == "billing_unknown":
                raise BillingUnknownLockError(_clean_msg(exc)) from None
            raise
        except Exception as exc:
            elapsed_ms = int((time.monotonic() - started) * 1000)
            diag = _make_diagnostic(
                error_code="billing_unknown",
                error_type=type(exc).__name__,
                duration_ms=elapsed_ms,
                billing_confirmed=False,
            )
            self._conn.execute(
                """
                UPDATE queries
                SET status = 'billing_unknown', error_code = 'billing_unknown',
                    error_message = '调用过程中发生未知中断；是否计费待核，不得自动重发。',
                    diagnostic_json = ?, updated_at = ?
                WHERE dispatch_key = ?
                """,
                (diag, _utc_now(), key),
            )
            self._conn.commit()
            raise BillingUnknownLockError("调用过程中发生未知中断；是否计费待核，不得自动重发。") from None

        if not isinstance(data, dict):
            elapsed_ms = int((time.monotonic() - started) * 1000)
            diag = _make_diagnostic(
                error_code="invalid_response",
                error_type=type(data).__name__,
                duration_ms=elapsed_ms,
                billing_confirmed=True,
            )
            self._conn.execute(
                """
                UPDATE queries
                SET status = 'error', error_code = 'invalid_response',
                    error_message = '上游已返回响应但数据结构非对象（非计费未知）。',
                    diagnostic_json = ?, updated_at = ?
                WHERE dispatch_key = ?
                """,
                (diag, _utc_now(), key),
            )
            self._conn.commit()
            raise SkillError("上游已返回响应但数据结构非对象（非计费未知）。", code="invalid_response")

        status = "succeeded" if data else "empty"
        self._conn.execute(
            """
            UPDATE queries
            SET status = ?, response_json = ?, updated_at = ?
            WHERE dispatch_key = ?
            """,
            (status, canonical_json(data), _utc_now(), key),
        )
        self._conn.commit()
        return data, False
