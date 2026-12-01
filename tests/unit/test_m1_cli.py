"""Unit tests for M1 CLI commands (ingest, datasets list, inspect, verify)."""

from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from open_quant_intelligence.cli import main
from open_quant_intelligence.dashboard.workbench import ResearchWorkbench
from open_quant_intelligence.storage.catalog import DuckDBCatalog
from tests.fakes.fake_binance_adapter import FakeBinanceAdapter


def test_cli_ingest_and_datasets_lifecycle(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    klines: list[list[Any]] = [
        [0, 100.0, 105.0, 95.0, 102.0, 10.0],
        [3_600_000, 102.0, 106.0, 101.0, 105.0, 15.0],
    ]
    fake = FakeBinanceAdapter(server_time_ms=10_000_000, default_klines=klines)

    # Ingest 2 hours of data
    with patch(
        "open_quant_intelligence.cli.IngestionPipeline",
        side_effect=lambda output_dir: __import__(
            "open_quant_intelligence.ingestion.pipeline", fromlist=["IngestionPipeline"]
        ).IngestionPipeline(output_dir=output_dir, adapter=fake),
    ):
        exit_code = main(
            [
                "ingest",
                "--symbol",
                "BTC/USDT",
                "--timeframe",
                "1h",
                "--since",
                "1970-01-01T00:00:00Z",
                "--until",
                "1970-01-01T02:00:00Z",
                "--output-dir",
                str(tmp_path),
            ]
        )

    captured = capsys.readouterr()
    assert exit_code == 0
    assert "Open Quant Intelligence — Historical Ingestion Report" in captured.out
    assert "Quality Status:        GAP_FREE" in captured.out
    assert "Recorded Intervals:    2 (0 missing)" in captured.out

    db_path = str(tmp_path / "catalog.duckdb")

    # Datasets list
    list_code = main(["datasets", "list", "--db-path", db_path])
    list_out = capsys.readouterr().out
    assert list_code == 0
    assert "BTC/USDT" in list_out
    assert "GAP_FREE" in list_out

    # Datasets inspect
    inspect_code = main(["datasets", "inspect", "BTC/USDT", "--db-path", db_path])
    inspect_out = capsys.readouterr().out
    assert inspect_code == 0
    assert "Dataset Snapshot:" in inspect_out
    assert "Quality Status:      GAP_FREE" in inspect_out

    # Datasets verify
    verify_code = main(["datasets", "verify", "BTC/USDT", "--db-path", db_path])
    verify_out = capsys.readouterr().out
    assert verify_code == 0
    assert "VERIFIED: Parquet artifact checksum matches catalog" in verify_out


def test_cli_end_to_end_ingest_research_and_replay(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    klines: list[list[Any]] = []
    for idx in range(180):
        op_ms = idx * 3_600_000
        close_px = 100.0 + (2.0 if idx % 3 != 0 else -1.0) + idx * 0.25
        open_px = klines[-1][4] if klines else close_px
        high_px = max(open_px, close_px) + 1.0
        low_px = max(0.01, min(open_px, close_px) - 1.0)
        vol = 280.0 if (idx >= 60 and idx % 25 == 0) else 100.0
        klines.append([op_ms, open_px, high_px, low_px, close_px, vol])

    fake = FakeBinanceAdapter(server_time_ms=200 * 3_600_000, default_klines=klines)

    with patch(
        "open_quant_intelligence.cli.IngestionPipeline",
        side_effect=lambda output_dir: __import__(
            "open_quant_intelligence.ingestion.pipeline", fromlist=["IngestionPipeline"]
        ).IngestionPipeline(output_dir=output_dir, adapter=fake),
    ):
        ingest_code = main(
            [
                "ingest",
                "--symbol",
                "BTC/USDT",
                "--timeframe",
                "1h",
                "--since",
                "1970-01-01T00:00:00Z",
                "--until",
                "1970-01-08T12:00:00Z",
                "--output-dir",
                str(tmp_path),
            ]
        )
    assert ingest_code == 0
    capsys.readouterr()

    db_path = str(tmp_path / "catalog.duckdb")
    html_out = tmp_path / "report.html"
    res_code = main(
        [
            "research",
            "--snapshot",
            "BTC/USDT",
            "--db-path",
            db_path,
            "--strategy",
            "v11_exit_overlay",
            "--walk-forward",
            "--output-html",
            str(html_out),
        ]
    )
    captured_res = capsys.readouterr()
    res_out = captured_res.out
    assert res_code == 0, captured_res.err
    assert "Open Quant Intelligence — Research Experiment Summary" in res_out
    assert "Holdout Return:" in res_out
    assert html_out.exists()
    assert "OQI V2 Research Dashboard" in html_out.read_text(encoding="utf-8")

    catalog = DuckDBCatalog(db_path)
    runs = catalog.list_experiment_runs()
    assert len(runs) == 1
    assert runs[0].strategy_id == "v1_1_exit_overlay"

    replayed = ResearchWorkbench.replay_saved_experiments(catalog, "BTC/USDT")
    assert len(replayed) == 1
    assert replayed[0].experiment_label == runs[0].experiment_label

    # Without --walk-forward, repeat runs on same label are deterministic
    res_no_wf_1 = main(
        [
            "research",
            "--snapshot",
            "BTC/USDT",
            "--db-path",
            db_path,
            "--label",
            "deterministic-run",
            "--strategy",
            "v11_baseline",
        ]
    )
    out_1 = capsys.readouterr().out
    res_no_wf_2 = main(
        [
            "research",
            "--snapshot",
            "BTC/USDT",
            "--db-path",
            db_path,
            "--label",
            "deterministic-run",
            "--strategy",
            "v11_baseline",
        ]
    )
    out_2 = capsys.readouterr().out
    assert res_no_wf_1 == 0 and res_no_wf_2 == 0
    assert out_1 == out_2

    # Missing DB, unknown snapshot, and invalid strategy/parameter arguments return error
    assert main(["research", "--snapshot", "BTC/USDT", "--db-path", str(tmp_path / "missing.duckdb")]) == 1
    assert main(["research", "--snapshot", "NO_SUCH_SNAP", "--db-path", db_path]) == 1
    assert main(["research", "--snapshot", "BTC/USDT", "--db-path", db_path, "--stop-loss-pct", "1.5"]) == 1
    capsys.readouterr()

    with pytest.raises(SystemExit):
        main(["research", "--snapshot", "BTC/USDT", "--db-path", db_path, "--strategy", "unknown_strat"])

    # Local server mode via --serve and dashboard subcommand (terminating cleanly on KeyboardInterrupt)
    def _check_server_then_stop(_sec: float) -> None:
        raise KeyboardInterrupt()

    with patch("open_quant_intelligence.cli.time.sleep", side_effect=_check_server_then_stop):
        serve_code = main(
            [
                "research",
                "--snapshot",
                "BTC/USDT",
                "--db-path",
                db_path,
                "--label",
                "serve-check",
                "--serve",
                "--port",
                "0",
            ]
        )
        dash_code = main(
            [
                "dashboard",
                "--snapshot",
                "BTC/USDT",
                "--db-path",
                db_path,
                "--port",
                "0",
            ]
        )
    serve_out = capsys.readouterr().out
    assert serve_code == 0
    assert dash_code == 0
    assert "Serving M7 Research Dashboard" in serve_out

    # Corrupt Parquet artifact returns non-zero error cleanly
    parquet_path = next(tmp_path.rglob("*.parquet"))
    parquet_path.write_bytes(b"NOT_A_VALID_PARQUET_FILE")
    assert main(["research", "--snapshot", "BTC/USDT", "--db-path", db_path]) == 1
    capsys.readouterr()
