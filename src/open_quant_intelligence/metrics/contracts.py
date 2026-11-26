"""Immutable contracts for M4 performance metrics and benchmark comparisons."""

from __future__ import annotations

from dataclasses import dataclass

from open_quant_intelligence.domain.timeframe import SupportedTimeframe


class MetricsError(Exception):
    """Base exception for M4 performance analysis failures."""


@dataclass(frozen=True, slots=True)
class PerformanceMetrics:
    """Reproducible performance metrics derived from an M3 SimulationReport.

    Undefined metrics (e.g., Sharpe on zero volatility, profit factor with zero losing
    trades, win rate with zero closed trades, CAGR on non-positive equity or zero elapsed
    time) are represented explicitly as ``None`` rather than fabricated.
    """

    dataset_identity: str
    dataset_content_fingerprint: str
    snapshot_id: str
    strategy_id: str
    strategy_version: str
    strategy_config_fingerprint: str
    simulation_config_fingerprint: str
    symbol: str
    timeframe: SupportedTimeframe

    # Capital & return metrics (mark-to-market vs realized explicitly separated)
    initial_cash: float
    final_equity: float
    total_return: float
    mark_to_market_pnl: float
    mark_to_market_return: float
    realized_pnl: float
    unrealized_pnl: float
    realized_return: float
    cagr: float | None

    # Risk & drawdown metrics
    max_drawdown: float
    max_drawdown_duration_bars: int
    max_drawdown_duration_seconds: float
    annualized_volatility: float | None
    sharpe_ratio: float | None
    sortino_ratio: float | None

    # Trade & execution metrics
    trade_count: int
    open_position_count: int
    winning_trades: int
    losing_trades: int
    breakeven_trades: int
    win_rate: float | None
    average_win: float | None
    average_loss: float | None
    profit_factor: float | None
    exposure_ratio: float
    turnover: float

    # Friction & cost impact
    total_fees_paid: float
    total_slippage_cost: float
    total_friction_cost: float
    friction_drag_on_initial_cash: float

    # Observation & validity metadata
    bar_count: int
    return_observations: int
    elapsed_days: float
    validity_warnings: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class BenchmarkComparison:
    """Side-by-side comparison of a strategy against a causal Buy-and-Hold benchmark."""

    strategy_metrics: PerformanceMetrics
    benchmark_metrics: PerformanceMetrics
    aligned_start_index: int
    excess_total_return: float
    excess_cagr: float | None
    excess_max_drawdown: float
    excess_sharpe: float | None
    benchmark_aligned_note: str
