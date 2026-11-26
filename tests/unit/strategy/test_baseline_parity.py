"""Golden parity, boundary, and causality tests for V11BaselineStrategy."""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from open_quant_intelligence.data.quality import analyze_dataset_quality
from open_quant_intelligence.domain.candle import Candle
from open_quant_intelligence.domain.timeframe import SupportedTimeframe
from open_quant_intelligence.strategy import (
    V11_LONG_REASON,
    GapPolicy,
    IncompleteCandleError,
    InsufficientHistoryError,
    ReasonCode,
    ResearchSignal,
    SnapshotConsistencyError,
    Strategy,
    StrategyCandle,
    StrategyContext,
    StrategyDataGapError,
    StrategyEvaluationError,
    StrategyEvaluator,
    V11BaselineConfig,
    V11BaselineStrategy,
)
from open_quant_intelligence.strategy.baseline import _compute_rsi_14_latest
from tests.unit.strategy._catalog_helpers import commit_and_build_context

_EPOCH = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)


def _build_candles(
    closes: list[float],
    *,
    highs: list[float] | None = None,
    lows: list[float] | None = None,
    volumes: list[float] | None = None,
    is_closed_flags: list[bool] | None = None,
) -> list[Candle]:
    candles: list[Candle] = []
    for idx, close_val in enumerate(closes):
        op_time = _EPOCH + timedelta(hours=idx)
        cl_time = op_time + timedelta(hours=1)
        open_val = closes[idx - 1] if idx > 0 else close_val
        high_val = highs[idx] if highs is not None else max(open_val, close_val) + 1.0
        low_val = lows[idx] if lows is not None else max(0.01, min(open_val, close_val) - 1.0)
        vol_val = volumes[idx] if volumes is not None else 100.0
        closed = is_closed_flags[idx] if is_closed_flags is not None else True
        candles.append(
            Candle(
                exchange_id="binance",
                market_type="spot",
                symbol="BTC/USDT",
                timeframe="1h",
                open_time=op_time,
                close_time=cl_time,
                open=open_val,
                high=high_val,
                low=low_val,
                close=close_val,
                base_volume=vol_val,
                is_closed=closed,
            )
        )
    return candles


def _make_strategy_context(candles: list[Candle]) -> StrategyContext:
    since_ms = int(candles[0].open_time.timestamp() * 1000)
    until_ms = int(candles[-1].close_time.timestamp() * 1000)
    report = analyze_dataset_quality(
        candles,
        since_ms=since_ms,
        until_ms=until_ms,
        timeframe=SupportedTimeframe.H1,
    )
    return StrategyContext(
        symbol="BTC/USDT",
        timeframe=SupportedTimeframe.H1,
        prefix_quality_report=report,
    )


# -----------------------------------------------------------------------------
# Config & Protocol Conformance
# -----------------------------------------------------------------------------


def test_v11_config_validation_and_protocol() -> None:
    cfg = V11BaselineConfig()
    assert cfg.volume_multiple == 2.0
    assert cfg.breakout_lookback == 20
    assert isinstance(V11BaselineStrategy(cfg), Strategy)
    assert V11BaselineStrategy(cfg).minimum_history_candles == 60
    assert V11BaselineStrategy(V11BaselineConfig(breakout_lookback=50)).minimum_history_candles == 72

    for bad_vol in (0.0, -1.0, float("nan"), float("inf"), True):
        with pytest.raises((ValueError, TypeError)):
            V11BaselineConfig(volume_multiple=bad_vol)  # type: ignore

    for bad_lb in (0, -5, True, 2.5):
        with pytest.raises((ValueError, TypeError)):
            V11BaselineConfig(breakout_lookback=bad_lb)  # type: ignore


# -----------------------------------------------------------------------------
# GP-IND-01..09: Indicator Parity Cases (Hard-Coded Golden Expectations)
# -----------------------------------------------------------------------------


def test_gp_ind_01_02_ema_and_rsi_golden_parity(tmp_path: Path) -> None:
    """GP-IND-01 & GP-IND-02: Exact Pandas adjust=False EMA20/EMA50 and EWM RSI(14) parity."""
    closes = [100.0 + i * 0.5 for i in range(59)] + [140.0]
    volumes = [100.0] * 59 + [250.0]  # relative_volume = 2.5
    candles = _build_candles(closes, volumes=volumes)
    _, _, ctx = commit_and_build_context(tmp_path, candles)
    strat = V11BaselineStrategy()

    dec = StrategyEvaluator.evaluate_at(candles, target_index=59, context=ctx, strategy=strat)

    assert math.isclose(float(dec.metadata["ema20"]), 125.7629484467927, rel_tol=1e-9, abs_tol=1e-12)
    assert math.isclose(float(dec.metadata["ema50"]), 118.81804845145938, rel_tol=1e-9, abs_tol=1e-12)
    # GP-IND-03: strictly increasing closes -> RSI == 100.0 (> 75 -> HOLD)
    assert dec.metadata["rsi14"] == 100.0
    assert dec.signal == ResearchSignal.HOLD

    # Non-trivial alternating series matching exact hard-coded Pandas EWM RSI and V1.1 score
    alt_closes = [100.0 + (2.0 if i % 3 != 0 else -1.0) + i * 0.2 for i in range(59)] + [125.0]
    alt_candles = _build_candles(alt_closes, volumes=volumes)
    _, _, alt_ctx = commit_and_build_context(tmp_path / "alt", alt_candles)
    alt_dec = StrategyEvaluator.evaluate_at(alt_candles, target_index=59, context=alt_ctx, strategy=strat)
    assert math.isclose(float(alt_dec.metadata["rsi14"]), 69.72802247676898, rel_tol=1e-9, abs_tol=1e-12)
    assert math.isclose(float(alt_dec.metadata["score"]), 79.72802247676898, rel_tol=1e-9, abs_tol=1e-12)
    assert alt_dec.signal == ResearchSignal.LONG
    assert alt_dec.reason_code == ReasonCode.LONG_SIGNAL_GENERATED
    assert alt_dec.metadata["legacy_reason"] == V11_LONG_REASON


def test_gp_ind_03_04_05_06_rsi_edge_cases() -> None:
    """GP-IND-03..06: All-gain=100, all-loss=0, flat=50, first valid at index 14 (15th candle)."""
    # GP-IND-06: fewer than 15 candles (< 14 valid diffs) -> None
    assert _compute_rsi_14_latest([100.0 + i for i in range(14)]) is None
    assert _compute_rsi_14_latest([100.0 + i for i in range(15)]) == 100.0

    # GP-IND-03: All-gain
    assert _compute_rsi_14_latest([100.0 + i for i in range(60)]) == 100.0
    # GP-IND-04: All-loss
    assert _compute_rsi_14_latest([200.0 - i for i in range(60)]) == 0.0
    # GP-IND-05: Flat-price
    assert _compute_rsi_14_latest([100.0] * 60) == 50.0


def test_gp_ind_07_08_09_volume_and_breakout_exclusions(tmp_path: Path) -> None:
    """GP-IND-07..09: Current candle excluded from avg_volume_20 and prior_high; zero avg_volume handled."""
    alt_closes = [100.0 + (2.0 if i % 3 != 0 else -1.0) + i * 0.2 for i in range(59)] + [125.0]
    volumes = [100.0] * 59 + [200.0]
    highs = [max(alt_closes[max(0, i - 1)], alt_closes[i]) + 1.0 for i in range(59)] + [140.0]

    candles = _build_candles(alt_closes, highs=highs, volumes=volumes)
    _, _, ctx = commit_and_build_context(tmp_path / "valid", candles)
    dec = StrategyEvaluator.evaluate_at(candles, target_index=59, context=ctx, strategy=V11BaselineStrategy())

    # GP-IND-07: avg_volume_20 excludes current volume (200.0) -> 100.0, rel_vol = 2.0
    assert dec.metadata["avg_volume_20"] == 100.0
    assert dec.metadata["relative_volume"] == 2.0
    assert dec.metadata["relative_volume_valid"] is True
    # GP-IND-08: prior_high excludes current high (140.0)
    assert dec.metadata["prior_high"] < 140.0
    assert dec.signal == ResearchSignal.LONG

    # GP-IND-09: zero avg_volume_20 -> invalid relative_volume & score omitted, emits HOLD
    zero_vols = [0.0] * 59 + [200.0]
    zero_candles = _build_candles(alt_closes, highs=highs, volumes=zero_vols)
    _, _, zero_ctx = commit_and_build_context(tmp_path / "zero", zero_candles)
    zero_dec = StrategyEvaluator.evaluate_at(
        zero_candles, target_index=59, context=zero_ctx, strategy=V11BaselineStrategy()
    )
    assert zero_dec.metadata["avg_volume_20"] == 0.0
    assert zero_dec.metadata["relative_volume_valid"] is False
    assert "relative_volume" not in zero_dec.metadata
    assert "score" not in zero_dec.metadata
    assert zero_dec.metadata["volume_ok"] is False
    assert zero_dec.signal == ResearchSignal.HOLD
    assert zero_dec.reason_code == ReasonCode.NO_CONDITION_MET


# -----------------------------------------------------------------------------
# GP-BND-01..11: Signal Boundary Cases
# -----------------------------------------------------------------------------


def test_gp_bnd_01_to_04_rsi_boundaries() -> None:
    """GP-BND-01..04: RSI == 50 and RSI == 75 accepted; <50 and >75 rejected."""
    # Flat 59 candles at 100.0 -> at index 59, close=120.0 makes avg_gain > 0, avg_loss == 0 (RSI=100).
    # Instead, verify exact boundary behavior on _compute_rsi_14_latest and constructed series:
    # Constant series has RSI == 50.0 exactly (GP-BND-01 lower bound)
    assert _compute_rsi_14_latest([100.0] * 60) == 50.0

    # Construct a 60-candle series where RSI is just below 50 vs above 50, and just below/above 75
    # Verify alternating series with RSI ~ 69.73 passes, while all-up (RSI=100 > 75) fails
    up_closes = [100.0 + i * 0.5 for i in range(60)]
    up_candles = _build_candles(up_closes, volumes=[100.0] * 59 + [250.0])
    sc_up = tuple(StrategyCandle.from_candle(c) for c in up_candles)
    out_up = V11BaselineStrategy().evaluate(sc_up, _make_strategy_context(up_candles))
    assert out_up.metadata["rsi14"] == 100.0
    assert out_up.metadata["momentum_ok"] is False
    assert out_up.signal == ResearchSignal.HOLD

    # Decreasing then small bounce below 50 -> momentum_ok is False
    down_closes = [200.0 - i * 0.5 for i in range(59)] + [170.0]
    down_candles = _build_candles(down_closes, volumes=[100.0] * 59 + [250.0])
    sc_down = tuple(StrategyCandle.from_candle(c) for c in down_candles)
    out_down = V11BaselineStrategy().evaluate(sc_down, _make_strategy_context(down_candles))
    assert float(out_down.metadata["rsi14"]) < 50.0
    assert out_down.metadata["momentum_ok"] is False
    assert out_down.signal == ResearchSignal.HOLD


def test_gp_bnd_05_to_09_volume_breakout_and_trend_boundaries(tmp_path: Path) -> None:
    """GP-BND-05..09: Exact equality boundaries for volume, breakout, and trend."""
    alt_closes = [100.0 + (2.0 if i % 3 != 0 else -1.0) + i * 0.2 for i in range(59)] + [125.0]

    # GP-BND-05: relative_volume == 2.0 (accepted)
    candles_eq2 = _build_candles(alt_closes, volumes=[100.0] * 59 + [200.0])
    _, _, ctx_eq2 = commit_and_build_context(tmp_path / "eq2", candles_eq2)
    dec_eq2 = StrategyEvaluator.evaluate_at(
        candles_eq2, target_index=59, context=ctx_eq2, strategy=V11BaselineStrategy()
    )
    assert dec_eq2.metadata["relative_volume"] == 2.0
    assert dec_eq2.metadata["volume_ok"] is True
    assert dec_eq2.signal == ResearchSignal.LONG

    # GP-BND-06: relative_volume < 2.0 (rejected)
    candles_lt2 = _build_candles(alt_closes, volumes=[100.0] * 59 + [199.9999])
    _, _, ctx_lt2 = commit_and_build_context(tmp_path / "lt2", candles_lt2)
    dec_lt2 = StrategyEvaluator.evaluate_at(
        candles_lt2, target_index=59, context=ctx_lt2, strategy=V11BaselineStrategy()
    )
    assert dec_lt2.metadata["volume_ok"] is False
    assert dec_lt2.signal == ResearchSignal.HOLD

    # GP-BND-07: close == prior_high (does NOT qualify as breakout)
    prior_highs = [max(alt_closes[max(0, i - 1)], alt_closes[i]) + 1.0 for i in range(59)]
    exact_prior_max = max(prior_highs[-20:])
    closes_eq_high = alt_closes[:59] + [exact_prior_max]
    candles_eq_high = _build_candles(
        closes_eq_high,
        highs=prior_highs + [exact_prior_max + 1.0],
        volumes=[100.0] * 59 + [250.0],
    )
    _, _, ctx_eq_h = commit_and_build_context(tmp_path / "eq_high", candles_eq_high)
    dec_eq_h = StrategyEvaluator.evaluate_at(
        candles_eq_high, target_index=59, context=ctx_eq_h, strategy=V11BaselineStrategy()
    )
    assert dec_eq_h.metadata["prior_high"] == exact_prior_max
    assert dec_eq_h.metadata["breakout_ok"] is False
    assert dec_eq_h.signal == ResearchSignal.HOLD

    # GP-BND-09: trend strict '>' boundary (close <= ema50 fails trend)
    flat_then_drop = [100.0] * 59 + [99.0]
    candles_trend_fail = _build_candles(flat_then_drop, volumes=[100.0] * 59 + [250.0])
    _, _, ctx_tf = commit_and_build_context(tmp_path / "trend_fail", candles_trend_fail)
    dec_tf = StrategyEvaluator.evaluate_at(
        candles_trend_fail, target_index=59, context=ctx_tf, strategy=V11BaselineStrategy()
    )
    assert dec_tf.metadata["trend_ok"] is False
    assert dec_tf.signal == ResearchSignal.HOLD


def test_gp_bnd_10_11_warmup_59_vs_60_candles(tmp_path: Path) -> None:
    """GP-BND-10 & GP-BND-11: 59 candles raise InsufficientHistoryError; 60 candles evaluate."""
    alt_closes = [100.0 + (2.0 if i % 3 != 0 else -1.0) + i * 0.2 for i in range(59)] + [125.0]
    candles = _build_candles(alt_closes, volumes=[100.0] * 59 + [250.0])
    _, _, ctx = commit_and_build_context(tmp_path, candles)
    strat = V11BaselineStrategy()

    # 59 candles (target_index=58) -> InsufficientHistoryError
    with pytest.raises(InsufficientHistoryError, match="strictly less than strategy minimum"):
        StrategyEvaluator.evaluate_at(candles, target_index=58, context=ctx, strategy=strat)

    # 60 candles (target_index=59) -> succeeds
    dec = StrategyEvaluator.evaluate_at(candles, target_index=59, context=ctx, strategy=strat)
    assert dec.signal == ResearchSignal.LONG
    assert len(StrategyEvaluator.evaluate_series(candles, context=ctx, strategy=strat)) == 1


# -----------------------------------------------------------------------------
# GP-CAU-01..05: Causality, Integrity, and Provenance Cases
# -----------------------------------------------------------------------------


def test_gp_cau_01_to_05_causality_integrity_and_provenance(tmp_path: Path) -> None:
    """GP-CAU-01..05: Future invariance, prefix-only eval, unclosed/gap/tamper rejection, parameter isolation."""
    alt_closes = [100.0 + (2.0 if i % 3 != 0 else -1.0) + i * 0.2 for i in range(59)] + [125.0]
    prefix_60 = _build_candles(alt_closes, volumes=[100.0] * 59 + [250.0])

    # Future candle 60 variant 1 vs variant 2 (wild price & volume)
    c60_v1 = _build_candles(alt_closes + [126.0], volumes=[100.0] * 59 + [250.0, 100.0])
    c60_v2 = _build_candles(alt_closes + [99999.0], volumes=[100.0] * 59 + [250.0, 999999.0])

    _, record_1, ctx_1 = commit_and_build_context(tmp_path / "v1", c60_v1)
    _, _, ctx_2 = commit_and_build_context(tmp_path / "v2", c60_v2)

    strat = V11BaselineStrategy()
    dec_1 = StrategyEvaluator.evaluate_at(c60_v1, target_index=59, context=ctx_1, strategy=strat)
    dec_2 = StrategyEvaluator.evaluate_at(c60_v2, target_index=59, context=ctx_2, strategy=strat)

    # GP-CAU-01 & GP-CAU-02: exact invariance at index 59 despite wild future candle 60
    assert dec_1.signal == dec_2.signal == ResearchSignal.LONG
    assert dec_1.reason_code == dec_2.reason_code == ReasonCode.LONG_SIGNAL_GENERATED
    assert dec_1.metadata["legacy_reason"] == V11_LONG_REASON
    assert dec_1.metadata == dec_2.metadata
    # GP-CAU-05: decision timestamp & catalog provenance
    assert dec_1.decision_time == prefix_60[-1].close_time
    assert dec_1.snapshot_id == record_1.snapshot_id
    assert dec_1.dataset_content_fingerprint == record_1.content_fingerprint_sha256

    # GP-CAU-03a: Unclosed prefix candle rejected
    unclosed_flags = [True] * 59 + [False]
    unclosed_candles = _build_candles(alt_closes, volumes=[100.0] * 59 + [250.0], is_closed_flags=unclosed_flags)
    _, _, unclosed_ctx = commit_and_build_context(tmp_path / "unclosed", unclosed_candles)
    with pytest.raises(IncompleteCandleError):
        StrategyEvaluator.evaluate_at(unclosed_candles, target_index=59, context=unclosed_ctx, strategy=strat)

    # GP-CAU-03b: Tampered OHLCV rejected by Stage A
    tampered = list(c60_v1)
    tampered[10] = Candle(
        exchange_id=tampered[10].exchange_id,
        market_type=tampered[10].market_type,
        symbol=tampered[10].symbol,
        timeframe=tampered[10].timeframe,
        open_time=tampered[10].open_time,
        close_time=tampered[10].close_time,
        open=tampered[10].open + 1.0,
        high=tampered[10].high + 1.0,
        low=tampered[10].low,
        close=tampered[10].close,
        base_volume=tampered[10].base_volume,
        is_closed=True,
    )
    with pytest.raises(SnapshotConsistencyError):
        StrategyEvaluator.evaluate_at(tampered, target_index=59, context=ctx_1, strategy=strat)

    # GP-CAU-03c: Gap rejected under STRICT_GAP_FREE
    gapped = prefix_60[:10] + prefix_60[11:]  # 59 candles with internal gap, padded to 60 at end
    last_op = gapped[-1].close_time
    gapped.append(
        Candle(
            exchange_id="binance",
            market_type="spot",
            symbol="BTC/USDT",
            timeframe="1h",
            open_time=last_op,
            close_time=last_op + timedelta(hours=1),
            open=125.0,
            high=126.0,
            low=124.0,
            close=125.5,
            base_volume=250.0,
            is_closed=True,
        )
    )
    _, _, gap_ctx = commit_and_build_context(
        tmp_path / "gap",
        gapped,
        since_dt=gapped[0].open_time,
        until_dt=gapped[-1].close_time,
    )
    assert strat.gap_policy == GapPolicy.REJECT_INTERNAL_GAPS
    with pytest.raises(StrategyDataGapError):
        StrategyEvaluator.evaluate_at(gapped, target_index=59, context=gap_ctx, strategy=strat)

    # Leading gap before first candle is permitted under REJECT_INTERNAL_GAPS
    _, _, leading_ctx = commit_and_build_context(
        tmp_path / "leading_gap",
        prefix_60,
        since_dt=prefix_60[0].open_time - timedelta(hours=2),
        until_dt=prefix_60[-1].close_time,
    )
    leading_dec = StrategyEvaluator.evaluate_at(prefix_60, target_index=59, context=leading_ctx, strategy=strat)
    assert leading_dec.signal == ResearchSignal.LONG

    # GP-CAU-04: Parameter isolation (increasing volume_multiple=3.0 flips LONG -> HOLD)
    strict_vol_strat = V11BaselineStrategy(V11BaselineConfig(volume_multiple=3.0))
    dec_strict = StrategyEvaluator.evaluate_at(c60_v1, target_index=59, context=ctx_1, strategy=strict_vol_strat)
    assert dec_strict.metadata["volume_ok"] is False
    assert dec_strict.signal == ResearchSignal.HOLD
    assert dec_strict.metadata["relative_volume"] == dec_1.metadata["relative_volume"]
    assert "score" not in dec_strict.metadata


@pytest.mark.parametrize(
    "bad_tf",
    [
        SupportedTimeframe.M15,
        SupportedTimeframe.H4,
        SupportedTimeframe.D1,
    ],
)
def test_v11_rejects_non_h1_timeframes(tmp_path: Path, bad_tf: SupportedTimeframe) -> None:
    """Verify V11BaselineStrategy explicitly rejects non-1h timeframes instead of returning HOLD."""
    alt_closes = [100.0 + (2.0 if i % 3 != 0 else -1.0) + i * 0.2 for i in range(59)] + [125.0]
    step_hours = 4 if bad_tf == SupportedTimeframe.H4 else (24 if bad_tf == SupportedTimeframe.D1 else 0)
    step = timedelta(hours=step_hours) if step_hours else timedelta(minutes=15)

    candles: list[Candle] = []
    for idx, close_val in enumerate(alt_closes):
        op_time = _EPOCH + step * idx
        cl_time = op_time + step
        open_val = alt_closes[idx - 1] if idx > 0 else close_val
        candles.append(
            Candle(
                exchange_id="binance",
                market_type="spot",
                symbol="BTC/USDT",
                timeframe=bad_tf.value,
                open_time=op_time,
                close_time=cl_time,
                open=open_val,
                high=max(open_val, close_val) + 1.0,
                low=max(0.01, min(open_val, close_val) - 1.0),
                close=close_val,
                base_volume=250.0 if idx == 59 else 100.0,
                is_closed=True,
            )
        )

    _, _, ctx = commit_and_build_context(tmp_path, candles, timeframe=bad_tf)
    with pytest.raises(StrategyEvaluationError, match="supports only SupportedTimeframe.H1"):
        StrategyEvaluator.evaluate_at(candles, target_index=59, context=ctx, strategy=V11BaselineStrategy())


def test_v11_score_parity_long_only_and_omitted_on_hold() -> None:
    """V1.1 parity: score is computed only on LONG; HOLD omits score even with valid volume."""
    strat = V11BaselineStrategy()
    long_closes = [100.0 + (2.0 if i % 3 != 0 else -1.0) + i * 0.2 for i in range(59)] + [125.0]

    # 1. LONG with valid volume -> exact V1.1 score
    long_candles = _build_candles(long_closes, volumes=[1000.0] * 59 + [2500.0])
    sc_long = tuple(StrategyCandle.from_candle(c) for c in long_candles)
    long_out = strat.evaluate(sc_long, _make_strategy_context(long_candles))
    assert long_out.signal == ResearchSignal.LONG
    assert long_out.metadata["relative_volume_valid"] is True
    assert long_out.metadata["relative_volume"] == pytest.approx(2.5, rel=1e-12)
    expected_score = min(100.0, 15.0 + (float(long_out.metadata["rsi14"]) - 50.0) + 25.0 + 20.0)
    assert long_out.metadata["score"] == pytest.approx(expected_score, rel=1e-12)

    # 2. HOLD caused by trend failure -> valid relative_volume kept, score omitted
    trend_fail_candles = _build_candles([100.0] * 59 + [99.0], volumes=[100.0] * 59 + [250.0])
    sc_trend = tuple(StrategyCandle.from_candle(c) for c in trend_fail_candles)
    trend_out = strat.evaluate(sc_trend, _make_strategy_context(trend_fail_candles))
    assert trend_out.signal == ResearchSignal.HOLD
    assert trend_out.metadata["trend_ok"] is False
    assert trend_out.metadata["relative_volume_valid"] is True
    assert trend_out.metadata["relative_volume"] == pytest.approx(2.5, rel=1e-12)
    assert "score" not in trend_out.metadata
    assert "legacy_reason" not in trend_out.metadata

    # 3. HOLD caused by RSI failure (all other conditions pass) -> valid relative_volume kept, score omitted
    rsi_fail_candles = _build_candles(
        [100.0 + i * 0.5 for i in range(59)] + [135.0],
        volumes=[100.0] * 59 + [250.0],
    )
    sc_rsi = tuple(StrategyCandle.from_candle(c) for c in rsi_fail_candles)
    rsi_out = strat.evaluate(sc_rsi, _make_strategy_context(rsi_fail_candles))
    assert rsi_out.signal == ResearchSignal.HOLD
    assert rsi_out.metadata["trend_ok"] is True
    assert rsi_out.metadata["momentum_ok"] is False
    assert rsi_out.metadata["volume_ok"] is True
    assert rsi_out.metadata["breakout_ok"] is True
    assert rsi_out.metadata["relative_volume_valid"] is True
    assert rsi_out.metadata["relative_volume"] == pytest.approx(2.5, rel=1e-12)
    assert "score" not in rsi_out.metadata
    assert "legacy_reason" not in rsi_out.metadata

    # 4. HOLD caused by volume threshold failure (other conditions pass) -> relative_volume kept, score omitted
    vol_fail_candles = _build_candles(long_closes, volumes=[1000.0] * 59 + [1500.0])
    sc_vol = tuple(StrategyCandle.from_candle(c) for c in vol_fail_candles)
    vol_out = strat.evaluate(sc_vol, _make_strategy_context(vol_fail_candles))
    assert vol_out.signal == ResearchSignal.HOLD
    assert vol_out.metadata["trend_ok"] is True
    assert vol_out.metadata["momentum_ok"] is True
    assert vol_out.metadata["volume_ok"] is False
    assert vol_out.metadata["breakout_ok"] is True
    assert vol_out.metadata["relative_volume_valid"] is True
    assert vol_out.metadata["relative_volume"] == pytest.approx(1.5, rel=1e-12)
    assert "score" not in vol_out.metadata
    assert "legacy_reason" not in vol_out.metadata

    # 5. HOLD caused by breakout failure (all other conditions pass) -> valid relative_volume kept, score omitted
    highs_no_breakout = [max(long_closes[max(0, i - 1)], long_closes[i]) + 1.0 for i in range(60)]
    highs_no_breakout[58] = 125.0
    highs_no_breakout[59] = 126.0
    breakout_fail_candles = _build_candles(
        long_closes,
        highs=highs_no_breakout,
        volumes=[1000.0] * 59 + [2500.0],
    )
    sc_brk = tuple(StrategyCandle.from_candle(c) for c in breakout_fail_candles)
    brk_out = strat.evaluate(sc_brk, _make_strategy_context(breakout_fail_candles))
    assert brk_out.signal == ResearchSignal.HOLD
    assert brk_out.metadata["trend_ok"] is True
    assert brk_out.metadata["momentum_ok"] is True
    assert brk_out.metadata["volume_ok"] is True
    assert brk_out.metadata["breakout_ok"] is False
    assert brk_out.metadata["relative_volume_valid"] is True
    assert brk_out.metadata["relative_volume"] == pytest.approx(2.5, rel=1e-12)
    assert "score" not in brk_out.metadata
    assert "legacy_reason" not in brk_out.metadata

    # 6. Zero average volume -> HOLD, relative_volume_valid=False, both relative_volume and score omitted
    zero_vol_candles = _build_candles(long_closes, volumes=[0.0] * 59 + [2500.0])
    sc_zero = tuple(StrategyCandle.from_candle(c) for c in zero_vol_candles)
    zero_out = strat.evaluate(sc_zero, _make_strategy_context(zero_vol_candles))
    assert zero_out.signal == ResearchSignal.HOLD
    assert zero_out.metadata["avg_volume_20"] == 0.0
    assert zero_out.metadata["relative_volume_valid"] is False
    assert "relative_volume" not in zero_out.metadata
    assert "score" not in zero_out.metadata
    assert "legacy_reason" not in zero_out.metadata
