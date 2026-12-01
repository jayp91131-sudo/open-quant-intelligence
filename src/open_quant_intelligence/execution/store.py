"""Persistent DuckDB execution state store for orders, positions, and audit events."""

from __future__ import annotations

import hashlib
import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path

import duckdb

from open_quant_intelligence.execution.contracts import (
    ExecutionOrderRecord,
    ExecutionPosition,
    OrderStatus,
)

_EXEC_LOCKS_GUARD = threading.Lock()
_EXEC_LOCKS: dict[Path, threading.RLock] = {}


def _lock_for(db_path: Path) -> threading.RLock:
    resolved = db_path.resolve()
    with _EXEC_LOCKS_GUARD:
        lock = _EXEC_LOCKS.get(resolved)
        if lock is None:
            lock = threading.RLock()
            _EXEC_LOCKS[resolved] = lock
        return lock


def _to_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class ExecutionStore:
    """Thread-safe DuckDB persistence for idempotent orders, positions, and risk audit logs."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = _lock_for(self.db_path)
        self._init_schema()
        if os.name == "posix" and self.db_path.exists():
            os.chmod(self.db_path, 0o600)

    def _connect(self) -> duckdb.DuckDBPyConnection:
        con = duckdb.connect(str(self.db_path))
        con.execute("SET TimeZone = 'UTC'")
        return con

    def _init_schema(self) -> None:
        with self._lock, self._connect() as con:
            con.execute(
                """
                CREATE TABLE IF NOT EXISTS execution_orders (
                    client_order_id VARCHAR PRIMARY KEY,
                    exchange_order_id VARCHAR,
                    symbol VARCHAR NOT NULL,
                    side VARCHAR NOT NULL,
                    status VARCHAR NOT NULL,
                    mode VARCHAR NOT NULL,
                    requested_quote DOUBLE NOT NULL,
                    base_qty DOUBLE NOT NULL,
                    filled_qty DOUBLE NOT NULL,
                    avg_fill_price DOUBLE NOT NULL,
                    fee_paid DOUBLE NOT NULL,
                    error_message VARCHAR,
                    created_at TIMESTAMP NOT NULL,
                    updated_at TIMESTAMP NOT NULL
                );

                CREATE TABLE IF NOT EXISTS execution_positions (
                    symbol VARCHAR PRIMARY KEY,
                    base_qty DOUBLE NOT NULL,
                    avg_entry_price DOUBLE NOT NULL,
                    realized_pnl DOUBLE NOT NULL,
                    daily_realized_pnl DOUBLE NOT NULL,
                    daily_date_utc VARCHAR NOT NULL,
                    peak_equity_usdt DOUBLE NOT NULL,
                    updated_at TIMESTAMP NOT NULL
                );

                CREATE TABLE IF NOT EXISTS execution_audit_log (
                    event_id VARCHAR PRIMARY KEY,
                    event_type VARCHAR NOT NULL,
                    symbol VARCHAR NOT NULL,
                    detail VARCHAR NOT NULL,
                    created_at TIMESTAMP NOT NULL,
                    prev_hash VARCHAR,
                    entry_hash VARCHAR
                );
                ALTER TABLE execution_audit_log ADD COLUMN IF NOT EXISTS prev_hash VARCHAR;
                ALTER TABLE execution_audit_log ADD COLUMN IF NOT EXISTS entry_hash VARCHAR;
                """
            )

    def get_order(self, client_order_id: str) -> ExecutionOrderRecord | None:
        with self._lock, self._connect() as con:
            row = con.execute(
                """
                SELECT
                    client_order_id, exchange_order_id, symbol, side, status, mode,
                    requested_quote, base_qty, filled_qty, avg_fill_price, fee_paid,
                    error_message, created_at, updated_at
                FROM execution_orders
                WHERE client_order_id = ?
                """,
                [client_order_id],
            ).fetchone()
            if row is None:
                return None
            return self._row_to_order(row)

    def upsert_order(self, order: ExecutionOrderRecord) -> None:
        with self._lock, self._connect() as con:
            con.execute(
                """
                INSERT INTO execution_orders (
                    client_order_id, exchange_order_id, symbol, side, status, mode,
                    requested_quote, base_qty, filled_qty, avg_fill_price, fee_paid,
                    error_message, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (client_order_id) DO UPDATE SET
                    exchange_order_id = excluded.exchange_order_id,
                    status = excluded.status,
                    base_qty = excluded.base_qty,
                    filled_qty = excluded.filled_qty,
                    avg_fill_price = excluded.avg_fill_price,
                    fee_paid = excluded.fee_paid,
                    error_message = excluded.error_message,
                    updated_at = excluded.updated_at
                """,
                [
                    order.client_order_id,
                    order.exchange_order_id,
                    order.symbol,
                    order.side,
                    order.status.value,
                    order.mode,
                    order.requested_quote,
                    order.base_qty,
                    order.filled_qty,
                    order.avg_fill_price,
                    order.fee_paid,
                    order.error_message,
                    order.created_at,
                    order.updated_at,
                ],
            )

    def list_orders(self, symbol: str | None = None, limit: int = 50) -> list[ExecutionOrderRecord]:
        query = """
            SELECT
                client_order_id, exchange_order_id, symbol, side, status, mode,
                requested_quote, base_qty, filled_qty, avg_fill_price, fee_paid,
                error_message, created_at, updated_at
            FROM execution_orders
        """
        params: list[object] = []
        if symbol is not None:
            query += " WHERE symbol = ?"
            params.append(symbol)
        query += " ORDER BY created_at DESC LIMIT ?"
        params.append(limit)
        with self._lock, self._connect() as con:
            rows = con.execute(query, params).fetchall()
            return [self._row_to_order(r) for r in rows]

    def list_open_or_unknown_orders(self, symbol: str | None = None) -> list[ExecutionOrderRecord]:
        query = """
            SELECT
                client_order_id, exchange_order_id, symbol, side, status, mode,
                requested_quote, base_qty, filled_qty, avg_fill_price, fee_paid,
                error_message, created_at, updated_at
            FROM execution_orders
            WHERE status IN ('PENDING', 'SUBMITTED', 'PARTIALLY_FILLED', 'UNKNOWN_RECONCILING')
        """
        params: list[str] = []
        if symbol is not None:
            query += " AND symbol = ?"
            params.append(symbol)
        query += " ORDER BY created_at ASC"
        with self._lock, self._connect() as con:
            rows = con.execute(query, params).fetchall()
            return [self._row_to_order(r) for r in rows]

    def get_position(self, symbol: str) -> ExecutionPosition | None:
        with self._lock, self._connect() as con:
            row = con.execute(
                """
                SELECT
                    symbol, base_qty, avg_entry_price, realized_pnl,
                    daily_realized_pnl, daily_date_utc, peak_equity_usdt, updated_at
                FROM execution_positions
                WHERE symbol = ?
                """,
                [symbol],
            ).fetchone()
            if row is None:
                return None
            return ExecutionPosition(
                symbol=row[0],
                base_qty=row[1],
                avg_entry_price=row[2],
                realized_pnl=row[3],
                daily_realized_pnl=row[4],
                daily_date_utc=row[5],
                peak_equity_usdt=row[6],
                updated_at=_to_utc(row[7]),
            )

    def upsert_position(self, pos: ExecutionPosition) -> None:
        with self._lock, self._connect() as con:
            con.execute(
                """
                INSERT INTO execution_positions (
                    symbol, base_qty, avg_entry_price, realized_pnl,
                    daily_realized_pnl, daily_date_utc, peak_equity_usdt, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (symbol) DO UPDATE SET
                    base_qty = excluded.base_qty,
                    avg_entry_price = excluded.avg_entry_price,
                    realized_pnl = excluded.realized_pnl,
                    daily_realized_pnl = excluded.daily_realized_pnl,
                    daily_date_utc = excluded.daily_date_utc,
                    peak_equity_usdt = excluded.peak_equity_usdt,
                    updated_at = excluded.updated_at
                """,
                [
                    pos.symbol,
                    pos.base_qty,
                    pos.avg_entry_price,
                    pos.realized_pnl,
                    pos.daily_realized_pnl,
                    pos.daily_date_utc,
                    pos.peak_equity_usdt,
                    pos.updated_at,
                ],
            )

    @staticmethod
    def _compute_audit_hash(
        prev_hash: str,
        event_id: str,
        event_type: str,
        symbol: str,
        detail: str,
        created_at: datetime,
    ) -> str:
        payload = json.dumps(
            [prev_hash, event_id, event_type, symbol, detail, _to_utc(created_at).isoformat()],
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()

    def record_audit_event(self, event_id: str, event_type: str, symbol: str, detail: str) -> None:
        now = datetime.now(timezone.utc)
        with self._lock, self._connect() as con:
            last = con.execute(
                """
                SELECT entry_hash
                FROM execution_audit_log
                WHERE entry_hash IS NOT NULL
                ORDER BY created_at DESC, rowid DESC
                LIMIT 1
                """
            ).fetchone()
            prev_hash = str(last[0]) if last and last[0] else ("0" * 64)
            entry_hash = self._compute_audit_hash(prev_hash, event_id, event_type, symbol, detail, now)
            con.execute(
                """
                INSERT INTO execution_audit_log (
                    event_id, event_type, symbol, detail, created_at, prev_hash, entry_hash
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                [event_id, event_type, symbol, detail, now, prev_hash, entry_hash],
            )

    def verify_audit_chain(self) -> tuple[bool, int]:
        """Verify cryptographic hash-chain integrity across hashed audit log entries."""
        with self._lock, self._connect() as con:
            rows = con.execute(
                """
                SELECT event_id, event_type, symbol, detail, created_at, prev_hash, entry_hash
                FROM execution_audit_log
                WHERE entry_hash IS NOT NULL
                ORDER BY created_at ASC, rowid ASC
                """
            ).fetchall()
        expected_prev = "0" * 64
        verified = 0
        for row in rows:
            event_id, event_type, symbol, detail, created_at, prev_hash, entry_hash = row
            if prev_hash != expected_prev:
                return False, verified
            expected_hash = self._compute_audit_hash(prev_hash, event_id, event_type, symbol, detail, created_at)
            if entry_hash != expected_hash:
                return False, verified
            expected_prev = str(entry_hash)
            verified += 1
        return True, verified

    def list_audit_events(self, limit: int = 30) -> list[dict[str, str]]:
        with self._lock, self._connect() as con:
            rows = con.execute(
                """
                SELECT event_id, event_type, symbol, detail, created_at
                FROM execution_audit_log
                ORDER BY created_at DESC
                LIMIT ?
                """,
                [limit],
            ).fetchall()
            return [
                {
                    "event_id": r[0],
                    "event_type": r[1],
                    "symbol": r[2],
                    "detail": r[3],
                    "created_at": _to_utc(r[4]).isoformat(),
                }
                for r in rows
            ]

    @staticmethod
    def _row_to_order(row: tuple) -> ExecutionOrderRecord:
        return ExecutionOrderRecord(
            client_order_id=row[0],
            exchange_order_id=row[1],
            symbol=row[2],
            side=row[3],
            status=OrderStatus(row[4]),
            mode=row[5],
            requested_quote=row[6],
            base_qty=row[7],
            filled_qty=row[8],
            avg_fill_price=row[9],
            fee_paid=row[10],
            error_message=row[11],
            created_at=_to_utc(row[12]),
            updated_at=_to_utc(row[13]),
        )
