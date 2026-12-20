"""
Phase 2: Interactive HTML/Plotly Trade-Replay & Failure-Autopsy Workbench.

Generates a single self-contained HTML report (< 500 KB, Plotly via CDN):
    reports/trade_autopsy_workbench.html

Panels:
  1. Trade-by-Trade 5m Candlestick Replay (dropdown): live v24.1 trades
     (2026-12-16 ICICIBANK SHORT, 2026-12-17 PRESTIGE SHORT) + top 10 winners
     & top 10 losers from the alpha tournament, showing VWAP, OR15H/L, entry,
     SL, exit marker, and post-exit price action (+2h).
  2. Friction-to-Alpha Waterfall (Gross -> Brokerage -> STT -> Other Tax ->
     Slippage -> +35s GAS Latency -> Net).
  3. Overlaid Equity Curves across tournament families.
  4. Year-by-Year Regime Heatmap (2023-2026) & Parameter Sensitivity Chart.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, List

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR / "scripts"))
sys.path.insert(0, str(ROOT_DIR / "scripts" / "research"))

from alpha_tournament import load_combined_5m, _calc_vwap_series

REPORT_JSON = ROOT_DIR / "reports" / "alpha_tournament_report.json"
OUT_HTML = ROOT_DIR / "reports" / "trade_autopsy_workbench.html"

LIVE_V24_TRADES = [
    {
        "label": "LIVE v24.1 | 2026-12-16 ICICIBANK SHORT (-Rs157, 20m cut)",
        "date": "2026-12-16", "symbol": "ICICIBANK", "direction": "SHORT",
        "entry_min": 630, "exit_min": 650, "entry_px": 1646.5, "exit_px": 1648.4,
        "init_sl": 1665.7, "t1_px": 1620.58, "exit_reason": "FAST_FAILURE_CUT_20M",
        "net": -156.92, "mfe_r": 0.06, "mae_r": 0.17,
    },
    {
        "label": "LIVE v24.1 | 2026-12-17 PRESTIGE SHORT (-Rs170, 20m cut)",
        "date": "2026-12-17", "symbol": "PRESTIGE", "direction": "SHORT",
        "entry_min": 625, "exit_min": 647, "entry_px": 1693.4, "exit_px": 1704.5,
        "init_sl": 1721.8, "t1_px": 1640.86, "exit_reason": "FAST_FAILURE_CUT_20M",
        "net": -170.17, "mfe_r": 0.04, "mae_r": 0.39,
    },
]


def _fmt_hhmm(m: int) -> str:
    return f"{m // 60:02d}:{m % 60:02d}"


def _build_replay_item(t: Dict[str, Any], bars_map: Dict[str, Dict[str, List[Dict[str, Any]]]]) -> Dict[str, Any] | None:
    sym = str(t["symbol"])
    d_str = str(t["date"])
    day_bars = bars_map.get(sym, {}).get(d_str, [])
    if not day_bars:
        return None
    vwaps = _calc_vwap_series(day_bars)
    or_bars = [b for b in day_bars if b["minutesIst"] <= 565]
    or_h = round(max(b["h"] for b in or_bars), 2) if or_bars else None
    or_l = round(min(b["l"] for b in or_bars), 2) if or_bars else None

    end_m = int(t.get("exit_min", 660)) + 120  # +2h post-exit price action
    sliced = [(b, v) for b, v in zip(day_bars, vwaps) if b["minutesIst"] <= max(end_m, 750)]
    if not sliced:
        sliced = list(zip(day_bars, vwaps))
    return {
        "label": t.get("label") or f"{d_str} {sym} {t['direction']} {t['playbook']} (Rs{t['net']:+.0f}, {t['exit_reason']})",
        "meta": {
            "date": d_str, "symbol": sym, "direction": t["direction"],
            "entry_t": _fmt_hhmm(int(t["entry_min"])), "entry_px": float(t["entry_px"]),
            "exit_t": _fmt_hhmm(int(t["exit_min"])), "exit_px": float(t["exit_px"]),
            "init_sl": float(t.get("init_sl", 0)), "t1_px": float(t.get("t1_px", 0)),
            "exit_reason": str(t["exit_reason"]), "net": float(t["net"]),
            "mfe_r": float(t.get("mfe_r", 0)), "mae_r": float(t.get("mae_r", 0)),
            "or_h": or_h, "or_l": or_l,
        },
        "t": [_fmt_hhmm(b["minutesIst"]) for b, _ in sliced],
        "o": [round(float(b["o"]), 2) for b, _ in sliced],
        "h": [round(float(b["h"]), 2) for b, _ in sliced],
        "l": [round(float(b["l"]), 2) for b, _ in sliced],
        "c": [round(float(b["c"]), 2) for b, _ in sliced],
        "vwap": [round(float(v), 2) for _, v in sliced],
    }


def _waterfall_breakdown(trades: List[Dict[str, Any]], gas35s_net: float) -> Dict[str, float]:
    gross = sum(float(t.get("gross", 0)) for t in trades)
    brok = sum(float(t.get("brokerage", 0)) for t in trades)
    stt = sum(float(t.get("stt", 0)) for t in trades)
    other = sum(float(t.get("other_tax", 0)) for t in trades)
    slip = sum(float(t.get("slippage", 0)) for t in trades)
    net_py = sum(float(t.get("net", 0)) for t in trades)
    lat_drag = gas35s_net - net_py
    return {
        "gross": round(gross, 2),
        "brokerage": round(-brok, 2),
        "stt": round(-stt, 2),
        "other_tax": round(-other, 2),
        "slippage": round(-slip, 2),
        "latency_35s": round(lat_drag, 2),
        "net_35s": round(gas35s_net, 2),
    }


def build_html() -> Path:
    report = json.loads(REPORT_JSON.read_text(encoding="utf-8"))
    bars_map, _, _ = load_combined_5m()

    pool = list(report.get("baseline_trades", [])) + list(report.get("e2_20m_trades", []))
    top_w = sorted(pool, key=lambda x: x["net"], reverse=True)[:10]
    top_l = sorted(pool, key=lambda x: x["net"])[:10]

    replays = []
    for t in LIVE_V24_TRADES + top_w + top_l:
        item = _build_replay_item(t, bars_map)
        if item:
            replays.append(item)

    sc_map = report["scorecards"]
    wf_e1 = _waterfall_breakdown(report.get("baseline_trades", []), float(sc_map["V24_1_E1_BASELINE"]["Gas35s_Net"] or 0))
    wf_e2 = _waterfall_breakdown(report.get("e2_20m_trades", []), float(sc_map["ADDON_E2_VWAP_WITH_20M"]["Gas35s_Net"] or 0))

    eq_series = []
    for key in [
        "V24_1_E1_BASELINE",
        "FAMILY_C_PASSIVE_RETEST_2BAR",
        "FAMILY_B_GAP_FADE_5M",
        "ADDON_E2_VWAP_WITH_20M",
        "FAMILY_E_CLOSING_FLOW_MOM",
        "ADDON_ORTHO_2FACTOR_RANKER",
    ]:
        sc = sc_map.get(key)
        if sc and sc.get("equity_curve"):
            eq_series.append({"name": key, "x": list(range(len(sc["equity_curve"]["equity"]))), "y": sc["equity_curve"]["equity"]})

    yr_names = ["FAMILY_A_MARKET_NEUTRAL_PAIRS_3YR", "FAMILY_B_GAP_EXHAUSTION_FADE_3YR"]
    years = ["2023", "2024", "2025", "2026"]
    hm_z = [[sc_map[nm]["By_Year"].get(y, {}).get("Net", 0.0) for y in years] for nm in yr_names]

    sens_labels, sens_vals = [], []
    base_ps = sc_map["V24_1_E1_BASELINE"].get("Param_Sens", {})
    for k, v in base_ps.items():
        sens_labels.append(f"E1_{k}")
        sens_vals.append(v["Net"])
    gap_ps = sc_map["FAMILY_B_GAP_EXHAUSTION_FADE_3YR"].get("Param_Sens", {})
    for k, v in gap_ps.items():
        sens_labels.append(f"GAP3Y_{k}")
        sens_vals.append(v["Net"])

    payload = {
        "generated_ist": report["generated_ist"],
        "replays": replays,
        "wf_e1": wf_e1,
        "wf_e2": wf_e2,
        "eq_series": eq_series,
        "hm_y": ["PAIRS_3YR", "GAP_FADE_3YR"],
        "hm_x": years,
        "hm_z": hm_z,
        "sens_labels": sens_labels,
        "sens_vals": sens_vals,
    }
    data_json = json.dumps(payload, separators=(",", ":"))

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>NSE Intraday v24.2 — Trade-Replay & Failure-Autopsy Workbench</title>
<script src="https://cdn.plot.ly/plotly-2.35.2.min.js"></script>
<style>
  body {{ font-family: system-ui, -apple-system, sans-serif; background: #0f172a; color: #e2e8f0; margin: 0; padding: 20px; }}
  h1 {{ margin: 0 0 6px 0; font-size: 20px; color: #38bdf8; }}
  .sub {{ color: #94a3b8; font-size: 13px; margin-bottom: 18px; }}
  .card {{ background: #1e293b; border: 1px solid #334155; border-radius: 10px; padding: 14px; margin-bottom: 18px; }}
  .grid2 {{ display: grid; grid-template-columns: 1fr 1fr; gap: 16px; }}
  select {{ background: #0f172a; color: #f8fafc; border: 1px solid #475569; padding: 8px 10px; border-radius: 6px; width: 100%; max-width: 680px; font-size: 13px; margin-bottom: 10px; }}
  .meta {{ font-size: 12px; color: #cbd5e1; margin-bottom: 8px; }}
  @media (max-width: 960px) {{ .grid2 {{ grid-template-columns: 1fr; }} }}
</style>
</head>
<body>
<h1>NSE Intraday v24.2 — Trade-Replay & Failure-Autopsy Workbench</h1>
<div class="sub">Generated {payload['generated_ist']} IST | Exact Zerodha 2026 MIS (0.00307% NSE txn) + ADV_TIERED_BPS + 35s GAS Lag</div>

<div class="card">
  <select id="tradeSel"></select>
  <div id="tradeMeta" class="meta"></div>
  <div id="replayChart" style="height:430px;"></div>
</div>

<div class="grid2">
  <div class="card"><div id="wfE1" style="height:340px;"></div></div>
  <div class="card"><div id="wfE2" style="height:340px;"></div></div>
</div>

<div class="card"><div id="eqChart" style="height:370px;"></div></div>

<div class="grid2">
  <div class="card"><div id="hmChart" style="height:290px;"></div></div>
  <div class="card"><div id="sensChart" style="height:290px;"></div></div>
</div>

<script>
const DATA = {data_json};
const DARK = {{ paper_bgcolor: '#1e293b', plot_bgcolor: '#0f172a', font: {{ color: '#e2e8f0', size: 11 }}, margin: {{ t: 38, r: 20, b: 42, l: 60 }} }};

const sel = document.getElementById('tradeSel');
DATA.replays.forEach((r, idx) => {{
  const opt = document.createElement('option');
  opt.value = idx; opt.textContent = r.label;
  sel.appendChild(opt);
}});

function drawReplay(idx) {{
  const r = DATA.replays[idx]; if (!r) return;
  const m = r.meta;
  document.getElementById('tradeMeta').textContent =
    `${{m.date}} | ${{m.symbol}} ${{m.direction}} | Entry ${{m.entry_t}} @ Rs${{m.entry_px}} | Exit ${{m.exit_t}} @ Rs${{m.exit_px}} (${{m.exit_reason}}) | SL Rs${{m.init_sl}} | T1 Rs${{m.t1_px}} | MFE ${{m.mfe_r}}R / MAE ${{m.mae_r}}R | Net Rs${{m.net.toFixed(2)}}`;
  const traces = [
    {{ type: 'candlestick', x: r.t, open: r.o, high: r.h, low: r.l, close: r.c, name: m.symbol, increasing: {{ line: {{ color: '#22c55e' }} }}, decreasing: {{ line: {{ color: '#ef4444' }} }} }},
    {{ type: 'scatter', mode: 'lines', x: r.t, y: r.vwap, name: 'VWAP', line: {{ color: '#38bdf8', width: 1.5 }} }},
    {{ type: 'scatter', mode: 'markers+text', x: [m.entry_t], y: [m.entry_px], name: 'Entry', text: ['ENTRY'], textposition: 'top center', marker: {{ color: '#facc15', size: 11, symbol: 'triangle-up' }} }},
    {{ type: 'scatter', mode: 'markers+text', x: [m.exit_t], y: [m.exit_px], name: 'Exit', text: [m.exit_reason], textposition: 'bottom center', marker: {{ color: m.net >= 0 ? '#22c55e' : '#f43f5e', size: 11, symbol: 'x' }} }}
  ];
  const shapes = [];
  if (m.init_sl > 0) shapes.push({{ type: 'line', x0: r.t[0], x1: r.t[r.t.length-1], y0: m.init_sl, y1: m.init_sl, line: {{ color: '#ef4444', width: 1, dash: 'dash' }} }});
  if (m.or_h) shapes.push({{ type: 'line', x0: r.t[0], x1: r.t[r.t.length-1], y0: m.or_h, y1: m.or_h, line: {{ color: '#94a3b8', width: 1, dash: 'dot' }} }});
  if (m.or_l) shapes.push({{ type: 'line', x0: r.t[0], x1: r.t[r.t.length-1], y0: m.or_l, y1: m.or_l, line: {{ color: '#94a3b8', width: 1, dash: 'dot' }} }});
  Plotly.newPlot('replayChart', traces, Object.assign({{}}, DARK, {{ title: `${{m.symbol}} (${{m.date}}) — 5m Replay + 2h Post-Exit`, xaxis: {{ rangeslider: {{ visible: false }} }}, shapes }}), {{ responsive: true }});
}}
sel.addEventListener('change', e => drawReplay(Number(e.target.value)));
drawReplay(0);

function drawWf(el, title, w) {{
  Plotly.newPlot(el, [{{
    type: 'waterfall', orientation: 'v',
    measure: ['relative','relative','relative','relative','relative','relative','total'],
    x: ['Gross','Brokerage','STT','NSE/SEBI/GST','Slippage','+35s Lag','Net (35s)'],
    y: [w.gross, w.brokerage, w.stt, w.other_tax, w.slippage, w.latency_35s, w.net_35s],
    increasing: {{ marker: {{ color: '#22c55e' }} }}, decreasing: {{ marker: {{ color: '#ef4444' }} }}, totals: {{ marker: {{ color: '#38bdf8' }} }}
  }}], Object.assign({{}}, DARK, {{ title }}), {{ responsive: true }});
}}
drawWf('wfE1', 'V24_1_E1_BASELINE — Friction & Latency Waterfall (INR)', DATA.wf_e1);
drawWf('wfE2', 'ADDON_E2_VWAP_WITH_20M — Friction & Latency Waterfall (INR)', DATA.wf_e2);

Plotly.newPlot('eqChart', DATA.eq_series.map(s => ({{ type: 'scatter', mode: 'lines', name: s.name, x: s.x, y: s.y }})),
  Object.assign({{}}, DARK, {{ title: '5m Tournament Equity Curves (Rs 1,00,000 Start, Trade Index)', yaxis: {{ title: 'Equity (INR)' }} }}), {{ responsive: true }});

Plotly.newPlot('hmChart', [{{ type: 'heatmap', x: DATA.hm_x, y: DATA.hm_y, z: DATA.hm_z, colorscale: 'RdYlGn', zmid: 0, text: DATA.hm_z.map(r => r.map(v => 'Rs' + Math.round(v))), texttemplate: '%{{text}}' }}],
  Object.assign({{}}, DARK, {{ title: '3-Year Daily Net P&L Heatmap (2023-2026)' }}), {{ responsive: true }});

Plotly.newPlot('sensChart', [{{ type: 'bar', x: DATA.sens_labels, y: DATA.sens_vals, marker: {{ color: DATA.sens_vals.map(v => v >= 0 ? '#22c55e' : '#ef4444') }} }}],
  Object.assign({{}}, DARK, {{ title: 'Parameter Sensitivity (+/-15% Perturbations, Net INR)' }}), {{ responsive: true }});
</script>
</body>
</html>
"""
    OUT_HTML.parent.mkdir(parents=True, exist_ok=True)
    OUT_HTML.write_text(html, encoding="utf-8")
    size_kb = OUT_HTML.stat().st_size / 1024.0
    print(f"Generated {OUT_HTML} ({size_kb:.1f} KB, {len(replays)} replays)")
    assert size_kb < 500.0, f"HTML exceeded 500 KB cap: {size_kb:.1f} KB"
    return OUT_HTML


if __name__ == "__main__":
    build_html()
