"""Causal, zero-leakage rule-based market regime classifier (M6)."""

from __future__ import annotations

import math
from statistics import median
from typing import Sequence

from open_quant_intelligence.domain.candle import Candle
from open_quant_intelligence.regimes.contracts import (
    CompositeRegime,
    MomentumRegime,
    RegimeBarState,
    RegimeConfig,
    RegimeError,
    TrendRegime,
    VolatilityRegime,
    VolumeRegime,
)
from open_quant_intelligence.strategy.baseline import _compute_ema_latest, _compute_rsi_14_latest


def _composite_for(trend: TrendRegime, vol: VolatilityRegime) -> CompositeRegime:
    if trend == TrendRegime.UPTREND:
        if vol == VolatilityRegime.LOW_VOL:
            return CompositeRegime.UPTREND_LOW_VOL
        if vol == VolatilityRegime.HIGH_VOL:
            return CompositeRegime.UPTREND_HIGH_VOL
        return CompositeRegime.UPTREND_NORMAL_VOL
    if trend == TrendRegime.DOWNTREND:
        if vol == VolatilityRegime.LOW_VOL:
            return CompositeRegime.DOWNTREND_LOW_VOL
        if vol == VolatilityRegime.HIGH_VOL:
            return CompositeRegime.DOWNTREND_HIGH_VOL
        return CompositeRegime.DOWNTREND_NORMAL_VOL
    if vol == VolatilityRegime.LOW_VOL:
        return CompositeRegime.RANGE_LOW_VOL
    if vol == VolatilityRegime.HIGH_VOL:
        return CompositeRegime.RANGE_HIGH_VOL
    return CompositeRegime.RANGE_NORMAL_VOL


class RegimeClassifier:
    """Classifies each candle bar causally using only prefix data up to that bar."""

    @classmethod
    def classify_series(
        cls,
        candles: Sequence[Candle],
        config: RegimeConfig | None = None,
    ) -> tuple[RegimeBarState, ...]:
        """Classify every bar causally (state at bar t depends strictly on candles[:t+1])."""
        if not candles:
            raise RegimeError("Cannot classify regimes on an empty candle sequence.")
        cfg = config or RegimeConfig()

        closes: list[float] = []
        bar_returns: list[float] = []
        vol_history: list[float] = []
        states: list[RegimeBarState] = []

        for idx, candle in enumerate(candles):
            if candle.close_time is None:
                raise RegimeError(f"Candle at index {idx} missing close_time.")
            closes.append(candle.close)
            if idx > 0 and closes[idx - 1] > 0.0:
                bar_returns.append((closes[idx] - closes[idx - 1]) / closes[idx - 1])

            ema20 = _compute_ema_latest(closes, span=20)
            ema50 = _compute_ema_latest(closes, span=50)
            ema_spread = (ema20 - ema50) / ema50 if ema50 > 0.0 else 0.0

            if ema_spread >= cfg.trend_spread_threshold and candle.close > ema50:
                trend = TrendRegime.UPTREND
            elif ema_spread <= -cfg.trend_spread_threshold and candle.close < ema50:
                trend = TrendRegime.DOWNTREND
            else:
                trend = TrendRegime.RANGE_BOUND

            rsi14 = _compute_rsi_14_latest(closes)
            if rsi14 is None:
                mom = MomentumRegime.NEUTRAL
            elif rsi14 >= 55.0:
                mom = MomentumRegime.BULLISH
            elif rsi14 <= 45.0:
                mom = MomentumRegime.BEARISH
            else:
                mom = MomentumRegime.NEUTRAL

            realized_vol: float | None = None
            med_vol: float | None = None
            if len(bar_returns) >= cfg.vol_window:
                window_rets = bar_returns[-cfg.vol_window :]
                mean_r = sum(window_rets) / cfg.vol_window
                var_r = sum((r - mean_r) ** 2 for r in window_rets) / (cfg.vol_window - 1)
                realized_vol = math.sqrt(var_r)
                vol_history.append(realized_vol)
                med_vol = float(median(vol_history))

            if realized_vol is None or med_vol is None or med_vol <= 0.0:
                vol_reg = VolatilityRegime.NORMAL_VOL
            elif realized_vol <= med_vol * cfg.low_vol_multiplier:
                vol_reg = VolatilityRegime.LOW_VOL
            elif realized_vol >= med_vol * cfg.high_vol_multiplier:
                vol_reg = VolatilityRegime.HIGH_VOL
            else:
                vol_reg = VolatilityRegime.NORMAL_VOL

            rel_vol: float | None = None
            if idx >= 20:
                avg_v = sum(candles[j].base_volume for j in range(idx - 20, idx)) / 20.0
                if avg_v > 0.0:
                    rel_vol = candle.base_volume / avg_v

            if rel_vol is None:
                vol_part = VolumeRegime.INVALID
            elif rel_vol >= cfg.volume_surge_multiple:
                vol_part = VolumeRegime.VOLUME_SURGE
            elif rel_vol <= cfg.low_volume_multiple:
                vol_part = VolumeRegime.LOW_VOLUME
            else:
                vol_part = VolumeRegime.NORMAL_VOLUME

            states.append(
                RegimeBarState(
                    timestamp=candle.close_time,
                    close_price=candle.close,
                    ema20=ema20,
                    ema50=ema50,
                    ema_spread_pct=ema_spread,
                    rsi14=rsi14,
                    realized_vol_20=realized_vol,
                    expanding_median_vol=med_vol,
                    relative_volume=rel_vol,
                    trend_regime=trend,
                    volatility_regime=vol_reg,
                    momentum_regime=mom,
                    volume_regime=vol_part,
                    composite_regime=_composite_for(trend, vol_reg),
                )
            )

        return tuple(states)
