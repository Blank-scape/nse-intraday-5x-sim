"""
Combines our empirical findings (rvol_cap sweet-spot, 09:45 OR30 / 09:40 start, ATR SL, be_1.35 + E2 + E3_PM_NR)
and evaluates Out-of-Sample Walk-Forward Split (Half 1: Sep 22 -> Oct 21 vs Half 2: Oct 22 -> Nov 26).
Saves fast precomputed 45d snapshot cache for sub-second iteration.
"""

import pickle
from pathlib import Path
from collections import defaultdict
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pinpoint_pf2_gap as pg
import run_v21_backtest as rvb
from intraday_core import ZerodhaMisFriction, detect_nse_band_wall

FAST_CTX_PATH = Path(__file__).resolve().parent / "fast_45d_ctx.pkl"


def run_v21_combo(
    days,
    e1_start=585,
    e1_end=630,
    sl_mult=0.48,
    sl_floor=0.009,
    t1_mult=1.85,
    be_trigger=1.35,
    rvol_sweet_hi=2.6,
    enable_e2=True,
    enable_e3=True,
    expiry_rv_min=2.2,
    max_trades=3,
    n_chg_req=0.18,
    use_or30=True,
):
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
            if len(day_trades) >= max_trades or len(active_pos) >= 2:
                continue
            if gate["regime"] == "CASH_SHIELD":
                continue

            cands = []
            for sym, (prim, fut, datr) in prims.items():
                sec, ind, mcap = rvb.UNIVERSE[sym]
                if sym in used_sym or ind in used_ind:
                    continue
                px = prim["last"]["c"]
                if px < 150 or px > 15000:
                    continue
                if expiry in ("MONTHLY_EXPIRY", "NIFTY_WEEKLY") and 615 <= clock <= 810 and prim["rvol_tod"] < expiry_rv_min:
                    continue

                sr = sec_an["ranks"].get(sec, 5)
                direc, eng = None, None

                # E1: Aligned Open Structure (OR30 or OR15)
                if e1_start <= clock <= e1_end and prim["rvol_tod"] >= 1.65:
                    ref_h = max(prim["or15_h"], prim["or30_h"]) if use_or30 else prim["or15_h"]
                    ref_l = min(prim["or15_l"], prim["or30_l"]) if use_or30 else prim["or15_l"]
                    if sr <= 2 and n_chg >= n_chg_req and px > ref_h and px > prim["vwap"] and prim["ext_atr"] <= 1.85 and prim["clv_last"] >= 0.05:
                        direc, eng = "LONG", "E1_ORB"
                    elif sr >= 8 and n_chg <= -n_chg_req and px < ref_l and px < prim["vwap"] and prim["ext_atr"] >= -1.85 and prim["clv_last"] <= -0.05:
                        direc, eng = "SHORT", "E1_ORB"

                # E2: VWAP Pullback Reload (Bot2 Shorts strongly profitable + Strict Top2 Longs)
                if not direc and enable_e2 and 615 <= clock <= 815 and prim["wilder_adx"] >= 21 and prim["rvol_tod"] >= 1.35:
                    if sr >= 8 and n_chg <= -0.22 and prim["day_pct"] <= -1.1 and -0.55 <= prim["ext_atr"] <= 0.45 and prim["last"]["c"] < prim["last"]["o"]:
                        direc, eng = "SHORT", "E2_VWAP_PB"
                    elif sr <= 2 and n_chg >= 0.35 and prim["day_pct"] >= 1.2 and -0.40 <= prim["ext_atr"] <= 0.45 and prim["last"]["c"] > prim["last"]["o"] and prim["clv_last"] >= 0.25:
                        direc, eng = "LONG", "E2_VWAP_PB"

                # E3: PM Narrow-Range Midday Consolidation Breakout (12:45 - 14:20)
                if not direc and enable_e3 and 765 <= clock <= 860 and prim["rvol_tod"] >= 1.55 and prim["wilder_adx"] >= 19:
                    tight_mid = prim["midday_range"] > 0 and prim["midday_range"] <= 0.60 * prim["morning_range"]
                    if tight_mid:
                        if sr <= 2 and n_chg >= 0.20 and px > max(prim["midday_h"], prim["vwap"]) and prim["ext_atr"] <= 1.9:
                            direc, eng = "LONG", "E3_PM_NR"
                        elif sr >= 8 and n_chg <= -0.20 and px < min(prim["midday_l"], prim["vwap"]) and prim["ext_atr"] >= -1.9:
                            direc, eng = "SHORT", "E3_PM_NR"

                if not direc:
                    continue

                # ATR-Proportional SL & Remaining Daily ATR room check
                sl_pct = max(sl_floor, min(0.018, sl_mult * datr / 100.0))
                rem_room = (1.25 * datr) - max(0.0, prim["day_pct"] if direc == "LONG" else -prim["day_pct"])
                if rem_room < max(0.85, 1.0 * sl_pct * 100.0):
                    continue

                # Sweet-spot Q_Score: rewards strong RVOL UP TO rvol_sweet_hi (2.6x) while penalizing chase/climax spikes!
                rv = prim["rvol_tod"]
                rv_score = rv * 10.0 if rv <= rvol_sweet_hi else max(4.0, (2.0 * rvol_sweet_hi - rv) * 10.0)
                sec_pts = (10 - sr) * 5 if direc == "LONG" else sr * 5
                ext_pen = abs(prim["ext_atr"]) * 5.0
                rk = rv_score + sec_pts - ext_pen + min(rem_room, 3.0) * 2.0

                cands.append((rk, sym, sec, ind, direc, eng, px, sl_pct, fut, prim["prev_close"]))

            if not cands:
                continue
            cands.sort(key=lambda x: x[0], reverse=True)
            _, sym, sec, ind, direc, eng, px_ref, sl_pct, fut, prev_close_day = cands[0]

            fill = round(fut[0]["o"] * (1.0002 if direc == "LONG" else 0.9998), 2)
            gap_slip = ((fill - px_ref) if direc == "LONG" else (px_ref - fill)) / (px_ref * sl_pct)
            if gap_slip > 0.35:
                continue

            sl_d = fill * sl_pct
            # Compound equity safely using 1% risk (1,000 on 1L -> scales smoothly)
            risk_budget = max(600.0, min(1400.0, equity * 0.010))
            qty = int((risk_budget / sl_d) // 2) * 2
            max_q = int(((equity * 5.0 * 0.45) / fill) // 2) * 2
            qty = min(qty, max_q)
            if qty < 4:
                continue

            sl = fill - sl_d if direc == "LONG" else fill + sl_d
            t1 = fill + t1_mult * sl_d if direc == "LONG" else fill - t1_mult * sl_d
            peak_r = 0.0
            exit_px = fut[-1]["c"]
            exit_b = len(fut)
            exit_r = "SESSION_END"
            for j, fb in enumerate(fut):
                if fb["minutesIst"] >= 907:
                    exit_px, exit_b, exit_r = fb["c"], j + 1, "EOD_1507"
                    break
                if direc == "LONG":
                    if fb["l"] <= sl:
                        exit_px, exit_b, exit_r = sl, j + 1, ("BE_HIT" if sl > fill else "SL_HIT")
                        break
                    if fb["h"] >= t1:
                        exit_px, exit_b, exit_r = t1, j + 1, "T1_HIT"
                        break
                    peak_r = max(peak_r, (fb["h"] - fill) / sl_d)
                    if be_trigger and peak_r >= be_trigger:
                        sl = max(sl, fill * 1.0015)
                else:
                    if fb["h"] >= sl:
                        exit_px, exit_b, exit_r = sl, j + 1, ("BE_HIT" if sl < fill else "SL_HIT")
                        break
                    if fb["l"] <= t1:
                        exit_px, exit_b, exit_r = t1, j + 1, "T1_HIT"
                        break
                    peak_r = max(peak_r, (fill - fb["l"]) / sl_d)
                    if be_trigger and peak_r >= be_trigger:
                        sl = min(sl, fill * 0.9985)

            gross = ((exit_px - fill) * qty) if direc == "LONG" else ((fill - exit_px) * qty)
            fric = ZerodhaMisFriction.calculate(direc, qty, fill, exit_px, include_slippage=True, exit_legs=1).total
            net = round(gross - fric, 2)
            equity += net
            peak_eq = max(peak_eq, equity)
            max_dd = max(max_dd, (peak_eq - equity) / peak_eq * 100.0)
            rec = {"d": date_str, "exp": expiry, "sym": sym, "dir": direc, "eng": eng, "gross": gross, "fric": fric, "net": net, "r": exit_r, "clk": clock}
            trades.append(rec)
            day_trades.append(rec)
            active_pos.append(clock + exit_b * 5)
            used_ind.add(ind)
            used_sym.add(sym)

    return equity, max_dd, trades


def summarize(label, eq, dd, trades):
    if not trades:
        print(f"{label}: N=0")
        return
    gp = sum(t["net"] for t in trades if t["net"] > 0)
    gl = abs(sum(t["net"] for t in trades if t["net"] <= 0))
    pf = gp / gl if gl > 0 else 9.99
    wr = sum(1 for t in trades if t["net"] > 0) / len(trades) * 100
    gross = sum(t["gross"] for t in trades)
    fric = sum(t["fric"] for t in trades)
    net = sum(t["net"] for t in trades)
    h1 = [t for t in trades if t["d"] <= "2026-10-21"]
    h2 = [t for t in trades if t["d"] > "2026-10-21"]
    h1_n = sum(t["net"] for t in h1)
    h2_n = sum(t["net"] for t in h2)
    print(f"{label:38s}: N={len(trades):2d} WR={wr:4.1f}% PF={pf:4.2f} Gross={gross:+8.0f} Fric={fric:5.0f} ({fric/max(1,abs(gross))*100:4.1f}%) Net={net:+8.0f} DD={dd:4.2f}% | H1={h1_n:+6.0f}({len(h1)}) H2={h2_n:+6.0f}({len(h2)})", flush=True)


def main():
    if FAST_CTX_PATH.exists():
        with open(FAST_CTX_PATH, "rb") as f:
            days = pickle.load(f)
    else:
        with open(rvb.CACHE_PATH, "rb") as f:
            cache = pickle.load(f)
        print("Building fast 45d ctx once...", flush=True)
        days = pg.build_fast_context(cache)
        with open(FAST_CTX_PATH, "wb") as f:
            pickle.dump(days, f)

    configs = [
        ("C1: OR30 09:45-10:30 E1+E2+E3 BE1.35", dict(e1_start=585, e1_end=630, use_or30=True, be_trigger=1.35, t1_mult=1.85)),
        ("C2: OR30 09:45-10:30 E1+E2+E3 Clean1.9R", dict(e1_start=585, e1_end=630, use_or30=True, be_trigger=None, t1_mult=1.90)),
        ("C3: OR30 09:45-10:30 E1 only  BE1.35", dict(e1_start=585, e1_end=630, use_or30=True, enable_e2=False, enable_e3=False, be_trigger=1.35)),
        ("C4: OR30 09:45-10:30 Long+Shrt t1=2.0R", dict(e1_start=585, e1_end=630, use_or30=True, be_trigger=1.30, t1_mult=2.00)),
        ("C5: OR15 09:40-10:30 E1+E2+E3 BE1.35", dict(e1_start=580, e1_end=630, use_or30=False, be_trigger=1.35, t1_mult=1.85)),
        ("C6: OR30 09:45-10:30 SL=.52ATR t1=1.85", dict(e1_start=585, e1_end=630, use_or30=True, sl_mult=0.52, sl_floor=0.010, be_trigger=1.35)),
    ]

    best = None
    for lbl, kw in configs:
        eq, dd, tr = run_v21_combo(days, **kw)
        summarize(lbl, eq, dd, tr)
        if best is None or eq > best[0]:
            best = (eq, dd, tr, lbl)

    _, _, btr, blbl = best
    print(f"\n=== BREAKDOWN OF WINNER: {blbl} ===")
    for d in ["LONG", "SHORT"]:
        lst = [t for t in btr if t["dir"] == d]
        summarize(f"  Dir={d}", 100000, 0, lst)
    for eng in sorted(set(t["eng"] for t in btr)):
        lst = [t for t in btr if t["eng"] == eng]
        summarize(f"  Eng={eng}", 100000, 0, lst)
    print("\n--- NOV 16 - NOV 26 DAILY TRACE ---")
    by_d = defaultdict(list)
    for t in btr:
        by_d[t["d"]].append(t)
    for d_str in sorted(set(t["d"] for t in btr)):
        if d_str >= "2026-11-16":
            lst = by_d[d_str]
            desc = ", ".join(f"{t['sym'].replace('.NS','')}({t['dir'][0]},{t['eng']},{t['net']:+.0f})" for t in lst)
            print(f"  {d_str}: Net={sum(t['net'] for t in lst):+7.0f} | {desc}")


if __name__ == "__main__":
    main()
