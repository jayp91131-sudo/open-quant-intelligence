"""Migrated V1.1 Binance Spot scanner baseline strategy.

Implements the source-backed V1.1 baseline specification (`docs/V1_1_BASELINE_MIGRATION_SPEC.md`)
strictly against the OQI V2 M2 Strategy protocol without external indicator libraries or M3 logic.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Sequence

from open_quant_intelligence.domain.timeframe import SupportedTimeframe
from open_quant_intelligence.strategy.contracts import (
    GapPolicy,
    InsufficientHistoryError,
    StrategyCandle,
    StrategyConfig,
    StrategyContext,
    StrategyEvaluationError,
)
from open_quant_intelligence.strategy.signals import (
    MetadataScalar,
    ReasonCode,
    ResearchSignal,
    StrategyOutput,
)

V11_LONG_REASON = "EMA trend + RSI momentum + relative-volume surge + close breakout"


@dataclass(frozen=True)
class V11BaselineConfig(StrategyConfig):
    """Immutable configuration for the migrated V1.1 baseline strategy."""

    volume_multiple: float = 2.0
    breakout_lookback: int = 20

    def __post_init__(self) -> None:
        super().__post_init__()
        if (
            not isinstance(self.volume_multiple, (int, float))
            or isinstance(self.volume_multiple, bool)
            or math.isnan(self.volume_multiple)
            or math.isinf(self.volume_multiple)
            or self.volume_multiple <= 0
        ):
            raise ValueError(f"volume_multiple must be a finite number > 0, got: {self.volume_multiple!r}")
        if type(self.breakout_lookback) is not int or self.breakout_lookback < 1:
            raise ValueError(f"breakout_lookback must be an integer >= 1, got: {self.breakout_lookback!r}")


def _compute_ema_latest(closes: Sequence[float], span: int) -> float:
    """Compute Pandas-parity EMA with adjust=False (seeded at closes[0])."""
    alpha = 2.0 / (span + 1.0)
    one_minus_alpha = 1.0 - alpha
    ema = float(closes[0])
    for price in closes[1:]:
        ema = alpha * float(price) + one_minus_alpha * ema
    return ema


def _compute_rsi_14_latest(closes: Sequence[float]) -> float | None:
    """Compute Pandas-parity RSI(14) using ewm(alpha=1/14, adjust=False, min_periods=14)."""
    if len(closes) - 1 < 14:
        return None

    alpha = 1.0 / 14.0
    one_minus_alpha = 1.0 - alpha

    first_delta = float(closes[1]) - float(closes[0])
    avg_gain = first_delta if first_delta > 0.0 else 0.0
    avg_loss = -first_delta if first_delta < 0.0 else 0.0

    for idx in range(2, len(closes)):
        delta = float(closes[idx]) - float(closes[idx - 1])
        gain = delta if delta > 0.0 else 0.0
        loss = -delta if delta < 0.0 else 0.0
        avg_gain = alpha * gain + one_minus_alpha * avg_gain
        avg_loss = alpha * loss + one_minus_alpha * avg_loss

    if avg_gain == 0.0 and avg_loss == 0.0:
        return 50.0
    if avg_loss == 0.0:
        return 100.0
    if avg_gain == 0.0:
        return 0.0

    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


class V11BaselineStrategy:
    """Deterministic V1.1 scanner baseline strategy adapted to M2 contracts."""

    def __init__(self, config: V11BaselineConfig | None = None) -> None:
        self._config = config or V11BaselineConfig()

    @property
    def strategy_id(self) -> str:
        return "v1_1_spot_scanner_baseline"

    @property
    def version(self) -> str:
        return "1.1.0"

    @property
    def config(self) -> V11BaselineConfig:
        return self._config

    @property
    def minimum_history_candles(self) -> int:
        return max(60, self._config.breakout_lookback + 22)

    @property
    def gap_policy(self) -> GapPolicy:
        return GapPolicy.REJECT_INTERNAL_GAPS

    def evaluate(
        self,
        history: Sequence[StrategyCandle],
        context: StrategyContext,
    ) -> StrategyOutput:
        """Evaluate causal 1h candle prefix ending at history[-1] and emit LONG or HOLD."""
        if context.timeframe != SupportedTimeframe.H1:
            raise StrategyEvaluationError(
                f"V11BaselineStrategy supports only SupportedTimeframe.H1 ('1h'), got: {context.timeframe.value!r}."
            )
        if len(history) < self.minimum_history_candles:
            raise InsufficientHistoryError(
                f"Available history count ({len(history)}) is strictly less than "
                f"minimum_history_candles ({self.minimum_history_candles})."
            )

        closes = [c.close for c in history]
        latest = history[-1]

        ema20 = _compute_ema_latest(closes, span=20)
        ema50 = _compute_ema_latest(closes, span=50)
        rsi14 = _compute_rsi_14_latest(closes)
        if rsi14 is None:
            raise InsufficientHistoryError("Insufficient history for RSI(14) calculation.")

        prior_volumes = [c.base_volume for c in history[-21:-1]]
        avg_volume_20 = sum(prior_volumes) / 20.0
        relative_volume_valid = avg_volume_20 > 0.0
        relative_volume = (latest.base_volume / avg_volume_20) if relative_volume_valid else None

        lookback = self._config.breakout_lookback
        prior_high = max(c.high for c in history[-(lookback + 1) : -1])

        trend_ok = (latest.close > ema50) and (ema20 > ema50)
        momentum_ok = 50.0 <= rsi14 <= 75.0
        volume_ok = relative_volume is not None and relative_volume >= self._config.volume_multiple
        breakout_ok = latest.close > prior_high
        entry_ok = trend_ok and momentum_ok and volume_ok and breakout_ok

        metadata: dict[str, MetadataScalar] = {
            "ema20": ema20,
            "ema50": ema50,
            "rsi14": rsi14,
            "avg_volume_20": avg_volume_20,
            "relative_volume_valid": relative_volume_valid,
            "prior_high": prior_high,
            "trend_ok": trend_ok,
            "momentum_ok": momentum_ok,
            "volume_ok": volume_ok,
            "breakout_ok": breakout_ok,
        }
        if relative_volume is not None:
            metadata["relative_volume"] = relative_volume

        signal = ResearchSignal.LONG if entry_ok else ResearchSignal.HOLD
        reason_code = ReasonCode.LONG_SIGNAL_GENERATED if entry_ok else ReasonCode.NO_CONDITION_MET
        if entry_ok and relative_volume is not None:
            vol_score = min(30.0, max(0.0, (relative_volume - 1.0) * 10.0))
            rsi_score = min(25.0, max(0.0, rsi14 - 50.0))
            trend_score = 25.0 if trend_ok else 0.0
            breakout_score = 20.0 if breakout_ok else 0.0
            score = min(100.0, vol_score + rsi_score + trend_score + breakout_score)
            metadata["score"] = score
            metadata["legacy_reason"] = V11_LONG_REASON

        return StrategyOutput(
            strategy_id=self.strategy_id,
            strategy_version=self.version,
            config_fingerprint=self._config.compute_fingerprint(),
            symbol=context.symbol,
            timeframe=context.timeframe,
            source_candle_open_time=latest.open_time,
            source_candle_close_time=latest.close_time,
            decision_time=latest.close_time,
            signal=signal,
            reason_code=reason_code,
            metadata=metadata,
        )
