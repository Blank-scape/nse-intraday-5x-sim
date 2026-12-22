"""
Phase 11 Step 1: Verify Two `v25.0` Alpha Refinements on Full 3-Year + 6M Filings + 60d 5m Data.

1. `ADV >= 50 Cr` vs `ADV >= 20 Cr` on:
   - 3-year daily (`TWOWAY_NIFTY_IEP_MAX3_FIXED20L`, real Zerodha MIS >= 4x, strict `₹150-₹15,000`, skip `qty < 2`)
   - 60d 5m (`ms_5m_60d_full321.parquet`, `09:15 +15bps`, `15:15` flat hold)
2. `EARNINGS` vs `REGULATORY_SHOCK` blackout split on:
   - 6-month causal `< 09:08` filings window (`2026-06-22..2026-12-18`, daily)
   - 60d 5m window (`2026-09-22..2026-12-18`)
   Tests:
   - `NO_BLACKOUT`
   - `BLACKOUT_ALL_4` (`REGULATORY_SHOCK, BLOCK_OVERHANG, GUIDANCE_CUT, EARNINGS` on both L & S)
   - `BLACKOUT_NO_EARN_LONG` (allow `EARNINGS` on Longs; blackout `REGULATORY_SHOCK, BLOCK_OVERHANG, GUIDANCE_CUT` on L & all 4 on S)
   - `BLACKOUT_NO_EARN_BOTH` (allow `EARNINGS` on both L & S; blackout only `REGULATORY_SHOCK, BLOCK_OVERHANG, GUIDANCE_CUT`)

Outputs: `reports/phase11_step1_refinements.json`
"""

from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Set, Tuple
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
OUT_JSON = ROOT_DIR / "reports" / "phase11_step1_refinements.json"

PRICE_MIN = 150.0
PRICE_MAX = 15000.0
TOTAL_TRIALS_P11 = 70  # cumulative across Phases 1..11


def _build_causal_filings_by_cat(fil_df: pd.DataFrame, trading_dates: List[str], cats: Set[str]) -> Set[Tuple[str, str]]:
    if fil_df is None or fil_df.empty:
        return set()
    t_sorted = sorted(set(trading_dates))
    t_arr = np.array(t_sorted)
    out: Set[Tuple[str, str]] = set()
    for r in fil_df.itertuples(index=False):
        if str(r.catalyst_type) not in cats:
            continue
        ts_s = str(r.an_dt).strip()
        try:
            dt = datetime.strptime(ts_s, "%d-%b-%Y %H:%M:%S")
        except Exception:
            try:
                dt = datetime.strptime(ts_s[:11], "%d-%b-%Y")
            except Exception:
                continue
        d_s = dt.strftime("%Y-%m-%d")
        idx = int(np.searchsorted(t_arr, d_s, side="left"))
        if idx >= len(t_sorted):
            continue
        hhmm = dt.hour * 100 + dt.minute
        if t_sorted[idx] == d_s:
            if hhmm < 908:
                target_d = t_sorted[idx]
            else:
                if idx + 1 >= len(t_sorted):
                    continue
                target_d = t_sorted[idx + 1]
        else:
            target_d = t_sorted[idx]
        out.add((str(r.symbol).upper(), target_d))
    return out


def _sum_daily(name: str, trs: List[Dict[str, Any]], dates_cal: List[str]) -> Dict[str, Any]:
    if not trs:
        return {"name": name, "N": 0, "WR": 0.0, "PF": 0.0, "Net": 0.0, "By_Year": {}}
    tdf = pd.DataFrame(trs).sort_values("date")
    nets = tdf["net"].to_numpy(dtype=float)
    gp, gl = float(nets[nets > 0].sum()), float(abs(nets[nets <= 0].sum()))
    d_map = tdf.groupby("date")["net"].sum().to_dict()
    d_full = np.array([float(d_map.get(d, 0.0)) for d in dates_cal], dtype=float)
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
        "MC95_DD_Pct": round(float(block_bootstrap_mc95_dd(d_act, start_cap=100000.0)), 2) if len(d_act) >= 5 else 0.0,
        "DSR": deflated_sharpe_ratio(d_full / 100000.0, n_trials=TOTAL_TRIALS_P11) if len(d_full) >= 10 else 0.0,
        "By_Year": by_yr,
    }


def _run_daily_twoway(
    pool: pd.DataFrame,
    mis_map: Dict[str, Any],
    adv_min_inr: float,
    blk_long: Set[Tuple[str, str]],
    blk_short: Set[Tuple[str, str]],
) -> List[Dict[str, Any]]:
    sub = pool[pool["ADV20_INR"] >= adv_min_inr].copy()
    trs: List[Dict[str, Any]] = []
    for d_str, g in sub.groupby("date_str"):
        g = g.copy()
        g["_rk"] = g["Gap_ATR"].abs()
        g = g.sort_values("_rk", ascending=False)
        used_secs: Set[str] = set()
        margin_used = 0.0
        taken = 0
        for r in g.itertuples(index=False):
            if taken >= 3 or str(r.sector) in used_secs:
                continue
            sym = str(r.symbol).upper()
            d = str(r.Sig_Dir)
            if d == "LONG" and (sym, str(d_str)) in blk_long:
                continue
            if d == "SHORT" and (sym, str(d_str)) in blk_short:
                continue
            mis_lev = float((mis_map.get(sym) or {}).get("mis_multiplier", float(r.mis_leverage)))
            if mis_lev < 4.0:
                continue
            op, hi, lo, cl = float(r.Open), float(r.High), float(r.Low), float(r.Close)
            if not (PRICE_MIN <= op <= PRICE_MAX):
                continue
            sl_pct = 0.020 if d == "LONG" else max(0.012, min(0.040, 0.65 * float(r.ATR14_Pct) / 100.0))
            max_not = min(100000.0, 100000.0 * mis_lev * 0.33)
            notional = min(max_not, 1000.0 / sl_pct)
            if notional / mis_lev > (100000.0 - margin_used):
                notional = max(0.0, 100000.0 - margin_used) * mis_lev
            qty = int(notional // op)
            if qty < 2:
                continue
            sl_px = op * (1.0 - sl_pct) if d == "LONG" else op * (1.0 + sl_pct)
            stopped = (lo <= sl_px) if d == "LONG" else (hi >= sl_px)
            ex_px = sl_px if stopped else cl
            pnl = _calc_trade_pnl(d, qty, op, ex_px, float(r.ADV20_INR), 920, 1515)
            trs.append({"date": str(d_str), "symbol": sym, "dir": d, "qty": qty, "stopped": stopped, **pnl})
            used_secs.add(str(r.sector))
            margin_used += (qty * op) / mis_lev
            taken += 1
    return trs


def _run_5m_twoway(
    cands_5m: Dict[str, List[Dict[str, Any]]],
    adv_min_inr: float,
    blk_long: Set[Tuple[str, str]],
    blk_short: Set[Tuple[str, str]],
) -> Dict[str, Any]:
    trs: List[Dict[str, Any]] = []
    for d_str in sorted(cands_5m.keys()):
        eod_m = int(get_session_timings(d_str)["eod_flatten_min"])
        used_secs: Set[str] = set()
        margin_used = 0.0
        taken = 0
        for c in cands_5m[d_str]:
            if taken >= 3 or c["sec"] in used_secs or c["adv"] < adv_min_inr:
                continue
            if c["dir"] == "LONG" and (c["sym"], d_str) in blk_long:
                continue
            if c["dir"] == "SHORT" and (c["sym"], d_str) in blk_short:
                continue
            epx = c["bars"][0]["o"]
            sl_pct = 0.020 if c["dir"] == "LONG" else max(0.012, min(0.040, 0.65 * c["atr"] / 100.0))
            max_not = min(100000.0, 100000.0 * c["mis"] * 0.33)
            notional = min(max_not, 1000.0 / sl_pct)
            if notional / c["mis"] > (100000.0 - margin_used):
                notional = max(0.0, 100000.0 - margin_used) * c["mis"]
            qty = int(notional // epx)
            if qty < 2:
                continue
            sl_px = nudge_odd_stop(epx * (1.0 - sl_pct) if c["dir"] == "LONG" else epx * (1.0 + sl_pct), c["dir"])
            ex_px, ex_min, ex_reason = c["bars"][-1]["c"], c["bars"][-1]["minutesIst"], f"EOD_{eod_m}"
            for b in c["bars"][1:]:
                m = b["minutesIst"]
                if (c["dir"] == "LONG" and b["l"] <= sl_px) or (c["dir"] == "SHORT" and b["h"] >= sl_px):
                    ex_px, ex_min, ex_reason = min(sl_px, b["o"]) if c["dir"] == "LONG" else max(sl_px, b["o"]), m, "HARD_SL_HIT"
                    break
                ex_px, ex_min = b["c"], m
                if m >= eod_m:
                    ex_reason = f"EOD_{eod_m}"
                    break
            # Clean non-double-counted friction: 15 bps auction entry slip + Zerodha statutory + exit ADV_TIERED_BPS
            stat = ZerodhaMisFriction.calculate(c["dir"], qty, epx, ex_px, include_slippage=False, exit_legs=1)
            entry_slip = epx * qty * (15.0 / 10000.0)
            s_out = estimate_adv_tiered_exec_cost(ex_px, qty, adv_inr=c["adv"], side=("SELL" if c["dir"] == "LONG" else "BUY"), hhmm=(ex_min // 60) * 100 + (ex_min % 60))
            fric = float(stat.total) + entry_slip + float(s_out["total_inr"])
            gross = ((ex_px - epx) if c["dir"] == "LONG" else (epx - ex_px)) * qty
            trs.append({"date": d_str, "symbol": c["sym"], "dir": c["dir"], "net": round(gross - fric, 2), "fric": round(fric, 2), "reason": ex_reason})
            used_secs.add(c["sec"])
            margin_used += (qty * epx) / c["mis"]
            taken += 1
    if not trs:
        return {"N": 0, "WR": 0.0, "PF": 0.0, "Net": 0.0}
    arr = np.array([t["net"] for t in trs], dtype=float)
    gp, gl = float(arr[arr > 0].sum()), float(abs(arr[arr <= 0].sum()))
    return {"N": int(len(arr)), "WR": round(100.0 * float((arr > 0).mean()), 1), "PF": round(gp / gl, 2) if gl > 0 else 9.99, "Net": round(float(arr.sum()), 2)}


def main() -> None:
    core_df = pd.read_parquet(CORE_DAILY_PQ)
    ms_df = pd.read_parquet(MS_DAILY_PQ)
    fil_df = pd.read_parquet(MS_FIL_PQ)
    df5 = pd.read_parquet(FULL_5M_PQ)
    mis_map = json.loads(MIS_MAP_PATH.read_text(encoding="utf-8"))

    all_dates = sorted(core_df[core_df["symbol"] == "^NSEI"]["date_str"].unique().tolist())
    n_df = core_df[core_df["symbol"] == "^NSEI"].sort_values("date_str").copy()
    n_df["Nifty_Gap_Pct"] = np.where(n_df["Prev_Close"] > 0, (n_df["Open"] / n_df["Prev_Close"] - 1.0) * 100.0, 0.0)

    w = ms_df[(~ms_df["Corp_Action_Cliff"]) & (ms_df["Sweet_Spot_Flag"])].sort_values(["symbol", "date_str"]).copy()
    w["SMA50_T1"] = w.groupby("symbol")["Prev_Close"].transform(lambda s: s.rolling(50, min_periods=20).mean())
    w["Stock_Above_50"] = w["Prev_Close"] > w["SMA50_T1"]
    w = w.merge(n_df[["date_str", "Nifty_Gap_Pct"]], on="date_str", how="left")
    w = w.dropna(subset=["Prev_Close", "ATR14_Pct", "ADV20_INR", "Gap_Pct"]).copy()
    w["Gap_ATR"] = w["Gap_Pct"] / w["ATR14_Pct"].clip(lower=0.8)
    w["Idio_ATR"] = np.abs(w["Gap_Pct"] - w["Nifty_Gap_Pct"].fillna(0.0)) / w["ATR14_Pct"].clip(lower=0.8)

    lp = w[(w["Gap_ATR"] <= -1.1) & (w["Idio_ATR"] >= 1.0) & (w["Stock_Above_50"].fillna(False))].copy(); lp["Sig_Dir"] = "LONG"
    sp = w[(w["Gap_ATR"] >= 1.1) & (w["Idio_ATR"] >= 1.0) & (w["Stock_Above_50"].fillna(False)) & (w["Ret_5d_Pct"].fillna(0.0) > 6.0)].copy(); sp["Sig_Dir"] = "SHORT"
    pool_3yr = pd.concat([lp, sp], ignore_index=True)

    # 60d 5m candidates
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
            if (not abv50) or mis_lev < 4.0 or prev_c <= 0 or atr_pct < 1.5:
                continue
            bars = [{"minutesIst": int(r.minutes_ist), "o": float(r.Open), "h": float(r.High), "l": float(r.Low), "c": float(r.Close), "v": float(r.Volume or 0.0)} for r in g.itertuples(index=False)]
            if bars[0]["minutesIst"] != 555 or not (PRICE_MIN <= bars[0]["o"] <= PRICE_MAX):
                continue
            gap_pct = (bars[0]["o"] / prev_c - 1.0) * 100.0
            gap_atr = gap_pct / max(0.8, atr_pct)
            idio_atr = abs(gap_pct - ngap) / max(0.8, atr_pct)
            if gap_atr <= -1.1 and idio_atr >= 1.0:
                day_list.append({"dir": "LONG", "gap_atr": gap_atr, "sym": sym, "sec": sec, "bars": bars, "atr": atr_pct, "adv": adv_inr, "mis": mis_lev})
            elif gap_atr >= 1.1 and idio_atr >= 1.0 and ret5 > 6.0:
                day_list.append({"dir": "SHORT", "gap_atr": gap_atr, "sym": sym, "sec": sec, "bars": bars, "atr": atr_pct, "adv": adv_inr, "mis": mis_lev})
        if day_list:
            day_list.sort(key=lambda x: abs(x["gap_atr"]), reverse=True)
            cands_5m[d_str] = day_list

    # 1. ADV >= 20 Cr vs ADV >= 50 Cr
    print("=== 1. ADV >= 20 Cr vs ADV >= 50 Cr ===", flush=True)
    adv_res = {}
    for lbl, adv_min in [("ADV_20CR", 2e8), ("ADV_50CR", 5e8)]:
        td = _run_daily_twoway(pool_3yr, mis_map, adv_min, set(), set())
        sd = _sum_daily(f"3YR_{lbl}", td, all_dates)
        s5 = _run_5m_twoway(cands_5m, adv_min, set(), set())
        adv_res[lbl] = {"daily_3yr": sd, "intraday_60d_5m": s5}
        yr = sd["By_Year"]
        print(f"  {lbl:8s} | 3YR: N={sd['N']:3d} WR={sd['WR']:4.1f}% PF={sd['PF']:4.2f} Net=Rs{sd['Net']:+9.0f} ({yr['2023']['PF']:.2f}/{yr['2024']['PF']:.2f}/{yr['2025']['PF']:.2f}/{yr['2026']['PF']:.2f}) MC95={sd['MC95_DD_Pct']:4.1f}% DSR={sd['DSR']:.3f} | 60d5m: N={s5['N']:2d} WR={s5['WR']:4.1f}% PF={s5['PF']:4.2f} Net=Rs{s5['Net']:+7.0f}", flush=True)

    # 2. EARNINGS vs REGULATORY_SHOCK blackout split (6m causal window >= 2026-06-22 + 60d 5m)
    print("\n=== 2. EARNINGS vs REGULATORY_SHOCK BLACKOUT SPLIT (ADV>=20Cr) ===", flush=True)
    fil_min = "2026-06-22"
    fil_dates = [d for d in all_dates if d >= fil_min]
    pool_6m = pool_3yr[pool_3yr["date_str"] >= fil_min].copy()
    blk_all4 = _build_causal_filings_by_cat(fil_df, all_dates, {"REGULATORY_SHOCK", "BLOCK_OVERHANG", "GUIDANCE_CUT", "EARNINGS"})
    blk_no_earn = _build_causal_filings_by_cat(fil_df, all_dates, {"REGULATORY_SHOCK", "BLOCK_OVERHANG", "GUIDANCE_CUT"})

    blk_specs = [
        ("NO_BLACKOUT", set(), set()),
        ("BLACKOUT_ALL_4", blk_all4, blk_all4),
        ("BLACKOUT_NO_EARN_LONG", blk_no_earn, blk_all4),
        ("BLACKOUT_NO_EARN_BOTH", blk_no_earn, blk_no_earn),
    ]
    blk_res = {}
    for nm, bl, bs in blk_specs:
        td = _run_daily_twoway(pool_6m, mis_map, 2e8, bl, bs)
        sd = _sum_daily(f"6M_{nm}", td, fil_dates)
        s5 = _run_5m_twoway(cands_5m, 2e8, bl, bs)
        blk_res[nm] = {"daily_6m": sd, "intraday_60d_5m": s5}
        print(f"  {nm:22s} | 6M: N={sd['N']:2d} WR={sd['WR']:4.1f}% PF={sd['PF']:4.2f} Net=Rs{sd['Net']:+8.0f} | 60d5m: N={s5['N']:2d} WR={s5['WR']:4.1f}% PF={s5['PF']:4.2f} Net=Rs{s5['Net']:+7.0f}", flush=True)

    out = {
        "generated_ist": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"),
        "adv_comparison": adv_res,
        "blackout_comparison_adv20": blk_res,
    }
    OUT_JSON.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(f"\nSaved {OUT_JSON}", flush=True)


if __name__ == "__main__":
    main()
