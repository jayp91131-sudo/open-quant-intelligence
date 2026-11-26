"""Immutable contracts for M5 walk-forward, holdout, and robustness validation."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass
from datetime import datetime

from open_quant_intelligence.metrics.contracts import BenchmarkComparison, PerformanceMetrics
from open_quant_intelligence.simulation.contracts import TimeWindow


class ValidationError(Exception):
    """Base exception for M5 validation failures."""


class HoldoutLeakageError(ValidationError):
    """Raised if holdout boundaries overlap development folds or are used for selection."""


class InsufficientValidationDataError(ValidationError):
    """Raised when dataset length cannot satisfy requested chronological split constraints."""


@dataclass(frozen=True)
class ValidationSplitConfig:
    """Configuration for chronological development/holdout and walk-forward splitting."""

    holdout_fraction: float = 0.20
    n_folds: int = 3
    anchored: bool = True
    min_train_bars: int = 60
    min_test_bars: int = 20

    def __post_init__(self) -> None:
        if (
            not isinstance(self.holdout_fraction, (int, float))
            or isinstance(self.holdout_fraction, bool)
            or not math.isfinite(self.holdout_fraction)
            or self.holdout_fraction <= 0.0
            or self.holdout_fraction >= 0.5
        ):
            raise ValidationError(f"holdout_fraction must be in (0.0, 0.5), got: {self.holdout_fraction!r}")
        if type(self.n_folds) is not int or self.n_folds < 2:
            raise ValidationError(f"n_folds must be an integer >= 2, got: {self.n_folds!r}")
        if not isinstance(self.anchored, bool):
            raise ValidationError("anchored must be a bool.")
        if type(self.min_train_bars) is not int or self.min_train_bars < 1:
            raise ValidationError(f"min_train_bars must be >= 1, got: {self.min_train_bars!r}")
        if type(self.min_test_bars) is not int or self.min_test_bars < 2:
            raise ValidationError(f"min_test_bars must be >= 2, got: {self.min_test_bars!r}")

    def compute_fingerprint(self) -> str:
        """Compute canonical SHA-256 fingerprint of split configuration."""
        payload = json.dumps(asdict(self), sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
        return f"sha256:{hashlib.sha256(payload).hexdigest()}"


@dataclass(frozen=True, slots=True)
class ChronologicalFold:
    """Single non-overlapping chronological walk-forward fold within development data."""

    fold_index: int
    train_start_idx: int
    train_end_idx: int
    test_start_idx: int
    test_end_idx: int
    train_window: TimeWindow
    test_window: TimeWindow
    train_bars: int
    test_bars: int


@dataclass(frozen=True, slots=True)
class ChronologicalSplitPlan:
    """Complete chronological split plan separating development folds from untouched holdout."""

    total_bars: int
    development_bars: int
    holdout_bars: int
    holdout_start_idx: int
    holdout_end_idx: int
    holdout_window: TimeWindow
    folds: tuple[ChronologicalFold, ...]
    split_config_fingerprint: str


@dataclass(frozen=True, slots=True)
class WalkForwardCandidateResult:
    """Out-of-fold walk-forward evaluation result for one candidate strategy configuration."""

    candidate_index: int
    config_fingerprint: str
    params: dict[str, object]
    fold_metrics: tuple[PerformanceMetrics, ...]
    mean_test_return: float
    mean_test_sharpe: float | None
    worst_test_drawdown: float
    total_test_trades: int
    positive_return_folds: int
    selection_score: float


@dataclass(frozen=True, slots=True)
class HoldoutResult:
    """Single-shot evaluation of the selected candidate on the untouched holdout window."""

    selected_candidate_index: int
    selected_config_fingerprint: str
    selected_params: dict[str, object]
    holdout_metrics: PerformanceMetrics
    benchmark_comparison: BenchmarkComparison
    holdout_used_for_selection: bool
    holdout_start_time: datetime
    holdout_end_time: datetime


@dataclass(frozen=True, slots=True)
class ParameterSensitivityPoint:
    """Parameter sensitivity summary entry across development walk-forward folds."""

    config_fingerprint: str
    params: dict[str, object]
    mean_test_return: float
    worst_test_drawdown: float
    total_test_trades: int
    selection_score: float


@dataclass(frozen=True, slots=True)
class RobustnessReport:
    """Robustness diagnostics, sample-size warnings, and methodology limitations."""

    candidate_count: int
    fold_count: int
    return_dispersion_across_candidates: float
    selected_positive_fold_ratio: float
    parameter_sensitivity: tuple[ParameterSensitivityPoint, ...]
    sample_size_warnings: tuple[str, ...]
    methodology_limitations: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ValidationReport:
    """Reproducible, provenance-bound M5 validation report."""

    dataset_identity: str
    dataset_content_fingerprint: str
    snapshot_id: str
    split_plan: ChronologicalSplitPlan
    candidate_results: tuple[WalkForwardCandidateResult, ...]
    holdout_result: HoldoutResult
    robustness: RobustnessReport
