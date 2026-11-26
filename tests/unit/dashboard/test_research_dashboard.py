"""Unit and functional tests for M7 research dashboard integrating M0-M6."""

from __future__ import annotations

import json
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from open_quant_intelligence.dashboard import (
    DashboardServer,
    ResearchWorkbench,
    render_dashboard_html,
)
from open_quant_intelligence.domain.candle import Candle
from open_quant_intelligence.simulation import SimulationConfig
from open_quant_intelligence.strategy import V11BaselineConfig, V11BaselineStrategy
from open_quant_intelligence.validation import ValidationSplitConfig
from tests.unit.strategy._catalog_helpers import commit_and_build_context

_EPOCH = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)


def _make_candles(count: int) -> list[Candle]:
    candles: list[Candle] = []
    for idx in range(count):
        op_time = _EPOCH + timedelta(hours=idx)
        cl_time = op_time + timedelta(hours=1)
        close_val = 100.0 + (2.0 if idx % 3 != 0 else -1.0) + idx * 0.25
        op_val = candles[-1].close if candles else close_val
        vol = 260.0 if (idx >= 60 and idx % 25 == 0) else 100.0
        candles.append(
            Candle(
                exchange_id="binance",
                market_type="spot",
                symbol="BTC/USDT",
                timeframe="1h",
                open_time=op_time,
                close_time=cl_time,
                open=op_val,
                high=max(op_val, close_val) + 1.0,
                low=max(0.01, min(op_val, close_val) - 1.0),
                close=close_val,
                base_volume=vol,
                is_closed=True,
            )
        )
    return candles


def test_research_workbench_html_and_local_server(tmp_path: Path) -> None:
    """Verify full M0->M6 ResearchBundle assembly, HTML rendering, comparison, and HTTP server."""
    candles = _make_candles(180)
    catalog, record, ctx = commit_and_build_context(tmp_path, candles)

    datasets = ResearchWorkbench.list_datasets(catalog)
    assert len(datasets) == 1
    assert datasets[0].snapshot_id == record.snapshot_id
    assert datasets[0].gap_count == 0

    sim_cfg = SimulationConfig(initial_cash=10_000.0, fee_rate=0.001, slippage_rate=0.001)
    split_cfg = ValidationSplitConfig(
        holdout_fraction=0.2,
        n_folds=3,
        anchored=True,
        min_train_bars=60,
        min_test_bars=20,
    )

    b1 = ResearchWorkbench.build_bundle(
        experiment_label="v1.1-default",
        candles=candles,
        context=ctx,
        dataset_record=record,
        strategy_factory=lambda c: V11BaselineStrategy(c),  # type: ignore[arg-type]
        strategy_config=V11BaselineConfig(volume_multiple=2.0),
        sim_config=sim_cfg,
        candidate_configs=[V11BaselineConfig(volume_multiple=1.8), V11BaselineConfig(volume_multiple=2.0)],
        split_config=split_cfg,
    )
    b2 = ResearchWorkbench.build_bundle(
        experiment_label="v1.1-strict-vol",
        candles=candles,
        context=ctx,
        dataset_record=record,
        strategy_factory=lambda c: V11BaselineStrategy(c),  # type: ignore[arg-type]
        strategy_config=V11BaselineConfig(volume_multiple=2.5),
        sim_config=sim_cfg,
    )

    comparisons = ResearchWorkbench.compare_experiments([b1, b2])
    assert len(comparisons) == 2

    html_doc = render_dashboard_html(b1, comparisons)
    assert "READ-ONLY RESEARCH INTERFACE (NO LIVE EXECUTION)" in html_doc
    assert record.snapshot_id in html_doc
    assert "Metric Validity Warnings" in html_doc
    assert "Walk-Forward, Holdout &amp; Sensitivity" in html_doc
    assert "Market Regimes &amp; ML Justification" in html_doc
    assert "v1.1-strict-vol" in html_doc

    server = DashboardServer([b1, b2])
    server.start()
    try:
        with urllib.request.urlopen(server.url, timeout=5.0) as resp:
            assert resp.status == 200
            body = resp.read().decode("utf-8")
            assert "OQI V2 Research Dashboard" in body
        with urllib.request.urlopen(f"{server.url}/api/summary", timeout=5.0) as resp:
            assert resp.status == 200
            summary = json.loads(resp.read().decode("utf-8"))
            assert summary["snapshot_id"] == record.snapshot_id
            assert summary["experiment_count"] == 2
    finally:
        server.stop()
