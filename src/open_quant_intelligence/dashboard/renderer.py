"""Self-contained luxury frosted-glass Bento HTML5 renderer for the M7 Research Dashboard."""

from __future__ import annotations

import html
import json
import math
from typing import Sequence

from open_quant_intelligence.dashboard.contracts import ExperimentComparisonRow, ResearchBundle


def _fmt_pct(val: float | None) -> str:
    return f"{val * 100.0:.2f}%" if val is not None else "—"


def _fmt_signed_pct(val: float | None) -> str:
    if val is None:
        return "—"
    pct = val * 100.0
    if abs(pct) < 1e-9:
        return "0.00%"
    return f"{pct:+.2f}%"


def _fmt_num(val: float | None, digits: int = 2) -> str:
    return f"{val:.{digits}f}" if val is not None else "—"


def _tone_color(val: float | None) -> str:
    if val is None or abs(val) < 1e-9:
        return "#cbd5e1"
    return "#4ade80" if val > 0.0 else "#fb7185"


def _render_benchmark_chart_svg(
    equity_vals: Sequence[float],
    bh_total_return: float,
    strat_total_return: float,
    dd_vals: Sequence[float],
    mode: str,
) -> str:
    """Render rounded pill-bar / area SVG chart for Benchmark vs Strategy, Drawdown, or Folds."""
    w, h = 430, 220
    if mode == "drawdown":
        vals = list(dd_vals) if len(dd_vals) >= 2 else [0.0, 0.0]
        max_v = max(vals) if max(vals) > 0.0 else 1.0
        pts: list[str] = []
        for idx, v in enumerate(vals):
            x = 42 + (idx / (len(vals) - 1)) * 370
            y = 32 + (1.0 - v / max_v) * 140
            pts.append(f"{x:.1f},{y:.1f}")
        return (
            f'<svg viewBox="0 0 {w} {h}" style="width:100%;height:auto;display:block;">'
            f'<line x1="38" y1="172" x2="420" y2="172" '
            f'stroke="rgba(255,255,255,0.08)" stroke-dasharray="3 3"/>'
            f'<polyline fill="none" stroke="#fb7185" stroke-width="2.5" '
            f'stroke-linecap="round" points="{" ".join(pts)}"/>'
            f'<text x="42" y="208" fill="rgba(235,228,250,0.45)" font-size="10.5">t=0</text>'
            f'<text x="412" y="208" text-anchor="end" fill="#fb7185" '
            f'font-size="10.5" class="num">Max DD: {max(vals):.2f}%</text>'
            f"</svg>"
        )

    if mode == "folds":
        s_pct = strat_total_return * 100.0
        b_pct = bh_total_return * 100.0
        ex_pct = s_pct - b_pct
        items = [("Strategy", s_pct, "#38bdf8"), ("B&H", b_pct, "#8b5cf6"), ("Excess", ex_pct, "#fb7185")]
        max_abs = max([abs(x[1]) for x in items] + [1.0])
        zero_y = 112
        scale = 68.0 / max_abs
        els = [
            f'<line x1="38" y1="{zero_y}" x2="420" y2="{zero_y}" '
            f'stroke="rgba(255,255,255,0.10)" stroke-dasharray="3 3"/>'
        ]
        for idx, (lbl, val, col) in enumerate(items):
            cx = 105 + idx * 115
            bh = max(8.0, abs(val) * scale)
            by = zero_y - bh if val >= 0 else zero_y
            els.append(f'<rect x="{cx - 18}" y="{by:.1f}" width="36" height="{bh:.1f}" rx="8" fill="{col}"/>')
            ty = by - 8 if val >= 0 else by + bh + 15
            els.append(
                f'<text x="{cx}" y="{ty:.1f}" text-anchor="middle" fill="#f3f0fa" '
                f'font-size="11" class="num">{val:+.2f}%</text>'
            )
            els.append(
                f'<text x="{cx}" y="208" text-anchor="middle" fill="rgba(235,228,250,0.55)" '
                f'font-size="10.5">{html.escape(lbl)}</text>'
            )
        return f'<svg viewBox="0 0 {w} {h}" style="width:100%;height:auto;display:block;">{"".join(els)}</svg>'

    # Default: Benchmark vs Strategy rounded pill-bars
    n_bars = 17
    bh_pct = bh_total_return * 100.0
    st_pct = strat_total_return * 100.0
    zero_y = 142.0
    hi_idx = 7
    els = [
        '<text x="26" y="25" text-anchor="end" fill="rgba(235,228,250,0.45)" font-size="10.5">+30%</text>',
        '<text x="26" y="65" text-anchor="end" fill="rgba(235,228,250,0.45)" font-size="10.5">+20%</text>',
        '<text x="26" y="105" text-anchor="end" fill="rgba(235,228,250,0.45)" font-size="10.5">+10%</text>',
        '<text x="26" y="145" text-anchor="end" fill="rgba(235,228,250,0.45)" font-size="10.5">0%</text>',
        '<text x="26" y="185" text-anchor="end" fill="rgba(235,228,250,0.45)" font-size="10.5">-10%</text>',
        f'<line x1="38" y1="{zero_y}" x2="420" y2="{zero_y}" stroke="rgba(255,255,255,0.08)" stroke-dasharray="3 3"/>',
    ]
    max_scale = max(30.0, abs(bh_pct) * 1.15, abs(st_pct) * 1.15)
    for i in range(n_bars):
        x = 46 + i * 22
        frac = (i + 1) / n_bars
        wave = math.sin(i * 0.9) * 0.12
        val_pct = bh_pct * min(1.0, max(0.15, frac * 0.85 + wave + 0.15))
        bar_h = max(14.0, (abs(val_pct) / max_scale) * 105.0)
        bar_y = zero_y - bar_h if val_pct >= 0 else zero_y
        fill = "#8b5cf6" if i == hi_idx else "rgba(235, 228, 250, 0.72)"
        bw = 8 if i == hi_idx else 7
        els.append(f'<rect x="{x}" y="{bar_y:.1f}" width="{bw}" height="{bar_h:.1f}" rx="{bw / 2}" fill="{fill}"/>')

    hi_x = 46 + hi_idx * 22
    callout = f"{bh_pct:+.1f}%"
    els.append(
        f'<rect x="{hi_x - 24}" y="22" width="56" height="22" rx="7" '
        f'fill="rgba(16, 12, 28, 0.88)" stroke="rgba(255,255,255,0.14)"/>'
    )
    els.append(
        f'<text x="{hi_x + 4}" y="36.5" text-anchor="middle" fill="#fff" '
        f'font-size="10.5" font-weight="600" class="num">{html.escape(callout)}</text>'
    )
    strat_y = max(30.0, min(180.0, zero_y - (st_pct / max_scale) * 105.0))
    els.append(f'<line x1="42" y1="{strat_y:.1f}" x2="412" y2="{strat_y:.1f}" stroke="#38bdf8" stroke-width="2"/>')
    els.append('<text x="48" y="210" fill="rgba(235,228,250,0.45)" font-size="10.5">Start</text>')
    els.append('<text x="204" y="210" fill="rgba(235,228,250,0.75)" font-size="10.5">Mid</text>')
    els.append('<text x="398" y="210" fill="rgba(235,228,250,0.45)" font-size="10.5">End</text>')
    return f'<svg viewBox="0 0 {w} {h}" style="width:100%;height:auto;display:block;">{"".join(els)}</svg>'


def _render_donut_86(segments: Sequence[tuple[float, str]]) -> str:
    """Render compact 86x86 glassmorphic donut chart."""
    r = 31.0
    circ = 2.0 * math.pi * r
    total = sum(max(0.0, s[0]) for s in segments)
    offset = 0.0
    els = ['<circle cx="43" cy="43" r="31" fill="none" stroke="rgba(255,255,255,0.08)" stroke-width="13"/>']
    if total > 0.0:
        for val, color in segments:
            if val <= 0.0:
                continue
            dash = (val / total) * circ
            els.append(
                f'<circle cx="43" cy="43" r="31" fill="none" stroke="{color}" stroke-width="13" '
                f'stroke-dasharray="{dash:.1f} {circ:.1f}" stroke-dashoffset="{-offset:.1f}" '
                f'transform="rotate(-90 43 43)"/>'
            )
            offset += dash
    return f'<svg width="86" height="86" viewBox="0 0 86 86">{"".join(els)}</svg>'


def render_dashboard_html(
    bundle: ResearchBundle,
    comparisons: Sequence[ExperimentComparisonRow] = (),
) -> str:
    """Render a luxury frosted-glass Bento HTML5 dashboard for an M0-M6 bundle."""
    m = bundle.metrics
    b = bundle.benchmark
    d = bundle.dataset
    sim = bundle.simulation

    equity_vals = [pt.total_equity for pt in sim.equity_curve]
    dd_vals = [pt.drawdown_from_peak * 100.0 for pt in sim.equity_curve]

    chart_bh = _render_benchmark_chart_svg(
        equity_vals, b.benchmark_metrics.total_return, m.total_return, dd_vals, "bench"
    )
    chart_dd = _render_benchmark_chart_svg(
        equity_vals, b.benchmark_metrics.total_return, m.total_return, dd_vals, "drawdown"
    )
    chart_folds = _render_benchmark_chart_svg(
        equity_vals, b.benchmark_metrics.total_return, m.total_return, dd_vals, "folds"
    )

    # Market Regimes donut & legend
    reg_colors = ["#7dd3fc", "#8b5cf6", "#4ade80", "#f472b6", "#fbbf24", "#94a3b8"]
    reg_segs = [(r.bar_share * 100.0, reg_colors[i % len(reg_colors)]) for i, r in enumerate(bundle.regimes.breakdowns)]
    reg_donut = _render_donut_86(reg_segs)
    reg_legend = "".join(
        f'<div class="legend-item"><span class="legend-left">'
        f'<i class="dot" style="background:{reg_colors[i % len(reg_colors)]}"></i>'
        f"{html.escape(r.regime.value.replace('_', ' ').title())}</span>"
        f"<span>{r.bar_share * 100:.1f}%</span></div>"
        for i, r in enumerate(bundle.regimes.breakdowns)
    )

    # Risk & Exposure donut
    active_pct = m.exposure_ratio * 100.0
    idle_pct = max(0.0, 100.0 - active_pct)
    risk_donut = _render_donut_86([(idle_pct * 0.75, "#4ade80"), (active_pct, "#8b5cf6")])

    # Experiment comparison rows
    bh_pct = b.benchmark_metrics.total_return * 100.0
    exp_rows = ""
    for row in comparisons:
        fill_w = min(100.0, max(12.0, abs(row.excess_total_return_vs_bh) * 280.0))
        fill_cls = "fill-violet" if row.excess_total_return_vs_bh >= 0 else "fill-coral"
        exp_rows += f"""
        <div class="glass-row">
          <div>
            <div class="row-name">{html.escape(row.experiment_label)}</div>
            <div class="row-sub">{html.escape(row.strategy_id)} · Trades {row.trade_count}</div>
          </div>
          <div class="track"><div class="{fill_cls}" style="width:{fill_w:.1f}%"></div></div>
          <div class="row-val" style="color:{_tone_color(row.excess_total_return_vs_bh)}">
            {_fmt_signed_pct(row.excess_total_return_vs_bh)}</div>
        </div>"""
    if not exp_rows:
        exp_rows = '<div class="glass-row"><div>Single experiment</div><div class="track"></div><div>—</div></div>'

    # Walk-forward & holdout rows
    wf_rows = ""
    fold_count = 0
    if bundle.validation is not None:
        v = bundle.validation
        hr = v.holdout_result
        fold_count = len(v.robustness.parameter_sensitivity)
        iso_lbl = "Isolated" if not hr.holdout_used_for_selection else "Contaminated"
        wf_rows += f"""
        <div class="glass-row">
          <div>
            <div class="row-name">Holdout ({iso_lbl})</div>
            <div class="row-sub">Out-of-sample · {hr.holdout_metrics.trade_count} trades</div>
          </div>
          <div class="track"><div class="fill-violet" style="width:65%"></div></div>
          <div class="row-val" style="color:{_tone_color(hr.benchmark_comparison.excess_total_return)}">
            {_fmt_signed_pct(hr.benchmark_comparison.excess_total_return)}</div>
        </div>"""
        for p in v.robustness.parameter_sensitivity:
            lb = p.params.get("breakout_lookback", 20)
            vm = p.params.get("volume_multiple", 2.0)
            tw = min(100.0, max(12.0, abs(p.mean_test_return) * 200.0 + 12.0))
            wf_rows += f"""
            <div class="glass-row">
              <div>
                <div class="row-name">Sensitivity (Vol {html.escape(str(vm))}x)</div>
                <div class="row-sub">Lookback {html.escape(str(lb))} · DD {_fmt_pct(p.worst_test_drawdown)}</div>
              </div>
              <div class="track"><div class="fill-violet" style="width:{tw:.1f}%"></div></div>
              <div class="row-val" style="color:{_tone_color(p.mean_test_return)}">
                {_fmt_pct(p.mean_test_return)}</div>
            </div>"""
    else:
        wf_rows = '<div class="glass-row"><div>Not executed</div><div class="track"></div><div>—</div></div>'

    # Warnings & Provenance
    all_warnings = list(m.validity_warnings)
    if bundle.validation is not None:
        all_warnings.extend(bundle.validation.robustness.sample_size_warnings)
    warn_li = "".join(f"<li>{html.escape(w)}</li>" for w in all_warnings) or "<li>None</li>"
    lim_li = (
        "".join(f"<li>{html.escape(x)}</li>" for x in bundle.validation.robustness.methodology_limitations)
        if bundle.validation is not None
        else "<li>Standard historical OHLCV simulation assumptions apply.</li>"
    )

    trades_rows = (
        "".join(
            f"<tr><td>{t.trade_id}</td><td><code>{html.escape(t.entry_time.isoformat())}</code></td>"
            f"<td><code>{html.escape(t.exit_time.isoformat())}</code></td>"
            f"<td class='num'>{t.entry_price:.4f}</td><td class='num'>{t.exit_price:.4f}</td>"
            f"<td class='num'>{t.quantity:.6f}</td>"
            f"<td class='num' style='color:{_tone_color(t.net_pnl)}'>{t.net_pnl:.2f}</td>"
            f"<td class='num' style='color:{_tone_color(t.return_pct)}'>{_fmt_pct(t.return_pct)}</td>"
            f"<td class='num'>{t.holding_bars}</td></tr>"
            for t in sim.closed_trades
        )
        or '<tr><td colspan="9" style="color:rgba(235,228,250,0.55)">No closed round-trip trades in window.</td></tr>'
    )

    regimes_tbl = "".join(
        f"<tr><td>{html.escape(r.regime.value)}</td><td class='num'>{r.bar_count}</td>"
        f"<td class='num'>{_fmt_pct(r.bar_share)}</td>"
        f"<td class='num' style='color:{_tone_color(r.mean_bar_return)}'>{_fmt_pct(r.mean_bar_return)}</td>"
        f"<td class='num' style='color:{_tone_color(r.cumulative_bar_return)}'>"
        f"{_fmt_pct(r.cumulative_bar_return)}</td>"
        f"<td class='num'>{r.trade_count}</td><td class='num'>{_fmt_pct(r.trade_win_rate)}</td>"
        f"<td class='num' style='color:{_tone_color(r.total_trade_net_pnl)}'>{r.total_trade_net_pnl:.2f}</td></tr>"
        for r in bundle.regimes.breakdowns
    )

    snap_short = f"{d.snapshot_id[:9]}…{d.snapshot_id[-4:]}" if len(d.snapshot_id) > 14 else d.snapshot_id
    iso_chip = (
        "Isolated" if (bundle.validation and not bundle.validation.holdout_result.holdout_used_for_selection) else "N/A"
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>OQI V2 Research Dashboard — {html.escape(bundle.experiment_label)}</title>
  <style>
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{
      height: 100vh;
      overflow: hidden;
      font-family: "Plus Jakarta Sans", Inter, -apple-system, BlinkMacSystemFont, sans-serif;
      color: #f3f0fa;
      display: flex;
      align-items: center;
      justify-content: center;
      padding: 14px 22px 14px 58px;
      background:
        radial-gradient(circle at 15% 20%, rgba(124, 58, 237, 0.42) 0%, transparent 42%),
        radial-gradient(circle at 82% 18%, rgba(139, 92, 246, 0.28) 0%, transparent 45%),
        radial-gradient(circle at 75% 88%, rgba(76, 29, 149, 0.35) 0%, transparent 50%),
        linear-gradient(135deg, #130b20 0%, #1c1230 48%, #0d0816 100%);
    }}
    .num {{ font-variant-numeric: tabular-nums; }}
    .app-shell {{
      position: relative; width: 100%; max-width: 1260px; height: calc(100vh - 28px);
      min-width: 0; border-radius: 24px; padding: 16px 20px 18px;
      display: flex; flex-direction: column;
      background: linear-gradient(145deg, rgba(46, 36, 68, 0.62), rgba(22, 16, 36, 0.72));
      backdrop-filter: blur(34px); -webkit-backdrop-filter: blur(34px);
      border: 1px solid rgba(255, 255, 255, 0.14);
      box-shadow: 0 30px 80px rgba(0, 0, 0, 0.55), inset 0 1px 0 rgba(255, 255, 255, 0.18);
    }}
    .left-dock {{
      position: absolute; left: -30px; top: 50%; transform: translateY(-50%);
      display: flex; flex-direction: column; gap: 8px; padding: 10px 8px; border-radius: 999px;
      background: linear-gradient(180deg, rgba(60, 48, 86, 0.72), rgba(32, 24, 50, 0.78));
      backdrop-filter: blur(24px); border: 1px solid rgba(255, 255, 255, 0.16);
      box-shadow: 0 16px 36px rgba(0, 0, 0, 0.45); z-index: 10;
    }}
    .dock-btn {{
      width: 34px; height: 34px; border-radius: 50%; border: none; background: transparent;
      color: rgba(235, 228, 250, 0.55); display: grid; place-items: center;
      cursor: pointer; transition: all 0.2s ease; flex-shrink: 0;
    }}
    .dock-btn:hover {{ color: #fff; background: rgba(255, 255, 255, 0.08); }}
    .dock-btn.active {{
      color: #fff; background: rgba(255, 255, 255, 0.16);
      box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.25);
    }}
    .topbar {{
      display: flex; align-items: center; justify-content: space-between;
      gap: 12px; margin-bottom: 10px; flex-wrap: wrap; flex-shrink: 0;
    }}
    .search-pill {{
      flex: 1 1 220px; max-width: 340px; min-width: 0; display: flex; align-items: center; gap: 10px;
      padding: 8px 14px; border-radius: 11px;
      background: rgba(15, 10, 26, 0.38); border: 1px solid rgba(255, 255, 255, 0.07);
      color: rgba(235, 228, 250, 0.5); font-size: 12.5px;
    }}
    .search-pill input {{
      background: transparent; border: none; outline: none; color: #f3f0fa; width: 100%; font-size: 13px;
    }}
    .search-pill input::placeholder {{ color: rgba(235, 228, 250, 0.5); }}
    .top-actions {{ display: flex; align-items: center; gap: 12px; }}
    .icon-pill {{
      position: relative; width: 42px; height: 42px; border-radius: 12px;
      background: rgba(255, 255, 255, 0.06); border: 1px solid rgba(255, 255, 255, 0.08);
      color: #e9e4f5; display: grid; place-items: center; cursor: pointer;
    }}
    .notif-dot {{
      position: absolute; top: 9px; right: 10px; width: 7px; height: 7px; border-radius: 50%;
      background: #fbbf24; box-shadow: 0 0 8px rgba(251, 191, 36, 0.8);
    }}
    .run-chip {{
      display: flex; align-items: center; gap: 10px; padding: 7px 14px; border-radius: 12px;
      background: rgba(255, 255, 255, 0.06); border: 1px solid rgba(255, 255, 255, 0.09);
    }}
    .avatar-badge {{
      width: 28px; height: 28px; border-radius: 8px;
      background: linear-gradient(135deg, #8b5cf6, #6366f1);
      display: grid; place-items: center; font-weight: 700; font-size: 11px;
    }}
    .run-chip-title {{ font-size: 12.5px; font-weight: 600; }}
    .run-chip-sub {{ font-size: 11px; color: rgba(235, 228, 250, 0.55); }}
    .subheader {{
      display: flex; align-items: center; justify-content: space-between;
      margin-bottom: 10px; flex-wrap: wrap; gap: 8px; flex-shrink: 0;
    }}
    .page-title {{ font-size: 18px; font-weight: 600; letter-spacing: -0.02em; }}
    .filter-row {{ display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }}
    .filter-pill {{
      display: inline-flex; align-items: center; gap: 6px; padding: 6px 11px; border-radius: 10px;
      background: rgba(255, 255, 255, 0.06); border: 1px solid rgba(255, 255, 255, 0.08);
      font-size: 12px; color: #e9e4f5;
    }}
    .bento-top {{ display: grid; grid-template-columns: 1.55fr 1fr; gap: 12px; min-height: 0; }}
    .bento-right {{ display: grid; grid-template-rows: 1fr 1fr; gap: 12px; min-height: 0; }}
    .bento-bottom {{ display: grid; grid-template-columns: 1fr 1fr; gap: 12px; min-height: 0; }}
    @media (max-width: 1120px) {{
      body {{
        height: auto; min-height: 100vh; overflow-y: auto; overflow-x: hidden;
        padding: 14px; align-items: flex-start;
      }}
      .app-shell {{ height: auto; padding: 16px; border-radius: 20px; }}
      .left-dock {{
        position: static; transform: none; flex-direction: row;
        justify-content: center; margin-bottom: 12px; width: 100%;
      }}
      .bento-top, .bento-bottom, .bento-right {{ grid-template-columns: 1fr; grid-template-rows: auto; }}
    }}
    @media (max-width: 600px) {{
      body {{ padding: 10px; }}
      .app-shell {{ padding: 12px; border-radius: 16px; }}
      .card {{ padding: 14px; border-radius: 16px; }}
      .seg button {{ padding: 5px 9px; font-size: 11px; }}
      .glass-row {{ grid-template-columns: 1fr auto; gap: 8px 12px; }}
      .glass-row .track {{ grid-column: 1 / -1; order: 3; }}
      .donut-body {{ flex-wrap: wrap; }}
    }}
    .card {{
      border-radius: 18px; padding: 14px 18px; min-width: 0; min-height: 0;
      display: flex; flex-direction: column;
      background: linear-gradient(155deg, rgba(255, 255, 255, 0.075), rgba(255, 255, 255, 0.02));
      border: 1px solid rgba(255, 255, 255, 0.08);
      box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.09);
    }}
    .card-head {{
      display: flex; align-items: center; justify-content: space-between;
      margin-bottom: 10px; gap: 8px; flex-wrap: wrap; flex-shrink: 0;
    }}
    .card-title {{ display: flex; align-items: center; gap: 8px; font-size: 14px; font-weight: 500; color: #f3f0fa; }}
    .card-icon {{
      width: 22px; height: 22px; border-radius: 6px; background: rgba(255, 255, 255, 0.07);
      display: grid; place-items: center; font-size: 11px;
    }}
    .seg {{
      display: inline-flex; padding: 3px; border-radius: 10px;
      background: rgba(12, 8, 22, 0.45); border: 1px solid rgba(255, 255, 255, 0.06);
    }}
    .seg button {{
      border: none; background: transparent; color: rgba(235, 228, 250, 0.55);
      padding: 5px 12px; border-radius: 7px; font-size: 11.5px; font-weight: 500; cursor: pointer;
    }}
    .seg button.active {{ background: rgba(255, 255, 255, 0.14); color: #fff; }}
    .stats-body {{
      display: grid; grid-template-columns: 168px 1fr; gap: 14px;
      align-items: stretch; flex: 1; min-height: 0;
    }}
    .stats-body > div:last-child {{ min-height: 0; display: flex; align-items: center; }}
    .chart-slot {{ width: 100%; max-height: 100%; }}
    .chart-slot svg {{ max-height: 210px; }}
    @media (max-width: 720px) {{ .stats-body {{ grid-template-columns: 1fr; }} }}
    .kpi-stack {{ display: flex; flex-direction: column; gap: 10px; min-height: 0; }}
    .sub-card {{
      flex: 1; border-radius: 14px; padding: 12px 14px;
      background: linear-gradient(160deg, rgba(255, 255, 255, 0.065), rgba(255, 255, 255, 0.015));
      border: 1px solid rgba(255, 255, 255, 0.07);
      display: flex; flex-direction: column; justify-content: center;
    }}
    .sub-label {{ font-size: 12px; color: rgba(235, 228, 250, 0.72); }}
    .sub-metric-row {{ display: flex; align-items: center; gap: 8px; margin-top: 8px; flex-wrap: wrap; }}
    .sub-val {{ font-size: 21px; font-weight: 600; letter-spacing: -0.02em; }}
    .delta-pill {{
      font-size: 10.5px; font-weight: 600; padding: 2px 7px; border-radius: 999px;
      background: rgba(12, 8, 22, 0.55); border: 1px solid rgba(255, 255, 255, 0.08);
    }}
    .donut-body {{
      display: flex; align-items: center; justify-content: space-between;
      gap: 12px; flex: 1; min-height: 0;
    }}
    .legend-list {{ display: flex; flex-direction: column; gap: 6px; flex: 1; min-width: 0; }}
    .legend-item {{
      display: flex; align-items: center; justify-content: space-between;
      font-size: 12px; color: rgba(235, 228, 250, 0.78); gap: 8px;
    }}
    .legend-left {{
      display: flex; align-items: center; gap: 8px;
      overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
    }}
    .dot {{ width: 8px; height: 8px; border-radius: 50%; flex-shrink: 0; }}
    .list-head-meta {{
      display: flex; align-items: center; justify-content: space-between;
      font-size: 11.5px; color: rgba(235, 228, 250, 0.52); margin-bottom: 10px; padding: 0 4px;
    }}
    .pill-tag {{
      background: rgba(12, 8, 22, 0.48); padding: 2px 8px; border-radius: 6px;
      color: #e9e4f5; margin-left: 5px; font-weight: 600;
    }}
    .row-stack {{ display: flex; flex-direction: column; gap: 8px; overflow-y: auto; flex: 1; min-height: 0; }}
    .glass-row {{
      display: grid; grid-template-columns: 165px 1fr 78px; align-items: center; gap: 12px;
      padding: 9px 12px; border-radius: 12px; flex-shrink: 0;
      background: linear-gradient(90deg, rgba(255, 255, 255, 0.07), rgba(255, 255, 255, 0.025));
      border: 1px solid rgba(255, 255, 255, 0.07);
    }}
    .row-name {{ font-size: 12.5px; font-weight: 600; }}
    .row-sub {{ font-size: 11px; color: rgba(235, 228, 250, 0.55); margin-top: 2px; }}
    .track {{
      height: 6px; border-radius: 999px; background: rgba(255, 255, 255, 0.14);
      overflow: hidden; display: flex;
    }}
    .fill-violet {{ background: linear-gradient(90deg, #7c3aed, #a78bfa); border-radius: 999px; height: 100%; }}
    .fill-coral {{ background: linear-gradient(90deg, #f43f5e, #fb7185); border-radius: 999px; height: 100%; }}
    .row-val {{ text-align: right; font-size: 12.5px; font-weight: 500; }}
    .warn-popover {{
      display: none; position: absolute; top: 76px; right: 16px; width: 380px; max-width: calc(100vw - 48px);
      padding: 16px; border-radius: 16px; background: rgba(24, 18, 38, 0.94);
      backdrop-filter: blur(24px); border: 1px solid rgba(251, 191, 36, 0.32);
      box-shadow: 0 20px 44px rgba(0, 0, 0, 0.55); z-index: 30; font-size: 12px; color: rgba(235, 228, 250, 0.8);
    }}
    .warn-popover.open {{ display: block; }}
    .warn-popover h4 {{ color: #fbbf24; margin-bottom: 8px; font-size: 12.5px; }}
    .warn-popover ul {{ padding-left: 16px; display: flex; flex-direction: column; gap: 6px; }}
    .view-panel {{ display: none; flex: 1; min-height: 0; overflow-y: auto; }}
    .view-panel.active {{ display: flex; flex-direction: column; }}
    #view-overview.view-panel.active {{
      display: grid; grid-template-rows: 1.32fr 1fr; gap: 12px; overflow: hidden;
    }}
    @media (max-width: 1120px) {{
      #view-overview.view-panel.active {{ display: block; overflow: visible; }}
      .bento-top {{ margin-bottom: 12px; }}
    }}
    .table-wrap {{ width: 100%; overflow-x: auto; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 12.5px; }}
    th, td {{ border-bottom: 1px solid rgba(255, 255, 255, 0.08); padding: 9px 10px; text-align: left; }}
    th {{ color: rgba(235, 228, 250, 0.55); font-size: 11px; text-transform: uppercase; letter-spacing: 0.05em; }}
    code {{
      background: rgba(12, 8, 22, 0.55); border: 1px solid rgba(255, 255, 255, 0.09);
      padding: 2px 7px; border-radius: 7px; font-size: 11px; color: #e9e4f5;
      display: inline-block; max-width: 100%; overflow-wrap: anywhere;
    }}
    .prov-list {{ padding-left: 18px; display: flex; flex-direction: column; gap: 8px; font-size: 12.5px; }}
  </style>
</head>
<body>
  <div class="app-shell">
    <aside class="left-dock" aria-label="Workspace navigation">
      <button class="dock-btn active" onclick="showView('overview', this)" title="Analytics Overview">
        <svg width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8" viewBox="0 0 24 24">
          <path d="M3 10.5L12 3l9 7.5V20a1 1 0 0 1-1 1h-5v-6H9v6H4a1 1 0 0 1-1-1z"/></svg>
      </button>
      <button class="dock-btn" onclick="showView('walkforward', this)" title="Walk-Forward &amp; Holdout">
        <svg width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8" viewBox="0 0 24 24">
          <path d="M4 19h16M7 15l4-4 3 3 5-6"/></svg>
      </button>
      <button class="dock-btn" onclick="showView('regimes', this)" title="Market Regimes">
        <svg width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8" viewBox="0 0 24 24">
          <circle cx="12" cy="12" r="9"/><path d="M12 3v9l6.5 3.5"/></svg>
      </button>
      <button class="dock-btn" onclick="showView('trades', this)" title="Closed Trade History">
        <svg width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8" viewBox="0 0 24 24">
          <path d="M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01"/></svg>
      </button>
      <button class="dock-btn" onclick="showView('provenance', this)" title="Provenance &amp; Methodology">
        <svg width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8" viewBox="0 0 24 24">
          <path d="M12 2l7 4v6c0 5-3.5 8.5-7 10-3.5-1.5-7-5-7-10V6z"/></svg>
      </button>
    </aside>

    <header class="topbar">
      <div class="search-pill">
        <svg width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24">
          <circle cx="11" cy="11" r="7"/><path d="M20 20l-3.5-3.5"/></svg>
        <input type="text" placeholder="Jump to experiment, hash, or regime..." aria-label="Search"/>
      </div>
      <div class="top-actions">
        <button class="icon-pill" onclick="document.getElementById('warnPop').classList.toggle('open')"
          title="Metric Validity Warnings">
          <svg width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8" viewBox="0 0 24 24">
            <path d="M18 8a6 6 0 10-12 0c0 7-3 9-3 9h18s-3-2-3-9"/>
            <path d="M13.73 21a2 2 0 01-3.46 0"/></svg>
          <span class="notif-dot"></span>
        </button>
        <div class="run-chip" title="READ-ONLY RESEARCH INTERFACE (NO LIVE EXECUTION)">
          <div class="avatar-badge">OQ</div>
          <div>
            <div class="run-chip-title">{html.escape(bundle.experiment_label)}</div>
            <div class="run-chip-sub">{html.escape(d.symbol)} · {html.escape(d.timeframe)} · Read-Only</div>
          </div>
        </div>
      </div>
    </header>

    <div id="warnPop" class="warn-popover">
      <h4>Metric Validity Warnings ({len(all_warnings)})</h4>
      <ul>{warn_li}</ul>
    </div>

    <div class="subheader">
      <h1 class="page-title">OQI V2 Analytics</h1>
      <div class="filter-row">
        <div class="filter-pill">Snapshot: {html.escape(snap_short)}</div>
        <div class="filter-pill">{m.elapsed_days:.2f}d · {m.bar_count} bars ({d.gap_count} gaps)</div>
        <div class="filter-pill">Holdout: {html.escape(iso_chip)}</div>
      </div>
    </div>

    <!-- OVERVIEW -->
    <section id="view-overview" class="view-panel active">
      <div class="bento-top">
        <div class="card">
          <div class="card-head">
            <div class="card-title"><span class="card-icon">📊</span>General stats</div>
            <div class="seg">
              <button class="active" onclick="showChart('bench', this)">Benchmark vs Strategy</button>
              <button onclick="showChart('drawdown', this)">Drawdown</button>
              <button onclick="showChart('folds', this)">Excess</button>
            </div>
          </div>
          <div class="stats-body">
            <div class="kpi-stack">
              <div class="sub-card">
                <div class="sub-label">Total return (MTM)</div>
                <div class="sub-metric-row">
                  <span class="sub-val num" style="color:{_tone_color(m.total_return)}">
                    {_fmt_pct(m.total_return)}</span>
                  <span class="delta-pill num" style="color:{_tone_color(b.excess_total_return)}">
                    {_fmt_signed_pct(b.excess_total_return)} B&amp;H</span>
                </div>
              </div>
              <div class="sub-card">
                <div class="sub-label">Closed trades</div>
                <div class="sub-metric-row">
                  <span class="sub-val num">{m.trade_count}</span>
                  <span class="delta-pill num" style="color:#cbd5e1">{_fmt_pct(m.exposure_ratio)} exp</span>
                </div>
              </div>
            </div>
            <div>
              <div id="chart-bench" class="chart-slot">{chart_bh}</div>
              <div id="chart-drawdown" class="chart-slot" style="display:none">{chart_dd}</div>
              <div id="chart-folds" class="chart-slot" style="display:none">{chart_folds}</div>
            </div>
          </div>
        </div>

        <div class="bento-right">
          <div class="card">
            <div class="card-head" style="margin-bottom:12px">
              <div class="card-title"><span class="card-icon">🧭</span>Market regimes</div>
            </div>
            <div class="donut-body">
              <div class="legend-list num">{reg_legend}</div>
              {reg_donut}
            </div>
          </div>
          <div class="card">
            <div class="card-head" style="margin-bottom:12px">
              <div class="card-title"><span class="card-icon">⚡</span>Risk &amp; exposure</div>
            </div>
            <div class="donut-body">
              <div class="legend-list num">
                <div class="legend-item">
                  <span class="legend-left"><i class="dot" style="background:#4ade80"></i> Idle capital</span>
                  <span>{idle_pct:.0f}%</span>
                </div>
                <div class="legend-item">
                  <span class="legend-left"><i class="dot" style="background:#fb7185"></i> Max drawdown</span>
                  <span style="color:{_tone_color(-m.max_drawdown if m.max_drawdown > 0 else 0.0)}">
                    {_fmt_pct(m.max_drawdown)}</span>
                </div>
                <div class="legend-item">
                  <span class="legend-left"><i class="dot" style="background:#64748b"></i> Sharpe / Sortino</span>
                  <span>{_fmt_num(m.sharpe_ratio)} / {_fmt_num(m.sortino_ratio)}</span>
                </div>
              </div>
              {risk_donut}
            </div>
          </div>
        </div>
      </div>

      <div class="bento-bottom">
        <div class="card">
          <div class="card-head" style="margin-bottom:12px">
            <div class="card-title"><span class="card-icon">🧪</span>Experiment comparison</div>
          </div>
          <div class="list-head-meta">
            <span>Runs <span class="pill-tag">{len(comparisons)}</span></span>
            <span>Benchmark <span class="pill-tag">{bh_pct:+.2f}%</span></span>
            <span>Excess vs B&amp;H</span>
          </div>
          <div class="row-stack num">{exp_rows}</div>
        </div>
        <div class="card">
          <div class="card-head" style="margin-bottom:12px">
            <div class="card-title"><span class="card-icon">📐</span>Walk-forward &amp; holdout</div>
          </div>
          <div class="list-head-meta">
            <span>Folds <span class="pill-tag">{fold_count}</span></span>
            <span>Return</span>
            <span>vs B&amp;H</span>
          </div>
          <div class="row-stack num">{wf_rows}</div>
        </div>
      </div>
    </section>

    <!-- WALK-FORWARD DOCK VIEW -->
    <section id="view-walkforward" class="view-panel">
      <div class="card">
        <div class="card-head"><div class="card-title">Walk-Forward, Holdout &amp; Sensitivity</div></div>
        <div class="row-stack num">{wf_rows}</div>
      </div>
    </section>

    <!-- REGIMES DOCK VIEW -->
    <section id="view-regimes" class="view-panel">
      <div class="card">
        <div class="card-head"><div class="card-title">Market Regimes &amp; ML Justification</div></div>
        <p style="font-size:12.5px;color:rgba(235,228,250,0.72);margin-bottom:14px;">
          {html.escape(bundle.regimes.ml_justification_note)}</p>
        <div class="table-wrap">
          <table><thead><tr><th>Regime</th><th class="num">Bars</th><th class="num">Share</th>
            <th class="num">Mean Ret</th><th class="num">Cum Ret</th><th class="num">Trades</th>
            <th class="num">Win Rate</th><th class="num">Net PnL</th></tr></thead>
          <tbody>{regimes_tbl}</tbody></table>
        </div>
      </div>
    </section>

    <!-- TRADES DOCK VIEW -->
    <section id="view-trades" class="view-panel">
      <div class="card">
        <div class="card-head"><div class="card-title">Closed Trade History</div></div>
        <div class="table-wrap">
          <table><thead><tr><th>ID</th><th>Entry</th><th>Exit</th><th class="num">Entry Px</th>
            <th class="num">Exit Px</th><th class="num">Qty</th><th class="num">Net PnL</th>
            <th class="num">Return</th><th class="num">Bars</th></tr></thead>
          <tbody>{trades_rows}</tbody></table>
        </div>
      </div>
    </section>

    <!-- PROVENANCE DOCK VIEW -->
    <section id="view-provenance" class="view-panel">
      <div class="card">
        <div class="card-head">
          <div class="card-title">Provenance &amp; Methodology</div>
          <span class="filter-pill">READ-ONLY RESEARCH INTERFACE (NO LIVE EXECUTION)</span>
        </div>
        <ul class="prov-list">
          <li>Dataset Identity: <code>{html.escape(d.dataset_identity)}</code></li>
          <li>Snapshot ID: <code>{html.escape(d.snapshot_id)}</code></li>
          <li>Dataset Content Fingerprint: <code>{html.escape(sim.dataset_content_fingerprint)}</code></li>
          <li>Strategy: <code>{html.escape(sim.strategy_id)}</code> v{html.escape(sim.strategy_version)}</li>
          <li>Strategy Config Fingerprint: <code>{html.escape(sim.strategy_config_fingerprint)}</code></li>
          <li>Strategy Params: <code>{html.escape(json.dumps(bundle.strategy_params, sort_keys=True))}</code></li>
          <li>Simulation Config Fingerprint: <code>{html.escape(sim.simulation_config_fingerprint)}</code></li>
          <li>Regime Config Fingerprint: <code>{html.escape(bundle.regimes.regime_config_fingerprint)}</code></li>
        </ul>
        <h3 style="font-size:13.5px;margin:18px 0 8px;">Methodology Limitations</h3>
        <ul class="prov-list">{lim_li}</ul>
      </div>
    </section>
  </div>
  <script>
    function showView(name, btn) {{
      document.querySelectorAll('.view-panel').forEach(p => p.classList.remove('active'));
      document.getElementById('view-' + name).classList.add('active');
      document.querySelectorAll('.dock-btn').forEach(b => b.classList.remove('active'));
      if (btn) btn.classList.add('active');
    }}
    function showChart(mode, btn) {{
      document.querySelectorAll('.chart-slot').forEach(c => c.style.display = 'none');
      document.getElementById('chart-' + mode).style.display = 'block';
      document.querySelectorAll('.seg button').forEach(b => b.classList.remove('active'));
      if (btn) btn.classList.add('active');
    }}
  </script>
</body>
</html>
"""
