"""Walk-forward candidate selection and single-shot holdout evaluation runner (M5)."""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Callable, Sequence

if TYPE_CHECKING:
    from open_quant_intelligence.storage.catalog import DuckDBCatalog

from open_quant_intelligence.domain.candle import Candle
from open_quant_intelligence.metrics.benchmark import BuyAndHoldBenchmark
from open_quant_intelligence.metrics.calculator import MetricsCalculator
from open_quant_intelligence.metrics.contracts import BenchmarkComparison, PerformanceMetrics
from open_quant_intelligence.simulation.contracts import SimulationConfig
from open_quant_intelligence.simulation.engine import SimulationEngine
from open_quant_intelligence.strategy.contracts import (
    EvaluationContext,
    GapPolicy,
    Strategy,
    StrategyCandle,
    StrategyConfig,
    StrategyContext,
)
from open_quant_intelligence.strategy.signals import ReasonCode, ResearchSignal, StrategyOutput
from open_quant_intelligence.validation.contracts import (
    ChronologicalSplitPlan,
    HoldoutLeakageError,
    HoldoutResult,
    ParameterSensitivityPoint,
    RobustnessReport,
    ValidationError,
    ValidationReport,
    ValidationSplitConfig,
    WalkForwardCandidateResult,
)
from open_quant_intelligence.validation.splits import ChronologicalSplitter

_DEFAULT_LIMITATIONS: tuple[str, ...] = (
    "Walk-forward evaluation uses historical OHLCV data without live order-book liquidity modeling.",
    "Single-shot holdout evaluation reduces selection bias but cannot guarantee future out-of-sample stationarity.",
    "Small closed-trade counts across short folds increase variance of Sharpe and return estimates.",
)


class ValidationRunner:
    """Runs leak-free walk-forward selection on development folds and single-shot holdout validation."""

    @classmethod
    def run(
        cls,
        candles: Sequence[Candle],
        context: EvaluationContext,
        strategy_factory: Callable[[StrategyConfig], Strategy],
        candidate_configs: Sequence[StrategyConfig],
        *,
        sim_config: SimulationConfig | None = None,
        split_config: ValidationSplitConfig | None = None,
        risk_free_rate_annual: float = 0.0,
        holdout_registry: set[tuple[str, str]] | None = None,
        catalog: DuckDBCatalog | None = None,
        allow_repeated_holdout: bool = False,
    ) -> ValidationReport:
        """Select best candidate strictly on development folds, then evaluate once on holdout."""
        if not candidate_configs:
            raise ValidationError("candidate_configs cannot be empty.")

        sim_cfg = sim_config or SimulationConfig()
        plan = ChronologicalSplitter.build_plan(candles, split_config)

        holdout_window_key = f"{plan.holdout_window.start_time.isoformat()}..{plan.holdout_window.end_time.isoformat()}"
        if holdout_registry is not None and not allow_repeated_holdout:
            holdout_key = (context.snapshot_id, holdout_window_key)
            if holdout_key in holdout_registry:
                raise HoldoutLeakageError(
                    f"Repeated holdout evaluation blocked for snapshot {context.snapshot_id} "
                    f"window {holdout_window_key}."
                )
            holdout_registry.add(holdout_key)

        claimed_holdout = False
        if catalog is not None and not allow_repeated_holdout:
            claimed_holdout = catalog.try_claim_holdout_evaluation(context.snapshot_id, holdout_window_key)
            if not claimed_holdout:
                raise HoldoutLeakageError(
                    f"Persistent holdout lock: snapshot {context.snapshot_id} window {holdout_window_key} "
                    "was already evaluated."
                )

        try:
            return cls._execute_validation(
                candles=candles,
                context=context,
                strategy_factory=strategy_factory,
                candidate_configs=candidate_configs,
                sim_cfg=sim_cfg,
                plan=plan,
                risk_free_rate_annual=risk_free_rate_annual,
                catalog=catalog,
                holdout_window_key=holdout_window_key,
            )
        except Exception:
            if claimed_holdout and catalog is not None:
                catalog.release_holdout_evaluation(context.snapshot_id, holdout_window_key)
            raise

    @classmethod
    def _execute_validation(
        cls,
        *,
        candles: Sequence[Candle],
        context: EvaluationContext,
        strategy_factory: Callable[[StrategyConfig], Strategy],
        candidate_configs: Sequence[StrategyConfig],
        sim_cfg: SimulationConfig,
        plan: ChronologicalSplitPlan,
        risk_free_rate_annual: float,
        catalog: DuckDBCatalog | None,
        holdout_window_key: str,
    ) -> ValidationReport:

        candidate_results: list[WalkForwardCandidateResult] = []
        for idx, cfg in enumerate(candidate_configs):
            strategy = strategy_factory(cfg)
            fold_metrics: list[PerformanceMetrics] = []
            for fold in plan.folds:
                report = SimulationEngine.run(
                    candles,
                    context,
                    strategy,
                    sim_cfg,
                    window=fold.test_window,
                )
                fold_metrics.append(MetricsCalculator.compute(report, risk_free_rate_annual=risk_free_rate_annual))

            mean_ret = sum(m.total_return for m in fold_metrics) / len(fold_metrics)
            sharpes = [m.sharpe_ratio for m in fold_metrics if m.sharpe_ratio is not None]
            mean_sharpe = (sum(sharpes) / len(sharpes)) if sharpes else None
            worst_dd = max(m.max_drawdown for m in fold_metrics)
            total_trades = sum(m.trade_count for m in fold_metrics)
            pos_folds = sum(1 for m in fold_metrics if m.total_return > 0.0)
            # Risk-adjusted selection score: mean out-of-fold return penalized by worst drawdown
            selection_score = mean_ret - 0.5 * worst_dd

            candidate_results.append(
                WalkForwardCandidateResult(
                    candidate_index=idx,
                    config_fingerprint=cfg.compute_fingerprint(),
                    params=asdict(cfg),
                    fold_metrics=tuple(fold_metrics),
                    mean_test_return=mean_ret,
                    mean_test_sharpe=mean_sharpe,
                    worst_test_drawdown=worst_dd,
                    total_test_trades=total_trades,
                    positive_return_folds=pos_folds,
                    selection_score=selection_score,
                )
            )

        # Select strictly on development walk-forward score (deterministic tie-break by candidate_index)
        best = max(candidate_results, key=lambda c: (c.selection_score, -c.candidate_index))
        best_cfg = candidate_configs[best.candidate_index]
        best_strategy = strategy_factory(best_cfg)

        # Single-shot holdout evaluation (never used for parameter selection)
        holdout_sim = SimulationEngine.run(
            candles,
            context,
            best_strategy,
            sim_cfg,
            window=plan.holdout_window,
        )
        holdout_metrics = MetricsCalculator.compute(holdout_sim, risk_free_rate_annual=risk_free_rate_annual)
        bh_sim = BuyAndHoldBenchmark.run(
            candles,
            context,
            sim_cfg,
            entry_bar_index=plan.holdout_start_idx,
        )
        # Re-run BH strictly on holdout window for apples-to-apples comparison
        bh_holdout_sim = SimulationEngine.run(
            candles,
            context,
            _HoldoutBHAdapter(bh_sim_entry_time=candles[plan.holdout_start_idx].close_time),
            sim_cfg,
            window=plan.holdout_window,
        )
        _ = bh_sim  # unused; kept logic clean via window-scoped BH below
        bh_holdout_metrics = MetricsCalculator.compute(bh_holdout_sim, risk_free_rate_annual=risk_free_rate_annual)

        comparison = BenchmarkComparison(
            strategy_metrics=holdout_metrics,
            benchmark_metrics=bh_holdout_metrics,
            aligned_start_index=plan.holdout_start_idx,
            excess_total_return=holdout_metrics.total_return - bh_holdout_metrics.total_return,
            excess_cagr=(
                (holdout_metrics.cagr - bh_holdout_metrics.cagr)
                if (holdout_metrics.cagr is not None and bh_holdout_metrics.cagr is not None)
                else None
            ),
            excess_max_drawdown=holdout_metrics.max_drawdown - bh_holdout_metrics.max_drawdown,
            excess_sharpe=(
                (holdout_metrics.sharpe_ratio - bh_holdout_metrics.sharpe_ratio)
                if (holdout_metrics.sharpe_ratio is not None and bh_holdout_metrics.sharpe_ratio is not None)
                else None
            ),
            benchmark_aligned_note="Buy-and-Hold aligned strictly to holdout window start.",
        )

        holdout_result = HoldoutResult(
            selected_candidate_index=best.candidate_index,
            selected_config_fingerprint=best.config_fingerprint,
            selected_params=best.params,
            holdout_metrics=holdout_metrics,
            benchmark_comparison=comparison,
            holdout_used_for_selection=False,
            holdout_start_time=plan.holdout_window.start_time,
            holdout_end_time=plan.holdout_window.end_time,
        )

        if catalog is not None:
            catalog.record_holdout_evaluation(
                context.snapshot_id,
                holdout_window_key,
                best.config_fingerprint,
            )

        # Robustness diagnostics
        mean_rets = [c.mean_test_return for c in candidate_results]
        if len(mean_rets) >= 2:
            avg_r = sum(mean_rets) / len(mean_rets)
            dispersion = math.sqrt(sum((r - avg_r) ** 2 for r in mean_rets) / (len(mean_rets) - 1))
        else:
            dispersion = 0.0

        sample_warnings: list[str] = []
        if best.total_test_trades < 30:
            sample_warnings.append(
                f"Selected candidate had only {best.total_test_trades} closed trades across development folds (< 30)."
            )
        if holdout_metrics.trade_count < 10:
            sample_warnings.append(f"Holdout window had only {holdout_metrics.trade_count} closed trades (< 10).")

        sensitivity = tuple(
            ParameterSensitivityPoint(
                config_fingerprint=c.config_fingerprint,
                params=c.params,
                mean_test_return=c.mean_test_return,
                worst_test_drawdown=c.worst_test_drawdown,
                total_test_trades=c.total_test_trades,
                selection_score=c.selection_score,
            )
            for c in candidate_results
        )

        robustness = RobustnessReport(
            candidate_count=len(candidate_results),
            fold_count=len(plan.folds),
            return_dispersion_across_candidates=dispersion,
            selected_positive_fold_ratio=best.positive_return_folds / len(plan.folds),
            parameter_sensitivity=sensitivity,
            sample_size_warnings=tuple(sample_warnings),
            methodology_limitations=_DEFAULT_LIMITATIONS,
        )

        return ValidationReport(
            dataset_identity=context.dataset_identity,
            dataset_content_fingerprint=context.content_fingerprint,
            snapshot_id=context.snapshot_id,
            split_plan=plan,
            candidate_results=tuple(candidate_results),
            holdout_result=holdout_result,
            robustness=robustness,
        )


@dataclass(frozen=True)
class _HoldoutBHConfig(StrategyConfig):
    pass


class _HoldoutBHAdapter:
    """Buy-and-Hold adapter that enters at the first bar inside the holdout window."""

    def __init__(self, bh_sim_entry_time: datetime | None) -> None:
        self._cfg = _HoldoutBHConfig()
        self._entry_time = bh_sim_entry_time

    @property
    def strategy_id(self) -> str:
        return "buy_and_hold_holdout"

    @property
    def version(self) -> str:
        return "1.0.0"

    @property
    def config(self) -> StrategyConfig:
        return self._cfg

    @property
    def minimum_history_candles(self) -> int:
        return 1

    @property
    def gap_policy(self) -> GapPolicy:
        return GapPolicy.REJECT_INTERNAL_GAPS

    def evaluate(self, history: Sequence[StrategyCandle], context: StrategyContext) -> StrategyOutput:
        target = history[-1]
        is_entry = self._entry_time is not None and target.close_time == self._entry_time
        sig = ResearchSignal.LONG if is_entry else ResearchSignal.HOLD
        rc = ReasonCode.LONG_SIGNAL_GENERATED if is_entry else ReasonCode.NO_CONDITION_MET
        return StrategyOutput(
            strategy_id=self.strategy_id,
            strategy_version=self.version,
            config_fingerprint=self._cfg.compute_fingerprint(),
            symbol=context.symbol,
            timeframe=context.timeframe,
            source_candle_open_time=target.open_time,
            source_candle_close_time=target.close_time,
            decision_time=target.close_time,
            signal=sig,
            reason_code=rc,
            metadata={},
        )
