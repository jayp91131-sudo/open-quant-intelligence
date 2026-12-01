"""Atomic Parquet storage writer and cross-platform no-clobber publisher."""

import ctypes
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import duckdb

from open_quant_intelligence.domain.candle import Candle
from open_quant_intelligence.storage.fingerprint import compute_file_sha256
from open_quant_intelligence.storage.manifest import (
    DurabilityMode,
    sync_directory,
)


class StorageError(Exception):
    """Base exception for storage errors."""


class DatasetPathCollisionError(StorageError, FileExistsError):
    """Raised when the target publication file already exists (no-clobber invariant)."""


RecoveryConflictError = DatasetPathCollisionError


class StagingRowMismatchError(StorageError):
    """Raised when staging file row count does not match admitted record count."""


def _validate_regular_parquet_path(path: Path, *, must_exist: bool) -> Path:
    """Reject symlinked or non-regular Parquet paths to mitigate filesystem redirection."""
    if path.is_symlink():
        raise StorageError(f"Symlinked Parquet path rejected for security: {path}")
    if must_exist:
        if not path.exists():
            raise StorageError(f"Parquet file does not exist: {path}")
        if not path.is_file():
            raise StorageError(f"Parquet path is not a regular file: {path}")
    return path


def write_staging_parquet(
    arg1: Any,
    arg2: Any,
    record_count: int | None = None,
) -> str | int:
    """Write validated candles to a temporary Parquet staging file via DuckDB.

    Accepts both (candles, staging_path) and (staging_path, candles).
    Flushes file to disk with fsync / _commit and verifies row count.
    """
    if isinstance(arg1, (str, Path)):
        path = Path(arg1)
        candles = arg2
    else:
        candles = arg1
        path = Path(arg2)

    path.parent.mkdir(parents=True, exist_ok=True)
    _validate_regular_parquet_path(path, must_exist=False)

    if not candles:
        return 0

    con = duckdb.connect(":memory:")
    try:
        con.execute("SET TimeZone = 'UTC'")
        # Register in-memory data
        con.execute(
            """
            CREATE TABLE stage_candles (
                exchange_id VARCHAR,
                market_type VARCHAR,
                symbol VARCHAR,
                timeframe VARCHAR,
                open_time TIMESTAMP,
                close_time TIMESTAMP,
                open DOUBLE,
                high DOUBLE,
                low DOUBLE,
                close DOUBLE,
                base_volume DOUBLE,
                quote_volume DOUBLE,
                trade_count BIGINT
            )
            """
        )
        row_tuples = [
            (
                c.exchange_id,
                c.market_type,
                c.symbol,
                c.timeframe,
                c.open_time,
                c.close_time,
                c.open,
                c.high,
                c.low,
                c.close,
                c.base_volume,
                c.quote_volume,
                c.trade_count,
            )
            for c in candles
        ]
        con.executemany(
            "INSERT INTO stage_candles VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            row_tuples,
        )
        # Export to Parquet with snappy compression
        escaped_path = str(path).replace("'", "''")
        con.execute(f"COPY stage_candles TO '{escaped_path}' (FORMAT PARQUET, COMPRESSION SNAPPY)")
    finally:
        con.close()

    # Flush file buffers to physical disk
    with open(path, "a+b") as f:
        f.flush()
        os.fsync(f.fileno())

    # Verify staging row count
    verify_con = duckdb.connect(":memory:")
    try:
        verify_con.execute("SET TimeZone = 'UTC'")
        escaped_path = str(path).replace("'", "''")
        res = verify_con.execute(f"SELECT count(*) FROM read_parquet('{escaped_path}')").fetchone()
        row_count = res[0] if res else 0
    finally:
        verify_con.close()

    if row_count != len(candles):
        raise StagingRowMismatchError(
            f"Staging Parquet row count ({row_count}) does not match admitted candles count ({len(candles)})."
        )

    if record_count is not None and row_count != record_count:
        raise AssertionError(
            f"Physical Parquet row count ({row_count}) does not match expected record_count ({record_count})."
        )

    return compute_file_sha256(path)


def publish_staging_file_no_clobber(
    staging_path: Path | str,
    target_path: Path | str,
    durability_mode: DurabilityMode | str = DurabilityMode.DEGRADED_ALLOWED,
) -> str:
    """Atomically publish staging Parquet file to target path without clobbering.

    Windows: Uses MoveFileExW with MOVEFILE_WRITE_THROUGH and omits MOVEFILE_REPLACE_EXISTING.
    POSIX: Uses os.link() followed by os.unlink(), with directory fsync.

    Raises:
        DatasetPathCollisionError: If target_path already exists.
        DurabilityError: If directory sync fails on POSIX and durability_mode is STRICT.
    """
    s_path = Path(staging_path)
    t_path = Path(target_path)
    t_path.parent.mkdir(parents=True, exist_ok=True)

    if t_path.exists():
        staging_sha = compute_file_sha256(s_path)
        target_sha = compute_file_sha256(t_path)
        if staging_sha == target_sha:
            try:
                s_path.unlink(missing_ok=True)
            except OSError:
                pass
            return target_sha
        else:
            raise DatasetPathCollisionError(
                f"Target file {t_path} already exists with content that differs from staging artifact."
            )

    if sys.platform == "win32":
        MOVEFILE_WRITE_THROUGH = 0x8
        # Call MoveFileExW directly via ctypes to ensure exact Win32 flags
        kernel32 = ctypes.windll.kernel32
        MoveFileExW = kernel32.MoveFileExW
        MoveFileExW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint32]
        MoveFileExW.restype = ctypes.c_bool

        success = MoveFileExW(str(s_path), str(t_path), MOVEFILE_WRITE_THROUGH)
        if not success:
            err = ctypes.GetLastError()
            ERROR_ALREADY_EXISTS = 183
            ERROR_FILE_EXISTS = 80
            if err in (ERROR_ALREADY_EXISTS, ERROR_FILE_EXISTS):
                raise DatasetPathCollisionError(f"Target file {t_path} already exists on filesystem.")
            raise OSError(f"Win32 MoveFileExW failed with error code: {err}")
    else:
        # POSIX hard link no-clobber
        try:
            os.link(str(s_path), str(t_path))
        except FileExistsError as e:
            raise DatasetPathCollisionError(f"Target file {t_path} already exists on filesystem.") from e

        # Unlink staging file
        os.unlink(str(s_path))

        # Parent directory sync
        sync_directory(t_path.parent, durability_mode=durability_mode)

    return compute_file_sha256(t_path)


def _to_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def load_candles_from_parquet(parquet_path: Path | str) -> tuple[Candle, ...]:
    """Load and validate canonical closed Candle objects ordered by open_time from a Parquet file."""
    path = _validate_regular_parquet_path(Path(parquet_path), must_exist=True)

    con = duckdb.connect(":memory:")
    try:
        con.execute("SET TimeZone = 'UTC'")
        escaped_path = str(path).replace("'", "''")
        rows = con.execute(
            f"""
            SELECT
                exchange_id, market_type, symbol, timeframe,
                open_time, close_time,
                open, high, low, close,
                base_volume, quote_volume, trade_count
            FROM read_parquet('{escaped_path}', hive_partitioning=false)
            ORDER BY open_time ASC
            """
        ).fetchall()
    finally:
        con.close()

    candles = [
        Candle(
            exchange_id=row[0],
            market_type=row[1],
            symbol=row[2],
            timeframe=row[3],
            open_time=_to_utc(row[4]),
            close_time=_to_utc(row[5]) if row[5] is not None else None,
            open=row[6],
            high=row[7],
            low=row[8],
            close=row[9],
            base_volume=row[10],
            quote_volume=row[11],
            trade_count=row[12],
            is_closed=True,
        )
        for row in rows
    ]
    return tuple(candles)
