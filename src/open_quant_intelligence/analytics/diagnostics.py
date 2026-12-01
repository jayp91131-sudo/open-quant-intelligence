"""Institutional tail-risk, Probabilistic Sharpe, bootstrap CI, and friction stress diagnostics."""

from __future__ import annotations

import math
import random
from dataclasses import dataclass

from open_quant_intelligence.dashboard.contracts import ResearchBundle
from open_quant_intelligence.domain.timeframe import timeframe_to_timedelta

_SECONDS_PER_YEAR = 365.25 * 24.0 * 3600.0
_EULER_GAMMA = 0.5772156649015329


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _norm_ppf(p: float) -> float:
    """Acklam's rational approximation for standard normal inverse CDF."""
    if p <= 0.0:
        return -8.0
    if p >= 1.0:
        return 8.0
    a = (
        -3.969683028665376e01,
        2.209460984245205e02,
        -2.759285104469687e02,
        1.383577518672690e02,
        -3.066479806614716e01,
        2.506628277459239e00,
    )
    b = (
        -5.447609879822406e01,
        1.615858368580409e02,
        -1.556989798598866e02,
        6.680131188771972e01,
        -1.328068155288572e01,
    )
    c = (
        -7.784894002430293e-03,
        -3.223964580411365e-01,
        -2.400758277161838e00,
        -2.549732539343734e00,
        4.374664141464968e00,
        2.938163982698783e00,
    )
    d = (
        7.784695709041462e-03,
        3.224671290700398e-01,
        2.445134137142996e00,
        3.754408661907416e00,
    )
    plow = 0.02425
    phigh = 1.0 - plow
    if p < plow:
        q = math.sqrt(-2.0 * math.log(p))
        return (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0
        )
    if p > phigh:
        q = math.sqrt(-2.0 * math.log(1.0 - p))
        return -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0
        )
    q = p - 0.5
    r = q * q
    return (
        (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5])
        * q
        / (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1.0)
    )


def _percentile_sorted(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = (len(sorted_vals) - 1) * pct
    lo = int(math.floor(pos))
    hi = min(len(sorted_vals) - 1, lo + 1)
    frac = pos - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


@dataclass(frozen=True, slots=True)
class QuantDiagnosticsReport:
    """Institutional read-only statistical significance, tail-risk, and stress summary."""

    var_95_bar: float
    var_99_bar: float
    cvar_95_bar: float
    cvar_99_bar: float
    ulcer_index: float
    calmar_ratio: float | None
    omega_ratio: float | None
    tail_ratio: float | None
    payoff_ratio: float | None
    expectancy_usdt: float | None
    recovery_factor: float | None
    max_consecutive_wins: int
    max_consecutive_losses: int
    return_skewness: float
    return_excess_kurtosis: float
    probabilistic_sharpe_ratio: float | None
    deflated_sharpe_ratio: float | None
    bootstrap_mean_trade_return_ci_low: float | None
    bootstrap_mean_trade_return_ci_high: float | None
    edge_to_cost_ratio: float | None
    stressed_2x_friction_return: float
    institutional_score: int
    grade: str
    diagnostic_flags: tuple[str, ...]


class QuantDiagnosticsEngine:
    """Computes reproducible institutional quant diagnostics from a ResearchBundle."""

    @classmethod
    def analyze(
        cls,
        bundle: ResearchBundle,
        *,
        risk_free_rate_annual: float = 0.0,
    ) -> QuantDiagnosticsReport:
        """Analyze bar returns, tail risk, Probabilistic/Deflated Sharpe, and 2x friction stress."""
        sim = bundle.simulation
        m = bundle.metrics
        curve = sim.equity_curve
        trades = sim.closed_trades

        bar_returns: list[float] = []
        for idx in range(1, len(curve)):
            prev_eq = curve[idx - 1].total_equity
            curr_eq = curve[idx].total_equity
            if prev_eq > 0.0:
                bar_returns.append((curr_eq - prev_eq) / prev_eq)

        sorted_r = sorted(bar_returns)
        if sorted_r:
            q05 = _percentile_sorted(sorted_r, 0.05)
            q01 = _percentile_sorted(sorted_r, 0.01)
            q95 = _percentile_sorted(sorted_r, 0.95)
            var_95 = max(0.0, -q05)
            var_99 = max(0.0, -q01)
            tail_95 = [r for r in sorted_r if r <= q05]
            tail_99 = [r for r in sorted_r if r <= q01]
            cvar_95 = max(0.0, -(sum(tail_95) / len(tail_95))) if tail_95 else var_95
            cvar_99 = max(0.0, -(sum(tail_99) / len(tail_99))) if tail_99 else var_99
            tail_ratio = (abs(q95) / abs(q05)) if abs(q05) > 1e-12 else None
        else:
            var_95 = var_99 = cvar_95 = cvar_99 = 0.0
            tail_ratio = None

        ulcer_index = (
            math.sqrt(sum((pt.drawdown_from_peak * 100.0) ** 2 for pt in curve) / len(curve)) if curve else 0.0
        )

        calmar = (m.cagr / m.max_drawdown) if (m.cagr is not None and m.max_drawdown > 1e-12) else None
        gains = sum(r for r in bar_returns if r > 0.0)
        losses_abs = abs(sum(r for r in bar_returns if r < 0.0))
        omega = (gains / losses_abs) if losses_abs > 1e-12 else None

        payoff_ratio = (
            (m.average_win / abs(m.average_loss))
            if (m.average_win is not None and m.average_loss is not None and abs(m.average_loss) > 1e-12)
            else None
        )
        expectancy = (sum(t.net_pnl for t in trades) / len(trades)) if trades else None
        max_dd_dollars = m.max_drawdown * m.initial_cash
        recovery_factor = (m.mark_to_market_pnl / max_dd_dollars) if max_dd_dollars > 1e-12 else None

        max_wins = max_losses = cur_w = cur_l = 0
        for t in trades:
            if t.net_pnl > 0.0:
                cur_w += 1
                cur_l = 0
                max_wins = max(max_wins, cur_w)
            elif t.net_pnl < 0.0:
                cur_l += 1
                cur_w = 0
                max_losses = max(max_losses, cur_l)
            else:
                cur_w = cur_l = 0

        skew, excess_kurt = cls._moments(bar_returns)
        psr, dsr = cls._probabilistic_and_deflated_sharpe(
            bundle=bundle,
            bar_returns=bar_returns,
            skew=skew,
            excess_kurt=excess_kurt,
            risk_free_rate_annual=risk_free_rate_annual,
        )
        ci_lo, ci_hi = cls._bootstrap_trade_ci([t.return_pct for t in trades])

        gross_mtm_pnl = m.mark_to_market_pnl + m.total_friction_cost
        edge_to_cost = (gross_mtm_pnl / m.total_friction_cost) if m.total_friction_cost > 1e-9 else None
        stressed_2x_ret = m.total_return - m.friction_drag_on_initial_cash

        score, grade, flags = cls._score_bundle(
            bundle=bundle,
            psr=psr,
            dsr=dsr,
            edge_to_cost=edge_to_cost,
            stressed_2x_ret=stressed_2x_ret,
            ci_lo=ci_lo,
        )

        return QuantDiagnosticsReport(
            var_95_bar=var_95,
            var_99_bar=var_99,
            cvar_95_bar=cvar_95,
            cvar_99_bar=cvar_99,
            ulcer_index=ulcer_index,
            calmar_ratio=calmar,
            omega_ratio=omega,
            tail_ratio=tail_ratio,
            payoff_ratio=payoff_ratio,
            expectancy_usdt=expectancy,
            recovery_factor=recovery_factor,
            max_consecutive_wins=max_wins,
            max_consecutive_losses=max_losses,
            return_skewness=skew,
            return_excess_kurtosis=excess_kurt,
            probabilistic_sharpe_ratio=psr,
            deflated_sharpe_ratio=dsr,
            bootstrap_mean_trade_return_ci_low=ci_lo,
            bootstrap_mean_trade_return_ci_high=ci_hi,
            edge_to_cost_ratio=edge_to_cost,
            stressed_2x_friction_return=stressed_2x_ret,
            institutional_score=score,
            grade=grade,
            diagnostic_flags=tuple(flags),
        )

    @staticmethod
    def _moments(values: list[float]) -> tuple[float, float]:
        n = len(values)
        if n < 4:
            return 0.0, 0.0
        mean = sum(values) / n
        diffs = [v - mean for v in values]
        m2 = sum(d * d for d in diffs) / n
        if m2 <= 1e-24:
            return 0.0, 0.0
        std = math.sqrt(m2)
        m3 = sum(d**3 for d in diffs) / n
        m4 = sum(d**4 for d in diffs) / n
        skew = m3 / (std**3)
        excess_kurt = (m4 / (m2 * m2)) - 3.0
        return skew, excess_kurt

    @staticmethod
    def _probabilistic_and_deflated_sharpe(
        *,
        bundle: ResearchBundle,
        bar_returns: list[float],
        skew: float,
        excess_kurt: float,
        risk_free_rate_annual: float,
    ) -> tuple[float | None, float | None]:
        n = len(bar_returns)
        if n < 3:
            return None, None
        tf_s = timeframe_to_timedelta(bundle.simulation.timeframe).total_seconds()
        periods_yr = _SECONDS_PER_YEAR / tf_s
        rf_per_bar = (1.0 + risk_free_rate_annual) ** (1.0 / periods_yr) - 1.0
        excess = [r - rf_per_bar for r in bar_returns]
        mean_ex = sum(excess) / n
        var_ex = sum((r - mean_ex) ** 2 for r in excess) / (n - 1)
        if var_ex <= 1e-24:
            return None, None
        sr_bar = mean_ex / math.sqrt(var_ex)

        # Bailey & Lopez de Prado non-normal Sharpe variance factor
        denom_sq = 1.0 - skew * sr_bar + ((excess_kurt + 2.0) / 4.0) * (sr_bar * sr_bar)
        denom = math.sqrt(max(1e-9, denom_sq))
        psr = _norm_cdf((sr_bar * math.sqrt(n - 1)) / denom)

        dsr: float | None = None
        val = bundle.validation
        if val is not None and val.robustness.candidate_count >= 2:
            k = val.robustness.candidate_count
            cand_sharpes = [
                (c.mean_test_sharpe / math.sqrt(periods_yr))
                for c in val.candidate_results
                if c.mean_test_sharpe is not None
            ]
            if len(cand_sharpes) >= 2:
                avg_s = sum(cand_sharpes) / len(cand_sharpes)
                sr_std = math.sqrt(sum((s - avg_s) ** 2 for s in cand_sharpes) / (len(cand_sharpes) - 1))
            else:
                sr_std = max(1e-4, abs(sr_bar) * 0.5)
            sr_star = sr_std * (
                (1.0 - _EULER_GAMMA) * _norm_ppf(1.0 - 1.0 / k) + _EULER_GAMMA * _norm_ppf(1.0 - 1.0 / (k * math.e))
            )
            dsr = _norm_cdf(((sr_bar - sr_star) * math.sqrt(n - 1)) / denom)

        return psr, dsr

    @staticmethod
    def _bootstrap_trade_ci(trade_returns: list[float], iterations: int = 400) -> tuple[float | None, float | None]:
        n = len(trade_returns)
        if n < 5:
            return None, None
        rng = random.Random(42)
        means: list[float] = []
        for _ in range(iterations):
            sample = [trade_returns[rng.randrange(n)] for _ in range(n)]
            means.append(sum(sample) / n)
        means.sort()
        return _percentile_sorted(means, 0.025), _percentile_sorted(means, 0.975)

    @staticmethod
    def _score_bundle(
        *,
        bundle: ResearchBundle,
        psr: float | None,
        dsr: float | None,
        edge_to_cost: float | None,
        stressed_2x_ret: float,
        ci_lo: float | None,
    ) -> tuple[int, str, list[str]]:
        m = bundle.metrics
        flags: list[str] = []
        score = 50.0

        if psr is not None:
            score += (psr - 0.5) * 35.0
            if psr < 0.70:
                flags.append(f"Low Probabilistic Sharpe confidence ({psr * 100:.1f}% < 70%).")
        else:
            score -= 10.0
            flags.append("Probabilistic Sharpe unavailable due to insufficient return observations.")

        if dsr is not None and dsr < 0.65:
            score -= 8.0
            flags.append(f"Multiple-testing risk: Deflated Sharpe={dsr * 100:.1f}% (< 65%).")

        if m.trade_count >= 30:
            score += 12.0
        elif m.trade_count >= 10:
            score += 4.0
        else:
            score -= 12.0
            flags.append(f"Small closed-trade sample ({m.trade_count} trades < 10).")

        if m.max_drawdown <= 0.10:
            score += 10.0
        elif m.max_drawdown >= 0.25:
            score -= 15.0
            flags.append(f"Elevated max drawdown ({m.max_drawdown * 100:.2f}% >= 25%).")

        if stressed_2x_ret > 0.0 and (edge_to_cost is None or edge_to_cost >= 2.0):
            score += 10.0
        elif stressed_2x_ret <= 0.0:
            score -= 10.0
            flags.append("Strategy edge turns non-positive under 2x friction stress test.")

        if ci_lo is not None and ci_lo > 0.0:
            score += 6.0

        if bundle.validation is not None and not bundle.validation.holdout_result.holdout_used_for_selection:
            score += 6.0
        else:
            flags.append("No isolated walk-forward + holdout validation report attached.")

        bounded = max(0, min(100, round(score)))
        if bounded >= 85:
            grade = "A"
        elif bounded >= 70:
            grade = "B"
        elif bounded >= 55:
            grade = "C"
        elif bounded >= 40:
            grade = "D"
        else:
            grade = "F"
        return bounded, grade, flags
