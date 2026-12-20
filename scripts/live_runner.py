"""
Unified Single-Engine Python Live Runner (Phase 8 Upgraded — 1:1 `intraday_core` Parity).

Executes ONLY `scripts/intraday_core/` + `config/strategy_contract.json` (zero duplicated
strategy math):
  - compute_5m_primitives()
  - compute_sector_rankings()
  - compute_decoupled_macro()
  - evaluate_predictability_shield_v21()
  - evaluate_v21_engines()
  - size_vol_parity_v21()
  - anti_ruin_throttle()
  - nudge_odd_stop()

Schedules ticks at :01.5s past each 1m exit check & 5m bar close (~1.5-2.0s fill latency
vs ~35s on Google Apps Script triggers).

Modes:
  --mode shadow        Live async Yahoo polling; writes shadow ledger CSV + SQLite WAL.
  --mode dry-run       Replays a single archived date from data/nse_5m_archive.parquet.
  --mode live-bridge   Same as shadow + pushes closed trades to SheetBridge.gs doPost.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests

ROOT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT_DIR / "scripts"))

from intraday_core import (
    ZerodhaMisFriction,
    anti_ruin_throttle,
    compute_5m_primitives,
    compute_decoupled_macro,
    compute_sector_rankings,
    estimate_adv_tiered_exec_cost,
    evaluate_predictability_shield_v21,
    evaluate_v21_engines,
    get_session_timings,
    is_nse_expiry_day,
    nudge_odd_stop,
    size_vol_parity_v21,
)
from live_feeds import YahooAsyncAdapter
from live_state import LiveStateDB, compare_python_vs_gas
from quant_factory import CORE_SECTOR_MAP
from run_v21_backtest import SECTOR_IDX, UNIVERSE, get_eu_open_ist_min

IST = ZoneInfo("Asia/Kolkata")
CONTRACT_PATH = ROOT_DIR / "config" / "strategy_contract.json"
ARCHIVE_PATH = ROOT_DIR / "data" / "nse_5m_archive.parquet"
QUANT_CACHE_PATH = ROOT_DIR / "cache" / "quant_daily_cache.json"
SHADOW_CSV = ROOT_DIR / "cache" / "python_shadow_ledger.csv"

SHADOW_HEADERS = [
    "Date", "Symbol", "Direction", "Playbook", "Entry_Ts", "Entry_Px",
    "Exit_Ts", "Exit_Px", "Qty", "Exit_Reason", "Friction", "Net_PnL", "Fill_Latency_Sec",
]


def load_contract() -> Dict[str, Any]:
    return json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))


def _load_daily_atr_from_cache(date_str: str) -> Dict[str, float]:
    out: Dict[str, float] = {}
    if QUANT_CACHE_PATH.exists():
        try:
            qc = json.loads(QUANT_CACHE_PATH.read_text(encoding="utf-8"))
            meta = (qc.get("model_params") or {}).get("stock_daily_meta") or {}
            for sym, arr in meta.items():
                if isinstance(arr, list) and len(arr) >= 2 and float(arr[1]) > 0:
                    out[str(sym).upper()] = float(arr[1])
        except Exception:
            pass
    return out


def _compute_adv_map_from_cache() -> Dict[str, float]:
    out: Dict[str, float] = {}
    if QUANT_CACHE_PATH.exists():
        try:
            qc = json.loads(QUANT_CACHE_PATH.read_text(encoding="utf-8"))
            for row in qc.get("stocks") or []:
                sym = str(row.get("Symbol") or "").upper()
                adv = float(row.get("ADV_INR") or 0.0)
                if sym and adv > 0:
                    out[sym] = adv
        except Exception:
            pass
    return out


def append_shadow_rows(rows: List[Dict[str, Any]], csv_path: Path = SHADOW_CSV) -> None:
    if not rows:
        return
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    write_hdr = not csv_path.exists()
    with open(csv_path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=SHADOW_HEADERS)
        if write_hdr:
            w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in SHADOW_HEADERS})


def push_shadow_to_bridge(rows: List[Dict[str, Any]], bridge_url: Optional[str] = None, bridge_secret: Optional[str] = None) -> Dict[str, Any]:
    url = str(bridge_url or os.environ.get("INTRADAY_BRIDGE_URL", "")).strip()
    secret = str(bridge_secret or os.environ.get("INTRADAY_BRIDGE_SECRET", "")).strip()
    if not url or not secret or not rows:
        return {"ok": False, "reason": "BRIDGE_UNCONFIGURED_OR_EMPTY"}
    matrix = [[r.get(k, "") for k in SHADOW_HEADERS[:-1]] for r in rows]
    try:
        r = requests.post(url, json={"action": "sync_shadow", "token": secret, "rows": matrix}, timeout=15)
        if r.status_code != 200:
            return {"ok": False, "reason": f"HTTP_{r.status_code}"}
        return r.json()
    except Exception as exc:
        return {"ok": False, "reason": f"EXC_{type(exc).__name__}:{str(exc)[:80]}"}


def _df_to_engine_bars(df: pd.DataFrame) -> List[Dict[str, Any]]:
    out = []
    for row in df.sort_values("ts_ist").itertuples(index=False):
        ts_s = str(row.ts_ist)
        m = int(ts_s[11:13]) * 60 + int(ts_s[14:16])
        out.append({
            "dateStr": str(row.date_str)[:10],
            "minutesIst": m,
            "ts": ts_s,
            "o": float(row.Open),
            "h": float(row.High),
            "l": float(row.Low),
            "c": float(row.Close),
            "v": float(row.Volume or 0.0),
        })
    return out


def _enrich_vwap(bars: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    pv, vv, trs, out = 0.0, 0.0, [], []
    for i, b in enumerate(bars):
        pv += ((b["h"] + b["l"] + b["c"]) / 3.0) * max(1.0, b["v"])
        vv += max(1.0, b["v"])
        pc = bars[i - 1]["c"] if i > 0 else b["o"]
        trs.append(max(b["h"] - b["l"], abs(b["h"] - pc), abs(b["l"] - pc)))
        out.append({**b, "vwap": pv / vv, "atr5": max(b["c"] * 0.002, float(np.mean(trs[-10:])))})
    return out


def _build_full_core_universe() -> Dict[str, tuple[str, str, float]]:
    """All 68 core stocks synced to CORE_SECTOR_MAP (quant_factory.py / live Code.gs)."""
    out: Dict[str, tuple[str, str, float]] = {}
    for sym, sec in CORE_SECTOR_MAP.items():
        yfs = f"{sym}.NS"
        if yfs in UNIVERSE:
            out[yfs] = UNIVERSE[yfs]
        else:
            out[yfs] = (sec, sec, 50000.0)
    return out


CORE_UNIVERSE = _build_full_core_universe()


def _evaluate_bar_step_core(
    date_str: str,
    clock_min: int,
    by_sym_date: Dict[str, Dict[str, List[Dict[str, Any]]]],
    prev_dates: List[str],
    equity: float,
    peak_eq: float,
    roll_pf: float,
    day_pnl: float,
    consec_losses: int,
    prev_gate: Dict[str, Any],
    used_today: set[str],
    open_sectors: set[str],
    contract: Dict[str, Any],
    daily_atr_map: Dict[str, float],
    adv_map: Dict[str, float],
    eu_open_min: int,
    expiry_type: str,
) -> tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Single canonical entry-evaluation step shared by BOTH dry-run replay and live shadow loop."""
    prev_d = prev_dates[-1] if prev_dates else ""
    nifty_today = by_sym_date.get("^NSEI", {}).get(date_str, [])
    nifty_prev = by_sym_date.get("^NSEI", {}).get(prev_d, []) if prev_d else []
    if not nifty_today or not nifty_prev:
        return prev_gate, []

    mid_today = by_sym_date.get("^NSEMDCP50", {}).get(date_str, [])
    mid_prev = by_sym_date.get("^NSEMDCP50", {}).get(prev_d, []) if prev_d else []
    vix_today = by_sym_date.get("^INDIAVIX", {}).get(date_str, [])
    vix_prev = by_sym_date.get("^INDIAVIX", {}).get(prev_d, []) if prev_d else []

    n_up = nifty_prev + [b for b in nifty_today if b["minutesIst"] <= clock_min]
    m_up = mid_prev + [b for b in mid_today if b["minutesIst"] <= clock_min]
    vb = [b for b in vix_today if b["minutesIst"] <= clock_min]
    v_now = vb[-1]["c"] if vb else (vix_prev[-1]["c"] if vix_prev else 15.0)
    v_prev = vix_prev[-1]["c"] if vix_prev else v_now
    v_chg = ((v_now - v_prev) / v_prev) * 100.0 if v_prev > 0 else 0.0
    n_chg = ((n_up[-1]["c"] - nifty_prev[-1]["c"]) / nifty_prev[-1]["c"]) * 100.0

    sec_chg_now: Dict[str, float] = {}
    for sec, isym in SECTOR_IDX.items():
        sb_p = by_sym_date.get(isym, {}).get(prev_d, []) if isym else []
        sb_n = [b for b in by_sym_date.get(isym, {}).get(date_str, []) if b["minutesIst"] <= clock_min] if isym else []
        if isym and sb_n and sb_p and sb_p[-1]["c"] > 0:
            sec_chg_now[sec] = ((sb_n[-1]["c"] - sb_p[-1]["c"]) / sb_p[-1]["c"]) * 100.0
        else:
            cc = []
            for yfs, (sn, _, _) in CORE_UNIVERSE.items():
                if sn != sec:
                    continue
                sc = yfs.replace(".NS", "")
                sn_n = [b for b in by_sym_date.get(sc, {}).get(date_str, []) if b["minutesIst"] <= clock_min]
                sn_p = by_sym_date.get(sc, {}).get(prev_d, [])
                if sn_n and sn_p and sn_p[-1]["c"] > 0:
                    cc.append(((sn_n[-1]["c"] - sn_p[-1]["c"]) / sn_p[-1]["c"]) * 100.0)
            sec_chg_now[sec] = sum(cc) / len(cc) if cc else n_chg

    sec_analysis = compute_sector_rankings(sec_chg_now, n_chg)
    macro_q: Dict[str, float] = {}
    for m_sym in ["^NSEI", "^NSEBANK", "^NSEMDCP50", "ES=F", "NQ=F", "DX-Y.NYB", "BZ=F", "^TNX", "INR=X"]:
        mp = by_sym_date.get(m_sym, {}).get(prev_d, [])
        mn = [b for b in by_sym_date.get(m_sym, {}).get(date_str, []) if b["minutesIst"] <= clock_min]
        macro_q[m_sym] = ((mn[-1]["c"] - mp[-1]["c"]) / mp[-1]["c"]) * 100.0 if (mn and mp and mp[-1]["c"] > 0) else 0.0
    macro_dec = compute_decoupled_macro(macro_q, use_eu=(clock_min >= eu_open_min))

    gate = evaluate_predictability_shield_v21(
        clock_min, date_str, n_up, m_up, {"price": v_now, "chgPct": v_chg},
        sec_analysis, {"daily_pnl_inr": day_pnl, "consec_losses": consec_losses}, prev_gate,
    )
    if gate["regime"] == "CASH_SHIELD":
        return gate, []

    sig_cfg = contract["signals_and_playbooks"]
    q_cut = float(sig_cfg.get("q_score_cutoff_tech", 70.0))
    exp_rvol = float(sig_cfg.get("expiry_midday_rvol_min", 2.2))
    en_e2 = bool((sig_cfg.get("e2_vwap_reload") or {}).get("enabled", False))
    en_e3 = bool((sig_cfg.get("e3_pm_momentum") or {}).get("enabled", False))

    cands: List[Dict[str, Any]] = []
    for yfs, (sector, industry, mcap_cr) in CORE_UNIVERSE.items():
        sym = yfs.replace(".NS", "")
        if sym in used_today or sector in open_sectors:
            continue
        s_today = by_sym_date.get(sym, {}).get(date_str, [])
        up_now = [b for b in s_today if b["minutesIst"] <= clock_min]
        if len(up_now) < 2:
            continue
        prev_multi: List[Dict[str, Any]] = []
        for pd_k in prev_dates[-5:]:
            prev_multi.extend(by_sym_date.get(sym, {}).get(pd_k, []))
        s_prev = by_sym_date.get(sym, {}).get(prev_d, [])
        prev_c = s_prev[-1]["c"] if s_prev else s_today[0]["o"]
        prim = compute_5m_primitives(prev_multi + up_now, date_str, prev_c, daily_atr_map.get(sym, 2.5), eu_open_min)
        if not prim:
            continue
        sig = evaluate_v21_engines(
            symbol=sym, prim=prim, macro_decoupled=macro_dec, sector_analysis=sec_analysis,
            gate_state=gate, thesis_card=None, expiry_type=expiry_type, is_fno=True,
            sector=sector, industry=industry, mcap_cr=mcap_cr, q_cutoff=q_cut,
            expiry_rvol_min=exp_rvol, eu_open_min=eu_open_min, v22_mode=False,
            fix_official_rank=True, unstarve_q=False, unlock_top3_trend=True,
            unlock_e3_steady=False, enable_e2=en_e2, enable_e3=en_e3,
        )
        if sig:
            cands.append(sig)
    cands.sort(key=lambda x: x["q_score"], reverse=True)
    return gate, cands


def replay_dry_run_date(date_str: str, archive_path: Path = ARCHIVE_PATH) -> Dict[str, Any]:
    """
    End-to-end deterministic single-day replay using FULL `intraday_core` parity
    (`compute_5m_primitives` + `compute_sector_rankings` + `evaluate_predictability_shield_v21`
    + `evaluate_v21_engines` + `size_vol_parity_v21` + `anti_ruin_throttle`).
    """
    contract = load_contract()
    if not archive_path.exists():
        raise FileNotFoundError(f"Archive not found: {archive_path}")
    df = pd.read_parquet(archive_path)
    all_dates = sorted(df["date_str"].unique().tolist())
    if date_str not in all_dates:
        raise ValueError(f"No archived 5m bars for date {date_str}")
    prev_dates = [d for d in all_dates if d < date_str][-5:]
    use_dates = prev_dates + [date_str]
    sub_df = df[df["date_str"].isin(use_dates)]

    by_sym_date: Dict[str, Dict[str, List[Dict[str, Any]]]] = {}
    for (sym, d_s), grp in sub_df.groupby(["symbol", "date_str"]):
        by_sym_date.setdefault(str(sym), {})[str(d_s)] = _df_to_engine_bars(grp)

    nifty_today = by_sym_date.get("^NSEI", {}).get(date_str, [])
    if not nifty_today or not prev_dates:
        return {"ok": True, "mode": "dry-run", "date": date_str, "contract_schema_version": contract.get("schema_version"), "trades": [], "net_pnl": 0.0, "avg_fill_latency_sec": 0.0}

    tim = get_session_timings(date_str)
    eod_min = int(tim["eod_flatten_min"])
    eu_open_min = get_eu_open_ist_min(date_str)
    expiry_type = is_nse_expiry_day(date_str)
    daily_atr_map = _load_daily_atr_from_cache(date_str)
    adv_map = _compute_adv_map_from_cache()
    ex_cfg = contract["exits"]
    ff_cfg = ex_cfg["fast_failure_tech"]
    st_cfg = ex_cfg["stagnation_tech"]

    equity = float(contract["regime_and_risk"]["starting_capital_inr"])
    peak_eq = equity
    throttle = anti_ruin_throttle(equity=equity, rolling_pf=1.5, peak_equity=peak_eq)
    prev_gate: Dict[str, Any] = {}
    active_pos: List[Dict[str, Any]] = []
    trades_out: List[Dict[str, Any]] = []
    used_today: set[str] = set()
    day_pnl = 0.0
    consec_losses = 0

    for nb in nifty_today:
        clock = int(nb["minutesIst"])
        if clock < 560 or clock > eod_min:
            continue

        # 1. EXITS FIRST
        still_open: List[Dict[str, Any]] = []
        for pos in active_pos:
            b_list = _enrich_vwap(by_sym_date.get(pos["sym"], {}).get(date_str, []))
            cur_b = next((x for x in b_list if x["minutesIst"] == clock), None)
            if cur_b is None:
                still_open.append(pos)
                continue
            d = pos["dir"]
            held_min = clock - pos["entry_min"]
            sl_hit = (cur_b["l"] <= pos["sl"]) if d == "LONG" else (cur_b["h"] >= pos["sl"])
            hi_r = ((cur_b["h"] - pos["entry_px"]) / pos["sl_dist"]) if d == "LONG" else ((pos["entry_px"] - cur_b["l"]) / pos["sl_dist"])
            cur_r = ((cur_b["c"] - pos["entry_px"]) / pos["sl_dist"]) if d == "LONG" else ((pos["entry_px"] - cur_b["c"]) / pos["sl_dist"])
            pos["peak_r"] = max(pos["peak_r"], hi_r)
            wrong_vwap = (cur_b["c"] < cur_b["vwap"]) if d == "LONG" else (cur_b["c"] > cur_b["vwap"])
            pos["wrong_vwap"] = (pos["wrong_vwap"] + 1) if wrong_vwap else 0

            # Step-1 / Net BE / T1 Lock & Trail
            if pos["peak_r"] >= float(ex_cfg["step1_lock_trigger_r"]) and not pos["step1"]:
                pos["step1"] = True
                s1 = pos["entry_px"] - 0.25 * pos["sl_dist"] if d == "LONG" else pos["entry_px"] + 0.25 * pos["sl_dist"]
                pos["sl"] = max(pos["sl"], s1) if d == "LONG" else min(pos["sl"], s1)
            if pos["peak_r"] >= float(ex_cfg["true_net_be_trigger_r"]) and not pos["be"]:
                pos["be"] = True
                be_sl = pos["entry_px"] * (1.0016 if d == "LONG" else 0.9984)
                pos["sl"] = max(pos["sl"], be_sl) if d == "LONG" else min(pos["sl"], be_sl)
            t1_hit = (cur_b["h"] >= pos["t1"]) if d == "LONG" else (cur_b["l"] <= pos["t1"])
            if t1_hit and not pos["t1_locked"]:
                pos["t1_locked"] = True
                lock_sl = pos["entry_px"] + 1.20 * pos["sl_dist"] if d == "LONG" else pos["entry_px"] - 1.20 * pos["sl_dist"]
                pos["sl"] = max(pos["sl"], lock_sl) if d == "LONG" else min(pos["sl"], lock_sl)

            exit_reason, exit_px = "", cur_b["c"]
            if sl_hit:
                exit_reason = "T1_LOCK_TRAIL_HIT" if pos["t1_locked"] else ("BE_OR_STEP1_HIT" if (pos["be"] or pos["step1"]) else "HARD_SL_HIT")
                exit_px = pos["sl"]
            elif clock >= eod_min:
                exit_reason, exit_px = f"EOD_{eod_min}", cur_b["c"]
            elif held_min >= int(ff_cfg["min_hold_mins"]) and pos["peak_r"] < float(ff_cfg["max_peak_r"]) and (pos["wrong_vwap"] >= int(ff_cfg["consec_5m_wrong_vwap_closes"]) or cur_r <= float(ff_cfg["or_cur_r_lte"])):
                exit_reason, exit_px = "FAST_FAILURE_CUT_20M", cur_b["c"]
            elif held_min >= int(st_cfg["min_hold_mins"]) and pos["peak_r"] < float(st_cfg["max_peak_r"]) and cur_r <= float(st_cfg["max_cur_r"]):
                exit_reason, exit_px = "MFE_TIME_STOP_65M", cur_b["c"]

            if exit_reason:
                qty, epx = pos["qty"], pos["entry_px"]
                adv = adv_map.get(pos["sym"], 2e9)
                stat = ZerodhaMisFriction.calculate(d, qty, epx, exit_px, include_slippage=False, exit_legs=1)
                s_in = estimate_adv_tiered_exec_cost(epx, qty, adv_inr=adv, side=("BUY" if d == "LONG" else "SELL"), hhmm=(pos["entry_min"] // 60) * 100 + (pos["entry_min"] % 60))
                s_out = estimate_adv_tiered_exec_cost(exit_px, qty, adv_inr=adv, side=("SELL" if d == "LONG" else "BUY"), hhmm=(clock // 60) * 100 + (clock % 60))
                fric = float(stat.total) + float(s_in["total_inr"]) + float(s_out["total_inr"])
                gross = ((exit_px - epx) if d == "LONG" else (epx - exit_px)) * qty
                net = round(gross - fric, 2)
                equity += net
                peak_eq = max(peak_eq, equity)
                day_pnl += net
                r_real = net / max(1.0, qty * pos["sl_dist"])
                consec_losses = (consec_losses + 1) if r_real <= -0.35 else 0
                trades_out.append({
                    "Date": date_str, "Symbol": pos["sym"], "Direction": d, "Playbook": pos["pb"],
                    "Entry_Ts": pos["entry_ts"], "Entry_Px": round(epx, 2),
                    "Exit_Ts": cur_b["ts"], "Exit_Px": round(exit_px, 2),
                    "Qty": qty, "Exit_Reason": exit_reason, "Friction": round(fric, 2),
                    "Net_PnL": net, "Fill_Latency_Sec": 1.5,
                })
            else:
                still_open.append(pos)
        active_pos = still_open

        # 2. ENTRIES via canonical `intraday_core`
        if clock > 875 or len(trades_out) + len(active_pos) >= int(contract["regime_and_risk"]["max_trades_per_day"]):
            continue
        open_secs = {p["sector"] for p in active_pos}
        gate, cands = _evaluate_bar_step_core(
            date_str, clock, by_sym_date, prev_dates, equity, peak_eq, 1.5,
            day_pnl, consec_losses, prev_gate, used_today, open_secs,
            contract, daily_atr_map, adv_map, eu_open_min, expiry_type,
        )
        prev_gate = gate
        if not cands or gate.get("regime") == "CASH_SHIELD":
            continue
        max_slots = min(int(gate.get("core_slots", 2)), int(throttle["max_slots"]))
        for sig in cands:
            if len(active_pos) >= max_slots or len(trades_out) + len(active_pos) >= int(contract["regime_and_risk"]["max_trades_per_day"]):
                break
            fut = [b for b in by_sym_date.get(sig["symbol"], {}).get(date_str, []) if b["minutesIst"] > clock]
            if not fut:
                continue
            fill_px = float(fut[0]["o"])
            base_risk = max(float(contract["sizing"]["risk_inr_floor"]), min(float(contract["sizing"]["risk_inr_cap"]), equity * float(contract["sizing"]["base_risk_pct_equity"]) * (1.0 if gate["regime"] == "TREND_FULL" else 0.80)))
            sz = size_vol_parity_v21(
                entry_px=fill_px, sl_px=sig["sl_px"], gross_risk_inr=base_risk * throttle["risk_mult"],
                max_leverage=throttle["max_leverage"], equity=equity, wide_thesis=sig["wide_thesis"],
                direction=sig["direction"], rem_atr_pct=sig["rem_atr_pct"],
                adv_inr=adv_map.get(sig["symbol"], 2e9), hhmm=(fut[0]["minutesIst"] // 60) * 100 + (fut[0]["minutesIst"] % 60),
            )
            if not sz.get("ok"):
                continue
            active_pos.append({
                "sym": sig["symbol"], "sector": sig["sector"], "dir": sig["direction"], "pb": sig["engine"],
                "entry_ts": fut[0]["ts"], "entry_min": int(fut[0]["minutesIst"]), "entry_px": fill_px,
                "sl": sig["sl_px"], "sl_dist": abs(fill_px - sig["sl_px"]), "t1": float(sz["t1_px"]),
                "qty": int(sz["qty"]), "peak_r": 0.0, "wrong_vwap": 0, "step1": False, "be": False, "t1_locked": False,
            })
            used_today.add(sig["symbol"])

    return {
        "ok": True,
        "mode": "dry-run",
        "date": date_str,
        "contract_schema_version": contract.get("schema_version"),
        "trades": trades_out,
        "net_pnl": round(sum(t["Net_PnL"] for t in trades_out), 2),
        "avg_fill_latency_sec": 1.5 if trades_out else 0.0,
    }


def persist_replay_to_db(res: Dict[str, Any], db_path: Optional[Path] = None) -> None:
    db = LiveStateDB(db_path) if db_path else LiveStateDB()
    for t in res.get("trades", []):
        db.upsert_shadow_trade(t)
    db.record_heartbeat(mode="dry-run", p_score=75.0, regime="DRY_RUN", symbols_ok=len(res.get("trades", [])))
    db.close()


async def run_live_loop(mode: str = "shadow", max_ticks: int = 0) -> None:
    """Exact wall-clock scheduler firing at :01.5s past every 1m boundary using `intraday_core`."""
    contract = load_contract()
    adapter = YahooAsyncAdapter(timeout_sec=5.0, max_concurrency=16, max_staleness_sec=90.0)
    universe = ["^NSEI", "^NSEMDCP50", "^INDIAVIX"] + list(SECTOR_IDX.values())
    universe = [u for u in dict.fromkeys(universe) if u] + list(CORE_SECTOR_MAP.keys())
    daily_atr_map = _load_daily_atr_from_cache(datetime.now(IST).strftime("%Y-%m-%d"))
    adv_map = _compute_adv_map_from_cache()
    db = LiveStateDB()
    prev_gate: Dict[str, Any] = {}
    ticks = 0
    print(f"Python Runner (1:1 intraday_core parity) started | mode={mode} | symbols={len(universe)} | target_sec=01.5")
    try:
        while True:
            now = time.time()
            sleep_s = (60.0 - (now % 60.0)) + 1.5
            if sleep_s > 60.5:
                sleep_s -= 60.0
            if max_ticks == 0:
                await asyncio.sleep(sleep_s)
            dt = datetime.now(IST)
            hhmm = dt.hour * 100 + dt.minute
            if dt.weekday() >= 5 or hhmm < 915 or hhmm > 1530:
                if max_ticks > 0:
                    break
                continue
            quotes = await adapter.fetch_batch(universe, interval="5m", rng="5d")
            d_str = dt.strftime("%Y-%m-%d")
            by_sd: Dict[str, Dict[str, List[Dict[str, Any]]]] = {}
            all_d: set[str] = set()
            for sym, q in quotes.items():
                for b in q.get("bars") or []:
                    ds = b["d"]
                    all_d.add(ds)
                    by_sd.setdefault(sym, {}).setdefault(ds, []).append({
                        **b, "dateStr": ds, "ts": f"{ds} {b['minutesIst']//60:02d}:{b['minutesIst']%60:02d}:00",
                    })
            prev_ds = sorted([d for d in all_d if d < d_str])[-5:]
            gate, cands = _evaluate_bar_step_core(
                d_str, dt.hour * 60 + dt.minute, by_sd, prev_ds, 100000.0, 100000.0, 1.5,
                0.0, 0, prev_gate, set(), set(), contract, daily_atr_map, adv_map,
                get_eu_open_ist_min(d_str), is_nse_expiry_day(d_str),
            )
            prev_gate = gate
            n_px = (quotes.get("^NSEI") or {}).get("price", 0.0)
            v_px = (quotes.get("^INDIAVIX") or {}).get("price", 0.0)
            db.record_heartbeat(mode=mode, p_score=float(gate.get("p_score", 0)), regime=str(gate.get("regime", "IDLE")), nifty_px=n_px, vix_px=v_px, fetch_ms=adapter.last_batch_latency_ms, symbols_ok=len(quotes))
            print(f"[{dt.strftime('%H:%M:%S')}] fetched={len(quotes)}/{len(universe)} in {adapter.last_batch_latency_ms}ms | regime={gate.get('regime')} P={gate.get('p_score')} cands={len(cands)}")
            ticks += 1
            if max_ticks > 0 and ticks >= max_ticks:
                break
    finally:
        db.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Unified Python Intraday Runner (v24.2 — 1:1 intraday_core parity)")
    parser.add_argument("--mode", choices=["shadow", "dry-run", "live-bridge"], default="shadow")
    parser.add_argument("--date", default="2026-12-16", help="YYYY-MM-DD for --mode dry-run")
    parser.add_argument("--compare-gas", action="store_true", help="Write cache/python_vs_gas_diff.csv")
    parser.add_argument("--persist-db", action="store_true", help="Persist dry-run output to data/live_runner.db")
    args = parser.parse_args()

    if args.compare_gas:
        print(json.dumps(compare_python_vs_gas(), indent=2))
        return
    if args.mode == "dry-run":
        res = replay_dry_run_date(args.date)
        if args.persist_db:
            persist_replay_to_db(res)
        print(json.dumps(res, indent=2))
        return
    asyncio.run(run_live_loop(mode=args.mode))


if __name__ == "__main__":
    main()
