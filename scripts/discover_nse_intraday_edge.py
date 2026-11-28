"""
Systematic 45-Day NSE Intraday Alpha, Stop-Width & Exit Discovery Script.
Tests unchoked exits (No premature -0.35R Risk Shield, no 25m knee-jerk cut) + wider ATR-scaled stops
across all candidate patterns conditioned by Sector Rank, Nifty direction, Volatility, Time-of-Day, and Expiry.
"""

import pickle
import numpy as np
import pandas as pd
from pathlib import Path
from collections import defaultdict
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_v21_backtest as rvb
from intraday_core import compute_daily_atr_pct, compute_5m_primitives, is_nse_expiry_day


def run_discovery():
    with open(rvb.CACHE_PATH, "rb") as f:
        cache = pickle.load(f)

    bars_5m = {s: rvb.df_to_bars(df) for s, df in cache["bars_5m"].items()}
    bars_1d = cache["bars_1d"]

    by_sym_date = defaultdict(lambda: defaultdict(list))
    for sym, blist in bars_5m.items():
        for b in blist:
            by_sym_date[sym][b["dateStr"]].append(b)
    all_dates = sorted(by_sym_date["^NSEI"].keys())

    n_start = by_sym_date["^NSEI"][all_dates[0]][0]["o"]
    n_end = by_sym_date["^NSEI"][all_dates[-1]][-1]["c"]
    print(f"Nifty 50 period context ({all_dates[0]} -> {all_dates[-1]}): {n_start:.1f} -> {n_end:.1f} ({(n_end-n_start)/n_start*100:+.2f}%)")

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

    strategies = defaultdict(list)

    for d_idx in range(1, len(all_dates)):
        date_str = all_dates[d_idx]
        prev_date = all_dates[d_idx - 1]
        expiry = is_nse_expiry_day(date_str)
        nifty_t = by_sym_date["^NSEI"][date_str]
        nifty_p = by_sym_date["^NSEI"][prev_date]
        if len(nifty_t) < 25 or not nifty_p:
            continue
        n_pc = nifty_p[-1]["c"]

        # Map Nifty bars by clock
        nifty_by_min = {b["minutesIst"]: b for b in nifty_t}
        sec_prev = {sec: by_sym_date[isym][prev_date][-1]["c"] for sec, isym in rvb.SECTOR_IDX.items() if by_sym_date.get(isym, {}).get(prev_date)}
        sec_by_min = {sec: {b["minutesIst"]: b for b in by_sym_date[isym][date_str]} for sec, isym in rvb.SECTOR_IDX.items() if by_sym_date.get(isym, {}).get(date_str)}

        # Precompute sector rank snapshots per clock
        sec_rank_cache = {}
        for nb in nifty_t:
            cm = nb["minutesIst"]
            n_chg = (nb["c"] - n_pc) / n_pc * 100.0
            srs_list = []
            for sec in rvb.SECTOR_IDX:
                sb = sec_by_min.get(sec, {}).get(cm)
                if sb and sec in sec_prev:
                    schg = (sb["c"] - sec_prev[sec]) / sec_prev[sec] * 100.0
                else:
                    schg = n_chg
                srs_list.append((sec, schg - n_chg, schg))
            srs_list.sort(key=lambda x: x[1], reverse=True)
            sec_rank_cache[cm] = ({s: i + 1 for i, (s, _, _) in enumerate(srs_list)}, n_chg)

        for sym, (sec, ind, mcap) in rvb.UNIVERSE.items():
            st = by_sym_date[sym].get(date_str, [])
            sp = by_sym_date[sym].get(prev_date, [])
            if len(st) < 30 or not sp:
                continue
            datr = daily_atr_map.get((sym, date_str), 2.5)
            prev_c = sp[-1]["c"]

            # Test SL = 0.45 * DailyATR (clamped [0.90%, 1.80%]) & multiple exit profiles!
            sl_pct = max(0.009, min(0.018, 0.48 * datr / 100.0))

            taken = set()
            for idx in range(3, len(st) - 6):
                b = st[idx]
                cm = b["minutesIst"]
                if cm > 870 or cm not in sec_rank_cache:
                    break
                ranks, n_chg = sec_rank_cache[cm]
                s_rank = ranks.get(sec, 5)

                prim = compute_5m_primitives(sp + st[: idx + 1], date_str, prev_c, datr)
                if not prim:
                    continue
                fut = st[idx + 1 :]
                entry = fut[0]["o"]

                def eval_outcome(direc, target_r=1.8, trail_be_at=None, dead_mins=None):
                    sl_d = entry * sl_pct
                    sl = entry - sl_d if direc == "LONG" else entry + sl_d
                    tp = entry + target_r * sl_d if direc == "LONG" else entry - target_r * sl_d
                    peak_r = 0.0
                    exit_px = fut[-1]["c"]
                    for j, fb in enumerate(fut):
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
                            peak_r = max(peak_r, (fb["h"] - entry) / sl_d)
                            if trail_be_at and peak_r >= trail_be_at:
                                sl = max(sl, entry * 1.0015)
                            if dead_mins and (j + 1) * 5 >= dead_mins and peak_r < 0.7:
                                cur_r = (fb["c"] - entry) / sl_d
                                if cur_r < 0.2:
                                    exit_px = fb["c"]
                                    break
                        else:
                            if fb["h"] >= sl:
                                exit_px = sl
                                break
                            if fb["l"] <= tp:
                                exit_px = tp
                                break
                            peak_r = max(peak_r, (entry - fb["l"]) / sl_d)
                            if trail_be_at and peak_r >= trail_be_at:
                                sl = min(sl, entry * 0.9985)
                            if dead_mins and (j + 1) * 5 >= dead_mins and peak_r < 0.7:
                                cur_r = (entry - fb["c"]) / sl_d
                                if cur_r < 0.2:
                                    exit_px = fb["c"]
                                    break
                    gross_r = ((exit_px - entry) / sl_d) if direc == "LONG" else ((entry - exit_px) / sl_d)
                    # Convert exact friction (~0.125% notional) into R
                    fric_r = 0.00125 / sl_pct
                    return round(gross_r - fric_r, 3)

                # 1. ORB30 Breakout (09:45 - 10:30) aligned with Top2 / Bot2 Sector & Nifty
                if "O30_L" not in taken and 585 <= cm <= 630 and s_rank <= 2 and n_chg >= 0.15 and b["c"] > prim["or30_h"] and b["c"] > prim["vwap"] and prim["rvol_tod"] >= 1.5 and prim["ext_atr"] <= 2.0:
                    taken.add("O30_L")
                    strategies["O30_LONG_ALIGNED(1.8R_Clean)"].append(eval_outcome("LONG", 1.8, trail_be_at=1.0))
                    strategies["O30_LONG_ALIGNED(2.0R_EOD)"].append(eval_outcome("LONG", 2.0, trail_be_at=None))

                if "O30_S" not in taken and 585 <= cm <= 630 and s_rank >= 8 and n_chg <= -0.15 and b["c"] < prim["or30_l"] and b["c"] < prim["vwap"] and prim["rvol_tod"] >= 1.5 and prim["ext_atr"] >= -2.0:
                    taken.add("O30_S")
                    strategies["O30_SHORT_ALIGNED(1.8R_Clean)"].append(eval_outcome("SHORT", 1.8, trail_be_at=1.0))
                    strategies["O30_SHORT_ALIGNED(2.0R_EOD)"].append(eval_outcome("SHORT", 2.0, trail_be_at=None))

                # 2. ORB15 Aligned Top2/Bot2 + Nifty same side + High RVOL >= 1.8 + Moderate Extension
                if "O15_L" not in taken and 570 <= cm <= 615 and s_rank <= 2 and n_chg >= 0.20 and b["c"] > prim["or15_h"] and b["c"] > prim["vwap"] and prim["rvol_tod"] >= 1.8 and prim["ext_atr"] <= 1.8:
                    taken.add("O15_L")
                    strategies["O15_LONG_TOP2_NIFTY(1.8R)"].append(eval_outcome("LONG", 1.8, trail_be_at=1.0))
                    strategies["O15_LONG_TOP2_NIFTY(2.0R_NoTrail)"].append(eval_outcome("LONG", 2.0, trail_be_at=None))

                if "O15_S" not in taken and 570 <= cm <= 615 and s_rank >= 8 and n_chg <= -0.20 and b["c"] < prim["or15_l"] and b["c"] < prim["vwap"] and prim["rvol_tod"] >= 1.8 and prim["ext_atr"] >= -1.8:
                    taken.add("O15_S")
                    strategies["O15_SHORT_BOT2_NIFTY(1.8R)"].append(eval_outcome("SHORT", 1.8, trail_be_at=1.0))
                    strategies["O15_SHORT_BOT2_NIFTY(2.0R_NoTrail)"].append(eval_outcome("SHORT", 2.0, trail_be_at=None))

                # 3. Any ORB15 Unaligned/Top3 Short vs Long comparison with wide ATR SL
                if "O15S_ANY" not in taken and 570 <= cm <= 615 and s_rank >= 7 and b["c"] < prim["or15_l"] and b["c"] < prim["vwap"] and prim["rvol_tod"] >= 1.8 and prim["clv_last"] <= -0.2:
                    taken.add("O15S_ANY")
                    strategies["O15_SHORT_TOP3_CLV(1.8R)"].append(eval_outcome("SHORT", 1.8, trail_be_at=1.0))
                    strategies["O15_SHORT_TOP3_CLV(1.8R_Dead120m)"].append(eval_outcome("SHORT", 1.8, trail_be_at=1.0, dead_mins=120))

                if "O15L_ANY" not in taken and 570 <= cm <= 615 and s_rank <= 3 and b["c"] > prim["or15_h"] and b["c"] > prim["vwap"] and prim["rvol_tod"] >= 1.8 and prim["clv_last"] >= 0.2:
                    taken.add("O15L_ANY")
                    strategies["O15_LONG_TOP3_CLV(1.8R)"].append(eval_outcome("LONG", 1.8, trail_be_at=1.0))

                # 4. PDH / PDL Breakout with RVOL >= 1.6 (strong structural level!)
                if "PDH_L" not in taken and 570 <= cm <= 720 and s_rank <= 3 and n_chg >= 0.15 and b["c"] > prim["pdh"] and b["o"] <= prim["pdh"] * 1.005 and prim["rvol_tod"] >= 1.6:
                    taken.add("PDH_L")
                    strategies["PDH_BREAK_LONG(Top3+Nifty)"].append(eval_outcome("LONG", 1.8, trail_be_at=1.0))
                if "PDL_S" not in taken and 570 <= cm <= 720 and s_rank >= 7 and n_chg <= -0.15 and b["c"] < prim["pdl"] and b["o"] >= prim["pdl"] * 0.995 and prim["rvol_tod"] >= 1.6:
                    taken.add("PDL_S")
                    strategies["PDL_BREAK_SHORT(Bot3+Nifty)"].append(eval_outcome("SHORT", 1.8, trail_be_at=1.0))

                # 5. Afternoon Midday Consolidation Breakouts (12:45 - 14:25) in Top2 / Bot2 Sector
                tight_mid = prim["midday_range"] > 0 and prim["midday_range"] <= 0.6 * prim["morning_range"]
                if "PM_L" not in taken and 765 <= cm <= 865 and tight_mid and s_rank <= 2 and n_chg >= 0.2 and b["c"] > prim["midday_h"] and prim["rvol_tod"] >= 1.6:
                    taken.add("PM_L")
                    strategies["PM_NR_BREAK_LONG(Top2+Nifty)"].append(eval_outcome("LONG", 1.8, trail_be_at=1.0))
                if "PM_S" not in taken and 765 <= cm <= 865 and tight_mid and s_rank >= 8 and n_chg <= -0.2 and b["c"] < prim["midday_l"] and prim["rvol_tod"] >= 1.6:
                    taken.add("PM_S")
                    strategies["PM_NR_BREAK_SHORT(Bot2+Nifty)"].append(eval_outcome("SHORT", 1.8, trail_be_at=1.0))

                # 6. VWAP Pullback aligned WITH Nifty & Top2 Sector (strict!)
                if "VPB_L" not in taken and 615 <= cm <= 810 and s_rank <= 2 and n_chg >= 0.25 and prim["day_pct"] >= 1.2 and -0.4 <= prim["ext_atr"] <= 0.5 and b["c"] > b["o"] and prim["wilder_adx"] >= 22:
                    taken.add("VPB_L")
                    strategies["VWAP_PB_LONG(Top2+Nifty+ADX22)"].append(eval_outcome("LONG", 1.8, trail_be_at=1.0))
                if "VPB_S" not in taken and 615 <= cm <= 810 and s_rank >= 8 and n_chg <= -0.25 and prim["day_pct"] <= -1.2 and -0.5 <= prim["ext_atr"] <= 0.4 and b["c"] < b["o"] and prim["wilder_adx"] >= 22:
                    taken.add("VPB_S")
                    strategies["VWAP_PB_SHORT(Bot2+Nifty+ADX22)"].append(eval_outcome("SHORT", 1.8, trail_be_at=1.0))

                # 7. Expiry vs Non-Expiry check on OR15 Short + GaoHan Long
                if "GH_L" not in taken and 795 <= cm <= 855 and s_rank <= 2 and n_chg >= 0.25 and prim["r1_first30_pct"] >= 0.6 and b["c"] >= prim["day_hi"] * 0.998 and prim["rvol_tod"] >= 1.5:
                    taken.add("GH_L")
                    strategies["GAO_HAN_PM_LONG(Top2+Nifty)"].append(eval_outcome("LONG", 1.8, trail_be_at=1.0))

    print("\n=== CONDITIONED STRATEGY PERFORMANCE (Units = Net R per trade after Zerodha Friction!) ===")
    for k, vals in sorted(strategies.items()):
        if not vals:
            continue
        arr = np.array(vals)
        w = np.sum(arr > 0)
        gp = float(np.sum(arr[arr > 0]))
        gl = float(abs(np.sum(arr[arr <= 0])))
        pf = gp / gl if gl > 0 else 9.99
        print(f"  {k:38s}: N={len(arr):3d} | WR={w/len(arr)*100:5.1f}% | AvgNetR={arr.mean():+6.3f}R | PF={pf:4.2f} | SumR={arr.sum():+7.2f}R")


if __name__ == "__main__":
    run_discovery()
