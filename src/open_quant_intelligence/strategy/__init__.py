"""Strategy module for Open Quant Intelligence V2.

Provides the foundational research strategy interfaces, immutable domain contracts,
point-in-time signal semantics, and auditable two-stage evaluator.
"""

from open_quant_intelligence.strategy.baseline import (
    V11_LONG_REASON,
    V11BaselineConfig,
    V11BaselineStrategy,
)
from open_quant_intelligence.strategy.contracts import (
    ChronologicalOrderError,
    EmptyDatasetError,
    EvaluationContext,
    GapPolicy,
    HeterogeneousSeriesError,
    IncompleteCandleError,
    InsufficientHistoryError,
    SnapshotConsistencyError,
    Strategy,
    StrategyCandle,
    StrategyConfig,
    StrategyContext,
    StrategyDataGapError,
    StrategyEvaluationError,
    StrategyOutputMismatchError,
    VerifiedSnapshot,
)
from open_quant_intelligence.strategy.evaluator import StrategyEvaluator
from open_quant_intelligence.strategy.exit_overlay import V11ExitOverlayConfig, V11ExitOverlayStrategy
from open_quant_intelligence.strategy.signals import (
    ReasonCode,
    ResearchSignal,
    StrategyDecision,
    StrategyOutput,
)

__all__ = [
    # Protocols and Configuration
    "Strategy",
    "StrategyConfig",
    "StrategyCandle",
    "StrategyContext",
    "EvaluationContext",
    "VerifiedSnapshot",
    "GapPolicy",
    # Signals and Outputs
    "ResearchSignal",
    "ReasonCode",
    "StrategyOutput",
    "StrategyDecision",
    # Evaluator
    "StrategyEvaluator",
    # V1.1 Baseline Strategy & Exit Overlay
    "V11_LONG_REASON",
    "V11BaselineConfig",
    "V11BaselineStrategy",
    "V11ExitOverlayConfig",
    "V11ExitOverlayStrategy",
    # Structured Exceptions
    "StrategyEvaluationError",
    "EmptyDatasetError",
    "InsufficientHistoryError",
    "IncompleteCandleError",
    "HeterogeneousSeriesError",
    "ChronologicalOrderError",
    "StrategyDataGapError",
    "SnapshotConsistencyError",
    "StrategyOutputMismatchError",
]
