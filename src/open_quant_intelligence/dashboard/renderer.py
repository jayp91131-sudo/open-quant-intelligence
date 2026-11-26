"""Self-contained HTML5 + inline SVG renderer for the M7 Research Dashboard."""

from __future__ import annotations

import html
import json
from typing import Sequence

from open_quant_intelligence.dashboard.contracts import ExperimentComparisonRow, ResearchBundle


def _fmt_pct(val: float | None) -> str:
    return f"{val * 100.0:.2f}%" if val is not None else "N/A"


def _fmt_num(val: float | None, digits: int = 4) -> str:
    return f"{val:.{digits}f}" if val is not None else "N/A"


def _tone_class(val: float | None) -> str:
    if val is None:
        return "muted"
    return "pos" if val >= 0.0 else "neg"


def _cost_tone(val: float) -> str:
    return "neg" if val > 0.0 else "muted"


def _svg_polyline(
    values: Sequence[float],
    *,
    stroke: str = "#10B981",
    unit: str = "",
    digits: int = 2,
) -> str:
    width = 720
    height = 176
    if len(values) < 2:
        return '<p class="muted">Insufficient points for chart.</p>'
    min_v = min(values)
    max_v = max(values)
    is_flat = max_v == min_v
    pad_l = 64
    pad_r = 16
    pad_t = 18
    pad_b = 26
    usable_w = width - pad_l - pad_r
    usable_h = height - pad_t - pad_b

    pts: list[str] = []
    for idx, val in enumerate(values):
        x = pad_l + (idx / (len(values) - 1)) * usable_w
        if is_flat:
            y = pad_t + usable_h * 0.5
        else:
            y = pad_t + (1.0 - (val - min_v) / (max_v - min_v)) * usable_h
        pts.append(f"{x:.1f},{y:.1f}")

    mid_y = pad_t + usable_h * 0.5
    bot_y = pad_t + usable_h
    max_lbl = f"{max_v:.{digits}f}{unit}"
    min_lbl = f"{min_v:.{digits}f}{unit}"
    end_lbl = f"Latest: {values[-1]:.{digits}f}{unit}"
    flat_note = " (flat)" if is_flat else ""

    return (
        f'<svg viewBox="0 0 {width} {height}" '
        f'style="width:100%;height:auto;display:block;background:rgba(9,11,18,0.55);'
        f'border-radius:12px;border:1px solid rgba(255,255,255,0.08);">'
        f'<line x1="{pad_l}" y1="{pad_t}" x2="{width - pad_r}" y2="{pad_t}" '
        f'stroke="rgba(255,255,255,0.08)" stroke-dasharray="3,3" />'
        f'<line x1="{pad_l}" y1="{mid_y:.1f}" x2="{width - pad_r}" y2="{mid_y:.1f}" '
        f'stroke="rgba(255,255,255,0.06)" stroke-dasharray="3,3" />'
        f'<line x1="{pad_l}" y1="{bot_y}" x2="{width - pad_r}" y2="{bot_y}" '
        f'stroke="rgba(255,255,255,0.12)" />'
        f'<text x="{pad_l - 8}" y="{pad_t + 4}" text-anchor="end" fill="#94A3B8" '
        f'font-size="11" font-family="ui-monospace,monospace">{html.escape(max_lbl)}</text>'
        f'<text x="{pad_l - 8}" y="{bot_y + 4}" text-anchor="end" fill="#94A3B8" '
        f'font-size="11" font-family="ui-monospace,monospace">{html.escape(min_lbl)}</text>'
        f'<text x="{pad_l}" y="{height - 6}" fill="#71717A" font-size="10" '
        f'font-family="ui-monospace,monospace">t=0</text>'
        f'<text x="{width - pad_r}" y="{height - 6}" text-anchor="end" fill="#CBD5E1" '
        f'font-size="10" font-family="ui-monospace,monospace">{html.escape(end_lbl + flat_note)}</text>'
        f'<polyline fill="none" stroke="{stroke}" stroke-width="2" points="{" ".join(pts)}" />'
        f"</svg>"
    )


def render_dashboard_html(
    bundle: ResearchBundle,
    comparisons: Sequence[ExperimentComparisonRow] = (),
) -> str:
    """Render a read-only, Glassmorphic HTML5 dashboard for an M0-M6 bundle."""
    m = bundle.metrics
    b = bundle.benchmark
    d = bundle.dataset
    sim = bundle.simulation

    equity_vals = [pt.total_equity for pt in sim.equity_curve]
    dd_vals = [pt.drawdown_from_peak * 100.0 for pt in sim.equity_curve]

    warnings_html = "".join(f"<li>{html.escape(w)}</li>" for w in m.validity_warnings) or "<li>None</li>"

    trades_rows = "".join(
        f"<tr><td>{t.trade_id}</td>"
        f"<td><code>{html.escape(t.entry_time.isoformat())}</code></td>"
        f"<td><code>{html.escape(t.exit_time.isoformat())}</code></td>"
        f"<td class='num'>{t.entry_price:.4f}</td>"
        f"<td class='num'>{t.exit_price:.4f}</td>"
        f"<td class='num'>{t.quantity:.6f}</td>"
        f"<td class='num {_tone_class(t.net_pnl)}'>{t.net_pnl:.2f}</td>"
        f"<td class='num {_tone_class(t.return_pct)}'>{_fmt_pct(t.return_pct)}</td>"
        f"<td class='num'>{t.holding_bars}</td></tr>"
        for t in sim.closed_trades
    )
    if not trades_rows:
        trades_rows = '<tr><td colspan="9" class="muted">No closed round-trip trades in window.</td></tr>'

    regimes_rows = "".join(
        f"<tr><td>{html.escape(r.regime.value)}</td>"
        f"<td class='num'>{r.bar_count}</td>"
        f"<td class='num'>{_fmt_pct(r.bar_share)}</td>"
        f"<td class='num {_tone_class(r.mean_bar_return)}'>{_fmt_pct(r.mean_bar_return)}</td>"
        f"<td class='num {_tone_class(r.cumulative_bar_return)}'>{_fmt_pct(r.cumulative_bar_return)}</td>"
        f"<td class='num'>{r.trade_count}</td>"
        f"<td class='num'>{_fmt_pct(r.trade_win_rate)}</td>"
        f"<td class='num {_tone_class(r.total_trade_net_pnl)}'>{r.total_trade_net_pnl:.2f}</td></tr>"
        for r in bundle.regimes.breakdowns
    )

    val_section = '<p class="muted">Walk-forward &amp; holdout validation not executed for this bundle.</p>'
    if bundle.validation is not None:
        v = bundle.validation
        hr = v.holdout_result
        isolated_ok = not hr.holdout_used_for_selection
        iso_label = "ISOLATED (True)" if isolated_ok else "CONTAMINATED (False)"
        iso_cls = "pos" if isolated_ok else "neg"
        sens_rows = "".join(
            f"<tr><td><code>{html.escape(p.config_fingerprint[:18])}...</code></td>"
            f"<td><code>{html.escape(json.dumps(p.params, sort_keys=True))}</code></td>"
            f"<td class='num {_tone_class(p.mean_test_return)}'>{_fmt_pct(p.mean_test_return)}</td>"
            f"<td class='num {_cost_tone(p.worst_test_drawdown)}'>{_fmt_pct(p.worst_test_drawdown)}</td>"
            f"<td class='num'>{p.total_test_trades}</td>"
            f"<td class='num'>{p.selection_score:.4f}</td></tr>"
            for p in v.robustness.parameter_sensitivity
        )
        lim_items = "".join(f"<li>{html.escape(x)}</li>" for x in v.robustness.methodology_limitations)
        samp_items = "".join(f"<li>{html.escape(x)}</li>" for x in v.robustness.sample_size_warnings) or "<li>None</li>"
        val_section = f"""
        <div class="bento-4">
          <div class="card card-nested"><div class="lbl">Holdout Isolation</div>
            <div class="val {iso_cls}" style="font-size:15px;">{iso_label}</div></div>
          <div class="card card-nested"><div class="lbl">Holdout Total Return</div>
            <div class="val {_tone_class(hr.holdout_metrics.total_return)}">
              {_fmt_pct(hr.holdout_metrics.total_return)}</div></div>
          <div class="card card-nested"><div class="lbl">Holdout Excess vs B&amp;H</div>
            <div class="val {_tone_class(hr.benchmark_comparison.excess_total_return)}">
              {_fmt_pct(hr.benchmark_comparison.excess_total_return)}</div></div>
          <div class="card card-nested"><div class="lbl">Positive Fold Ratio</div>
            <div class="val">{_fmt_pct(v.robustness.selected_positive_fold_ratio)}</div></div>
        </div>
        <div class="subhead">Parameter Sensitivity (Development Folds Only)</div>
        <div class="table-wrap">
          <table><thead><tr><th>Config</th><th>Params</th><th class="num">Mean Test Ret</th>
            <th class="num">Worst DD</th><th class="num">Trades</th><th class="num">Score</th></tr></thead>
          <tbody>{sens_rows}</tbody></table>
        </div>
        <div class="bento-2" style="margin-top:10px;margin-bottom:0;">
          <div class="card card-nested"><div class="lbl">Sample Size Warnings</div><ul>{samp_items}</ul></div>
          <div class="card card-nested"><div class="lbl">Methodology Limitations</div><ul>{lim_items}</ul></div>
        </div>
        """

    comp_rows = "".join(
        f"<tr><td>{html.escape(c.experiment_label)}</td><td>{html.escape(c.strategy_id)}</td>"
        f"<td><code>{html.escape(c.strategy_config_fingerprint[:18])}...</code></td>"
        f"<td class='num {_tone_class(c.total_return)}'>{_fmt_pct(c.total_return)}</td>"
        f"<td class='num'>{_fmt_num(c.sharpe_ratio, 3)}</td>"
        f"<td class='num {_cost_tone(c.max_drawdown)}'>{_fmt_pct(c.max_drawdown)}</td>"
        f"<td class='num'>{c.trade_count}</td>"
        f"<td class='num {_tone_class(c.excess_total_return_vs_bh)}'>{_fmt_pct(c.excess_total_return_vs_bh)}</td>"
        f"<td class='num {_tone_class(c.holdout_return)}'>{_fmt_pct(c.holdout_return)}</td></tr>"
        for c in comparisons
    )
    if not comp_rows:
        comp_rows = '<tr><td colspan="9" class="muted">Single experiment loaded.</td></tr>'

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>OQI V2 Research Dashboard — {html.escape(bundle.experiment_label)}</title>
<style>
  *, *::before, *::after {{ box-sizing: border-box; }}
  body {{
    font-family: -apple-system, BlinkMacSystemFont, "Inter", "Segoe UI", sans-serif;
    background-color: #05070e;
    background-image:
      radial-gradient(circle at 12% 14%, rgba(16, 185, 129, 0.16), transparent 36%),
      radial-gradient(circle at 86% 18%, rgba(56, 189, 248, 0.14), transparent 38%),
      radial-gradient(circle at 52% 88%, rgba(244, 63, 94, 0.10), transparent 42%);
    background-attachment: fixed;
    color: #F4F4F5; margin: 0; padding: 20px; line-height: 1.45;
  }}
  .wrap {{ max-width: 1440px; margin: 0 auto; }}
  .topbar {{
    display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center;
    gap: 12px; padding: 14px 18px;
    background: rgba(17, 20, 30, 0.56);
    backdrop-filter: blur(18px) saturate(160%);
    -webkit-backdrop-filter: blur(18px) saturate(160%);
    border: 1px solid rgba(255, 255, 255, 0.12);
    box-shadow: 0 8px 32px rgba(0, 0, 0, 0.45), inset 0 1px 0 rgba(255, 255, 255, 0.08);
    border-radius: 16px; margin-bottom: 12px;
  }}
  .title {{ font-size: 16px; font-weight: 600; letter-spacing: -0.01em; margin: 0; }}
  .meta {{ font-size: 12px; color: #A1A1AA; margin-top: 4px; }}
  .badge {{
    display: inline-block; background: rgba(16, 185, 129, 0.12); color: #34D399;
    border: 1px solid rgba(16, 185, 129, 0.30); padding: 5px 12px; border-radius: 999px;
    font-size: 11px; font-weight: 600; letter-spacing: 0.05em;
  }}
  .bento-5 {{
    display: grid; grid-template-columns: repeat(5, minmax(0, 1fr));
    gap: 10px; margin-bottom: 12px;
  }}
  .bento-4 {{
    display: grid; grid-template-columns: repeat(4, minmax(0, 1fr));
    gap: 10px; margin-bottom: 12px;
  }}
  .bento-2 {{
    display: grid; grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 12px; margin-bottom: 12px;
  }}
  @media (max-width: 1100px) {{
    .bento-5 {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
    .bento-4 {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
    .bento-2 {{ grid-template-columns: 1fr; }}
  }}
  @media (max-width: 600px) {{
    .bento-5, .bento-4 {{ grid-template-columns: 1fr; }}
  }}
  .card {{
    min-width: 0;
    background: rgba(17, 20, 30, 0.54);
    backdrop-filter: blur(16px) saturate(155%);
    -webkit-backdrop-filter: blur(16px) saturate(155%);
    border: 1px solid rgba(255, 255, 255, 0.11);
    box-shadow: 0 8px 28px rgba(0, 0, 0, 0.38), inset 0 1px 0 rgba(255, 255, 255, 0.07);
    border-radius: 16px; padding: 14px 16px;
  }}
  .card-nested {{
    background: rgba(9, 11, 18, 0.52);
    backdrop-filter: none;
    -webkit-backdrop-filter: none;
    border: 1px solid rgba(255, 255, 255, 0.08);
    box-shadow: none;
    border-radius: 12px;
    padding: 12px 14px;
  }}
  .lbl {{
    font-size: 11px; text-transform: uppercase; letter-spacing: 0.06em;
    color: #94A3B8; margin-bottom: 6px; font-weight: 600;
  }}
  .val {{
    font-size: 18px; font-weight: 600;
    font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
    font-variant-numeric: tabular-nums;
  }}
  .subhead {{
    font-size: 12px; font-weight: 600; text-transform: uppercase;
    letter-spacing: 0.06em; color: #CBD5E1; margin: 14px 0 8px 0;
  }}
  .pos {{ color: #10B981; }}
  .neg {{ color: #F43F5E; }}
  .muted {{ color: #94A3B8; }}
  .num {{
    text-align: right;
    font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
    font-variant-numeric: tabular-nums;
  }}
  .table-wrap {{ width: 100%; overflow-x: auto; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 12px; }}
  th, td {{ border-bottom: 1px solid rgba(255, 255, 255, 0.08); padding: 7px 8px; text-align: left; }}
  th {{
    color: #94A3B8; font-weight: 600; text-transform: uppercase;
    font-size: 10px; letter-spacing: 0.06em; white-space: nowrap;
  }}
  code {{
    color: #E4E4E7; background: rgba(9, 11, 18, 0.65); border: 1px solid rgba(255, 255, 255, 0.10);
    padding: 1px 6px; border-radius: 6px; font-size: 11px;
    font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
    display: inline-block; max-width: 100%; overflow-wrap: anywhere; word-break: break-word;
    vertical-align: middle;
  }}
  ul {{ margin: 6px 0 0 18px; padding: 0; font-size: 12px; color: #D4D4D8; }}
  li {{ margin-bottom: 4px; }}
  .warn-card {{
    background: rgba(244, 63, 94, 0.08);
    backdrop-filter: blur(16px) saturate(150%);
    -webkit-backdrop-filter: blur(16px) saturate(150%);
    border: 1px solid rgba(244, 63, 94, 0.32);
    box-shadow: 0 8px 24px rgba(0, 0, 0, 0.35), inset 0 1px 0 rgba(255, 255, 255, 0.06);
    border-radius: 16px; padding: 12px 16px; margin-bottom: 12px;
  }}
  .warn-card .lbl {{ color: #FB7185; }}
</style>
</head>
<body>
<div class="wrap">
  <div class="topbar">
    <div>
      <h1 class="title">OQI V2 Research Dashboard — {html.escape(bundle.experiment_label)}</h1>
      <div class="meta">
        Dataset <code>{html.escape(d.dataset_identity)}</code> &middot;
        Snapshot <code>{html.escape(d.snapshot_id)}</code> &middot;
        Integrity Gaps: <span class="num {"pos" if d.gap_count == 0 else "neg"}">{d.gap_count}</span>
        (<span class="num">{d.record_count}/{d.expected_records}</span> bars)
      </div>
    </div>
    <span class="badge">READ-ONLY RESEARCH INTERFACE (NO LIVE EXECUTION)</span>
  </div>

  <div class="bento-5">
    <div class="card"><div class="lbl">Total Return (MTM)</div>
      <div class="val {_tone_class(m.total_return)}">{_fmt_pct(m.total_return)}</div></div>
    <div class="card"><div class="lbl">Realized PnL / Return</div>
      <div class="val {_tone_class(m.realized_pnl)}">{m.realized_pnl:.2f} ({_fmt_pct(m.realized_return)})</div></div>
    <div class="card"><div class="lbl">Unrealized PnL</div>
      <div class="val {_tone_class(m.unrealized_pnl)}">{m.unrealized_pnl:.2f}</div></div>
    <div class="card"><div class="lbl">CAGR</div>
      <div class="val {_tone_class(m.cagr)}">{_fmt_pct(m.cagr)}</div></div>
    <div class="card"><div class="lbl">Max Drawdown</div>
      <div class="val {_cost_tone(m.max_drawdown)}">
        {_fmt_pct(m.max_drawdown)} ({m.max_drawdown_duration_bars}b)</div></div>
    <div class="card"><div class="lbl">Sharpe / Sortino</div>
      <div class="val">{_fmt_num(m.sharpe_ratio, 3)} / {_fmt_num(m.sortino_ratio, 3)}</div></div>
    <div class="card"><div class="lbl">Win Rate / Profit Factor</div>
      <div class="val">{_fmt_pct(m.win_rate)} / {_fmt_num(m.profit_factor, 3)}</div></div>
    <div class="card"><div class="lbl">Excess vs Buy &amp; Hold</div>
      <div class="val {_tone_class(b.excess_total_return)}">{_fmt_pct(b.excess_total_return)}</div></div>
    <div class="card"><div class="lbl">Friction (Fees + Slippage)</div>
      <div class="val {_cost_tone(m.total_friction_cost)}">
        {m.total_friction_cost:.2f} ({_fmt_pct(m.friction_drag_on_initial_cash)})</div></div>
    <div class="card"><div class="lbl">Trades / Open / Exposure</div>
      <div class="val">{m.trade_count} / {m.open_position_count} / {_fmt_pct(m.exposure_ratio)}</div></div>
  </div>

  <div class="warn-card"><div class="lbl">Metric Validity Warnings</div><ul>{warnings_html}</ul></div>

  <div class="bento-2">
    <div class="card"><div class="lbl">Equity Curve</div>
      {_svg_polyline(equity_vals, stroke="#10B981", unit="", digits=2)}</div>
    <div class="card"><div class="lbl">Drawdown (%)</div>
      {_svg_polyline(dd_vals, stroke="#F43F5E", unit="%", digits=2)}</div>
  </div>

  <div class="card" style="margin-bottom:12px;">
    <div class="lbl">Closed Trade History</div>
    <div class="table-wrap">
      <table><thead><tr><th>ID</th><th>Entry</th><th>Exit</th>
        <th class="num">Entry Px</th><th class="num">Exit Px</th><th class="num">Qty</th>
        <th class="num">Net PnL</th><th class="num">Return</th><th class="num">Bars</th></tr></thead>
      <tbody>{trades_rows}</tbody></table>
    </div>
  </div>

  <div class="card" style="margin-bottom:12px;">
    <div class="lbl">Walk-Forward, Holdout &amp; Sensitivity</div>
    {val_section}
  </div>

  <div class="bento-2">
    <div class="card">
      <div class="lbl">Market Regimes &amp; ML Justification</div>
      <p style="font-size:12px;color:#A1A1AA;margin:4px 0 10px 0;">
        {html.escape(bundle.regimes.ml_justification_note)}</p>
      <div class="table-wrap">
        <table><thead><tr><th>Regime</th><th class="num">Bars</th><th class="num">Share</th>
          <th class="num">Mean Ret</th><th class="num">Cum Ret</th><th class="num">Trades</th>
          <th class="num">Win Rate</th><th class="num">Net PnL</th></tr></thead>
        <tbody>{regimes_rows}</tbody></table>
      </div>
    </div>
    <div class="card">
      <div class="lbl">Provenance &amp; Reproducibility</div>
      <ul>
        <li>Dataset Fingerprint: <code>{html.escape(sim.dataset_content_fingerprint)}</code></li>
        <li>Strategy: <code>{html.escape(sim.strategy_id)}</code> v{html.escape(sim.strategy_version)}</li>
        <li>Strategy Config: <code>{html.escape(sim.strategy_config_fingerprint)}</code></li>
        <li>Strategy Params: <code>{html.escape(json.dumps(bundle.strategy_params, sort_keys=True))}</code></li>
        <li>Simulation Config: <code>{html.escape(sim.simulation_config_fingerprint)}</code></li>
        <li>Regime Config: <code>{html.escape(bundle.regimes.regime_config_fingerprint)}</code></li>
      </ul>
    </div>
  </div>

  <div class="card">
    <div class="lbl">Experiment Comparison</div>
    <div class="table-wrap">
      <table><thead><tr><th>Experiment</th><th>Strategy</th><th>Config</th>
        <th class="num">Return</th><th class="num">Sharpe</th><th class="num">Max DD</th>
        <th class="num">Trades</th><th class="num">Excess vs B&amp;H</th>
        <th class="num">Holdout Ret</th></tr></thead>
      <tbody>{comp_rows}</tbody></table>
    </div>
  </div>
</div>
</body>
</html>
"""
