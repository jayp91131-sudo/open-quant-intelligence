"""DuckDB immutable dataset catalog, edge gap recording, and verification history."""

import os
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

import duckdb

from open_quant_intelligence.data.quality import QualityGapEvent

_PATH_LOCKS_GUARD = threading.Lock()
_PATH_LOCKS: dict[Path, threading.RLock] = {}


def _lock_for_path(db_path: Path) -> threading.RLock:
    resolved = db_path.resolve()
    with _PATH_LOCKS_GUARD:
        lock = _PATH_LOCKS.get(resolved)
        if lock is None:
            lock = threading.RLock()
            _PATH_LOCKS[resolved] = lock
        return lock


def _ensure_utc(dt: datetime | None) -> datetime | None:
    """Normalize DuckDB-returned timestamps to timezone-aware UTC."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


@dataclass(frozen=True)
class CatalogDatasetRecord:
    """Immutable catalog record representing a registered dataset snapshot."""

    snapshot_id: str
    dataset_identity: str
    exchange_id: str
    market_type: str
    symbol: str
    timeframe: str
    requested_since: datetime
    requested_until: datetime
    actual_first_open: datetime | None
    actual_last_close: datetime | None
    expected_records: int
    record_count: int
    gap_count: int
    missing_intervals: int
    content_fingerprint_sha256: str
    file_sha256: str | None
    file_path: str | None
    file_size_bytes: int | None
    ccxt_version: str
    ingestion_uuid: str
    ingested_at: datetime
    ingestion_status: str
    quality_status: str


@dataclass(frozen=True)
class CatalogExperimentRecord:
    """Immutable catalog record representing an executed M2-M6 research experiment run."""

    experiment_id: str
    experiment_label: str
    snapshot_id: str
    strategy_id: str
    strategy_version: str
    strategy_config_fingerprint: str
    simulation_config_fingerprint: str
    strategy_params_json: str
    sim_config_json: str
    total_return: float
    excess_total_return_vs_bh: float
    max_drawdown: float
    sharpe_ratio: float | None
    trade_count: int
    created_at: datetime


class DuckDBCatalog:
    """Analytical SQL catalog managing dataset snapshots, gap statistics, and verification logs."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = _lock_for_path(self.db_path)
        self._init_schema()
        if os.name == "posix" and self.db_path.exists():
            os.chmod(self.db_path, 0o600)

    def _get_connection(self) -> duckdb.DuckDBPyConnection:
        con = duckdb.connect(str(self.db_path))
        con.execute("SET TimeZone = 'UTC'")
        return con

    @staticmethod
    def _row_to_record(row: tuple) -> CatalogDatasetRecord:
        return CatalogDatasetRecord(
            snapshot_id=row[0],
            dataset_identity=row[1],
            exchange_id=row[2],
            market_type=row[3],
            symbol=row[4],
            timeframe=row[5],
            requested_since=_ensure_utc(row[6]),  # type: ignore[arg-type]
            requested_until=_ensure_utc(row[7]),  # type: ignore[arg-type]
            actual_first_open=_ensure_utc(row[8]),
            actual_last_close=_ensure_utc(row[9]),
            expected_records=row[10],
            record_count=row[11],
            gap_count=row[12],
            missing_intervals=row[13],
            content_fingerprint_sha256=row[14],
            file_sha256=row[15],
            file_path=row[16],
            file_size_bytes=row[17],
            ccxt_version=row[18],
            ingestion_uuid=row[19],
            ingested_at=_ensure_utc(row[20]),  # type: ignore[arg-type]
            ingestion_status=row[21],
            quality_status=row[22],
        )

    def _init_schema(self) -> None:
        with self._lock, self._get_connection() as con:
            con.execute(
                """
                CREATE TABLE IF NOT EXISTS datasets (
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

                CREATE TABLE IF NOT EXISTS dataset_gaps (
                    gap_id VARCHAR PRIMARY KEY,
                    snapshot_id VARCHAR REFERENCES datasets(snapshot_id),
                    gap_type VARCHAR NOT NULL,
                    expected_open TIMESTAMP NOT NULL,
                    subsequent_open TIMESTAMP,
                    missing_count BIGINT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS dataset_verification_history (
                    verification_id VARCHAR PRIMARY KEY,
                    snapshot_id VARCHAR REFERENCES datasets(snapshot_id),
                    verified_at TIMESTAMP NOT NULL,
                    verification_result VARCHAR NOT NULL,
                    computed_file_sha256 VARCHAR,
                    error_message VARCHAR
                );

                CREATE TABLE IF NOT EXISTS holdout_evaluations (
                    snapshot_id VARCHAR NOT NULL,
                    holdout_window VARCHAR NOT NULL,
                    evaluated_at TIMESTAMP NOT NULL,
                    selected_config_fingerprint VARCHAR NOT NULL,
                    PRIMARY KEY (snapshot_id, holdout_window)
                );

                CREATE TABLE IF NOT EXISTS experiment_runs (
                    experiment_id VARCHAR PRIMARY KEY,
                    experiment_label VARCHAR NOT NULL,
                    snapshot_id VARCHAR NOT NULL,
                    strategy_id VARCHAR NOT NULL,
                    strategy_version VARCHAR NOT NULL,
                    strategy_config_fingerprint VARCHAR NOT NULL,
                    simulation_config_fingerprint VARCHAR NOT NULL,
                    strategy_params_json VARCHAR NOT NULL,
                    sim_config_json VARCHAR NOT NULL,
                    total_return DOUBLE NOT NULL,
                    excess_total_return_vs_bh DOUBLE NOT NULL,
                    max_drawdown DOUBLE NOT NULL,
                    sharpe_ratio DOUBLE,
                    trade_count INTEGER NOT NULL,
                    created_at TIMESTAMP NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_datasets_identity
                ON datasets(dataset_identity, ingested_at DESC);

                CREATE INDEX IF NOT EXISTS idx_experiments_snapshot
                ON experiment_runs(snapshot_id, created_at DESC);
                """
            )

    def find_latest_committed(self, dataset_identity: str) -> CatalogDatasetRecord | None:
        with self._lock, self._get_connection() as con:
            res = con.execute(
                """
                SELECT
                    snapshot_id, dataset_identity, exchange_id, market_type, symbol, timeframe,
                    requested_since, requested_until, actual_first_open, actual_last_close,
                    expected_records, record_count, gap_count, missing_intervals,
                    content_fingerprint_sha256, file_sha256, file_path, file_size_bytes,
                    ccxt_version, ingestion_uuid, ingested_at, ingestion_status, quality_status
                FROM datasets
                WHERE dataset_identity = ? AND ingestion_status = 'COMMITTED'
                ORDER BY ingested_at DESC
                LIMIT 1
                """,
                [dataset_identity],
            ).fetchone()

            if not res:
                return None

            return self._row_to_record(res)

    def find_by_uuid(self, ingestion_uuid: str) -> CatalogDatasetRecord | None:
        with self._lock, self._get_connection() as con:
            res = con.execute(
                """
                SELECT
                    snapshot_id, dataset_identity, exchange_id, market_type, symbol, timeframe,
                    requested_since, requested_until, actual_first_open, actual_last_close,
                    expected_records, record_count, gap_count, missing_intervals,
                    content_fingerprint_sha256, file_sha256, file_path, file_size_bytes,
                    ccxt_version, ingestion_uuid, ingested_at, ingestion_status, quality_status
                FROM datasets
                WHERE ingestion_uuid = ?
                LIMIT 1
                """,
                [ingestion_uuid],
            ).fetchone()

            if not res:
                return None

            return self._row_to_record(res)

    def find_by_id_or_fingerprint(self, identifier: str) -> CatalogDatasetRecord | None:
        with self._lock, self._get_connection() as con:
            res = con.execute(
                """
                SELECT
                    snapshot_id, dataset_identity, exchange_id, market_type, symbol, timeframe,
                    requested_since, requested_until, actual_first_open, actual_last_close,
                    expected_records, record_count, gap_count, missing_intervals,
                    content_fingerprint_sha256, file_sha256, file_path, file_size_bytes,
                    ccxt_version, ingestion_uuid, ingested_at, ingestion_status, quality_status
                FROM datasets
                WHERE snapshot_id = ?
                   OR content_fingerprint_sha256 = ?
                   OR content_fingerprint_sha256 = ('sha256:' || ?)
                   OR ingestion_uuid = ?
                   OR symbol = ?
                   OR dataset_identity = ?
                ORDER BY ingested_at DESC
                LIMIT 1
                """,
                [identifier, identifier, identifier, identifier, identifier, identifier],
            ).fetchone()

            if not res:
                return None

            return self._row_to_record(res)

    def list_datasets(
        self,
        symbol: str | None = None,
        timeframe: str | None = None,
        quality_status: str | None = None,
    ) -> list[CatalogDatasetRecord]:
        query = """
            SELECT
                snapshot_id, dataset_identity, exchange_id, market_type, symbol, timeframe,
                requested_since, requested_until, actual_first_open, actual_last_close,
                expected_records, record_count, gap_count, missing_intervals,
                content_fingerprint_sha256, file_sha256, file_path, file_size_bytes,
                ccxt_version, ingestion_uuid, ingested_at, ingestion_status, quality_status
            FROM datasets
            WHERE 1=1
        """
        params: list[str] = []
        if symbol:
            query += " AND symbol = ?"
            params.append(symbol)
        if timeframe:
            query += " AND timeframe = ?"
            params.append(timeframe)
        if quality_status:
            query += " AND quality_status = ?"
            params.append(quality_status)

        query += " ORDER BY ingested_at DESC"

        with self._lock, self._get_connection() as con:
            rows = con.execute(query, params).fetchall()
            return [self._row_to_record(row) for row in rows]

    def get_gaps(self, snapshot_id: str) -> list[dict]:
        with self._lock, self._get_connection() as con:
            rows = con.execute(
                """
                SELECT gap_id, gap_type, expected_open, subsequent_open, missing_count
                FROM dataset_gaps
                WHERE snapshot_id = ?
                ORDER BY expected_open ASC
                """,
                [snapshot_id],
            ).fetchall()
            return [
                {
                    "gap_id": r[0],
                    "gap_type": r[1],
                    "expected_open": _ensure_utc(r[2]),
                    "subsequent_open": _ensure_utc(r[3]),
                    "missing_count": r[4],
                }
                for r in rows
            ]

    def commit_dataset_snapshot(
        self,
        record: CatalogDatasetRecord,
        gaps: Sequence[QualityGapEvent] = (),
    ) -> None:
        with self._lock, self._get_connection() as con:
            con.begin()
            try:
                con.execute(
                    """
                    INSERT INTO datasets (
                        snapshot_id, dataset_identity, exchange_id, market_type, symbol, timeframe,
                        requested_since, requested_until, actual_first_open, actual_last_close,
                        expected_records, record_count, gap_count, missing_intervals,
                        content_fingerprint_sha256, file_sha256, file_path, file_size_bytes,
                        ccxt_version, ingestion_uuid, ingested_at, ingestion_status, quality_status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        record.snapshot_id,
                        record.dataset_identity,
                        record.exchange_id,
                        record.market_type,
                        record.symbol,
                        record.timeframe,
                        record.requested_since,
                        record.requested_until,
                        record.actual_first_open,
                        record.actual_last_close,
                        record.expected_records,
                        record.record_count,
                        record.gap_count,
                        record.missing_intervals,
                        record.content_fingerprint_sha256,
                        record.file_sha256,
                        record.file_path,
                        record.file_size_bytes,
                        record.ccxt_version,
                        record.ingestion_uuid,
                        record.ingested_at,
                        record.ingestion_status,
                        record.quality_status,
                    ],
                )

                for idx, gap in enumerate(gaps):
                    gap_id = f"gap_{record.snapshot_id}_{idx}"
                    con.execute(
                        """
                        INSERT INTO dataset_gaps (
                            gap_id, snapshot_id, gap_type, expected_open, subsequent_open, missing_count
                        ) VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        [
                            gap_id,
                            record.snapshot_id,
                            gap.gap_type.value,
                            gap.expected_open_utc,
                            gap.subsequent_open_utc,
                            gap.missing_count,
                        ],
                    )

                con.commit()
            except Exception:
                con.rollback()
                raise

    def record_verification(
        self,
        verification_id: str,
        snapshot_id: str,
        result: str,
        computed_file_sha256: str | None = None,
        error_message: str | None = None,
    ) -> None:
        with self._lock, self._get_connection() as con:
            con.execute(
                """
                INSERT INTO dataset_verification_history (
                    verification_id, snapshot_id, verified_at, verification_result, computed_file_sha256, error_message
                ) VALUES (?, ?, CURRENT_TIMESTAMP, ?, ?, ?)
                """,
                [verification_id, snapshot_id, result, computed_file_sha256, error_message],
            )

    def has_holdout_evaluation(self, snapshot_id: str, holdout_window: str) -> bool:
        """Return True if a holdout window has already been evaluated for this snapshot."""
        with self._lock, self._get_connection() as con:
            res = con.execute(
                """
                SELECT 1
                FROM holdout_evaluations
                WHERE snapshot_id = ? AND holdout_window = ?
                LIMIT 1
                """,
                [snapshot_id, holdout_window],
            ).fetchone()
            return res is not None

    def try_claim_holdout_evaluation(
        self,
        snapshot_id: str,
        holdout_window: str,
        selected_config_fingerprint: str = "PENDING",
    ) -> bool:
        """Atomically claim a single-shot holdout slot; return False if already claimed."""
        with self._lock, self._get_connection() as con:
            try:
                con.execute(
                    """
                    INSERT INTO holdout_evaluations (
                        snapshot_id, holdout_window, evaluated_at, selected_config_fingerprint
                    ) VALUES (?, ?, CURRENT_TIMESTAMP, ?)
                    """,
                    [snapshot_id, holdout_window, selected_config_fingerprint],
                )
                return True
            except duckdb.ConstraintException:
                return False

    def release_holdout_evaluation(self, snapshot_id: str, holdout_window: str) -> None:
        """Release an uncommitted PENDING holdout claim after an aborted run."""
        with self._lock, self._get_connection() as con:
            con.execute(
                """
                DELETE FROM holdout_evaluations
                WHERE snapshot_id = ? AND holdout_window = ? AND selected_config_fingerprint = 'PENDING'
                """,
                [snapshot_id, holdout_window],
            )

    def record_holdout_evaluation(
        self,
        snapshot_id: str,
        holdout_window: str,
        selected_config_fingerprint: str,
    ) -> None:
        """Persistently record a completed single-shot holdout evaluation."""
        with self._lock, self._get_connection() as con:
            con.execute(
                """
                INSERT INTO holdout_evaluations (
                    snapshot_id, holdout_window, evaluated_at, selected_config_fingerprint
                ) VALUES (?, ?, CURRENT_TIMESTAMP, ?)
                ON CONFLICT (snapshot_id, holdout_window) DO UPDATE SET
                    evaluated_at = excluded.evaluated_at,
                    selected_config_fingerprint = excluded.selected_config_fingerprint
                """,
                [snapshot_id, holdout_window, selected_config_fingerprint],
            )

    def record_experiment_run(self, record: CatalogExperimentRecord) -> None:
        """Persist an executed research experiment run summary."""
        with self._lock, self._get_connection() as con:
            con.execute(
                """
                INSERT INTO experiment_runs (
                    experiment_id, experiment_label, snapshot_id,
                    strategy_id, strategy_version, strategy_config_fingerprint,
                    simulation_config_fingerprint, strategy_params_json, sim_config_json,
                    total_return, excess_total_return_vs_bh, max_drawdown,
                    sharpe_ratio, trade_count, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (experiment_id) DO UPDATE SET
                    experiment_label = excluded.experiment_label,
                    total_return = excluded.total_return,
                    excess_total_return_vs_bh = excluded.excess_total_return_vs_bh,
                    max_drawdown = excluded.max_drawdown,
                    sharpe_ratio = excluded.sharpe_ratio,
                    trade_count = excluded.trade_count,
                    created_at = excluded.created_at
                """,
                [
                    record.experiment_id,
                    record.experiment_label,
                    record.snapshot_id,
                    record.strategy_id,
                    record.strategy_version,
                    record.strategy_config_fingerprint,
                    record.simulation_config_fingerprint,
                    record.strategy_params_json,
                    record.sim_config_json,
                    record.total_return,
                    record.excess_total_return_vs_bh,
                    record.max_drawdown,
                    record.sharpe_ratio,
                    record.trade_count,
                    record.created_at,
                ],
            )

    def list_experiment_runs(self, snapshot_id: str | None = None) -> list[CatalogExperimentRecord]:
        """List persisted experiment runs ordered by most recent first."""
        query = """
            SELECT
                experiment_id, experiment_label, snapshot_id,
                strategy_id, strategy_version, strategy_config_fingerprint,
                simulation_config_fingerprint, strategy_params_json, sim_config_json,
                total_return, excess_total_return_vs_bh, max_drawdown,
                sharpe_ratio, trade_count, created_at
            FROM experiment_runs
        """
        params: list[str] = []
        if snapshot_id is not None:
            query += " WHERE snapshot_id = ?"
            params.append(snapshot_id)
        query += " ORDER BY created_at DESC"

        with self._lock, self._get_connection() as con:
            rows = con.execute(query, params).fetchall()
            return [
                CatalogExperimentRecord(
                    experiment_id=r[0],
                    experiment_label=r[1],
                    snapshot_id=r[2],
                    strategy_id=r[3],
                    strategy_version=r[4],
                    strategy_config_fingerprint=r[5],
                    simulation_config_fingerprint=r[6],
                    strategy_params_json=r[7],
                    sim_config_json=r[8],
                    total_return=r[9],
                    excess_total_return_vs_bh=r[10],
                    max_drawdown=r[11],
                    sharpe_ratio=r[12],
                    trade_count=r[13],
                    created_at=_ensure_utc(r[14]),  # type: ignore[arg-type]
                )
                for r in rows
            ]
