"""Event-driven spot-only historical simulation engine (M3)."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from typing import Sequence

from open_quant_intelligence.domain.candle import Candle
from open_quant_intelligence.simulation.contracts import (
    AccountingInvariantError,
    ClosedTrade,
    EquityPoint,
    OrderSide,
    RejectedExecution,
    SimulatedFill,
    SimulationConfig,
    SimulationReport,
    TimeWindow,
)
from open_quant_intelligence.strategy.contracts import EvaluationContext, Strategy
from open_quant_intelligence.strategy.evaluator import StrategyEvaluator
from open_quant_intelligence.strategy.signals import ResearchSignal, StrategyDecision


@dataclass(frozen=True, slots=True)
class _PendingOrder:
    side: OrderSide
    signal_decision_time: datetime
    expected_open_time: datetime
    reason_code: str


class SimulationEngine:
    """Deterministic event-driven next-bar spot simulator consuming M2 StrategyDecisions."""

    @classmethod
    def run(
        cls,
        candles: Sequence[Candle],
        context: EvaluationContext,
        strategy: Strategy,
        config: SimulationConfig | None = None,
        *,
        window: TimeWindow | None = None,
    ) -> SimulationReport:
        """Verify snapshot, evaluate causal strategy decisions, and simulate next-bar execution."""
        sim_cfg = config or SimulationConfig()

        # Stage A + Stage B: verify snapshot once and compute causal decisions
        verified_snapshot = StrategyEvaluator.verify_snapshot(candles, context)
        verified_candles = verified_snapshot.candles

        def _in_window(c: Candle) -> bool:
            if window is None:
                return True
            if c.close_time is None:
                return False
            return window.start_time <= c.close_time <= window.end_time

        decisions_by_index: dict[int, StrategyDecision] = {}
        all_decisions: list[StrategyDecision] = []
        first_eligible = strategy.minimum_history_candles - 1
        for idx in range(first_eligible, len(verified_candles)):
            if not _in_window(verified_candles[idx]):
                continue
            decision = StrategyEvaluator._evaluate_at_verified(
                target_index=idx,
                verified_snapshot=verified_snapshot,
                strategy=strategy,
            )
            decisions_by_index[idx] = decision
            all_decisions.append(decision)

        # Portfolio state
        quote_balance = float(sim_cfg.initial_cash)
        base_balance = 0.0
        total_fees_paid = 0.0
        realized_pnl = 0.0
        peak_equity = float(sim_cfg.initial_cash)

        # Open position tracking
        entry_price = 0.0
        entry_time: datetime | None = None
        entry_bar_idx = -1
        entry_fee = 0.0

        fills: list[SimulatedFill] = []
        rejected: list[RejectedExecution] = []
        closed_trades: list[ClosedTrade] = []
        equity_curve: list[EquityPoint] = []
        pending_order: _PendingOrder | None = None

        for idx, candle in enumerate(verified_candles):
            if not _in_window(candle):
                continue
            # 1. Execute pending order from bar idx - 1 on current bar open
            if pending_order is not None:
                if not candle.is_closed:
                    rejected.append(
                        RejectedExecution(
                            side=pending_order.side,
                            signal_decision_time=pending_order.signal_decision_time,
                            reason="Execution bar is not closed (is_closed=False).",
                        )
                    )
                elif sim_cfg.require_contiguous_execution_bar and candle.open_time != pending_order.expected_open_time:
                    rejected.append(
                        RejectedExecution(
                            side=pending_order.side,
                            signal_decision_time=pending_order.signal_decision_time,
                            reason=(
                                f"Gap before execution bar: expected {pending_order.expected_open_time.isoformat()}, "
                                f"got {candle.open_time.isoformat()}."
                            ),
                        )
                    )
                elif candle.close_time is None:
                    rejected.append(
                        RejectedExecution(
                            side=pending_order.side,
                            signal_decision_time=pending_order.signal_decision_time,
                            reason="Execution bar missing close_time.",
                        )
                    )
                elif pending_order.side == OrderSide.BUY:
                    target_quote = quote_balance * sim_cfg.allocation_fraction
                    if target_quote <= 0.0:
                        rejected.append(
                            RejectedExecution(
                                side=OrderSide.BUY,
                                signal_decision_time=pending_order.signal_decision_time,
                                reason="Insufficient quote balance for BUY execution.",
                            )
                        )
                    else:
                        fill_price = candle.open * (1.0 + sim_cfg.slippage_rate)
                        quote_notional = target_quote / (1.0 + sim_cfg.fee_rate)
                        fee_paid = target_quote - quote_notional
                        base_qty = quote_notional / fill_price
                        slippage_cost = (fill_price - candle.open) * base_qty

                        if quote_notional + fee_paid > quote_balance + 1e-9 or base_qty <= 0.0:
                            rejected.append(
                                RejectedExecution(
                                    side=OrderSide.BUY,
                                    signal_decision_time=pending_order.signal_decision_time,
                                    reason="Insufficient quote balance after fee/slippage.",
                                )
                            )
                        else:
                            quote_balance = max(0.0, quote_balance - (quote_notional + fee_paid))
                            base_balance += base_qty
                            total_fees_paid += fee_paid
                            entry_price = fill_price
                            entry_time = candle.open_time
                            entry_bar_idx = idx
                            entry_fee = fee_paid
                            fills.append(
                                SimulatedFill(
                                    order_id=len(fills) + 1,
                                    side=OrderSide.BUY,
                                    signal_decision_time=pending_order.signal_decision_time,
                                    execution_open_time=candle.open_time,
                                    execution_close_time=candle.close_time,
                                    reference_open_price=candle.open,
                                    fill_price=fill_price,
                                    base_quantity=base_qty,
                                    quote_notional=quote_notional,
                                    fee_paid=fee_paid,
                                    slippage_cost=slippage_cost,
                                    reason_code=pending_order.reason_code,
                                )
                            )
                elif pending_order.side == OrderSide.SELL and base_balance > 0.0:
                    sell_qty = base_balance
                    fill_price = candle.open * (1.0 - sim_cfg.slippage_rate)
                    quote_gross = sell_qty * fill_price
                    fee_paid = quote_gross * sim_cfg.fee_rate
                    quote_net = quote_gross - fee_paid
                    slippage_cost = (candle.open - fill_price) * sell_qty

                    gross_pnl = (fill_price - entry_price) * sell_qty
                    trade_fees = entry_fee + fee_paid
                    net_pnl = gross_pnl - trade_fees
                    entry_cost_basis = (entry_price * sell_qty) + entry_fee
                    return_pct = (net_pnl / entry_cost_basis) if entry_cost_basis > 0.0 else 0.0

                    quote_balance += quote_net
                    base_balance = 0.0
                    total_fees_paid += fee_paid
                    realized_pnl += net_pnl

                    fills.append(
                        SimulatedFill(
                            order_id=len(fills) + 1,
                            side=OrderSide.SELL,
                            signal_decision_time=pending_order.signal_decision_time,
                            execution_open_time=candle.open_time,
                            execution_close_time=candle.close_time,
                            reference_open_price=candle.open,
                            fill_price=fill_price,
                            base_quantity=sell_qty,
                            quote_notional=quote_gross,
                            fee_paid=fee_paid,
                            slippage_cost=slippage_cost,
                            reason_code=pending_order.reason_code,
                        )
                    )
                    assert entry_time is not None
                    closed_trades.append(
                        ClosedTrade(
                            trade_id=len(closed_trades) + 1,
                            entry_time=entry_time,
                            exit_time=candle.open_time,
                            entry_price=entry_price,
                            exit_price=fill_price,
                            quantity=sell_qty,
                            gross_pnl=gross_pnl,
                            total_fees=trade_fees,
                            net_pnl=net_pnl,
                            return_pct=return_pct,
                            holding_bars=idx - entry_bar_idx,
                        )
                    )
                    entry_price = 0.0
                    entry_time = None
                    entry_bar_idx = -1
                    entry_fee = 0.0
                elif pending_order.side == OrderSide.SELL:
                    rejected.append(
                        RejectedExecution(
                            side=OrderSide.SELL,
                            signal_decision_time=pending_order.signal_decision_time,
                            reason="Insufficient base balance for SELL execution.",
                        )
                    )

                pending_order = None

            # 2. Mark-to-market at candle close
            if candle.close_time is None:
                raise AccountingInvariantError("Candle missing close_time during simulation.")
            position_value = base_balance * candle.close
            total_equity = quote_balance + position_value
            unrealized_pnl = ((candle.close - entry_price) * base_balance - entry_fee) if base_balance > 0.0 else 0.0

            expected_equity = sim_cfg.initial_cash + realized_pnl + unrealized_pnl
            if not math.isclose(total_equity, expected_equity, rel_tol=1e-9, abs_tol=1e-6):
                raise AccountingInvariantError(
                    f"Balance reconciliation mismatch at {candle.close_time.isoformat()}: "
                    f"equity={total_equity:.8f} != expected={expected_equity:.8f}"
                )

            if total_equity > peak_equity:
                peak_equity = total_equity
            drawdown = (peak_equity - total_equity) / peak_equity if peak_equity > 0.0 else 0.0

            equity_curve.append(
                EquityPoint(
                    timestamp=candle.close_time,
                    close_price=candle.close,
                    quote_balance=quote_balance,
                    base_balance=base_balance,
                    position_value=position_value,
                    total_equity=total_equity,
                    unrealized_pnl=unrealized_pnl,
                    realized_pnl=realized_pnl,
                    drawdown_from_peak=drawdown,
                )
            )

            # 3. Consume StrategyDecision at candle close to schedule next-bar order
            decision = decisions_by_index.get(idx)
            if decision is not None:
                if decision.signal == ResearchSignal.LONG and base_balance == 0.0:
                    pending_order = _PendingOrder(
                        side=OrderSide.BUY,
                        signal_decision_time=decision.decision_time,
                        expected_open_time=candle.close_time,
                        reason_code=decision.reason_code,
                    )
                elif decision.signal == ResearchSignal.FLAT and base_balance > 0.0:
                    pending_order = _PendingOrder(
                        side=OrderSide.SELL,
                        signal_decision_time=decision.decision_time,
                        expected_open_time=candle.close_time,
                        reason_code=decision.reason_code,
                    )

        # Any pending order remaining after the final candle cannot execute
        if pending_order is not None:
            rejected.append(
                RejectedExecution(
                    side=pending_order.side,
                    signal_decision_time=pending_order.signal_decision_time,
                    reason="No subsequent candle available for next-bar execution.",
                )
            )

        final_equity = equity_curve[-1].total_equity if equity_curve else float(sim_cfg.initial_cash)
        return SimulationReport(
            dataset_identity=context.dataset_identity,
            dataset_content_fingerprint=context.content_fingerprint,
            snapshot_id=context.snapshot_id,
            strategy_id=strategy.strategy_id,
            strategy_version=strategy.version,
            strategy_config_fingerprint=strategy.config.compute_fingerprint(),
            simulation_config_fingerprint=sim_cfg.compute_fingerprint(),
            symbol=context.market.symbol,
            timeframe=context.timeframe,
            initial_cash=float(sim_cfg.initial_cash),
            final_equity=final_equity,
            final_quote_balance=quote_balance,
            final_base_balance=base_balance,
            total_fees_paid=total_fees_paid,
            total_realized_pnl=realized_pnl,
            fills=tuple(fills),
            rejected_executions=tuple(rejected),
            closed_trades=tuple(closed_trades),
            equity_curve=tuple(equity_curve),
            decisions=tuple(all_decisions),
        )
