"""Unit and functional tests for M7 research dashboard integrating M0-M6."""

from __future__ import annotations

import json
import urllib.error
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

    html_doc = render_dashboard_html(b1, comparisons, selected_index=0)
    assert "READ-ONLY RESEARCH INTERFACE (NO LIVE EXECUTION)" in html_doc
    assert record.snapshot_id in html_doc
    assert "Metric Validity Warnings" in html_doc
    assert "Walk-Forward, Holdout &amp; Sensitivity" in html_doc
    assert "Market Regimes &amp; ML Justification" in html_doc
    assert "v1.1-strict-vol" in html_doc
    assert 'href="/?exp=0"' in html_doc
    assert 'href="/?exp=1"' in html_doc
    assert "active-exp" in html_doc
    assert "filterDashboard" in html_doc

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
            assert summary["selected_experiment_index"] == 0
            assert summary["primary_experiment"] == "v1.1-default"
        with urllib.request.urlopen(f"{server.url}/?exp=1", timeout=5.0) as resp:
            assert resp.status == 200
            exp_body = resp.read().decode("utf-8")
            assert "v1.1-strict-vol" in exp_body
        with urllib.request.urlopen(f"{server.url}/api/summary?exp=1", timeout=5.0) as resp:
            assert resp.status == 200
            exp_summary = json.loads(resp.read().decode("utf-8"))
            assert exp_summary["selected_experiment_index"] == 1
            assert exp_summary["primary_experiment"] == "v1.1-strict-vol"
        for bad_q in ("exp=99", "exp=-1", "exp=abc", "exp="):
            try:
                urllib.request.urlopen(f"{server.url}/?{bad_q}", timeout=5.0)
                raise AssertionError(f"Expected 400 for {bad_q}")
            except urllib.error.HTTPError as err:
                assert err.code == 400
            try:
                urllib.request.urlopen(f"{server.url}/api/summary?{bad_q}", timeout=5.0)
                raise AssertionError(f"Expected 400 for /api/summary?{bad_q}")
            except urllib.error.HTTPError as err:
                assert err.code == 400
    finally:
        server.stop()

    # Dashboard GET navigation must never mutate catalog datasets, holdout locks, or experiment runs
    assert len(catalog.list_datasets()) == 1
    assert catalog.list_experiment_runs() == []
    assert catalog.has_holdout_evaluation(record.snapshot_id, "") is False


def test_dashboard_security_non_loopback_post_rejection_and_xss_escaping(tmp_path: Path) -> None:
    """Verify non-loopback host rejection, HTTP POST 501 rejection, and HTML XSS escaping."""
    import urllib.error

    import pytest

    candles = _make_candles(180)
    _, record, ctx = commit_and_build_context(tmp_path, candles)
    bundle = ResearchWorkbench.build_bundle(
        experiment_label="<script>alert('xss')</script>",
        candles=candles,
        context=ctx,
        dataset_record=record,
        strategy_factory=lambda c: V11BaselineStrategy(c),  # type: ignore[arg-type]
        strategy_config=V11BaselineConfig(volume_multiple=2.0),
    )

    escaped_html = render_dashboard_html(bundle)
    assert "<script>alert('xss')</script>" not in escaped_html
    assert "&lt;script&gt;alert(&#x27;xss&#x27;)&lt;/script&gt;" in escaped_html

    with pytest.raises(ValueError, match="loopback host binding"):
        DashboardServer([bundle], host="0.0.0.0")

    server = DashboardServer([bundle])
    server.start()
    try:
        req = urllib.request.Request(server.url, data=b"{}", method="POST")
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(req, timeout=5.0)
        assert exc_info.value.code == 501
    finally:
        server.stop()
