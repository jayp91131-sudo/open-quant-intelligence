"""Immutable contracts and enums for M6 market regime research."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass
from datetime import datetime
from enum import Enum


class RegimeError(Exception):
    """Base exception for M6 market regime classification and analysis."""


class TrendRegime(str, Enum):
    """Causal trend direction state."""

    UPTREND = "UPTREND"
    DOWNTREND = "DOWNTREND"
    RANGE_BOUND = "RANGE_BOUND"


class VolatilityRegime(str, Enum):
    """Causal realized-volatility regime."""

    LOW_VOL = "LOW_VOL"
    NORMAL_VOL = "NORMAL_VOL"
    HIGH_VOL = "HIGH_VOL"


class MomentumRegime(str, Enum):
    """Causal RSI-14 momentum state."""

    BULLISH = "BULLISH"
    NEUTRAL = "NEUTRAL"
    BEARISH = "BEARISH"


class VolumeRegime(str, Enum):
    """Causal relative-volume participation state."""

    LOW_VOLUME = "LOW_VOLUME"
    NORMAL_VOLUME = "NORMAL_VOLUME"
    VOLUME_SURGE = "VOLUME_SURGE"
    INVALID = "INVALID"


class CompositeRegime(str, Enum):
    """Interpretable composite market regime combining trend and volatility."""

    UPTREND_LOW_VOL = "UPTREND_LOW_VOL"
    UPTREND_NORMAL_VOL = "UPTREND_NORMAL_VOL"
    UPTREND_HIGH_VOL = "UPTREND_HIGH_VOL"
    RANGE_LOW_VOL = "RANGE_LOW_VOL"
    RANGE_NORMAL_VOL = "RANGE_NORMAL_VOL"
    RANGE_HIGH_VOL = "RANGE_HIGH_VOL"
    DOWNTREND_LOW_VOL = "DOWNTREND_LOW_VOL"
    DOWNTREND_NORMAL_VOL = "DOWNTREND_NORMAL_VOL"
    DOWNTREND_HIGH_VOL = "DOWNTREND_HIGH_VOL"


@dataclass(frozen=True)
class RegimeConfig:
    """Deterministic causal thresholds for market regime classification."""

    trend_spread_threshold: float = 0.005
    vol_window: int = 20
    low_vol_multiplier: float = 0.75
    high_vol_multiplier: float = 1.50
    volume_surge_multiple: float = 2.0
    low_volume_multiple: float = 0.6

    def __post_init__(self) -> None:
        if not math.isfinite(self.trend_spread_threshold) or self.trend_spread_threshold <= 0.0:
            raise RegimeError("trend_spread_threshold must be > 0.")
        if type(self.vol_window) is not int or self.vol_window < 5:
            raise RegimeError("vol_window must be an integer >= 5.")
        if not (0.0 < self.low_vol_multiplier < self.high_vol_multiplier):
            raise RegimeError("Must satisfy 0 < low_vol_multiplier < high_vol_multiplier.")

    def compute_fingerprint(self) -> str:
        """Compute canonical SHA-256 fingerprint of regime config."""
        payload = json.dumps(asdict(self), sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
        return f"sha256:{hashlib.sha256(payload).hexdigest()}"


@dataclass(frozen=True, slots=True)
class RegimeBarState:
    """Causal regime classification for a single completed bar."""

    timestamp: datetime
    close_price: float
    ema20: float
    ema50: float
    ema_spread_pct: float
    rsi14: float | None
    realized_vol_20: float | None
    expanding_median_vol: float | None
    relative_volume: float | None
    trend_regime: TrendRegime
    volatility_regime: VolatilityRegime
    momentum_regime: MomentumRegime
    volume_regime: VolumeRegime
    composite_regime: CompositeRegime


@dataclass(frozen=True, slots=True)
class RegimeBreakdown:
    """Strategy performance summary within a single composite market regime."""

    regime: CompositeRegime
    bar_count: int
    bar_share: float
    mean_bar_return: float | None
    cumulative_bar_return: float
    trade_count: int
    trade_win_rate: float | None
    total_trade_net_pnl: float


@dataclass(frozen=True, slots=True)
class RegimeAnalysisReport:
    """Complete M6 causal regime classification and performance attribution report."""

    dataset_identity: str
    snapshot_id: str
    regime_config_fingerprint: str
    bar_states: tuple[RegimeBarState, ...]
    breakdowns: tuple[RegimeBreakdown, ...]
    ml_model_used: bool
    ml_justification_note: str
