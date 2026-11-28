"""
Forensic Trade Printout & Empirical Intraday Alpha Factor Study across 45d Real NSE 5m Data.
1. Inspects every trade in our baseline v21.1 run (exit_reason, MFE_R, MAE_R, sl_pct, time-of-day).
2. Scans ALL closed 5m bars across all 59 NSE stocks over 45 days to discover which features
   (Engine, Time window, RVOL_ToD, Gap_Z, Sector SRS, ADX, ORB breakout vs Pullback vs Mean-Rev,
   Day_Pct, Gao-Han r1) ACTUALLY produce positive Net Expectancy after 2026 Zerodha MIS friction!
"""

import pickle
import numpy as np
import pandas as pd
from pathlib import Path
from collections import defaultdict
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_v21_backtest as rvb
from intraday_core import compute_daily_atr_pct, compute_5m_primitives, ZerodhaMisFriction, is_nse_expiry_day

CACHE_PATH = rvb.CACHE_PATH


def print_trade_forensics(cache):
    res = rvb.run_simulation(cache, q_cutoff=70.0, expiry_rvol_min=2.2, max_trades_day=3, v20_mode=False)
    print("\n=== ALL TRADES TRACE (v21.1 initial) ===")
    for t in res.get("trade_list", []):
        hr = t["clock_min"] // 60
        mn = t["clock_min"] % 60
        sl_pct = round(t["sl_dist"] / t["fill_px"] * 100, 2)
        print(
            f"{t['date']} {hr:02d}:{mn:02d} {t['symbol']:11s} {t['direction']:5s} {t['engine']:21s} "
            f"Q={t['q_score']:4.1f} SL%={sl_pct:.2f}% Bars={t['bars_held']:2d} "
            f"MFE={t['mfe_r']:4.2f}R MAE={t['mae_r']:4.2f}R "
            f"Gross={t['gross_pnl']:+7.1f} Fric={t['friction']:5.1f} Net={t['net_pnl']:+7.1f} | {t['exit_reason']}"
        )


def empirical_factor_scan(cache):
    """Unbiased check: Across all 45 days & stocks, sample non-overlapping signals and measure forward max/close R."""
    bars_5m = {s: rvb.df_to_bars(df) for s, df in cache["bars_5m"].items()}
    bars_1d = cache["bars_1d"]

    by_sym_date = defaultdict(lambda: defaultdict(list))
    for sym, blist in bars_5m.items():
        for b in blist:
            by_sym_date[sym][b["dateStr"]].append(b)
    all_dates = sorted(by_sym_date["^NSEI"].keys())

    daily_atr_map = {}
    for sym in rvb.UNIVERSE:
        if sym not in bars_1d:
            continue
        df1 = bars_1d[sym]
        d_bars = [{"h": float(r["High"]), "l": float(r["Low"]), "c": float(r["Close"])} for _, r in df1.iterrows()]
        dates_1d = [idx.strftime("%Y-%m-%d") for idx in df1.index]
        for i, d_str in enumerate(dates_1d):
            if i >= 14:
                daily_atr_map[(sym, d_str)] = compute_daily_atr_pct(d_bars[:i], 14)

    buckets = defaultdict(list)

    for d_idx in range(1, len(all_dates)):
        date_str = all_dates[d_idx]
        prev_date = all_dates[d_idx - 1]
        expiry = is_nse_expiry_day(date_str)
        nifty_t = by_sym_date["^NSEI"][date_str]
        nifty_p = by_sym_date["^NSEI"][prev_date]
        if len(nifty_t) < 20 or not nifty_p:
            continue
        nifty_prev_c = nifty_p[-1]["c"]

        # Precompute sector returns at sample clocks
        sec_p = {}
        for sec, isym in rvb.SECTOR_IDX.items():
            sp = by_sym_date.get(isym, {}).get(prev_date, [])
            if sp:
                sec_p[sec] = sp[-1]["c"]

        for sym, (sec, ind, mcap) in rvb.UNIVERSE.items():
            st = by_sym_date[sym].get(date_str, [])
            sp = by_sym_date[sym].get(prev_date, [])
            if len(st) < 30 or not sp:
                continue
            datr = daily_atr_map.get((sym, date_str), 2.5)
            prev_c = sp[-1]["c"]
            day_open = st[0]["o"]
            gap_pct = (day_open - prev_c) / prev_c * 100.0
            gap_z = gap_pct / datr

            # Sample 1 tradeable bar per hypothesis window per stock-day so counts aren't correlated
            # Hypothesis A: 09:30-10:00 OR15 Breakout (First close > OR15_H with RVOL>=1.5)
            # Hypothesis B: 10:30-13:30 Pullback to VWAP in strong day trend
            # Hypothesis C: Overgap Exhaustion Short (Gap_Z >= 1.2)
            # Hypothesis D: Overgap Bounce Long (Gap_Z <= -1.2)
            # Hypothesis E: 13:15-14:00 Gao-Han Momentum (Day up/down > 1% + R1 aligned + break fresh high/low)
            taken = set()
            for idx in range(3, len(st) - 6):
                b = st[idx]
                m = b["minutesIst"]
                if m > 875:
                    break
                # Approximate closed prim
                closed = sp + st[: idx + 1]
                prim = compute_5m_primitives(closed, date_str, prev_c, datr)
                if not prim:
                    continue
                fut = st[idx + 1 :]
                entry = fut[0]["o"]
                # Forward outcomes with Fixed 1.0% SL vs +1.5% TP (or EOD 15:07) -> true 1:1.5 R test!
                def sim_fixed(direc, sl_p=0.010, tp_p=0.015):
                    sl = entry * (1.0 - sl_p) if direc == "LONG" else entry * (1.0 + sl_p)
                    tp = entry * (1.0 + tp_p) if direc == "LONG" else entry * (1.0 - tp_p)
                    exit_px = fut[-1]["c"]
                    for fb in fut:
                        if fb["minutesIst"] >= 907:
                            exit_px = fb["c"]
                            break
                        if direc == "LONG":
                            if fb["l"] <= sl:
                                exit_px = sl
                                break
                            if fb["h"] >= tp:
                                exit_px = tp
                                break
                        else:
                            if fb["h"] >= sl:
                                exit_px = sl
                                break
                            if fb["l"] <= tp:
                                exit_px = tp
                                break
                    gross_pct = ((exit_px - entry) / entry * 100.0) if direc == "LONG" else ((entry - exit_px) / entry * 100.0)
                    # Zerodha RT cost ~0.125% notional
                    return gross_pct - 0.125

                if "GAP_SH" not in taken and 560 <= m <= 600 and gap_z >= 1.25 and b["c"] < b["o"]:
                    taken.add("GAP_SH")
                    buckets["GAP_EXHAUST_SHORT(GapZ>=1.25)"].append(sim_fixed("SHORT", 0.012, 0.018))
                if "GAP_LN" not in taken and 560 <= m <= 600 and gap_z <= -1.25 and b["c"] > b["o"]:
                    taken.add("GAP_LN")
                    buckets["GAP_BOUNCE_LONG(GapZ<=-1.25)"].append(sim_fixed("LONG", 0.012, 0.018))
                if "ORB_LN" not in taken and 570 <= m <= 615 and b["c"] > prim["or15_h"] and prim["rvol_tod"] >= 1.8:
                    taken.add("ORB_LN")
                    buckets["ORB15_LONG(RVOL>=1.8)"].append(sim_fixed("LONG", 0.010, 0.015))
                if "ORB_SH" not in taken and 570 <= m <= 615 and b["c"] < prim["or15_l"] and prim["rvol_tod"] >= 1.8:
                    taken.add("ORB_SH")
                    buckets["ORB15_SHORT(RVOL>=1.8)"].append(sim_fixed("SHORT", 0.010, 0.015))
                if "ORB_FADE_SH" not in taken and 575 <= m <= 615 and b["h"] > prim["or15_h"] and b["c"] < prim["or15_h"] and prim["rvol_tod"] >= 1.5:
                    taken.add("ORB_FADE_SH")
                    buckets["ORB15_FALSE_BRK_SHORT"].append(sim_fixed("SHORT", 0.010, 0.015))
                if "ORB_FADE_LN" not in taken and 575 <= m <= 615 and b["l"] < prim["or15_l"] and b["c"] > prim["or15_l"] and prim["rvol_tod"] >= 1.5:
                    taken.add("ORB_FADE_LN")
                    buckets["ORB15_FALSE_BRK_LONG"].append(sim_fixed("LONG", 0.010, 0.015))
                if "VWAP_PB_LN" not in taken and 630 <= m <= 810 and prim["day_pct"] >= 1.2 and -0.5 <= prim["ext_atr"] <= 0.6 and b["c"] > b["o"]:
                    taken.add("VWAP_PB_LN")
                    buckets["VWAP_PULLBACK_LONG(Day>=1.2%)"].append(sim_fixed("LONG", 0.010, 0.015))
                if "VWAP_PB_SH" not in taken and 630 <= m <= 810 and prim["day_pct"] <= -1.2 and -0.6 <= prim["ext_atr"] <= 0.5 and b["c"] < b["o"]:
                    taken.add("VWAP_PB_SH")
                    buckets["VWAP_PULLBACK_SHORT(Day<=-1.2%)"].append(sim_fixed("SHORT", 0.010, 0.015))
                if "PM_LN" not in taken and 780 <= m <= 855 and prim["r1_first30_pct"] >= 0.4 and b["c"] > prim["midday_h"] and b["c"] >= prim["day_hi"] * 0.998:
                    taken.add("PM_LN")
                    buckets["PM_GAO_HAN_BREAKOUT_LONG"].append(sim_fixed("LONG", 0.010, 0.015))
                if "PM_SH" not in taken and 780 <= m <= 855 and prim["r1_first30_pct"] <= -0.4 and b["c"] < prim["midday_l"] and b["c"] <= prim["day_lo"] * 1.002:
                    taken.add("PM_SH")
                    buckets["PM_GAO_HAN_BREAKOUT_SHORT"].append(sim_fixed("SHORT", 0.010, 0.015))
                if "MEANREV_FADE_SH" not in taken and 630 <= m <= 840 and prim["z_vwap"] >= 2.3 and b["c"] < b["o"]:
                    taken.add("MEANREV_FADE_SH")
                    buckets["VWAP_Z_GE_2.3_FADE_SHORT"].append(sim_fixed("SHORT", 0.010, 0.015))
                if "MEANREV_FADE_LN" not in taken and 630 <= m <= 840 and prim["z_vwap"] <= -2.3 and b["c"] > b["o"]:
                    taken.add("MEANREV_FADE_LN")
                    buckets["VWAP_Z_LE_-2.3_FADE_LONG"].append(sim_fixed("LONG", 0.010, 0.015))

    print("\n=== EMPIRICAL FACTOR SCAN ACROSS ALL 45 NSE DAYS (Net % Notional after 0.125% RT Zerodha Friction) ===")
    for k, vals in sorted(buckets.items()):
        arr = np.array(vals)
        wins = np.sum(arr > 0)
        gp = float(np.sum(arr[arr > 0]))
        gl = float(abs(np.sum(arr[arr <= 0])))
        pf = gp / gl if gl > 0 else 9.99
        print(f"  {k:34s}: N={len(arr):4d} | WR={wins/len(arr)*100:5.1f}% | AvgNet={arr.mean():+6.3f}% | PF={pf:4.2f} | SumNet={arr.sum():+7.2f}%")


if __name__ == "__main__":
    with open(CACHE_PATH, "rb") as f:
        cache = pickle.load(f)
    print_trade_forensics(cache)
    empirical_factor_scan(cache)
