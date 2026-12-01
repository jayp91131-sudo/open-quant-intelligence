"""Execution domain contracts, order state machine, and risk exceptions."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Any


class ExecutionError(Exception):
    """Base exception for live/testnet/paper execution subsystem."""


class M8ExecutionFrozenError(ExecutionError):
    """Raised when frozen/quarantined M8 execution or autonomous controls are invoked."""


class RiskLimitExceededError(ExecutionError):
    """Raised when an order violates a configured risk cap or kill switch."""


class ExchangeReconciliationError(ExecutionError):
    """Raised when exchange order state reconciliation fails or remains ambiguous."""


class OrderFilterViolationError(ExecutionError):
    """Raised when an order violates exchange precision, lot-size, or min-notional filters."""


class OrderStatus(str, Enum):
    """Explicit spot order lifecycle states."""

    PENDING = "PENDING"
    SUBMITTED = "SUBMITTED"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    CANCELED = "CANCELED"
    REJECTED = "REJECTED"
    UNKNOWN_RECONCILING = "UNKNOWN_RECONCILING"

    @property
    def is_terminal(self) -> bool:
        return self in {OrderStatus.FILLED, OrderStatus.CANCELED, OrderStatus.REJECTED}


@dataclass(frozen=True)
class ExecutionOrderRecord:
    """Persistent idempotent order state record."""

    client_order_id: str
    exchange_order_id: str | None
    symbol: str
    side: str
    status: OrderStatus
    mode: str
    requested_quote: float
    base_qty: float
    filled_qty: float
    avg_fill_price: float
    fee_paid: float
    error_message: str | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class ExecutionPosition:
    """Persistent symbol position and daily risk tracking record."""

    symbol: str
    base_qty: float
    avg_entry_price: float
    realized_pnl: float
    daily_realized_pnl: float
    daily_date_utc: str
    peak_equity_usdt: float
    updated_at: datetime


@dataclass(frozen=True)
class RiskDecision:
    """Outcome of RiskGuard pre-trade and account risk evaluation."""

    allowed: bool
    reason: str
    engage_kill_switch: bool = False


@dataclass(frozen=True)
class ExchangeConnectionStatus:
    """Sanitized exchange connectivity, balance, and market-filter snapshot."""

    connected: bool
    mode: str
    symbol: str
    server_time_ms: int
    last_price: float
    min_notional: float
    min_amount: float
    balances: dict[str, dict[str, float]]
    message: str


@dataclass(frozen=True)
class ExecutionCycleResult:
    """Summary of one signal-to-execution evaluation cycle."""

    mode: str
    symbol: str
    timeframe: str
    signal: str
    reason: str
    order: ExecutionOrderRecord | None
    position: ExecutionPosition | None
    risk_decision: RiskDecision
    metadata: dict[str, Any]
