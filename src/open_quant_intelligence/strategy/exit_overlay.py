"""Causal round-trip exit overlay strategy wrapping the V1.1 baseline entry rules."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Sequence

from open_quant_intelligence.domain.timeframe import SupportedTimeframe
from open_quant_intelligence.strategy.baseline import V11_LONG_REASON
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


def _validate_optional_positive_float(val: float, name: str, *, upper_exclusive: float | None = None) -> None:
    if (
        not isinstance(val, (int, float))
        or isinstance(val, bool)
        or math.isnan(val)
        or math.isinf(val)
        or val < 0.0
        or (upper_exclusive is not None and val >= upper_exclusive)
    ):
        bound = f" in [0, {upper_exclusive})" if upper_exclusive is not None else " >= 0"
        raise ValueError(f"{name} must be a finite number{bound}, got: {val!r}")


@dataclass(frozen=True)
class V11ExitOverlayConfig(StrategyConfig):
    """Immutable configuration for causal V1.1 entry + exit overlay strategy (0 disables a rule)."""

    volume_multiple: float = 2.0
    breakout_lookback: int = 20
    stop_loss_pct: float = 0.03
    take_profit_pct: float = 0.06
    max_holding_bars: int = 48

    def __post_init__(self) -> None:
        super().__post_init__()
        _validate_optional_positive_float(self.volume_multiple, "volume_multiple")
        if self.volume_multiple <= 0.0:
            raise ValueError(f"volume_multiple must be > 0, got: {self.volume_multiple!r}")
        if type(self.breakout_lookback) is not int or self.breakout_lookback < 1:
            raise ValueError(f"breakout_lookback must be an integer >= 1, got: {self.breakout_lookback!r}")
        _validate_optional_positive_float(self.stop_loss_pct, "stop_loss_pct", upper_exclusive=1.0)
        _validate_optional_positive_float(self.take_profit_pct, "take_profit_pct")
        if type(self.max_holding_bars) is not int or self.max_holding_bars < 0:
            raise ValueError(f"max_holding_bars must be an integer >= 0, got: {self.max_holding_bars!r}")


class V11ExitOverlayStrategy:
    """Stateless, causal round-trip strategy adding stop-loss, take-profit, and time-stop exits."""

    def __init__(self, config: V11ExitOverlayConfig | None = None) -> None:
        self._config = config or V11ExitOverlayConfig()

    @property
    def strategy_id(self) -> str:
        return "v1_1_exit_overlay"

    @property
    def version(self) -> str:
        return "1.0.0"

    @property
    def config(self) -> V11ExitOverlayConfig:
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
        """Evaluate causal 1h prefix ending at history[-1] and emit LONG, FLAT, or HOLD."""
        if context.timeframe != SupportedTimeframe.H1:
            raise StrategyEvaluationError(
                f"V11ExitOverlayStrategy supports only SupportedTimeframe.H1 ('1h'), got: {context.timeframe.value!r}."
            )
        min_hist = self.minimum_history_candles
        if len(history) < min_hist:
            raise InsufficientHistoryError(
                f"Available history count ({len(history)}) is strictly less than minimum_history_candles ({min_hist})."
            )

        alpha20 = 2.0 / 21.0
        alpha50 = 2.0 / 51.0
        alpha_rsi = 1.0 / 14.0

        ema20 = float(history[0].close)
        ema50 = float(history[0].close)
        avg_gain = 0.0
        avg_loss = 0.0

        in_position = False
        entry_fill_idx = -1
        entry_fill_price = 0.0

        lookback = self._config.breakout_lookback
        last_idx = len(history) - 1

        for k, candle in enumerate(history):
            close = float(candle.close)
            if k > 0:
                ema20 = alpha20 * close + (1.0 - alpha20) * ema20
                ema50 = alpha50 * close + (1.0 - alpha50) * ema50
                delta = close - float(history[k - 1].close)
                gain = delta if delta > 0.0 else 0.0
                loss = -delta if delta < 0.0 else 0.0
                if k == 1:
                    avg_gain = gain
                    avg_loss = loss
                else:
                    avg_gain = alpha_rsi * gain + (1.0 - alpha_rsi) * avg_gain
                    avg_loss = alpha_rsi * loss + (1.0 - alpha_rsi) * avg_loss

            if k < min_hist - 1:
                continue

            if avg_gain == 0.0 and avg_loss == 0.0:
                rsi14 = 50.0
            elif avg_loss == 0.0:
                rsi14 = 100.0
            elif avg_gain == 0.0:
                rsi14 = 0.0
            else:
                rsi14 = 100.0 - (100.0 / (1.0 + avg_gain / avg_loss))

            prior_vol_sum = sum(float(history[j].base_volume) for j in range(k - 20, k))
            avg_volume_20 = prior_vol_sum / 20.0
            relative_volume = (float(candle.base_volume) / avg_volume_20) if avg_volume_20 > 0.0 else None
            prior_high = max(float(history[j].high) for j in range(k - lookback, k))

            trend_ok = (close > ema50) and (ema20 > ema50)
            momentum_ok = 50.0 <= rsi14 <= 75.0
            volume_ok = relative_volume is not None and relative_volume >= self._config.volume_multiple
            breakout_ok = close > prior_high
            entry_ok = trend_ok and momentum_ok and volume_ok and breakout_ok

            if not in_position:
                if entry_ok:
                    if k == last_idx:
                        metadata: dict[str, MetadataScalar] = {
                            "ema20": ema20,
                            "ema50": ema50,
                            "rsi14": rsi14,
                            "prior_high": prior_high,
                            "legacy_reason": V11_LONG_REASON,
                        }
                        if relative_volume is not None:
                            metadata["relative_volume"] = relative_volume
                        return self._build_output(
                            candle,
                            context,
                            ResearchSignal.LONG,
                            ReasonCode.LONG_SIGNAL_GENERATED,
                            metadata,
                        )
                    in_position = True
                    entry_fill_idx = k + 1
                    entry_fill_price = float(history[k + 1].open)
            elif k >= entry_fill_idx:
                bars_held = k - entry_fill_idx + 1
                unrealized_ret = (close - entry_fill_price) / entry_fill_price
                exit_reason: str | None = None
                sl_pct = self._config.stop_loss_pct
                tp_pct = self._config.take_profit_pct
                if sl_pct > 0.0 and (close <= entry_fill_price * (1.0 - sl_pct) or unrealized_ret <= -sl_pct):
                    exit_reason = "STOP_LOSS"
                elif tp_pct > 0.0 and (close >= entry_fill_price * (1.0 + tp_pct) or unrealized_ret >= tp_pct):
                    exit_reason = "TAKE_PROFIT"
                elif self._config.max_holding_bars > 0 and bars_held >= self._config.max_holding_bars:
                    exit_reason = "MAX_HOLDING_BARS"

                if exit_reason is not None:
                    if k == last_idx:
                        return self._build_output(
                            candle,
                            context,
                            ResearchSignal.FLAT,
                            ReasonCode.FLAT_SIGNAL_GENERATED,
                            {
                                "exit_reason": exit_reason,
                                "entry_fill_price": entry_fill_price,
                                "bars_held": bars_held,
                                "unrealized_return_pct": unrealized_ret * 100.0,
                            },
                        )
                    in_position = False
                    entry_fill_idx = -1
                    entry_fill_price = 0.0

            if k == last_idx:
                return self._build_output(
                    candle,
                    context,
                    ResearchSignal.HOLD,
                    ReasonCode.NO_CONDITION_MET,
                    {
                        "in_position": in_position,
                        "ema20": ema20,
                        "ema50": ema50,
                        "rsi14": rsi14,
                    },
                )

        raise AssertionError("Unreachable: loop did not evaluate final candle.")

    def _build_output(
        self,
        candle: StrategyCandle,
        context: StrategyContext,
        signal: ResearchSignal,
        reason_code: str,
        metadata: dict[str, MetadataScalar],
    ) -> StrategyOutput:
        return StrategyOutput(
            strategy_id=self.strategy_id,
            strategy_version=self.version,
            config_fingerprint=self._config.compute_fingerprint(),
            symbol=context.symbol,
            timeframe=context.timeframe,
            source_candle_open_time=candle.open_time,
            source_candle_close_time=candle.close_time,
            decision_time=candle.close_time,
            signal=signal,
            reason_code=reason_code,
            metadata=metadata,
        )
