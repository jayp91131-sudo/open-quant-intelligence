"""Unit tests for M4 performance metrics and Buy-and-Hold benchmarking."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Sequence

from open_quant_intelligence.domain.candle import Candle
from open_quant_intelligence.metrics import BuyAndHoldBenchmark, MetricsCalculator
from open_quant_intelligence.simulation import SimulationConfig, SimulationEngine
from open_quant_intelligence.strategy import (
    GapPolicy,
    ReasonCode,
    ResearchSignal,
    StrategyCandle,
    StrategyConfig,
    StrategyContext,
    StrategyOutput,
    V11BaselineStrategy,
)
from tests.unit.strategy._catalog_helpers import commit_and_build_context

_EPOCH = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)


@dataclass(frozen=True)
class _ScriptedConfig(StrategyConfig):
    pass


class _ScriptedStrategy:
    def __init__(self, signals_by_len: dict[int, ResearchSignal]) -> None:
        self._cfg = _ScriptedConfig()
        self._signals = signals_by_len

    @property
    def strategy_id(self) -> str:
        return "scripted_m4"

    @property
    def version(self) -> str:
        return "1.0.0"

    @property
    def config(self) -> StrategyConfig:
        return self._cfg

    @property
    def minimum_history_candles(self) -> int:
        return 1

    @property
    def gap_policy(self) -> GapPolicy:
        return GapPolicy.REJECT_INTERNAL_GAPS

    def evaluate(self, history: Sequence[StrategyCandle], context: StrategyContext) -> StrategyOutput:
        target = history[-1]
        sig = self._signals.get(len(history), ResearchSignal.HOLD)
        rc = (
            ReasonCode.LONG_SIGNAL_GENERATED
            if sig == ResearchSignal.LONG
            else ReasonCode.FLAT_SIGNAL_GENERATED
            if sig == ResearchSignal.FLAT
            else ReasonCode.NO_CONDITION_MET
        )
        return StrategyOutput(
            strategy_id=self.strategy_id,
            strategy_version=self.version,
            config_fingerprint=self._cfg.compute_fingerprint(),
            symbol=context.symbol,
            timeframe=context.timeframe,
            source_candle_open_time=target.open_time,
            source_candle_close_time=target.close_time,
            decision_time=target.close_time,
            signal=sig,
            reason_code=rc,
            metadata={},
        )


def _make_candles(closes: list[float]) -> list[Candle]:
    candles: list[Candle] = []
    for idx, cl in enumerate(closes):
        op_time = _EPOCH + timedelta(hours=idx)
        cl_time = op_time + timedelta(hours=1)
        op = closes[idx - 1] if idx > 0 else cl
        candles.append(
            Candle(
                exchange_id="binance",
                market_type="spot",
                symbol="BTC/USDT",
                timeframe="1h",
                open_time=op_time,
                close_time=cl_time,
                open=op,
                high=max(op, cl) + 1.0,
                low=max(0.01, min(op, cl) - 1.0),
                close=cl,
                base_volume=100.0,
                is_closed=True,
            )
        )
    return candles


def test_metrics_zero_volatility_and_zero_trades_do_not_fabricate_values(tmp_path: Path) -> None:
    """Zero trades & zero volatility must yield None for undefined ratios, never inf or 0."""
    candles = _make_candles([100.0, 100.0, 100.0, 100.0])
    _, _, ctx = commit_and_build_context(tmp_path, candles)
    strat = _ScriptedStrategy({})
    report = SimulationEngine.run(candles, ctx, strat, SimulationConfig(initial_cash=10_000.0))

    metrics = MetricsCalculator.compute(report)
    assert metrics.total_return == 0.0
    assert metrics.realized_pnl == 0.0
    assert metrics.unrealized_pnl == 0.0
    assert metrics.max_drawdown == 0.0
    assert metrics.annualized_volatility == 0.0
    assert metrics.sharpe_ratio is None
    assert metrics.sortino_ratio is None
    assert metrics.trade_count == 0
    assert metrics.win_rate is None
    assert metrics.average_win is None
    assert metrics.average_loss is None
    assert metrics.profit_factor is None
    assert metrics.exposure_ratio == 0.0
    assert metrics.turnover == 0.0
    assert any("Sharpe ratio undefined" in w for w in metrics.validity_warnings)
    assert any("zero closed trades" in w for w in metrics.validity_warnings)


def test_metrics_round_trip_trades_drawdown_and_friction(tmp_path: Path) -> None:
    """Verify exact realized vs MTM reconciliation, profit factor, win rate, and friction costs."""
    # Trade 1: Bar 0 LONG -> Bar 1 open (100) -> Bar 2 FLAT -> Bar 3 open (120) -> WIN
    # Trade 2: Bar 3 LONG -> Bar 4 open (120) -> Bar 5 FLAT -> Bar 6 open (90) -> LOSS
    candles = _make_candles([100.0, 100.0, 120.0, 120.0, 120.0, 90.0, 90.0, 90.0])
    _, _, ctx = commit_and_build_context(tmp_path, candles)
    strat = _ScriptedStrategy(
        {
            1: ResearchSignal.LONG,
            3: ResearchSignal.FLAT,
            4: ResearchSignal.LONG,
            6: ResearchSignal.FLAT,
        }
    )
    cfg = SimulationConfig(initial_cash=10_000.0, fee_rate=0.001, slippage_rate=0.001)
    report = SimulationEngine.run(candles, ctx, strat, cfg)
    metrics = MetricsCalculator.compute(report)

    assert metrics.trade_count == 2
    assert metrics.winning_trades == 1
    assert metrics.losing_trades == 1
    assert metrics.win_rate == 0.5
    assert metrics.average_win is not None and metrics.average_win > 0.0
    assert metrics.average_loss is not None and metrics.average_loss < 0.0
    assert metrics.profit_factor is not None
    expected_pf = metrics.average_win / abs(metrics.average_loss)
    assert math.isclose(metrics.profit_factor, expected_pf, rel_tol=1e-12)

    assert metrics.open_position_count == 0
    assert math.isclose(metrics.unrealized_pnl, 0.0, abs_tol=1e-12)
    assert math.isclose(metrics.mark_to_market_pnl, metrics.realized_pnl, rel_tol=1e-12)
    assert metrics.total_fees_paid > 0.0
    assert metrics.total_slippage_cost > 0.0
    assert math.isclose(
        metrics.total_friction_cost,
        metrics.total_fees_paid + metrics.total_slippage_cost,
        rel_tol=1e-12,
    )
    assert metrics.max_drawdown > 0.0
    assert metrics.max_drawdown_duration_bars >= 1
    assert metrics.exposure_ratio > 0.0
    assert metrics.turnover > 0.0
    assert metrics.sharpe_ratio is not None
    assert metrics.sortino_ratio is not None


def test_buy_and_hold_benchmark_comparison_and_alignment(tmp_path: Path) -> None:
    """Verify aligned Buy-and-Hold benchmark comparison on V11BaselineStrategy."""
    alt_closes = [100.0 + (2.0 if i % 3 != 0 else -1.0) + i * 0.2 for i in range(59)] + [
        125.0,
        130.0,
        132.0,
    ]
    candles: list[Candle] = []
    for idx, cl in enumerate(alt_closes):
        op_time = _EPOCH + timedelta(hours=idx)
        cl_time = op_time + timedelta(hours=1)
        op = alt_closes[idx - 1] if idx > 0 else cl
        vol = 250.0 if idx == 59 else 100.0
        candles.append(
            Candle(
                exchange_id="binance",
                market_type="spot",
                symbol="BTC/USDT",
                timeframe="1h",
                open_time=op_time,
                close_time=cl_time,
                open=op,
                high=max(op, cl) + 1.0,
                low=max(0.01, min(op, cl) - 1.0),
                close=cl,
                base_volume=vol,
                is_closed=True,
            )
        )

    _, _, ctx = commit_and_build_context(tmp_path, candles)
    strat = V11BaselineStrategy()
    cfg = SimulationConfig(initial_cash=10_000.0, fee_rate=0.001, slippage_rate=0.001)
    strat_report = SimulationEngine.run(candles, ctx, strat, cfg)

    comparison = BuyAndHoldBenchmark.compare(
        strat_report,
        candles,
        ctx,
        cfg,
        align_to_strategy_start=True,
        strategy_minimum_history_candles=strat.minimum_history_candles,
    )
    assert comparison.aligned_start_index == 59
    assert math.isclose(
        comparison.excess_total_return,
        comparison.strategy_metrics.total_return - comparison.benchmark_metrics.total_return,
        rel_tol=1e-12,
    )
    # Both entered at bar 59 -> bar 60 open and held through bar 61 close!
    assert math.isclose(comparison.excess_total_return, 0.0, abs_tol=1e-9)
    assert comparison.strategy_metrics.open_position_count == 1
    assert any("open spot position" in w for w in comparison.strategy_metrics.validity_warnings)


def test_metrics_short_window_cagr_none_and_all_winning_profit_factor_none(tmp_path: Path) -> None:
    """Verify <7d CAGR returns None, single-bar returns None ratios, and 0-loss profit_factor is None."""
    candles = _make_candles([100.0, 100.0, 120.0, 120.0])
    _, _, ctx = commit_and_build_context(tmp_path, candles)
    strat = _ScriptedStrategy({1: ResearchSignal.LONG, 3: ResearchSignal.FLAT})
    report = SimulationEngine.run(candles, ctx, strat, SimulationConfig(initial_cash=10_000.0))
    metrics = MetricsCalculator.compute(report)

    assert metrics.trade_count == 1
    assert metrics.winning_trades == 1
    assert metrics.losing_trades == 0
    assert metrics.win_rate == 1.0
    assert metrics.profit_factor is None
    assert metrics.cagr is None
    assert any("too short for annualization" in w for w in metrics.validity_warnings)
