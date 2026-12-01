"""Interactive local Workbench HTTP server for Binance settings, real ingestion, and M8 execution."""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any, Callable, Sequence
from urllib.parse import parse_qs, urlsplit

from open_quant_intelligence.config.settings import AppSettings, ExecutionMode, SettingsStore
from open_quant_intelligence.dashboard._security import (
    ExclusiveLoopbackHTTPServer,
    is_loopback_host,
    send_security_headers,
    validate_loopback_request,
)
from open_quant_intelligence.dashboard.contracts import ResearchBundle
from open_quant_intelligence.dashboard.renderer import render_dashboard_html
from open_quant_intelligence.dashboard.workbench import ResearchWorkbench
from open_quant_intelligence.domain.candle import Candle
from open_quant_intelligence.domain.timeframe import parse_timeframe, timeframe_to_timedelta
from open_quant_intelligence.execution.autonomous import AutonomousTradingController
from open_quant_intelligence.execution.binance_client import BinanceSpotExecutionClient
from open_quant_intelligence.execution.engine import ExecutionCoordinator
from open_quant_intelligence.execution.store import ExecutionStore
from open_quant_intelligence.ingestion.adapter import BinanceVisionPublicAdapter
from open_quant_intelligence.ingestion.pipeline import IngestionPipeline, IngestionRequest
from open_quant_intelligence.simulation.contracts import SimulationConfig
from open_quant_intelligence.storage.catalog import DuckDBCatalog
from open_quant_intelligence.strategy.baseline import V11BaselineConfig, V11BaselineStrategy
from open_quant_intelligence.strategy.exit_overlay import V11ExitOverlayConfig, V11ExitOverlayStrategy


class WorkbenchServer:
    """Loopback-only quarantined workbench server (M8 mutations/execution disabled)."""

    def __init__(
        self,
        bundles: Sequence[ResearchBundle],
        *,
        settings_store: SettingsStore | None = None,
        execution_store: ExecutionStore | None = None,
        data_dir: Path | str = "data",
        host: str = "127.0.0.1",
        port: int = 0,
        client_factory: Callable[[AppSettings], BinanceSpotExecutionClient] | None = None,
        public_adapter_factory: Callable[[], Any] | None = None,
        poll_override_seconds: float | None = None,
    ) -> None:
        if not bundles:
            raise ValueError("WorkbenchServer requires at least one ResearchBundle.")
        if not is_loopback_host(host):
            raise ValueError(f"WorkbenchServer only permits loopback host binding, got: {host!r}")

        self._lock = threading.RLock()
        self._bundles = tuple(bundles)
        self._comparisons = ResearchWorkbench.compare_experiments(self._bundles)
        self._data_dir = Path(data_dir)
        self._settings_store = settings_store or SettingsStore(".env")
        self._exec_store = execution_store or ExecutionStore(self._data_dir / "execution.duckdb")
        self._coordinator = ExecutionCoordinator(self._exec_store, self._settings_store)
        self._client_factory = client_factory
        self._public_adapter_factory = public_adapter_factory
        self._autonomous = AutonomousTradingController(
            settings_store=self._settings_store,
            exec_store=self._exec_store,
            coordinator=self._coordinator,
            data_dir=self._data_dir,
            client_factory=client_factory,
            public_adapter_factory=public_adapter_factory,
            on_bundles_updated=self._set_bundles,
            poll_override_seconds=poll_override_seconds,
        )
        self._server = ExclusiveLoopbackHTTPServer((host, port), self._make_handler())
        self._thread: threading.Thread | None = None

    def _set_bundles(self, bundles: tuple[ResearchBundle, ...]) -> None:
        with self._lock:
            self._bundles = bundles
            self._comparisons = ResearchWorkbench.compare_experiments(self._bundles)

    @property
    def url(self) -> str:
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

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

    def _serialize_state(self) -> dict[str, Any]:
        settings = self._settings_store.load()
        orders = self._exec_store.list_orders(limit=15)
        pos = self._exec_store.get_position(settings.symbol)
        audit = self._exec_store.list_audit_events(limit=15)
        return {
            "settings": settings.to_public_dict(),
            "position": (
                {
                    "symbol": pos.symbol,
                    "base_qty": pos.base_qty,
                    "avg_entry_price": pos.avg_entry_price,
                    "realized_pnl": pos.realized_pnl,
                    "daily_realized_pnl": pos.daily_realized_pnl,
                    "peak_equity_usdt": pos.peak_equity_usdt,
                }
                if pos is not None
                else None
            ),
            "orders": [
                {
                    "client_order_id": o.client_order_id,
                    "symbol": o.symbol,
                    "side": o.side,
                    "status": o.status.value,
                    "mode": o.mode,
                    "filled_qty": o.filled_qty,
                    "avg_fill_price": o.avg_fill_price,
                    "fee_paid": o.fee_paid,
                    "updated_at": o.updated_at.isoformat(),
                }
                for o in orders
            ],
            "audit_events": audit,
            "bot": self._autonomous.get_status().to_public_dict(),
        }

    def _handle_test_connection(self) -> dict[str, Any]:
        settings = self._settings_store.load()
        if settings.binance_mode == ExecutionMode.PAPER:
            adapter = self._build_public_adapter()
            meta = adapter.fetch_spot_symbol_metadata(settings.symbol)
            server_ms = int(adapter.fetch_time())
            rows = adapter.fetch_ohlcv(settings.symbol, settings.timeframe, limit=2)
            last_px = float(rows[-1][4]) if rows else 0.0
            return {
                "connected": True,
                "mode": "paper",
                "symbol": meta.symbol,
                "server_time_ms": server_ms,
                "last_price": last_px,
                "min_notional": 0.0,
                "min_amount": 0.0,
                "balances": {"USDT": {"free": 10000.0, "used": 0.0, "total": 10000.0}},
                "message": "Public Binance market data connected (Paper mode — no private keys used).",
            }

        client = self._build_client(settings)
        status = client.verify_connection(settings.symbol)
        return {
            "connected": status.connected,
            "mode": status.mode,
            "symbol": status.symbol,
            "server_time_ms": status.server_time_ms,
            "last_price": status.last_price,
            "min_notional": status.min_notional,
            "min_amount": status.min_amount,
            "balances": status.balances,
            "message": status.message,
        }

    def _handle_run_research(self, payload: dict[str, Any]) -> dict[str, Any]:
        settings = self._settings_store.update_from_payload(payload) if payload else self._settings_store.load()
        days = max(3, int(payload.get("days", 14)))
        walk_forward = bool(payload.get("walk_forward", False))

        adapter = self._build_public_adapter()
        tf = parse_timeframe(settings.timeframe)
        step_ms = int(timeframe_to_timedelta(tf).total_seconds() * 1000)
        server_ms = int(adapter.fetch_time())
        until_ms = (server_ms // step_ms) * step_ms
        since_ms = until_ms - (days * 24 * 3_600_000)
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

        sim_cfg = SimulationConfig(initial_cash=10_000.0, fee_rate=0.001, slippage_rate=0.001)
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
        candidates = (
            [
                V11ExitOverlayConfig(
                    volume_multiple=max(0.5, settings.volume_multiple - 0.3),
                    breakout_lookback=settings.breakout_lookback,
                    stop_loss_pct=settings.stop_loss_pct,
                    take_profit_pct=settings.take_profit_pct,
                    max_holding_bars=settings.max_holding_bars,
                ),
                exit_cfg,
                V11ExitOverlayConfig(
                    volume_multiple=settings.volume_multiple + 0.5,
                    breakout_lookback=settings.breakout_lookback,
                    stop_loss_pct=settings.stop_loss_pct,
                    take_profit_pct=settings.take_profit_pct,
                    max_holding_bars=settings.max_holding_bars,
                ),
            ]
            if walk_forward and tf.value == "1h"
            else None
        )

        if tf.value != "1h":
            raise ValueError("V11 strategies currently require 1h timeframe.")

        b_exit = ResearchWorkbench.build_bundle(
            experiment_label=f"v1.1-exit-overlay ({record.symbol} {record.timeframe})",
            candles=candles,
            context=ctx,
            dataset_record=record,
            strategy_factory=lambda c: V11ExitOverlayStrategy(c),  # type: ignore[arg-type, return-value]
            strategy_config=exit_cfg,
            sim_config=sim_cfg,
            candidate_configs=candidates,
            catalog=catalog,
            allow_repeated_holdout=False,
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

        with self._lock:
            self._bundles = (b_exit, b_base)
            self._comparisons = ResearchWorkbench.compare_experiments(self._bundles)

        return {
            "ok": True,
            "snapshot_id": record.snapshot_id,
            "record_count": record.record_count,
            "experiment_count": len(self._bundles),
            "total_return": b_exit.metrics.total_return,
            "trade_count": b_exit.metrics.trade_count,
        }

    def _handle_execution_cycle(self) -> dict[str, Any]:
        settings = self._settings_store.load()
        client: BinanceSpotExecutionClient | None = None
        equity_usdt = 10_000.0
        if settings.binance_mode == ExecutionMode.PAPER:
            adapter = self._build_public_adapter()
            tf = parse_timeframe(settings.timeframe)
            dur_ms = int(timeframe_to_timedelta(tf).total_seconds() * 1000)
            server_ms = int(adapter.fetch_time())
            raw_rows = adapter.fetch_ohlcv(settings.symbol, settings.timeframe, limit=120)
            candles = [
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
        else:
            client = self._build_client(settings)
            status = client.verify_connection(settings.symbol)
            candles = client.fetch_recent_closed_candles(settings.symbol, settings.timeframe, limit=120)
            quote_asset = settings.symbol.split("/", 1)[1]
            equity_usdt = float((status.balances.get(quote_asset) or {}).get("total") or 0.0)
            base_asset = settings.symbol.split("/", 1)[0]
            base_qty = float((status.balances.get(base_asset) or {}).get("total") or 0.0)
            equity_usdt += base_qty * status.last_price

        result = self._coordinator.run_cycle(
            settings,
            candles=candles,
            client=client,
            account_equity_usdt=equity_usdt,
        )
        return {
            "mode": result.mode,
            "symbol": result.symbol,
            "signal": result.signal,
            "reason": result.reason,
            "risk_allowed": result.risk_decision.allowed,
            "risk_reason": result.risk_decision.reason,
            "order_status": result.order.status.value if result.order else None,
            "state": self._serialize_state(),
        }

    def _make_handler(self) -> type[BaseHTTPRequestHandler]:
        outer = self

        def _resolve_bundle(query: str) -> tuple[int, ResearchBundle] | None:
            with outer._lock:
                bundles = outer._bundles
            params = parse_qs(query, keep_blank_values=True)
            if "exp" not in params:
                return 0, bundles[0]
            try:
                idx = int(params["exp"][0])
            except (TypeError, ValueError):
                return None
            if idx < 0 or idx >= len(bundles):
                return None
            return idx, bundles[idx]

        def _send_json(handler: BaseHTTPRequestHandler, code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload).encode("utf-8")
            handler.send_response(code)
            handler.send_header("Content-Type", "application/json; charset=utf-8")
            handler.send_header("Content-Length", str(len(body)))
            handler.end_headers()
            handler.wfile.write(body)

        class _Handler(BaseHTTPRequestHandler):
            def end_headers(self) -> None:
                send_security_headers(self)
                super().end_headers()

            def do_GET(self) -> None:  # noqa: N802
                rejected = validate_loopback_request(self)
                if rejected is not None:
                    self.send_error(rejected[0], rejected[1])
                    return
                parsed = urlsplit(self.path)
                if parsed.path == "/":
                    resolved = _resolve_bundle(parsed.query)
                    if resolved is None:
                        self.send_error(HTTPStatus.BAD_REQUEST, "Invalid experiment index")
                        return
                    idx, selected = resolved
                    with outer._lock:
                        comparisons = outer._comparisons
                    body = render_dashboard_html(
                        selected,
                        comparisons,
                        selected_index=idx,
                        workbench_enabled=False,
                    ).encode("utf-8")
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                elif parsed.path == "/api/summary":
                    resolved = _resolve_bundle(parsed.query)
                    if resolved is None:
                        self.send_error(HTTPStatus.BAD_REQUEST, "Invalid experiment index")
                        return
                    idx, selected = resolved
                    with outer._lock:
                        exp_count = len(outer._bundles)
                    _send_json(
                        self,
                        HTTPStatus.OK,
                        {
                            "selected_experiment_index": idx,
                            "primary_experiment": selected.experiment_label,
                            "dataset_identity": selected.dataset.dataset_identity,
                            "snapshot_id": selected.dataset.snapshot_id,
                            "total_return": selected.metrics.total_return,
                            "sharpe_ratio": selected.metrics.sharpe_ratio,
                            "max_drawdown": selected.metrics.max_drawdown,
                            "experiment_count": exp_count,
                        },
                    )
                elif parsed.path == "/api/settings":
                    _send_json(self, HTTPStatus.OK, outer._serialize_state())
                elif parsed.path == "/api/bot/status":
                    bot_dict = outer._autonomous.get_status().to_public_dict()
                    bot_dict["quarantined"] = True
                    _send_json(
                        self,
                        HTTPStatus.OK,
                        {"ok": True, "bot": bot_dict},
                    )
                else:
                    self.send_error(HTTPStatus.NOT_FOUND, "Not Found")

            def do_POST(self) -> None:  # noqa: N802
                rejected = validate_loopback_request(self)
                if rejected is not None:
                    self.send_error(rejected[0], rejected[1])
                    return
                parsed = urlsplit(self.path)
                if parsed.path == "/api/bot/stop":
                    bot_status = outer._autonomous.stop(
                        user_requested=True,
                        reason="Stopped under M8 execution freeze",
                    )
                    _send_json(
                        self,
                        HTTPStatus.OK,
                        {"ok": True, "bot": bot_status.to_public_dict(), "state": outer._serialize_state()},
                    )
                    return

                if parsed.path in {
                    "/api/settings",
                    "/api/binance/test",
                    "/api/research/run",
                    "/api/execution/cycle",
                    "/api/bot/start",
                    "/api/bot/upgrade-now",
                    "/api/execution/kill-switch",
                }:
                    _send_json(
                        self,
                        HTTPStatus.FORBIDDEN,
                        {
                            "ok": False,
                            "error": (
                                "M8 execution freeze active: autonomous trading, credential storage, "
                                "and Binance execution endpoints are quarantined and disabled."
                            ),
                        },
                    )
                    return
                self.send_error(HTTPStatus.NOT_FOUND, "Not Found")

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return

        return _Handler

    def start(self) -> None:
        """Start read-only local HTTP server (automatic bot startup permanently disabled)."""
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Shutdown autonomous loop and local HTTP workbench server."""
        self._autonomous.stop(user_requested=False, reason="Server shutdown")
        self._server.shutdown()
        self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5.0)
