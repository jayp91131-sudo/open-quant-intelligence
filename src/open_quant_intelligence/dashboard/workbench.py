"""End-to-end M0-M6 research pipeline assembler for M7 dashboard."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Callable, Sequence

from open_quant_intelligence.dashboard.contracts import (
    DashboardError,
    DatasetSummary,
    ExperimentComparisonRow,
    ResearchBundle,
)
from open_quant_intelligence.data.quality import analyze_dataset_quality
from open_quant_intelligence.domain.candle import Candle
from open_quant_intelligence.domain.timeframe import parse_timeframe
from open_quant_intelligence.metrics.benchmark import BuyAndHoldBenchmark
from open_quant_intelligence.metrics.calculator import MetricsCalculator
from open_quant_intelligence.regimes.analyzer import RegimeAnalyzer
from open_quant_intelligence.regimes.contracts import RegimeConfig
from open_quant_intelligence.simulation.contracts import SimulationConfig
from open_quant_intelligence.simulation.engine import SimulationEngine
from open_quant_intelligence.storage.catalog import (
    CatalogDatasetRecord,
    CatalogExperimentRecord,
    DuckDBCatalog,
)
from open_quant_intelligence.storage.fingerprint import compute_content_fingerprint, compute_file_sha256
from open_quant_intelligence.storage.parquet_store import load_candles_from_parquet
from open_quant_intelligence.strategy.baseline import V11BaselineConfig, V11BaselineStrategy
from open_quant_intelligence.strategy.contracts import EvaluationContext, Strategy, StrategyConfig
from open_quant_intelligence.strategy.exit_overlay import V11ExitOverlayConfig, V11ExitOverlayStrategy
from open_quant_intelligence.validation.contracts import ValidationReport, ValidationSplitConfig
from open_quant_intelligence.validation.runner import ValidationRunner


class ResearchWorkbench:
    """Assembles complete, provenance-bound M0-M6 ResearchBundles and experiment comparisons."""

    @classmethod
    def list_datasets(cls, catalog: DuckDBCatalog) -> tuple[DatasetSummary, ...]:
        """Return committed dataset integrity summaries from DuckDBCatalog."""
        records = catalog.list_datasets()
        return tuple(cls._to_summary(r) for r in records)

    @classmethod
    def load_snapshot(
        cls,
        catalog: DuckDBCatalog,
        identifier: str,
    ) -> tuple[CatalogDatasetRecord, tuple[Candle, ...], EvaluationContext]:
        """Resolve a committed catalog snapshot, load its Parquet candles, and build EvaluationContext."""
        record = catalog.find_by_id_or_fingerprint(identifier)
        if record is None:
            raise DashboardError(f"Dataset snapshot '{identifier}' was not found in catalog.")
        if record.ingestion_status != "COMMITTED":
            raise DashboardError(
                f"Dataset snapshot '{record.snapshot_id}' is not committed (status={record.ingestion_status!r})."
            )
        if not record.file_path:
            raise DashboardError(f"Dataset snapshot '{record.snapshot_id}' has no Parquet file_path.")

        if record.file_sha256:
            try:
                actual_sha = compute_file_sha256(record.file_path)
            except OSError as exc:
                raise DashboardError(f"Parquet artifact unreadable for '{record.snapshot_id}': {exc}") from exc
            if actual_sha != record.file_sha256:
                raise DashboardError(
                    f"Parquet integrity verification failed for '{record.snapshot_id}': SHA-256 mismatch."
                )

        candles = load_candles_from_parquet(record.file_path)
        timeframe = parse_timeframe(record.timeframe)
        since_ms = int(record.requested_since.timestamp() * 1000)
        until_ms = int(record.requested_until.timestamp() * 1000)
        actual_fp = compute_content_fingerprint(
            candles,
            record.exchange_id,
            record.market_type,
            record.symbol,
            timeframe,
            since_ms,
            until_ms,
        )
        if actual_fp != record.content_fingerprint_sha256:
            raise DashboardError(f"Content fingerprint mismatch for '{record.snapshot_id}': Parquet contents altered.")
        quality = analyze_dataset_quality(candles, since_ms=since_ms, until_ms=until_ms, timeframe=timeframe)
        context = EvaluationContext.from_catalog(catalog, record.snapshot_id, quality)
        return record, candles, context

    @classmethod
    def _to_summary(cls, record: CatalogDatasetRecord) -> DatasetSummary:
        return DatasetSummary(
            snapshot_id=record.snapshot_id,
            dataset_identity=record.dataset_identity,
            exchange_id=record.exchange_id,
            market_type=record.market_type,
            symbol=record.symbol,
            timeframe=record.timeframe,
            ingestion_status=record.ingestion_status,
            record_count=record.record_count,
            expected_records=record.expected_records,
            gap_count=record.gap_count,
            content_fingerprint_sha256=record.content_fingerprint_sha256,
            actual_first_open=record.actual_first_open,
            actual_last_close=record.actual_last_close,
        )

    @classmethod
    def build_bundle(
        cls,
        *,
        experiment_label: str,
        candles: Sequence[Candle],
        context: EvaluationContext,
        dataset_record: CatalogDatasetRecord,
        strategy_factory: Callable[[StrategyConfig], Strategy],
        strategy_config: StrategyConfig,
        sim_config: SimulationConfig | None = None,
        candidate_configs: Sequence[StrategyConfig] | None = None,
        split_config: ValidationSplitConfig | None = None,
        regime_config: RegimeConfig | None = None,
        risk_free_rate_annual: float = 0.0,
        catalog: DuckDBCatalog | None = None,
        allow_repeated_holdout: bool = False,
    ) -> ResearchBundle:
        """Execute M2->M3->M4->M5->M6 on a verified M1 dataset snapshot."""
        if not experiment_label.strip():
            raise DashboardError("experiment_label must be non-empty.")

        sim_cfg = sim_config or SimulationConfig()
        strategy = strategy_factory(strategy_config)
        sim_report = SimulationEngine.run(candles, context, strategy, sim_cfg)
        metrics = MetricsCalculator.compute(sim_report, risk_free_rate_annual=risk_free_rate_annual)
        benchmark = BuyAndHoldBenchmark.compare(
            sim_report,
            candles,
            context,
            sim_cfg,
            align_to_strategy_start=True,
            strategy_minimum_history_candles=strategy.minimum_history_candles,
            risk_free_rate_annual=risk_free_rate_annual,
        )

        validation: ValidationReport | None = None
        if candidate_configs:
            validation = ValidationRunner.run(
                candles,
                context,
                strategy_factory,
                candidate_configs,
                sim_config=sim_cfg,
                split_config=split_config,
                risk_free_rate_annual=risk_free_rate_annual,
                catalog=catalog,
                allow_repeated_holdout=allow_repeated_holdout,
            )

        regimes = RegimeAnalyzer.analyze(candles, sim_report, regime_config)

        bundle = ResearchBundle(
            experiment_label=experiment_label,
            dataset=cls._to_summary(dataset_record),
            strategy_params=asdict(strategy_config),
            simulation=sim_report,
            metrics=metrics,
            benchmark=benchmark,
            validation=validation,
            regimes=regimes,
        )
        if catalog is not None:
            cls._persist_experiment(catalog, bundle, sim_cfg)
        return bundle

    @classmethod
    def _persist_experiment(
        cls,
        catalog: DuckDBCatalog,
        bundle: ResearchBundle,
        sim_cfg: SimulationConfig,
    ) -> None:
        raw_id = (
            f"{bundle.dataset.snapshot_id}:{bundle.experiment_label}:"
            f"{bundle.simulation.strategy_config_fingerprint}:{bundle.simulation.simulation_config_fingerprint}"
        )
        exp_id = f"exp_{hashlib.sha256(raw_id.encode('utf-8')).hexdigest()[:16]}"
        catalog.record_experiment_run(
            CatalogExperimentRecord(
                experiment_id=exp_id,
                experiment_label=bundle.experiment_label,
                snapshot_id=bundle.dataset.snapshot_id,
                strategy_id=bundle.simulation.strategy_id,
                strategy_version=bundle.simulation.strategy_version,
                strategy_config_fingerprint=bundle.simulation.strategy_config_fingerprint,
                simulation_config_fingerprint=bundle.simulation.simulation_config_fingerprint,
                strategy_params_json=json.dumps(bundle.strategy_params, sort_keys=True),
                sim_config_json=json.dumps(asdict(sim_cfg), sort_keys=True),
                total_return=bundle.metrics.total_return,
                excess_total_return_vs_bh=bundle.benchmark.excess_total_return,
                max_drawdown=bundle.metrics.max_drawdown,
                sharpe_ratio=bundle.metrics.sharpe_ratio,
                trade_count=bundle.metrics.trade_count,
                created_at=datetime.now(timezone.utc),
            )
        )

    @classmethod
    def replay_saved_experiments(
        cls,
        catalog: DuckDBCatalog,
        snapshot_identifier: str,
    ) -> tuple[ResearchBundle, ...]:
        """Replay persisted built-in experiments for a committed snapshot into ResearchBundles."""
        record, candles, context = cls.load_snapshot(catalog, snapshot_identifier)
        saved = catalog.list_experiment_runs(snapshot_id=record.snapshot_id)
        bundles: list[ResearchBundle] = []
        for exp in saved:
            params = json.loads(exp.strategy_params_json)
            sim_params = json.loads(exp.sim_config_json)
            sim_cfg = SimulationConfig(**sim_params)
            if exp.strategy_id == "v1_1_spot_scanner_baseline":
                cfg: StrategyConfig = V11BaselineConfig(**params)
                factory: Callable[[StrategyConfig], Strategy] = lambda c: V11BaselineStrategy(c)  # type: ignore[arg-type, return-value]  # noqa: E731
            elif exp.strategy_id == "v1_1_exit_overlay":
                cfg = V11ExitOverlayConfig(**params)
                factory = lambda c: V11ExitOverlayStrategy(c)  # type: ignore[arg-type, return-value]  # noqa: E731
            else:
                continue
            bundles.append(
                cls.build_bundle(
                    experiment_label=exp.experiment_label,
                    candles=candles,
                    context=context,
                    dataset_record=record,
                    strategy_factory=factory,
                    strategy_config=cfg,
                    sim_config=sim_cfg,
                )
            )
        return tuple(bundles)

    @classmethod
    def compare_experiments(cls, bundles: Sequence[ResearchBundle]) -> tuple[ExperimentComparisonRow, ...]:
        """Build side-by-side comparison rows across multiple ResearchBundles."""
        rows: list[ExperimentComparisonRow] = []
        for b in bundles:
            holdout_ret = b.validation.holdout_result.holdout_metrics.total_return if b.validation is not None else None
            rows.append(
                ExperimentComparisonRow(
                    experiment_label=b.experiment_label,
                    strategy_id=b.simulation.strategy_id,
                    strategy_config_fingerprint=b.simulation.strategy_config_fingerprint,
                    simulation_config_fingerprint=b.simulation.simulation_config_fingerprint,
                    total_return=b.metrics.total_return,
                    sharpe_ratio=b.metrics.sharpe_ratio,
                    max_drawdown=b.metrics.max_drawdown,
                    trade_count=b.metrics.trade_count,
                    excess_total_return_vs_bh=b.benchmark.excess_total_return,
                    holdout_return=holdout_ret,
                )
            )
        return tuple(rows)
