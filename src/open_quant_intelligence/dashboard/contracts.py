"""Immutable contracts for M7 research dashboard bundles and experiment comparisons."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from open_quant_intelligence.metrics.contracts import BenchmarkComparison, PerformanceMetrics
from open_quant_intelligence.regimes.contracts import RegimeAnalysisReport
from open_quant_intelligence.simulation.contracts import SimulationReport
from open_quant_intelligence.validation.contracts import ValidationReport


class DashboardError(Exception):
    """Base exception for M7 research dashboard errors."""


@dataclass(frozen=True, slots=True)
class DatasetSummary:
    """Data integrity and provenance summary of a committed catalog dataset."""

    snapshot_id: str
    dataset_identity: str
    exchange_id: str
    market_type: str
    symbol: str
    timeframe: str
    ingestion_status: str
    record_count: int
    expected_records: int
    gap_count: int
    content_fingerprint_sha256: str
    actual_first_open: datetime
    actual_last_close: datetime


@dataclass(frozen=True, slots=True)
class ExperimentComparisonRow:
    """Side-by-side summary row comparing multiple reproducible research runs."""

    experiment_label: str
    strategy_id: str
    strategy_config_fingerprint: str
    simulation_config_fingerprint: str
    total_return: float
    sharpe_ratio: float | None
    max_drawdown: float
    trade_count: int
    excess_total_return_vs_bh: float
    holdout_return: float | None


@dataclass(frozen=True, slots=True)
class ResearchBundle:
    """End-to-end M0-M6 research artifact bundle for M7 dashboard inspection."""

    experiment_label: str
    dataset: DatasetSummary
    strategy_params: dict[str, object]
    simulation: SimulationReport
    metrics: PerformanceMetrics
    benchmark: BenchmarkComparison
    validation: ValidationReport | None
    regimes: RegimeAnalysisReport
