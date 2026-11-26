"""End-to-end M0-M6 research pipeline assembler for M7 dashboard."""

from __future__ import annotations

from dataclasses import asdict
from typing import Callable, Sequence

from open_quant_intelligence.dashboard.contracts import (
    DashboardError,
    DatasetSummary,
    ExperimentComparisonRow,
    ResearchBundle,
)
from open_quant_intelligence.domain.candle import Candle
from open_quant_intelligence.metrics.benchmark import BuyAndHoldBenchmark
from open_quant_intelligence.metrics.calculator import MetricsCalculator
from open_quant_intelligence.regimes.analyzer import RegimeAnalyzer
from open_quant_intelligence.regimes.contracts import RegimeConfig
from open_quant_intelligence.simulation.contracts import SimulationConfig
from open_quant_intelligence.simulation.engine import SimulationEngine
from open_quant_intelligence.storage.catalog import CatalogDatasetRecord, DuckDBCatalog
from open_quant_intelligence.strategy.contracts import EvaluationContext, Strategy, StrategyConfig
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
            )

        regimes = RegimeAnalyzer.analyze(candles, sim_report, regime_config)

        return ResearchBundle(
            experiment_label=experiment_label,
            dataset=cls._to_summary(dataset_record),
            strategy_params=asdict(strategy_config),
            simulation=sim_report,
            metrics=metrics,
            benchmark=benchmark,
            validation=validation,
            regimes=regimes,
        )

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
