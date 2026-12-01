"""Unit tests for causal V11ExitOverlayStrategy round-trip exits and causality."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from open_quant_intelligence.domain.candle import Candle
from open_quant_intelligence.metrics import MetricsCalculator
from open_quant_intelligence.simulation import SimulationConfig, SimulationEngine
from open_quant_intelligence.strategy import (
    ResearchSignal,
    StrategyEvaluator,
    V11BaselineConfig,
    V11BaselineStrategy,
    V11ExitOverlayConfig,
    V11ExitOverlayStrategy,
)
from tests.unit.strategy._catalog_helpers import commit_and_build_context

_EPOCH = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)


def _make_roundtrip_candles(count: int = 120) -> list[Candle]:
    candles: list[Candle] = []
    for idx in range(count):
        op_time = _EPOCH + timedelta(hours=idx)
        cl_time = op_time + timedelta(hours=1)
        if idx < 64:
            base = 100.0 + (2.0 if idx % 2 == 0 else -1.2) + idx * 0.15
        elif idx == 64:
            prior_high = max(c.high for c in candles[-20:])
            base = prior_high + 1.2
        elif idx < 76:
            # Post-entry rally triggers take_profit_pct
            base = candles[-1].close + 1.5
        else:
            base = candles[-1].close - 0.3
        op = candles[-1].close if candles else base
        high_px = max(op, base) + (0.2 if idx < 64 else 1.0)
        low_px = max(0.01, min(op, base) - 0.5)
        vol = 300.0 if idx == 64 else 100.0
        candles.append(
            Candle(
                exchange_id="binance",
                market_type="spot",
                symbol="BTC/USDT",
                timeframe="1h",
                open_time=op_time,
                close_time=cl_time,
                open=op,
                high=high_px,
                low=low_px,
                close=base,
                base_volume=vol,
                is_closed=True,
            )
        )
    return candles


def test_exit_overlay_config_validation() -> None:
    with pytest.raises(ValueError, match="stop_loss_pct"):
        V11ExitOverlayConfig(stop_loss_pct=1.0)
    with pytest.raises(ValueError, match="take_profit_pct"):
        V11ExitOverlayConfig(take_profit_pct=-0.1)
    with pytest.raises(ValueError, match="max_holding_bars"):
        V11ExitOverlayConfig(max_holding_bars=-1)


def test_exit_overlay_produces_round_trip_trades_and_metrics(tmp_path: Path) -> None:
    candles = _make_roundtrip_candles(120)
    _, _, ctx = commit_and_build_context(tmp_path, candles)

    strat = V11ExitOverlayStrategy(
        V11ExitOverlayConfig(
            volume_multiple=2.0,
            breakout_lookback=20,
            stop_loss_pct=0.03,
            take_profit_pct=0.05,
            max_holding_bars=24,
        )
    )
    sim = SimulationEngine.run(
        candles,
        ctx,
        strat,
        SimulationConfig(initial_cash=10_000.0, fee_rate=0.001, slippage_rate=0.001),
    )
    assert len(sim.closed_trades) >= 1
    metrics = MetricsCalculator.compute(sim)
    assert metrics.trade_count >= 1
    assert metrics.win_rate is not None


def test_exit_overlay_causality_and_first_entry_parity(tmp_path: Path) -> None:
    candles = _make_roundtrip_candles(120)
    _, _, ctx = commit_and_build_context(tmp_path, candles)

    base = V11BaselineStrategy(V11BaselineConfig(volume_multiple=2.0, breakout_lookback=20))
    overlay = V11ExitOverlayStrategy(
        V11ExitOverlayConfig(
            volume_multiple=2.0,
            breakout_lookback=20,
            stop_loss_pct=0.0,
            take_profit_pct=0.0,
            max_holding_bars=0,
        )
    )

    snap_a = StrategyEvaluator.verify_snapshot(candles, ctx)
    d_base = StrategyEvaluator._evaluate_at_verified(64, snap_a, base)
    d_overlay = StrategyEvaluator._evaluate_at_verified(64, snap_a, overlay)
    assert d_base.signal == ResearchSignal.LONG
    assert d_overlay.signal == ResearchSignal.LONG

    # Mutating future candles (> 64) does not affect decision at bar 64
    mutated = list(candles)
    mutated[80] = Candle(
        exchange_id="binance",
        market_type="spot",
        symbol="BTC/USDT",
        timeframe="1h",
        open_time=mutated[80].open_time,
        close_time=mutated[80].close_time,
        open=10.0,
        high=11.0,
        low=9.0,
        close=10.0,
        base_volume=1.0,
        is_closed=True,
    )
    _, _, ctx_mut = commit_and_build_context(tmp_path / "mutated", mutated)
    snap_b = StrategyEvaluator.verify_snapshot(mutated, ctx_mut)
    d_overlay_mut = StrategyEvaluator._evaluate_at_verified(64, snap_b, overlay)
    assert d_overlay_mut.signal == d_overlay.signal
    assert d_overlay_mut.decision_time == d_overlay.decision_time


def _make_controlled_signal_candles(
    *,
    post_entry_closes: list[float],
    post_entry_highs: list[float] | None = None,
    post_entry_lows: list[float] | None = None,
    post_entry_vols: list[float] | None = None,
) -> list[Candle]:
    """Build 65 warmup+breakout candles (LONG at bar 64 -> fill bar 65 open), then custom post-entry bars."""
    candles = _make_roundtrip_candles(65)
    for offset, close_px in enumerate(post_entry_closes):
        idx = 65 + offset
        op_time = _EPOCH + timedelta(hours=idx)
        cl_time = op_time + timedelta(hours=1)
        op_px = candles[-1].close
        hi_px = post_entry_highs[offset] if post_entry_highs else max(op_px, close_px) + 0.5
        lo_px = post_entry_lows[offset] if post_entry_lows else max(0.01, min(op_px, close_px) - 0.5)
        vol = post_entry_vols[offset] if post_entry_vols else 100.0
        candles.append(
            Candle(
                exchange_id="binance",
                market_type="spot",
                symbol="BTC/USDT",
                timeframe="1h",
                open_time=op_time,
                close_time=cl_time,
                open=op_px,
                high=hi_px,
                low=lo_px,
                close=close_px,
                base_volume=vol,
                is_closed=True,
            )
        )
    return candles


def test_exit_overlay_intrabar_wicks_gap_through_and_exact_thresholds(tmp_path: Path) -> None:
    """Verify close-only signal limitation on intrabar SL/TP wicks, gap-through, and exact equality."""
    # Fill at bar 65 open = candles[64].close; keep bar 65 neutral, then test bar 66
    seed = _make_roundtrip_candles(65)
    entry_px = seed[-1].close

    # 1. Both SL and TP touched intrabar by wicks while close stays flat -> HOLD (close-only limitation)
    wick_candles = _make_controlled_signal_candles(
        post_entry_closes=[entry_px, entry_px],
        post_entry_highs=[entry_px + 0.5, entry_px * 1.15],
        post_entry_lows=[entry_px - 0.5, entry_px * 0.85],
    )
    _, _, ctx_w = commit_and_build_context(tmp_path / "wick", wick_candles)
    strat = V11ExitOverlayStrategy(V11ExitOverlayConfig(stop_loss_pct=0.03, take_profit_pct=0.06, max_holding_bars=10))
    snap_w = StrategyEvaluator.verify_snapshot(wick_candles, ctx_w)
    d_wick = StrategyEvaluator._evaluate_at_verified(66, snap_w, strat)
    assert d_wick.signal == ResearchSignal.HOLD

    # 2. Price gaps far below stop_loss_pct -> STOP_LOSS triggers at bar close and fills at T+1 open
    gap_sl_candles = _make_controlled_signal_candles(
        post_entry_closes=[entry_px, entry_px * 0.80, entry_px * 0.78],
    )
    _, _, ctx_sl = commit_and_build_context(tmp_path / "gap_sl", gap_sl_candles)
    sim_sl = SimulationEngine.run(
        gap_sl_candles,
        ctx_sl,
        strat,
        SimulationConfig(initial_cash=10_000.0, fee_rate=0.001, slippage_rate=0.001),
    )
    assert len(sim_sl.closed_trades) == 1
    assert len(sim_sl.fills) == 2
    assert all(f.fee_paid > 0.0 and f.slippage_cost > 0.0 for f in sim_sl.fills)
    t_sl = sim_sl.closed_trades[0]
    assert t_sl.entry_time == gap_sl_candles[65].open_time
    assert t_sl.exit_time == gap_sl_candles[67].open_time
    assert t_sl.total_fees > 0.0
    assert t_sl.net_pnl == pytest.approx(t_sl.gross_pnl - t_sl.total_fees)

    # 3. Price gaps far above take_profit_pct -> TAKE_PROFIT triggers
    gap_tp_candles = _make_controlled_signal_candles(
        post_entry_closes=[entry_px, entry_px * 1.25, entry_px * 1.26],
    )
    _, _, ctx_tp = commit_and_build_context(tmp_path / "gap_tp", gap_tp_candles)
    snap_tp = StrategyEvaluator.verify_snapshot(gap_tp_candles, ctx_tp)
    d_tp = StrategyEvaluator._evaluate_at_verified(66, snap_tp, strat)
    assert d_tp.signal == ResearchSignal.FLAT
    assert d_tp.metadata["exit_reason"] == "TAKE_PROFIT"

    # 4. Exact threshold equality (unrealized_ret == -stop_loss_pct and == +take_profit_pct)
    exact_sl_close = entry_px * (1.0 - 0.25)
    exact_tp_close = entry_px * (1.0 + 0.50)
    exact_candles_sl = _make_controlled_signal_candles(post_entry_closes=[entry_px, exact_sl_close])
    exact_candles_tp = _make_controlled_signal_candles(post_entry_closes=[entry_px, exact_tp_close])
    _, _, ctx_esl = commit_and_build_context(tmp_path / "esl", exact_candles_sl)
    _, _, ctx_etp = commit_and_build_context(tmp_path / "etp", exact_candles_tp)
    strat_exact = V11ExitOverlayStrategy(
        V11ExitOverlayConfig(stop_loss_pct=0.25, take_profit_pct=0.50, max_holding_bars=20)
    )
    d_esl = StrategyEvaluator._evaluate_at_verified(
        66, StrategyEvaluator.verify_snapshot(exact_candles_sl, ctx_esl), strat_exact
    )
    d_etp = StrategyEvaluator._evaluate_at_verified(
        66, StrategyEvaluator.verify_snapshot(exact_candles_tp, ctx_etp), strat_exact
    )
    assert d_esl.signal == ResearchSignal.FLAT and d_esl.metadata["exit_reason"] == "STOP_LOSS"
    assert d_etp.signal == ResearchSignal.FLAT and d_etp.metadata["exit_reason"] == "TAKE_PROFIT"


def test_exit_overlay_max_bars_no_prior_long_repeated_long_and_reentry(tmp_path: Path) -> None:
    """Verify max_holding_bars boundary, no-prior-LONG HOLD, repeated LONG suppression, and FLAT re-entry."""
    seed = _make_roundtrip_candles(65)
    entry_px = seed[-1].close
    # No prior LONG before bar 64 -> bar 63 emits HOLD with in_position=False
    pre_candles = _make_roundtrip_candles(65)
    _, _, ctx_pre = commit_and_build_context(tmp_path / "pre", pre_candles)
    strat_hold = V11ExitOverlayStrategy(
        V11ExitOverlayConfig(stop_loss_pct=0.5, take_profit_pct=0.5, max_holding_bars=3)
    )
    snap_pre = StrategyEvaluator.verify_snapshot(pre_candles, ctx_pre)
    d_no_long = StrategyEvaluator._evaluate_at_verified(63, snap_pre, strat_hold)
    assert d_no_long.signal == ResearchSignal.HOLD
    assert d_no_long.metadata["in_position"] is False

    # Post-entry: bar 65 (held=1, vol=300+breakout would fire LONG if flat -> must HOLD),
    # bar 66 (held=2 -> HOLD), bar 67 (held=3 == max_holding_bars -> FLAT),
    # bar 68..69 flat -> bar 69 new breakout -> LONG re-entry!
    post_closes = [
        entry_px + 0.8,  # bar 65: held=1, repeated breakout+volume must NOT emit LONG
        entry_px + 0.9,  # bar 66: held=2 (<3) -> HOLD
        entry_px + 1.0,  # bar 67: held=3 (==3) -> FLAT MAX_HOLDING_BARS
        entry_px + 0.5,  # bar 68: flat cooldown
        entry_px + 3.0,  # bar 69: new breakout+volume -> LONG re-entry
        entry_px + 3.1,  # bar 70: fill bar
    ]
    post_vols = [320.0, 100.0, 100.0, 100.0, 350.0, 100.0]
    seq_candles = _make_controlled_signal_candles(post_entry_closes=post_closes, post_entry_vols=post_vols)
    _, _, ctx_seq = commit_and_build_context(tmp_path / "seq", seq_candles)
    snap_seq = StrategyEvaluator.verify_snapshot(seq_candles, ctx_seq)

    d65 = StrategyEvaluator._evaluate_at_verified(65, snap_seq, strat_hold)
    d66 = StrategyEvaluator._evaluate_at_verified(66, snap_seq, strat_hold)
    d67 = StrategyEvaluator._evaluate_at_verified(67, snap_seq, strat_hold)
    d69 = StrategyEvaluator._evaluate_at_verified(69, snap_seq, strat_hold)

    assert d65.signal == ResearchSignal.HOLD
    assert d66.signal == ResearchSignal.HOLD
    assert d67.signal == ResearchSignal.FLAT and d67.metadata["exit_reason"] == "MAX_HOLDING_BARS"
    assert d69.signal == ResearchSignal.LONG
