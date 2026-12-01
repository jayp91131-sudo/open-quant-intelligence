"""Security hardening, cryptographic integrity, and institutional quant diagnostics tests."""

from __future__ import annotations

import os
import socket
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import duckdb
import pytest

from open_quant_intelligence.analytics import QuantDiagnosticsEngine
from open_quant_intelligence.dashboard import DashboardError, DashboardServer, ResearchWorkbench, render_dashboard_html
from open_quant_intelligence.domain.candle import Candle
from open_quant_intelligence.domain.timeframe import SupportedTimeframe
from open_quant_intelligence.execution import ExecutionStore
from open_quant_intelligence.ingestion.pipeline import IngestionPipeline, IngestionRequest
from open_quant_intelligence.simulation import SimulationConfig
from open_quant_intelligence.storage.catalog import DuckDBCatalog
from open_quant_intelligence.storage.parquet_store import StorageError, load_candles_from_parquet
from open_quant_intelligence.strategy import V11ExitOverlayConfig, V11ExitOverlayStrategy
from open_quant_intelligence.validation import ValidationSplitConfig
from tests.fakes.fake_binance_adapter import FakeBinanceAdapter
from tests.unit.strategy._catalog_helpers import commit_and_build_context

_EPOCH = datetime(2026, 2, 1, 0, 0, 0, tzinfo=timezone.utc)


def _make_candles(count: int = 200) -> list[Candle]:
    candles: list[Candle] = []
    for idx in range(count):
        op_t = _EPOCH + timedelta(hours=idx)
        cl_t = op_t + timedelta(hours=1)
        if idx >= 50 and idx % 25 == 0 and candles:
            prior_high = max(c.high for c in candles[-20:])
            px = prior_high + 2.5
            vol = 420.0
        elif idx >= 50 and idx % 25 == 8 and candles:
            px = candles[-1].close * 1.07  # Take-profit move
            vol = 110.0
        elif idx >= 50 and idx % 25 == 16 and candles:
            px = candles[-1].close * 0.96  # Stop-loss / pullback move
            vol = 110.0
        else:
            px = 100.0 + (1.8 if idx % 3 != 0 else -1.0) + idx * 0.15
            vol = 100.0
        op = candles[-1].close if candles else px
        candles.append(
            Candle(
                exchange_id="binance",
                market_type="spot",
                symbol="BTC/USDT",
                timeframe="1h",
                open_time=op_t,
                close_time=cl_t,
                open=op,
                high=max(op, px) + 0.8,
                low=max(0.01, min(op, px) - 0.8),
                close=px,
                base_volume=vol,
                is_closed=True,
            )
        )
    return candles


def _raw_http_status(port: int, request_bytes: bytes) -> str:
    with socket.create_connection(("127.0.0.1", port), timeout=5.0) as sock:
        sock.sendall(request_bytes)
        data = sock.recv(4096).decode("utf-8", errors="replace")
    return data.splitlines()[0] if data else ""


def test_dashboard_security_headers_dns_rebinding_origin_and_uri_bounds(tmp_path: Path) -> None:
    candles = _make_candles(180)
    _, record, ctx = commit_and_build_context(tmp_path, candles)
    bundle = ResearchWorkbench.build_bundle(
        experiment_label="sec-test",
        candles=candles,
        context=ctx,
        dataset_record=record,
        strategy_factory=lambda c: V11ExitOverlayStrategy(c),  # type: ignore[arg-type, return-value]
        strategy_config=V11ExitOverlayConfig(),
    )

    server = DashboardServer([bundle])
    server.start()
    try:
        port = int(server.url.rsplit(":", 1)[1])

        with urllib.request.urlopen(server.url, timeout=5.0) as resp:
            assert resp.status == 200
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            assert "default-src 'none'" in hdrs["content-security-policy"]
            assert hdrs["x-content-type-options"] == "nosniff"
            assert hdrs["x-frame-options"] == "DENY"
            assert hdrs["referrer-policy"] == "no-referrer"
            assert hdrs["cache-control"] == "no-store"
            assert hdrs["cross-origin-resource-policy"] == "same-origin"

        # DNS rebinding Host rejection (403)
        status_host = _raw_http_status(
            port,
            b"GET /api/summary HTTP/1.1\r\nHost: evil.attacker.com\r\nConnection: close\r\n\r\n",
        )
        assert "403" in status_host

        # Cross-origin / cross-site fetch rejection (403)
        req_origin = urllib.request.Request(
            f"{server.url}/api/summary",
            headers={"Origin": "https://evil.attacker.com"},
        )
        with pytest.raises(urllib.error.HTTPError) as exc1:
            urllib.request.urlopen(req_origin, timeout=5.0)
        assert exc1.value.code == 403

        req_fetch = urllib.request.Request(
            f"{server.url}/api/summary",
            headers={"Sec-Fetch-Site": "cross-site"},
        )
        with pytest.raises(urllib.error.HTTPError) as exc2:
            urllib.request.urlopen(req_fetch, timeout=5.0)
        assert exc2.value.code == 403

        # Oversized URL rejection (414)
        huge = "a" * 2200
        with pytest.raises(urllib.error.HTTPError) as exc3:
            urllib.request.urlopen(f"{server.url}/?{huge}", timeout=5.0)
        assert exc3.value.code == 414

        # Second bind attempt on identical occupied loopback port fails fast (allow_reuse_address = False)
        with pytest.raises(OSError):
            DashboardServer([bundle], host="127.0.0.1", port=port)
    finally:
        server.stop()


def test_parquet_sha256_and_symlink_tamper_protection(tmp_path: Path) -> None:
    candles = _make_candles(60)
    klines: list[list[Any]] = [
        [int(c.open_time.timestamp() * 1000), c.open, c.high, c.low, c.close, c.base_volume] for c in candles
    ]
    fake = FakeBinanceAdapter(
        server_time_ms=int((candles[-1].close_time or candles[-1].open_time).timestamp() * 1000),
        default_klines=klines,
    )
    pipeline = IngestionPipeline(output_dir=tmp_path, adapter=fake)
    ingest_res = pipeline.ingest(
        IngestionRequest(
            exchange_id="binance",
            symbol="BTC/USDT",
            timeframe=SupportedTimeframe.H1,
            since_ms=int(candles[0].open_time.timestamp() * 1000),
            until_ms=int((candles[-1].close_time or candles[-1].open_time).timestamp() * 1000),
        )
    )
    assert ingest_res.file_path is not None

    catalog = DuckDBCatalog(tmp_path / "catalog.duckdb")
    # Clean load succeeds
    _, loaded_candles, _ = ResearchWorkbench.load_snapshot(catalog, ingest_res.snapshot_id)
    assert len(loaded_candles) == 60

    # Tamper recorded SHA-256 in catalog -> load_snapshot rejects immediately
    con = duckdb.connect(str(tmp_path / "catalog.duckdb"))
    try:
        con.execute(
            "UPDATE datasets SET file_sha256 = ? WHERE snapshot_id = ?", ["sha256:" + "0" * 64, ingest_res.snapshot_id]
        )
    finally:
        con.close()
    with pytest.raises(DashboardError, match="SHA-256 mismatch"):
        ResearchWorkbench.load_snapshot(catalog, ingest_res.snapshot_id)

    # Symlink rejection in Parquet loader
    sym_path = tmp_path / "evil_link.parquet"
    try:
        os.symlink(ingest_res.file_path, sym_path)
    except OSError:
        return  # Unprivileged Windows accounts cannot create symlinks
    with pytest.raises(StorageError, match="Symlinked Parquet path rejected"):
        load_candles_from_parquet(sym_path)


def test_execution_audit_log_hash_chain_detects_tampering(tmp_path: Path) -> None:
    db_path = tmp_path / "exec.duckdb"
    store = ExecutionStore(db_path)
    store.record_audit_event("e1", "M8_FROZEN", "BTC/USDT", "Freeze enforced")
    store.record_audit_event("e2", "KILL_SWITCH", "BTC/USDT", "Kill switch engaged")

    ok, count = store.verify_audit_chain()
    assert ok is True
    assert count == 2

    # Direct tampering breaks the cryptographic chain
    con = duckdb.connect(str(db_path))
    try:
        con.execute("UPDATE execution_audit_log SET detail = 'Forged detail' WHERE event_id = 'e1'")
    finally:
        con.close()

    ok_after, verified_before_break = store.verify_audit_chain()
    assert ok_after is False
    assert verified_before_break == 0


def test_institutional_quant_diagnostics_engine_and_dashboard_rendering(tmp_path: Path) -> None:
    candles = _make_candles(240)
    _, record, ctx = commit_and_build_context(tmp_path, candles)
    bundle = ResearchWorkbench.build_bundle(
        experiment_label="goat-diagnostics",
        candles=candles,
        context=ctx,
        dataset_record=record,
        strategy_factory=lambda c: V11ExitOverlayStrategy(c),  # type: ignore[arg-type, return-value]
        strategy_config=V11ExitOverlayConfig(),
        sim_config=SimulationConfig(initial_cash=10_000.0, fee_rate=0.001, slippage_rate=0.001),
        candidate_configs=[
            V11ExitOverlayConfig(volume_multiple=1.8),
            V11ExitOverlayConfig(volume_multiple=2.0),
        ],
        split_config=ValidationSplitConfig(holdout_fraction=0.2, n_folds=3, min_train_bars=60, min_test_bars=20),
    )

    diag1 = QuantDiagnosticsEngine.analyze(bundle)
    diag2 = QuantDiagnosticsEngine.analyze(bundle)
    assert diag1 == diag2  # Strictly deterministic (including bootstrap CI)
    assert 0 <= diag1.institutional_score <= 100
    assert diag1.grade in {"A", "B", "C", "D", "F"}
    assert diag1.var_99_bar >= diag1.var_95_bar >= 0.0
    assert diag1.cvar_99_bar >= diag1.cvar_95_bar >= 0.0
    assert diag1.probabilistic_sharpe_ratio is not None and 0.0 <= diag1.probabilistic_sharpe_ratio <= 1.0
    assert diag1.deflated_sharpe_ratio is not None and 0.0 <= diag1.deflated_sharpe_ratio <= 1.0
    assert diag1.stressed_2x_friction_return <= bundle.metrics.total_return + 1e-12

    html_doc = render_dashboard_html(bundle, ResearchWorkbench.compare_experiments([bundle]))
    assert 'http-equiv="Content-Security-Policy"' in html_doc
    assert "Edge &amp; Tail" in html_doc
    assert "VaR95 / CVaR95" in html_doc
    assert "Institutional Quant Diagnostics" in html_doc
    assert "view-settings" not in html_doc
