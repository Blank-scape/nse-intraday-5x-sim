"""
Phase 5 Step 1: Unconventional NSE Microstructure Edges Lab.

Tests 3 structural hypotheses across Largecap 68 & Mid/Smallcap (321 sweet-spot, MIS>=4x)
with exact Zerodha 2026 MIS 0.00307% fees + ADV_TIERED_BPS slippage:
  1. Beta-Adjusted Sector-Residual Momentum (r_resid = r_stock - beta_20d * r_sector)
  2. Volatility-Compression Expansion (NR7 + 5D_ATR / 20D_ATR < 0.70)
  3. Expiry-Day (Tue Nifty / Thu Sensex) Time-Bucket Profile on 55d 5m archive
"""

from __future__ import annotations

import json
import math
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR / "scripts"))
sys.path.insert(0, str(ROOT_DIR / "scripts" / "research"))

from alpha_tournament import _calc_trade_pnl, load_combined_5m, block_bootstrap_mc95_dd
from intraday_core import is_nse_expiry_day

IST = ZoneInfo("Asia/Kolkata")
CORE_PQ = ROOT_DIR / "data" / "research" / "nse_daily_3yr.parquet"
MS_PQ = ROOT_DIR / "data" / "research" / "nse_midsmall_3yr.parquet"
OUT_JSON = ROOT_DIR / "reports" / "phase5_microstructure_velocity.json"

SECTOR_TO_IDX = {
    "BANK": "^NSEBANK", "FIN": "^CNXFIN", "IT": "^CNXIT", "AUTO": "^CNXAUTO",
    "PHARMA": "^CNXPHARMA", "METAL": "^CNXMETAL", "ENERGY": "^CNXENERGY",
    "FMCG": "^CNXFMCG", "REALTY": "^CNXREALTY",
}


def run_beta_residual_test(core_df: pd.DataFrame) -> Dict[str, Any]:
    """Rolling 20-day causal stock-to-sector beta residual momentum (long bottom/top quintile vs raw)."""
    eq = core_df[(~core_df["symbol"].str.startswith("^")) & (~core_df["Corp_Action_Cliff"])].copy()
    idx = core_df[core_df["symbol"].str.startswith("^")][["date_str", "symbol", "Day_Ret_Pct"]].rename(columns={"Day_Ret_Pct": "Sec_Ret"})
    eq["Idx_Sym"] = eq["sector"].map(SECTOR_TO_IDX).fillna("^NSEI")
    eq = eq.merge(idx.rename(columns={"symbol": "Idx_Sym"}), on=["date_str", "Idx_Sym"], how="left")
    eq = eq.sort_values(["symbol", "date_str"]).reset_index(drop=True)

    # Strict T-1 rolling 20d beta & residual z-score
    rows = []
    for sym, g in eq.groupby("symbol"):
        g = g.copy()
        sr = g["Day_Ret_Pct"].shift(1)
        xr = g["Sec_Ret"].shift(1)
        cov = sr.rolling(20, min_periods=12).cov(xr)
        var = xr.rolling(20, min_periods=12).var()
        beta = (cov / var.replace(0.0, np.nan)).clip(-0.5, 3.0).fillna(1.0)
        resid_t1 = sr - beta * xr
        r_std = resid_t1.rolling(20, min_periods=12).std().replace(0.0, np.nan)
        g["Resid_Z_T1"] = (resid_t1 / r_std).clip(-4.0, 4.0)
        g["Raw_Z_T1"] = (sr / sr.rolling(20, min_periods=12).std().replace(0.0, np.nan)).clip(-4.0, 4.0)
        rows.append(g)
    w = pd.concat(rows, ignore_index=True).dropna(subset=["Resid_Z_T1", "Raw_Z_T1", "Open_To_Close_Pct", "ADV20_INR"])
    # Compare Open-to-Close mean reversion (short extreme +Z, long extreme -Z) vs continuation
    out = {}
    for label, mask_l, mask_s in [
        ("RESID_Z_MEANREV_2.0", w["Resid_Z_T1"] <= -2.0, w["Resid_Z_T1"] >= 2.0),
        ("RESID_Z_CONT_2.0", w["Resid_Z_T1"] >= 2.0, w["Resid_Z_T1"] <= -2.0),
        ("RAW_Z_MEANREV_2.0", w["Raw_Z_T1"] <= -2.0, w["Raw_Z_T1"] >= 2.0),
    ]:
        tl = w[mask_l]
        ts = w[mask_s]
        # Vectorized net pct approx using exact ADV bps
        def _net_arr(df_sub: pd.DataFrame, sign: float) -> np.ndarray:
            adv_cr = df_sub["ADV20_INR"].to_numpy() / 1e7
            bps = np.where(adv_cr >= 500, 2.0, np.where(adv_cr >= 150, 3.5, np.where(adv_cr >= 50, 5.5, 8.0)))
            rt_cost = 0.082 + (bps * 2.52 / 100.0)
            return sign * df_sub["Open_To_Close_Pct"].to_numpy() - rt_cost
        arr = np.concatenate([_net_arr(tl, 1.0), _net_arr(ts, -1.0)])
        gp, gl = float(arr[arr > 0].sum()), float(abs(arr[arr <= 0].sum()))
        out[label] = {
            "N": int(len(arr)),
            "WR": round(100.0 * float((arr > 0).mean()), 1) if len(arr) else 0.0,
            "Avg_Net_Pct": round(float(arr.mean()), 4) if len(arr) else 0.0,
            "PF": round(gp / gl, 2) if gl > 0 else 0.0,
        }
    return out


def run_nr7_squeeze_test(df: pd.DataFrame, label: str) -> Dict[str, Any]:
    """Compare NR7 + ATR5/ATR20 < 0.70 squeeze days vs normal days (range-to-friction ratio & breakout)."""
    w = df[(~df["symbol"].str.startswith("^")) & (~df["Corp_Action_Cliff"])].copy()
    if "Sweet_Spot_Flag" in w.columns:
        w = w[w["Sweet_Spot_Flag"]]
    w = w.sort_values(["symbol", "date_str"]).reset_index(drop=True)
    out_rows = []
    for sym, g in w.groupby("symbol"):
        g = g.copy()
        rng_prev = (g["High"] - g["Low"]).shift(1)
        g["Range_Pct"] = np.where(g["Open"] > 0, (g["High"] - g["Low"]) / g["Open"] * 100.0, 0.0)
        g["NR7"] = rng_prev <= rng_prev.rolling(7, min_periods=7).min()
        tr = (g["High"] - g["Low"]).shift(1)
        atr5 = tr.rolling(5, min_periods=5).mean()
        atr20 = tr.rolling(20, min_periods=15).mean()
        g["ATR_Ratio"] = atr5 / atr20.replace(0.0, np.nan)
        g["Squeeze"] = g["NR7"] & (g["ATR_Ratio"] < 0.70)
        g["Break_Dir"] = np.where(g["Open"] > g["High"].shift(1), 1.0, np.where(g["Open"] < g["Low"].shift(1), -1.0, 0.0))
        out_rows.append(g)
    full = pd.concat(out_rows, ignore_index=True).dropna(subset=["ATR_Ratio", "ADV20_INR", "Open_To_Close_Pct"])
    adv_cr = full["ADV20_INR"].to_numpy() / 1e7
    rt_cost_pct = 0.082 + (np.where(adv_cr >= 500, 2.0, np.where(adv_cr >= 150, 3.5, np.where(adv_cr >= 50, 5.5, 8.0))) * 2.52 / 100.0)
    full["Rng_To_Fric"] = full["Range_Pct"] / rt_cost_pct
    full["Brk_Net_Pct"] = full["Break_Dir"] * full["Open_To_Close_Pct"] - rt_cost_pct

    res = {}
    for flag_lbl, mask in [("SQUEEZE_NR7_ATR70", full["Squeeze"]), ("NORMAL_DAYS", ~full["Squeeze"])]:
        sub = full[mask]
        brk = sub[sub["Break_Dir"] != 0]
        ba = brk["Brk_Net_Pct"].to_numpy() if len(brk) else np.array([0.0])
        gp, gl = float(ba[ba > 0].sum()), float(abs(ba[ba <= 0].sum()))
        res[flag_lbl] = {
            "N_days": int(len(sub)),
            "Avg_Range_Pct": round(float(sub["Range_Pct"].mean()), 3),
            "Avg_Range_To_Fric": round(float(sub["Rng_To_Fric"].mean()), 2),
            "Pct_GT_12x_Fric": round(100.0 * float((sub["Rng_To_Fric"] >= 12.0).mean()), 1),
            "OpenBreak_N": int(len(brk)),
            "OpenBreak_WR": round(100.0 * float((ba > 0).mean()), 1) if len(brk) else 0.0,
            "OpenBreak_AvgPct": round(float(ba.mean()), 4) if len(brk) else 0.0,
            "OpenBreak_PF": round(gp / gl, 2) if gl > 0 else 0.0,
        }
    return {"universe": label, **res}


def run_expiry_time_bucket_profile() -> Dict[str, Any]:
    """Compare 09:25-10:30, 10:30-13:15, 13:15-15:10 Nifty volatility & efficiency on expiry vs non-expiry days."""
    bars_map, dates, _ = load_combined_5m()
    nifty = bars_map.get("^NSEI", {})
    buckets = {"09:25-10:30": (565, 630), "10:30-13:15": (630, 795), "13:15-15:10": (795, 910)}
    acc = {"EXPIRY": {k: [] for k in buckets}, "NORMAL": {k: [] for k in buckets}}
    for d in dates:
        bars = nifty.get(d, [])
        if len(bars) < 30:
            continue
        exp = is_nse_expiry_day(d)
        grp_key = "EXPIRY" if exp != "NONE" else "NORMAL"
        for bname, (lo_m, hi_m) in buckets.items():
            sb = [b for b in bars if lo_m <= b["minutesIst"] < hi_m]
            if len(sb) >= 3:
                o, c = sb[0]["o"], sb[-1]["c"]
                hi, lo = max(x["h"] for x in sb), min(x["l"] for x in sb)
                rng_pct = ((hi - lo) / o) * 100.0 if o > 0 else 0.0
                eff = abs(c - o) / max(0.5, hi - lo)
                acc[grp_key][bname].append((rng_pct, eff))
    out = {}
    for gk in ("EXPIRY", "NORMAL"):
        out[gk] = {}
        for bname in buckets:
            vals = acc[gk][bname]
            out[gk][bname] = {
                "N_days": len(vals),
                "Avg_Range_Pct": round(float(np.mean([v[0] for v in vals])), 3) if vals else 0.0,
                "Avg_Dir_Eff": round(float(np.mean([v[1] for v in vals])), 3) if vals else 0.0,
            }
    return out


def main() -> None:
    print("Running Phase 5 Step 1: NSE Microstructure Lab...")
    core_df = pd.read_parquet(CORE_PQ)
    ms_df = pd.read_parquet(MS_PQ) if MS_PQ.exists() else pd.DataFrame()

    beta_res = run_beta_residual_test(core_df)
    print("  Beta-Adjusted Residual:", beta_res)

    nr7_core = run_nr7_squeeze_test(core_df, "LARGECAP_68")
    nr7_ms = run_nr7_squeeze_test(ms_df, "MIDSMALL_SWEETSPOT") if not ms_df.empty else {}
    print("  NR7 Core:", nr7_core["SQUEEZE_NR7_ATR70"], "vs", nr7_core["NORMAL_DAYS"])
    if nr7_ms:
        print("  NR7 MidSmall:", nr7_ms["SQUEEZE_NR7_ATR70"], "vs", nr7_ms["NORMAL_DAYS"])

    exp_prof = run_expiry_time_bucket_profile()
    print("  Expiry Profile:", exp_prof)

    payload = {
        "generated_ist": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"),
        "beta_residual": beta_res,
        "nr7_squeeze_core": nr7_core,
        "nr7_squeeze_midsmall": nr7_ms,
        "expiry_time_profile": exp_prof,
    }
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"Saved microstructure results -> {OUT_JSON}")


if __name__ == "__main__":
    main()
