"""Unit tests for M6 causal market regime classification and performance attribution."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from open_quant_intelligence.domain.candle import Candle
from open_quant_intelligence.regimes import (
    RegimeAnalyzer,
    RegimeClassifier,
    RegimeConfig,
    TrendRegime,
)
from open_quant_intelligence.simulation import SimulationConfig, SimulationEngine
from open_quant_intelligence.strategy import V11BaselineStrategy
from tests.unit.strategy._catalog_helpers import commit_and_build_context

_EPOCH = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)


def _make_candles(closes: list[float]) -> list[Candle]:
    candles: list[Candle] = []
    for idx, cl in enumerate(closes):
        op_time = _EPOCH + timedelta(hours=idx)
        cl_time = op_time + timedelta(hours=1)
        op = closes[idx - 1] if idx > 0 else cl
        vol = 260.0 if idx == 59 else 100.0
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
    return candles


def test_regime_classifier_is_strictly_causal() -> None:
    """Regime states at prefix indices must be identical regardless of wild future candles."""
    base_closes = [100.0 + i * 0.5 for i in range(60)]
    c1 = _make_candles(base_closes + [130.5])
    c2 = _make_candles(base_closes + [10.0])

    cfg = RegimeConfig()
    s1 = RegimeClassifier.classify_series(c1, cfg)
    s2 = RegimeClassifier.classify_series(c2, cfg)

    assert len(s1) == 61
    assert s1[:60] == s2[:60]
    assert s1[59].trend_regime == TrendRegime.UPTREND


def test_regime_analyzer_attribution_and_ml_justification(tmp_path: Path) -> None:
    """Verify M6 attribution on M3 SimulationReport and explicit ML omission justification."""
    closes = [100.0 + (2.0 if i % 3 != 0 else -1.0) + i * 0.2 for i in range(59)] + [125.0, 128.0]
    candles = _make_candles(closes)
    _, _, ctx = commit_and_build_context(tmp_path, candles)
    report = SimulationEngine.run(
        candles,
        ctx,
        V11BaselineStrategy(),
        SimulationConfig(initial_cash=10_000.0),
    )

    analysis = RegimeAnalyzer.analyze(candles, report)
    assert analysis.dataset_identity == report.dataset_identity
    assert analysis.snapshot_id == report.snapshot_id
    assert analysis.ml_model_used is False
    assert "overfitting" in analysis.ml_justification_note
    assert sum(b.bar_count for b in analysis.breakdowns) == len(report.equity_curve)
