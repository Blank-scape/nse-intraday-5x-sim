"""
Fast Precomputed A/B Isolation (runs all ablations in ~15 seconds!).
Pinpoints what turned discover's PF=2.16 (Long) / 1.62 (Short) into sim's PF=0.76 (Long) / 1.41 (Short).
"""

import pickle
from pathlib import Path
from collections import defaultdict
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_v21_backtest as rvb
from intraday_core import (
    compute_daily_atr_pct,
    compute_5m_primitives,
    is_nse_expiry_day,
    compute_sector_rankings,
    evaluate_predictability_shield_v21,
    ZerodhaMisFriction,
)


def build_fast_context(cache):
    bars_5m = {s: rvb.df_to_bars(df) for s, df in cache["bars_5m"].items()}
    bars_1d = cache["bars_1d"]

    by_sym_date = defaultdict(lambda: defaultdict(list))
    for sym, blist in bars_5m.items():
        for b in blist:
            by_sym_date[sym][b["dateStr"]].append(b)
    all_dates = sorted(by_sym_date["^NSEI"].keys())

    daily_atr_map = {}
    for sym in rvb.UNIVERSE:
        if sym in bars_1d:
            df1 = bars_1d[sym]
            d_bars = [{"h": float(r["High"]), "l": float(r["Low"]), "c": float(r["Close"])} for _, r in df1.iterrows()]
            dates_1d = [idx.strftime("%Y-%m-%d") for idx in df1.index]
            for i, d_str in enumerate(dates_1d):
                if i >= 14:
                    daily_atr_map[(sym, d_str)] = compute_daily_atr_pct(d_bars[:i], 14)

    days = []
    for d_idx in range(1, len(all_dates)):
        date_str = all_dates[d_idx]
        prev_date = all_dates[d_idx - 1]
        expiry = is_nse_expiry_day(date_str)
        nifty_t = by_sym_date["^NSEI"][date_str]
        nifty_p = by_sym_date["^NSEI"][prev_date]
        mid_t = by_sym_date.get("^NSEMDCP50", {}).get(date_str, [])
        mid_p = by_sym_date.get("^NSEMDCP50", {}).get(prev_date, [])
        vix_t = by_sym_date.get("^INDIAVIX", {}).get(date_str, [])
        vix_p = by_sym_date.get("^INDIAVIX", {}).get(prev_date, [])
        if len(nifty_t) < 20 or not nifty_p:
            continue

        sec_prev = {sec: by_sym_date[isym][prev_date][-1]["c"] for sec, isym in rvb.SECTOR_IDX.items() if by_sym_date.get(isym, {}).get(prev_date)}
        prev_gate = {}
        snapshots = []

        # Map clock -> sym -> (prim, fut, datr) only for valid trade clocks 570..865
        sym_day_idx = {}
        for sym in rvb.UNIVERSE:
            st = by_sym_date[sym].get(date_str, [])
            sp = by_sym_date[sym].get(prev_date, [])
            if len(st) >= 20 and sp:
                sym_day_idx[sym] = (st, sp, {b["minutesIst"]: k for k, b in enumerate(st)}, daily_atr_map.get((sym, date_str), 2.5))

        for nb in nifty_t:
            clock = nb["minutesIst"]
            if clock < 570 or clock > 865:
                continue
            n_up = nifty_p + [b for b in nifty_t if b["minutesIst"] <= clock]
            m_up = mid_p + [b for b in mid_t if b["minutesIst"] <= clock]
            n_chg = (nb["c"] - nifty_p[-1]["c"]) / nifty_p[-1]["c"] * 100.0

            sec_chg = {}
            for sec, isym in rvb.SECTOR_IDX.items():
                sb = [b for b in by_sym_date.get(isym, {}).get(date_str, []) if b["minutesIst"] <= clock]
                sec_chg[sec] = ((sb[-1]["c"] - sec_prev[sec]) / sec_prev[sec] * 100.0) if (sb and sec in sec_prev) else n_chg
            sec_an = compute_sector_rankings(sec_chg, n_chg)

            v_now = [b for b in vix_t if b["minutesIst"] <= clock]
            vc = v_now[-1]["c"] if v_now else (vix_p[-1]["c"] if vix_p else 15.0)
            vp = vix_p[-1]["c"] if vix_p else vc
            gate = evaluate_predictability_shield_v21(
                clock, date_str, n_up, m_up, {"price": vc, "chgPct": (vc - vp) / vp * 100},
                sec_an, {"daily_pnl_inr": 0, "consec_losses": 0}, prev_gate
            )
            prev_gate = gate

            prims = {}
            for sym, (st, sp, m2idx, datr) in sym_day_idx.items():
                if clock not in m2idx:
                    continue
                k = m2idx[clock]
                if k < 3 or k >= len(st) - 5:
                    continue
                prim = compute_5m_primitives(sp + st[: k + 1], date_str, sp[-1]["c"], datr)
                if prim:
                    prims[sym] = (prim, st[k + 1 :], datr)
            snapshots.append((clock, n_chg, sec_an, gate, prims))

        days.append((date_str, expiry, snapshots))
    return days


def run_ablation(days, sl_mode="atr_fixed", rank_mode="low_ext", exit_mode="clean_2r", n_chg_req=0.20, bypass_shield=False, o15_start=570, o15_end=615, allow_short=True, allow_long=True):
    equity = 100000.0
    peak_eq = 100000.0
    max_dd = 0.0
    trades = []

    for date_str, expiry, snapshots in days:
        day_trades = []
        active_pos = []
        used_ind = set()
        used_sym = set()

        for clock, n_chg, sec_an, gate, prims in snapshots:
            active_pos = [p for p in active_pos if p > clock]
            if len(day_trades) >= 3 or len(active_pos) >= 2:
                continue
            if not bypass_shield and gate["regime"] == "CASH_SHIELD":
                continue

            cands = []
            for sym, (prim, fut, datr) in prims.items():
                sec, ind, mcap = rvb.UNIVERSE[sym]
                if sym in used_sym or ind in used_ind:
                    continue
                px = prim["last"]["c"]
                if px < 150 or px > 15000:
                    continue

                sr = sec_an["ranks"].get(sec, 5)
                direc, eng = None, None
                if o15_start <= clock <= o15_end and prim["rvol_tod"] >= 1.75:
                    if allow_long and sr <= 2 and n_chg >= n_chg_req and px > prim["or15_h"] and px > prim["vwap"] and prim["ext_atr"] <= 1.8:
                        direc, eng = "LONG", "O15"
                    elif allow_short and sr >= 8 and n_chg <= -n_chg_req and px < prim["or15_l"] and px < prim["vwap"] and prim["ext_atr"] >= -1.8:
                        direc, eng = "SHORT", "O15"
                elif 615 <= clock <= 810 and expiry not in ("MONTHLY_EXPIRY", "NIFTY_WEEKLY") and prim["wilder_adx"] >= 22 and prim["rvol_tod"] >= 1.35:
                    if allow_short and sr >= 8 and n_chg <= -0.25 and prim["day_pct"] <= -1.2 and -0.5 <= prim["ext_atr"] <= 0.4 and prim["last"]["c"] < prim["last"]["o"]:
                        direc, eng = "SHORT", "VPB"

                if not direc:
                    continue

                sl_pct = max(0.009, min(0.018, 0.48 * datr / 100.0))
                if sl_mode == "candle_low":
                    raw_d = abs(px - (prim["last"]["l"] if direc == "LONG" else prim["last"]["h"])) + 0.8 * prim["atr5m"]
                    sl_pct = max(sl_pct, min(0.0185, raw_d / px))

                if rank_mode == "low_ext":
                    rk = (10 - (sr if direc == "LONG" else 10 - sr)) * 5 - abs(prim["ext_atr"]) * 8 + min(prim["rvol_tod"], 3.0) * 3
                elif rank_mode == "rvol_cap":
                    rv_s = prim["rvol_tod"] if prim["rvol_tod"] <= 2.6 else max(0.5, 4.5 - prim["rvol_tod"])
                    rk = rv_s * 10 + (10 - (sr if direc == "LONG" else 10 - sr)) * 5 - abs(prim["ext_atr"]) * 5
                elif rank_mode == "adx":
                    rk = prim["wilder_adx"] + (10 - (sr if direc == "LONG" else 10 - sr)) * 3 - abs(prim["ext_atr"]) * 4
                else:
                    rk = prim["rvol_tod"]

                cands.append((rk, sym, sec, ind, direc, eng, px, sl_pct, fut))

            if not cands:
                continue
            cands.sort(key=lambda x: x[0], reverse=True)
            _, sym, sec, ind, direc, eng, px_ref, sl_pct, fut = cands[0]

            fill = round(fut[0]["o"] * (1.0002 if direc == "LONG" else 0.9998), 2)
            gap_slip = ((fill - px_ref) if direc == "LONG" else (px_ref - fill)) / (px_ref * sl_pct)
            if gap_slip > 0.40:
                continue

            sl_d = fill * sl_pct
            qty = int((950.0 / sl_d) // 2) * 2
            max_q = int(((equity * 5.0 * 0.45) / fill) // 2) * 2
            qty = min(qty, max_q)
            if qty < 4:
                continue

            sl = fill - sl_d if direc == "LONG" else fill + sl_d
            t1 = fill + (1.9 * sl_d if exit_mode == "clean_2r" else 1.8 * sl_d) if direc == "LONG" else fill - (1.9 * sl_d if exit_mode == "clean_2r" else 1.8 * sl_d)
            peak_r = 0.0
            exit_px = fut[-1]["c"]
            exit_b = len(fut)
            for j, fb in enumerate(fut):
                if fb["minutesIst"] >= 907:
                    exit_px, exit_b = fb["c"], j + 1
                    break
                if direc == "LONG":
                    if fb["l"] <= sl:
                        exit_px, exit_b = sl, j + 1
                        break
                    if fb["h"] >= t1:
                        exit_px, exit_b = t1, j + 1
                        break
                    peak_r = max(peak_r, (fb["h"] - fill) / sl_d)
                    if exit_mode == "be_1.2" and peak_r >= 1.2:
                        sl = max(sl, fill * 1.0015)
                else:
                    if fb["h"] >= sl:
                        exit_px, exit_b = sl, j + 1
                        break
                    if fb["l"] <= t1:
                        exit_px, exit_b = t1, j + 1
                        break
                    peak_r = max(peak_r, (fill - fb["l"]) / sl_d)
                    if exit_mode == "be_1.2" and peak_r >= 1.2:
                        sl = min(sl, fill * 0.9985)

            gross = ((exit_px - fill) * qty) if direc == "LONG" else ((fill - exit_px) * qty)
            fric = ZerodhaMisFriction.calculate(direc, qty, fill, exit_px, include_slippage=True, exit_legs=1).total
            net = round(gross - fric, 2)
            equity += net
            peak_eq = max(peak_eq, equity)
            max_dd = max(max_dd, (peak_eq - equity) / peak_eq * 100.0)
            t_rec = {"d": date_str, "sym": sym, "dir": direc, "eng": eng, "net": net, "gross": gross, "fric": fric}
            trades.append(t_rec)
            day_trades.append(t_rec)
            active_pos.append(clock + exit_b * 5)
            used_ind.add(ind)
            used_sym.add(sym)

    lw = [t for t in trades if t["dir"] == "LONG"]
    sw = [t for t in trades if t["dir"] == "SHORT"]
    def stats(lst):
        if not lst:
            return "N=0"
        gp = sum(t["net"] for t in lst if t["net"] > 0)
        gl = abs(sum(t["net"] for t in lst if t["net"] <= 0))
        w = sum(1 for t in lst if t["net"] > 0)
        return f"N={len(lst):2d} WR={w/len(lst)*100:4.1f}% PF={(gp/gl if gl>0 else 9.99):4.2f} Net={sum(t['net'] for t in lst):+7.0f}"
    return f"All[{stats(trades)}] Fric={sum(t['fric'] for t in trades):5.0f} DD={max_dd:4.2f}% | L[{stats(lw)}] | S[{stats(sw)}]"


def main():
    with open(rvb.CACHE_PATH, "rb") as f:
        cache = pickle.load(f)
    print("Building 45d fast primitive cache...", flush=True)
    days = build_fast_context(cache)
    print(f"Built {len(days)} trading days. Running instant ablations:", flush=True)
    print("A1 (atr_fixed, low_ext,  clean_2r, shield ON ):", run_ablation(days, "atr_fixed", "low_ext", "clean_2r", 0.20, False), flush=True)
    print("A2 (atr_fixed, rvol_cap, clean_2r, shield ON ):", run_ablation(days, "atr_fixed", "rvol_cap", "clean_2r", 0.20, False), flush=True)
    print("A3 (atr_fixed, adx,      clean_2r, shield ON ):", run_ablation(days, "atr_fixed", "adx", "clean_2r", 0.20, False), flush=True)
    print("A4 (atr_fixed, raw_rvol, clean_2r, shield ON ):", run_ablation(days, "atr_fixed", "raw_rvol", "clean_2r", 0.20, False), flush=True)
    print("A5 (atr_fixed, low_ext,  be_1.2,   shield ON ):", run_ablation(days, "atr_fixed", "low_ext", "be_1.2", 0.20, False), flush=True)
    print("A6 (atr_fixed, low_ext,  clean_2r, shield OFF):", run_ablation(days, "atr_fixed", "low_ext", "clean_2r", 0.20, True), flush=True)
    print("A7 (atr_fixed, low_ext,  clean_2r, 09:45-1030):", run_ablation(days, "atr_fixed", "low_ext", "clean_2r", 0.20, False, 585, 630), flush=True)
    print("A8 (atr_fixed, low_ext,  clean_2r, nChg>=0.30):", run_ablation(days, "atr_fixed", "low_ext", "clean_2r", 0.30, False), flush=True)


if __name__ == "__main__":
    main()
