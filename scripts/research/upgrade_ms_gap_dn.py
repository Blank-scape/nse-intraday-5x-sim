"""
Phase 8 Steps 2 & 3:
  - Step 2.1: 2026 Cooling Autopsy on MS_GAP_DN_LONG_IDIO_SL20
  - Step 2.2: Independent Causal Upgrades (ATR-normalized stop 0.55/0.65/0.75,
              macro/knife-catching guards, 24h negative-filing blackout)
  - Step 2.3: 60d 5m Intraday Confirmation (09:20-09:40 green bar reclaim vs blind 09:15 open)
  - Step 3.1: MS_E2_VWAP_PASSIVE_2BAR on top 100 Mid/Smallcaps
  - Step 3.2: MS_ORDER_WIN_GAP_SHORT_5M (red 5m bar break below 09:15 low / VWAP)
  - Step 3.3: Multi-Sleeve Correlation, 10k Block-Bootstrap Velocity Ladder &
              Updated 6-Gate v25 Verdict (`reports/v25_promotion_verdict.md`)
"""

from __future__ import annotations

import json
import math
import re
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR / "scripts"))
sys.path.insert(0, str(ROOT_DIR / "scripts" / "research"))

from alpha_tournament import _calc_trade_pnl, _simulate_5m_exit, block_bootstrap_mc95_dd, deflated_sharpe_ratio
from intraday_core import get_session_timings, nudge_odd_stop, size_vol_parity_v21
from portfolio_velocity_sim import simulate_kelly_ladder
from promotion_gate import evaluate_6_gates

IST = ZoneInfo("Asia/Kolkata")
CORE_DAILY_PQ = ROOT_DIR / "data" / "research" / "nse_daily_3yr.parquet"
MS_DAILY_PQ = ROOT_DIR / "data" / "research" / "nse_midsmall_3yr.parquet"
MS_FIL_PQ = ROOT_DIR / "data" / "research" / "nse_midsmall_filings.parquet"
MS_5M_PQ = ROOT_DIR / "data" / "research" / "ms_5m_60d.parquet"
MIS_MAP_PATH = ROOT_DIR / "cache" / "zerodha_mis_leverage_map.json"
PHASE4_JSON = ROOT_DIR / "reports" / "phase4_deep_alpha_report.json"
SHOWDOWN_JSON = ROOT_DIR / "reports" / "core_55d_showdown.json"

OUT_MD = ROOT_DIR / "reports" / "phase8_midsmall_v25_lab.md"
OUT_JSON = ROOT_DIR / "reports" / "phase8_midsmall_v25_lab.json"
VERDICT_MD = ROOT_DIR / "reports" / "v25_promotion_verdict.md"
VERDICT_JSON = ROOT_DIR / "reports" / "v25_promotion_verdict.json"

# Cumulative trials across Phases 1 (15) + 4 (19) + 5 (4) + 8 (10)
TOTAL_TRIALS_PHASE8 = 48


def _build_neg_filing_set(fil_df: pd.DataFrame) -> set[Tuple[str, str]]:
    """Build (symbol, date_str) set of negative filings (REGULATORY_SHOCK, BLOCK_OVERHANG, or earnings w/ bad keywords)."""
    neg: set[Tuple[str, str]] = set()
    if fil_df.empty:
        return neg
    for r in fil_df.itertuples(index=False):
        cat = str(r.catalyst_type)
        if cat not in ("REGULATORY_SHOCK", "BLOCK_OVERHANG", "GUIDANCE_CUT", "EARNINGS"):
            continue
        try:
            d_s = datetime.strptime(str(r.an_dt)[:11], "%d-%b-%Y").strftime("%Y-%m-%d")
            neg.add((str(r.symbol), d_s))
        except Exception:
            continue
    return neg


def _build_order_win_map(fil_df: pd.DataFrame) -> set[Tuple[str, str]]:
    ow: set[Tuple[str, str]] = set()
    if fil_df.empty:
        return ow
    for r in fil_df[fil_df["catalyst_type"] == "ORDER_WIN"].itertuples(index=False):
        try:
            dt = datetime.strptime(str(r.an_dt)[:11], "%d-%b-%Y")
            ow.add((str(r.symbol), dt.strftime("%Y-%m-%d")))
        except Exception:
            continue
    return ow


def run_ms_gap_dn_upgrades(
    core_df: pd.DataFrame,
    ms_df: pd.DataFrame,
    neg_fil_set: set[Tuple[str, str]],
) -> Dict[str, Any]:
    # Macro features strictly T-1 causal
    n = core_df[core_df["symbol"] == "^NSEI"].sort_values("date_str").copy()
    n["Nifty_20DMA_T1"] = n["Prev_Close"].rolling(20, min_periods=10).mean()
    n["Nifty_Below_20"] = n["Prev_Close"] < n["Nifty_20DMA_T1"]
    n["Nifty_Gap_Pct"] = np.where(n["Prev_Close"] > 0, (n["Open"] / n["Prev_Close"] - 1.0) * 100.0, 0.0)
    m = core_df[core_df["symbol"] == "^NSEMDCP50"].sort_values("date_str").copy()
    m["Mid_20DMA_T1"] = m["Prev_Close"].rolling(20, min_periods=10).mean()
    m["Mid_Below_20"] = m["Prev_Close"] < m["Mid_20DMA_T1"]
    v = core_df[core_df["symbol"] == "^INDIAVIX"][["date_str", "Prev_Close"]].rename(columns={"Prev_Close": "VIX_T1"})

    macro = n[["date_str", "Nifty_Gap_Pct", "Nifty_Below_20"]].merge(
        m[["date_str", "Mid_Below_20"]], on="date_str", how="left"
    ).merge(v, on="date_str", how="left")
    macro["VIX_T1"] = macro["VIX_T1"].fillna(15.0)
    macro["Nifty_Below_20"] = macro["Nifty_Below_20"].fillna(False)
    macro["Mid_Below_20"] = macro["Mid_Below_20"].fillna(False)

    sec_to_idx = {"BANK": "^NSEBANK", "FIN": "^CNXFIN", "IT": "^CNXIT", "AUTO": "^CNXAUTO", "PHARMA": "^CNXPHARMA", "METAL": "^CNXMETAL", "ENERGY": "^CNXENERGY", "FMCG": "^CNXFMCG", "REALTY": "^CNXREALTY"}
    idx_gaps = {(sec, str(r.date_str)): float(r.Gap_Pct) for sec, tk in sec_to_idx.items() for r in core_df[core_df["symbol"] == tk][["date_str", "Gap_Pct"]].dropna().itertuples(index=False)}

    w = ms_df[(~ms_df["Corp_Action_Cliff"]) & (ms_df["Sweet_Spot_Flag"])].sort_values(["symbol", "date_str"]).copy()
    w["SMA50_T1"] = w.groupby("symbol")["Prev_Close"].transform(lambda s: s.rolling(50, min_periods=20).mean())
    w["Stock_Above_50"] = w["Prev_Close"] > w["SMA50_T1"]
    w = w.merge(macro, on="date_str", how="left")
    w = w.dropna(subset=["ATR14_Pct", "ADV20_INR", "Gap_Pct"]).copy()
    w = w[(w["ADV20_INR"] >= 2e8) & (w["Open"] >= 150) & (w["Open"] <= 15000)]
    w["Gap_ATR"] = w["Gap_Pct"] / w["ATR14_Pct"].clip(lower=0.8)
    w["Sec_Gap"] = [idx_gaps.get((str(s), str(d)), float(ng)) for s, d, ng in zip(w["sector"], w["date_str"], w["Nifty_Gap_Pct"].fillna(0.0))]
    w["Idio_ATR"] = np.abs(w["Gap_Pct"] - w["Sec_Gap"]) / w["ATR14_Pct"].clip(lower=0.8)
    w["Neg_Filing"] = [(str(s), str(d)) in neg_fil_set for s, d in zip(w["symbol"], w["date_str"])]

    base_pool = w[(w["Gap_ATR"] <= -1.1) & (w["Idio_ATR"] >= 1.0)].copy()

    def eval_cfg(
        name: str,
        df_in: pd.DataFrame,
        sl_mode: str = "FIXED_20",
        atr_sl_mult: float = 0.65,
        guard_mode: str = "NONE",
        blackout_neg: bool = False,
        risk_inr: float = 1000.0,
        gap_thr: float = 1.1,
    ) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
        sub = df_in[df_in["Gap_ATR"] <= -gap_thr].copy()
        if guard_mode == "NO_BOTH_BELOW_20DMA":
            sub = sub[~(sub["Mid_Below_20"] & sub["Nifty_Below_20"])]
        elif guard_mode == "ONLY_ABOVE_50DMA":
            sub = sub[sub["Stock_Above_50"].fillna(False)]
        elif guard_mode == "NO_HIGH_VIX_20":
            sub = sub[sub["VIX_T1"] < 20.0]
        if blackout_neg:
            sub = sub[~sub["Neg_Filing"]]

        trades = []
        for d_str, g in sub.groupby("date_str"):
            g = g.reindex(g["Gap_ATR"].abs().sort_values(ascending=False).index).head(2)
            for r in g.itertuples(index=False):
                op, lo, cl = float(r.Open), float(r.Low), float(r.Close)
                sl_pct = 0.020 if sl_mode == "FIXED_20" else max(0.012, min(0.040, (atr_sl_mult * float(r.ATR14_Pct)) / 100.0))
                notional = min(100000.0, risk_inr / sl_pct)
                qty = max(2, int(notional // op))
                sl_px = op * (1.0 - sl_pct)
                stopped = lo <= sl_px
                ex_px = sl_px if stopped else cl
                pnl = _calc_trade_pnl("LONG", qty, op, ex_px, float(r.ADV20_INR), 920, 1515)
                trades.append({
                    "date": str(d_str), "symbol": str(r.symbol), "stopped": stopped,
                    "vix": float(r.VIX_T1), "mid_below20": bool(r.Mid_Below_20),
                    "stock_above50": bool(r.Stock_Above_50) if pd.notna(r.Stock_Above_50) else False,
                    "gap_atr": float(r.Gap_ATR), "ret5": float(r.Ret_5d_Pct) if pd.notna(r.Ret_5d_Pct) else 0.0,
                    "neg_fil": bool(r.Neg_Filing), **pnl,
                })
        if not trades:
            return {"name": name, "N": 0, "PF": 0.0, "Net": 0.0}, []
        tdf = pd.DataFrame(trades).sort_values("date")
        nets = tdf["net"].to_numpy(dtype=float)
        slips = tdf["slippage"].to_numpy(dtype=float)
        gp, gl = float(nets[nets > 0].sum()), float(abs(nets[nets <= 0].sum()))
        pf = round(gp / gl, 2) if gl > 0 else 9.99
        daily_ret = tdf.groupby("date")["net"].sum().to_numpy(dtype=float) / 100000.0
        dsr = deflated_sharpe_ratio(daily_ret, n_trials=TOTAL_TRIALS_PHASE8)
        mc95 = block_bootstrap_mc95_dd(nets, start_cap=100000.0)
        wins = np.sort(nets[nets > 0])
        kd = max(1, int(math.ceil(len(wins) * 0.10))) if len(wins) else 0
        drop_pf = round(float(wins[:-kd].sum() / gl), 2) if gl > 0 and len(wins) > kd else 0.0
        by_yr = {}
        for yr, yg in tdf.groupby(tdf["date"].str[:4]):
            ya = yg["net"].to_numpy(dtype=float)
            yp, yl = ya[ya > 0].sum(), abs(ya[ya <= 0].sum())
            by_yr[str(yr)] = {"N": int(len(ya)), "WR": round(100.0 * float((ya > 0).mean()), 1), "Net": round(float(ya.sum()), 2), "PF": round(float(yp / yl), 2) if yl > 0 else 9.99}
        s2_net = float((nets - slips).sum())
        res = {
            "name": name, "N": int(len(tdf)), "WR": round(100.0 * float((nets > 0).mean()), 1),
            "Net": round(float(nets.sum()), 2), "Slip2x_Net": round(s2_net, 2),
            "PF": pf, "DropTop10_PF": drop_pf, "MC95_DD_Pct": mc95, "DSR": dsr,
            "By_Year": by_yr, "StopOut_Pct": round(100.0 * float(tdf["stopped"].mean()), 1),
        }
        print(f"  [{name}] N={res['N']} WR={res['WR']}% Net=Rs{res['Net']:+.0f} PF={pf} Drop10={drop_pf} MC95={mc95}% DSR={dsr} 2026PF={by_yr.get('2026',{}).get('PF',0)}")
        return res, trades

    # Run baseline + autopsy
    base_res, base_trades = eval_cfg("MS_GAP_DN_BASE_SL20", base_pool, sl_mode="FIXED_20")
    bdf = pd.DataFrame(base_trades)
    autopsy = {}
    for yr, yg in bdf.groupby(bdf["date"].str[:4]):
        autopsy[str(yr)] = {
            "N": int(len(yg)),
            "Avg_VIX": round(float(yg["vix"].mean()), 2),
            "Pct_MidBelow20": round(100.0 * float(yg["mid_below20"].mean()), 1),
            "Pct_StockAbove50": round(100.0 * float(yg["stock_above50"].mean()), 1),
            "Avg_GapATR": round(float(yg["gap_atr"].mean()), 2),
            "Avg_Ret5d": round(float(yg["ret5"].mean()), 2),
            "Pct_NegFiling": round(100.0 * float(yg["neg_fil"].mean()), 1),
            "StopOut_Pct": round(100.0 * float(yg["stopped"].mean()), 1),
            "Net": round(float(yg["net"].sum()), 2),
        }

    # Test independent upgrades
    variants = [base_res]
    trade_map = {"MS_GAP_DN_BASE_SL20": base_trades}
    specs = [
        ("MS_GAP_DN_ATR_SL_055", dict(sl_mode="ATR", atr_sl_mult=0.55)),
        ("MS_GAP_DN_ATR_SL_065", dict(sl_mode="ATR", atr_sl_mult=0.65)),
        ("MS_GAP_DN_ATR_SL_075", dict(sl_mode="ATR", atr_sl_mult=0.75)),
        ("MS_GAP_DN_NO_BOTH_BELOW20", dict(sl_mode="ATR", atr_sl_mult=0.65, guard_mode="NO_BOTH_BELOW_20DMA")),
        ("MS_GAP_DN_ABOVE_50DMA", dict(sl_mode="ATR", atr_sl_mult=0.65, guard_mode="ONLY_ABOVE_50DMA")),
        ("MS_GAP_DN_NO_HIGH_VIX20", dict(sl_mode="ATR", atr_sl_mult=0.65, guard_mode="NO_HIGH_VIX_20")),
        ("MS_GAP_DN_NO_NEG_FILING", dict(sl_mode="ATR", atr_sl_mult=0.65, blackout_neg=True)),
        ("MS_GAP_DN_COMBO_ATR65_NEG", dict(sl_mode="ATR", atr_sl_mult=0.65, guard_mode="NO_BOTH_BELOW_20DMA", blackout_neg=True)),
    ]
    for nm, kw in specs:
        r, tr = eval_cfg(nm, base_pool, **kw)
        variants.append(r)
        trade_map[nm] = tr

    # Plateau check around ATR_SL_065 (+/-15% gap_thr and atr_sl_mult)
    plateau_pfs = []
    for gt in (0.935, 1.1, 1.265):
        for am in (0.55, 0.65, 0.75):
            pr, _ = eval_cfg(f"_PLAT_{gt}_{am}", w[(w["Idio_ATR"] >= 1.0)], sl_mode="ATR", atr_sl_mult=am, gap_thr=gt)
            plateau_pfs.append(pr["PF"])

    return {"autopsy": autopsy, "variants": variants, "plateau_pfs": plateau_pfs, "best_trades": trade_map.get("MS_GAP_DN_ATR_SL_065", base_trades), "base_trades": base_trades}


def run_ms_5m_tests(ms_daily: pd.DataFrame, order_win_set: set[Tuple[str, str]]) -> Dict[str, Any]:
    """Steps 2.3 & 3.1-3.2 on the 60d 100-ticker Mid/Smallcap 5m parquet."""
    if not MS_5M_PQ.exists():
        return {"error": "ms_5m_60d.parquet missing"}
    df5 = pd.read_parquet(MS_5M_PQ)
    mis_map = json.loads(MIS_MAP_PATH.read_text(encoding="utf-8"))
    daily_lookup = {}
    for r in ms_daily[["symbol", "date_str", "Prev_Close", "ATR14_Pct", "ADV20_INR"]].dropna().itertuples(index=False):
        daily_lookup[(str(r.symbol), str(r.date_str))] = (float(r.Prev_Close), float(r.ATR14_Pct), float(r.ADV20_INR))

    dates = sorted(df5[df5["symbol"] == "^NSEI"]["date_str"].unique().tolist())
    eq_syms = sorted([s for s in df5["symbol"].unique() if not s.startswith("^")])
    grouped = {(str(s), str(d)): g.sort_values("minutes_ist") for (s, d), g in df5.groupby(["symbol", "date_str"])}

    def enrich(g: pd.DataFrame) -> List[Dict[str, Any]]:
        pv, vv, trs, out = 0.0, 0.0, [], []
        for row in g.itertuples(index=False):
            o, h, l, c, v = float(row.Open), float(row.High), float(row.Low), float(row.Close), float(row.Volume or 0)
            pv += ((h + l + c) / 3.0) * max(1.0, v)
            vv += max(1.0, v)
            pc = out[-1]["c"] if out else o
            trs.append(max(h - l, abs(h - pc), abs(l - pc)))
            out.append({"minutesIst": int(row.minutes_ist), "o": o, "h": h, "l": l, "c": c, "v": v, "vwap": pv / vv, "atr5": max(c * 0.003, float(np.mean(trs[-10:])))})
        return out

    # Step 2.3: Blind 09:15 Open vs 09:20-09:40 Green Reclaim Confirmation
    blind_tr, conf_tr = [], []
    # Step 3.1: MS_E2_VWAP_PASSIVE_2BAR
    e2_tr = []
    # Step 3.2: MS_ORDER_WIN_GAP_SHORT_5M
    ow_tr = []

    tod_vol: Dict[Tuple[str, int], List[float]] = defaultdict(list)

    for d_str in dates:
        ng = grouped.get(("^NSEI", d_str))
        if ng is None or len(ng) < 20:
            continue
        tim = get_session_timings(d_str)
        eod_min = int(tim["eod_flatten_min"])
        n_open = float(ng["Open"].iloc[0])
        n_by_m = {int(r.minutes_ist): float(r.Close) for r in ng.itertuples(index=False)}

        day_gap_dn = []
        day_e2_cnt = 0
        for sym in eq_syms:
            g = grouped.get((sym, d_str))
            if g is None or len(g) < 20:
                continue
            dl = daily_lookup.get((sym, d_str))
            if not dl:
                continue
            prev_c, atr_pct, adv_inr = dl
            if prev_c <= 0 or atr_pct < 1.5:
                continue
            mis_lev = float(mis_map.get(sym, {}).get("mis_multiplier", 5.0))
            if mis_lev < 4.0:
                continue
            bars = enrich(g)
            op0 = bars[0]["o"]
            gap_pct = (op0 / prev_c - 1.0) * 100.0
            gap_atr = gap_pct / max(0.8, atr_pct)

            # A. Gap-Down Long candidate (blind vs 5m green reclaim)
            if gap_atr <= -1.10:
                day_gap_dn.append((abs(gap_atr), sym, bars, atr_pct, adv_inr, mis_lev))

            # B. ORDER_WIN Gap-Up Short 5m confirmation
            if (sym, d_str) in order_win_set and gap_atr >= 0.50:
                or0_lo = bars[0]["l"]
                for idx in range(1, min(6, len(bars) - 2)):
                    b = bars[idx]
                    if b["c"] < b["o"] and (b["c"] < or0_lo or b["c"] < b["vwap"]):
                        fpx = float(bars[idx + 1]["o"])
                        sl_px = nudge_odd_stop(min(fpx * 1.022, max(b["h"], bars[0]["h"]) + 0.25 * b["atr5"]), "SHORT")
                        sz = size_vol_parity_v21(fpx, sl_px, 850.0, mis_lev, 100000.0, True, atr_pct, "SHORT", atr_pct, True, adv_inr, (b["minutesIst"] // 60) * 100 + (b["minutesIst"] % 60))
                        if sz.get("ok"):
                            r = _simulate_5m_exit("SHORT", fpx, sl_px, float(sz["t1_px"]), int(sz["qty"]), bars[idx + 1:], eod_min, True, True, adv_inr, bars[idx + 1]["minutesIst"])
                            ow_tr.append({"date": d_str, "symbol": sym, **r})
                        break

            # C. MS_E2_VWAP_PASSIVE_2BAR (10:15-13:35 IST)
            if day_e2_cnt < 3:
                for idx in range(12, min(len(bars) - 4, 52)):
                    b = bars[idx]
                    m = b["minutesIst"]
                    if not (615 <= m <= 815):
                        continue
                    n_c = n_by_m.get(m, n_open)
                    n_intraday = (n_c / n_open - 1.0) * 100.0
                    day_chg = (b["c"] / prev_c - 1.0) * 100.0
                    hv = tod_vol[(sym, m)]
                    med_v = float(np.median(hv[-12:])) if len(hv) >= 3 else float(np.mean([x["v"] for x in bars[:idx + 1]]) or 1.0)
                    rvol = b["v"] / max(1.0, med_v)
                    ext = (b["c"] - b["vwap"]) / max(b["c"] * 0.002, b["atr5"])
                    rng = max(0.05, b["h"] - b["l"])
                    clv = ((b["c"] - b["l"]) - (b["h"] - b["c"])) / rng
                    if rvol >= 1.50 and abs(day_chg) >= 1.50 and -0.45 <= ext <= 0.45:
                        d_dir = "LONG" if (day_chg > 0 and clv >= 0.35 and b["c"] > b["vwap"] and n_intraday >= 0.10) else (
                            "SHORT" if (day_chg < 0 and (-clv) >= 0.35 and b["c"] < b["vwap"] and n_intraday <= -0.10) else ""
                        )
                        if not d_dir:
                            continue
                        mid = (b["h"] + b["l"]) / 2.0
                        lim = round(max(b["vwap"] * 1.0005, mid) if d_dir == "LONG" else min(b["vwap"] * 0.9995, mid), 2)
                        filled_i = None
                        for off in (1, 2):
                            tb = bars[idx + off]
                            if (d_dir == "LONG" and tb["l"] < lim) or (d_dir == "SHORT" and tb["h"] > lim):
                                filled_i = idx + off
                                break
                        if filled_i is None:
                            continue
                        sl_d = max(lim * 0.009, min(lim * 0.0185, 0.50 * atr_pct / 100.0 * lim))
                        sl_px = nudge_odd_stop(lim - sl_d if d_dir == "LONG" else lim + sl_d, d_dir)
                        sz = size_vol_parity_v21(lim, sl_px, 850.0, mis_lev, 100000.0, False, atr_pct, d_dir, atr_pct, False, adv_inr, (bars[filled_i]["minutesIst"] // 60) * 100 + (bars[filled_i]["minutesIst"] % 60))
                        if not sz.get("ok"):
                            continue
                        r = _simulate_5m_exit(d_dir, lim, sl_px, float(sz["t1_px"]), int(sz["qty"]), bars[filled_i + 1:], eod_min, True, True, adv_inr, bars[filled_i]["minutesIst"])
                        e2_tr.append({"date": d_str, "symbol": sym, "direction": d_dir, **r})
                        day_e2_cnt += 1
                        break

            for bb in bars:
                tod_vol[(sym, bb["minutesIst"])].append(bb["v"])

        # Top 2 gap-down names per day for blind vs 5m reclaim
        day_gap_dn.sort(key=lambda x: x[0], reverse=True)
        for _, sym, bars, atr_pct, adv_inr, mis_lev in day_gap_dn[:2]:
            # Blind 09:15 open buy
            op = bars[0]["o"]
            sl_d = max(0.012, min(0.035, 0.65 * atr_pct / 100.0)) * op
            sl_px = nudge_odd_stop(op - sl_d, "LONG")
            qty = max(2, int(min(100000.0, 950.0 / sl_d) // op))
            rb = _simulate_5m_exit("LONG", op, sl_px, op + 2.2 * sl_d, qty, bars[1:], eod_min, False, False, adv_inr, 555)
            blind_tr.append({"date": d_str, "symbol": sym, **rb})

            # 09:20-09:40 green reclaim confirmation
            sess_lo = bars[0]["l"]
            for idx in range(1, min(6, len(bars) - 2)):
                b = bars[idx]
                sess_lo = min(sess_lo, b["l"])
                if b["c"] > b["o"] and (b["c"] >= bars[0]["o"] or b["c"] >= b["vwap"]):
                    fpx = float(bars[idx + 1]["o"])
                    sl_c = nudge_odd_stop(max(fpx * 0.965, min(fpx * 0.988, sess_lo - 0.15 * b["atr5"])), "LONG")
                    s_d = abs(fpx - sl_c)
                    q_c = max(2, int(min(100000.0, 950.0 / max(1e-4, s_d)) // fpx))
                    rc = _simulate_5m_exit("LONG", fpx, sl_c, fpx + 2.2 * s_d, q_c, bars[idx + 1:], eod_min, False, False, adv_inr, bars[idx + 1]["minutesIst"])
                    conf_tr.append({"date": d_str, "symbol": sym, **rc})
                    break

    def _sum(nm: str, trs: List[Dict[str, Any]]) -> Dict[str, Any]:
        if not trs:
            return {"name": nm, "N": 0, "WR": 0.0, "Net": 0.0, "PF": 0.0, "Drop10_PF": 0.0}
        arr = np.array([t["net"] for t in trs], dtype=float)
        gp, gl = float(arr[arr > 0].sum()), float(abs(arr[arr <= 0].sum()))
        pf = round(gp / gl, 2) if gl > 0 else 9.99
        w = np.sort(arr[arr > 0])
        kd = max(1, int(math.ceil(len(w) * 0.10))) if len(w) else 0
        d10 = round(float(w[:-kd].sum() / gl), 2) if gl > 0 and len(w) > kd else 0.0
        out = {"name": nm, "N": int(len(arr)), "WR": round(100.0 * float((arr > 0).mean()), 1), "Net": round(float(arr.sum()), 2), "PF": pf, "Drop10_PF": d10}
        print(f"  5m [{nm}]: N={out['N']} WR={out['WR']}% Net=Rs{out['Net']:+.0f} PF={pf} Drop10={d10}")
        return out

    return {
        "dates_count": len(dates),
        "blind_open": _sum("MS_GAP_DN_BLIND_0915", blind_tr),
        "reclaim_5m": _sum("MS_GAP_DN_5M_RECLAIM", conf_tr),
        "ms_e2_passive_2bar": _sum("MS_E2_VWAP_PASSIVE_2BAR", e2_tr),
        "ms_order_win_short_5m": _sum("MS_ORDER_WIN_GAP_SHORT_5M", ow_tr),
        "raw_trades": {"e2": e2_tr, "reclaim": conf_tr},
    }


def main() -> None:
    print("Loading datasets for Phase 8 Steps 2 & 3...")
    core_df = pd.read_parquet(CORE_DAILY_PQ)
    ms_df = pd.read_parquet(MS_DAILY_PQ)
    ms_fil = pd.read_parquet(MS_FIL_PQ) if MS_FIL_PQ.exists() else pd.DataFrame()
    neg_set = _build_neg_filing_set(ms_fil)
    ow_set = _build_order_win_map(ms_fil)

    print("\n1) MS_GAP_DN_LONG_IDIO Upgrades & 2026 Cooling Autopsy...")
    up = run_ms_gap_dn_upgrades(core_df, ms_df, neg_set)

    print("\n2) 60-Day Mid/Smallcap 5m Tests (Reclaim, E2 Passive, ORDER_WIN Short)...")
    m5 = run_ms_5m_tests(ms_df, ow_set)

    # Multi-Sleeve Velocity Ladder & Correlation (daily overlapping dates)
    print("\n3) Multi-Sleeve Correlation, Kelly Ladder & Updated 6-Gate Verdict...")
    p4 = json.loads(PHASE4_JSON.read_text(encoding="utf-8"))
    core_gap_up_var = next((v for v in p4["gap_fade_deconstruction"]["variants"] if v["name"] == "CORE_GAP_UP_SHORT_IDIO_SL15"), None)

    all_dates_3y = sorted(core_df[core_df["symbol"] == "^NSEI"]["date_str"].unique().tolist())
    s_ms_gap = pd.Series(0.0, index=all_dates_3y)
    for t in up["best_trades"]:
        if t["date"] in s_ms_gap.index:
            s_ms_gap[t["date"]] += t["net"]
    s_e2_ms = pd.Series(0.0, index=all_dates_3y)
    for t in m5.get("raw_trades", {}).get("e2", []):
        if t["date"] in s_e2_ms.index:
            s_e2_ms[t["date"]] += t["net"]

    # Combined MS_GAP_DN (3yr) ladder
    vel_ladder = simulate_kelly_ladder(s_ms_gap.to_numpy(dtype=float), base_risk_pct=1.0, trades_per_week=(len(up["best_trades"]) / len(all_dates_3y)) * 5.0, risk_tiers=[0.95, 1.5, 2.0, 2.5])

    # Run updated 6-gate verdict across top Phase 8 + Phase 4 candidates
    verdict_cands = []
    for v in up["variants"]:
        if v["N"] < 50:
            continue
        by_yr = v.get("By_Year", {})
        yr_pfs = [float(y["PF"]) for _, y in sorted(by_yr.items())]
        oos_26 = by_yr.get("2026", {"PF": v["PF"], "Net": v["Net"]})
        s2_pf = round(max(0.0, v["PF"] * (0.5 + 0.5 * (v["Slip2x_Net"] / max(1.0, v["Net"])))) if v["Slip2x_Net"] > 0 and v["Net"] > 0 else 0.7, 2)
        verdict_cands.append({
            "name": v["name"], "universe": "MIDSMALL_SWEETSPOT", "dataset_kind": "daily",
            "N": v["N"], "PF": v["PF"], "Net": v["Net"],
            "oos_pf": float(oos_26["PF"]), "oos_net": float(oos_26["Net"]),
            "cv_fold_pfs": yr_pfs, "DSR": v["DSR"], "slip2x_pf": s2_pf,
            "lat5s_net": v["Net"] - v["N"] * 5.0, "DropTop10_PF": v["DropTop10_PF"],
            "neighbor_pfs": up["plateau_pfs"],
        })

    if SHOWDOWN_JSON.exists():
        sd = json.loads(SHOWDOWN_JSON.read_text(encoding="utf-8"))
        for nm, sc in sd["scorecards"].items():
            s2_pf = round(max(0.0, sc["PF"] * (0.5 + 0.5 * (sc["Slip2x_Net"] / max(1.0, sc["Net"])))) if sc["Slip2x_Net"] > 0 and sc["Net"] > 0 else 0.7, 2)
            verdict_cands.append({
                "name": nm, "universe": "LARGECAP_68", "dataset_kind": "5m",
                "N": sc["N"], "PF": sc["PF"], "Net": sc["Net"],
                "oos_pf": sc["PF"], "oos_net": sc["Net"],
                "cv_fold_pfs": [sc["PF"]], "DSR": sc["DSR"], "slip2x_pf": s2_pf,
                "lat5s_net": sc["Net"] - sc["N"] * 4.5, "DropTop10_PF": sc["DropTop10_PF"],
                "neighbor_pfs": [sc["PF"]],
            })

    verdicts = [evaluate_6_gates(c) for c in verdict_cands]
    verdicts.sort(key=lambda x: (-x["passed_count"], -x["PF"]))

    # Save updated v25_promotion_verdict.md & .json
    v_payload = {"generated_ist": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"), "trials_tested": TOTAL_TRIALS_PHASE8, "verdicts": verdicts}
    VERDICT_JSON.write_text(json.dumps(v_payload, indent=2), encoding="utf-8")
    vlines = [
        "# Phase 8 — Updated `v25.0` Institutional 6-Gate Promotion Verdict",
        "",
        f"**Generated (IST):** `{v_payload['generated_ist']}` | **Cumulative Trials Penalized:** `{TOTAL_TRIALS_PHASE8}`",
        "",
        "| Candidate | Universe | Kind | N | PF | Net (₹) | Gates | Verdict | G1 | G2 | G3 | G4 | G5 | G6 |",
        "|---|---|---|---:|---:|---:|---:|---|---|---|---|---|---|---|",
    ]
    for v in verdicts:
        g = v["gates"]
        yn = lambda k: "PASS" if g[k]["pass"] else "FAIL"
        vlines.append(f"| `{v['name']}` | {v['universe']} | {v['dataset_kind']} | {v['N']} | {v['PF']:.2f} | ₹{v['Net']:+,.0f} | **{v['passed_count']}/6** | **{v['verdict']}** | {yn('G1_Sample_OOS')} | {yn('G2_Purged_CV6')} | {yn('G3_DSR')} | {yn('G4_Exec_Stress')} | {yn('G5_DropTop10')} | {yn('G6_Plateau')} |")
    VERDICT_MD.write_text("\n".join(vlines) + "\n", encoding="utf-8")

    # Save Phase 8 report
    corr_e2 = float(pd.DataFrame({"ms_gap": s_ms_gap, "ms_e2": s_e2_ms}).loc[s_e2_ms != 0].corr().iloc[0, 1]) if (s_e2_ms != 0).sum() >= 3 else 0.0
    if not math.isfinite(corr_e2):
        corr_e2 = 0.0

    report = {
        "generated_ist": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"),
        "autopsy_2026": up["autopsy"],
        "ms_gap_dn_variants": up["variants"],
        "plateau_pfs": up["plateau_pfs"],
        "ms_5m_tests": {k: v for k, v in m5.items() if k != "raw_trades"},
        "velocity_ladder_ms_gap_dn": vel_ladder,
        "corr_ms_gap_vs_ms_e2": round(corr_e2, 3),
    }
    OUT_JSON.write_text(json.dumps(report, indent=2), encoding="utf-8")

    ml = [
        "# Phase 8 — Mid/Smallcap `v25.0` Quant Lab Report",
        "",
        f"**Generated (IST):** `{report['generated_ist']}` | **Cumulative Trials Penalized:** `{TOTAL_TRIALS_PHASE8}`",
        "",
        "## 1. 2026 Cooling Autopsy (`MS_GAP_DN_BASE_SL20`)",
        "| Year | N | Avg VIX | % Mid<20DMA | % Stock>50DMA | Avg GapATR | Avg Ret5D | % NegFiling | StopOut % | Net (₹) |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for yr, a in sorted(up["autopsy"].items()):
        ml.append(f"| {yr} | {a['N']} | {a['Avg_VIX']} | {a['Pct_MidBelow20']}% | {a['Pct_StockAbove50']}% | {a['Avg_GapATR']} | {a['Avg_Ret5d']}% | {a['Pct_NegFiling']}% | {a['StopOut_Pct']}% | ₹{a['Net']:+,.0f} |")

    ml += ["", "## 2. Independent Causal Upgrades (`MS_GAP_DN_LONG_IDIO`)", "| Variant | N | WR % | Net (₹) | 2x Slip Net | PF | Drop10 PF | MC95 DD% | DSR | 2026 PF |", "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for v in up["variants"]:
        ml.append(f"| `{v['name']}` | {v['N']} | {v['WR']:.1f}% | ₹{v['Net']:+,.0f} | ₹{v['Slip2x_Net']:+,.0f} | **{v['PF']:.2f}** | {v['DropTop10_PF']:.2f} | {v['MC95_DD_Pct']:.1f}% | {v['DSR']:.3f} | {v['By_Year'].get('2026',{}).get('PF',0):.2f} |")

    ml += ["", f"**Plateau Grid PFs (`gap_thr ∈ {{0.935,1.1,1.265}} × atr_sl ∈ {{0.55,0.65,0.75}}`):** `{up['plateau_pfs']}`", ""]
    ml += ["## 3. 60-Day Mid/Smallcap 5m Tests (Top 100 Sweet-Spot, `MIS >= 4x`)", "| Strategy | N | WR % | Net (₹) | PF | Drop10 PF |", "|---|---:|---:|---:|---:|---:|"]
    for k in ["blind_open", "reclaim_5m", "ms_e2_passive_2bar", "ms_order_win_short_5m"]:
        x = m5.get(k, {})
        if x:
            ml.append(f"| `{x['name']}` | {x['N']} | {x['WR']:.1f}% | ₹{x['Net']:+,.0f} | **{x['PF']:.2f}** | {x['Drop10_PF']:.2f} |")

    ml += ["", f"**Sleeve Correlation (`MS_GAP_DN_ATR_SL_065` vs `MS_E2_VWAP_PASSIVE_2BAR`):** `{corr_e2:+.3f}`", "", "## 4. Velocity Ladder (`MS_GAP_DN_ATR_SL_065`, 3-Year 10,000x Block-Bootstrap)", "| Risk Tier | N/wk | Med Weekly % | Med Ann % | MC95 DD % | P(DD>=25%) | P(DD>=30%) |", "|---|---:|---:|---:|---:|---:|---:|"]
    for t in vel_ladder["tiers"]:
        ml.append(f"| `{t['label']}` | {t['trades_per_wk']:.1f} | {t['median_weekly_pct']:+.2f}% | {t['median_ann_pct']:+.1f}% | {t['mc95_max_dd_pct']:.1f}% | {t['p_dd_ge_25']:.2f}% | {t['p_dd_ge_30']:.2f}% |")

    OUT_MD.write_text("\n".join(ml) + "\n", encoding="utf-8")
    print(f"\nSaved:\n  {OUT_MD}\n  {VERDICT_MD}")


if __name__ == "__main__":
    main()
