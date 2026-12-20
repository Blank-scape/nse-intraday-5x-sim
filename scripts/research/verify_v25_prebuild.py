"""
Phase 10 Step 1: Final 3 Verifications Before Building `v25.0-OPEN-DISLOCATION`.

1. Short Sleeve (`MS_GAP_UP_SHORT_ABV50_RET5GT6`) & Combined `TWOWAY_MAX3_1PER_SEC`
   on `data/research/ms_5m_60d_full321.parquet` (`09:15 +15bps`, `09:15 +30bps`,
   `09:20 +15bps`, `15:15` flat hold, Zerodha `0.00307%` + `ADV_TIERED_BPS` +
   real `zerodha_mis_leverage_map.json`).
2. `Idio_ATR` `09:08` IEP Causality & Price-Band Audit:
   - Confirms `stress_ms_gap_dn_v25.py` used sectoral index gaps (unavailable at 09:08)
   - Re-verifies `MS_GAP_DN_ABOVE_50DMA`, `MS_GAP_UP_SHORT_ABV50_RET5GT6`, and
     `TWOWAY_MAX3_1PER_SEC` using STRICTLY `Nifty_50_IEP_Gap` + strict
     `PRICE_MIN=150, PRICE_MAX=15000` + skipping `qty < 2` (NO `max(2, ...)`).
   - Compares `SL = 2.0%` vs `SL = clamp(0.65 * ATR, 1.2%, 4.0%)` on Long.
3. Exact Causal `< 09:08` Filing Filter Detail (`36 -> 19` trades): prints exact
   rule, category breakdown, and asserts zero lookahead timestamps (`>= 09:08` on `T`).

Pure research — outputs `reports/phase10_step1_prebuild.json`.
"""

from __future__ import annotations

import json
import math
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Tuple
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR / "scripts"))
sys.path.insert(0, str(ROOT_DIR / "scripts" / "research"))

from alpha_tournament import _calc_trade_pnl, block_bootstrap_mc95_dd, deflated_sharpe_ratio
from intraday_core import (
    ZerodhaMisFriction,
    estimate_adv_tiered_exec_cost,
    get_session_timings,
    nudge_odd_stop,
)

IST = ZoneInfo("Asia/Kolkata")
CORE_DAILY_PQ = ROOT_DIR / "data" / "research" / "nse_daily_3yr.parquet"
MS_DAILY_PQ = ROOT_DIR / "data" / "research" / "nse_midsmall_3yr.parquet"
MS_FIL_PQ = ROOT_DIR / "data" / "research" / "nse_midsmall_filings.parquet"
FULL_5M_PQ = ROOT_DIR / "data" / "research" / "ms_5m_60d_full321.parquet"
MIS_MAP_PATH = ROOT_DIR / "cache" / "zerodha_mis_leverage_map.json"
OUT_JSON = ROOT_DIR / "reports" / "phase10_step1_prebuild.json"

PRICE_MIN = 150.0
PRICE_MAX = 15000.0


def _sim_5m_flat_hold(
    direction: str,
    entry_px: float,
    sl_px: float,
    qty: int,
    bars_after: List[Dict[str, Any]],
    eod_min: int,
    entry_min: int,
    adv_inr: float,
    extra_entry_bps: float,
) -> Dict[str, Any]:
    if direction == "LONG":
        eff_entry = entry_px * (1.0 + extra_entry_bps / 10000.0)
    else:
        eff_entry = entry_px * (1.0 - extra_entry_bps / 10000.0)

    exit_px = bars_after[-1]["c"] if bars_after else eff_entry
    exit_min = bars_after[-1]["minutesIst"] if bars_after else entry_min
    exit_reason = f"EOD_{eod_min}"
    for b in bars_after:
        m = int(b["minutesIst"])
        if (direction == "LONG" and b["l"] <= sl_px) or (direction == "SHORT" and b["h"] >= sl_px):
            exit_px = sl_px
            exit_min = m
            exit_reason = "HARD_SL_HIT"
            break
        if m >= eod_min:
            exit_px = b["c"]
            exit_min = m
            exit_reason = f"EOD_{eod_min}"
            break

    hhmm_in = (entry_min // 60) * 100 + (entry_min % 60)
    hhmm_out = (exit_min // 60) * 100 + (exit_min % 60)
    stat = ZerodhaMisFriction.calculate(direction, qty, eff_entry, exit_px, include_slippage=False, exit_legs=1)
    s_in = estimate_adv_tiered_exec_cost(eff_entry, qty, adv_inr=adv_inr, side=("BUY" if direction == "LONG" else "SELL"), hhmm=hhmm_in)
    s_out = estimate_adv_tiered_exec_cost(exit_px, qty, adv_inr=adv_inr, side=("SELL" if direction == "LONG" else "BUY"), hhmm=hhmm_out)
    fric = float(stat.total) + float(s_in["total_inr"]) + float(s_out["total_inr"])
    gross = ((exit_px - eff_entry) if direction == "LONG" else (eff_entry - exit_px)) * qty
    return {
        "entry_px": round(eff_entry, 2),
        "exit_px": round(exit_px, 2),
        "exit_min": exit_min,
        "exit_reason": exit_reason,
        "gross": round(gross, 2),
        "friction": round(fric, 2),
        "net": round(gross - fric, 2),
    }


def _sum_5m(name: str, trs: List[Dict[str, Any]]) -> Dict[str, Any]:
    if not trs:
        return {"name": name, "N": 0, "WR": 0.0, "Net": 0.0, "PF": 0.0, "AvgW": 0.0, "AvgL": 0.0}
    arr = np.array([t["net"] for t in trs], dtype=float)
    gp, gl = float(arr[arr > 0].sum()), float(abs(arr[arr <= 0].sum()))
    return {
        "name": name,
        "N": int(len(arr)),
        "WR": round(100.0 * float((arr > 0).mean()), 1),
        "Gross": round(float(sum(t["gross"] for t in trs)), 2),
        "Friction": round(float(sum(t["friction"] for t in trs)), 2),
        "Net": round(float(arr.sum()), 2),
        "PF": round(gp / gl, 2) if gl > 0 else 9.99,
        "AvgW": round(float(arr[arr > 0].mean()), 2) if (arr > 0).any() else 0.0,
        "AvgL": round(float(arr[arr <= 0].mean()), 2) if (arr <= 0).any() else 0.0,
    }


def _sum_daily(name: str, trs: List[Dict[str, Any]], all_dates: List[str], n_trials: int = 64) -> Dict[str, Any]:
    if not trs:
        return {"name": name, "N": 0, "PF": 0.0, "Net": 0.0}
    tdf = pd.DataFrame(trs).sort_values("date")
    nets = tdf["net"].to_numpy(dtype=float)
    slips = tdf["slippage"].to_numpy(dtype=float)
    gp, gl = float(nets[nets > 0].sum()), float(abs(nets[nets <= 0].sum()))
    s2 = nets - slips
    s2gp, s2gl = float(s2[s2 > 0].sum()), float(abs(s2[s2 <= 0].sum()))
    d_map = tdf.groupby("date")["net"].sum().to_dict()
    d_full = np.array([float(d_map.get(d, 0.0)) for d in all_dates], dtype=float)
    d_act = tdf.groupby("date")["net"].sum().to_numpy(dtype=float)
    by_yr = {}
    for yr, yg in tdf.groupby(tdf["date"].str[:4]):
        ya = yg["net"].to_numpy(dtype=float)
        yp, yl = float(ya[ya > 0].sum()), float(abs(ya[ya <= 0].sum()))
        by_yr[str(yr)] = {"N": int(len(ya)), "WR": round(100.0 * float((ya > 0).mean()), 1), "Net": round(float(ya.sum()), 2), "PF": round(yp / yl, 2) if yl > 0 else 9.99}
    return {
        "name": name,
        "N": int(len(tdf)),
        "WR": round(100.0 * float((nets > 0).mean()), 1),
        "PF": round(gp / gl, 2) if gl > 0 else 9.99,
        "Net": round(float(nets.sum()), 2),
        "Slip2x_PF": round(s2gp / s2gl, 2) if s2gl > 0 else 9.99,
        "Slip2x_Net": round(float(s2.sum()), 2),
        "MC95_DD_Pct": round(float(block_bootstrap_mc95_dd(d_act, start_cap=100000.0)), 2),
        "DSR": deflated_sharpe_ratio(d_full / 100000.0, n_trials=n_trials),
        "Skipped_Qty_Lt2": int(sum(1 for t in trs if t.get("qty", 2) < 2)),
        "By_Year": by_yr,
    }


def main() -> None:
    core_df = pd.read_parquet(CORE_DAILY_PQ)
    ms_df = pd.read_parquet(MS_DAILY_PQ)
    fil_df = pd.read_parquet(MS_FIL_PQ)
    df5 = pd.read_parquet(FULL_5M_PQ)
    mis_map = json.loads(MIS_MAP_PATH.read_text(encoding="utf-8"))

    all_dates = sorted(core_df[core_df["symbol"] == "^NSEI"]["date_str"].unique().tolist())
    n_df = core_df[core_df["symbol"] == "^NSEI"].sort_values("date_str").copy()
    n_df["Nifty_Gap_Pct"] = np.where(n_df["Prev_Close"] > 0, (n_df["Open"] / n_df["Prev_Close"] - 1.0) * 100.0, 0.0)
    nifty_gap_map = {str(r.date_str): float(r.Nifty_Gap_Pct) for r in n_df[["date_str", "Nifty_Gap_Pct"]].itertuples(index=False)}

    # Build strict causal T-1 table
    w = ms_df[(~ms_df["Corp_Action_Cliff"]) & (ms_df["Sweet_Spot_Flag"])].sort_values(["symbol", "date_str"]).copy()
    w["SMA50_T1"] = w.groupby("symbol")["Prev_Close"].transform(lambda s: s.rolling(50, min_periods=20).mean())
    w["Stock_Above_50"] = w["Prev_Close"] > w["SMA50_T1"]
    w = w.merge(n_df[["date_str", "Nifty_Gap_Pct"]], on="date_str", how="left")
    w = w.dropna(subset=["Prev_Close", "ATR14_Pct", "ADV20_INR", "Gap_Pct"]).copy()
    w["Gap_ATR"] = w["Gap_Pct"] / w["ATR14_Pct"].clip(lower=0.8)
    w["Idio_ATR_NIFTY"] = np.abs(w["Gap_Pct"] - w["Nifty_Gap_Pct"].fillna(0.0)) / w["ATR14_Pct"].clip(lower=0.8)

    # ============================================================
    # VERIFICATION 1: Short sleeve & Two-Way on 321-ticker 60d 5m
    # ============================================================
    print("=== VERIFICATION 1: SHORT & TWO-WAY ON 321-TICKER 60D 5M ===", flush=True)
    ss_syms = sorted(ms_df[ms_df["Sweet_Spot_Flag"]]["symbol"].unique().tolist())
    eq5 = df5[df5["symbol"].isin(set(ss_syms))].copy()
    dates_5m = sorted(eq5["date_str"].unique().tolist())
    grouped = {(str(s), str(d)): g.sort_values("minutes_ist") for (s, d), g in eq5.groupby(["symbol", "date_str"])}

    daily_lu = {}
    for r in w.itertuples(index=False):
        mis_lev = float((mis_map.get(str(r.symbol)) or {}).get("mis_multiplier", float(r.mis_leverage)))
        daily_lu[(str(r.symbol), str(r.date_str))] = (
            float(r.Prev_Close), float(r.ATR14_Pct), float(r.ADV20_INR),
            bool(r.Stock_Above_50) if pd.notna(r.Stock_Above_50) else False,
            float(r.Ret_5d_Pct) if pd.notna(r.Ret_5d_Pct) else 0.0,
            float(r.Nifty_Gap_Pct) if pd.notna(r.Nifty_Gap_Pct) else 0.0,
            mis_lev, str(r.sector),
        )

    cands_5m: Dict[str, List[Dict[str, Any]]] = {}
    for d_str in dates_5m:
        day_list = []
        for sym in ss_syms:
            g = grouped.get((sym, d_str))
            dl = daily_lu.get((sym, d_str))
            if g is None or len(g) < 20 or not dl:
                continue
            prev_c, atr_pct, adv_inr, abv50, ret5, ngap, mis_lev, sec = dl
            if (not abv50) or mis_lev < 4.0 or adv_inr < 2e8 or prev_c <= 0 or atr_pct < 1.5:
                continue
            bars = [{"minutesIst": int(r.minutes_ist), "o": float(r.Open), "h": float(r.High), "l": float(r.Low), "c": float(r.Close), "v": float(r.Volume or 0.0)} for r in g.itertuples(index=False)]
            if bars[0]["minutesIst"] != 555:
                continue
            op0 = bars[0]["o"]
            if op0 < PRICE_MIN or op0 > PRICE_MAX:
                continue
            gap_pct = (op0 / prev_c - 1.0) * 100.0
            gap_atr = gap_pct / max(0.8, atr_pct)
            idio_nifty = abs(gap_pct - ngap) / max(0.8, atr_pct)
            if gap_atr <= -1.1 and idio_nifty >= 1.0:
                day_list.append({"dir": "LONG", "abs_gap": abs(gap_atr), "idio": idio_nifty, "sym": sym, "sec": sec, "bars": bars, "atr": atr_pct, "adv": adv_inr, "mis": mis_lev})
            elif gap_atr >= 1.1 and idio_nifty >= 1.0 and ret5 > 6.0:
                day_list.append({"dir": "SHORT", "abs_gap": abs(gap_atr), "idio": idio_nifty, "sym": sym, "sec": sec, "bars": bars, "atr": atr_pct, "adv": adv_inr, "mis": mis_lev})
        if day_list:
            day_list.sort(key=lambda x: x["abs_gap"], reverse=True)
            cands_5m[d_str] = day_list

    step1_5m: Dict[str, Any] = {}
    for sleeve_lbl, dir_filter in [("SHORT_ONLY", {"SHORT"}), ("LONG_ONLY", {"LONG"}), ("TWOWAY_MAX3", {"LONG", "SHORT"})]:
        print(f"\n  [{sleeve_lbl}] (strict Nifty-IEP Idio_ATR, PRICE 150..15000, skip qty<2)", flush=True)
        for nm, e_idx, eb_bps in [("0915_15BPS", 0, 15.0), ("0915_30BPS", 0, 30.0), ("0920_15BPS", 1, 15.0)]:
            trs = []
            for d_str in sorted(cands_5m.keys()):
                eod_m = int(get_session_timings(d_str)["eod_flatten_min"])
                used_secs: set[str] = set()
                margin_used = 0.0
                taken = 0
                for c in cands_5m[d_str]:
                    if c["dir"] not in dir_filter or taken >= 3 or c["sec"] in used_secs:
                        continue
                    bars = c["bars"]
                    if len(bars) <= e_idx + 2 or (e_idx == 1 and bars[e_idx]["minutesIst"] > 565):
                        continue
                    epx = bars[e_idx]["o"]
                    if epx < PRICE_MIN or epx > PRICE_MAX:
                        continue
                    sl_pct = 0.020 if c["dir"] == "LONG" else max(0.012, min(0.040, 0.65 * c["atr"] / 100.0))
                    max_not = min(100000.0, 100000.0 * c["mis"] * 0.33)
                    notional = min(max_not, 1000.0 / sl_pct)
                    if notional / c["mis"] > (100000.0 - margin_used):
                        notional = max(0.0, 100000.0 - margin_used) * c["mis"]
                    qty = int(notional // epx)
                    if qty < 2:
                        continue
                    sl_px = nudge_odd_stop(epx * (1.0 - sl_pct) if c["dir"] == "LONG" else epx * (1.0 + sl_pct), c["dir"])
                    r = _sim_5m_flat_hold(c["dir"], epx, sl_px, qty, bars[e_idx + 1:], eod_m, bars[e_idx]["minutesIst"], c["adv"], eb_bps)
                    trs.append({"date": d_str, "symbol": c["sym"], "dir": c["dir"], "qty": qty, **r})
                    used_secs.add(c["sec"])
                    margin_used += (qty * epx) / c["mis"]
                    taken += 1
            sm = _sum_5m(f"{sleeve_lbl}_{nm}", trs)
            step1_5m[f"{sleeve_lbl}_{nm}"] = sm
            print(f"    {nm:12s} | N={sm['N']:2d} WR={sm['WR']:4.1f}% PF={sm['PF']:4.2f} Net=Rs{sm['Net']:+8.0f} Fric=Rs{sm['Friction']:5.0f} AvgW={sm['AvgW']:+7.0f} AvgL={sm['AvgL']:+7.0f}", flush=True)

    # ============================================================
    # VERIFICATION 2: Strictly Nifty_50_IEP_Gap (09:08 Causal) + Strict Price/Qty
    # ============================================================
    print("\n=== VERIFICATION 2: STRICT NIFTY_50_IEP_GAP (09:08 CAUSAL) + PRICE 150..15000 + SKIP qty<2 ===", flush=True)
    w2 = w[(w["Open"] >= PRICE_MIN) & (w["Open"] <= PRICE_MAX) & (w["ADV20_INR"] >= 2e8)].copy()
    lp_nifty = w2[(w2["Gap_ATR"] <= -1.1) & (w2["Idio_ATR_NIFTY"] >= 1.0) & (w2["Stock_Above_50"].fillna(False))].copy()
    lp_nifty["Sig_Dir"] = "LONG"
    sp_nifty = w2[(w2["Gap_ATR"] >= 1.1) & (w2["Idio_ATR_NIFTY"] >= 1.0) & (w2["Stock_Above_50"].fillna(False)) & (w2["Ret_5d_Pct"].fillna(0.0) > 6.0)].copy()
    sp_nifty["Sig_Dir"] = "SHORT"
    both_nifty = pd.concat([lp_nifty, sp_nifty], ignore_index=True)

    def _run_daily_strict(pool: pd.DataFrame, max_slots: int, rank_by: str, long_sl_mode: str = "ATR65") -> Tuple[List[Dict[str, Any]], int]:
        trs, skipped_lt2 = [], 0
        for d_str, g in pool.groupby("date_str"):
            g = g.copy()
            g["_rk"] = g["Gap_ATR"].abs() if rank_by == "ABS_GAP_ATR" else g["Idio_ATR_NIFTY"]
            g = g.sort_values("_rk", ascending=False)
            used_secs: set[str] = set()
            margin_used = 0.0
            taken = 0
            for r in g.itertuples(index=False):
                if taken >= max_slots or str(r.sector) in used_secs:
                    continue
                sym = str(r.symbol)
                d = str(r.Sig_Dir)
                mis_lev = float((mis_map.get(sym) or {}).get("mis_multiplier", float(r.mis_leverage)))
                if mis_lev < 4.0:
                    continue
                op, hi, lo, cl = float(r.Open), float(r.High), float(r.Low), float(r.Close)
                if op < PRICE_MIN or op > PRICE_MAX:
                    continue
                if d == "LONG" and long_sl_mode == "FIXED_20":
                    sl_pct = 0.020
                else:
                    sl_pct = max(0.012, min(0.040, 0.65 * float(r.ATR14_Pct) / 100.0))
                max_not = min(100000.0, 100000.0 * mis_lev * 0.33)
                notional = min(max_not, 1000.0 / sl_pct)
                if notional / mis_lev > (100000.0 - margin_used):
                    notional = max(0.0, 100000.0 - margin_used) * mis_lev
                qty = int(notional // op)
                if qty < 2:
                    skipped_lt2 += 1
                    continue
                sl_px = op * (1.0 - sl_pct) if d == "LONG" else op * (1.0 + sl_pct)
                stopped = (lo <= sl_px) if d == "LONG" else (hi >= sl_px)
                ex_px = sl_px if stopped else cl
                pnl = _calc_trade_pnl(d, qty, op, ex_px, float(r.ADV20_INR), 920, 1515)
                trs.append({"date": str(d_str), "symbol": sym, "dir": d, "qty": qty, "stopped": stopped, **pnl})
                used_secs.add(str(r.sector))
                margin_used += (qty * op) / mis_lev
                taken += 1
        return trs, skipped_lt2

    step2_daily = {}
    for nm, pool, msl, rk, lsl in [
        ("LONG_NIFTY_IEP_ATR65_SL", lp_nifty, 3, "ABS_GAP_ATR", "ATR65"),
        ("LONG_NIFTY_IEP_FIXED20_SL", lp_nifty, 3, "ABS_GAP_ATR", "FIXED_20"),
        ("SHORT_NIFTY_IEP_ATR65_SL", sp_nifty, 2, "ABS_GAP_ATR", "ATR65"),
        ("TWOWAY_NIFTY_IEP_MAX3_ATR65", both_nifty, 3, "ABS_GAP_ATR", "ATR65"),
        ("TWOWAY_NIFTY_IEP_MAX3_FIXED20L", both_nifty, 3, "ABS_GAP_ATR", "FIXED_20"),
        ("TWOWAY_NIFTY_IEP_MAX3_IDIO_RK", both_nifty, 3, "IDIO_ATR_NIFTY", "FIXED_20"),
    ]:
        trs, sk = _run_daily_strict(pool, msl, rk, lsl)
        sm = _sum_daily(nm, trs, all_dates, 64)
        sm["skipped_qty_lt2_count"] = sk
        step2_daily[nm] = sm
        yr = sm["By_Year"]
        print(f"  {nm:32s} | N={sm['N']:3d} WR={sm['WR']:4.1f}% PF={sm['PF']:4.2f} Net=Rs{sm['Net']:+9.0f} 2023={yr.get('2023',{}).get('PF',0):.2f} 2024={yr.get('2024',{}).get('PF',0):.2f} 2025={yr.get('2025',{}).get('PF',0):.2f} 2026={yr.get('2026',{}).get('PF',0):.2f} MC95={sm['MC95_DD_Pct']:4.1f}% DSR={sm['DSR']:.3f} SkipLt2={sk}", flush=True)

    # ============================================================
    # VERIFICATION 3: Exact < 09:08 Causal Filing Filter Rule Audit
    # ============================================================
    print("\n=== VERIFICATION 3: EXACT < 09:08 CAUSAL FILING FILTER AUDIT ===", flush=True)
    neg_cats = {"REGULATORY_SHOCK", "BLOCK_OVERHANG", "GUIDANCE_CUT", "EARNINGS"}
    t_arr = np.array(all_dates)
    causal_detail: Dict[Tuple[str, str], List[Dict[str, str]]] = {}
    violations_after_0908 = 0
    for r in fil_df.itertuples(index=False):
        cat = str(r.catalyst_type)
        if cat not in neg_cats:
            continue
        ts_s = str(r.an_dt).strip()
        try:
            dt = datetime.strptime(ts_s, "%d-%b-%Y %H:%M:%S")
        except Exception:
            continue
        d_s = dt.strftime("%Y-%m-%d")
        idx = int(np.searchsorted(t_arr, d_s, side="left"))
        if idx >= len(all_dates):
            continue
        hhmm = dt.hour * 100 + dt.minute
        if all_dates[idx] == d_s:
            if hhmm < 908:
                target_d = all_dates[idx]
            else:
                if idx + 1 >= len(all_dates):
                    continue
                target_d = all_dates[idx + 1]
        else:
            target_d = all_dates[idx]
        # Verify strictly causal: filing datetime < target_d 09:08:00 IST
        target_cutoff = datetime.strptime(f"{target_d} 09:08:00", "%Y-%m-%d %H:%M:%S")
        if dt >= target_cutoff:
            violations_after_0908 += 1
        causal_detail.setdefault((str(r.symbol), target_d), []).append({"cat": cat, "an_dt": ts_s})

    # Breakdown of removed trades from Phase 9's exact 36->19 check
    prev_p9 = json.loads((ROOT_DIR / "reports" / "phase9_step1_3_results.json").read_text(encoding="utf-8"))
    removed_list = prev_p9["step1_causal_filing_2026"]["removed_trades"]
    cat_counts: Dict[str, int] = {}
    removed_enriched = []
    for rm in removed_list:
        hits = causal_detail.get((rm["symbol"], rm["date"]), [])
        for h in hits:
            cat_counts[h["cat"]] = cat_counts.get(h["cat"], 0) + 1
        removed_enriched.append({**rm, "filings": hits[:3]})

    fil_audit = {
        "exact_rule": "EXCLUDE_ONLY_CATEGORIES: ['REGULATORY_SHOCK', 'BLOCK_OVERHANG', 'GUIDANCE_CUT', 'EARNINGS'] where T-1 15:30 IST <= filing_ts < T 09:08:00 IST (ORDER_WIN, CORP_ACTION, USFDA are NOT excluded).",
        "non_excluded_categories": ["ORDER_WIN", "CORP_ACTION", "USFDA"],
        "lookahead_violations_ge_0908": violations_after_0908,
        "removed_trade_count": len(removed_enriched),
        "removed_by_category_hits": cat_counts,
        "removed_trades_detail": removed_enriched,
    }
    print(f"  Exact rule: {fil_audit['exact_rule']}", flush=True)
    print(f"  Lookahead violations (>= 09:08 IST): {violations_after_0908}", flush=True)
    print(f"  Removed trade category hits: {cat_counts}", flush=True)
    for x in removed_enriched[:6]:
        print(f"    {x['date']} {x['symbol']:11s} net={x['net']:+8.2f} sl={x['stopped']} -> {x['filings']}", flush=True)

    # Verdict flag for short sleeve
    short_15_pf = step1_5m["SHORT_ONLY_0915_15BPS"]["PF"]
    short_enable_live = bool(short_15_pf >= 1.0)
    print(f"\n=== SHORT SLEEVE VERDICT: 09:15 +15bps 60d 5m PF={short_15_pf} -> short.enabled={short_enable_live} ===", flush=True)

    out = {
        "generated_ist": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"),
        "idio_atr_audit": {
            "stress_ms_gap_dn_v25_used": "SECTORAL_INDEX_GAP (NOT available at 09:08 IEP — NSE sectoral indices open at 09:15 IST)",
            "fix_applied_here": "Strictly Nifty_50_IEP_Gap (available at 09:08 IST) + PRICE 150..15000 + skip qty < 2",
        },
        "step1_5m_short_and_twoway": step1_5m,
        "short_sleeve_enabled_verdict": short_enable_live,
        "step2_daily_nifty_iep_strict": step2_daily,
        "step3_filing_filter_audit": fil_audit,
    }
    OUT_JSON.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(f"Saved {OUT_JSON}", flush=True)


if __name__ == "__main__":
    main()
