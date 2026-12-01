"""Risk-gated spot execution coordinator with persistent reconciliation and kill switch."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Sequence

from open_quant_intelligence.config.settings import AppSettings, ExecutionMode, SettingsStore
from open_quant_intelligence.data.quality import analyze_dataset_quality
from open_quant_intelligence.domain.candle import Candle
from open_quant_intelligence.domain.timeframe import parse_timeframe
from open_quant_intelligence.execution.binance_client import BinanceSpotExecutionClient
from open_quant_intelligence.execution.contracts import (
    ExecutionCycleResult,
    ExecutionError,
    ExecutionOrderRecord,
    ExecutionPosition,
    M8ExecutionFrozenError,
    OrderStatus,
    RiskDecision,
)
from open_quant_intelligence.execution.store import ExecutionStore
from open_quant_intelligence.strategy.baseline import V11BaselineConfig, V11BaselineStrategy
from open_quant_intelligence.strategy.contracts import StrategyCandle, StrategyContext
from open_quant_intelligence.strategy.exit_overlay import V11ExitOverlayConfig, V11ExitOverlayStrategy
from open_quant_intelligence.strategy.signals import ResearchSignal


class RiskGuard:
    """Enforces hard pre-trade, daily loss, drawdown, arming, and kill-switch limits."""

    @classmethod
    def evaluate(
        cls,
        *,
        settings: AppSettings,
        side: str,
        requested_quote: float,
        account_equity_usdt: float,
        position: ExecutionPosition | None,
        mark_price: float,
    ) -> RiskDecision:
        if settings.kill_switch_engaged:
            return RiskDecision(allowed=False, reason="Blocked: emergency kill switch is engaged.")

        if settings.binance_mode == ExecutionMode.LIVE and not settings.live_trading_armed:
            return RiskDecision(
                allowed=False,
                reason="Blocked: Binance live mainnet mode is not armed (live_trading_armed=false).",
            )

        if settings.binance_mode in {ExecutionMode.TESTNET, ExecutionMode.LIVE}:
            if not settings.binance_api_key.strip() or not settings.binance_api_secret.strip():
                return RiskDecision(
                    allowed=False,
                    reason=f"Blocked: API key and secret required for {settings.binance_mode.value} mode.",
                )

        if position is not None:
            today_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            daily_pnl = position.daily_realized_pnl if position.daily_date_utc == today_utc else 0.0
            if daily_pnl <= -settings.daily_loss_cap_usdt:
                return RiskDecision(
                    allowed=False,
                    reason=(
                        f"Blocked: daily realized loss ({daily_pnl:.2f} USDT) breached "
                        f"cap (-{settings.daily_loss_cap_usdt:.2f} USDT)."
                    ),
                    engage_kill_switch=True,
                )
            if position.peak_equity_usdt > 0.0:
                dd = max(0.0, (position.peak_equity_usdt - account_equity_usdt) / position.peak_equity_usdt)
                if dd >= settings.max_drawdown_pct:
                    return RiskDecision(
                        allowed=False,
                        reason=(
                            f"Blocked: account drawdown ({dd * 100:.2f}%) breached "
                            f"cap ({settings.max_drawdown_pct * 100:.2f}%)."
                        ),
                        engage_kill_switch=True,
                    )

        if side.upper() == "BUY":
            if requested_quote > settings.max_trade_quote_usdt:
                return RiskDecision(
                    allowed=False,
                    reason=(
                        f"Blocked: order quote {requested_quote:.2f} exceeds "
                        f"max_trade_quote_usdt ({settings.max_trade_quote_usdt:.2f})."
                    ),
                )
            current_pos_val = (position.base_qty * mark_price) if position is not None else 0.0
            projected_exposure = (current_pos_val + requested_quote) / max(1e-9, account_equity_usdt)
            if projected_exposure > settings.max_exposure_fraction:
                return RiskDecision(
                    allowed=False,
                    reason=(
                        f"Blocked: projected exposure ({projected_exposure * 100:.1f}%) exceeds "
                        f"max_exposure_fraction ({settings.max_exposure_fraction * 100:.1f}%)."
                    ),
                )

        return RiskDecision(allowed=True, reason="Risk checks passed.")


class ExecutionCoordinator:
    """Coordinates signal evaluation, order reconciliation, risk checks, and spot execution."""

    def __init__(self, store: ExecutionStore, settings_store: SettingsStore | None = None) -> None:
        self.store = store
        self.settings_store = settings_store

    def reconcile_open_orders(
        self,
        *,
        symbol: str,
        client: BinanceSpotExecutionClient | None,
    ) -> list[ExecutionOrderRecord]:
        """Reconcile any non-terminal orders against the exchange before submitting new orders."""
        unresolved = self.store.list_open_or_unknown_orders(symbol)
        if not unresolved or client is None:
            return unresolved

        still_open: list[ExecutionOrderRecord] = []
        now = datetime.now(timezone.utc)
        for rec in unresolved:
            res = client.reconcile_order(
                symbol=symbol,
                client_order_id=rec.client_order_id,
                exchange_order_id=rec.exchange_order_id,
            )
            if res is None:
                still_open.append(rec)
                continue
            updated = ExecutionOrderRecord(
                client_order_id=rec.client_order_id,
                exchange_order_id=res["exchange_order_id"] or rec.exchange_order_id,
                symbol=rec.symbol,
                side=rec.side,
                status=res["status"],
                mode=rec.mode,
                requested_quote=rec.requested_quote,
                base_qty=rec.base_qty,
                filled_qty=res["filled_qty"],
                avg_fill_price=res["avg_fill_price"],
                fee_paid=res["fee_paid"],
                error_message=res["error_message"],
                created_at=rec.created_at,
                updated_at=now,
            )
            self.store.upsert_order(updated)
            if updated.status == OrderStatus.FILLED:
                self._apply_fill_to_position(updated)
            elif not updated.status.is_terminal:
                still_open.append(updated)
        return still_open

    def engage_kill_switch(
        self,
        settings: AppSettings,
        *,
        reason: str,
        client: BinanceSpotExecutionClient | None = None,
    ) -> AppSettings:
        """Persistently engage kill switch and cancel any open spot orders on exchange."""
        updated = AppSettings(
            binance_mode=settings.binance_mode,
            binance_api_key=settings.binance_api_key,
            binance_api_secret=settings.binance_api_secret,
            symbol=settings.symbol,
            timeframe=settings.timeframe,
            strategy=settings.strategy,
            volume_multiple=settings.volume_multiple,
            breakout_lookback=settings.breakout_lookback,
            stop_loss_pct=settings.stop_loss_pct,
            take_profit_pct=settings.take_profit_pct,
            max_holding_bars=settings.max_holding_bars,
            max_trade_quote_usdt=settings.max_trade_quote_usdt,
            max_exposure_fraction=settings.max_exposure_fraction,
            daily_loss_cap_usdt=settings.daily_loss_cap_usdt,
            max_drawdown_pct=settings.max_drawdown_pct,
            kill_switch_engaged=True,
            live_trading_armed=False,
            auto_trade_enabled=False,
            auto_poll_seconds=settings.auto_poll_seconds,
            auto_upgrade_enabled=settings.auto_upgrade_enabled,
            auto_upgrade_interval_hours=settings.auto_upgrade_interval_hours,
            auto_upgrade_lookback_days=settings.auto_upgrade_lookback_days,
        )
        if self.settings_store is not None:
            self.settings_store.save(updated)

        canceled = 0
        if client is not None:
            canceled = client.cancel_all_orders(settings.symbol)
        self.store.record_audit_event(
            f"ks_{uuid.uuid4().hex[:12]}",
            "KILL_SWITCH_ENGAGED",
            settings.symbol,
            f"{reason} (canceled_open_orders={canceled})",
        )
        return updated

    def run_cycle(
        self,
        settings: AppSettings,
        *,
        candles: Sequence[Candle],
        client: BinanceSpotExecutionClient | None = None,
        account_equity_usdt: float = 10_000.0,
        allow_quarantined_mock: bool = False,
    ) -> ExecutionCycleResult:
        """Execute one causal signal evaluation and risk-gated spot order cycle (frozen for Testnet/Live)."""
        if settings.binance_mode != ExecutionMode.PAPER and not allow_quarantined_mock:
            raise M8ExecutionFrozenError(
                "M8 execution freeze active: Testnet and Live exchange order submission is disabled."
            )
        if not candles:
            raise ExecutionError("Closed candle sequence is required for execution cycle.")
        if any(not c.is_closed for c in candles):
            raise ExecutionError("Unclosed candle supplied to execution cycle.")

        # 1. Reconcile unknown/open orders first
        unresolved = self.reconcile_open_orders(symbol=settings.symbol, client=client)
        if unresolved:
            pos = self.store.get_position(settings.symbol)
            decision = RiskDecision(
                allowed=False,
                reason=f"Blocked: {len(unresolved)} unresolved order(s) pending reconciliation.",
            )
            return ExecutionCycleResult(
                mode=settings.binance_mode.value,
                symbol=settings.symbol,
                timeframe=settings.timeframe,
                signal=ResearchSignal.HOLD.value,
                reason=decision.reason,
                order=unresolved[0],
                position=pos,
                risk_decision=decision,
                metadata={"unresolved_count": len(unresolved)},
            )

        # 2. Causal strategy signal on latest closed bar
        tf = parse_timeframe(settings.timeframe)
        since_ms = int(candles[0].open_time.timestamp() * 1000)
        until_ms = int((candles[-1].close_time or candles[-1].open_time).timestamp() * 1000)
        prefix_quality = analyze_dataset_quality(candles, since_ms=since_ms, until_ms=until_ms, timeframe=tf)
        strategy_candles = tuple(StrategyCandle.from_candle(c) for c in candles)
        strat_ctx = StrategyContext(symbol=settings.symbol, timeframe=tf, prefix_quality_report=prefix_quality)

        if settings.strategy == "v11_baseline":
            strat = V11BaselineStrategy(
                V11BaselineConfig(
                    volume_multiple=settings.volume_multiple,
                    breakout_lookback=settings.breakout_lookback,
                )
            )
        else:
            strat = V11ExitOverlayStrategy(  # type: ignore[assignment]
                V11ExitOverlayConfig(
                    volume_multiple=settings.volume_multiple,
                    breakout_lookback=settings.breakout_lookback,
                    stop_loss_pct=settings.stop_loss_pct,
                    take_profit_pct=settings.take_profit_pct,
                    max_holding_bars=settings.max_holding_bars,
                )
            )

        output = strat.evaluate(strategy_candles, strat_ctx)
        pos = self.store.get_position(settings.symbol)
        mark_price = candles[-1].close
        current_qty = pos.base_qty if pos is not None else 0.0

        # Determine target order side
        side: str | None = None
        if output.signal == ResearchSignal.LONG and current_qty <= 0.0:
            side = "BUY"
        elif output.signal == ResearchSignal.FLAT and current_qty > 0.0:
            side = "SELL"

        if side is None:
            decision = RiskGuard.evaluate(
                settings=settings,
                side="HOLD",
                requested_quote=0.0,
                account_equity_usdt=account_equity_usdt,
                position=pos,
                mark_price=mark_price,
            )
            return ExecutionCycleResult(
                mode=settings.binance_mode.value,
                symbol=settings.symbol,
                timeframe=settings.timeframe,
                signal=output.signal.value,
                reason=f"No state transition required (signal={output.signal.value}, base_qty={current_qty:.6f}).",
                order=None,
                position=pos,
                risk_decision=decision,
                metadata=dict(output.metadata),
            )

        requested_quote = settings.max_trade_quote_usdt if side == "BUY" else current_qty * mark_price
        decision = RiskGuard.evaluate(
            settings=settings,
            side=side,
            requested_quote=requested_quote,
            account_equity_usdt=account_equity_usdt,
            position=pos,
            mark_price=mark_price,
        )
        if not decision.allowed:
            self.store.record_audit_event(
                f"risk_{uuid.uuid4().hex[:12]}",
                "RISK_REJECTED",
                settings.symbol,
                decision.reason,
            )
            if decision.engage_kill_switch:
                self.engage_kill_switch(settings, reason=decision.reason, client=client)
            return ExecutionCycleResult(
                mode=settings.binance_mode.value,
                symbol=settings.symbol,
                timeframe=settings.timeframe,
                signal=output.signal.value,
                reason=decision.reason,
                order=None,
                position=pos,
                risk_decision=decision,
                metadata=dict(output.metadata),
            )

        # Idempotent deterministic clientOrderId per decision candle
        dec_ms = int(output.decision_time.timestamp() * 1000)
        sym_slug = settings.symbol.replace("/", "")
        client_order_id = f"oqi_{settings.binance_mode.value}_{sym_slug}_{dec_ms}_{side}"

        existing = self.store.get_order(client_order_id)
        if existing is not None:
            return ExecutionCycleResult(
                mode=settings.binance_mode.value,
                symbol=settings.symbol,
                timeframe=settings.timeframe,
                signal=output.signal.value,
                reason=f"Idempotent skip: order {client_order_id} already recorded ({existing.status.value}).",
                order=existing,
                position=pos,
                risk_decision=decision,
                metadata=dict(output.metadata),
            )

        now = datetime.now(timezone.utc)
        raw_qty = (requested_quote / mark_price) if side == "BUY" else current_qty
        if settings.binance_mode == ExecutionMode.PAPER:
            fee = requested_quote * 0.001
            order_rec = ExecutionOrderRecord(
                client_order_id=client_order_id,
                exchange_order_id=f"paper_{uuid.uuid4().hex[:10]}",
                symbol=settings.symbol,
                side=side,
                status=OrderStatus.FILLED,
                mode=settings.binance_mode.value,
                requested_quote=requested_quote,
                base_qty=raw_qty,
                filled_qty=raw_qty,
                avg_fill_price=mark_price,
                fee_paid=fee,
                error_message=None,
                created_at=now,
                updated_at=now,
            )
            self.store.upsert_order(order_rec)
            updated_pos = self._apply_fill_to_position(order_rec, equity_usdt=account_equity_usdt)
            return ExecutionCycleResult(
                mode=settings.binance_mode.value,
                symbol=settings.symbol,
                timeframe=settings.timeframe,
                signal=output.signal.value,
                reason=f"Paper {side} filled ({raw_qty:.6f} @ {mark_price:.2f}).",
                order=order_rec,
                position=updated_pos,
                risk_decision=decision,
                metadata=dict(output.metadata),
            )

        # TESTNET or armed LIVE mode via BinanceSpotExecutionClient
        if client is None:
            raise ExecutionError(f"Exchange client required for {settings.binance_mode.value} mode.")

        formatted_qty = client.validate_and_format_amount(settings.symbol, raw_qty, mark_price)
        pending = ExecutionOrderRecord(
            client_order_id=client_order_id,
            exchange_order_id=None,
            symbol=settings.symbol,
            side=side,
            status=OrderStatus.PENDING,
            mode=settings.binance_mode.value,
            requested_quote=requested_quote,
            base_qty=formatted_qty,
            filled_qty=0.0,
            avg_fill_price=0.0,
            fee_paid=0.0,
            error_message=None,
            created_at=now,
            updated_at=now,
        )
        self.store.upsert_order(pending)

        res = client.create_market_order_idempotent(
            symbol=settings.symbol,
            side=side,
            amount=formatted_qty,
            client_order_id=client_order_id,
        )
        final_order = ExecutionOrderRecord(
            client_order_id=res["client_order_id"],
            exchange_order_id=res["exchange_order_id"],
            symbol=settings.symbol,
            side=side,
            status=res["status"],
            mode=settings.binance_mode.value,
            requested_quote=requested_quote,
            base_qty=formatted_qty,
            filled_qty=res["filled_qty"],
            avg_fill_price=res["avg_fill_price"],
            fee_paid=res["fee_paid"],
            error_message=res["error_message"],
            created_at=now,
            updated_at=datetime.now(timezone.utc),
        )
        self.store.upsert_order(final_order)
        updated_pos = pos
        if final_order.status == OrderStatus.FILLED and final_order.filled_qty > 0.0:
            updated_pos = self._apply_fill_to_position(final_order, equity_usdt=account_equity_usdt)

        return ExecutionCycleResult(
            mode=settings.binance_mode.value,
            symbol=settings.symbol,
            timeframe=settings.timeframe,
            signal=output.signal.value,
            reason=f"Exchange {side} order {final_order.status.value} ({final_order.filled_qty:.6f}).",
            order=final_order,
            position=updated_pos,
            risk_decision=decision,
            metadata=dict(output.metadata),
        )

    def _apply_fill_to_position(
        self,
        order: ExecutionOrderRecord,
        *,
        equity_usdt: float = 10_000.0,
    ) -> ExecutionPosition:
        now = datetime.now(timezone.utc)
        today_utc = now.strftime("%Y-%m-%d")
        prev = self.store.get_position(order.symbol)
        prev_qty = prev.base_qty if prev else 0.0
        prev_entry = prev.avg_entry_price if prev else 0.0
        realized = prev.realized_pnl if prev else 0.0
        daily_realized = prev.daily_realized_pnl if (prev and prev.daily_date_utc == today_utc) else 0.0
        peak_eq = max(prev.peak_equity_usdt if prev else 0.0, equity_usdt)

        if order.side == "BUY":
            new_qty = prev_qty + order.filled_qty
            new_entry = (
                ((prev_qty * prev_entry) + (order.filled_qty * order.avg_fill_price)) / new_qty
                if new_qty > 0.0
                else 0.0
            )
            realized -= order.fee_paid
            daily_realized -= order.fee_paid
        else:
            sell_qty = min(prev_qty, order.filled_qty)
            trade_pnl = (order.avg_fill_price - prev_entry) * sell_qty - order.fee_paid
            realized += trade_pnl
            daily_realized += trade_pnl
            new_qty = max(0.0, prev_qty - order.filled_qty)
            new_entry = prev_entry if new_qty > 0.0 else 0.0

        updated = ExecutionPosition(
            symbol=order.symbol,
            base_qty=new_qty,
            avg_entry_price=new_entry,
            realized_pnl=realized,
            daily_realized_pnl=daily_realized,
            daily_date_utc=today_utc,
            peak_equity_usdt=peak_eq,
            updated_at=now,
        )
        self.store.upsert_position(updated)
        return updated
