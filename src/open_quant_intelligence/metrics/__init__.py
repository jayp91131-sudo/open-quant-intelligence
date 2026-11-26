"""Performance metrics and benchmarking package for Open Quant Intelligence V2 (M4)."""

from open_quant_intelligence.metrics.benchmark import BuyAndHoldBenchmark
from open_quant_intelligence.metrics.calculator import MetricsCalculator
from open_quant_intelligence.metrics.contracts import (
    BenchmarkComparison,
    MetricsError,
    PerformanceMetrics,
)

__all__ = [
    "BenchmarkComparison",
    "BuyAndHoldBenchmark",
    "MetricsCalculator",
    "MetricsError",
    "PerformanceMetrics",
]
