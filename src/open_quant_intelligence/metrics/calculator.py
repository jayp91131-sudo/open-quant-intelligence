"""Reproducible performance metrics calculator for M3 SimulationReport outputs."""

from __future__ import annotations

import math

from open_quant_intelligence.domain.timeframe import SupportedTimeframe, timeframe_to_timedelta
from open_quant_intelligence.metrics.contracts import MetricsError, PerformanceMetrics
from open_quant_intelligence.simulation.contracts import SimulationReport

_SECONDS_PER_YEAR = 365.25 * 24.0 * 3600.0
_MIN_TRADE_SAMPLE_SIZE = 30
_MIN_CAGR_DAYS_WARNING = 30.0


def _periods_per_year(timeframe: SupportedTimeframe) -> float:
    return _SECONDS_PER_YEAR / timeframe_to_timedelta(timeframe).total_seconds()


def _sample_std(values: list[float]) -> float:
    n = len(values)
    if n < 2:
        return 0.0
    mean = sum(values) / n
    var = sum((v - mean) ** 2 for v in values) / (n - 1)
    return math.sqrt(var)


class MetricsCalculator:
    """Computes mathematically defined performance metrics from an M3 SimulationReport."""

    @classmethod
    def compute(cls, report: SimulationReport, *, risk_free_rate_annual: float = 0.0) -> PerformanceMetrics:
        """Compute reproducible performance metrics with explicit edge-case handling."""
        if not math.isfinite(risk_free_rate_annual):
            raise MetricsError(f"risk_free_rate_annual must be finite, got: {risk_free_rate_annual!r}")

        curve = report.equity_curve
        bar_count = len(curve)
        initial_cash = float(report.initial_cash)
        final_equity = float(report.final_equity)
        mark_to_market_pnl = final_equity - initial_cash
        total_return = mark_to_market_pnl / initial_cash
        realized_pnl = float(report.total_realized_pnl)
        unrealized_pnl = float(report.final_unrealized_pnl)
        realized_return = realized_pnl / initial_cash

        warnings: list[str] = []

        tf_seconds = timeframe_to_timedelta(report.timeframe).total_seconds()

        # Elapsed time and CAGR
        if bar_count >= 2:
            elapsed_seconds = (curve[-1].timestamp - curve[0].timestamp).total_seconds()
        elif bar_count == 1:
            elapsed_seconds = tf_seconds
        else:
            elapsed_seconds = 0.0
        elapsed_days = elapsed_seconds / (24.0 * 3600.0)

        cagr: float | None = None
        if elapsed_days >= 7.0 and initial_cash > 0.0 and final_equity > 0.0:
            cagr = (final_equity / initial_cash) ** (_SECONDS_PER_YEAR / elapsed_seconds) - 1.0
            if elapsed_days < _MIN_CAGR_DAYS_WARNING:
                warnings.append(
                    f"Short evaluation window ({elapsed_days:.2f} days < 30 days): "
                    "annualized CAGR may amplify short-term variance."
                )
        elif elapsed_seconds > 0.0 and elapsed_days < 7.0:
            warnings.append(
                f"CAGR undefined: evaluation window ({elapsed_days:.2f} days < 7 days) is too short for annualization."
            )
        else:
            warnings.append("CAGR undefined: requires elapsed_seconds > 0 and final_equity > 0.")

        # Drawdown & drawdown duration
        max_drawdown = report.max_drawdown
        max_dd_bars = 0
        max_dd_seconds = 0.0
        current_dd_bars = 0
        dd_start_ts = curve[0].timestamp if curve else None
        for point in curve:
            if point.drawdown_from_peak > 0.0:
                if current_dd_bars == 0:
                    dd_start_ts = point.timestamp
                current_dd_bars += 1
                if current_dd_bars > max_dd_bars:
                    max_dd_bars = current_dd_bars
                if dd_start_ts is not None:
                    dur_s = (point.timestamp - dd_start_ts).total_seconds() + tf_seconds
                    if dur_s > max_dd_seconds:
                        max_dd_seconds = dur_s
            else:
                current_dd_bars = 0
                dd_start_ts = None

        # Bar-to-bar equity returns
        returns: list[float] = []
        for idx in range(1, bar_count):
            prev_eq = curve[idx - 1].total_equity
            curr_eq = curve[idx].total_equity
            if prev_eq > 0.0:
                returns.append((curr_eq - prev_eq) / prev_eq)

        periods_yr = _periods_per_year(report.timeframe)
        rf_per_period = (1.0 + risk_free_rate_annual) ** (1.0 / periods_yr) - 1.0

        annualized_vol: float | None = None
        sharpe: float | None = None
        sortino: float | None = None
        if len(returns) >= 2:
            ret_std = _sample_std(returns)
            annualized_vol = ret_std * math.sqrt(periods_yr)
            excess = [r - rf_per_period for r in returns]
            mean_excess = sum(excess) / len(excess)
            if ret_std > 0.0:
                sharpe = math.sqrt(periods_yr) * (mean_excess / ret_std)
            else:
                warnings.append("Sharpe ratio undefined: zero return volatility.")

            downside_sq = [min(0.0, e) ** 2 for e in excess]
            downside_dev = math.sqrt(sum(downside_sq) / len(excess))
            if downside_dev > 0.0:
                sortino = math.sqrt(periods_yr) * (mean_excess / downside_dev)
            else:
                warnings.append("Sortino ratio undefined: zero downside deviation.")
        else:
            warnings.append("Volatility, Sharpe, and Sortino undefined: fewer than 2 return observations.")

        # Trade statistics (strictly from closed round-trip trades)
        trades = report.closed_trades
        trade_count = len(trades)
        open_position_count = 1 if report.final_base_balance > 0.0 else 0
        if open_position_count > 0:
            warnings.append(
                "Simulation ended with an open spot position; mark-to-market return includes unrealized PnL."
            )

        winners = [t.net_pnl for t in trades if t.net_pnl > 0.0]
        losers = [t.net_pnl for t in trades if t.net_pnl < 0.0]
        breakeven = [t.net_pnl for t in trades if t.net_pnl == 0.0]

        win_rate = (len(winners) / trade_count) if trade_count > 0 else None
        avg_win = (sum(winners) / len(winners)) if winners else None
        avg_loss = (sum(losers) / len(losers)) if losers else None
        gross_wins = sum(winners)
        gross_losses_abs = abs(sum(losers))
        profit_factor = (gross_wins / gross_losses_abs) if gross_losses_abs > 0.0 else None

        if trade_count == 0:
            warnings.append("Trade statistics (win_rate, profit_factor) undefined: zero closed trades.")
        elif trade_count < _MIN_TRADE_SAMPLE_SIZE:
            warnings.append(
                f"Low closed-trade sample size ({trade_count} < {_MIN_TRADE_SAMPLE_SIZE}): "
                "trade statistics have high sampling uncertainty."
            )

        exposed_bars = sum(1 for pt in curve if pt.base_balance > 0.0)
        exposure_ratio = (exposed_bars / bar_count) if bar_count > 0 else 0.0
        total_notional = sum(f.quote_notional for f in report.fills)
        turnover = total_notional / initial_cash if initial_cash > 0.0 else 0.0

        total_fees_paid = float(report.total_fees_paid)
        total_slippage_cost = sum(f.slippage_cost for f in report.fills)
        total_friction_cost = total_fees_paid + total_slippage_cost
        friction_drag = total_friction_cost / initial_cash if initial_cash > 0.0 else 0.0

        return PerformanceMetrics(
            dataset_identity=report.dataset_identity,
            dataset_content_fingerprint=report.dataset_content_fingerprint,
            snapshot_id=report.snapshot_id,
            strategy_id=report.strategy_id,
            strategy_version=report.strategy_version,
            strategy_config_fingerprint=report.strategy_config_fingerprint,
            simulation_config_fingerprint=report.simulation_config_fingerprint,
            symbol=report.symbol,
            timeframe=report.timeframe,
            initial_cash=initial_cash,
            final_equity=final_equity,
            total_return=total_return,
            mark_to_market_pnl=mark_to_market_pnl,
            mark_to_market_return=total_return,
            realized_pnl=realized_pnl,
            unrealized_pnl=unrealized_pnl,
            realized_return=realized_return,
            cagr=cagr,
            max_drawdown=max_drawdown,
            max_drawdown_duration_bars=max_dd_bars,
            max_drawdown_duration_seconds=max_dd_seconds,
            annualized_volatility=annualized_vol,
            sharpe_ratio=sharpe,
            sortino_ratio=sortino,
            trade_count=trade_count,
            open_position_count=open_position_count,
            winning_trades=len(winners),
            losing_trades=len(losers),
            breakeven_trades=len(breakeven),
            win_rate=win_rate,
            average_win=avg_win,
            average_loss=avg_loss,
            profit_factor=profit_factor,
            exposure_ratio=exposure_ratio,
            turnover=turnover,
            total_fees_paid=total_fees_paid,
            total_slippage_cost=total_slippage_cost,
            total_friction_cost=total_friction_cost,
            friction_drag_on_initial_cash=friction_drag,
            bar_count=bar_count,
            return_observations=len(returns),
            elapsed_days=elapsed_days,
            validity_warnings=tuple(warnings),
        )
