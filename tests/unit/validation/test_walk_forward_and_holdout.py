"""Unit tests for M5 walk-forward, holdout protection, and robustness validation."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from open_quant_intelligence.domain.candle import Candle
from open_quant_intelligence.simulation import SimulationConfig
from open_quant_intelligence.strategy import V11BaselineConfig, V11BaselineStrategy
from open_quant_intelligence.validation import (
    ChronologicalSplitter,
    InsufficientValidationDataError,
    ValidationRunner,
    ValidationSplitConfig,
)
from tests.unit.strategy._catalog_helpers import commit_and_build_context

_EPOCH = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)


def _make_trend_candles(count: int) -> list[Candle]:
    candles: list[Candle] = []
    for idx in range(count):
        op_time = _EPOCH + timedelta(hours=idx)
        cl_time = op_time + timedelta(hours=1)
        base = 100.0 + (2.0 if idx % 3 != 0 else -1.0) + idx * 0.25
        op = candles[-1].close if candles else base
        vol = 260.0 if (idx >= 60 and idx % 25 == 0) else 100.0
        candles.append(
            Candle(
                exchange_id="binance",
                market_type="spot",
                symbol="BTC/USDT",
                timeframe="1h",
                open_time=op_time,
                close_time=cl_time,
                open=op,
                high=max(op, base) + 1.0,
                low=max(0.01, min(op, base) - 1.0),
                close=base,
                base_volume=vol,
                is_closed=True,
            )
        )
    return candles


def test_chronological_split_plan_has_zero_overlap_and_holdout_isolation() -> None:
    """Verify folds are strictly chronological and never overlap the final holdout window."""
    candles = _make_trend_candles(180)
    cfg = ValidationSplitConfig(holdout_fraction=0.2, n_folds=3, anchored=True, min_train_bars=60, min_test_bars=20)
    plan = ChronologicalSplitter.build_plan(candles, cfg)

    assert plan.total_bars == 180
    assert plan.holdout_bars == 36
    assert plan.development_bars == 144
    assert len(plan.folds) == 3

    for fold in plan.folds:
        assert fold.train_end_idx < fold.test_start_idx
        assert fold.test_end_idx < plan.holdout_start_idx
        assert fold.train_window.end_time < fold.test_window.start_time
        assert fold.test_window.end_time < plan.holdout_window.start_time

    with pytest.raises(InsufficientValidationDataError):
        ChronologicalSplitter.build_plan(candles[:50], cfg)


def test_walk_forward_selection_and_single_shot_holdout_determinism(tmp_path: Path) -> None:
    """Verify walk-forward candidate selection, holdout isolation, and parameter sensitivity."""
    candles = _make_trend_candles(180)
    _, _, ctx = commit_and_build_context(tmp_path, candles)

    candidates = [
        V11BaselineConfig(volume_multiple=1.8),
        V11BaselineConfig(volume_multiple=2.0),
        V11BaselineConfig(volume_multiple=2.5),
    ]
    split_cfg = ValidationSplitConfig(
        holdout_fraction=0.2,
        n_folds=3,
        anchored=True,
        min_train_bars=60,
        min_test_bars=20,
    )
    sim_cfg = SimulationConfig(initial_cash=10_000.0, fee_rate=0.001, slippage_rate=0.001)

    rep1 = ValidationRunner.run(
        candles,
        ctx,
        lambda c: V11BaselineStrategy(c),  # type: ignore[arg-type]
        candidates,
        sim_config=sim_cfg,
        split_config=split_cfg,
    )
    rep2 = ValidationRunner.run(
        candles,
        ctx,
        lambda c: V11BaselineStrategy(c),  # type: ignore[arg-type]
        candidates,
        sim_config=sim_cfg,
        split_config=split_cfg,
    )

    assert rep1 == rep2
    assert len(rep1.candidate_results) == 3
    assert rep1.holdout_result.holdout_used_for_selection is False
    assert rep1.robustness.candidate_count == 3
    assert rep1.robustness.fold_count == 3
    assert len(rep1.robustness.parameter_sensitivity) == 3
    assert len(rep1.robustness.methodology_limitations) >= 2
    assert len(rep1.robustness.sample_size_warnings) >= 1

    # Repeated holdout evaluation with a shared holdout_registry is blocked
    registry: set[tuple[str, str]] = set()
    ValidationRunner.run(
        candles,
        ctx,
        lambda c: V11BaselineStrategy(c),  # type: ignore[arg-type]
        [V11BaselineConfig(volume_multiple=2.0)],
        sim_config=sim_cfg,
        split_config=split_cfg,
        holdout_registry=registry,
    )
    from open_quant_intelligence.validation import HoldoutLeakageError

    with pytest.raises(HoldoutLeakageError, match="Repeated holdout evaluation blocked"):
        ValidationRunner.run(
            candles,
            ctx,
            lambda c: V11BaselineStrategy(c),  # type: ignore[arg-type]
            [V11BaselineConfig(volume_multiple=2.5)],
            sim_config=sim_cfg,
            split_config=split_cfg,
            holdout_registry=registry,
        )

    # Non-monotonic timestamps raise HoldoutLeakageError
    unsorted = list(candles)
    unsorted[10], unsorted[11] = unsorted[11], unsorted[10]
    with pytest.raises(HoldoutLeakageError, match="strictly chronologically ordered"):
        ChronologicalSplitter.build_plan(unsorted, split_cfg)

    # Persistent holdout lock backed by DuckDBCatalog blocks cross-run reuse
    catalog, _, _ = commit_and_build_context(tmp_path / "persistent", candles)
    ValidationRunner.run(
        candles,
        ctx,
        lambda c: V11BaselineStrategy(c),  # type: ignore[arg-type]
        [V11BaselineConfig(volume_multiple=2.0)],
        sim_config=sim_cfg,
        split_config=split_cfg,
        catalog=catalog,
    )
    with pytest.raises(HoldoutLeakageError, match="Persistent holdout lock"):
        ValidationRunner.run(
            candles,
            ctx,
            lambda c: V11BaselineStrategy(c),  # type: ignore[arg-type]
            [V11BaselineConfig(volume_multiple=2.5)],
            sim_config=sim_cfg,
            split_config=split_cfg,
            catalog=catalog,
        )
    # Explicit allow_repeated_holdout=True permits re-running when intentionally requested
    rerun = ValidationRunner.run(
        candles,
        ctx,
        lambda c: V11BaselineStrategy(c),  # type: ignore[arg-type]
        [V11BaselineConfig(volume_multiple=2.5)],
        sim_config=sim_cfg,
        split_config=split_cfg,
        catalog=catalog,
        allow_repeated_holdout=True,
    )
    assert rerun.holdout_result.holdout_used_for_selection is False

    # Cross-instance persistence: new DuckDBCatalog instance + different strategy family are still blocked
    from open_quant_intelligence.storage import DuckDBCatalog
    from open_quant_intelligence.strategy import V11ExitOverlayConfig, V11ExitOverlayStrategy

    reopened_catalog = DuckDBCatalog(catalog.db_path)
    with pytest.raises(HoldoutLeakageError, match="Persistent holdout lock"):
        ValidationRunner.run(
            candles,
            ctx,
            lambda c: V11ExitOverlayStrategy(c),  # type: ignore[arg-type]
            [V11ExitOverlayConfig(volume_multiple=2.0)],
            sim_config=sim_cfg,
            split_config=split_cfg,
            catalog=reopened_catalog,
        )


def test_persistent_holdout_concurrency_and_failure_recovery(tmp_path: Path) -> None:
    """Verify atomic holdout claim prevents concurrent reuse and releases lock on aborted run."""
    import threading

    from open_quant_intelligence.storage import DuckDBCatalog
    from open_quant_intelligence.validation import HoldoutLeakageError

    candles = _make_trend_candles(180)
    catalog, _, ctx = commit_and_build_context(tmp_path, candles)
    split_cfg = ValidationSplitConfig(
        holdout_fraction=0.2,
        n_folds=3,
        anchored=True,
        min_train_bars=60,
        min_test_bars=20,
    )
    sim_cfg = SimulationConfig(initial_cash=10_000.0, fee_rate=0.001, slippage_rate=0.001)

    # 1. Aborted run releases PENDING lock so subsequent valid run succeeds
    def _failing_factory(_cfg: object) -> V11BaselineStrategy:
        raise RuntimeError("Simulated candidate evaluation crash")

    with pytest.raises(RuntimeError, match="Simulated candidate evaluation crash"):
        ValidationRunner.run(
            candles,
            ctx,
            _failing_factory,  # type: ignore[arg-type]
            [V11BaselineConfig(volume_multiple=2.0)],
            sim_config=sim_cfg,
            split_config=split_cfg,
            catalog=catalog,
        )

    # 2. Concurrent validation attempts against same snapshot/window:
    # exactly one succeeds, one raises HoldoutLeakageError
    barrier = threading.Barrier(2)
    results: list[str] = []
    lock = threading.Lock()

    def _worker() -> None:
        cat = DuckDBCatalog(catalog.db_path)
        barrier.wait(timeout=10.0)
        try:
            ValidationRunner.run(
                candles,
                ctx,
                lambda c: V11BaselineStrategy(c),  # type: ignore[arg-type]
                [V11BaselineConfig(volume_multiple=2.0)],
                sim_config=sim_cfg,
                split_config=split_cfg,
                catalog=cat,
            )
            outcome = "ok"
        except HoldoutLeakageError:
            outcome = "blocked"
        with lock:
            results.append(outcome)

    t1 = threading.Thread(target=_worker)
    t2 = threading.Thread(target=_worker)
    t1.start()
    t2.start()
    t1.join(timeout=30.0)
    t2.join(timeout=30.0)

    assert sorted(results) == ["blocked", "ok"]
