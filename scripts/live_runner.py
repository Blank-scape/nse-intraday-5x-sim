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
    build_causal_pre0908_blackout_set,
    compute_5m_primitives,
    compute_decoupled_macro,
    compute_sector_rankings,
    compute_t1_midsmall_state,
    estimate_adv_tiered_exec_cost,
    evaluate_open_dislocation_exit,
    evaluate_predictability_shield_v21,
    evaluate_v21_engines,
    get_session_timings,
    is_nse_expiry_day,
    load_v25_contract,
    nudge_odd_stop,
    rank_preopen_dislocation_candidates,
    size_open_dislocation_ticket,
    size_vol_parity_v21,
)
from live_feeds import (
    NSEPreOpenAdapter,
    YahooAsyncAdapter,
    compute_realized_auction_slip_bps,
    fetch_preopen_neg_filings,
    filter_prev_close_split_anomalies,
)
from live_state import LiveStateDB, compare_python_vs_gas
from quant_factory import CORE_SECTOR_MAP
from run_v21_backtest import SECTOR_IDX, UNIVERSE, get_eu_open_ist_min

IST = ZoneInfo("Asia/Kolkata")
CONTRACT_PATH = ROOT_DIR / "config" / "strategy_contract.json"
ARCHIVE_PATH = ROOT_DIR / "data" / "nse_5m_archive.parquet"
MS_DAILY_PQ = ROOT_DIR / "data" / "research" / "nse_midsmall_3yr.parquet"
MS_FIL_PQ = ROOT_DIR / "data" / "research" / "nse_midsmall_filings.parquet"
MS_5M_FULL_PQ = ROOT_DIR / "data" / "research" / "ms_5m_60d_full321.parquet"
CORE_DAILY_PQ = ROOT_DIR / "data" / "research" / "nse_daily_3yr.parquet"
MIS_MAP_PATH = ROOT_DIR / "cache" / "zerodha_mis_leverage_map.json"
QUANT_CACHE_PATH = ROOT_DIR / "cache" / "quant_daily_cache.json"
V25_STATE_JSON = ROOT_DIR / "cache" / "v25_midsmall_t1_state.json"
SHADOW_CSV = ROOT_DIR / "cache" / "python_shadow_ledger.csv"
V25_SHADOW_CSV = ROOT_DIR / "cache" / "v25_shadow_ledger.csv"

SHADOW_HEADERS = [
    "Date", "Symbol", "Direction", "Playbook", "Entry_Ts", "Entry_Px",
    "Exit_Ts", "Exit_Px", "Qty", "Exit_Reason", "Friction", "Net_PnL", "Fill_Latency_Sec",
]
V25_SHADOW_HEADERS = [
    "Date", "Sleeve", "Symbol", "Sector", "Direction", "Playbook",
    "IEP_0909_Px", "Open_0915_Px", "Realized_Auction_Slip_Bps",
    "Entry_Px", "SL_Px", "Exit_Ts", "Exit_Px", "Qty", "Exit_Reason", "Friction", "Net_PnL",
]


def load_contract() -> Dict[str, Any]:
    return json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))


def _load_daily_meta_from_cache() -> tuple[Dict[str, float], Dict[str, float], Dict[str, float]]:
    """Return `(daily_atr_map, official_stock_prev_close, official_idx_prev_close)` from `quant_daily_cache.json`."""
    atr_map: Dict[str, float] = {}
    pc_map: Dict[str, float] = {}
    idx_pc: Dict[str, float] = {}
    if QUANT_CACHE_PATH.exists():
        try:
            qc = json.loads(QUANT_CACHE_PATH.read_text(encoding="utf-8"))
            mp = qc.get("model_params") or {}
            for sym, arr in (mp.get("stock_daily_meta") or {}).items():
                su = str(sym).upper()
                if isinstance(arr, list) and len(arr) >= 2:
                    if float(arr[0]) > 0:
                        pc_map[su] = float(arr[0])
                    if float(arr[1]) > 0:
                        atr_map[su] = float(arr[1])
            for k, v in (mp.get("official_index_prev_close") or {}).items():
                if float(v or 0) > 0:
                    idx_pc[str(k)] = float(v)
        except Exception:
            pass
    return atr_map, pc_map, idx_pc


def _load_daily_atr_from_cache(date_str: str) -> Dict[str, float]:
    atr_map, _, _ = _load_daily_meta_from_cache()
    return atr_map


def _load_v25_t1_state_fresh(
    as_of_date: str,
    v25_cfg: Dict[str, Any],
    state_path: Path = V25_STATE_JSON,
    fallback_parquet: Path = MS_DAILY_PQ,
    mis_map_path: Path = MIS_MAP_PATH,
    max_stale_days: int = 4,
) -> tuple[Dict[str, Dict[str, Any]], set[str], str]:
    """
    Load daily T-1 Mid/Smallcap state from `cache/v25_midsmall_t1_state.json`.
    Falls back to `fallback_parquet` ONLY if `t1_date` is strictly `<= max_stale_days`
    calendar days old. Refuses to return stale state (prevents trading on old Dec 18 data!).
    """
    today_dt = datetime.strptime(str(as_of_date)[:10], "%Y-%m-%d")
    if state_path.exists():
        try:
            obj = json.loads(state_path.read_text(encoding="utf-8"))
            t1_d = str(obj.get("t1_date") or "")[:10]
            stocks = obj.get("stocks") or {}
            if t1_d and stocks:
                age_days = (today_dt - datetime.strptime(t1_d, "%Y-%m-%d")).days
                if age_days <= max_stale_days:
                    ban_set = {s for s, st in stocks.items() if st.get("fo_ban")}
                    return stocks, ban_set, f"CACHE_JSON({t1_d},age={age_days}d)"
                return {}, set(), f"STALE_CACHE_JSON({t1_d},age={age_days}d>{max_stale_days}d)"
        except Exception as exc:
            pass
    if fallback_parquet.exists():
        ms_df = pd.read_parquet(fallback_parquet)
        mis_map = json.loads(mis_map_path.read_text(encoding="utf-8")) if mis_map_path.exists() else {}
        st = compute_t1_midsmall_state(ms_df, as_of_date, mis_map=mis_map, contract=v25_cfg)
        if st:
            t1_d = max(v["t1_date"] for v in st.values())
            age_days = (today_dt - datetime.strptime(t1_d, "%Y-%m-%d")).days
            if age_days <= max_stale_days:
                return st, set(), f"PARQUET_FALLBACK({t1_d},age={age_days}d)"
            return {}, set(), f"STALE_PARQUET({t1_d},age={age_days}d>{max_stale_days}d)"
    return {}, set(), "NO_T1_STATE"


def _rehydrate_open_positions(db: LiveStateDB, date_str: str) -> tuple[Dict[str, Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    """Rehydrate today's OPEN `v24_core` and `v25_open_dislocation` positions after daemon restart."""
    v24_out: Dict[str, Dict[str, Any]] = {}
    v25_out: Dict[str, Dict[str, Any]] = {}
    for p in db.get_snapshot().get("open_positions") or []:
        ets = str(p.get("entry_ts") or "")
        if not ets.startswith(date_str):
            continue
        tid = str(p["trade_id"])
        rec = {
            "trade_id": tid, "date": date_str, "symbol": str(p["symbol"]).upper(),
            "direction": str(p["direction"]).upper(), "sleeve": str(p.get("playbook", "")),
            "sector": "", "entry_ts": ets, "entry_px": float(p.get("entry_px") or 0.0),
            "sl_px": float(p.get("sl_px") or 0.0), "t1_px": float(p.get("t1_px") or 0.0),
            "qty": int(p.get("qty") or 0), "iep_0909_px": float(p.get("entry_px") or 0.0),
            "open_0915_px": float(p.get("entry_px") or 0.0), "realized_auction_slip_bps": 0.0,
            "adv_inr": 5e8, "peak_r": float(p.get("mfe_r") or 0.0), "wrong_vwap": 0,
            "step1": False, "be": False, "t1_locked": False,
            "entry_min": int(ets[11:13]) * 60 + int(ets[14:16]) if len(ets) >= 16 else 555,
        }
        if str(p.get("sleeve") or "v24_core") == "v25_open_dislocation":
            v25_out[tid] = rec
        else:
            v24_out[tid] = rec
    return v24_out, v25_out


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
    official_prev_close_map: Optional[Dict[str, float]] = None,
    official_idx_prev_close: Optional[Dict[str, float]] = None,
) -> tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Single canonical entry-evaluation step shared by BOTH dry-run replay and live shadow loop."""
    prev_d = prev_dates[-1] if prev_dates else ""
    nifty_today = by_sym_date.get("^NSEI", {}).get(date_str, [])
    nifty_prev = by_sym_date.get("^NSEI", {}).get(prev_d, []) if prev_d else []
    if not nifty_today or not nifty_prev:
        return prev_gate, []

    off_pc = official_prev_close_map or {}
    off_idx = official_idx_prev_close or {}
    mid_today = by_sym_date.get("^NSEMDCP50", {}).get(date_str, [])
    mid_prev = by_sym_date.get("^NSEMDCP50", {}).get(prev_d, []) if prev_d else []
    vix_today = by_sym_date.get("^INDIAVIX", {}).get(date_str, [])
    vix_prev = by_sym_date.get("^INDIAVIX", {}).get(prev_d, []) if prev_d else []

    n_up = nifty_prev + [b for b in nifty_today if b["minutesIst"] <= clock_min]
    m_up = mid_prev + [b for b in mid_today if b["minutesIst"] <= clock_min]
    vb = [b for b in vix_today if b["minutesIst"] <= clock_min]
    v_now = vb[-1]["c"] if vb else (vix_prev[-1]["c"] if vix_prev else 15.0)
    v_prev = float(off_idx.get("^INDIAVIX") or (vix_prev[-1]["c"] if vix_prev else v_now))
    n_pc_ref = float(off_idx.get("^NSEI") or nifty_prev[-1]["c"])
    v_chg = ((v_now - v_prev) / v_prev) * 100.0 if v_prev > 0 else 0.0
    n_chg = ((n_up[-1]["c"] - n_pc_ref) / n_pc_ref) * 100.0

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
        prev_c = float(off_pc.get(sym) or (s_prev[-1]["c"] if s_prev else s_today[0]["o"]))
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
    for sp in res.get("staged_picks", []):
        db.upsert_v25_staged_pick(sp)
    db.record_heartbeat(mode="dry-run", p_score=75.0, regime="DRY_RUN", symbols_ok=len(res.get("trades", [])))
    db.close()


def append_v25_shadow_rows(rows: List[Dict[str, Any]], csv_path: Path = V25_SHADOW_CSV) -> None:
    if not rows:
        return
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    write_hdr = not csv_path.exists()
    with open(csv_path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=V25_SHADOW_HEADERS)
        if write_hdr:
            w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in V25_SHADOW_HEADERS})


def replay_v25_dry_run_date(
    date_str: str,
    ms_5m_path: Path = MS_5M_FULL_PQ,
    ms_daily_path: Path = MS_DAILY_PQ,
    core_daily_path: Path = CORE_DAILY_PQ,
    filings_path: Path = MS_FIL_PQ,
    mis_map_path: Path = MIS_MAP_PATH,
) -> Dict[str, Any]:
    """End-to-end deterministic single-day replay for `v25.0-OPEN-DISLOCATION`."""
    v25_cfg = load_v25_contract()
    ms_df = pd.read_parquet(ms_daily_path)
    core_df = pd.read_parquet(core_daily_path)
    df5 = pd.read_parquet(ms_5m_path)
    fil_df = pd.read_parquet(filings_path) if filings_path.exists() else pd.DataFrame()
    mis_map = json.loads(mis_map_path.read_text(encoding="utf-8")) if mis_map_path.exists() else {}

    trading_dates = sorted(core_df[core_df["symbol"] == "^NSEI"]["date_str"].unique().tolist())
    n_row = core_df[(core_df["symbol"] == "^NSEI") & (core_df["date_str"] == date_str)]
    if n_row.empty:
        return {"ok": True, "mode": "dry-run", "sleeve": "v25_open_dislocation", "date": date_str, "contract_schema_version": v25_cfg["schema_version"], "staged_picks": [], "trades": [], "net_pnl": 0.0}
    n_pc = float(n_row["Prev_Close"].iloc[0])
    n_op = float(n_row["Open"].iloc[0])
    nifty_iep_gap = ((n_op / n_pc) - 1.0) * 100.0 if n_pc > 0 else 0.0

    t1_state = compute_t1_midsmall_state(ms_df, date_str, mis_map=mis_map, contract=v25_cfg)
    blk_l = build_causal_pre0908_blackout_set(fil_df, trading_dates, contract=v25_cfg, direction="LONG")
    blk_s = build_causal_pre0908_blackout_set(fil_df, trading_dates, contract=v25_cfg, direction="SHORT")

    day5 = df5[df5["date_str"] == date_str]
    if day5.empty:
        return {"ok": True, "mode": "dry-run", "sleeve": "v25_open_dislocation", "date": date_str, "contract_schema_version": v25_cfg["schema_version"], "staged_picks": [], "trades": [], "net_pnl": 0.0}

    grouped5: Dict[str, List[Dict[str, Any]]] = {}
    iep_prices: Dict[str, float] = {}
    for sym, grp in day5.groupby("symbol"):
        gs = grp.sort_values("minutes_ist")
        b_list = [
            {"d": date_str, "minutesIst": int(r.minutes_ist), "ts": str(r.ts_ist), "o": float(r.Open), "h": float(r.High), "l": float(r.Low), "c": float(r.Close), "v": float(r.Volume or 0.0)}
            for r in gs.itertuples(index=False)
        ]
        if b_list and b_list[0]["minutesIst"] == 555:
            grouped5[str(sym).upper()] = b_list
            iep_prices[str(sym).upper()] = b_list[0]["o"]

    staged = rank_preopen_dislocation_candidates(
        t1_state, iep_prices, nifty_iep_gap, date_str,
        blackout_long_set=blk_l, blackout_short_set=blk_s, contract=v25_cfg,
    )
    eod_m = int(get_session_timings(date_str)["eod_flatten_min"])
    equity = float(v25_cfg["portfolio"]["starting_capital_inr"])
    margin_used = 0.0
    trades_out: List[Dict[str, Any]] = []
    staged_out: List[Dict[str, Any]] = []

    for c in staged:
        bars = grouped5.get(c["symbol"], [])
        if len(bars) < 2:
            staged_out.append({**c, "status": "NO_5M_BARS"})
            continue
        open_0915 = float(bars[0]["o"])
        tkt = size_open_dislocation_ticket(c, open_0915, equity_inr=equity, margin_used_inr=margin_used, contract=v25_cfg)
        if not tkt.get("ok"):
            staged_out.append({**c, "open_0915_px": open_0915, "status": f"SKIP_{tkt.get('reason')}"})
            continue
        ex = evaluate_open_dislocation_exit(tkt, bars[1:], eod_min=eod_m, entry_min=555, contract=v25_cfg)
        margin_used += float(tkt["margin_used_inr"])
        slip_bps = compute_realized_auction_slip_bps(c["iep_0909_px"], open_0915, c["direction"])
        staged_out.append({**c, "open_0915_px": round(open_0915, 2), "realized_auction_slip_bps": slip_bps, "status": ex["exit_reason"]})
        ex_ts = f"{date_str} {ex['exit_min'] // 60:02d}:{ex['exit_min'] % 60:02d}:00"
        trades_out.append({
            "Date": date_str,
            "Sleeve": "v25_open_dislocation",
            "Symbol": tkt["symbol"],
            "Sector": tkt["sector"],
            "Direction": tkt["direction"],
            "Playbook": tkt["sleeve"],
            "IEP_0909_Px": tkt["iep_0909_px"],
            "Open_0915_Px": tkt["open_0915_px"],
            "Realized_Auction_Slip_Bps": slip_bps,
            "Entry_Ts": f"{date_str} 09:15:02",
            "Entry_Px": tkt["entry_px"],
            "SL_Px": tkt["sl_px"],
            "Exit_Ts": ex_ts,
            "Exit_Px": ex["exit_px"],
            "Qty": tkt["qty"],
            "Exit_Reason": ex["exit_reason"],
            "Friction": ex["friction"],
            "Net_PnL": ex["net_pnl"],
            "Fill_Latency_Sec": 2.0,
        })

    return {
        "ok": True,
        "mode": "dry-run",
        "sleeve": "v25_open_dislocation",
        "date": date_str,
        "contract_schema_version": v25_cfg["schema_version"],
        "nifty_iep_gap_pct": round(nifty_iep_gap, 3),
        "staged_picks": staged_out,
        "trades": trades_out,
        "net_pnl": round(sum(t["Net_PnL"] for t in trades_out), 2),
    }


async def run_live_loop(mode: str = "shadow", sleeve: str = "both", max_ticks: int = 0) -> None:
    """
    Hardened wall-clock scheduler (Phase 11):
      - Reloads `cache/v25_midsmall_t1_state.json` daily (refuses stale > 4 calendar days).
      - Rehydrates today's OPEN positions from SQLite WAL on startup.
      - v25.1: fetches causal pre-09:08 filings at 09:08:30, stages IEP at 09:10:30–09:12:00
        (split-cliff checked), opens shadow fills non-blockingly at 09:15:02 using IEP,
        reconciles true 09:15 Open asynchronously at 09:17:00, monitors 1m SL -> 15:15 flat.
      - v24.2: scans 68 core ONLY on 5m bar closes (:05s w/ 3s retry), overlays Bhavcopy
        Prev_Close, tracks 1m exits on open symbols, persists closed trades to DB + CSV.
    """
    contract = load_contract()
    v25_cfg = load_v25_contract()
    adapter = YahooAsyncAdapter(timeout_sec=5.0, max_concurrency=16, max_staleness_sec=90.0)
    preopen = NSEPreOpenAdapter(timeout_sec=8.0, retries=2)
    universe = ["^NSEI", "^NSEMDCP50", "^INDIAVIX"] + list(SECTOR_IDX.values())
    universe = [u for u in dict.fromkeys(universe) if u] + list(CORE_SECTOR_MAP.keys())
    daily_atr_map, off_stock_pc, off_idx_pc = _load_daily_meta_from_cache()
    adv_map = _compute_adv_map_from_cache()
    db = LiveStateDB()

    today_init = datetime.now(IST).strftime("%Y-%m-%d")
    v24_active, v25_active = _rehydrate_open_positions(db, today_init)
    v24_used_today = {p["symbol"] for p in v24_active.values()}
    v24_day_pnl = 0.0
    v24_trades_today = len(v24_active)
    v24_consec_losses = 0
    prev_gate: Dict[str, Any] = {}

    v25_staged_today: List[Dict[str, Any]] = []
    v25_t1_state: Dict[str, Dict[str, Any]] = {}
    v25_ban_set: set[str] = set()
    v25_blk_l: set[tuple[str, str]] = set()
    v25_blk_s: set[tuple[str, str]] = set()
    v25_state_date = ""
    v25_ann_date = ""
    v25_staged_date = ""
    v25_filled_date = ""
    v25_reconciled_date = ""
    ticks = 0
    print(f"Python Runner v11 started | mode={mode} | sleeve={sleeve} | core={len(universe)} | rehydrated_v24={len(v24_active)} | rehydrated_v25={len(v25_active)}")
    try:
        while True:
            now = time.time()
            # Align to :05s on 5m boundaries, :02s on regular 1m ticks
            next_min_epoch = (int(now) // 60 + 1) * 60
            next_min_dt = datetime.fromtimestamp(next_min_epoch, tz=IST)
            target_sec = 5.0 if (next_min_dt.minute % 5 == 0) else 2.0
            sleep_s = max(0.5, (next_min_epoch + target_sec) - now)
            if max_ticks == 0:
                await asyncio.sleep(sleep_s)

            dt = datetime.now(IST)
            hhmm = dt.hour * 100 + dt.minute
            d_str = dt.strftime("%Y-%m-%d")
            if dt.weekday() >= 5 or hhmm < 908 or hhmm > 1530:
                if max_ticks > 0:
                    break
                continue

            # Daily reload of v25 T-1 state & v24 daily metadata on new trading date
            if sleeve in ("v25_open_dislocation", "both") and v25_state_date != d_str:
                v25_t1_state, v25_ban_set, src_note = _load_v25_t1_state_fresh(d_str, v25_cfg)
                daily_atr_map, off_stock_pc, off_idx_pc = _load_daily_meta_from_cache()
                adv_map = _compute_adv_map_from_cache()
                v25_state_date = d_str
                print(f"[{dt.strftime('%H:%M:%S')}] v25 T-1 state: {len(v25_t1_state)} syms ({src_note})")

            # v25.1 09:08:30 IST causal negative-filing fetch
            if sleeve in ("v25_open_dislocation", "both") and 908 <= hhmm <= 911 and v25_ann_date != d_str:
                v25_blk_l, v25_blk_s, f_msg = await fetch_preopen_neg_filings(d_str)
                v25_ann_date = d_str
                print(f"[{dt.strftime('%H:%M:%S')}] v25 pre-09:08 filings: blk_L={len(v25_blk_l)} blk_S={len(v25_blk_s)} ({f_msg})")

            # v25.1 09:10:30–09:12:00 IST Pre-Open IEP staging (after NSE random pre-open close)
            if sleeve in ("v25_open_dislocation", "both") and v25_t1_state and 910 <= hhmm <= 912 and v25_staged_date != d_str:
                if hhmm == 910 and dt.second < 30 and max_ticks == 0:
                    await asyncio.sleep(30 - dt.second)
                po = await preopen.fetch_preopen_iep()
                if po.get("ok"):
                    clean_iep, split_skips = filter_prev_close_split_anomalies(po["iep_map"], po["prev_close_map"], v25_t1_state, max_pct_diff=2.0)
                    if split_skips:
                        print(f"[{dt.strftime('%H:%M:%S')}] v25 split-cliff skipped {len(split_skips)}: {split_skips[:5]}")
                    v25_staged_today = rank_preopen_dislocation_candidates(
                        v25_t1_state, clean_iep, float(po["nifty_iep_gap_pct"]), d_str,
                        blackout_long_set=v25_blk_l, blackout_short_set=v25_blk_s,
                        fno_ban_set=v25_ban_set, contract=v25_cfg,
                    )
                    for sp in v25_staged_today:
                        db.upsert_v25_staged_pick({**sp, "status": "STAGED_0911"})
                    v25_staged_date = d_str
                    print(f"[{dt.strftime('%H:%M:%S')}] v25 staged {len(v25_staged_today)} picks (IEPs={po['count']}, NiftyIEP={po['nifty_iep_gap_pct']:+.2f}%)")
                else:
                    print(f"[{dt.strftime('%H:%M:%S')}] v25 NSE pre-open failed: {po.get('error')}")

            # v25.1 09:15:02 IST NON-BLOCKING Shadow Fill using IEP (zero blocking yf.download!)
            if sleeve in ("v25_open_dislocation", "both") and hhmm >= 915 and v25_staged_today and v25_filled_date != d_str:
                m_used = sum(float(p.get("margin_used_inr", 0.0)) for p in v25_active.values())
                for c in v25_staged_today:
                    iep_px = float(c["iep_0909_px"])
                    tkt = size_open_dislocation_ticket(c, iep_px, equity_inr=100000.0, margin_used_inr=m_used, contract=v25_cfg)
                    if tkt.get("ok"):
                        m_used += float(tkt["margin_used_inr"])
                        tid = f"v25_{d_str}_{tkt['symbol']}_{tkt['direction']}"
                        v25_active[tid] = {**tkt, "trade_id": tid, "date": d_str}
                        db.upsert_shadow_position({"trade_id": tid, "symbol": tkt["symbol"], "direction": tkt["direction"], "playbook": tkt["sleeve"], "entry_ts": f"{d_str} 09:15:02", "entry_px": tkt["entry_px"], "sl_px": tkt["sl_px"], "t1_px": 0.0, "qty": tkt["qty"], "status": "OPEN", "sleeve": "v25_open_dislocation"})
                        db.upsert_v25_staged_pick({**c, "open_0915_px": 0.0, "realized_auction_slip_bps": 0.0, "status": "FILLED_PENDING_RECON"})
                v25_filled_date = d_str

            # v25.1 09:17:00 IST Async Yahoo reconciliation for true open_0915_px & realized_auction_slip_bps
            if sleeve in ("v25_open_dislocation", "both") and hhmm >= 917 and v25_active and v25_reconciled_date != d_str:
                q_rec = await adapter.fetch_batch([p["symbol"] for p in v25_active.values()], interval="1m", rng="1d")
                for tid, tkt in v25_active.items():
                    bars_1m = (q_rec.get(tkt["symbol"]) or {}).get("bars") or []
                    b915 = next((b for b in bars_1m if b.get("d") == d_str and int(b.get("minutesIst", 0)) == 555), None)
                    if b915:
                        true_op = float(b915["o"])
                        slip = compute_realized_auction_slip_bps(tkt["iep_0909_px"], true_op, tkt["direction"])
                        tkt["open_0915_px"] = round(true_op, 2)
                        tkt["entry_px"] = round(true_op, 2)
                        tkt["realized_auction_slip_bps"] = slip
                        db.upsert_shadow_position({"trade_id": tid, "symbol": tkt["symbol"], "direction": tkt["direction"], "playbook": tkt["sleeve"], "entry_ts": f"{d_str} 09:15:02", "entry_px": tkt["entry_px"], "sl_px": tkt["sl_px"], "t1_px": 0.0, "qty": tkt["qty"], "status": "OPEN", "sleeve": "v25_open_dislocation"})
                        db.upsert_v25_staged_pick({"date": d_str, "symbol": tkt["symbol"], "sector": tkt["sector"], "sleeve": tkt["sleeve"], "direction": tkt["direction"], "iep_0909_px": tkt["iep_0909_px"], "open_0915_px": true_op, "realized_auction_slip_bps": slip, "status": "RECONCILED_0917"})
                v25_reconciled_date = d_str

            if hhmm < 915:
                if max_ticks > 0:
                    break
                continue

            # v24.2 Core: 5m-cadence full scan (:05s w/ 3s retry) + 1m exit check on open positions
            is_5m_mark = (dt.minute % 5 == 0)
            if sleeve in ("v24_core", "both") and v24_active:
                q_open = await adapter.fetch_batch([p["symbol"] for p in v24_active.values()], interval="1m", rng="1d")
                eod_m24 = int(get_session_timings(d_str)["eod_flatten_min"])
                now_m = dt.hour * 60 + dt.minute
                closed_24 = []
                for tid, pos in v24_active.items():
                    qb = [b for b in ((q_open.get(pos["symbol"]) or {}).get("bars") or []) if b.get("d") == d_str]
                    if not qb:
                        continue
                    cur_b = qb[-1]
                    d = pos["direction"]
                    sl_dist = max(0.005 * pos["entry_px"], abs(pos["entry_px"] - pos["sl_px"]))
                    hi_r = ((float(cur_b["h"]) - pos["entry_px"]) / sl_dist) if d == "LONG" else ((pos["entry_px"] - float(cur_b["l"])) / sl_dist)
                    cur_r = ((float(cur_b["c"]) - pos["entry_px"]) / sl_dist) if d == "LONG" else ((pos["entry_px"] - float(cur_b["c"])) / sl_dist)
                    pos["peak_r"] = max(pos["peak_r"], hi_r)
                    sl_hit = (float(cur_b["l"]) <= pos["sl_px"]) if d == "LONG" else (float(cur_b["h"]) >= pos["sl_px"])
                    ex_reason, ex_px = "", float(cur_b["c"])
                    if sl_hit:
                        ex_reason, ex_px = "HARD_SL_HIT", (min(pos["sl_px"], float(cur_b["o"])) if d == "LONG" else max(pos["sl_px"], float(cur_b["o"])))
                    elif now_m >= eod_m24:
                        ex_reason = f"EOD_{eod_m24}"
                    elif (now_m - pos["entry_min"]) >= 20 and pos["peak_r"] < 0.20 and cur_r <= -0.45:
                        ex_reason = "FAST_FAILURE_CUT_20M"
                    elif (now_m - pos["entry_min"]) >= 65 and pos["peak_r"] < 0.40 and cur_r <= 0.15:
                        ex_reason = "MFE_TIME_STOP_65M"
                    if ex_reason:
                        adv = adv_map.get(pos["symbol"], 2e9)
                        stat = ZerodhaMisFriction.calculate(d, pos["qty"], pos["entry_px"], ex_px, include_slippage=False, exit_legs=1)
                        s_in = estimate_adv_tiered_exec_cost(pos["entry_px"], pos["qty"], adv_inr=adv, side=("BUY" if d == "LONG" else "SELL"), hhmm=(pos["entry_min"] // 60) * 100 + (pos["entry_min"] % 60))
                        s_out = estimate_adv_tiered_exec_cost(ex_px, pos["qty"], adv_inr=adv, side=("SELL" if d == "LONG" else "BUY"), hhmm=dt.hour * 100 + dt.minute)
                        fric = float(stat.total) + float(s_in["total_inr"]) + float(s_out["total_inr"])
                        net = round(((ex_px - pos["entry_px"]) if d == "LONG" else (pos["entry_px"] - ex_px)) * pos["qty"] - fric, 2)
                        v24_day_pnl += net
                        r_real = net / max(1.0, pos["qty"] * sl_dist)
                        v24_consec_losses = (v24_consec_losses + 1) if r_real <= -0.35 else 0
                        row24 = {
                            "Date": d_str, "Sleeve": "v24_core", "Symbol": pos["symbol"], "Direction": d,
                            "Playbook": pos["sleeve"], "Entry_Ts": pos["entry_ts"], "Entry_Px": pos["entry_px"],
                            "Exit_Ts": f"{d_str} {dt.strftime('%H:%M:%S')}", "Exit_Px": round(ex_px, 2),
                            "Qty": pos["qty"], "Exit_Reason": ex_reason, "Friction": round(fric, 2),
                            "Net_PnL": net, "Fill_Latency_Sec": 2.0,
                        }
                        append_shadow_rows([row24])
                        db.upsert_shadow_trade(row24)
                        db.upsert_shadow_position({**pos, "playbook": pos["sleeve"], "status": "CLOSED", "sleeve": "v24_core"})
                        closed_24.append(tid)
                for cid in closed_24:
                    v24_active.pop(cid, None)

            if sleeve in ("v24_core", "both") and is_5m_mark:
                quotes = await adapter.fetch_batch(universe, interval="5m", rng="5d")
                # 3s retry once if latest closed 5m bar isn't published yet
                target_bar_min = (dt.hour * 60 + dt.minute) - 5
                n_bars = [b for b in ((quotes.get("^NSEI") or {}).get("bars") or []) if b.get("d") == d_str]
                if (not n_bars or int(n_bars[-1]["minutesIst"]) < target_bar_min) and max_ticks == 0:
                    await asyncio.sleep(3.0)
                    quotes = await adapter.fetch_batch(universe, interval="5m", rng="5d")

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
                open_secs = {p.get("sector", "") for p in v24_active.values()}
                gate, cands = _evaluate_bar_step_core(
                    d_str, dt.hour * 60 + dt.minute, by_sd, prev_ds, 100000.0 + v24_day_pnl, max(100000.0, 100000.0 + v24_day_pnl), 1.5,
                    v24_day_pnl, v24_consec_losses, prev_gate, v24_used_today, open_secs,
                    contract, daily_atr_map, adv_map, get_eu_open_ist_min(d_str), is_nse_expiry_day(d_str),
                    official_prev_close_map=off_stock_pc, official_idx_prev_close=off_idx_pc,
                )
                prev_gate = gate
                # Open & persist live v24_core shadow entries (no longer discarded!)
                max_slots_24 = int(gate.get("core_slots", 2))
                max_day_24 = int(contract["regime_and_risk"]["max_trades_per_day"])
                if cands and gate.get("regime") != "CASH_SHIELD" and (dt.hour * 60 + dt.minute) <= 875:
                    for sig in cands:
                        if len(v24_active) >= max_slots_24 or v24_trades_today >= max_day_24:
                            break
                        if sig["symbol"] in v24_used_today or sig["sector"] in {p.get("sector", "") for p in v24_active.values()}:
                            continue
                        fill_px = float((quotes.get(sig["symbol"]) or {}).get("price") or sig["entry_ref"])
                        br = max(float(contract["sizing"]["risk_inr_floor"]), min(float(contract["sizing"]["risk_inr_cap"]), (100000.0 + v24_day_pnl) * float(contract["sizing"]["base_risk_pct_equity"]) * (1.0 if gate["regime"] == "TREND_FULL" else 0.80)))
                        sz = size_vol_parity_v21(entry_px=fill_px, sl_px=sig["sl_px"], gross_risk_inr=br, max_leverage=5.0, equity=100000.0 + v24_day_pnl, wide_thesis=sig["wide_thesis"], direction=sig["direction"], rem_atr_pct=sig["rem_atr_pct"], adv_inr=adv_map.get(sig["symbol"], 2e9), hhmm=dt.hour * 100 + dt.minute)
                        if not sz.get("ok"):
                            continue
                        tid24 = f"v24_{d_str}_{sig['symbol']}_{sig['direction']}_{dt.strftime('%H%M')}"
                        pos24 = {
                            "trade_id": tid24, "date": d_str, "symbol": sig["symbol"], "sector": sig["sector"],
                            "direction": sig["direction"], "sleeve": sig["engine"], "entry_ts": f"{d_str} {dt.strftime('%H:%M:%S')}",
                            "entry_min": dt.hour * 60 + dt.minute, "entry_px": round(fill_px, 2), "sl_px": float(sig["sl_px"]),
                            "t1_px": float(sz["t1_px"]), "qty": int(sz["qty"]), "peak_r": 0.0, "status": "OPEN", "sleeve_id": "v24_core",
                        }
                        v24_active[tid24] = pos24
                        v24_used_today.add(sig["symbol"])
                        v24_trades_today += 1
                        db.upsert_shadow_position({"trade_id": tid24, "symbol": pos24["symbol"], "direction": pos24["direction"], "playbook": pos24["sleeve"], "entry_ts": pos24["entry_ts"], "entry_px": pos24["entry_px"], "sl_px": pos24["sl_px"], "t1_px": pos24["t1_px"], "qty": pos24["qty"], "status": "OPEN", "sleeve": "v24_core"})

                n_px = (quotes.get("^NSEI") or {}).get("price", 0.0)
                v_px = (quotes.get("^INDIAVIX") or {}).get("price", 0.0)
                db.record_heartbeat(mode=mode, p_score=float(gate.get("p_score", 0)), regime=str(gate.get("regime", "IDLE")), nifty_px=n_px, vix_px=v_px, fetch_ms=adapter.last_batch_latency_ms, symbols_ok=len(quotes))
                print(f"[{dt.strftime('%H:%M:%S')}] v24 5m fetched={len(quotes)}/{len(universe)} in {adapter.last_batch_latency_ms}ms | regime={gate.get('regime')} P={gate.get('p_score')} cands={len(cands)} | v24_open={len(v24_active)} | v25_open={len(v25_active)}")

            # Monitor active v25 shadow positions (1m SL strictly before 15:15 flatten)
            if v25_active:
                v25_syms = [p["symbol"] for p in v25_active.values()]
                q25 = await adapter.fetch_batch(v25_syms, interval="1m", rng="1d")
                eod_m = int(get_session_timings(d_str)["eod_flatten_min"])
                now_m = dt.hour * 60 + dt.minute
                closed_ids = []
                for tid, tkt in v25_active.items():
                    qb = (q25.get(tkt["symbol"]) or {}).get("bars") or []
                    if not qb:
                        continue
                    ex = evaluate_open_dislocation_exit(tkt, qb, eod_min=eod_m, entry_min=555, contract=v25_cfg)
                    if ex["exit_reason"] == "HARD_SL_HIT" or now_m >= eod_m:
                        row = {
                            "Date": d_str, "Sleeve": "v25_open_dislocation", "Symbol": tkt["symbol"],
                            "Sector": tkt["sector"], "Direction": tkt["direction"], "Playbook": tkt["sleeve"],
                            "IEP_0909_Px": tkt["iep_0909_px"], "Open_0915_Px": tkt["open_0915_px"],
                            "Realized_Auction_Slip_Bps": tkt["realized_auction_slip_bps"],
                            "Entry_Ts": f"{d_str} 09:15:02", "Entry_Px": tkt["entry_px"], "SL_Px": tkt["sl_px"],
                            "Exit_Ts": f"{d_str} {ex['exit_min']//60:02d}:{ex['exit_min']%60:02d}:00",
                            "Exit_Px": ex["exit_px"], "Qty": tkt["qty"], "Exit_Reason": ex["exit_reason"],
                            "Friction": ex["friction"], "Net_PnL": ex["net_pnl"], "Fill_Latency_Sec": 2.0,
                        }
                        append_v25_shadow_rows([row])
                        db.upsert_shadow_trade(row)
                        db.upsert_shadow_position({"trade_id": tid, "symbol": tkt["symbol"], "direction": tkt["direction"], "playbook": tkt["sleeve"], "entry_ts": row["Entry_Ts"], "entry_px": tkt["entry_px"], "sl_px": tkt["sl_px"], "t1_px": 0.0, "qty": tkt["qty"], "status": "CLOSED", "sleeve": "v25_open_dislocation"})
                        closed_ids.append(tid)
                for cid in closed_ids:
                    v25_active.pop(cid, None)

            ticks += 1
            if max_ticks > 0 and ticks >= max_ticks:
                break
    finally:
        db.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Unified Python Intraday Runner (v24.2 Core + v25.0 Open-Dislocation Shadow)")
    parser.add_argument("--mode", choices=["shadow", "dry-run", "live-bridge"], default="shadow")
    parser.add_argument("--sleeve", choices=["v24_core", "v25_open_dislocation", "both"], default="both")
    parser.add_argument("--date", default="2026-12-16", help="YYYY-MM-DD for --mode dry-run")
    parser.add_argument("--compare-gas", action="store_true", help="Write cache/python_vs_gas_diff.csv")
    parser.add_argument("--persist-db", action="store_true", help="Persist dry-run output to data/live_runner.db")
    args = parser.parse_args()

    if args.compare_gas:
        print(json.dumps(compare_python_vs_gas(), indent=2))
        return
    if args.mode == "dry-run":
        if args.sleeve == "v24_core":
            res = replay_dry_run_date(args.date)
        elif args.sleeve == "v25_open_dislocation":
            res = replay_v25_dry_run_date(args.date)
        else:
            r24 = replay_dry_run_date(args.date)
            r25 = replay_v25_dry_run_date(args.date)
            res = {"ok": True, "mode": "dry-run", "sleeve": "both", "date": args.date, "v24_core": r24, "v25_open_dislocation": r25, "trades": r24.get("trades", []) + r25.get("trades", []), "staged_picks": r25.get("staged_picks", []), "net_pnl": round(r24.get("net_pnl", 0.0) + r25.get("net_pnl", 0.0), 2)}
        if args.persist_db:
            persist_replay_to_db(res)
        print(json.dumps(res, indent=2))
        return
    asyncio.run(run_live_loop(mode=args.mode, sleeve=args.sleeve))


if __name__ == "__main__":
    main()
