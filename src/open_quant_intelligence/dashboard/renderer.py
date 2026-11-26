"""Self-contained HTML5 + inline SVG renderer for the M7 Research Dashboard."""

from __future__ import annotations

import html
import json
from typing import Sequence

from open_quant_intelligence.dashboard.contracts import ExperimentComparisonRow, ResearchBundle


def _fmt_pct(val: float | None) -> str:
    return f"{val * 100.0:.2f}%" if val is not None else "N/A (undefined)"


def _fmt_num(val: float | None, digits: int = 4) -> str:
    return f"{val:.{digits}f}" if val is not None else "N/A (undefined)"


def _svg_polyline(values: Sequence[float], width: int = 720, height: int = 180, stroke: str = "#2563eb") -> str:
    if len(values) < 2:
        return "<p>Insufficient points for chart.</p>"
    min_v = min(values)
    max_v = max(values)
    span = (max_v - min_v) if max_v > min_v else 1.0
    pad = 12
    usable_w = width - 2 * pad
    usable_h = height - 2 * pad
    pts: list[str] = []
    for idx, val in enumerate(values):
        x = pad + (idx / (len(values) - 1)) * usable_w
        y = pad + (1.0 - (val - min_v) / span) * usable_h
        pts.append(f"{x:.1f},{y:.1f}")
    return (
        f'<svg viewBox="0 0 {width} {height}" width="100%" height="{height}" '
        f'style="background:#0f172a;border-radius:8px;border:1px solid #1e293b;">'
        f'<polyline fill="none" stroke="{stroke}" stroke-width="2" points="{" ".join(pts)}" />'
        f"</svg>"
    )


def render_dashboard_html(
    bundle: ResearchBundle,
    comparisons: Sequence[ExperimentComparisonRow] = (),
) -> str:
    """Render a read-only, self-contained HTML5 research dashboard for an M0-M6 bundle."""
    m = bundle.metrics
    b = bundle.benchmark
    d = bundle.dataset
    sim = bundle.simulation

    equity_vals = [pt.total_equity for pt in sim.equity_curve]
    dd_vals = [pt.drawdown_from_peak * 100.0 for pt in sim.equity_curve]

    warnings_html = "".join(f"<li>{html.escape(w)}</li>" for w in m.validity_warnings) or "<li>None</li>"

    trades_rows = "".join(
        f"<tr><td>{t.trade_id}</td><td>{html.escape(t.entry_time.isoformat())}</td>"
        f"<td>{html.escape(t.exit_time.isoformat())}</td><td>{t.entry_price:.4f}</td>"
        f"<td>{t.exit_price:.4f}</td><td>{t.quantity:.6f}</td><td>{t.net_pnl:.2f}</td>"
        f"<td>{_fmt_pct(t.return_pct)}</td><td>{t.holding_bars}</td></tr>"
        for t in sim.closed_trades
    )
    if not trades_rows:
        trades_rows = '<tr><td colspan="9">No closed round-trip trades in window.</td></tr>'

    regimes_rows = "".join(
        f"<tr><td>{html.escape(r.regime.value)}</td><td>{r.bar_count}</td>"
        f"<td>{_fmt_pct(r.bar_share)}</td><td>{_fmt_pct(r.mean_bar_return)}</td>"
        f"<td>{_fmt_pct(r.cumulative_bar_return)}</td><td>{r.trade_count}</td>"
        f"<td>{_fmt_pct(r.trade_win_rate)}</td><td>{r.total_trade_net_pnl:.2f}</td></tr>"
        for r in bundle.regimes.breakdowns
    )

    val_section = "<p>Walk-forward &amp; holdout validation not executed for this bundle.</p>"
    if bundle.validation is not None:
        v = bundle.validation
        hr = v.holdout_result
        sens_rows = "".join(
            f"<tr><td><code>{html.escape(p.config_fingerprint[:18])}...</code></td>"
            f"<td><code>{html.escape(json.dumps(p.params, sort_keys=True))}</code></td>"
            f"<td>{_fmt_pct(p.mean_test_return)}</td><td>{_fmt_pct(p.worst_test_drawdown)}</td>"
            f"<td>{p.total_test_trades}</td><td>{p.selection_score:.4f}</td></tr>"
            for p in v.robustness.parameter_sensitivity
        )
        lim_items = "".join(f"<li>{html.escape(x)}</li>" for x in v.robustness.methodology_limitations)
        samp_items = "".join(f"<li>{html.escape(x)}</li>" for x in v.robustness.sample_size_warnings) or "<li>None</li>"
        val_section = f"""
        <div class="grid">
          <div class="card"><h4>Holdout Isolation</h4>
            <p>Used for selection: <strong>{hr.holdout_used_for_selection}</strong></p></div>
          <div class="card"><h4>Holdout Total Return</h4>
            <p>{_fmt_pct(hr.holdout_metrics.total_return)}</p></div>
          <div class="card"><h4>Holdout Excess vs B&amp;H</h4>
            <p>{_fmt_pct(hr.benchmark_comparison.excess_total_return)}</p></div>
          <div class="card"><h4>Positive Fold Ratio</h4>
            <p>{_fmt_pct(v.robustness.selected_positive_fold_ratio)}</p></div>
        </div>
        <h4>Parameter Sensitivity (Development Folds Only)</h4>
        <table><thead><tr><th>Config</th><th>Params</th><th>Mean Test Return</th>
          <th>Worst DD</th><th>Trades</th><th>Score</th></tr></thead>
        <tbody>{sens_rows}</tbody></table>
        <h4>Sample Size Warnings</h4><ul>{samp_items}</ul>
        <h4>Methodology Limitations</h4><ul>{lim_items}</ul>
        """

    comp_rows = "".join(
        f"<tr><td>{html.escape(c.experiment_label)}</td><td>{html.escape(c.strategy_id)}</td>"
        f"<td><code>{html.escape(c.strategy_config_fingerprint[:18])}...</code></td>"
        f"<td>{_fmt_pct(c.total_return)}</td><td>{_fmt_num(c.sharpe_ratio, 3)}</td>"
        f"<td>{_fmt_pct(c.max_drawdown)}</td><td>{c.trade_count}</td>"
        f"<td>{_fmt_pct(c.excess_total_return_vs_bh)}</td><td>{_fmt_pct(c.holdout_return)}</td></tr>"
        for c in comparisons
    )
    if not comp_rows:
        comp_rows = '<tr><td colspan="9">Single experiment loaded.</td></tr>'

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<title>OQI V2 Research Dashboard — {html.escape(bundle.experiment_label)}</title>
<style>
  body {{ font-family: system-ui, -apple-system, sans-serif;
    background: #020617; color: #e2e8f0; margin: 0; padding: 24px; }}
  h1, h2, h3, h4 {{ color: #f8fafc; }}
  .badge {{ display: inline-block; background: #1e293b; color: #38bdf8;
    padding: 4px 10px; border-radius: 999px; font-size: 12px; }}
  .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 12px; margin: 12px 0; }}
  .card {{ background: #0f172a; border: 1px solid #1e293b; border-radius: 8px; padding: 12px; }}
  table {{ width: 100%; border-collapse: collapse; margin: 12px 0; font-size: 13px; }}
  th, td {{ border: 1px solid #1e293b; padding: 8px; text-align: left; }}
  th {{ background: #0f172a; color: #94a3b8; }}
  code {{ color: #7dd3fc; }}
  .warn {{ background: #451a03; border: 1px solid #92400e; border-radius: 8px; padding: 12px; margin: 12px 0; }}
</style>
</head>
<body>
  <span class="badge">READ-ONLY RESEARCH INTERFACE (NO LIVE EXECUTION)</span>
  <h1>OQI V2 Research Dashboard — {html.escape(bundle.experiment_label)}</h1>
  <p>Dataset: <code>{html.escape(d.dataset_identity)}</code> |
    Snapshot: <code>{html.escape(d.snapshot_id)}</code> |
    Integrity Gaps: <strong>{d.gap_count}</strong> ({d.record_count}/{d.expected_records} records)</p>

  <h2>1. Performance &amp; Benchmark Summary</h2>
  <div class="grid">
    <div class="card"><h4>Total Return (MTM)</h4><p>{_fmt_pct(m.total_return)}</p></div>
    <div class="card"><h4>Realized PnL / Return</h4><p>{m.realized_pnl:.2f} ({_fmt_pct(m.realized_return)})</p></div>
    <div class="card"><h4>Unrealized PnL</h4><p>{m.unrealized_pnl:.2f}</p></div>
    <div class="card"><h4>CAGR</h4><p>{_fmt_pct(m.cagr)}</p></div>
    <div class="card"><h4>Max Drawdown</h4><p>{_fmt_pct(m.max_drawdown)} ({m.max_drawdown_duration_bars} bars)</p></div>
    <div class="card"><h4>Sharpe / Sortino</h4>
      <p>{_fmt_num(m.sharpe_ratio, 3)} / {_fmt_num(m.sortino_ratio, 3)}</p></div>
    <div class="card"><h4>Win Rate / Profit Factor</h4>
      <p>{_fmt_pct(m.win_rate)} / {_fmt_num(m.profit_factor, 3)}</p></div>
    <div class="card"><h4>Excess vs Buy &amp; Hold</h4><p>{_fmt_pct(b.excess_total_return)}</p></div>
    <div class="card"><h4>Friction Cost (Fees + Slippage)</h4>
      <p>{m.total_friction_cost:.2f} ({_fmt_pct(m.friction_drag_on_initial_cash)})</p></div>
    <div class="card"><h4>Trades / Open / Exposure</h4>
      <p>{m.trade_count} / {m.open_position_count} / {_fmt_pct(m.exposure_ratio)}</p></div>
  </div>
  <div class="warn"><strong>Metric Validity Warnings:</strong><ul>{warnings_html}</ul></div>

  <h2>2. Equity Curve &amp; Drawdown</h2>
  <h4>Equity Curve</h4>{_svg_polyline(equity_vals, stroke="#22c55e")}
  <h4>Drawdown (%)</h4>{_svg_polyline(dd_vals, stroke="#ef4444")}

  <h2>3. Closed Trade History</h2>
  <table><thead><tr><th>ID</th><th>Entry</th><th>Exit</th><th>Entry Px</th>
    <th>Exit Px</th><th>Qty</th><th>Net PnL</th><th>Return</th><th>Bars</th></tr></thead>
  <tbody>{trades_rows}</tbody></table>

  <h2>4. Walk-Forward, Holdout &amp; Sensitivity</h2>
  {val_section}

  <h2>5. Market Regimes &amp; ML Justification</h2>
  <p><em>{html.escape(bundle.regimes.ml_justification_note)}</em></p>
  <table><thead><tr><th>Regime</th><th>Bars</th><th>Share</th><th>Mean Bar Ret</th>
    <th>Cum Ret</th><th>Trades</th><th>Win Rate</th><th>Net PnL</th></tr></thead>
  <tbody>{regimes_rows}</tbody></table>

  <h2>6. Experiment Comparison</h2>
  <table><thead><tr><th>Experiment</th><th>Strategy</th><th>Config</th><th>Return</th>
    <th>Sharpe</th><th>Max DD</th><th>Trades</th><th>Excess vs B&amp;H</th>
    <th>Holdout Ret</th></tr></thead>
  <tbody>{comp_rows}</tbody></table>

  <h2>7. Provenance &amp; Reproducibility</h2>
  <ul>
    <li>Dataset Content Fingerprint: <code>{html.escape(sim.dataset_content_fingerprint)}</code></li>
    <li>Strategy ID &amp; Version: <code>{html.escape(sim.strategy_id)}</code> v{html.escape(sim.strategy_version)}</li>
    <li>Strategy Config Fingerprint: <code>{html.escape(sim.strategy_config_fingerprint)}</code></li>
    <li>Strategy Params: <code>{html.escape(json.dumps(bundle.strategy_params, sort_keys=True))}</code></li>
    <li>Simulation Config Fingerprint: <code>{html.escape(sim.simulation_config_fingerprint)}</code></li>
    <li>Regime Config Fingerprint: <code>{html.escape(bundle.regimes.regime_config_fingerprint)}</code></li>
  </ul>
</body>
</html>
"""
