"""Autonomous 24/7 execution loop and walk-forward strategy self-upgrade engine."""

from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Sequence

from open_quant_intelligence.config.settings import AppSettings, SettingsStore
from open_quant_intelligence.dashboard.contracts import ResearchBundle
from open_quant_intelligence.dashboard.workbench import ResearchWorkbench
from open_quant_intelligence.domain.candle import Candle
from open_quant_intelligence.domain.timeframe import parse_timeframe, timeframe_to_timedelta
from open_quant_intelligence.execution.binance_client import BinanceSpotExecutionClient
from open_quant_intelligence.execution.contracts import (
    ExecutionCycleResult,
    ExecutionError,
    M8ExecutionFrozenError,
)
from open_quant_intelligence.execution.engine import ExecutionCoordinator
from open_quant_intelligence.execution.store import ExecutionStore
from open_quant_intelligence.ingestion.adapter import BinanceVisionPublicAdapter
from open_quant_intelligence.ingestion.pipeline import IngestionPipeline, IngestionRequest
from open_quant_intelligence.metrics.calculator import MetricsCalculator
from open_quant_intelligence.simulation.contracts import SimulationConfig
from open_quant_intelligence.simulation.engine import SimulationEngine
from open_quant_intelligence.storage.catalog import DuckDBCatalog
from open_quant_intelligence.strategy.baseline import V11BaselineConfig, V11BaselineStrategy
from open_quant_intelligence.strategy.contracts import Strategy, StrategyConfig
from open_quant_intelligence.strategy.exit_overlay import V11ExitOverlayConfig, V11ExitOverlayStrategy
from open_quant_intelligence.validation.splits import ChronologicalSplitter

_MIN_PROMOTION_SCORE_GAIN = 0.002


@dataclass(frozen=True)
class SelfUpgradeResult:
    """Result of one walk-forward self-upgrade optimization check."""

    checked_at: datetime
    upgraded: bool
    reason: str
    previous_params: dict[str, Any]
    candidate_params: dict[str, Any]
    previous_score: float
    candidate_score: float
    holdout_return: float | None
    snapshot_id: str | None


@dataclass(frozen=True)
class AutonomousStatus:
    """Thread-safe status snapshot for the continuous trading and self-upgrade loop."""

    running: bool
    auto_trade_enabled: bool
    auto_upgrade_enabled: bool
    tick_count: int
    last_tick_at: datetime | None
    last_signal: str | None
    last_cycle_reason: str | None
    last_upgrade_at: datetime | None
    last_upgrade_summary: str | None
    last_error: str | None
    stop_reason: str | None

    def to_public_dict(self) -> dict[str, Any]:
        """Serialize status into JSON-safe dictionary."""
        return {
            "running": self.running,
            "auto_trade_enabled": self.auto_trade_enabled,
            "auto_upgrade_enabled": self.auto_upgrade_enabled,
            "tick_count": self.tick_count,
            "last_tick_at": self.last_tick_at.isoformat() if self.last_tick_at else None,
            "last_signal": self.last_signal,
            "last_cycle_reason": self.last_cycle_reason,
            "last_upgrade_at": self.last_upgrade_at.isoformat() if self.last_upgrade_at else None,
            "last_upgrade_summary": self.last_upgrade_summary,
            "last_error": self.last_error,
            "stop_reason": self.stop_reason,
        }


def _dedupe_configs(configs: Sequence[StrategyConfig]) -> list[StrategyConfig]:
    seen: set[str] = set()
    unique: list[StrategyConfig] = []
    for cfg in configs:
        fp = cfg.compute_fingerprint()
        if fp not in seen:
            seen.add(fp)
            unique.append(cfg)
    return unique


def build_candidate_grid(settings: AppSettings) -> tuple[Callable[[StrategyConfig], Strategy], list[StrategyConfig]]:
    """Build deterministic bounded candidate grid with current settings as index 0."""
    if settings.strategy == "v11_baseline":
        current_b = V11BaselineConfig(
            volume_multiple=settings.volume_multiple,
            breakout_lookback=settings.breakout_lookback,
        )
        raw_b: list[StrategyConfig] = [current_b]
        for vm in (1.5, 2.0, 2.5, 3.0):
            for lb in (15, 20, 25):
                raw_b.append(V11BaselineConfig(volume_multiple=vm, breakout_lookback=lb))
        return (
            lambda c: V11BaselineStrategy(c),  # type: ignore[arg-type, return-value]
            _dedupe_configs(raw_b),
        )

    current_e = V11ExitOverlayConfig(
        volume_multiple=settings.volume_multiple,
        breakout_lookback=settings.breakout_lookback,
        stop_loss_pct=settings.stop_loss_pct,
        take_profit_pct=settings.take_profit_pct,
        max_holding_bars=settings.max_holding_bars,
    )
    raw_e: list[StrategyConfig] = [current_e]
    for vm in (
        max(0.8, round(settings.volume_multiple - 0.5, 2)),
        settings.volume_multiple,
        round(settings.volume_multiple + 0.5, 2),
    ):
        for sl in (0.02, 0.03, 0.05):
            for tp in (0.04, 0.06, 0.09):
                raw_e.append(
                    V11ExitOverlayConfig(
                        volume_multiple=vm,
                        breakout_lookback=settings.breakout_lookback,
                        stop_loss_pct=sl,
                        take_profit_pct=tp,
                        max_holding_bars=settings.max_holding_bars,
                    )
                )
    return (
        lambda c: V11ExitOverlayStrategy(c),  # type: ignore[arg-type, return-value]
        _dedupe_configs(raw_e),
    )


class AutonomousTradingController:
    """Runs continuous risk-gated Spot execution + walk-forward self-upgrades until explicitly stopped."""

    def __init__(
        self,
        *,
        settings_store: SettingsStore,
        exec_store: ExecutionStore,
        coordinator: ExecutionCoordinator,
        data_dir: Path | str = "data",
        client_factory: Callable[[AppSettings], BinanceSpotExecutionClient] | None = None,
        public_adapter_factory: Callable[[], Any] | None = None,
        on_bundles_updated: Callable[[tuple[ResearchBundle, ...]], None] | None = None,
        poll_override_seconds: float | None = None,
    ) -> None:
        self._settings_store = settings_store
        self._exec_store = exec_store
        self._coordinator = coordinator
        self._data_dir = Path(data_dir)
        self._client_factory = client_factory
        self._public_adapter_factory = public_adapter_factory
        self._on_bundles_updated = on_bundles_updated
        self._poll_override_seconds = poll_override_seconds

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

        self._running = False
        self._tick_count = 0
        self._last_tick_at: datetime | None = None
        self._last_signal: str | None = None
        self._last_cycle_reason: str | None = None
        self._last_upgrade_at: datetime | None = None
        self._last_upgrade_summary: str | None = None
        self._last_error: str | None = None
        self._stop_reason: str | None = None

    def _build_client(self, settings: AppSettings) -> BinanceSpotExecutionClient:
        if self._client_factory is not None:
            return self._client_factory(settings)
        return BinanceSpotExecutionClient(
            api_key=settings.binance_api_key,
            api_secret=settings.binance_api_secret,
            mode=settings.binance_mode,
        )

    def _build_public_adapter(self) -> Any:
        if self._public_adapter_factory is not None:
            return self._public_adapter_factory()
        return BinanceVisionPublicAdapter()

    def get_status(self) -> AutonomousStatus:
        """Return current thread-safe autonomous status."""
        settings = self._settings_store.load()
        with self._lock:
            return AutonomousStatus(
                running=self._running,
                auto_trade_enabled=settings.auto_trade_enabled,
                auto_upgrade_enabled=settings.auto_upgrade_enabled,
                tick_count=self._tick_count,
                last_tick_at=self._last_tick_at,
                last_signal=self._last_signal,
                last_cycle_reason=self._last_cycle_reason,
                last_upgrade_at=self._last_upgrade_at,
                last_upgrade_summary=self._last_upgrade_summary,
                last_error=self._last_error,
                stop_reason=self._stop_reason,
            )

    def start(self) -> AutonomousStatus:
        """Quarantined: automatic 24/7 execution startup is disabled under M8 freeze."""
        raise M8ExecutionFrozenError(
            "M8 execution freeze active: autonomous 24/7 execution startup is quarantined and disabled."
        )

    def stop(self, *, user_requested: bool = True, reason: str | None = None) -> AutonomousStatus:
        """Stop background loop immediately; persists auto_trade_enabled=False when user_requested=True."""
        if user_requested:
            self._settings_store.update_from_payload({"auto_trade_enabled": False})
        with self._lock:
            self._stop_event.set()
            thread = self._thread
            self._running = False
            self._stop_reason = reason or ("Stopped by user" if user_requested else "Server shutdown")
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=5.0)
        settings = self._settings_store.load()
        if user_requested:
            self._exec_store.record_audit_event(
                f"autostop_{uuid.uuid4().hex[:10]}",
                "AUTO_BOT_STOPPED",
                settings.symbol,
                self._stop_reason or "Stopped by user",
            )
        return self.get_status()

    def run_self_upgrade_once(
        self,
        *,
        force: bool = False,
        allow_quarantined_inspection: bool = False,
    ) -> SelfUpgradeResult:
        """Quarantined development-fold walk-forward check (strictly isolated from final holdout).

        Raises M8ExecutionFrozenError unless invoked explicitly in isolated inspection tests.
        """
        if not allow_quarantined_inspection:
            raise M8ExecutionFrozenError(
                "M8 execution freeze active: automatic strategy promotion is quarantined and disabled."
            )
        now = datetime.now(timezone.utc)
        settings = self._settings_store.load()
        with self._lock:
            if not force and self._last_upgrade_at is not None:
                elapsed = now - self._last_upgrade_at
                if elapsed < timedelta(hours=settings.auto_upgrade_interval_hours):
                    return SelfUpgradeResult(
                        checked_at=now,
                        upgraded=False,
                        reason="Self-upgrade interval has not elapsed yet.",
                        previous_params={},
                        candidate_params={},
                        previous_score=0.0,
                        candidate_score=0.0,
                        holdout_return=None,
                        snapshot_id=None,
                    )

        tf = parse_timeframe(settings.timeframe)
        if tf.value != "1h":
            raise ExecutionError("Self-upgrade currently requires 1h timeframe.")

        step_ms = int(timeframe_to_timedelta(tf).total_seconds() * 1000)
        adapter = self._build_public_adapter()
        server_ms = int(adapter.fetch_time())
        until_ms = (server_ms // step_ms) * step_ms
        since_ms = until_ms - (settings.auto_upgrade_lookback_days * 24 * 3_600_000)
        since_ms = (since_ms // step_ms) * step_ms

        pipeline = IngestionPipeline(output_dir=self._data_dir, adapter=adapter)
        ingest_res = pipeline.ingest(
            IngestionRequest(
                exchange_id="binance",
                symbol=settings.symbol,
                timeframe=tf,
                since_ms=since_ms,
                until_ms=until_ms,
            )
        )
        catalog = DuckDBCatalog(self._data_dir / "catalog.duckdb")
        record, candles, ctx = ResearchWorkbench.load_snapshot(catalog, ingest_res.snapshot_id)

        # Research-integrity enforcement: evaluate ONLY chronological development folds.
        # The holdout window (plan.holdout_window) is NEVER evaluated or read during selection.
        plan = ChronologicalSplitter.build_plan(candles)
        factory, candidates = build_candidate_grid(settings)
        sim_cfg = SimulationConfig(initial_cash=10_000.0, fee_rate=0.001, slippage_rate=0.001)

        dev_scores: list[tuple[int, float, int, float, StrategyConfig]] = []
        for idx, cfg in enumerate(candidates):
            strategy = factory(cfg)
            fold_metrics = [
                MetricsCalculator.compute(
                    SimulationEngine.run(candles, ctx, strategy, sim_cfg, window=fold.test_window)
                )
                for fold in plan.folds
            ]
            mean_ret = sum(m.total_return for m in fold_metrics) / len(fold_metrics)
            worst_dd = max(m.max_drawdown for m in fold_metrics)
            total_trades = sum(m.trade_count for m in fold_metrics)
            selection_score = mean_ret - 0.5 * worst_dd
            dev_scores.append((idx, selection_score, total_trades, worst_dd, cfg))

        baseline_idx, baseline_score, _, _, baseline_cfg = dev_scores[0]
        best_idx, best_score, best_trades, best_dd, best_cfg = max(
            dev_scores,
            key=lambda item: (item[1], -item[0]),
        )
        score_gain = best_score - baseline_score

        should_promote = (
            best_idx != baseline_idx
            and best_trades >= 2
            and best_dd <= settings.max_drawdown_pct
            and score_gain >= _MIN_PROMOTION_SCORE_GAIN
        )

        prev_params = {k: getattr(baseline_cfg, k) for k in baseline_cfg.__dataclass_fields__}
        cand_params = {k: getattr(best_cfg, k) for k in best_cfg.__dataclass_fields__}
        reason = (
            f"Development-only walk-forward check complete (holdout untouched; "
            f"score {baseline_score:.4f} -> {best_score:.4f}, promote={should_promote})."
        )
        self._exec_store.record_audit_event(
            f"upgrade_{uuid.uuid4().hex[:10]}",
            "SELF_UPGRADE_INSPECTED_DEV_ONLY",
            settings.symbol,
            reason,
        )
        with self._lock:
            self._last_upgrade_at = now
            self._last_upgrade_summary = reason

        return SelfUpgradeResult(
            checked_at=now,
            upgraded=False,  # Automatic settings/strategy promotion disabled under M8 freeze
            reason=reason,
            previous_params=prev_params,
            candidate_params=cand_params,
            previous_score=baseline_score,
            candidate_score=best_score,
            holdout_return=None,
            snapshot_id=record.snapshot_id,
        )

    def _rebuild_dashboard_bundles(
        self,
        catalog: DuckDBCatalog,
        record: Any,
        candles: Sequence[Candle],
        ctx: Any,
        settings: AppSettings,
        candidates: Sequence[StrategyConfig],
        sim_cfg: SimulationConfig,
    ) -> None:
        if self._on_bundles_updated is None:
            return
        exit_cfg = V11ExitOverlayConfig(
            volume_multiple=settings.volume_multiple,
            breakout_lookback=settings.breakout_lookback,
            stop_loss_pct=settings.stop_loss_pct,
            take_profit_pct=settings.take_profit_pct,
            max_holding_bars=settings.max_holding_bars,
        )
        base_cfg = V11BaselineConfig(
            volume_multiple=settings.volume_multiple,
            breakout_lookback=settings.breakout_lookback,
        )
        b_exit = ResearchWorkbench.build_bundle(
            experiment_label=f"v1.1-exit-overlay ({record.symbol} {record.timeframe})",
            candles=candles,
            context=ctx,
            dataset_record=record,
            strategy_factory=lambda c: V11ExitOverlayStrategy(c),  # type: ignore[arg-type, return-value]
            strategy_config=exit_cfg,
            sim_config=sim_cfg,
            candidate_configs=candidates if settings.strategy == "v11_exit_overlay" else None,
            catalog=catalog,
            allow_repeated_holdout=True,
        )
        b_base = ResearchWorkbench.build_bundle(
            experiment_label=f"v1.1-baseline ({record.symbol} {record.timeframe})",
            candles=candles,
            context=ctx,
            dataset_record=record,
            strategy_factory=lambda c: V11BaselineStrategy(c),  # type: ignore[arg-type, return-value]
            strategy_config=base_cfg,
            sim_config=sim_cfg,
            catalog=catalog,
        )
        self._on_bundles_updated((b_exit, b_base))

    def step_once(self) -> ExecutionCycleResult | None:
        """Quarantined: single autonomous execution tick is disabled under M8 freeze."""
        raise M8ExecutionFrozenError(
            "M8 execution freeze active: autonomous execution ticks are quarantined and disabled."
        )

    def _fetch_paper_closed_candles(self, settings: AppSettings) -> list[Candle]:
        adapter = self._build_public_adapter()
        tf = parse_timeframe(settings.timeframe)
        dur_ms = int(timeframe_to_timedelta(tf).total_seconds() * 1000)
        server_ms = int(adapter.fetch_time())
        raw_rows = adapter.fetch_ohlcv(settings.symbol, settings.timeframe, limit=120)
        return [
            Candle(
                exchange_id="binance",
                market_type="spot",
                symbol=settings.symbol,
                timeframe=settings.timeframe,
                open_time=datetime.fromtimestamp(int(r[0]) / 1000, tz=timezone.utc),
                close_time=datetime.fromtimestamp((int(r[0]) + dur_ms) / 1000, tz=timezone.utc),
                open=float(r[1]),
                high=float(r[2]),
                low=float(r[3]),
                close=float(r[4]),
                base_volume=float(r[5]),
                is_closed=True,
            )
            for r in raw_rows
            if int(r[0]) + dur_ms <= server_ms
        ]

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            settings = self._settings_store.load()
            try:
                self.step_once()
            except Exception as exc:
                with self._lock:
                    self._tick_count += 1
                    self._last_tick_at = datetime.now(timezone.utc)
                    self._last_error = str(exc)
                self._exec_store.record_audit_event(
                    f"tick_err_{uuid.uuid4().hex[:10]}",
                    "AUTO_TICK_ERROR",
                    settings.symbol,
                    str(exc),
                )

            wait_s = (
                self._poll_override_seconds
                if self._poll_override_seconds is not None
                else float(self._settings_store.load().auto_poll_seconds)
            )
            self._stop_event.wait(timeout=max(0.05, wait_s))
