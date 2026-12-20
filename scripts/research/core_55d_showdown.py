"""
Phase 8 Step 1 (FIXED PARITY): True Apples-to-Apples Full `intraday_core` 55-Day 5m Showdown.

Fixes the Phase 4 divergence where `core_55d_showdown.py` re-implemented a simplified
E1 loop (`N=97`) instead of calling `compute_5m_primitives()`, `compute_sector_rankings()`,
`compute_decoupled_macro()`, `evaluate_predictability_shield_v21()`, and
`evaluate_v21_engines()` directly (matching `run_v21_backtest.py` and live `Code.gs`).
"""

from __future__ import annotations

import json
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

from alpha_tournament import _calc_trade_pnl, _get_daily_atr_map, _simulate_5m_exit, compute_scorecard, load_combined_5m
from intraday_core import (
    anti_ruin_throttle,
    compute_5m_primitives,
    compute_decoupled_macro,
    compute_sector_rankings,
    evaluate_predictability_shield_v21,
    evaluate_v21_engines,
    get_session_timings,
    is_nse_expiry_day,
    size_vol_parity_v21,
)
from run_v21_backtest import SECTOR_IDX, UNIVERSE, get_eu_open_ist_min

IST = ZoneInfo("Asia/Kolkata")
DAILY_3YR_PATH = ROOT_DIR / "data" / "research" / "nse_daily_3yr.parquet"
OUT_JSON = ROOT_DIR / "reports" / "core_55d_showdown.json"
OUT_MD = ROOT_DIR / "reports" / "core_55d_showdown.md"


def _to_engine_bars(bars: List[Dict[str, Any]], d_str: str) -> List[Dict[str, Any]]:
    out = []
    for i, b in enumerate(bars):
        m = int(b["minutesIst"])
        out.append({
            "d": d_str,
            "dateStr": d_str,
            "minutesIst": m,
            "ts": f"{d_str} {m // 60:02d}:{m % 60:02d}:00",
            "o": float(b["o"]),
            "h": float(b["h"]),
            "l": float(b["l"]),
            "c": float(b["c"]),
            "v": float(b["v"]),
        })
    return out


def _enrich_vwap(bars: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    pv, vv, trs, out = 0.0, 0.0, [], []
    for i, b in enumerate(bars):
        tp = (b["h"] + b["l"] + b["c"]) / 3.0
        pv += tp * max(1.0, b["v"])
        vv += max(1.0, b["v"])
        pc = bars[i - 1]["c"] if i > 0 else b["o"]
        trs.append(max(b["h"] - b["l"], abs(b["h"] - pc), abs(b["l"] - pc)))
        out.append({**b, "vwap": pv / vv, "atr5": max(b["c"] * 0.002, float(np.mean(trs[-10:])))})
    return out


def run_showdown() -> Dict[str, Any]:
    daily_df = pd.read_parquet(DAILY_3YR_PATH)
    daily_atr_map = _get_daily_atr_map(daily_df)
    raw_bars, dates, adv_map = load_combined_5m()

    # Convert into intraday_core format
    by_sym_date: Dict[str, Dict[str, List[Dict[str, Any]]]] = defaultdict(dict)
    for sym, dmap in raw_bars.items():
        for d_str, blist in dmap.items():
            by_sym_date[sym][d_str] = _to_engine_bars(blist, d_str)

    # Precompute daily ATR map keyed by (sym_clean, date_str)
    print(f"Parity-Fixed Full-Core Showdown | dates={len(dates)} ({dates[0]}..{dates[-1]}) | universe={len(UNIVERSE)}")
    prim_memo: Dict[Tuple[str, str, int], Optional[Dict[str, Any]]] = {}

    def sim_real_core(
        name: str,
        enable_e1: bool = True,
        enable_e2: bool = False,
        enable_e3: bool = False,
        passive_ttl: int = 0,
        q_cutoff: float = 70.0,
        max_trades_day: int = 3,
    ) -> List[Dict[str, Any]]:
        equity = 100000.0
        peak_eq = 100000.0
        trades: List[Dict[str, Any]] = []

        for d_idx in range(1, len(dates)):
            d_str = dates[d_idx]
            prev_d = dates[d_idx - 1]
            nifty_today = by_sym_date.get("^NSEI", {}).get(d_str, [])
            nifty_prev = by_sym_date.get("^NSEI", {}).get(prev_d, [])
            if len(nifty_today) < 6 or not nifty_prev:
                continue
            mid_today = by_sym_date.get("^NSEMDCP50", {}).get(d_str, [])
            mid_prev = by_sym_date.get("^NSEMDCP50", {}).get(prev_d, [])
            vix_today = by_sym_date.get("^INDIAVIX", {}).get(d_str, [])
            vix_prev = by_sym_date.get("^INDIAVIX", {}).get(prev_d, [])
            exp_type = is_nse_expiry_day(d_str)
            eu_open_min = get_eu_open_ist_min(d_str)
            tim = get_session_timings(d_str)
            eod_min = int(tim["eod_flatten_min"])

            macro_prev = {}
            for m_sym in ["^NSEI", "^NSEBANK", "^NSEMDCP50", "ES=F", "NQ=F", "DX-Y.NYB", "BZ=F", "^TNX", "INR=X"]:
                pm = by_sym_date.get(m_sym, {}).get(prev_d, [])
                if pm:
                    macro_prev[m_sym] = pm[-1]["c"]
            sec_prev = {}
            for sec, isym in SECTOR_IDX.items():
                if isym:
                    sp = by_sym_date.get(isym, {}).get(prev_d, [])
                    if sp:
                        sec_prev[sec] = sp[-1]["c"]

            # Rolling PF (v24.2 parity: window=20, min=15)
            rp = [t["net"] for t in trades[-20:]]
            gp_r, gl_r = sum(x for x in rp if x > 0), abs(sum(x for x in rp if x < 0))
            roll_pf = (gp_r / gl_r) if (len(rp) >= 15 and gl_r > 0) else 1.5

            prev_gate: Dict[str, Any] = {}
            day_pnl = 0.0
            day_trades: List[Dict[str, Any]] = []
            active_pos: List[Dict[str, Any]] = []
            used_today: set[str] = set()

            for nb in nifty_today:
                clock = nb["minutesIst"]
                if clock < 560 or clock > 875:
                    continue
                active_pos = [p for p in active_pos if p["exit_min"] > clock]
                if len(day_trades) >= max_trades_day:
                    break
                throttle = anti_ruin_throttle(equity, roll_pf, peak_eq)
                if throttle["paper_only"]:
                    break

                n_up = nifty_prev + [b for b in nifty_today if b["minutesIst"] <= clock]
                m_up = mid_prev + [b for b in mid_today if b["minutesIst"] <= clock]
                vb = [b for b in vix_today if b["minutesIst"] <= clock]
                vc = vb[-1]["c"] if vb else (vix_prev[-1]["c"] if vix_prev else 15.0)
                vp = vix_prev[-1]["c"] if vix_prev else vc
                vchg = ((vc - vp) / vp) * 100.0 if vp > 0 else 0.0
                n_chg = ((n_up[-1]["c"] - nifty_prev[-1]["c"]) / nifty_prev[-1]["c"]) * 100.0

                sec_chg_now = {}
                for sec, isym in SECTOR_IDX.items():
                    sb = [b for b in by_sym_date.get(isym, {}).get(d_str, []) if b["minutesIst"] <= clock] if isym else []
                    if isym and sb and sec in sec_prev and sec_prev[sec] > 0:
                        sec_chg_now[sec] = ((sb[-1]["c"] - sec_prev[sec]) / sec_prev[sec]) * 100.0
                    else:
                        cc = []
                        for yf_s, (sn, _, _) in UNIVERSE.items():
                            if sn != sec:
                                continue
                            sc_clean = yf_s.replace(".NS", "")
                            sn_now = [b for b in by_sym_date.get(sc_clean, {}).get(d_str, []) if b["minutesIst"] <= clock]
                            sn_pr = by_sym_date.get(sc_clean, {}).get(prev_d, [])
                            if sn_now and sn_pr:
                                cc.append(((sn_now[-1]["c"] - sn_pr[-1]["c"]) / sn_pr[-1]["c"]) * 100.0)
                        sec_chg_now[sec] = sum(cc) / len(cc) if cc else n_chg

                sec_analysis = compute_sector_rankings(sec_chg_now, n_chg)
                macro_q = {}
                for m_sym, pc_m in macro_prev.items():
                    mb = [b for b in by_sym_date.get(m_sym, {}).get(d_str, []) if b["minutesIst"] <= clock]
                    macro_q[m_sym] = ((mb[-1]["c"] - pc_m) / pc_m) * 100.0 if (mb and pc_m > 0) else 0.0
                macro_dec = compute_decoupled_macro(macro_q, use_eu=(clock >= eu_open_min))

                consec_l = 0
                for t in reversed(day_trades):
                    if t["r_real"] <= -0.35:
                        consec_l += 1
                    else:
                        break

                gate = evaluate_predictability_shield_v21(
                    clock, d_str, n_up, m_up, {"price": vc, "chgPct": vchg},
                    sec_analysis, {"daily_pnl_inr": day_pnl, "consec_losses": consec_l}, prev_gate,
                )
                prev_gate = gate
                if gate["regime"] == "CASH_SHIELD":
                    continue
                max_slots = min(gate["core_slots"], throttle["max_slots"])
                if len(active_pos) >= max_slots:
                    continue

                open_secs = {p["sector"] for p in active_pos}
                cands = []
                for yf_s, (sector, industry, mcap_cr) in UNIVERSE.items():
                    sym = yf_s.replace(".NS", "")
                    if sym in used_today or sector in open_secs:
                        continue
                    s_today = by_sym_date.get(sym, {}).get(d_str, [])
                    s_prev = by_sym_date.get(sym, {}).get(prev_d, [])
                    up_now = [b for b in s_today if b["minutesIst"] <= clock]
                    fut = [b for b in s_today if b["minutesIst"] > clock]
                    if len(up_now) < 2 or len(fut) < 2:
                        continue

                    pk = (sym, d_str, clock)
                    if pk in prim_memo:
                        prim = prim_memo[pk]
                    else:
                        prev_multi = []
                        if d_idx >= 2:
                            prev_multi.extend(by_sym_date.get(sym, {}).get(dates[d_idx - 2], []))
                        prev_multi.extend(s_prev)
                        datr = daily_atr_map.get((sym, d_str), 2.5)
                        prim = compute_5m_primitives(prev_multi + up_now, d_str, s_prev[-1]["c"] if s_prev else s_today[0]["o"], datr, eu_open_min)
                        prim_memo[pk] = prim
                    if not prim:
                        continue

                    sig = evaluate_v21_engines(
                        symbol=sym, prim=prim, macro_decoupled=macro_dec, sector_analysis=sec_analysis,
                        gate_state=gate, thesis_card=None, expiry_type=exp_type, is_fno=True,
                        sector=sector, industry=industry, mcap_cr=mcap_cr, q_cutoff=q_cutoff,
                        expiry_rvol_min=2.2, eu_open_min=eu_open_min, v22_mode=False,
                        fix_official_rank=True, unstarve_q=False, unlock_top3_trend=True,
                        unlock_e3_steady=False, enable_e2=enable_e2, enable_e3=enable_e3,
                    )
                    if not sig:
                        continue
                    if not enable_e1 and sig["engine"].startswith("E1"):
                        continue
                    cands.append((sig, s_today, fut, prim, up_now))

                cands.sort(key=lambda x: x[0]["q_score"], reverse=True)
                for sig, s_today, fut, prim, up_now in cands:
                    if len(active_pos) >= max_slots or len(day_trades) >= max_trades_day:
                        break
                    if sig["sector"] in {p["sector"] for p in active_pos} or sig["symbol"] in used_today:
                        continue
                    d = sig["direction"]
                    fill_px = float(fut[0]["o"])
                    fill_idx = 0
                    if passive_ttl > 0:
                        sb = up_now[-1]
                        mid = (sb["h"] + sb["l"]) / 2.0
                        lvl = prim["or15_h"] if (d == "LONG" and sig["engine"] == "E1_ORB_DRIVE") else (prim["or15_l"] if sig["engine"] == "E1_ORB_DRIVE" else prim["vwap"])
                        lim = round(max(lvl * 1.0005, mid) if d == "LONG" else min(lvl * 0.9995, mid), 2)
                        ok = False
                        for off in range(min(passive_ttl, len(fut))):
                            tb = fut[off]
                            if (d == "LONG" and tb["l"] < lim) or (d == "SHORT" and tb["h"] > lim):
                                fill_px, fill_idx, ok = lim, off, True
                                break
                        if not ok:
                            continue

                    base_risk = max(650.0, min(1100.0, equity * 0.0095 * (1.0 if gate["regime"] == "TREND_FULL" else 0.80)))
                    risk_inr = base_risk * throttle["risk_mult"]
                    hhmm_fill = (fut[fill_idx]["minutesIst"] // 60) * 100 + (fut[fill_idx]["minutesIst"] % 60)
                    sz = size_vol_parity_v21(
                        entry_px=fill_px, sl_px=sig["sl_px"], gross_risk_inr=risk_inr,
                        max_leverage=throttle["max_leverage"], equity=equity, wide_thesis=sig["wide_thesis"],
                        direction=d, rem_atr_pct=sig["rem_atr_pct"], adv_inr=adv_map.get(sig["symbol"], 2e9), hhmm=hhmm_fill,
                    )
                    if not sz.get("ok"):
                        continue
                    fut_enr = _enrich_vwap(fut[fill_idx + 1:])
                    if not fut_enr:
                        continue
                    res = _simulate_5m_exit(
                        d, fill_px, sig["sl_px"], float(sz["t1_px"]), int(sz["qty"]),
                        fut_enr, eod_min, True, True, adv_map.get(sig["symbol"], 2e9), int(fut[fill_idx]["minutesIst"]),
                    )
                    r_real = res["net"] / max(1.0, int(sz["qty"]) * abs(fill_px - sig["sl_px"]))
                    equity += res["net"]
                    peak_eq = max(peak_eq, equity)
                    day_pnl += res["net"]
                    rec = {"date": d_str, "symbol": sig["symbol"], "sector": sig["sector"], "direction": d, "playbook": sig["engine"], "entry_px": fill_px, "qty": int(sz["qty"]), "r_real": round(r_real, 2), **res}
                    trades.append(rec)
                    day_trades.append(rec)
                    active_pos.append(rec)
                    used_today.add(sig["symbol"])
        return trades

    specs = [
        ("REAL_V24_2_E1_ONLY", dict(enable_e1=True, enable_e2=False, enable_e3=False)),
        ("REAL_E2_VWAP_ONLY", dict(enable_e1=False, enable_e2=True, enable_e3=False)),
        ("REAL_E1_PLUS_E2_COMBINED", dict(enable_e1=True, enable_e2=True, enable_e3=False)),
        ("REAL_E1_PASSIVE_2BAR_RETEST", dict(enable_e1=True, enable_e2=False, enable_e3=False, passive_ttl=2)),
        ("REAL_E2_PASSIVE_2BAR_RETEST", dict(enable_e1=False, enable_e2=True, enable_e3=False, passive_ttl=2)),
    ]

    scorecards = {}
    daily_series = {}
    for nm, kw in specs:
        tr = sim_real_core(nm, **kw)
        sc = compute_scorecard(nm, f"true_core_5m_{len(dates)}d", tr, n_trials=len(specs))
        scorecards[nm] = sc
        ds = pd.Series(0.0, index=dates)
        for t in tr:
            if t["date"] in ds.index:
                ds[t["date"]] += t["net"]
        daily_series[nm] = ds
        print(f"  [{nm}] N={sc['N']} WR={sc['WR']}% Net=Rs{sc['Net']:+.0f} PF={sc['PF']} Sharpe={sc['Sharpe']} DD={sc['MaxDD_Pct']}%")

    corr_keys = ["REAL_V24_2_E1_ONLY", "REAL_E2_VWAP_ONLY"]
    cdf = pd.DataFrame({k: daily_series[k] for k in corr_keys}).corr().round(3).fillna(0.0)
    out = {
        "generated_ist": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"),
        "parity_note": "Calls exact intraday_core: compute_5m_primitives + compute_sector_rankings + compute_decoupled_macro + evaluate_predictability_shield_v21 + evaluate_v21_engines + size_vol_parity_v21",
        "dates_count": len(dates),
        "date_min": dates[0],
        "date_max": dates[-1],
        "scorecards": scorecards,
        "sleeve_daily_corr": cdf.to_dict(),
        "daily_pnl_series": {k: {d: round(float(v), 2) for d, v in s.items()} for k, s in daily_series.items()},
    }
    OUT_JSON.write_text(json.dumps(out, indent=2), encoding="utf-8")

    lines = [
        "# Phase 8 Step 1 (Parity-Fixed) — True Full-Core 55-Day 5m Showdown",
        "",
        f"**Dates:** `{dates[0]}` .. `{dates[-1]}` (`{len(dates)}` trading days) | **Exact `intraday_core` Parity**",
        "",
        "| Portfolio | N | WR % | Gross (₹) | Friction (₹) | Net (₹) | PF | Sharpe | DSR | 2x Slip Net | DropTop10 PF | MaxDD % | MC95 DD% |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for sc in scorecards.values():
        lines.append(f"| `{sc['name']}` | {sc['N']} | {sc['WR']:.1f}% | ₹{sc['Gross']:+,.0f} | ₹{sc['Friction']:,.0f} | **₹{sc['Net']:+,.0f}** | **{sc['PF']:.2f}** | {sc['Sharpe']:.2f} | {sc['DSR']:.3f} | ₹{sc['Slip2x_Net']:+,.0f} | {sc['DropTop10_PF']:.2f} | {sc['MaxDD_Pct']:.2f}% | {sc['MC95_DD_Pct']:.2f}% |")
    lines += ["", f"**Daily Correlation (`E1` vs `E2`):** `{cdf.iloc[0, 1]:+.3f}`"]
    OUT_MD.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Saved parity-fixed showdown -> {OUT_MD}")
    return out


if __name__ == "__main__":
    run_showdown()
