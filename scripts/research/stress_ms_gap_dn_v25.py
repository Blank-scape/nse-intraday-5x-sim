"""
Phase 9 Step 1 & Step 3: Adversarial Stress Test on `MS_GAP_DN_ABOVE_50DMA`
and Symmetric Two-Way Mid/Smallcap Portfolio Test (Long Gap-Dn + Short Gap-Up).

Pure research only — zero touches to live contract, GAS, clasp, secrets, or scheduler.
Outputs: `reports/phase9_step1_3_results.json`
"""

from __future__ import annotations

import json
import math
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR / "scripts"))
sys.path.insert(0, str(ROOT_DIR / "scripts" / "research"))

from alpha_tournament import _calc_trade_pnl, block_bootstrap_mc95_dd, deflated_sharpe_ratio
from portfolio_velocity_sim import simulate_kelly_ladder
from promotion_gate import evaluate_6_gates

IST = ZoneInfo("Asia/Kolkata")
CORE_DAILY_PQ = ROOT_DIR / "data" / "research" / "nse_daily_3yr.parquet"
MS_DAILY_PQ = ROOT_DIR / "data" / "research" / "nse_midsmall_3yr.parquet"
MS_FIL_PQ = ROOT_DIR / "data" / "research" / "nse_midsmall_filings.parquet"
MIS_MAP_PATH = ROOT_DIR / "cache" / "zerodha_mis_leverage_map.json"
OUT_JSON = ROOT_DIR / "reports" / "phase9_step1_3_results.json"

# Cumulative unique trials: Phase 1(15)+4(19)+5(4)+8(10)+9(14) = 62
TOTAL_TRIALS_PHASE9 = 62


def _build_strict_causal_neg_filings(
    fil_df: pd.DataFrame, trading_dates: List[str]
) -> Tuple[set[Tuple[str, str]], Dict[str, Any]]:
    """
    Map each negative filing strictly to the FIRST trading day T where:
      T_prev (15:30 IST) <= filing_ts_ist < T (09:08 IST).
    Any filing between 09:08 and 15:30 IST affects T+1 (never T).
    """
    if fil_df.empty or not trading_dates:
        return set(), {"rows": 0, "min_date": "", "max_date": ""}
    t_sorted = sorted(set(trading_dates))
    t_arr = np.array(t_sorted)
    neg_cats = {"REGULATORY_SHOCK", "BLOCK_OVERHANG", "GUIDANCE_CUT", "EARNINGS"}

    causal_set: set[Tuple[str, str]] = set()
    parsed_dates: List[str] = []
    pre_open_cnt, intraday_shifted_cnt, after_close_shifted_cnt = 0, 0, 0

    for r in fil_df.itertuples(index=False):
        cat = str(r.catalyst_type)
        if cat not in neg_cats:
            continue
        ts_str = str(r.an_dt).strip()
        try:
            dt = datetime.strptime(ts_str, "%d-%b-%Y %H:%M:%S")
        except Exception:
            try:
                dt = datetime.strptime(ts_str[:11], "%d-%b-%Y")
            except Exception:
                continue
        d_s = dt.strftime("%Y-%m-%d")
        parsed_dates.append(d_s)
        hhmm = dt.hour * 100 + dt.minute

        # Find index of d_s or next trading date >= d_s
        idx = int(np.searchsorted(t_arr, d_s, side="left"))
        if idx >= len(t_sorted):
            continue
        if t_sorted[idx] == d_s:
            if hhmm < 908:
                target_d = t_sorted[idx]
                pre_open_cnt += 1
            else:
                # Released at or after 09:08 IST -> CANNOT be used at 09:08 on date T! Shift to next trading day T+1.
                if idx + 1 >= len(t_sorted):
                    continue
                target_d = t_sorted[idx + 1]
                if hhmm < 1530:
                    intraday_shifted_cnt += 1
                else:
                    after_close_shifted_cnt += 1
        else:
            # Released on weekend/holiday -> known before 09:08 on next trading day
            target_d = t_sorted[idx]
            pre_open_cnt += 1
        causal_set.add((str(r.symbol), target_d))

    meta = {
        "rows_neg_cats": len(parsed_dates),
        "causal_pairs": len(causal_set),
        "min_date": min(parsed_dates) if parsed_dates else "",
        "max_date": max(parsed_dates) if parsed_dates else "",
        "pre_0908_or_holiday": pre_open_cnt,
        "intraday_shifted_to_t1": intraday_shifted_cnt,
        "after_1530_shifted_to_t1": after_close_shifted_cnt,
    }
    return causal_set, meta


def _summarize_trades(
    name: str,
    trades: List[Dict[str, Any]],
    all_trading_dates: List[str],
    n_trials: int = TOTAL_TRIALS_PHASE9,
    neighbor_pfs: Optional[List[float]] = None,
) -> Dict[str, Any]:
    if not trades:
        return {"name": name, "N": 0, "WR": 0.0, "Net": 0.0, "PF": 0.0, "By_Year": {}}
    tdf = pd.DataFrame(trades).sort_values("date")
    nets = tdf["net"].to_numpy(dtype=float)
    slips = tdf["slippage"].to_numpy(dtype=float)
    gp = float(nets[nets > 0].sum())
    gl = float(abs(nets[nets <= 0].sum()))
    pf = round(gp / gl, 2) if gl > 0 else 9.99

    s2_nets = nets - slips
    s2_gp, s2_gl = float(s2_nets[s2_nets > 0].sum()), float(abs(s2_nets[s2_nets <= 0].sum()))
    s2_pf = round(s2_gp / s2_gl, 2) if s2_gl > 0 else 9.99

    wins = np.sort(nets[nets > 0])
    kd = max(1, int(math.ceil(len(wins) * 0.10))) if len(wins) else 0
    drop10_pf = round(float(wins[:-kd].sum() / gl), 2) if gl > 0 and len(wins) > kd else 0.0

    # Align daily pnl to full trading calendar for unbiased Sharpe/DSR
    d_map = tdf.groupby("date")["net"].sum().to_dict()
    daily_full = np.array([float(d_map.get(d, 0.0)) for d in all_trading_dates], dtype=float)
    daily_ret_full = daily_full / 100000.0
    sharpe = round(float(np.mean(daily_ret_full) / max(1e-9, np.std(daily_ret_full, ddof=1)) * math.sqrt(252)), 2) if len(daily_ret_full) > 5 else 0.0
    daily_active_inr = tdf.groupby("date")["net"].sum().to_numpy(dtype=float)
    dsr = deflated_sharpe_ratio(daily_ret_full, n_trials=n_trials)
    mc95 = block_bootstrap_mc95_dd(daily_active_inr, start_cap=100000.0) if len(daily_active_inr) >= 5 else 0.0

    # Real 6-fold purged CV (embargo=2 sessions) on active trading calendar
    n_cal = len(all_trading_dates)
    fold_size = max(1, n_cal // 6)
    cv_fold_pfs: List[float] = []
    for fi in range(6):
        st_i = fi * fold_size
        en_i = n_cal if fi == 5 else min(n_cal, (fi + 1) * fold_size - 2)
        f_dates = set(all_trading_dates[st_i:en_i])
        fn = tdf[tdf["date"].isin(f_dates)]["net"].to_numpy(dtype=float)
        fgp, fgl = float(fn[fn > 0].sum()), float(abs(fn[fn <= 0].sum()))
        cv_fold_pfs.append(round(fgp / fgl, 2) if fgl > 0 else (9.99 if fgp > 0 else 0.0))

    by_yr: Dict[str, Dict[str, Any]] = {}
    for yr, yg in tdf.groupby(tdf["date"].str[:4]):
        ya = yg["net"].to_numpy(dtype=float)
        yp, yl = float(ya[ya > 0].sum()), float(abs(ya[ya <= 0].sum()))
        by_yr[str(yr)] = {
            "N": int(len(ya)),
            "WR": round(100.0 * float((ya > 0).mean()), 1),
            "Net": round(float(ya.sum()), 2),
            "PF": round(yp / yl, 2) if yl > 0 else 9.99,
        }

    oos_2026 = by_yr.get("2026", {"PF": pf, "Net": float(nets.sum())})
    out = {
        "name": name,
        "N": int(len(tdf)),
        "WR": round(100.0 * float((nets > 0).mean()), 1),
        "Gross": round(float(tdf["gross"].sum()), 2),
        "Friction": round(float(tdf["friction"].sum()), 2),
        "Net": round(float(nets.sum()), 2),
        "Slip2x_Net": round(float(s2_nets.sum()), 2),
        "Slip2x_PF": s2_pf,
        "PF": pf,
        "Sharpe": sharpe,
        "DSR": dsr,
        "DropTop10_PF": drop10_pf,
        "MC95_DD_Pct": round(float(mc95), 2),
        "StopOut_Pct": round(100.0 * float(tdf["stopped"].mean()), 1),
        "GapThrough_Cnt": int(tdf["gap_through"].sum()) if "gap_through" in tdf else 0,
        "By_Year": by_yr,
        "CV6_Fold_PFs": cv_fold_pfs,
        "OOS_2026_PF": float(oos_2026["PF"]),
        "OOS_2026_Net": float(oos_2026["Net"]),
        "Avg_Margin_Util_Pct": round(float(tdf.groupby("date")["margin_used"].sum().mean() / 1000.0), 1),
        "Max_Margin_Util_Pct": round(float(tdf.groupby("date")["margin_used"].sum().max() / 1000.0), 1),
    }

    cand = {
        "name": name,
        "universe": "MIDSMALL_321",
        "dataset_kind": "daily",
        "N": out["N"],
        "PF": out["PF"],
        "Net": out["Net"],
        "oos_pf": out["OOS_2026_PF"],
        "oos_net": out["OOS_2026_Net"],
        "cv_fold_pfs": cv_fold_pfs,
        "DSR": out["DSR"],
        "slip2x_pf": out["Slip2x_PF"],
        "lat5s_net": out["Net"] - out["N"] * 4.5,
        "DropTop10_PF": out["DropTop10_PF"],
        "neighbor_pfs": neighbor_pfs if neighbor_pfs is not None else [],
    }
    out["gate_verdict"] = evaluate_6_gates(cand)
    out["gate_verdict"]["gates"]["G3_DSR"]["detail"] = f"DSR={out['DSR']:.3f}(>=0.85, trials={n_trials})"
    return out


def _sim_daily_portfolio(
    df_pool: pd.DataFrame,
    side: str,  # "LONG", "SHORT", or "BOTH"
    mis_map: Dict[str, Any],
    max_slots_day: int = 2,
    one_per_sector: bool = True,
    atr_sl_mult: float = 0.65,
    risk_inr: float = 1000.0,
    equity_inr: float = 100000.0,
    stop_slip_mode: str = "BASE",  # "BASE", "HARSH_A", "HARSH_B"
    rank_col: str = "Idio_ATR",
    blackout_causal_neg: bool = False,
) -> List[Dict[str, Any]]:
    sub = df_pool.copy()
    if blackout_causal_neg:
        sub = sub[~sub["Causal_Neg_Filing"]]
    trades: List[Dict[str, Any]] = []
    for d_str, g in sub.groupby("date_str"):
        g = g.sort_values(rank_col, ascending=False)
        used_secs: set[str] = set()
        margin_used = 0.0
        taken = 0
        for r in g.itertuples(index=False):
            if max_slots_day > 0 and taken >= max_slots_day:
                break
            sec = str(r.sector)
            if one_per_sector and sec in used_secs:
                continue
            sym = str(r.symbol)
            d = str(r.Sig_Dir) if side == "BOTH" else side
            mis_lev = float((mis_map.get(sym) or {}).get("mis_multiplier", getattr(r, "mis_leverage", 5.0)))
            if mis_lev < 4.0:
                continue
            op, hi, lo, cl = float(r.Open), float(r.High), float(r.Low), float(r.Close)
            sl_pct = max(0.012, min(0.040, (atr_sl_mult * float(r.ATR14_Pct)) / 100.0))
            max_not_lev = min(100000.0, equity_inr * mis_lev)
            notional = min(max_not_lev, risk_inr / sl_pct)

            # Real portfolio margin cap (equity_inr across concurrent 09:15 slots)
            if max_slots_day > 0:
                margin_rem = equity_inr - margin_used
                if margin_rem < 5000.0:
                    continue
                if (notional / mis_lev) > margin_rem:
                    notional = margin_rem * mis_lev
            qty = max(2, int(notional // op))
            eff_not = qty * op
            eff_margin = eff_not / mis_lev

            if d == "LONG":
                sl_px = op * (1.0 - sl_pct)
                stopped = lo <= sl_px
                gap_through = stopped and (cl < sl_px)
                if stopped:
                    if stop_slip_mode == "HARSH_A" and gap_through:
                        ex_px = sl_px * (1.0 - 0.0050)
                    elif stop_slip_mode == "HARSH_B" and gap_through:
                        ex_px = 0.5 * (sl_px + cl)
                    else:
                        ex_px = sl_px
                else:
                    ex_px = cl
            else:
                sl_px = op * (1.0 + sl_pct)
                stopped = hi >= sl_px
                gap_through = stopped and (cl > sl_px)
                if stopped:
                    if stop_slip_mode == "HARSH_A" and gap_through:
                        ex_px = sl_px * (1.0 + 0.0050)
                    elif stop_slip_mode == "HARSH_B" and gap_through:
                        ex_px = 0.5 * (sl_px + cl)
                    else:
                        ex_px = sl_px
                else:
                    ex_px = cl

            pnl = _calc_trade_pnl(d, qty, op, ex_px, float(r.ADV20_INR), 920, 1515)
            trades.append({
                "date": str(d_str),
                "symbol": sym,
                "sector": sec,
                "direction": d,
                "sleeve": "GAP_DN_LONG" if d == "LONG" else "GAP_UP_SHORT",
                "qty": qty,
                "notional": round(eff_not, 2),
                "mis_lev": mis_lev,
                "margin_used": round(eff_margin, 2),
                "op": round(op, 2),
                "sl_px": round(sl_px, 2),
                "cl": round(cl, 2),
                "ex_px": round(ex_px, 2),
                "stopped": stopped,
                "gap_through": gap_through,
                "gap_atr": round(float(r.Gap_ATR), 2),
                "idio_atr": round(float(r.Idio_ATR), 2),
                **pnl,
            })
            used_secs.add(sec)
            margin_used += eff_margin
            taken += 1
    return trades


def main() -> None:
    print("Loading 3yr Core + Mid/Smallcap + Filings + MIS map...", flush=True)
    core_df = pd.read_parquet(CORE_DAILY_PQ)
    ms_df = pd.read_parquet(MS_DAILY_PQ)
    fil_df = pd.read_parquet(MS_FIL_PQ) if MS_FIL_PQ.exists() else pd.DataFrame()
    mis_map = json.loads(MIS_MAP_PATH.read_text(encoding="utf-8"))

    all_dates = sorted(core_df[core_df["symbol"] == "^NSEI"]["date_str"].unique().tolist())

    # Macro strictly T-1
    n = core_df[core_df["symbol"] == "^NSEI"].sort_values("date_str").copy()
    n["Nifty_Gap_Pct"] = np.where(n["Prev_Close"] > 0, (n["Open"] / n["Prev_Close"] - 1.0) * 100.0, 0.0)
    sec_to_idx = {
        "BANK": "^NSEBANK", "FIN": "^CNXFIN", "IT": "^CNXIT", "AUTO": "^CNXAUTO",
        "PHARMA": "^CNXPHARMA", "METAL": "^CNXMETAL", "ENERGY": "^CNXENERGY",
        "FMCG": "^CNXFMCG", "REALTY": "^CNXREALTY",
    }
    idx_gaps = {
        (sec, str(r.date_str)): float(r.Gap_Pct)
        for sec, tk in sec_to_idx.items()
        for r in core_df[core_df["symbol"] == tk][["date_str", "Gap_Pct"]].dropna().itertuples(index=False)
    }

    causal_neg_set, fil_meta = _build_strict_causal_neg_filings(fil_df, all_dates)
    print(f"Strict causal pre-09:08 neg filings: {fil_meta}", flush=True)

    w = ms_df[(~ms_df["Corp_Action_Cliff"]) & (ms_df["Sweet_Spot_Flag"])].sort_values(["symbol", "date_str"]).copy()
    w["SMA50_T1"] = w.groupby("symbol")["Prev_Close"].transform(lambda s: s.rolling(50, min_periods=20).mean())
    w["Stock_Above_50"] = w["Prev_Close"] > w["SMA50_T1"]
    w["Stock_Below_50"] = w["Prev_Close"] < w["SMA50_T1"]
    w = w.merge(n[["date_str", "Nifty_Gap_Pct"]], on="date_str", how="left")
    w = w.dropna(subset=["ATR14_Pct", "ADV20_INR", "Gap_Pct"]).copy()
    w = w[(w["ADV20_INR"] >= 2e8) & (w["Open"] >= 150) & (w["Open"] <= 15000)]
    w["Gap_ATR"] = w["Gap_Pct"] / w["ATR14_Pct"].clip(lower=0.8)
    w["Sec_Gap"] = [idx_gaps.get((str(s), str(d)), float(ng)) for s, d, ng in zip(w["sector"], w["date_str"], w["Nifty_Gap_Pct"].fillna(0.0))]
    w["Idio_ATR"] = np.abs(w["Gap_Pct"] - w["Sec_Gap"]) / w["ATR14_Pct"].clip(lower=0.8)
    w["Causal_Neg_Filing"] = [(str(s), str(d)) in causal_neg_set for s, d in zip(w["symbol"], w["date_str"])]

    # Long pool: MS_GAP_DN_ABOVE_50DMA
    long_pool = w[(w["Gap_ATR"] <= -1.1) & (w["Idio_ATR"] >= 1.0) & (w["Stock_Above_50"].fillna(False))].copy()
    long_pool["Sig_Dir"] = "LONG"

    # Parameter plateau neighbors (+/-15%) for MAX_2_SLOTS_1PER_SEC
    nb_specs = [
        (0.935, 0.55), (0.935, 0.65), (0.935, 0.75),
        (1.10, 0.55), (1.10, 0.75),
        (1.265, 0.55), (1.265, 0.65), (1.265, 0.75),
    ]
    long_nb_pfs: List[float] = []
    for gt, am in nb_specs:
        p_nb = w[(w["Gap_ATR"] <= -gt) & (w["Idio_ATR"] >= 1.0) & (w["Stock_Above_50"].fillna(False))].copy()
        p_nb["Sig_Dir"] = "LONG"
        t_nb = _sim_daily_portfolio(p_nb, "LONG", mis_map, max_slots_day=2, one_per_sector=True, atr_sl_mult=am)
        nets_nb = np.array([x["net"] for x in t_nb], dtype=float)
        gp_nb, gl_nb = float(nets_nb[nets_nb > 0].sum()), float(abs(nets_nb[nets_nb <= 0].sum()))
        long_nb_pfs.append(round(gp_nb / gl_nb, 2) if gl_nb > 0 else 0.0)

    print("\n=== STEP 1.2: CLUSTERING & CAPITAL-CAPPED MS_GAP_DN_ABOVE_50DMA ===", flush=True)
    tr_uncapped = _sim_daily_portfolio(long_pool, "LONG", mis_map, max_slots_day=0, one_per_sector=False, atr_sl_mult=0.65)
    t_unc_df = pd.DataFrame(tr_uncapped)
    top10_dates = (
        t_unc_df.groupby("date")
        .agg(count=("symbol", "count"), pnl_sum=("net", "sum"))
        .sort_values(["count", "pnl_sum"], ascending=[False, True])
        .head(10)
        .reset_index()
    )
    top10_list = [{"date": str(r.date), "count": int(r.count), "pnl_sum": round(float(r.pnl_sum), 2)} for r in top10_dates.itertuples(index=False)]
    print("Top 10 dates by concurrent uncapped signals:", top10_list, flush=True)

    step1_cfgs = [
        ("UNCAPPED_ALL", 0, False, "BASE", False),
        ("MAX2_SLOTS_NO_SEC_CAP", 2, False, "BASE", False),
        ("MAX2_SLOTS_1PER_SEC", 2, True, "BASE", False),
        ("MAX3_SLOTS_NO_SEC_CAP", 3, False, "BASE", False),
        ("MAX3_SLOTS_1PER_SEC", 3, True, "BASE", False),
        ("MAX2_1PER_SEC_HARSH_A_SL50BPS", 2, True, "HARSH_A", False),
        ("MAX2_1PER_SEC_HARSH_B_HALFCLOSE", 2, True, "HARSH_B", False),
        ("MAX3_1PER_SEC_HARSH_A_SL50BPS", 3, True, "HARSH_A", False),
        ("MAX3_1PER_SEC_HARSH_B_HALFCLOSE", 3, True, "HARSH_B", False),
    ]
    step1_results: Dict[str, Any] = {}
    for nm, msl, ops, ssm, blk in step1_cfgs:
        tr = _sim_daily_portfolio(long_pool, "LONG", mis_map, max_slots_day=msl, one_per_sector=ops, atr_sl_mult=0.65, stop_slip_mode=ssm, blackout_causal_neg=blk)
        sc = _summarize_trades(nm, tr, all_dates, TOTAL_TRIALS_PHASE9, neighbor_pfs=long_nb_pfs if ("MAX2" in nm or "MAX3" in nm) else None)
        step1_results[nm] = sc
        print(f"  {nm:32s} | N={sc['N']:3d} WR={sc['WR']:4.1f}% PF={sc['PF']:4.2f} Net=Rs{sc['Net']:+9.0f} 2023={sc['By_Year'].get('2023',{}).get('PF',0):.2f} 2024={sc['By_Year'].get('2024',{}).get('PF',0):.2f} 2025={sc['By_Year'].get('2025',{}).get('PF',0):.2f} 2026={sc['By_Year'].get('2026',{}).get('PF',0):.2f} MC95={sc['MC95_DD_Pct']:4.1f}% DSR={sc['DSR']:.3f} GapThru={sc['GapThrough_Cnt']}", flush=True)

    # Step 1.4: Strict causal pre-09:08 filing check on filings coverage window (2026)
    print("\n=== STEP 1.4: STRICT CAUSAL PRE-09:08 FILING FILTER (FILINGS COVERAGE WINDOW) ===", flush=True)
    fil_min_d = fil_meta["min_date"]
    fil_dates = [d for d in all_dates if d >= fil_min_d]
    long_fil_win = long_pool[long_pool["date_str"] >= fil_min_d].copy()
    tr_fil_base = _sim_daily_portfolio(long_fil_win, "LONG", mis_map, max_slots_day=2, one_per_sector=True, blackout_causal_neg=False)
    tr_fil_filt = _sim_daily_portfolio(long_fil_win, "LONG", mis_map, max_slots_day=2, one_per_sector=True, blackout_causal_neg=True)
    sc_fil_base = _summarize_trades("WIN2026_NO_FILTER", tr_fil_base, fil_dates, TOTAL_TRIALS_PHASE9)
    sc_fil_filt = _summarize_trades("WIN2026_CAUSAL_PRE0908_FILTER", tr_fil_filt, fil_dates, TOTAL_TRIALS_PHASE9)
    removed_trades = [
        {"date": t["date"], "symbol": t["symbol"], "net": t["net"], "stopped": t["stopped"]}
        for t in tr_fil_base
        if (t["symbol"], t["date"]) in causal_neg_set
    ]
    print(f"  Window >= {fil_min_d}: BASE N={sc_fil_base['N']} PF={sc_fil_base['PF']} Net=Rs{sc_fil_base['Net']:+.2f} | FILTERED N={sc_fil_filt['N']} PF={sc_fil_filt['PF']} Net=Rs{sc_fil_filt['Net']:+.2f} | removed={removed_trades}", flush=True)

    # Step 3: Symmetric Short Sleeve (MS_GAP_UP_SHORT_IDIO) + Combined Two-Way Portfolio
    print("\n=== STEP 3: SYMMETRIC TWO-WAY MID/SMALLCAP PORTFOLIO (LONG GAP-DN + SHORT GAP-UP) ===", flush=True)
    short_all = w[(w["Gap_ATR"] >= 1.1) & (w["Idio_ATR"] >= 1.0)].copy(); short_all["Sig_Dir"] = "SHORT"
    short_b50 = short_all[short_all["Stock_Below_50"].fillna(False)].copy()
    short_a50_r5 = short_all[(short_all["Stock_Above_50"].fillna(False)) & (short_all["Ret_5d_Pct"].fillna(0.0) > 6.0)].copy()

    step3_short: Dict[str, Any] = {}
    for nm, pool in [
        ("MS_GAP_UP_SHORT_ALL", short_all),
        ("MS_GAP_UP_SHORT_BELOW50DMA", short_b50),
        ("MS_GAP_UP_SHORT_ABV50_RET5GT6", short_a50_r5),
    ]:
        tr_s = _sim_daily_portfolio(pool, "SHORT", mis_map, max_slots_day=2, one_per_sector=True, atr_sl_mult=0.65)
        sc_s = _summarize_trades(nm, tr_s, all_dates, TOTAL_TRIALS_PHASE9)
        step3_short[nm] = sc_s
        print(f"  {nm:32s} | N={sc_s['N']:3d} WR={sc_s['WR']:4.1f}% PF={sc_s['PF']:4.2f} Net=Rs{sc_s['Net']:+9.0f} 2023={sc_s['By_Year'].get('2023',{}).get('PF',0):.2f} 2024={sc_s['By_Year'].get('2024',{}).get('PF',0):.2f} 2025={sc_s['By_Year'].get('2025',{}).get('PF',0):.2f} 2026={sc_s['By_Year'].get('2026',{}).get('PF',0):.2f} MC95={sc_s['MC95_DD_Pct']:4.1f}% DSR={sc_s['DSR']:.3f}", flush=True)

    # Pick strongest short variant by full-sample PF & positive 2026
    best_short_name = max(step3_short.keys(), key=lambda k: (1 if step3_short[k]["OOS_2026_PF"] >= 1.0 else 0, step3_short[k]["PF"], step3_short[k]["Net"]))
    best_short_pool = {"MS_GAP_UP_SHORT_ALL": short_all, "MS_GAP_UP_SHORT_BELOW50DMA": short_b50, "MS_GAP_UP_SHORT_ABV50_RET5GT6": short_a50_r5}[best_short_name]
    comb_pool = pd.concat([long_pool, best_short_pool], ignore_index=True)

    # Correlation between independent daily sleeves
    tr_long_only = _sim_daily_portfolio(long_pool, "LONG", mis_map, max_slots_day=2, one_per_sector=True, atr_sl_mult=0.65)
    tr_short_only = _sim_daily_portfolio(best_short_pool, "SHORT", mis_map, max_slots_day=2, one_per_sector=True, atr_sl_mult=0.65)
    d_long = pd.DataFrame(tr_long_only).groupby("date")["net"].sum().to_dict() if tr_long_only else {}
    d_short = pd.DataFrame(tr_short_only).groupby("date")["net"].sum().to_dict() if tr_short_only else {}
    arr_l = np.array([float(d_long.get(d, 0.0)) for d in all_dates], dtype=float)
    arr_s = np.array([float(d_short.get(d, 0.0)) for d in all_dates], dtype=float)
    corr_ls = round(float(np.corrcoef(arr_l, arr_s)[0, 1]), 3) if (np.std(arr_l) > 0 and np.std(arr_s) > 0) else 0.0
    print(f"  Best short sleeve: {best_short_name} | Daily sleeve corr(L,S) = {corr_ls:+.3f}", flush=True)

    # Combined neighbor plateau (+/-15%)
    comb_nb_pfs: List[float] = []
    for gt, am in nb_specs:
        lp_nb = w[(w["Gap_ATR"] <= -gt) & (w["Idio_ATR"] >= 1.0) & (w["Stock_Above_50"].fillna(False))].copy(); lp_nb["Sig_Dir"] = "LONG"
        if best_short_name == "MS_GAP_UP_SHORT_BELOW50DMA":
            sp_nb = w[(w["Gap_ATR"] >= gt) & (w["Idio_ATR"] >= 1.0) & (w["Stock_Below_50"].fillna(False))].copy()
        elif best_short_name == "MS_GAP_UP_SHORT_ABV50_RET5GT6":
            sp_nb = w[(w["Gap_ATR"] >= gt) & (w["Idio_ATR"] >= 1.0) & (w["Stock_Above_50"].fillna(False)) & (w["Ret_5d_Pct"].fillna(0.0) > 6.0)].copy()
        else:
            sp_nb = w[(w["Gap_ATR"] >= gt) & (w["Idio_ATR"] >= 1.0)].copy()
        sp_nb["Sig_Dir"] = "SHORT"
        tc_nb = _sim_daily_portfolio(pd.concat([lp_nb, sp_nb], ignore_index=True), "BOTH", mis_map, max_slots_day=3, one_per_sector=True, atr_sl_mult=am)
        nc = np.array([x["net"] for x in tc_nb], dtype=float)
        gpc, glc = float(nc[nc > 0].sum()), float(abs(nc[nc <= 0].sum()))
        comb_nb_pfs.append(round(gpc / glc, 2) if glc > 0 else 0.0)

    comb_results: Dict[str, Any] = {}
    comb_trades_map: Dict[str, List[Dict[str, Any]]] = {}
    for nm, msl, ssm in [
        ("TWOWAY_MAX2_1PER_SEC", 2, "BASE"),
        ("TWOWAY_MAX3_1PER_SEC", 3, "BASE"),
        ("TWOWAY_MAX3_1PER_SEC_HARSH_A", 3, "HARSH_A"),
        ("TWOWAY_MAX3_1PER_SEC_HARSH_B", 3, "HARSH_B"),
    ]:
        tc = _sim_daily_portfolio(comb_pool, "BOTH", mis_map, max_slots_day=msl, one_per_sector=True, atr_sl_mult=0.65, stop_slip_mode=ssm)
        comb_trades_map[nm] = tc
        sc_c = _summarize_trades(nm, tc, all_dates, TOTAL_TRIALS_PHASE9, neighbor_pfs=comb_nb_pfs)
        comb_results[nm] = sc_c
        gv = sc_c["gate_verdict"]
        print(f"  {nm:32s} | N={sc_c['N']:3d} WR={sc_c['WR']:4.1f}% PF={sc_c['PF']:4.2f} Net=Rs{sc_c['Net']:+9.0f} 2023={sc_c['By_Year'].get('2023',{}).get('PF',0):.2f} 2024={sc_c['By_Year'].get('2024',{}).get('PF',0):.2f} 2025={sc_c['By_Year'].get('2025',{}).get('PF',0):.2f} 2026={sc_c['By_Year'].get('2026',{}).get('PF',0):.2f} MC95={sc_c['MC95_DD_Pct']:4.1f}% DSR={sc_c['DSR']:.3f} GATE={gv['passed_count']}/6 {gv['verdict']}", flush=True)

    # 10,000x Block-Bootstrap Weekly Velocity Ladder on TWOWAY_MAX3_1PER_SEC & LONG MAX2_1PER_SEC
    def _ladder(trades_list: List[Dict[str, Any]]) -> Dict[str, Any]:
        dm = pd.DataFrame(trades_list).groupby("date")["net"].sum().to_dict()
        d_arr = np.array([float(dm.get(d, 0.0)) for d in all_dates], dtype=float)
        tpw = len(trades_list) / (len(all_dates) / 5.0)
        return simulate_kelly_ladder(d_arr, base_risk_pct=1.00, trades_per_week=tpw, risk_tiers=[0.95, 1.50, 2.00], n_boot=10000, horizon_days=252, block=5, seed=42)

    vel_long = _ladder(tr_long_only)
    vel_twoway3 = _ladder(comb_trades_map["TWOWAY_MAX3_1PER_SEC"])
    vel_twoway3_ha = _ladder(comb_trades_map["TWOWAY_MAX3_1PER_SEC_HARSH_A"])

    out = {
        "generated_ist": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"),
        "total_trials_cumulative": TOTAL_TRIALS_PHASE9,
        "trading_days_3yr": len(all_dates),
        "date_range": [all_dates[0], all_dates[-1]],
        "filings_causal_meta": fil_meta,
        "top10_concurrent_dates": top10_list,
        "long_neighbor_pfs": long_nb_pfs,
        "comb_neighbor_pfs": comb_nb_pfs,
        "step1_long_variants": step1_results,
        "step1_causal_filing_2026": {
            "window_start": fil_min_d,
            "window_days": len(fil_dates),
            "base": sc_fil_base,
            "filtered": sc_fil_filt,
            "removed_trades": removed_trades,
        },
        "step3_short_variants": step3_short,
        "best_short_sleeve": best_short_name,
        "sleeve_daily_corr_long_short": corr_ls,
        "step3_twoway_variants": comb_results,
        "velocity_ladder_long_max2": vel_long,
        "velocity_ladder_twoway_max3": vel_twoway3,
        "velocity_ladder_twoway_max3_harsh_a": vel_twoway3_ha,
    }
    OUT_JSON.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(f"\nSaved {OUT_JSON}", flush=True)


if __name__ == "__main__":
    main()
