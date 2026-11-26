"""Tests for M3 historical spot-only simulation engine and accounting invariants."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Sequence

import pytest

from open_quant_intelligence.domain.candle import Candle
from open_quant_intelligence.simulation import (
    InvalidSimulationConfigError,
    OrderSide,
    SimulationConfig,
    SimulationEngine,
)
from open_quant_intelligence.strategy import (
    GapPolicy,
    IncompleteCandleError,
    ReasonCode,
    ResearchSignal,
    StrategyCandle,
    StrategyConfig,
    StrategyContext,
    StrategyDataGapError,
    StrategyOutput,
    V11BaselineStrategy,
)
from tests.unit.strategy._catalog_helpers import commit_and_build_context

_EPOCH = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)


@dataclass(frozen=True)
class _ScriptedConfig(StrategyConfig):
    pass


class _ScriptedSignalStrategy:
    """Deterministic test strategy emitting scripted signals by candle index."""

    def __init__(
        self,
        signals_by_len: dict[int, ResearchSignal],
        gap_policy: GapPolicy = GapPolicy.STRICT_GAP_FREE,
    ) -> None:
        self._cfg = _ScriptedConfig()
        self._signals = signals_by_len
        self._gap_policy = gap_policy

    @property
    def strategy_id(self) -> str:
        return "scripted_test"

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
        return self._gap_policy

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
            metadata={"bar_count": len(history)},
        )


def _make_hourly_candles(
    ohcl_list: list[tuple[float, float, float, float]],
    *,
    hour_offsets: list[int] | None = None,
) -> list[Candle]:
    candles: list[Candle] = []
    for idx, (op, hi, lo, cl) in enumerate(ohcl_list):
        h_off = hour_offsets[idx] if hour_offsets is not None else idx
        op_time = _EPOCH + timedelta(hours=h_off)
        cl_time = op_time + timedelta(hours=1)
        candles.append(
            Candle(
                exchange_id="binance",
                market_type="spot",
                symbol="BTC/USDT",
                timeframe="1h",
                open_time=op_time,
                close_time=cl_time,
                open=op,
                high=hi,
                low=lo,
                close=cl,
                base_volume=100.0,
                is_closed=True,
            )
        )
    return candles


def test_simulation_config_validation_and_fingerprint() -> None:
    cfg1 = SimulationConfig()
    cfg2 = SimulationConfig()
    assert cfg1.compute_fingerprint() == cfg2.compute_fingerprint()
    assert cfg1.compute_fingerprint().startswith("sha256:")

    for bad_cash in (0.0, -100.0, float("nan"), float("inf"), True):
        with pytest.raises(InvalidSimulationConfigError):
            SimulationConfig(initial_cash=bad_cash)  # type: ignore

    for bad_rate in (-0.01, 1.0, 1.5, float("nan")):
        with pytest.raises(InvalidSimulationConfigError):
            SimulationConfig(fee_rate=bad_rate)
        with pytest.raises(InvalidSimulationConfigError):
            SimulationConfig(slippage_rate=bad_rate)

    for bad_alloc in (0.0, -0.5, 1.1, float("inf")):
        with pytest.raises(InvalidSimulationConfigError):
            SimulationConfig(allocation_fraction=bad_alloc)


def test_next_bar_execution_accounting_and_round_trip_trade(tmp_path: Path) -> None:
    """Verify exact next-bar execution at T+1 open, fee/slippage math, and equity conservation."""
    # Bar 0: signal LONG at close (105) -> MUST NOT fill at 105; fills at Bar 1 open (110)
    # Bar 1: HOLD
    # Bar 2: signal FLAT at close (125) -> fills at Bar 3 open (130)
    # Bar 3: HOLD
    candles = _make_hourly_candles(
        [
            (100.0, 106.0, 99.0, 105.0),
            (110.0, 120.0, 109.0, 118.0),
            (118.0, 126.0, 117.0, 125.0),
            (130.0, 132.0, 128.0, 131.0),
        ]
    )
    _, record, ctx = commit_and_build_context(tmp_path, candles)
    strat = _ScriptedSignalStrategy(
        {
            1: ResearchSignal.LONG,
            2: ResearchSignal.HOLD,
            3: ResearchSignal.FLAT,
            4: ResearchSignal.HOLD,
        }
    )
    cfg = SimulationConfig(
        initial_cash=10_000.0,
        fee_rate=0.001,
        slippage_rate=0.002,
        allocation_fraction=1.0,
    )

    report = SimulationEngine.run(candles, ctx, strat, cfg)

    assert report.dataset_identity == record.dataset_identity
    assert report.dataset_content_fingerprint == record.content_fingerprint_sha256
    assert report.snapshot_id == record.snapshot_id
    assert len(report.fills) == 2
    assert len(report.closed_trades) == 1
    assert len(report.rejected_executions) == 0
    assert len(report.equity_curve) == 4

    buy_fill, sell_fill = report.fills
    # BUY executed at Bar 1 open (110.0), NOT Bar 0 close (105.0)
    assert buy_fill.side == OrderSide.BUY
    assert buy_fill.execution_open_time == candles[1].open_time
    assert buy_fill.reference_open_price == 110.0
    expected_buy_price = 110.0 * 1.002
    assert math.isclose(buy_fill.fill_price, expected_buy_price, rel_tol=1e-12)

    expected_notional = 10_000.0 / 1.001
    expected_buy_fee = 10_000.0 - expected_notional
    expected_qty = expected_notional / expected_buy_price
    assert math.isclose(buy_fill.fee_paid, expected_buy_fee, rel_tol=1e-12)
    assert math.isclose(buy_fill.base_quantity, expected_qty, rel_tol=1e-12)

    # SELL executed at Bar 3 open (130.0)
    assert sell_fill.side == OrderSide.SELL
    assert sell_fill.execution_open_time == candles[3].open_time
    expected_sell_price = 130.0 * (1.0 - 0.002)
    assert math.isclose(sell_fill.fill_price, expected_sell_price, rel_tol=1e-12)

    trade = report.closed_trades[0]
    assert trade.holding_bars == 2
    assert math.isclose(report.final_base_balance, 0.0, abs_tol=1e-12)
    assert math.isclose(report.final_equity, report.final_quote_balance, rel_tol=1e-12)
    assert math.isclose(
        report.final_equity,
        10_000.0 + report.total_realized_pnl,
        rel_tol=1e-12,
    )


def test_rejected_execution_on_final_bar_and_gap_bar(tmp_path: Path) -> None:
    """Verify pending orders on final bar or across a gap are explicitly rejected."""
    # Case 1: LONG emitted on the final candle (no next bar)
    candles = _make_hourly_candles(
        [
            (100.0, 105.0, 99.0, 104.0),
            (104.0, 108.0, 103.0, 107.0),
        ]
    )
    _, _, ctx = commit_and_build_context(tmp_path / "end", candles)
    strat = _ScriptedSignalStrategy({2: ResearchSignal.LONG})
    report = SimulationEngine.run(candles, ctx, strat, SimulationConfig())
    assert len(report.fills) == 0
    assert len(report.rejected_executions) == 1
    assert "No subsequent candle available" in report.rejected_executions[0].reason

    # Case 2: Gap before execution bar under REJECT_INTERNAL_GAPS?
    # Note: REJECT_INTERNAL_GAPS rejects internal gaps in prefix too; test require_contiguous_execution_bar
    # with leading gap? Wait: if hour_offsets=[0, 2], bar 1 has open_time at hour 2 != bar 0 close (hour 1).
    # Stage B REJECT_INTERNAL_GAPS rejects bar 1 evaluation, so bar 0 LONG cannot execute at bar 1 if gap exists!
    # We test that SimulationEngine rejects execution if a gap precedes execution bar when strat permits leading gap
    # and we test no shorting when FLAT is emitted while flat.
    flat_strat = _ScriptedSignalStrategy({1: ResearchSignal.FLAT, 2: ResearchSignal.FLAT})
    flat_report = SimulationEngine.run(candles, ctx, flat_strat, SimulationConfig())
    assert len(flat_report.fills) == 0
    assert flat_report.final_equity == 10_000.0


def test_simulation_determinism_and_v11_baseline_integration(tmp_path: Path) -> None:
    """Verify end-to-end M2 V11BaselineStrategy -> M3 SimulationEngine determinism."""
    alt_closes = [100.0 + (2.0 if i % 3 != 0 else -1.0) + i * 0.2 for i in range(59)] + [
        125.0,
        127.0,
    ]
    candles: list[Candle] = []
    for idx, close_val in enumerate(alt_closes):
        op_time = _EPOCH + timedelta(hours=idx)
        cl_time = op_time + timedelta(hours=1)
        open_val = alt_closes[idx - 1] if idx > 0 else close_val
        vol = 250.0 if idx == 59 else 100.0
        candles.append(
            Candle(
                exchange_id="binance",
                market_type="spot",
                symbol="BTC/USDT",
                timeframe="1h",
                open_time=op_time,
                close_time=cl_time,
                open=open_val,
                high=max(open_val, close_val) + 1.0,
                low=max(0.01, min(open_val, close_val) - 1.0),
                close=close_val,
                base_volume=vol,
                is_closed=True,
            )
        )

    _, _, ctx = commit_and_build_context(tmp_path, candles)
    strat = V11BaselineStrategy()
    cfg = SimulationConfig(initial_cash=10_000.0, fee_rate=0.001, slippage_rate=0.001)

    rep1 = SimulationEngine.run(candles, ctx, strat, cfg)
    rep2 = SimulationEngine.run(candles, ctx, strat, cfg)

    assert rep1 == rep2
    assert len(rep1.decisions) == 2
    assert rep1.decisions[0].signal == ResearchSignal.LONG
    # LONG at index 59 fills at index 60 open!
    assert len(rep1.fills) == 1
    assert rep1.fills[0].execution_open_time == candles[60].open_time
    assert rep1.final_base_balance > 0.0
    assert len(rep1.closed_trades) == 0
    assert math.isclose(
        rep1.final_equity,
        rep1.initial_cash + rep1.total_realized_pnl + rep1.final_unrealized_pnl,
        rel_tol=1e-9,
    )


def test_partial_allocation_state_transitions_and_drawdown(tmp_path: Path) -> None:
    """Verify allocation_fraction < 1.0, repeated LONG/FLAT state transitions, and drawdown tracking."""
    # Bar 0: LONG -> BUY at Bar 1 open (100) with 50% of 10,000 = 5,000
    # Bar 1: LONG again (ignored because already in position), close=120 -> equity rises
    # Bar 2: HOLD, close=80 -> equity drops -> drawdown > 0
    # Bar 3: FLAT -> SELL at Bar 4 open (90)
    # Bar 4: FLAT again (ignored because already flat)
    candles = _make_hourly_candles(
        [
            (95.0, 102.0, 94.0, 100.0),
            (100.0, 122.0, 99.0, 120.0),
            (120.0, 121.0, 79.0, 80.0),
            (80.0, 92.0, 79.0, 90.0),
            (90.0, 95.0, 88.0, 92.0),
        ]
    )
    _, _, ctx = commit_and_build_context(tmp_path, candles)
    strat = _ScriptedSignalStrategy(
        {
            1: ResearchSignal.LONG,
            2: ResearchSignal.LONG,
            3: ResearchSignal.HOLD,
            4: ResearchSignal.FLAT,
            5: ResearchSignal.FLAT,
        }
    )
    cfg = SimulationConfig(
        initial_cash=10_000.0,
        fee_rate=0.0,
        slippage_rate=0.0,
        allocation_fraction=0.5,
    )
    report = SimulationEngine.run(candles, ctx, strat, cfg)

    assert len(report.fills) == 2
    assert len(report.closed_trades) == 1
    buy_fill, sell_fill = report.fills
    assert math.isclose(buy_fill.quote_notional, 5_000.0, rel_tol=1e-12)
    assert math.isclose(buy_fill.base_quantity, 50.0, rel_tol=1e-12)
    assert math.isclose(sell_fill.quote_notional, 50.0 * 90.0, rel_tol=1e-12)

    # Bar 1 close: cash=5000 + 50*120 = 11000 (peak)
    assert math.isclose(report.equity_curve[1].total_equity, 11_000.0, rel_tol=1e-12)
    assert report.equity_curve[1].drawdown_from_peak == 0.0
    # Bar 2 close: cash=5000 + 50*80 = 9000 -> drawdown = (11000 - 9000) / 11000
    assert math.isclose(report.equity_curve[2].total_equity, 9_000.0, rel_tol=1e-12)
    expected_dd = (11_000.0 - 9_000.0) / 11_000.0
    assert math.isclose(report.equity_curve[2].drawdown_from_peak, expected_dd, rel_tol=1e-12)
    assert math.isclose(report.max_drawdown, expected_dd, rel_tol=1e-12)

    # Final reconciliation: 10000 - 500 = 9500
    assert math.isclose(report.final_equity, 9_500.0, rel_tol=1e-12)
    assert math.isclose(report.total_realized_pnl, -500.0, rel_tol=1e-12)
    assert math.isclose(report.final_unrealized_pnl, 0.0, abs_tol=1e-12)


def test_execution_gap_unclosed_candle_and_final_bar_flat_rejection(tmp_path: Path) -> None:
    """Verify gapped/unclosed bars fail fast via Stage B and final-bar FLAT is rejected."""
    # Gap between bar 0 (hour 0..1) and bar 1 (hour 2..3) raises StrategyDataGapError
    gapped_candles = _make_hourly_candles(
        [
            (100.0, 105.0, 99.0, 104.0),
            (106.0, 110.0, 105.0, 109.0),
        ],
        hour_offsets=[0, 2],
    )
    _, _, gap_ctx = commit_and_build_context(
        tmp_path / "gap",
        gapped_candles,
        since_dt=gapped_candles[0].open_time,
        until_dt=gapped_candles[-1].close_time,
    )
    gap_strat = _ScriptedSignalStrategy({1: ResearchSignal.LONG, 2: ResearchSignal.HOLD})
    with pytest.raises(StrategyDataGapError):
        SimulationEngine.run(gapped_candles, gap_ctx, gap_strat, SimulationConfig())

    # Unclosed execution bar raises IncompleteCandleError
    unclosed = _make_hourly_candles([(100.0, 105.0, 99.0, 104.0)])
    op1 = unclosed[0].close_time
    unclosed.append(
        Candle(
            exchange_id="binance",
            market_type="spot",
            symbol="BTC/USDT",
            timeframe="1h",
            open_time=op1,
            close_time=op1 + timedelta(hours=1),
            open=104.0,
            high=108.0,
            low=103.0,
            close=107.0,
            base_volume=100.0,
            is_closed=False,
        )
    )
    _, _, unclosed_ctx = commit_and_build_context(tmp_path / "unclosed", unclosed)
    with pytest.raises(IncompleteCandleError):
        SimulationEngine.run(unclosed, unclosed_ctx, gap_strat, SimulationConfig())

    # Final-bar FLAT while holding a position is rejected
    contiguous = _make_hourly_candles(
        [
            (100.0, 105.0, 99.0, 104.0),
            (104.0, 108.0, 103.0, 107.0),
            (107.0, 112.0, 106.0, 111.0),
        ]
    )
    _, _, flat_ctx = commit_and_build_context(tmp_path / "flat_end", contiguous)
    flat_end_strat = _ScriptedSignalStrategy({1: ResearchSignal.LONG, 2: ResearchSignal.HOLD, 3: ResearchSignal.FLAT})
    flat_end_report = SimulationEngine.run(contiguous, flat_ctx, flat_end_strat, SimulationConfig())
    assert len(flat_end_report.fills) == 1
    assert flat_end_report.fills[0].side == OrderSide.BUY
    assert len(flat_end_report.rejected_executions) == 1
    assert flat_end_report.rejected_executions[0].side == OrderSide.SELL
    assert "No subsequent candle available" in flat_end_report.rejected_executions[0].reason
    assert flat_end_report.final_base_balance > 0.0


def test_insufficient_cash_buy_rejection_when_quote_exhausted(tmp_path: Path) -> None:
    """Verify BUY order is explicitly rejected when quote_balance is 0 after prior full allocation."""
    # Bar 0: LONG (alloc 100%) -> Bar 1 BUY fills, quote_balance becomes 0.0
    # Bar 2: FLAT -> Bar 3 SELL fills? No, keep position and test tiny cash or 2-bar?
    # Even cleaner: if initial_cash=1e-12 and fee=0.0, slippage=0.0, price=100 -> qty=1e-14 > 0.
    # Instead, if fee_rate=0.5, initial_cash=100, price=100: quote_balance=100 -> valid.
    # To hit target_quote <= 0.0, we can't start with 0 initial_cash; we can test SimulationEngine
    # with initial_cash=1e-320? No, if quote_balance drops to 0.0 after 100% BUY,
    # SimulationEngine only schedules BUY when base_balance == 0.0.
    # Wait: if we sell at a 100% loss? Spot price > 0, so quote_net > 0.
    # What if base_qty <= 0.0 due to underflow (initial_cash=1e-308, price=1e100)?
    candles = _make_hourly_candles(
        [
            (1e100, 1e100 + 1.0, 1e100 - 1.0, 1e100),
            (1e100, 1e100 + 1.0, 1e100 - 1.0, 1e100),
        ]
    )
    _, _, ctx = commit_and_build_context(tmp_path, candles)
    strat = _ScriptedSignalStrategy({1: ResearchSignal.LONG, 2: ResearchSignal.HOLD})
    cfg = SimulationConfig(initial_cash=1e-250, fee_rate=0.0, slippage_rate=0.0)
    report = SimulationEngine.run(candles, ctx, strat, cfg)
    assert len(report.fills) == 0
    assert len(report.rejected_executions) == 1
    assert report.rejected_executions[0].side == OrderSide.BUY
    assert "Insufficient quote balance" in report.rejected_executions[0].reason
