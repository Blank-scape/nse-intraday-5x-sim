"""
Step 1 - Run & Lock the 4 Dumb Rule-Based Baselines on Cached NSE 5m History.
Produces a reproducible IS/OOS benchmark table before evaluating any ML/LLM layer.
"""

from __future__ import annotations

import json
import pickle
import sys
from collections import defaultdict
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT_DIR / "scripts"))

from intraday_core.baselines import evaluate_baseline_day, summarize_baseline_trades

CACHE_PATH = ROOT_DIR / "scripts" / "yf_v21_nse5m_cache.pkl"
REPORT_PATH = ROOT_DIR / "cache" / "step1_baselines_report.json"
BASELINES = [
    "B1_OR15_BREAKOUT",
    "B2_VWAP_PULLBACK",
    "B3_GAP_FADE",
    "B4_OPENING_GAP_FILL",
]


def _df_to_bars(df):
    out = []
    for ts, row in df.iterrows():
        m = ts.hour * 60 + ts.minute
        if m < 555 or m > 930:
            continue
        out.append({
            "dateStr": ts.strftime("%Y-%m-%d"),
            "minutes_ist": m,
            "o": float(row["Open"]),
            "h": float(row["High"]),
            "l": float(row["Low"]),
            "c": float(row["Close"]),
            "v": float(row.get("Volume", 0.0) or 0.0),
        })
    return out


def run_step1_baselines(max_trades_per_day: int = 3):
    raw = pickle.loads(CACHE_PATH.read_bytes())
    bars_5m = {}
    daily_map = {}
    adv_map = {}

    for sym_ns, df5 in raw["bars_5m"].items():
        if not sym_ns.endswith(".NS"):
            continue
        sym = sym_ns[:-3]
        bars_5m[sym] = _df_to_bars(df5)
    for sym_ns, df1 in raw["bars_1d"].items():
        if not sym_ns.endswith(".NS"):
            continue
        sym = sym_ns[:-3]
        rows = []
        dates = []
        vols = []
        for idx, r in df1.iterrows():
            rows.append({"o": float(r["Open"]), "h": float(r["High"]), "l": float(r["Low"]), "c": float(r["Close"])})
            dates.append(idx.strftime("%Y-%m-%d"))
            vols.append(float(r.get("Volume", 0.0) or 0.0))
        daily_map[sym] = (dates, rows)
        adv_map[sym] = sum(vols[-20:]) / max(1, len(vols[-20:])) if vols else 250000.0

    by_sym_date = defaultdict(lambda: defaultdict(list))
    all_dates_set = set()
    for sym, blist in bars_5m.items():
        for b in blist:
            by_sym_date[sym][b["dateStr"]].append(b)
            all_dates_set.add(b["dateStr"])

    all_dates = sorted(all_dates_set)
    split_idx = max(1, len(all_dates) // 2)
    report = {"dates_count": len(all_dates), "is_end": all_dates[split_idx - 1], "oos_start": all_dates[split_idx], "baselines": {}}

    for base_id in BASELINES:
        trades = []
        for d_idx in range(1, len(all_dates)):
            d_str = all_dates[d_idx]
            prev_d = all_dates[d_idx - 1]
            day_cands = []
            for sym in sorted(bars_5m.keys()):
                day_bars = by_sym_date[sym].get(d_str, [])
                prev_bars = by_sym_date[sym].get(prev_d, [])
                if not day_bars or not prev_bars or sym not in daily_map:
                    continue
                d_dates, d_rows = daily_map[sym]
                prior_daily = [r for dt, r in zip(d_dates, d_rows) if dt < d_str]
                res = evaluate_baseline_day(
                    base_id,
                    sym,
                    d_str,
                    day_bars,
                    prev_close=float(prev_bars[-1]["c"]),
                    prior_daily_bars=prior_daily,
                    trailing_5m_for_edge=prev_bars[-30:],
                    adv_shares=adv_map.get(sym, 250000.0),
                )
                if res:
                    day_cands.append(res)
            # Deterministic daily cap (first signals by exit/score order, max 3/day)
            day_cands.sort(key=lambda t: abs(float(t["entry_open"])))
            trades.extend(day_cands[:max_trades_per_day])

        summary = summarize_baseline_trades(trades, all_dates, split_idx)
        report["baselines"][base_id] = summary
        tot = summary["total"]
        is_s = summary["is"]
        oos_s = summary["oos"]
        print(
            f"{base_id:<22} | ALL: n={tot['trades']:3d} Net={tot['net_pnl']:8.2f} PF={tot['pf']:4.2f} Sh={tot['sharpe']:5.2f} DD={tot['max_dd_pct']:4.2f}% "
            f"| IS Sh={is_s['sharpe']:5.2f} | OOS: n={oos_s['trades']:3d} Net={oos_s['net_pnl']:8.2f} PF={oos_s['pf']:4.2f} Sh={oos_s['sharpe']:5.2f}"
        )

    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


if __name__ == "__main__":
    run_step1_baselines()
