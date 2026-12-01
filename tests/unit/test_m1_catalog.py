"""Unit tests for DuckDB catalog metadata, gap event logging, and audit verification history."""

from datetime import datetime, timezone
from pathlib import Path

from open_quant_intelligence.data.quality import GapType, QualityGapEvent
from open_quant_intelligence.storage.catalog import (
    CatalogDatasetRecord,
    DuckDBCatalog,
)


def test_duckdb_catalog_lifecycle_and_verification_history(tmp_path: Path) -> None:
    db_path = tmp_path / "catalog.duckdb"
    catalog = DuckDBCatalog(db_path)

    now = datetime.now(timezone.utc)
    record = CatalogDatasetRecord(
        snapshot_id="snap_12345",
        dataset_identity="binance:spot:BTC/USDT:1h:0:3600000",
        exchange_id="binance",
        market_type="spot",
        symbol="BTC/USDT",
        timeframe="1h",
        requested_since=now,
        requested_until=now,
        actual_first_open=now,
        actual_last_close=now,
        expected_records=1,
        record_count=1,
        gap_count=0,
        missing_intervals=0,
        content_fingerprint_sha256="sha256:fingerprint_abc",
        file_sha256="sha256:file_xyz",
        file_path=str(tmp_path / "artifact.parquet"),
        file_size_bytes=1024,
        ccxt_version="4.4.52",
        ingestion_uuid="uuid_test_999",
        ingested_at=now,
        ingestion_status="COMMITTED",
        quality_status="GAP_FREE",
    )

    catalog.commit_dataset_snapshot(record)

    # Find latest committed by dataset identity
    found = catalog.find_latest_committed("binance:spot:BTC/USDT:1h:0:3600000")
    assert found is not None
    assert found.snapshot_id == "snap_12345"
    assert found.file_sha256 == "sha256:file_xyz"

    # Find by fingerprint or snapshot id
    found_fp = catalog.find_by_id_or_fingerprint("fingerprint_abc")
    assert found_fp is not None
    assert found_fp.snapshot_id == "snap_12345"

    # Listing
    listed = catalog.list_datasets(symbol="BTC/USDT", timeframe="1h")
    assert len(listed) == 1
    assert listed[0].snapshot_id == "snap_12345"

    # Record verification event
    catalog.record_verification(
        verification_id="ver_001",
        snapshot_id="snap_12345",
        result="VERIFIED_MATCH",
        computed_file_sha256="sha256:file_xyz",
    )

    # Verification history must not modify immutable snapshot record
    unchanged = catalog.find_latest_committed("binance:spot:BTC/USDT:1h:0:3600000")
    assert unchanged is not None
    assert unchanged.snapshot_id == "snap_12345"


def test_duckdb_catalog_records_gap_events(tmp_path: Path) -> None:
    db_path = tmp_path / "catalog.duckdb"
    catalog = DuckDBCatalog(db_path)
    now = datetime.now(timezone.utc)

    record = CatalogDatasetRecord(
        snapshot_id="snap_gaps",
        dataset_identity="binance:spot:BTC/USDT:1h:0:7200000",
        exchange_id="binance",
        market_type="spot",
        symbol="BTC/USDT",
        timeframe="1h",
        requested_since=now,
        requested_until=now,
        actual_first_open=now,
        actual_last_close=now,
        expected_records=2,
        record_count=1,
        gap_count=1,
        missing_intervals=1,
        content_fingerprint_sha256="sha256:fp_gaps",
        file_sha256="sha256:file_gaps",
        file_path=str(tmp_path / "gaps.parquet"),
        file_size_bytes=512,
        ccxt_version="4.4.52",
        ingestion_uuid="uuid_gaps",
        ingested_at=now,
        ingestion_status="COMMITTED",
        quality_status="GAP_CONTAINING",
    )

    gap = QualityGapEvent(
        gap_type=GapType.INTERNAL,
        expected_open_utc=now,
        subsequent_open_utc=now,
        missing_count=1,
    )

    catalog.commit_dataset_snapshot(record, gaps=[gap])

    gaps = catalog.get_gaps("snap_gaps")
    assert len(gaps) == 1
    assert gaps[0]["gap_type"] == "INTERNAL"
    assert gaps[0]["missing_count"] == 1
    assert gaps[0]["expected_open"].tzinfo == timezone.utc
    assert gaps[0]["subsequent_open"].tzinfo == timezone.utc


def test_duckdb_catalog_utc_timestamps_and_holdout_lock(tmp_path: Path) -> None:
    db_path = tmp_path / "catalog.duckdb"
    catalog = DuckDBCatalog(db_path)

    ts = datetime(2025, 3, 1, 10, 0, 0, tzinfo=timezone.utc)
    record = CatalogDatasetRecord(
        snapshot_id="snap_utc",
        dataset_identity="binance:spot:BTC/USDT:1h:0:3600000",
        exchange_id="binance",
        market_type="spot",
        symbol="BTC/USDT",
        timeframe="1h",
        requested_since=ts,
        requested_until=ts,
        actual_first_open=ts,
        actual_last_close=ts,
        expected_records=1,
        record_count=1,
        gap_count=0,
        missing_intervals=0,
        content_fingerprint_sha256="sha256:fp_utc",
        file_sha256="sha256:file_utc",
        file_path=str(tmp_path / "utc.parquet"),
        file_size_bytes=256,
        ccxt_version="4.4.52",
        ingestion_uuid="uuid_utc",
        ingested_at=ts,
        ingestion_status="COMMITTED",
        quality_status="GAP_FREE",
    )
    catalog.commit_dataset_snapshot(record)

    loaded = catalog.find_latest_committed("binance:spot:BTC/USDT:1h:0:3600000")
    assert loaded is not None
    assert loaded.requested_since == ts
    assert loaded.requested_since.tzinfo == timezone.utc
    assert loaded.ingested_at.tzinfo == timezone.utc

    window_key = "2025-03-01T10:00:00+00:00..2025-03-02T10:00:00+00:00"
    assert catalog.has_holdout_evaluation("snap_utc", window_key) is False
    catalog.record_holdout_evaluation("snap_utc", window_key, "cfg_fp_1")
    assert catalog.has_holdout_evaluation("snap_utc", window_key) is True


def test_legacy_catalog_migration_rollback_and_concurrency(tmp_path: Path) -> None:
    """Verify legacy 3-table schema migration, gap insert rollback, and concurrent experiment writes."""
    import threading

    import duckdb
    import pytest

    from open_quant_intelligence.storage.catalog import CatalogExperimentRecord

    legacy_db = tmp_path / "legacy_catalog.duckdb"
    ts = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    # Create an older M1-only catalog without holdout_evaluations or experiment_runs
    with duckdb.connect(str(legacy_db)) as con:
        con.execute("SET TimeZone = 'UTC'")
        con.execute(
            """
            CREATE TABLE datasets (
                snapshot_id VARCHAR PRIMARY KEY,
                dataset_identity VARCHAR NOT NULL,
                exchange_id VARCHAR NOT NULL,
                market_type VARCHAR NOT NULL,
                symbol VARCHAR NOT NULL,
                timeframe VARCHAR NOT NULL,
                requested_since TIMESTAMP NOT NULL,
                requested_until TIMESTAMP NOT NULL,
                actual_first_open TIMESTAMP,
                actual_last_close TIMESTAMP,
                expected_records BIGINT NOT NULL,
                record_count BIGINT NOT NULL,
                gap_count INTEGER NOT NULL,
                missing_intervals BIGINT NOT NULL,
                content_fingerprint_sha256 VARCHAR NOT NULL,
                file_sha256 VARCHAR,
                file_path VARCHAR,
                file_size_bytes BIGINT,
                ccxt_version VARCHAR NOT NULL,
                ingestion_uuid VARCHAR NOT NULL,
                ingested_at TIMESTAMP NOT NULL,
                ingestion_status VARCHAR NOT NULL,
                quality_status VARCHAR NOT NULL
            );
            CREATE TABLE dataset_gaps (
                gap_id VARCHAR PRIMARY KEY,
                snapshot_id VARCHAR REFERENCES datasets(snapshot_id),
                gap_type VARCHAR NOT NULL,
                expected_open TIMESTAMP NOT NULL,
                subsequent_open TIMESTAMP,
                missing_count BIGINT NOT NULL
            );
            CREATE TABLE dataset_verification_history (
                verification_id VARCHAR PRIMARY KEY,
                snapshot_id VARCHAR REFERENCES datasets(snapshot_id),
                verified_at TIMESTAMP NOT NULL,
                verification_result VARCHAR NOT NULL,
                computed_file_sha256 VARCHAR,
                error_message VARCHAR
            );
            """
        )
        con.execute(
            """
            INSERT INTO datasets VALUES (
                'snap_legacy', 'binance:spot:BTC/USDT:1h:0:3600000', 'binance', 'spot', 'BTC/USDT', '1h',
                ?, ?, ?, ?, 1, 1, 0, 0, 'sha256:legacy', 'sha256:flegacy', NULL, 100,
                '4.4.52', 'uuid_legacy', ?, 'COMMITTED', 'GAP_FREE'
            )
            """,
            [ts, ts, ts, ts, ts],
        )

    catalog = DuckDBCatalog(legacy_db)
    legacy_loaded = catalog.find_latest_committed("binance:spot:BTC/USDT:1h:0:3600000")
    assert legacy_loaded is not None
    assert legacy_loaded.snapshot_id == "snap_legacy"
    assert legacy_loaded.requested_since.tzinfo == timezone.utc

    # Transaction rollback: invalid gap object raises after datasets INSERT -> datasets remains clean
    bad_rec = CatalogDatasetRecord(
        snapshot_id="snap_rollback",
        dataset_identity="binance:spot:ETH/USDT:1h:0:3600000",
        exchange_id="binance",
        market_type="spot",
        symbol="ETH/USDT",
        timeframe="1h",
        requested_since=ts,
        requested_until=ts,
        actual_first_open=ts,
        actual_last_close=ts,
        expected_records=1,
        record_count=1,
        gap_count=1,
        missing_intervals=1,
        content_fingerprint_sha256="sha256:rb",
        file_sha256="sha256:rb_f",
        file_path=None,
        file_size_bytes=10,
        ccxt_version="4.4.52",
        ingestion_uuid="uuid_rb",
        ingested_at=ts,
        ingestion_status="COMMITTED",
        quality_status="GAP_CONTAINING",
    )
    with pytest.raises(AttributeError):
        catalog.commit_dataset_snapshot(bad_rec, gaps=[object()])  # type: ignore[list-item]
    assert catalog.find_by_id_or_fingerprint("snap_rollback") is None

    # Concurrent experiment_runs inserts & reads serialize safely
    errors: list[Exception] = []

    def _writer(idx: int) -> None:
        try:
            cat = DuckDBCatalog(legacy_db)
            cat.record_experiment_run(
                CatalogExperimentRecord(
                    experiment_id=f"exp_{idx}",
                    experiment_label=f"exp-{idx}",
                    snapshot_id="snap_legacy",
                    strategy_id="v1_1_exit_overlay",
                    strategy_version="1.0.0",
                    strategy_config_fingerprint="sha256:" + "a" * 64,
                    simulation_config_fingerprint="sha256:" + "b" * 64,
                    strategy_params_json="{}",
                    sim_config_json="{}",
                    total_return=0.05,
                    excess_total_return_vs_bh=0.01,
                    max_drawdown=0.02,
                    sharpe_ratio=1.1,
                    trade_count=3,
                    created_at=ts,
                )
            )
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=_writer, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15.0)
    assert errors == []
    assert len(catalog.list_experiment_runs("snap_legacy")) == 6
