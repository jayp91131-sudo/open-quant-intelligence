"""Market regime performance attribution analyzer (M6)."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import Sequence

from open_quant_intelligence.domain.candle import Candle
from open_quant_intelligence.regimes.classifier import RegimeClassifier
from open_quant_intelligence.regimes.contracts import (
    CompositeRegime,
    RegimeAnalysisReport,
    RegimeBarState,
    RegimeBreakdown,
    RegimeConfig,
)
from open_quant_intelligence.simulation.contracts import SimulationReport

_ML_JUSTIFICATION_NOTE = (
    "ML model intentionally omitted (ml_model_used=False): for OHLCV spot research on limited "
    "historical samples, a transparent causal rule-based regime classifier (EMA spread, expanding "
    "realized-volatility median, RSI-14, and relative volume) avoids small-sample overfitting, "
    "eliminates look-ahead leakage, and requires no external ML runtime dependencies."
)


class RegimeAnalyzer:
    """Attributes M3 simulation returns and closed trades across causal M6 market regimes."""

    @classmethod
    def analyze(
        cls,
        candles: Sequence[Candle],
        simulation_report: SimulationReport,
        config: RegimeConfig | None = None,
    ) -> RegimeAnalysisReport:
        """Classify candle regimes causally and summarize simulation performance by regime."""
        cfg = config or RegimeConfig()
        bar_states = RegimeClassifier.classify_series(candles, cfg)
        state_by_ts: dict[datetime, RegimeBarState] = {s.timestamp: s for s in bar_states}

        curve = simulation_report.equity_curve
        bar_returns_by_regime: dict[CompositeRegime, list[float]] = defaultdict(list)
        bar_counts_by_regime: dict[CompositeRegime, int] = defaultdict(int)

        for idx, pt in enumerate(curve):
            state = state_by_ts.get(pt.timestamp)
            if state is None:
                continue
            bar_counts_by_regime[state.composite_regime] += 1
            if idx > 0 and curve[idx - 1].total_equity > 0.0:
                ret = (pt.total_equity - curve[idx - 1].total_equity) / curve[idx - 1].total_equity
                bar_returns_by_regime[state.composite_regime].append(ret)

        # Attribute closed trades to the regime active at entry bar (lookup by entry_time <= timestamp)
        trades_by_regime: dict[CompositeRegime, list[float]] = defaultdict(list)
        sorted_states = sorted(bar_states, key=lambda s: s.timestamp)
        for trade in simulation_report.closed_trades:
            matched_regime = sorted_states[0].composite_regime
            for s in sorted_states:
                if s.timestamp >= trade.entry_time:
                    matched_regime = s.composite_regime
                    break
            trades_by_regime[matched_regime].append(trade.net_pnl)

        total_bars = len(curve) if curve else len(bar_states)
        breakdowns: list[RegimeBreakdown] = []
        for regime in CompositeRegime:
            b_cnt = bar_counts_by_regime.get(regime, 0)
            if b_cnt == 0 and not trades_by_regime.get(regime):
                continue
            rets = bar_returns_by_regime.get(regime, [])
            mean_ret = (sum(rets) / len(rets)) if rets else None
            cum_ret = 1.0
            for r in rets:
                cum_ret *= 1.0 + r
            cum_ret -= 1.0

            t_pnls = trades_by_regime.get(regime, [])
            t_cnt = len(t_pnls)
            win_rate = (sum(1 for p in t_pnls if p > 0.0) / t_cnt) if t_cnt > 0 else None

            breakdowns.append(
                RegimeBreakdown(
                    regime=regime,
                    bar_count=b_cnt,
                    bar_share=(b_cnt / total_bars) if total_bars > 0 else 0.0,
                    mean_bar_return=mean_ret,
                    cumulative_bar_return=cum_ret,
                    trade_count=t_cnt,
                    trade_win_rate=win_rate,
                    total_trade_net_pnl=sum(t_pnls),
                )
            )

        return RegimeAnalysisReport(
            dataset_identity=simulation_report.dataset_identity,
            snapshot_id=simulation_report.snapshot_id,
            regime_config_fingerprint=cfg.compute_fingerprint(),
            bar_states=bar_states,
            breakdowns=tuple(breakdowns),
            ml_model_used=False,
            ml_justification_note=_ML_JUSTIFICATION_NOTE,
        )
