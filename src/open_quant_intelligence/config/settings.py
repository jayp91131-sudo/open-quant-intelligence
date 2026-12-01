"""Typed settings, risk limits, and local `.env` persistence (secrets never exposed in public dicts)."""

from __future__ import annotations

import math
import os
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

M8_EXECUTION_FROZEN: bool = True


class ExecutionMode(str, Enum):
    """Execution routing mode."""

    PAPER = "paper"
    TESTNET = "testnet"
    LIVE = "live"


def _parse_bool(raw: str | bool | None, default: bool = False) -> bool:
    if isinstance(raw, bool):
        return raw
    if raw is None:
        return default
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


def _mask_secret(secret: str) -> str:
    clean = secret.strip()
    if not clean:
        return ""
    if len(clean) <= 8:
        return "*" * len(clean)
    return f"{clean[:4]}...{clean[-4:]}"


def _validate_positive_finite(val: float, name: str, *, upper_inclusive: float | None = None) -> None:
    if not isinstance(val, (int, float)) or isinstance(val, bool) or not math.isfinite(val) or val <= 0.0:
        raise ValueError(f"{name} must be a finite number > 0, got: {val!r}")
    if upper_inclusive is not None and val > upper_inclusive:
        raise ValueError(f"{name} must be <= {upper_inclusive}, got: {val!r}")


@dataclass(frozen=True)
class AppSettings:
    """Validated runtime settings for research, Binance Spot API, and risk controls."""

    binance_mode: ExecutionMode = ExecutionMode.PAPER
    binance_api_key: str = ""
    binance_api_secret: str = ""
    symbol: str = "BTC/USDT"
    timeframe: str = "1h"
    strategy: str = "v11_exit_overlay"
    volume_multiple: float = 2.0
    breakout_lookback: int = 20
    stop_loss_pct: float = 0.03
    take_profit_pct: float = 0.06
    max_holding_bars: int = 48
    max_trade_quote_usdt: float = 100.0
    max_exposure_fraction: float = 0.25
    daily_loss_cap_usdt: float = 50.0
    max_drawdown_pct: float = 0.10
    kill_switch_engaged: bool = True
    live_trading_armed: bool = False
    auto_trade_enabled: bool = False
    auto_poll_seconds: int = 60
    auto_upgrade_enabled: bool = False
    auto_upgrade_interval_hours: int = 24
    auto_upgrade_lookback_days: int = 30

    def __post_init__(self) -> None:
        mode = self.binance_mode
        if not isinstance(mode, ExecutionMode):
            object.__setattr__(self, "binance_mode", ExecutionMode(str(mode).strip().lower()))
        if not self.symbol.strip() or "/" not in self.symbol:
            raise ValueError(f"symbol must be in BASE/QUOTE format (e.g. BTC/USDT), got: {self.symbol!r}")
        if self.timeframe not in {"1m", "5m", "15m", "30m", "1h", "4h", "1d"}:
            raise ValueError(f"Unsupported timeframe: {self.timeframe!r}")
        if self.strategy not in {"v11_baseline", "v11_exit_overlay"}:
            raise ValueError(f"Unsupported strategy: {self.strategy!r}")
        _validate_positive_finite(self.volume_multiple, "volume_multiple")
        if type(self.breakout_lookback) is not int or self.breakout_lookback < 1:
            raise ValueError(f"breakout_lookback must be int >= 1, got: {self.breakout_lookback!r}")
        if not isinstance(self.stop_loss_pct, (int, float)) or isinstance(self.stop_loss_pct, bool):
            raise ValueError("stop_loss_pct must be numeric.")
        if not math.isfinite(self.stop_loss_pct) or not (0.0 <= self.stop_loss_pct < 1.0):
            raise ValueError(f"stop_loss_pct must be in [0.0, 1.0), got: {self.stop_loss_pct!r}")
        if not isinstance(self.take_profit_pct, (int, float)) or isinstance(self.take_profit_pct, bool):
            raise ValueError("take_profit_pct must be numeric.")
        if not math.isfinite(self.take_profit_pct) or self.take_profit_pct < 0.0:
            raise ValueError(f"take_profit_pct must be >= 0.0, got: {self.take_profit_pct!r}")
        if type(self.max_holding_bars) is not int or self.max_holding_bars < 0:
            raise ValueError(f"max_holding_bars must be int >= 0, got: {self.max_holding_bars!r}")
        _validate_positive_finite(self.max_trade_quote_usdt, "max_trade_quote_usdt")
        _validate_positive_finite(self.max_exposure_fraction, "max_exposure_fraction", upper_inclusive=1.0)
        _validate_positive_finite(self.daily_loss_cap_usdt, "daily_loss_cap_usdt")
        _validate_positive_finite(self.max_drawdown_pct, "max_drawdown_pct", upper_inclusive=0.99)
        if type(self.auto_poll_seconds) is not int or not (5 <= self.auto_poll_seconds <= 86400):
            raise ValueError(f"auto_poll_seconds must be int in [5, 86400], got: {self.auto_poll_seconds!r}")
        if type(self.auto_upgrade_interval_hours) is not int or not (1 <= self.auto_upgrade_interval_hours <= 720):
            raise ValueError(
                f"auto_upgrade_interval_hours must be int in [1, 720], got: {self.auto_upgrade_interval_hours!r}"
            )
        if type(self.auto_upgrade_lookback_days) is not int or not (7 <= self.auto_upgrade_lookback_days <= 365):
            raise ValueError(
                f"auto_upgrade_lookback_days must be int in [7, 365], got: {self.auto_upgrade_lookback_days!r}"
            )

    def to_public_dict(self) -> dict[str, Any]:
        """Return settings dictionary with API credentials redacted."""
        return {
            "binance_mode": self.binance_mode.value,
            "has_api_key": bool(self.binance_api_key.strip()),
            "has_api_secret": bool(self.binance_api_secret.strip()),
            "api_key_masked": _mask_secret(self.binance_api_key),
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "strategy": self.strategy,
            "volume_multiple": self.volume_multiple,
            "breakout_lookback": self.breakout_lookback,
            "stop_loss_pct": self.stop_loss_pct,
            "take_profit_pct": self.take_profit_pct,
            "max_holding_bars": self.max_holding_bars,
            "max_trade_quote_usdt": self.max_trade_quote_usdt,
            "max_exposure_fraction": self.max_exposure_fraction,
            "daily_loss_cap_usdt": self.daily_loss_cap_usdt,
            "max_drawdown_pct": self.max_drawdown_pct,
            "kill_switch_engaged": self.kill_switch_engaged,
            "live_trading_armed": self.live_trading_armed,
            "auto_trade_enabled": self.auto_trade_enabled,
            "auto_poll_seconds": self.auto_poll_seconds,
            "auto_upgrade_enabled": self.auto_upgrade_enabled,
            "auto_upgrade_interval_hours": self.auto_upgrade_interval_hours,
            "auto_upgrade_lookback_days": self.auto_upgrade_lookback_days,
        }


class SettingsStore:
    """Loads and persists AppSettings to a local git-ignored `.env` file."""

    def __init__(self, env_path: Path | str = ".env") -> None:
        self.env_path = Path(env_path)

    def _read_env_file(self) -> dict[str, str]:
        values: dict[str, str] = {}
        if not self.env_path.exists():
            return values
        for raw_line in self.env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key:
                values[key] = val
        return values

    def load(self, *, prefer_env_vars: bool = False) -> AppSettings:
        """Load AppSettings; enforces M8 execution freeze (no stored keys, no auto-trade/live)."""
        file_vals = self._read_env_file()

        def _get(key: str, default: str) -> str:
            if prefer_env_vars:
                return os.environ.get(key, file_vals.get(key, default))
            return file_vals.get(key, os.environ.get(key, default))

        return AppSettings(
            binance_mode=ExecutionMode.PAPER
            if M8_EXECUTION_FROZEN
            else ExecutionMode(_get("BINANCE_MODE", "paper").strip().lower()),
            binance_api_key="",
            binance_api_secret="",
            symbol=_get("OQI_SYMBOL", "BTC/USDT").strip(),
            timeframe=_get("OQI_TIMEFRAME", "1h").strip(),
            strategy=_get("OQI_STRATEGY", "v11_exit_overlay").strip(),
            volume_multiple=float(_get("OQI_VOLUME_MULTIPLE", "2.0")),
            breakout_lookback=int(_get("OQI_BREAKOUT_LOOKBACK", "20")),
            stop_loss_pct=float(_get("OQI_STOP_LOSS_PCT", "0.03")),
            take_profit_pct=float(_get("OQI_TAKE_PROFIT_PCT", "0.06")),
            max_holding_bars=int(_get("OQI_MAX_HOLDING_BARS", "48")),
            max_trade_quote_usdt=float(_get("OQI_MAX_TRADE_QUOTE_USDT", "100.0")),
            max_exposure_fraction=float(_get("OQI_MAX_EXPOSURE_FRACTION", "0.25")),
            daily_loss_cap_usdt=float(_get("OQI_DAILY_LOSS_CAP_USDT", "50.0")),
            max_drawdown_pct=float(_get("OQI_MAX_DRAWDOWN_PCT", "0.10")),
            kill_switch_engaged=True if M8_EXECUTION_FROZEN else _parse_bool(_get("OQI_KILL_SWITCH", "true")),
            live_trading_armed=False,
            auto_trade_enabled=False,
            auto_poll_seconds=int(_get("OQI_AUTO_POLL_SECONDS", "60")),
            auto_upgrade_enabled=False,
            auto_upgrade_interval_hours=int(_get("OQI_AUTO_UPGRADE_INTERVAL_HOURS", "24")),
            auto_upgrade_lookback_days=int(_get("OQI_AUTO_UPGRADE_LOOKBACK_DAYS", "30")),
        )

    def save(self, settings: AppSettings) -> None:
        """Persist non-secret AppSettings to local `.env` with M8 freeze locks enforced."""
        existing = self._read_env_file()
        existing.update(
            {
                "BINANCE_MODE": ExecutionMode.PAPER.value if M8_EXECUTION_FROZEN else settings.binance_mode.value,
                "BINANCE_API_KEY": "",
                "BINANCE_API_SECRET": "",
                "OQI_SYMBOL": settings.symbol,
                "OQI_TIMEFRAME": settings.timeframe,
                "OQI_STRATEGY": settings.strategy,
                "OQI_VOLUME_MULTIPLE": str(settings.volume_multiple),
                "OQI_BREAKOUT_LOOKBACK": str(settings.breakout_lookback),
                "OQI_STOP_LOSS_PCT": str(settings.stop_loss_pct),
                "OQI_TAKE_PROFIT_PCT": str(settings.take_profit_pct),
                "OQI_MAX_HOLDING_BARS": str(settings.max_holding_bars),
                "OQI_MAX_TRADE_QUOTE_USDT": str(settings.max_trade_quote_usdt),
                "OQI_MAX_EXPOSURE_FRACTION": str(settings.max_exposure_fraction),
                "OQI_DAILY_LOSS_CAP_USDT": str(settings.daily_loss_cap_usdt),
                "OQI_MAX_DRAWDOWN_PCT": str(settings.max_drawdown_pct),
                "OQI_KILL_SWITCH": "true" if (M8_EXECUTION_FROZEN or settings.kill_switch_engaged) else "false",
                "OQI_LIVE_TRADING_ARMED": "false",
                "OQI_AUTO_TRADE_ENABLED": "false",
                "OQI_AUTO_POLL_SECONDS": str(settings.auto_poll_seconds),
                "OQI_AUTO_UPGRADE_ENABLED": "false",
                "OQI_AUTO_UPGRADE_INTERVAL_HOURS": str(settings.auto_upgrade_interval_hours),
                "OQI_AUTO_UPGRADE_LOOKBACK_DAYS": str(settings.auto_upgrade_lookback_days),
            }
        )
        lines = [
            "# Open Quant Intelligence — M8 Frozen Settings (No Credentials / No Auto-Trade)",
            *[f"{k}={v}" for k, v in existing.items()],
        ]
        self.env_path.parent.mkdir(parents=True, exist_ok=True)
        self.env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        if os.name == "posix":
            os.chmod(self.env_path, 0o600)

    def update_from_payload(self, payload: dict[str, Any]) -> AppSettings:
        """Apply partial updates while rejecting credential storage or frozen M8 execution flags."""
        if M8_EXECUTION_FROZEN:
            new_key = payload.get("binance_api_key")
            new_secret = payload.get("binance_api_secret")
            if (isinstance(new_key, str) and new_key.strip()) or (isinstance(new_secret, str) and new_secret.strip()):
                raise ValueError("M8 freeze active: storing exchange API credentials is disabled.")
            if _parse_bool(payload.get("auto_trade_enabled"), False):
                raise ValueError("M8 freeze active: enabling persistent auto_trade_enabled is disabled.")
            if _parse_bool(payload.get("live_trading_armed"), False):
                raise ValueError("M8 freeze active: arming live trading is disabled.")
            if _parse_bool(payload.get("auto_upgrade_enabled"), False):
                raise ValueError("M8 freeze active: enabling automatic strategy promotion is disabled.")
            requested_mode = str(payload.get("binance_mode", "paper")).strip().lower()
            if requested_mode in {"testnet", "live"}:
                raise ValueError("M8 freeze active: Testnet and Live exchange modes are disabled.")

        current = self.load()
        updated = AppSettings(
            binance_mode=ExecutionMode.PAPER,
            binance_api_key="",
            binance_api_secret="",
            symbol=str(payload.get("symbol", current.symbol)).strip().upper(),
            timeframe=str(payload.get("timeframe", current.timeframe)).strip(),
            strategy=str(payload.get("strategy", current.strategy)).strip(),
            volume_multiple=float(payload.get("volume_multiple", current.volume_multiple)),
            breakout_lookback=int(payload.get("breakout_lookback", current.breakout_lookback)),
            stop_loss_pct=float(payload.get("stop_loss_pct", current.stop_loss_pct)),
            take_profit_pct=float(payload.get("take_profit_pct", current.take_profit_pct)),
            max_holding_bars=int(payload.get("max_holding_bars", current.max_holding_bars)),
            max_trade_quote_usdt=float(payload.get("max_trade_quote_usdt", current.max_trade_quote_usdt)),
            max_exposure_fraction=float(payload.get("max_exposure_fraction", current.max_exposure_fraction)),
            daily_loss_cap_usdt=float(payload.get("daily_loss_cap_usdt", current.daily_loss_cap_usdt)),
            max_drawdown_pct=float(payload.get("max_drawdown_pct", current.max_drawdown_pct)),
            kill_switch_engaged=True,
            live_trading_armed=False,
            auto_trade_enabled=False,
            auto_poll_seconds=int(payload.get("auto_poll_seconds", current.auto_poll_seconds)),
            auto_upgrade_enabled=False,
            auto_upgrade_interval_hours=int(
                payload.get("auto_upgrade_interval_hours", current.auto_upgrade_interval_hours)
            ),
            auto_upgrade_lookback_days=int(
                payload.get("auto_upgrade_lookback_days", current.auto_upgrade_lookback_days)
            ),
        )
        self.save(updated)
        return updated
