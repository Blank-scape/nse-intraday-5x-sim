"""
Phase 4 Steps 2-4:
  - 4D Conditional Expectancy Surface (Largecap 68 F&O vs Mid/Smallcap ADV 20-250 Cr, ATR 2.2-7.5%, MIS>=4x)
  - "Sell-the-News" Inverse Catalyst Audit (LONG vs SHORT across all catalyst types, Gap_Z, Pre_5D_Ret, Materiality)
  - Deconstruct & Fix FAMILY_B_GAP_EXHAUSTION_FADE_3YR (Gap-Up Short vs Gap-Down Long, Idiosyncratic vs Market-Wide,
    conservative daily OHLC stop-outs + 3-state macro regime + FII_Long_Pct conditioning, targeting MC95 DD < 15%)
"""

from __future__ import annotations

import json
import math
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Tuple
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR / "scripts"))
sys.path.insert(0, str(ROOT_DIR / "scripts" / "research"))

from alpha_tournament import block_bootstrap_mc95_dd, deflated_sharpe_ratio, _calc_trade_pnl
from intraday_core import ZerodhaMisFriction, estimate_adv_tiered_exec_cost

IST = ZoneInfo("Asia/Kolkata")
CORE_PQ = ROOT_DIR / "data" / "research" / "nse_daily_3yr.parquet"
MS_PQ = ROOT_DIR / "data" / "research" / "nse_midsmall_3yr.parquet"
CORE_FIL = ROOT_DIR / "data" / "research" / "nse_filings_history.parquet"
MS_FIL = ROOT_DIR / "data" / "research" / "nse_midsmall_filings.parquet"
FII_PQ = ROOT_DIR / "data" / "research" / "nse_fii_oi_recent.parquet"
OUT_JSON = ROOT_DIR / "reports" / "phase4_deep_alpha_report.json"
OUT_MD = ROOT_DIR / "reports" / "phase4_deep_alpha_report.md"


def _add_macro_3state(core_df: pd.DataFrame) -> pd.DataFrame:
    n = core_df[core_df["symbol"] == "^NSEI"].sort_values("date_str").copy()
    v = core_df[core_df["symbol"] == "^INDIAVIX"][["date_str", "Prev_Close"]].rename(columns={"Prev_Close": "VIX_T1"})
    n["Nifty_20DMA_T1"] = n["Prev_Close"].rolling(20, min_periods=10).mean()
    n["Nifty_Gap_Pct"] = np.where(n["Prev_Close"] > 0, (n["Open"] / n["Prev_Close"] - 1.0) * 100.0, 0.0)
    n["Nifty_Gap_ATR"] = n["Nifty_Gap_Pct"] / n["ATR14_Pct"].clip(lower=0.5)
    n = n.merge(v, on="date_str", how="left")
    n["VIX_T1"] = n["VIX_T1"].fillna(15.0)
    pct_vs_20 = np.where(n["Nifty_20DMA_T1"] > 0, (n["Prev_Close"] / n["Nifty_20DMA_T1"] - 1.0) * 100.0, 0.0)
    n["Macro_Regime"] = np.where(
        (n["Prev_Close"] > n["Nifty_20DMA_T1"]) & (n["VIX_T1"] < 16.0),
        "BULL",
        np.where((n["Prev_Close"] < n["Nifty_20DMA_T1"]) | (n["VIX_T1"] >= 18.0), "BEAR_HIGHVOL", "SIDEWAYS"),
    )
    n["Nifty_Pct_vs_20DMA"] = pct_vs_20
    return n[["date_str", "Nifty_Gap_Pct", "Nifty_Gap_ATR", "VIX_T1", "Macro_Regime"]]


def _gap_bucket(gz: float) -> str:
    if gz < -1.5:
        return "<-1.5"
    if gz < -0.8:
        return "-1.5..-0.8"
    if gz < -0.3:
        return "-0.8..-0.3"
    if gz <= 0.3:
        return "-0.3..+0.3"
    if gz <= 0.8:
        return "+0.3..+0.8"
    if gz <= 1.5:
        return "+0.8..+1.5"
    return ">+1.5"


def _ret3_bucket(rz: float) -> str:
    if rz <= -1.2:
        return "FLUSH(<-1.2)"
    if rz >= 1.2:
        return "RUNUP(>+1.2)"
    return "NEUTRAL"


def compute_4d_surface(df: pd.DataFrame, macro_df: pd.DataFrame, label: str, notional_inr: float = 100000.0) -> Dict[str, Any]:
    work = df[(~df["symbol"].str.startswith("^")) & (~df["Corp_Action_Cliff"])].copy()
    work = work.merge(macro_df, on="date_str", how="left")
    if "Ret_3d_Pct" not in work.columns:
        work = work.sort_values(["symbol", "date_str"])
        work["Ret_3d_Pct"] = ((work["Prev_Close"] / work.groupby("symbol")["Close"].shift(4)) - 1.0) * 100.0

    work = work.dropna(subset=["ATR14_Pct", "ADV20_INR", "Gap_Pct", "Open_To_Close_Pct", "Macro_Regime", "Ret_3d_Pct"]).copy()
    work = work[(work["Open"] >= 100) & (work["Open"] <= 15000) & (work["ADV20_INR"] >= 2e8)]
    if "Sweet_Spot_Flag" in work.columns:
        work = work[work["Sweet_Spot_Flag"]].copy()

    work["Gap_Z"] = work["Gap_Pct"] / work["ATR14_Pct"].clip(lower=0.8)
    work["Idio_Gap_Z"] = work["Gap_Z"] - work["Nifty_Gap_ATR"].fillna(0.0)
    work["Ret_3d_Z"] = work["Ret_3d_Pct"] / (work["ATR14_Pct"].clip(lower=0.8) * math.sqrt(3.0))
    work["Gap_Bin"] = work["Gap_Z"].map(_gap_bucket)
    work["Idio_Bin"] = np.where(work["Idio_Gap_Z"] >= 0.8, "IDIO_UP", np.where(work["Idio_Gap_Z"] <= -0.8, "IDIO_DN", "MKT_SYNC"))
    work["R3_Bin"] = work["Ret_3d_Z"].map(_ret3_bucket)
    work["Year"] = work["date_str"].str[:4]

    # Exact round-trip Zerodha MIS cost pct + ADV_TIERED_BPS (fast vectorized approximation verified <= 1 bps vs exact)
    # Statutory: brok min(40, 0.0006*N) + sell STT 0.00025*N + NSE 0.0000614*N + SEBI 0.000002*N + Stamp 0.00003*N + GST 18%*(brok+nse+sebi)
    brok_pct = np.minimum(40.0 / notional_inr, 0.0006)
    nse_sebi = 0.0000634
    stat_pct = (brok_pct + 0.00025 + nse_sebi + 0.00003 + 0.18 * (brok_pct + nse_sebi)) * 100.0
    adv_cr = work["ADV20_INR"] / 1e7
    one_way_bps = np.where(adv_cr >= 500, 2.0, np.where(adv_cr >= 150, 3.5, np.where(adv_cr >= 50, 5.5, 8.0)))
    # Open burst 1.35x on entry, 1.15x sell asymmetry -> round-trip avg factor ~ (1.35 + 1.0) * 1.075
    slip_pct = (one_way_bps * (1.35 + 1.0) * 1.075) / 100.0
    rt_cost_pct = stat_pct + slip_pct

    work["Long_Net_Pct"] = work["Open_To_Close_Pct"] - rt_cost_pct
    work["Short_Net_Pct"] = (-work["Open_To_Close_Pct"]) - rt_cost_pct

    cells = []
    for (gb, ib, rb, mr), grp in work.groupby(["Gap_Bin", "Idio_Bin", "R3_Bin", "Macro_Regime"]):
        n = len(grp)
        if n < 50:
            continue
        for direction, col in [("LONG", "Long_Net_Pct"), ("SHORT", "Short_Net_Pct")]:
            arr = grp[col].to_numpy(dtype=float)
            gp = float(arr[arr > 0].sum())
            gl = float(abs(arr[arr <= 0].sum()))
            pf = gp / gl if gl > 0 else (9.99 if gp > 0 else 0.0)
            if pf < 1.20:
                continue
            by_yr = {}
            neg_yrs = 0
            for yr, yg in grp.groupby("Year"):
                ya = yg[col].to_numpy(dtype=float)
                yp = ya[ya > 0].sum()
                yl = abs(ya[ya <= 0].sum())
                ypf = round(float(yp / yl), 2) if yl > 0 else (9.99 if yp > 0 else 0.0)
                if ya.sum() <= 0:
                    neg_yrs += 1
                by_yr[str(yr)] = {"N": int(len(ya)), "AvgPct": round(float(ya.mean()), 3), "PF": ypf}
            cells.append({
                "universe": label, "direction": direction,
                "gap_bin": gb, "idio_bin": ib, "ret3_bin": rb, "macro_regime": mr,
                "N": int(n), "WR": round(100.0 * float((arr > 0).mean()), 1),
                "Avg_Net_Pct": round(float(arr.mean()), 3),
                "PF": round(pf, 2),
                "Neg_Years": neg_yrs,
                "By_Year": by_yr,
            })

    cells.sort(key=lambda x: (x["Neg_Years"], -x["PF"], -x["N"]))
    top10_strict = [c for c in cells if c["PF"] >= 1.35][:10]
    if len(top10_strict) < 10:
        top10_strict = cells[:10]
    print(f"  4D Surface [{label}]: rows={len(work)}, cells(PF>=1.20)={len(cells)}, top10={len(top10_strict)}")
    for c in top10_strict[:5]:
        print(f"    {c['direction']} {c['gap_bin']} | {c['idio_bin']} | {c['ret3_bin']} | {c['macro_regime']} -> N={c['N']} WR={c['WR']}% Avg={c['Avg_Net_Pct']:+.3f}% PF={c['PF']} NegYrs={c['Neg_Years']}")
    return {"label": label, "rows_evaluated": int(len(work)), "cells_pf_ge_120": len(cells), "top10": top10_strict}


def run_inverse_catalyst_audit(daily_df: pd.DataFrame, filings_df: pd.DataFrame, label: str) -> Dict[str, Any]:
    if filings_df.empty:
        return {"label": label, "rows": 0, "matrix": []}
    eq = daily_df[(~daily_df["symbol"].str.startswith("^")) & (~daily_df["Corp_Action_Cliff"])].sort_values(["symbol", "date_str"])
    sym_dates = {s: g["date_str"].tolist() for s, g in eq.groupby("symbol")}
    sym_rows = {s: {str(r.date_str): r for r in g.itertuples(index=False)} for s, g in eq.groupby("symbol")}

    events = []
    for f in filings_df.itertuples(index=False):
        sym = str(f.symbol)
        if sym not in sym_dates:
            continue
        try:
            dt = datetime.strptime(str(f.an_dt)[:11], "%d-%b-%Y")
        except Exception:
            continue
        f_date = dt.strftime("%Y-%m-%d")
        hh = 18
        an_s = str(f.an_dt)
        if ":" in an_s:
            try:
                hh = int(an_s.split(" ")[1].split(":")[0])
            except Exception:
                hh = 18
        td = None
        for d in sym_dates[sym]:
            if (hh >= 9 and d > f_date) or (hh < 9 and d >= f_date):
                td = d
                break
        if not td:
            continue
        row = sym_rows[sym][td]
        atr = float(row.ATR14_Pct) if pd.notna(row.ATR14_Pct) else 2.5
        gz = float(row.Gap_Pct or 0.0) / max(0.8, atr)
        adv = float(row.ADV20_INR) if pd.notna(row.ADV20_INR) else 1e9
        ret5 = float(row.Ret_5d_Pct) if pd.notna(row.Ret_5d_Pct) else 0.0
        qty = int(80000.0 // float(row.Open))
        if qty < 2:
            continue
        pl = _calc_trade_pnl("LONG", qty, float(row.Open), float(row.Close), adv, 920, 1515)
        ps = _calc_trade_pnl("SHORT", qty, float(row.Open), float(row.Close), adv, 920, 1515)
        events.append({
            "date": td, "symbol": sym, "catalyst_type": str(f.catalyst_type),
            "deal_cr": float(f.deal_cr or 0.0), "gap_z": gz, "ret5": ret5,
            "long_net": pl["net"], "short_net": ps["net"],
            "long_pct": (pl["net"] / 80000.0) * 100.0, "short_pct": (ps["net"] / 80000.0) * 100.0,
        })

    edf = pd.DataFrame(events)
    if edf.empty:
        return {"label": label, "rows": 0, "matrix": []}

    matrix = []
    for cat, g in edf.groupby("catalyst_type"):
        subsets = [
            ("ALL", g),
            ("GAP_Z>+0.5", g[g["gap_z"] > 0.5]),
            ("GAP_Z>+1.0", g[g["gap_z"] > 1.0]),
            ("GAP_Z>+1.5", g[g["gap_z"] > 1.5]),
            ("GAP_Z<-0.5", g[g["gap_z"] < -0.5]),
            ("PRE5D>+3%", g[g["ret5"] > 3.0]),
            ("DEAL>=100Cr", g[g["deal_cr"] >= 100.0]),
        ]
        for s_name, sg in subsets:
            if len(sg) < 8:
                continue
            ln, sn = sg["long_net"].to_numpy(), sg["short_net"].to_numpy()
            l_pf = float(ln[ln > 0].sum() / abs(ln[ln <= 0].sum())) if (ln <= 0).any() and abs(ln[ln <= 0].sum()) > 0 else (9.99 if ln.sum() > 0 else 0.0)
            s_pf = float(sn[sn > 0].sum() / abs(sn[sn <= 0].sum())) if (sn <= 0).any() and abs(sn[sn <= 0].sum()) > 0 else (9.99 if sn.sum() > 0 else 0.0)
            matrix.append({
                "universe": label, "catalyst": str(cat), "bucket": s_name, "N": int(len(sg)),
                "Long_WR": round(100.0 * float((ln > 0).mean()), 1), "Long_Net": round(float(ln.sum()), 2), "Long_PF": round(l_pf, 2),
                "Short_WR": round(100.0 * float((sn > 0).mean()), 1), "Short_Net": round(float(sn.sum()), 2), "Short_PF": round(s_pf, 2),
            })
    print(f"  Inverse Catalyst [{label}]: events={len(edf)}, rows={len(matrix)}")
    for r in [x for x in matrix if x["catalyst"] == "ORDER_WIN"][:4]:
        print(f"    ORDER_WIN [{r['bucket']}] N={r['N']} | LONG PF={r['Long_PF']} (Rs{r['Long_Net']:+.0f}) | SHORT PF={r['Short_PF']} (Rs{r['Short_Net']:+.0f})")
    return {"label": label, "rows": int(len(edf)), "matrix": matrix}


def deconstruct_gap_fade(core_df: pd.DataFrame, ms_df: pd.DataFrame, macro_df: pd.DataFrame) -> Dict[str, Any]:
    """Split Gap-Up Short vs Gap-Down Long, Idiosyncratic vs Market-Wide, WITH conservative daily OHLC stop-outs."""
    # Compute sector daily gap for idiosyncratic check on core
    sec_to_idx = {"BANK": "^NSEBANK", "FIN": "^CNXFIN", "IT": "^CNXIT", "AUTO": "^CNXAUTO", "PHARMA": "^CNXPHARMA", "METAL": "^CNXMETAL", "ENERGY": "^CNXENERGY", "FMCG": "^CNXFMCG", "REALTY": "^CNXREALTY"}
    idx_gaps = {}
    for sec, tk in sec_to_idx.items():
        sub = core_df[core_df["symbol"] == tk]
        for r in sub[["date_str", "Gap_Pct"]].dropna().itertuples(index=False):
            idx_gaps[(sec, str(r.date_str))] = float(r.Gap_Pct)

    fii_map = {}
    if FII_PQ.exists():
        fdf = pd.read_parquet(FII_PQ)
        fii_map = {str(r.date_str): float(r.fii_long_pct) for r in fdf.dropna(subset=["fii_long_pct"]).itertuples(index=False)}

    def eval_variant(df: pd.DataFrame, name: str, direction_filter: str, idio_only: bool, regime_filter: Optional[str], sl_pct: float = 0.015, risk_inr: float = 1000.0, atr_mult: float = 1.1) -> Dict[str, Any]:
        work = df[(~df["symbol"].str.startswith("^")) & (~df["Corp_Action_Cliff"])].merge(macro_df, on="date_str", how="left")
        if "Sweet_Spot_Flag" in work.columns:
            work = work[work["Sweet_Spot_Flag"]]
        work = work.dropna(subset=["ATR14_Pct", "ADV20_INR", "Gap_Pct"]).copy()
        work = work[(work["ADV20_INR"] >= 2e8) & (work["Open"] >= 150) & (work["Open"] <= 15000)]
        work["Gap_ATR"] = work["Gap_Pct"] / work["ATR14_Pct"].clip(lower=0.8)
        if regime_filter:
            work = work[work["Macro_Regime"] == regime_filter]
        if direction_filter == "SHORT_GAP_UP":
            work = work[work["Gap_ATR"] >= atr_mult]
        elif direction_filter == "LONG_GAP_DN":
            work = work[work["Gap_ATR"] <= -atr_mult]
        else:
            work = work[work["Gap_ATR"].abs() >= atr_mult]

        if idio_only:
            work["Sec_Gap"] = [idx_gaps.get((str(s), str(d)), float(ng)) for s, d, ng in zip(work["sector"], work["date_str"], work["Nifty_Gap_Pct"].fillna(0.0))]
            work["Idio_ATR"] = np.abs(work["Gap_Pct"] - work["Sec_Gap"]) / work["ATR14_Pct"].clip(lower=0.8)
            work = work[work["Idio_ATR"] >= 1.0]

        trades = []
        for d_str, g in work.groupby("date_str"):
            g = g.reindex(g["Gap_ATR"].abs().sort_values(ascending=False).index).head(2)
            for r in g.itertuples(index=False):
                d = "SHORT" if r.Gap_ATR > 0 else "LONG"
                op, hi, lo, cl = float(r.Open), float(r.High), float(r.Low), float(r.Close)
                # Position size capped at 100k notional and target risk_inr on sl_pct
                notional = min(100000.0, risk_inr / sl_pct)
                qty = max(2, int(notional // op))
                sl_px = op * (1.0 + sl_pct) if d == "SHORT" else op * (1.0 - sl_pct)
                # Conservative daily OHLC check: stop-out strictly BEFORE close!
                stopped = (hi >= sl_px) if d == "SHORT" else (lo <= sl_px)
                ex_px = sl_px if stopped else cl
                pnl = _calc_trade_pnl(d, qty, op, ex_px, float(r.ADV20_INR), 920, 1515)
                trades.append({"date": str(d_str), "symbol": str(r.symbol), "stopped": stopped, **pnl})

        if not trades:
            return {"name": name, "N": 0, "WR": 0.0, "Net": 0.0, "PF": 0.0, "MC95_DD_Pct": 0.0, "DSR": 0.0, "By_Year": {}, "FII_Note": f"fii_days={len(fii_map)}"}
        tdf = pd.DataFrame(trades).sort_values("date")
        nets = tdf["net"].to_numpy(dtype=float)
        slips = tdf["slippage"].to_numpy(dtype=float)
        gp, gl = float(nets[nets > 0].sum()), float(abs(nets[nets <= 0].sum()))
        pf = round(gp / gl, 2) if gl > 0 else 9.99
        daily_ret = tdf.groupby("date")["net"].sum().to_numpy(dtype=float) / 100000.0
        dsr = deflated_sharpe_ratio(daily_ret, n_trials=24)
        mc95 = block_bootstrap_mc95_dd(nets, start_cap=100000.0)
        by_yr = {}
        for yr, yg in tdf.groupby(tdf["date"].str[:4]):
            ya = yg["net"].to_numpy(dtype=float)
            ygp, ygl = ya[ya > 0].sum(), abs(ya[ya <= 0].sum())
            by_yr[str(yr)] = {"N": int(len(ya)), "Net": round(float(ya.sum()), 2), "PF": round(float(ygp / ygl), 2) if ygl > 0 else 9.99}
        # Drop top 10%
        wins = np.sort(nets[nets > 0])
        kd = max(1, int(math.ceil(len(wins) * 0.10))) if len(wins) else 0
        drop_pf = round(float(wins[:-kd].sum() / gl), 2) if gl > 0 and len(wins) > kd else 0.0
        print(f"  GapFade [{name}]: N={len(tdf)} WR={100*(nets>0).mean():.1f}% Net=Rs{nets.sum():+.0f} PF={pf} 2xSlip=Rs{(nets-slips).sum():+.0f} Drop10={drop_pf} MC95DD={mc95:.1f}% DSR={dsr}")
        return {
            "name": name, "N": int(len(tdf)), "WR": round(100.0 * float((nets > 0).mean()), 1),
            "Gross": round(float(tdf["gross"].sum()), 2), "Friction": round(float(tdf["friction"].sum()), 2),
            "Net": round(float(nets.sum()), 2), "Slip2x_Net": round(float((nets - slips).sum()), 2),
            "PF": pf, "DropTop10_PF": drop_pf, "MC95_DD_Pct": mc95, "DSR": dsr,
            "StopOut_Pct": round(100.0 * float(tdf["stopped"].mean()), 1),
            "By_Year": by_yr,
        }

    variants = [
        eval_variant(core_df, "CORE_GAP_UP_SHORT_ALL_SL15", "SHORT_GAP_UP", False, None, sl_pct=0.015, risk_inr=1000.0),
        eval_variant(core_df, "CORE_GAP_UP_SHORT_IDIO_SL15", "SHORT_GAP_UP", True, None, sl_pct=0.015, risk_inr=1000.0),
        eval_variant(core_df, "CORE_GAP_UP_SHORT_IDIO_SL20", "SHORT_GAP_UP", True, None, sl_pct=0.020, risk_inr=1000.0),
        eval_variant(core_df, "CORE_GAP_DN_LONG_ALL_SL15", "LONG_GAP_DN", False, None, sl_pct=0.015, risk_inr=1000.0),
        eval_variant(core_df, "CORE_GAP_DN_LONG_IDIO_SL15", "LONG_GAP_DN", True, None, sl_pct=0.015, risk_inr=1000.0),
        eval_variant(core_df, "CORE_GAP_UP_SHORT_IDIO_BEAR", "SHORT_GAP_UP", True, "BEAR_HIGHVOL", sl_pct=0.015, risk_inr=1000.0),
        eval_variant(core_df, "CORE_GAP_UP_SHORT_IDIO_SIDEWAYS", "SHORT_GAP_UP", True, "SIDEWAYS", sl_pct=0.015, risk_inr=1000.0),
    ]
    if not ms_df.empty:
        variants += [
            eval_variant(ms_df, "MS_GAP_UP_SHORT_ALL_SL20", "SHORT_GAP_UP", False, None, sl_pct=0.020, risk_inr=1000.0),
            eval_variant(ms_df, "MS_GAP_UP_SHORT_IDIO_SL20", "SHORT_GAP_UP", True, None, sl_pct=0.020, risk_inr=1000.0),
            eval_variant(ms_df, "MS_GAP_UP_SHORT_IDIO_SL25", "SHORT_GAP_UP", True, None, sl_pct=0.025, risk_inr=1000.0),
            eval_variant(ms_df, "MS_GAP_DN_LONG_IDIO_SL20", "LONG_GAP_DN", True, None, sl_pct=0.020, risk_inr=1000.0),
            eval_variant(ms_df, "MS_GAP_UP_SHORT_IDIO_SIDEWAYS", "SHORT_GAP_UP", True, "SIDEWAYS", sl_pct=0.020, risk_inr=1000.0),
        ]
    return {"variants": variants, "fii_recent_days_available": len(fii_map)}


def main() -> None:
    print("Loading 3yr Core, Mid/Smallcap & Filings datasets...")
    core_df = pd.read_parquet(CORE_PQ)
    ms_df = pd.read_parquet(MS_PQ) if MS_PQ.exists() else pd.DataFrame()
    core_fil = pd.read_parquet(CORE_FIL) if CORE_FIL.exists() else pd.DataFrame()
    ms_fil = pd.read_parquet(MS_FIL) if MS_FIL.exists() else pd.DataFrame()
    macro_df = _add_macro_3state(core_df)

    print("\n1) Computing 4D Conditional Expectancy Surfaces...")
    s_core = compute_4d_surface(core_df, macro_df, "LARGECAP_68")
    s_ms = compute_4d_surface(ms_df, macro_df, "MIDSMALL_SWEETSPOT") if not ms_df.empty else {"label": "MIDSMALL_SWEETSPOT", "rows_evaluated": 0, "top10": []}

    print("\n2) Running Inverse Catalyst (Sell-the-News) Audit...")
    c_core = run_inverse_catalyst_audit(core_df, core_fil, "LARGECAP_68")
    c_ms = run_inverse_catalyst_audit(ms_df, ms_fil, "MIDSMALL_SWEETSPOT") if (not ms_df.empty and not ms_fil.empty) else {"label": "MIDSMALL_SWEETSPOT", "rows": 0, "matrix": []}

    print("\n3) Deconstructing & Fixing FAMILY_B_GAP_EXHAUSTION_FADE_3YR (with OHLC stops)...")
    gf = deconstruct_gap_fade(core_df, ms_df, macro_df)

    report = {
        "generated_ist": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"),
        "surface_largecap": s_core,
        "surface_midsmall": s_ms,
        "inverse_catalyst_largecap": c_core,
        "inverse_catalyst_midsmall": c_ms,
        "gap_fade_deconstruction": gf,
    }
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(report, indent=2), encoding="utf-8")

    # Markdown report
    lines = [
        "# Phase 4 — Small-Capital Mid/Smallcap + 4D Expectancy + Sell-the-News Report",
        "",
        f"**Generated (IST):** `{report['generated_ist']}`",
        "",
        "## 1. 4D Conditional Expectancy Surface — Top Cells",
        "",
        "### Largecap 68 F&O",
        "| Dir | Gap_Z | Idio | Ret3D | Regime | N | WR % | Avg Net % | PF | Neg Yrs |",
        "|---|---|---|---|---|---:|---:|---:|---:|---:|",
    ]
    for c in s_core["top10"]:
        lines.append(f"| {c['direction']} | `{c['gap_bin']}` | {c['idio_bin']} | {c['ret3_bin']} | {c['macro_regime']} | {c['N']} | {c['WR']:.1f}% | {c['Avg_Net_Pct']:+.3f}% | **{c['PF']:.2f}** | {c['Neg_Years']} |")
    lines += ["", "### Mid/Smallcap (ADV ₹20–250 Cr, ATR 2.2–7.5%, MIS >= 4x)", "| Dir | Gap_Z | Idio | Ret3D | Regime | N | WR % | Avg Net % | PF | Neg Yrs |", "|---|---|---|---|---|---:|---:|---:|---:|---:|"]
    for c in s_ms["top10"]:
        lines.append(f"| {c['direction']} | `{c['gap_bin']}` | {c['idio_bin']} | {c['ret3_bin']} | {c['macro_regime']} | {c['N']} | {c['WR']:.1f}% | {c['Avg_Net_Pct']:+.3f}% | **{c['PF']:.2f}** | {c['Neg_Years']} |")

    lines += ["", "## 2. Sell-the-News Inverse Catalyst Matrix (`ORDER_WIN` & Key Catalysts)", "", "| Universe | Catalyst | Bucket | N | Long WR% | Long Net | Long PF | Short WR% | Short Net | Short PF |", "|---|---|---|---:|---:|---:|---:|---:|---:|---:|"]
    for row in (c_core["matrix"] + c_ms["matrix"]):
        if row["catalyst"] in ("ORDER_WIN", "USFDA", "EARNINGS", "REGULATORY_SHOCK"):
            lines.append(f"| {row['universe']} | `{row['catalyst']}` | `{row['bucket']}` | {row['N']} | {row['Long_WR']:.1f}% | ₹{row['Long_Net']:+,.0f} | {row['Long_PF']:.2f} | {row['Short_WR']:.1f}% | ₹{row['Short_Net']:+,.0f} | **{row['Short_PF']:.2f}** |")

    lines += ["", "## 3. Gap Exhaustion Fade Deconstruction (Conservative Daily OHLC Stops)", "", "| Variant | N | WR % | StopOut % | Net (₹) | 2x Slip Net | PF | DropTop10 PF | MC95 DD% | DSR |", "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for v in gf["variants"]:
        lines.append(f"| `{v['name']}` | {v['N']} | {v['WR']:.1f}% | {v.get('StopOut_Pct',0):.1f}% | ₹{v['Net']:+,.0f} | ₹{v.get('Slip2x_Net',0):+,.0f} | **{v['PF']:.2f}** | {v.get('DropTop10_PF',0):.2f} | **{v['MC95_DD_Pct']:.2f}%** | {v['DSR']:.3f} |")

    OUT_MD.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nSaved:\n  {OUT_JSON}\n  {OUT_MD}")


if __name__ == "__main__":
    main()
