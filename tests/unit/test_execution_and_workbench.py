"""Verification tests for M8 Execution Freeze, Quarantine, and Holdout Isolation."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from open_quant_intelligence.cli import main as cli_main
from open_quant_intelligence.config import AppSettings, ExecutionMode, SettingsStore
from open_quant_intelligence.dashboard import DashboardServer, ResearchWorkbench, render_dashboard_html
from open_quant_intelligence.dashboard.workbench_server import WorkbenchServer
from open_quant_intelligence.domain.candle import Candle
from open_quant_intelligence.execution import (
    AutonomousTradingController,
    BinanceSpotExecutionClient,
    ExecutionCoordinator,
    ExecutionPosition,
    ExecutionStore,
    M8ExecutionFrozenError,
    OrderFilterViolationError,
    OrderStatus,
    RiskGuard,
)
from open_quant_intelligence.storage.catalog import DuckDBCatalog
from open_quant_intelligence.strategy import V11ExitOverlayConfig, V11ExitOverlayStrategy
from open_quant_intelligence.validation.runner import ValidationRunner
from tests.fakes.fake_binance_adapter import FakeBinanceAdapter
from tests.unit.strategy._catalog_helpers import commit_and_build_context

_EPOCH = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)


def _make_candles(count: int = 120) -> list[Candle]:
    candles: list[Candle] = []
    for idx in range(count):
        op_t = _EPOCH + timedelta(hours=idx)
        cl_t = op_t + timedelta(hours=1)
        if idx < 64:
            base = 100.0 + (2.0 if idx % 2 == 0 else -1.2) + idx * 0.15
        elif idx == 64:
            prior_high = max(c.high for c in candles[-20:])
            base = prior_high + 1.2
        else:
            base = candles[-1].close + 0.5
        op_px = candles[-1].close if candles else base
        hi_px = max(op_px, base) + (0.2 if idx < 64 else 1.0)
        lo_px = max(0.01, min(op_px, base) - 0.5)
        vol = 300.0 if idx == 64 else 100.0
        candles.append(
            Candle(
                exchange_id="binance",
                market_type="spot",
                symbol="BTC/USDT",
                timeframe="1h",
                open_time=op_t,
                close_time=cl_t,
                open=op_px,
                high=hi_px,
                low=lo_px,
                close=base,
                base_volume=vol,
                is_closed=True,
            )
        )
    return candles


class _FakeCCXTPrivateExchange:
    """In-memory mock CCXT Binance client used strictly under allow_quarantined_mock=True."""

    def __init__(self, *, fail_create_once: bool = False) -> None:
        self.created_orders: list[dict[str, Any]] = []
        self.canceled_ids: list[str] = []
        self.fail_create_once = fail_create_once
        self._did_fail = False

    def load_markets(self) -> dict[str, Any]:
        return {
            "BTC/USDT": {
                "symbol": "BTC/USDT",
                "limits": {"amount": {"min": 0.0001}, "cost": {"min": 10.0}},
            }
        }

    def fetch_time(self) -> int:
        return int((_EPOCH + timedelta(hours=200)).timestamp() * 1000)

    def fetch_ticker(self, _symbol: str) -> dict[str, Any]:
        return {"last": 50_000.0}

    def fetch_balance(self) -> dict[str, Any]:
        return {
            "free": {"USDT": 5_000.0, "BTC": 0.0},
            "used": {"USDT": 0.0, "BTC": 0.0},
            "total": {"USDT": 5_000.0, "BTC": 0.0},
        }

    def amount_to_precision(self, _symbol: str, amount: float) -> str:
        return f"{amount:.6f}"

    def create_order(
        self,
        symbol: str,
        order_type: str,
        side: str,
        amount: float,
        price: float | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        cid = (params or {}).get("newClientOrderId", "cid_1")
        row = {
            "id": f"ex_{len(self.created_orders) + 1}",
            "clientOrderId": cid,
            "symbol": symbol,
            "type": order_type,
            "side": side,
            "amount": amount,
            "filled": amount,
            "average": 50_000.0,
            "status": "closed",
            "fee": {"cost": 0.05, "currency": "USDT"},
        }
        self.created_orders.append(row)
        if self.fail_create_once and not self._did_fail:
            self._did_fail = True
            raise TimeoutError("Simulated network timeout after exchange accepted order")
        return row

    def fetch_order(
        self,
        order_id: str | None,
        symbol: str | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        cid = (params or {}).get("origClientOrderId")
        for r in self.created_orders:
            if (order_id and r["id"] == order_id) or (cid and r["clientOrderId"] == cid):
                return r
        raise KeyError("Order not found")

    def fetch_open_orders(self, _symbol: str | None = None) -> list[dict[str, Any]]:
        return [{"id": "open_1", "clientOrderId": "cid_open", "status": "open", "filled": 0.0, "amount": 0.01}]

    def cancel_order(self, order_id: str, _symbol: str) -> dict[str, Any]:
        self.canceled_ids.append(order_id)
        return {"id": order_id, "status": "canceled"}


def test_m8_settings_freeze_blocks_credentials_and_auto_trade(tmp_path: Path) -> None:
    env_path = tmp_path / ".env"
    # Even if an .env file has auto_trade_enabled=true and keys injected manually, load() freezes them.
    env_path.write_text(
        "BINANCE_MODE=live\n"
        "BINANCE_API_KEY=leaked_key\n"
        "BINANCE_API_SECRET=leaked_secret\n"
        "OQI_AUTO_TRADE_ENABLED=true\n"
        "OQI_AUTO_UPGRADE_ENABLED=true\n"
        "OQI_LIVE_TRADING_ARMED=true\n"
        "OQI_KILL_SWITCH=false\n",
        encoding="utf-8",
    )
    store = SettingsStore(env_path)
    loaded = store.load()
    assert loaded.binance_mode == ExecutionMode.PAPER
    assert loaded.binance_api_key == ""
    assert loaded.binance_api_secret == ""
    assert loaded.auto_trade_enabled is False
    assert loaded.auto_upgrade_enabled is False
    assert loaded.live_trading_armed is False
    assert loaded.kill_switch_engaged is True

    with pytest.raises(ValueError, match="M8 freeze active"):
        store.update_from_payload({"binance_api_key": "abc"})
    with pytest.raises(ValueError, match="M8 freeze active"):
        store.update_from_payload({"auto_trade_enabled": True})
    with pytest.raises(ValueError, match="M8 freeze active"):
        store.update_from_payload({"binance_mode": "testnet"})
    with pytest.raises(ValueError, match="M8 freeze active"):
        store.update_from_payload({"binance_mode": "live"})

    saved = store.update_from_payload({"max_trade_quote_usdt": 150.0})
    assert saved.auto_trade_enabled is False
    assert "leaked_secret" not in env_path.read_text(encoding="utf-8")


def test_risk_guard_blocks_unarmed_live_kill_switch_and_caps() -> None:
    live_unarmed = AppSettings(
        binance_mode=ExecutionMode.LIVE,
        binance_api_key="k",
        binance_api_secret="s",
        live_trading_armed=False,
        kill_switch_engaged=False,
    )
    d1 = RiskGuard.evaluate(
        settings=live_unarmed,
        side="BUY",
        requested_quote=50.0,
        account_equity_usdt=10_000.0,
        position=None,
        mark_price=50_000.0,
    )
    assert d1.allowed is False and "not armed" in d1.reason

    killed = AppSettings(kill_switch_engaged=True)
    d2 = RiskGuard.evaluate(
        settings=killed,
        side="BUY",
        requested_quote=10.0,
        account_equity_usdt=10_000.0,
        position=None,
        mark_price=50_000.0,
    )
    assert d2.allowed is False and "kill switch" in d2.reason


def test_m8_execution_frozen_blocks_binance_connections_and_order_submission(tmp_path: Path) -> None:
    with pytest.raises(M8ExecutionFrozenError, match="M8 execution freeze active"):
        BinanceSpotExecutionClient(api_key="k", api_secret="s", mode=ExecutionMode.TESTNET)

    fake_ex = _FakeCCXTPrivateExchange(fail_create_once=True)
    with pytest.raises(M8ExecutionFrozenError, match="M8 execution freeze active"):
        BinanceSpotExecutionClient(api_key="k", api_secret="s", mode=ExecutionMode.LIVE, exchange_instance=fake_ex)

    exec_store = ExecutionStore(tmp_path / "exec.duckdb")
    settings_store = SettingsStore(tmp_path / ".env")
    coord = ExecutionCoordinator(exec_store, settings_store)
    candles = _make_candles(65)
    testnet_settings = AppSettings(
        binance_mode=ExecutionMode.TESTNET,
        binance_api_key="k",
        binance_api_secret="s",
        kill_switch_engaged=False,
    )
    with pytest.raises(M8ExecutionFrozenError, match="M8 execution freeze active"):
        coord.run_cycle(testnet_settings, candles=candles, client=None)

    # Preserved mock inspection mode still passes precision/idempotency unit verification
    mock_client = BinanceSpotExecutionClient(
        api_key="k",
        api_secret="s",
        mode=ExecutionMode.TESTNET,
        exchange_instance=fake_ex,
        allow_quarantined_mock=True,
    )
    with pytest.raises(OrderFilterViolationError, match="min notional"):
        mock_client.validate_and_format_amount("BTC/USDT", 0.0001, 50_000.0)
    res = coord.run_cycle(
        testnet_settings,
        candles=candles,
        client=mock_client,
        account_equity_usdt=5_000.0,
        allow_quarantined_mock=True,
    )
    assert res.order is not None and res.order.status == OrderStatus.FILLED

    exec_store.upsert_position(
        ExecutionPosition(
            symbol="BTC/USDT",
            base_qty=0.0,
            avg_entry_price=0.0,
            realized_pnl=0.0,
            daily_realized_pnl=0.0,
            daily_date_utc="2026-11-27",
            peak_equity_usdt=5_000.0,
            updated_at=datetime.now(timezone.utc),
        )
    )
    res2 = coord.run_cycle(
        testnet_settings,
        candles=candles,
        client=mock_client,
        account_equity_usdt=5_000.0,
        allow_quarantined_mock=True,
    )
    assert "Idempotent skip" in res2.reason
    assert len(fake_ex.created_orders) == 1


def test_workbench_quarantined_never_autostarts_and_m7_dashboard_remains_read_only(tmp_path: Path) -> None:
    candles = _make_candles(180)
    _, record, ctx = commit_and_build_context(tmp_path, candles)
    bundle = ResearchWorkbench.build_bundle(
        experiment_label="m7-bundle",
        candles=candles,
        context=ctx,
        dataset_record=record,
        strategy_factory=lambda c: V11ExitOverlayStrategy(c),  # type: ignore[arg-type, return-value]
        strategy_config=V11ExitOverlayConfig(),
    )

    # Render test even if workbench_enabled=True is passed -> zero live controls rendered
    rendered = render_dashboard_html(bundle, ResearchWorkbench.compare_experiments([bundle]), workbench_enabled=True)
    assert "view-settings" not in rendered
    assert "Start Auto-Bot" not in rendered
    assert "Binance API Key" not in rendered

    # CLI workbench command fails closed
    assert cli_main(["workbench", "--port", "0"]) == 2

    # Tampered .env must NOT auto-start AutonomousTradingController
    env_path = tmp_path / ".env"
    env_path.write_text("OQI_AUTO_TRADE_ENABLED=true\nOQI_KILL_SWITCH=false\n", encoding="utf-8")
    wb = WorkbenchServer(
        [bundle],
        settings_store=SettingsStore(env_path),
        execution_store=ExecutionStore(tmp_path / "exec.duckdb"),
        data_dir=tmp_path / "data",
    )
    wb.start()
    try:
        with urllib.request.urlopen(f"{wb.url}/api/bot/status", timeout=5.0) as resp:
            status = json.loads(resp.read().decode("utf-8"))["bot"]
            assert status["running"] is False
            assert status["auto_trade_enabled"] is False
            assert status["quarantined"] is True

        with urllib.request.urlopen(f"{wb.url}/", timeout=5.0) as resp:
            doc = resp.read().decode("utf-8")
            assert "view-settings" not in doc
            assert "Binance API" not in doc

        for ep in (
            "/api/settings",
            "/api/binance/test",
            "/api/research/run",
            "/api/execution/cycle",
            "/api/bot/start",
            "/api/bot/upgrade-now",
            "/api/execution/kill-switch",
        ):
            req = urllib.request.Request(
                f"{wb.url}{ep}",
                data=b"{}",
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with pytest.raises(urllib.error.HTTPError) as exc_info:
                urllib.request.urlopen(req, timeout=5.0)
            assert exc_info.value.code == 403
    finally:
        wb.stop()

    # Approved M7 DashboardServer remains 100% functional and read-only
    dash = DashboardServer([bundle])
    dash.start()
    try:
        with urllib.request.urlopen(f"{dash.url}/api/summary", timeout=5.0) as resp:
            summary = json.loads(resp.read().decode("utf-8"))
            assert summary["primary_experiment"] == "m7-bundle"
    finally:
        dash.stop()


def test_autonomous_freeze_and_self_upgrader_never_touches_holdout(tmp_path: Path) -> None:
    candles = _make_candles(240)
    klines = [
        [
            int(c.open_time.timestamp() * 1000),
            c.open,
            c.high,
            c.low,
            c.close,
            c.base_volume,
        ]
        for c in candles
    ]
    fake_pub = FakeBinanceAdapter(
        server_time_ms=int((candles[-1].close_time or candles[-1].open_time).timestamp() * 1000),
        default_klines=klines,
    )
    settings_store = SettingsStore(tmp_path / ".env")
    exec_store = ExecutionStore(tmp_path / "exec.duckdb")
    ctrl = AutonomousTradingController(
        settings_store=settings_store,
        exec_store=exec_store,
        coordinator=ExecutionCoordinator(exec_store, settings_store),
        data_dir=tmp_path / "data",
        public_adapter_factory=lambda: fake_pub,
    )

    with pytest.raises(M8ExecutionFrozenError, match="M8 execution freeze active"):
        ctrl.start()
    with pytest.raises(M8ExecutionFrozenError, match="M8 execution freeze active"):
        ctrl.step_once()
    with pytest.raises(M8ExecutionFrozenError, match="M8 execution freeze active"):
        ctrl.run_self_upgrade_once(force=True)

    # When inspected directly, self-upgrader evaluates development folds only and leaves holdout untouched.
    upg = ctrl.run_self_upgrade_once(force=True, allow_quarantined_inspection=True)
    assert upg.upgraded is False
    assert upg.holdout_return is None
    assert upg.snapshot_id is not None

    catalog = DuckDBCatalog(tmp_path / "data" / "catalog.duckdb")
    rec, snap_candles, ctx = ResearchWorkbench.load_snapshot(catalog, upg.snapshot_id)
    # Proof: single-shot holdout lock was NEVER consumed by repeated self-upgrade cycles
    val = ValidationRunner.run(
        snap_candles,
        ctx,
        lambda c: V11ExitOverlayStrategy(c),  # type: ignore[arg-type, return-value]
        [V11ExitOverlayConfig()],
        catalog=catalog,
        allow_repeated_holdout=False,
    )
    assert val.holdout_result.holdout_used_for_selection is False
    assert rec.snapshot_id == upg.snapshot_id
