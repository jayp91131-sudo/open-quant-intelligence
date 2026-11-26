"""Immutable contracts, configuration, and report models for M3 historical simulation."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass
from datetime import datetime
from enum import Enum

from open_quant_intelligence.domain.timeframe import SupportedTimeframe
from open_quant_intelligence.strategy.signals import StrategyDecision


class SimulationError(Exception):
    """Base exception for all M3 historical simulation failures."""


class InvalidSimulationConfigError(SimulationError, ValueError):
    """Raised when SimulationConfig parameters violate domain constraints."""


class AccountingInvariantError(SimulationError):
    """Raised when spot balance or PnL conservation invariants are violated."""


class OrderSide(str, Enum):
    """Spot-only simulated order side."""

    BUY = "BUY"
    SELL = "SELL"


class ExecutionStatus(str, Enum):
    """Outcome of a simulated next-bar execution attempt."""

    FILLED = "FILLED"
    REJECTED = "REJECTED"


@dataclass(frozen=True, slots=True)
class TimeWindow:
    """Inclusive UTC timestamp window for windowed simulation."""

    start_time: datetime
    end_time: datetime


@dataclass(frozen=True)
class SimulationConfig:
    """Deterministic configuration for spot-only next-bar historical simulation."""

    initial_cash: float = 10_000.0
    fee_rate: float = 0.001
    slippage_rate: float = 0.001
    allocation_fraction: float = 1.0
    require_contiguous_execution_bar: bool = True

    def __post_init__(self) -> None:
        for name, val in (
            ("initial_cash", self.initial_cash),
            ("fee_rate", self.fee_rate),
            ("slippage_rate", self.slippage_rate),
            ("allocation_fraction", self.allocation_fraction),
        ):
            if not isinstance(val, (int, float)) or isinstance(val, bool) or math.isnan(val) or math.isinf(val):
                raise InvalidSimulationConfigError(f"{name} must be a finite number, got: {val!r}")

        if self.initial_cash <= 0.0:
            raise InvalidSimulationConfigError(f"initial_cash must be strictly positive, got: {self.initial_cash}")
        if self.fee_rate < 0.0 or self.fee_rate >= 1.0:
            raise InvalidSimulationConfigError(f"fee_rate must be in [0.0, 1.0), got: {self.fee_rate}")
        if self.slippage_rate < 0.0 or self.slippage_rate >= 1.0:
            raise InvalidSimulationConfigError(f"slippage_rate must be in [0.0, 1.0), got: {self.slippage_rate}")
        if self.allocation_fraction <= 0.0 or self.allocation_fraction > 1.0:
            raise InvalidSimulationConfigError(
                f"allocation_fraction must be in (0.0, 1.0], got: {self.allocation_fraction}"
            )
        if not isinstance(self.require_contiguous_execution_bar, bool):
            raise InvalidSimulationConfigError("require_contiguous_execution_bar must be a bool.")

    def compute_fingerprint(self) -> str:
        """Compute canonical SHA-256 fingerprint of simulation configuration."""
        payload = json.dumps(
            asdict(self),
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
        return f"sha256:{hashlib.sha256(payload).hexdigest()}"


@dataclass(frozen=True, slots=True)
class SimulatedFill:
    """Immutable record of a simulated next-bar spot execution fill."""

    order_id: int
    side: OrderSide
    signal_decision_time: datetime
    execution_open_time: datetime
    execution_close_time: datetime
    reference_open_price: float
    fill_price: float
    base_quantity: float
    quote_notional: float
    fee_paid: float
    slippage_cost: float
    reason_code: str


@dataclass(frozen=True, slots=True)
class RejectedExecution:
    """Immutable record of a pending order that could not be executed."""

    side: OrderSide
    signal_decision_time: datetime
    reason: str


@dataclass(frozen=True, slots=True)
class ClosedTrade:
    """Immutable record of a completed round-trip spot trade (BUY -> SELL)."""

    trade_id: int
    entry_time: datetime
    exit_time: datetime
    entry_price: float
    exit_price: float
    quantity: float
    gross_pnl: float
    total_fees: float
    net_pnl: float
    return_pct: float
    holding_bars: int


@dataclass(frozen=True, slots=True)
class EquityPoint:
    """Point-in-time mark-to-market portfolio state at a completed candle close."""

    timestamp: datetime
    close_price: float
    quote_balance: float
    base_balance: float
    position_value: float
    total_equity: float
    unrealized_pnl: float
    realized_pnl: float
    drawdown_from_peak: float


@dataclass(frozen=True, slots=True)
class SimulationReport:
    """Reproducible, provenance-bound output of an M3 historical simulation run."""

    dataset_identity: str
    dataset_content_fingerprint: str
    snapshot_id: str
    strategy_id: str
    strategy_version: str
    strategy_config_fingerprint: str
    simulation_config_fingerprint: str
    symbol: str
    timeframe: SupportedTimeframe
    initial_cash: float
    final_equity: float
    final_quote_balance: float
    final_base_balance: float
    total_fees_paid: float
    total_realized_pnl: float
    fills: tuple[SimulatedFill, ...]
    rejected_executions: tuple[RejectedExecution, ...]
    closed_trades: tuple[ClosedTrade, ...]
    equity_curve: tuple[EquityPoint, ...]
    decisions: tuple[StrategyDecision, ...]

    @property
    def final_unrealized_pnl(self) -> float:
        """Return unrealized PnL at the final equity point (0.0 if empty)."""
        return self.equity_curve[-1].unrealized_pnl if self.equity_curve else 0.0

    @property
    def max_drawdown(self) -> float:
        """Return maximum peak-to-trough fractional drawdown across the equity curve."""
        if not self.equity_curve:
            return 0.0
        return max(point.drawdown_from_peak for point in self.equity_curve)
