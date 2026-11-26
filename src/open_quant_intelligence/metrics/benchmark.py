"""Causal Buy-and-Hold benchmark runner and strategy comparison (M4)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from open_quant_intelligence.domain.candle import Candle
from open_quant_intelligence.metrics.calculator import MetricsCalculator
from open_quant_intelligence.metrics.contracts import BenchmarkComparison
from open_quant_intelligence.simulation.contracts import SimulationConfig, SimulationReport
from open_quant_intelligence.simulation.engine import SimulationEngine
from open_quant_intelligence.strategy.contracts import (
    EvaluationContext,
    GapPolicy,
    StrategyCandle,
    StrategyConfig,
    StrategyContext,
)
from open_quant_intelligence.strategy.signals import ReasonCode, ResearchSignal, StrategyOutput


@dataclass(frozen=True)
class _BuyAndHoldConfig(StrategyConfig):
    entry_bar_number: int = 1


class _BuyAndHoldStrategy:
    """Deterministic causal Buy-and-Hold strategy: emits LONG once at entry_bar_number, then HOLD."""

    def __init__(self, entry_bar_number: int = 1) -> None:
        self._cfg = _BuyAndHoldConfig(entry_bar_number=entry_bar_number)

    @property
    def strategy_id(self) -> str:
        return "buy_and_hold_benchmark"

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
        sig = ResearchSignal.LONG if len(history) == self._cfg.entry_bar_number else ResearchSignal.HOLD
        rc = ReasonCode.LONG_SIGNAL_GENERATED if sig == ResearchSignal.LONG else ReasonCode.NO_CONDITION_MET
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
            metadata={"entry_bar_number": self._cfg.entry_bar_number},
        )


class BuyAndHoldBenchmark:
    """Runs causal Buy-and-Hold on M3 SimulationEngine and compares against a strategy report."""

    @classmethod
    def run(
        cls,
        candles: Sequence[Candle],
        context: EvaluationContext,
        sim_config: SimulationConfig | None = None,
        *,
        entry_bar_index: int = 0,
    ) -> SimulationReport:
        """Simulate causal Buy-and-Hold entering at entry_bar_index + 1 open."""
        if entry_bar_index < 0:
            raise ValueError(f"entry_bar_index must be >= 0, got: {entry_bar_index}")
        strat = _BuyAndHoldStrategy(entry_bar_number=entry_bar_index + 1)
        return SimulationEngine.run(candles, context, strat, sim_config)

    @classmethod
    def compare(
        cls,
        strategy_report: SimulationReport,
        candles: Sequence[Candle],
        context: EvaluationContext,
        sim_config: SimulationConfig | None = None,
        *,
        align_to_strategy_start: bool = True,
        strategy_minimum_history_candles: int = 1,
        risk_free_rate_annual: float = 0.0,
    ) -> BenchmarkComparison:
        """Compare strategy SimulationReport against Buy-and-Hold under identical SimulationConfig."""
        entry_idx = max(0, strategy_minimum_history_candles - 1) if align_to_strategy_start else 0
        bh_report = cls.run(candles, context, sim_config, entry_bar_index=entry_idx)

        strat_metrics = MetricsCalculator.compute(strategy_report, risk_free_rate_annual=risk_free_rate_annual)
        bh_metrics = MetricsCalculator.compute(bh_report, risk_free_rate_annual=risk_free_rate_annual)

        excess_cagr = (
            (strat_metrics.cagr - bh_metrics.cagr)
            if (strat_metrics.cagr is not None and bh_metrics.cagr is not None)
            else None
        )
        excess_sharpe = (
            (strat_metrics.sharpe_ratio - bh_metrics.sharpe_ratio)
            if (strat_metrics.sharpe_ratio is not None and bh_metrics.sharpe_ratio is not None)
            else None
        )
        note = (
            f"Aligned Buy-and-Hold entry signal at bar index {entry_idx} (next-bar fill at index {entry_idx + 1} open)."
            if align_to_strategy_start
            else "Unaligned Buy-and-Hold entry signal at bar index 0 (next-bar fill at index 1 open)."
        )

        return BenchmarkComparison(
            strategy_metrics=strat_metrics,
            benchmark_metrics=bh_metrics,
            aligned_start_index=entry_idx,
            excess_total_return=strat_metrics.total_return - bh_metrics.total_return,
            excess_cagr=excess_cagr,
            excess_max_drawdown=strat_metrics.max_drawdown - bh_metrics.max_drawdown,
            excess_sharpe=excess_sharpe,
            benchmark_aligned_note=note,
        )
