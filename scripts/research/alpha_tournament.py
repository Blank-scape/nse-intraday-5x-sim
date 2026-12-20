"""
Phase 1: 5-Family Intraday Alpha Tournament & Anti-Overfitting Scorecard.

Evaluates all contestants with exact Zerodha 2026 MIS friction (0.00307% NSE txn)
and ADV_TIERED_BPS slippage on:
  1. Combined 5m intraday dataset (yf_v21_nse5m_cache.pkl + data/nse_5m_archive.parquet)
     modeling both :00s Python fills and realistic +35s GAS delayed fills.
  2. 3-year NSE daily dataset (2023-01-02 .. 2026-12-18, 977 Nifty days, cliffs excluded).
  3. 6-month NSE corporate filings dataset (1,063 classified announcements).

Outputs:
  reports/alpha_tournament_report.json  (scorecards, equity curves, sample trades for Phase 2)
  reports/alpha_tournament_report.md    (formatted markdown scorecard)
"""

from __future__ import annotations

import json
import math
import pickle
import re
import sys
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
from scipy.stats import norm

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR / "scripts"))

from intraday_core import (
    ZerodhaMisFriction,
    compute_5m_primitives,
    compute_sector_rankings,
    estimate_adv_tiered_exec_cost,
    evaluate_predictability_shield_v21,
    evaluate_v21_engines,
    get_session_timings,
    nudge_odd_stop,
    size_vol_parity_v21,
)
from quant_factory import CORE_SECTOR_MAP

IST = ZoneInfo("Asia/Kolkata")
PKL_PATH = ROOT_DIR / "scripts" / "yf_v21_nse5m_cache.pkl"
ARCH_PATH = ROOT_DIR / "data" / "nse_5m_archive.parquet"
DAILY_3YR_PATH = ROOT_DIR / "data" / "research" / "nse_daily_3yr.parquet"
FILINGS_PATH = ROOT_DIR / "data" / "research" / "nse_filings_history.parquet"
OUT_JSON = ROOT_DIR / "reports" / "alpha_tournament_report.json"
OUT_MD = ROOT_DIR / "reports" / "alpha_tournament_report.md"

SECTOR_TO_IDX = {
    "BANK": "^NSEBANK",
    "FIN": "^CNXFIN",
    "IT": "^CNXIT",
    "AUTO": "^CNXAUTO",
    "PHARMA": "^CNXPHARMA",
    "METAL": "^CNXMETAL",
    "ENERGY": "^CNXENERGY",
    "FMCG": "^CNXFMCG",
    "REALTY": "^CNXREALTY",
}


# ---------------------------------------------------------------------------
# Statistical & Anti-Overfitting Scorecard Helpers
# ---------------------------------------------------------------------------
def deflated_sharpe_ratio(returns: np.ndarray, n_trials: int, periods_per_year: float = 252.0) -> float:
    """Bailey & Lopez de Prado (2014) Deflated Sharpe Ratio (0..1 probability)."""
    n = len(returns)
    if n < 5:
        return 0.0
    std = float(np.std(returns, ddof=1))
    if std <= 1e-12:
        return 0.0
    sr = float(np.mean(returns)) / std
    skew = float(pd.Series(returns).skew()) if n >= 3 else 0.0
    kurt = float(pd.Series(returns).kurtosis() + 3.0) if n >= 4 else 3.0
    if not math.isfinite(skew):
        skew = 0.0
    if not math.isfinite(kurt):
        kurt = 3.0

    # Expected max SR under null across n_trials (Euler-Mascheroni approx)
    emc = 0.5772156649
    if n_trials <= 1:
        sr_star = 0.0
    else:
        z1 = norm.ppf(1.0 - 1.0 / n_trials)
        z2 = norm.ppf(1.0 - 1.0 / (n_trials * math.e))
        sr_star = ((1.0 - emc) * z1 + emc * z2) / math.sqrt(max(1.0, n - 1))

    denom_sq = max(1e-6, 1.0 - skew * sr + ((kurt - 1.0) / 4.0) * (sr ** 2))
    z = (sr - sr_star) * math.sqrt(max(1.0, n - 1)) / math.sqrt(denom_sq)
    return round(float(norm.cdf(z)), 4)


def block_bootstrap_mc95_dd(pnl_series: np.ndarray, start_cap: float = 100000.0, n_boot: int = 10000, block: int = 3, seed: int = 42) -> float:
    """10,000x circular block-bootstrap 95th-percentile Max Drawdown (%)."""
    n = len(pnl_series)
    if n < 2:
        return 0.0
    rng = np.random.default_rng(seed)
    blk = min(block, n)
    n_blocks = int(math.ceil(n / blk))
    # Vectorized bootstrap in batches to keep runtime < 0.3s
    dds = np.empty(n_boot, dtype=np.float64)
    batch = 2000
    for start_i in range(0, n_boot, batch):
        b = min(batch, n_boot - start_i)
        idx_starts = rng.integers(0, n, size=(b, n_blocks))
        offsets = np.arange(blk)[None, None, :]
        idx = (idx_starts[:, :, None] + offsets) % n
        idx = idx.reshape(b, n_blocks * blk)[:, :n]
        eq = start_cap + np.cumsum(pnl_series[idx], axis=1)
        eq = np.concatenate([np.full((b, 1), start_cap), eq], axis=1)
        peaks = np.maximum.accumulate(eq, axis=1)
        dd = np.where(peaks > 0, (peaks - eq) / peaks * 100.0, 0.0)
        dds[start_i:start_i + b] = np.max(dd, axis=1)
    return round(float(np.percentile(dds, 95)), 2)


def compute_scorecard(
    name: str,
    dataset: str,
    trades: List[Dict[str, Any]],
    n_trials: int,
    start_cap: float = 100000.0,
    gas_delayed_net: Optional[float] = None,
    param_sens: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    if not trades:
        return {
            "name": name, "dataset": dataset, "N": 0, "WR": 0.0, "Gross": 0.0,
            "Friction": 0.0, "Fric_Pct_Gross": 0.0, "Net": 0.0, "PF": 0.0,
            "Sharpe": 0.0, "DSR": 0.0, "Slip2x_Net": 0.0, "Gas35s_Net": gas_delayed_net,
            "DropTop10_PF": 0.0, "MC95_DD_Pct": 0.0, "MaxDD_Pct": 0.0,
            "By_Year": {}, "Param_Sens": param_sens or {},
        }

    df = pd.DataFrame(trades).sort_values("date").reset_index(drop=True)
    nets = df["net"].to_numpy(dtype=float)
    grosses = df["gross"].to_numpy(dtype=float)
    frics = df["friction"].to_numpy(dtype=float)
    slips = df["slippage"].to_numpy(dtype=float)

    n = len(df)
    wins = nets[nets > 0]
    losses = nets[nets <= 0]
    gp, gl = float(wins.sum()), float(abs(losses.sum()))
    pf = round(gp / gl, 2) if gl > 0 else (9.99 if gp > 0 else 0.0)
    gross_tot = float(grosses.sum())
    fric_tot = float(frics.sum())
    net_tot = float(nets.sum())
    slip2x_net = round(float((nets - slips).sum()), 2)  # subtract 1 extra round-trip slippage

    # Daily-aggregated Sharpe (realistic annualization across trading dates)
    daily_pnl = df.groupby("date")["net"].sum()
    daily_ret = daily_pnl.to_numpy(dtype=float) / start_cap
    d_std = float(np.std(daily_ret, ddof=1)) if len(daily_ret) >= 2 else 0.0
    sharpe = round((float(np.mean(daily_ret)) / d_std) * math.sqrt(252.0), 2) if d_std > 1e-12 else 0.0
    dsr = deflated_sharpe_ratio(daily_ret, n_trials=n_trials)

    # Realized MaxDD (%)
    eq_curve = np.concatenate([[start_cap], start_cap + np.cumsum(nets)])
    pk = np.maximum.accumulate(eq_curve)
    max_dd = round(float(np.max((pk - eq_curve) / np.maximum(pk, 1.0) * 100.0)), 2)

    # Drop top 10% winners PF
    k_drop = max(1, int(math.ceil(len(wins) * 0.10))) if len(wins) > 0 else 0
    kept_wins = np.sort(wins)[:-k_drop] if k_drop > 0 and len(wins) > k_drop else np.array([])
    drop_pf = round(float(kept_wins.sum()) / gl, 2) if gl > 0 else 0.0

    # Year-by-year split
    df["year"] = df["date"].astype(str).str[:4]
    by_year = {}
    for yr, grp in df.groupby("year"):
        yn = grp["net"].to_numpy(dtype=float)
        yw, yl = yn[yn > 0].sum(), abs(yn[yn <= 0].sum())
        by_year[str(yr)] = {
            "N": int(len(yn)),
            "WR": round(100.0 * float((yn > 0).mean()), 1),
            "Net": round(float(yn.sum()), 2),
            "PF": round(float(yw / yl), 2) if yl > 0 else (9.99 if yw > 0 else 0.0),
        }

    # Equity curve (lightweight downsampled list for Phase 2 HTML)
    eq_dates = ["START"] + df["date"].astype(str).tolist()
    eq_vals = [round(float(x), 2) for x in eq_curve.tolist()]
    if len(eq_dates) > 250:
        step = max(1, len(eq_dates) // 250)
        eq_dates = eq_dates[::step] + ([eq_dates[-1]] if eq_dates[-1] != eq_dates[::step][-1] else [])
        eq_vals = eq_vals[::step] + ([eq_vals[-1]] if eq_vals[-1] != eq_vals[::step][-1] else [])

    return {
        "name": name,
        "dataset": dataset,
        "N": int(n),
        "WR": round(100.0 * len(wins) / n, 1),
        "Gross": round(gross_tot, 2),
        "Friction": round(fric_tot, 2),
        "Fric_Pct_Gross": round(100.0 * fric_tot / abs(gross_tot), 1) if abs(gross_tot) > 0 else 0.0,
        "Net": round(net_tot, 2),
        "PF": pf,
        "Sharpe": sharpe,
        "DSR": dsr,
        "Slip2x_Net": slip2x_net,
        "Gas35s_Net": round(float(gas_delayed_net), 2) if gas_delayed_net is not None else None,
        "DropTop10_PF": drop_pf,
        "MaxDD_Pct": max_dd,
        "MC95_DD_Pct": block_bootstrap_mc95_dd(nets, start_cap=start_cap),
        "By_Year": by_year,
        "Param_Sens": param_sens or {},
        "equity_curve": {"dates": eq_dates, "equity": eq_vals},
    }


def _calc_trade_pnl(
    direction: str,
    qty: int,
    entry_px: float,
    exit_px: float,
    adv_inr: float,
    entry_hhmm: int = 945,
    exit_hhmm: int = 1515,
    extra_latency_bps: float = 0.0,
) -> Dict[str, float]:
    """Exact Zerodha 2026 MIS statutory fees + ADV_TIERED_BPS slippage."""
    stat = ZerodhaMisFriction.calculate(direction, qty, entry_px, exit_px, include_slippage=False, exit_legs=1)
    s_in = estimate_adv_tiered_exec_cost(entry_px, qty, adv_inr=adv_inr, side=("BUY" if direction == "LONG" else "SELL"), hhmm=entry_hhmm)
    s_out = estimate_adv_tiered_exec_cost(exit_px, qty, adv_inr=adv_inr, side=("SELL" if direction == "LONG" else "BUY"), hhmm=exit_hhmm)
    slip = float(s_in["total_inr"] + s_out["total_inr"])
    lat_cost = (entry_px * qty) * (extra_latency_bps / 10000.0)
    gross = ((exit_px - entry_px) if direction == "LONG" else (entry_px - exit_px)) * qty
    total_fric = float(stat.total) + slip + lat_cost
    return {
        "gross": round(gross, 2),
        "brokerage": round(float(stat.brokerage), 2),
        "stt": round(float(stat.stt), 2),
        "other_tax": round(float(stat.txn_charges + stat.sebi_charges + stat.stamp_duty + stat.gst), 2),
        "statutory": round(float(stat.total), 2),
        "slippage": round(slip, 2),
        "latency_cost": round(lat_cost, 2),
        "friction": round(total_fric, 2),
        "net": round(gross - total_fric, 2),
    }


# ---------------------------------------------------------------------------
# Load Combined 5m Dataset (pkl 44d + parquet archive 10d = ~54d)
# ---------------------------------------------------------------------------
def load_combined_5m() -> Tuple[Dict[str, Dict[str, List[Dict[str, Any]]]], List[str], Dict[str, float]]:
    """Returns bars_by_sym_date[sym][date_str] -> sorted 5m bar dicts, dates list, adv_map."""
    combined: Dict[str, Dict[str, Dict[int, Dict[str, Any]]]] = defaultdict(lambda: defaultdict(dict))
    adv_map: Dict[str, float] = {}

    if PKL_PATH.exists():
        with open(PKL_PATH, "rb") as f:
            pkl = pickle.load(f)
        for yf_sym, df in pkl.get("bars_5m", {}).items():
            sym = yf_sym.replace(".NS", "")
            if df is None or df.empty:
                continue
            idx_ist = df.index.tz_convert(IST) if df.index.tz is not None else df.index.tz_localize(IST)
            for ts, row in zip(idx_ist, df.itertuples(index=False)):
                o, h, l, c, v = float(row.Open), float(row.High), float(row.Low), float(row.Close), float(row.Volume or 0)
                if c <= 0 or math.isnan(c):
                    continue
                d_str = ts.strftime("%Y-%m-%d")
                m = ts.hour * 60 + ts.minute
                combined[sym][d_str][m] = {"d": d_str, "minutesIst": m, "o": o, "h": h, "l": l, "c": c, "v": v}

    if ARCH_PATH.exists():
        adf = pd.read_parquet(ARCH_PATH)
        for row in adf.itertuples(index=False):
            sym = str(row.symbol).replace(".NS", "")
            d_str = str(row.date_str)[:10]
            ts_s = str(row.ts_ist)
            hh, mm = int(ts_s[11:13]), int(ts_s[14:16])
            m = hh * 60 + mm
            c = float(row.Close)
            if c <= 0 or math.isnan(c):
                continue
            combined[sym][d_str][m] = {
                "d": d_str, "minutesIst": m,
                "o": float(row.Open), "h": float(row.High), "l": float(row.Low), "c": c, "v": float(row.Volume or 0),
            }

    out: Dict[str, Dict[str, List[Dict[str, Any]]]] = {}
    all_dates: set[str] = set()
    for sym, dmap in combined.items():
        out[sym] = {}
        day_turns = []
        for d_str, mmap in sorted(dmap.items()):
            bars = [mmap[k] for k in sorted(mmap.keys())]
            if len(bars) >= 15:
                out[sym][d_str] = bars
                if sym == "^NSEI":
                    all_dates.add(d_str)
                turn = sum(b["c"] * b["v"] for b in bars)
                if turn > 0:
                    day_turns.append(turn)
        adv_map[sym] = float(np.median(day_turns)) if day_turns else 2e9

    return out, sorted(all_dates), adv_map


def _calc_vwap_series(bars: List[Dict[str, Any]]) -> List[float]:
    pv, vv, out = 0.0, 0.0, []
    for b in bars:
        tp = (b["h"] + b["l"] + b["c"]) / 3.0
        vol = max(1.0, b["v"])
        pv += tp * vol
        vv += vol
        out.append(pv / vv)
    return out


def _get_daily_atr_map(daily_df: pd.DataFrame) -> Dict[Tuple[str, str], float]:
    out = {}
    for row in daily_df[["symbol", "date_str", "ATR14_Pct"]].dropna().itertuples(index=False):
        out[(str(row.symbol), str(row.date_str))] = float(row.ATR14_Pct)
    return out


def _simulate_5m_exit(
    direction: str,
    entry_px: float,
    sl_px: float,
    t1_px: float,
    qty: int,
    future_bars: List[Dict[str, Any]],
    eod_min: int,
    use_fast_fail_20m: bool = True,
    use_stagnation_65m: bool = True,
    adv_inr: float = 2e9,
    entry_min: int = 585,
    extra_latency_bps: float = 0.0,
) -> Dict[str, Any]:
    sl_dist = max(entry_px * 0.0085, abs(entry_px - sl_px))
    active_sl = sl_px
    init_sl = sl_px
    peak_fav = entry_px
    peak_adv = entry_px
    t1_locked = False
    risk_shielded = False
    step1_locked = False
    consec_wrong_vwap = 0
    exit_px = entry_px
    exit_min = entry_min
    exit_reason = "EOD_FLATTEN"

    for idx, b in enumerate(future_bars):
        m = int(b["minutesIst"])
        hi, lo, cl = float(b["h"]), float(b["l"]), float(b["c"])
        vwap = float(b.get("vwap", cl))
        held_min = max(5, m - entry_min)

        if direction == "LONG":
            peak_fav = max(peak_fav, hi)
            peak_adv = min(peak_adv, lo)
            cur_r = (cl - entry_px) / sl_dist
            pk_r = (peak_fav - entry_px) / sl_dist
        else:
            peak_fav = min(peak_fav, lo)
            peak_adv = max(peak_adv, hi)
            cur_r = (entry_px - cl) / sl_dist
            pk_r = (entry_px - peak_fav) / sl_dist

        # 1. Hard SL / trailed SL checked BEFORE EOD
        sl_hit = (lo <= active_sl) if direction == "LONG" else (hi >= active_sl)
        if sl_hit:
            exit_px = active_sl
            exit_min = m
            exit_reason = "T1_LOCK_TRAIL_HIT" if t1_locked else ("BE_OR_STEP1_HIT" if (risk_shielded or step1_locked) else "HARD_SL_HIT")
            break

        # 2. EOD Pre-CAS flatten
        if m >= eod_min:
            exit_px = cl
            exit_min = m
            exit_reason = f"EOD_{eod_min}"
            break

        # 3. T1 Lock & Trail (single row, no split)
        t1_hit = (hi >= t1_px) if direction == "LONG" else (lo <= t1_px)
        if not t1_locked and t1_hit:
            t1_locked = True
            risk_shielded = True
            lock_sl = entry_px + 1.20 * sl_dist if direction == "LONG" else entry_px - 1.20 * sl_dist
            active_sl = max(active_sl, lock_sl) if direction == "LONG" else min(active_sl, lock_sl)

        # 4. Step1 (-0.25R at +1.0R) & Net BE (+1.20R)
        if not step1_locked and pk_r >= 1.00:
            step1_locked = True
            s1 = entry_px - 0.25 * sl_dist if direction == "LONG" else entry_px + 0.25 * sl_dist
            active_sl = max(active_sl, s1) if direction == "LONG" else min(active_sl, s1)
        if not risk_shielded and pk_r >= 1.20:
            risk_shielded = True
            be_buf = entry_px * 0.0016
            be_sl = entry_px + be_buf if direction == "LONG" else entry_px - be_buf
            active_sl = max(active_sl, be_sl) if direction == "LONG" else min(active_sl, be_sl)

        # 5. Chandelier trail after T1
        if t1_locked:
            atr5 = max(entry_px * 0.003, float(b.get("atr5", entry_px * 0.004)))
            ch = peak_fav - 2.0 * atr5 if direction == "LONG" else peak_fav + 2.0 * atr5
            active_sl = max(active_sl, ch) if direction == "LONG" else min(active_sl, ch)

        # 6. 20m Fast Failure Cut
        wrong_vwap = (cl < vwap) if direction == "LONG" else (cl > vwap)
        consec_wrong_vwap = (consec_wrong_vwap + 1) if wrong_vwap else 0
        if use_fast_fail_20m and held_min >= 20 and pk_r < 0.20 and (consec_wrong_vwap >= 2 or cur_r <= -0.35):
            exit_px = cl
            exit_min = m
            exit_reason = "FAST_FAILURE_CUT_20M"
            break

        # 7. 65m Stagnation Cut
        if use_stagnation_65m and held_min >= 65 and pk_r < 0.45 and cur_r <= 0.05:
            exit_px = cl
            exit_min = m
            exit_reason = "MFE_TIME_STOP_65M"
            break
    else:
        if future_bars:
            exit_px = float(future_bars[-1]["c"])
            exit_min = int(future_bars[-1]["minutesIst"])

    mfe_r = ((peak_fav - entry_px) / sl_dist) if direction == "LONG" else ((entry_px - peak_fav) / sl_dist)
    mae_r = ((entry_px - peak_adv) / sl_dist) if direction == "LONG" else ((peak_adv - entry_px) / sl_dist)
    entry_hhmm = (entry_min // 60) * 100 + (entry_min % 60)
    exit_hhmm = (exit_min // 60) * 100 + (exit_min % 60)
    pnl = _calc_trade_pnl(direction, qty, entry_px, exit_px, adv_inr, entry_hhmm, exit_hhmm, extra_latency_bps)
    return {
        "exit_px": round(exit_px, 2),
        "exit_min": exit_min,
        "exit_reason": exit_reason,
        "mfe_r": round(max(0.0, mfe_r), 2),
        "mae_r": round(max(0.0, mae_r), 2),
        "init_sl": round(init_sl, 2),
        **pnl,
    }


def _enrich_day_bars(bars: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    vwaps = _calc_vwap_series(bars)
    tr_list = []
    out = []
    for i, b in enumerate(bars):
        pc = bars[i - 1]["c"] if i > 0 else b["o"]
        tr = max(b["h"] - b["l"], abs(b["h"] - pc), abs(b["l"] - pc))
        tr_list.append(tr)
        atr5 = float(np.mean(tr_list[-10:]))
        nb = dict(b)
        nb["vwap"] = vwaps[i]
        nb["atr5"] = max(b["c"] * 0.002, atr5)
        out.append(nb)
    return out


def _day_prev_close(sym_days: Dict[str, List[Dict[str, Any]]], date_str: str, sorted_dates: List[str]) -> float:
    try:
        idx = sorted_dates.index(date_str)
    except ValueError:
        return 0.0
    for k in range(idx - 1, -1, -1):
        prev_d = sorted_dates[k]
        if prev_d in sym_days and sym_days[prev_d]:
            return float(sym_days[prev_d][-1]["c"])
    return 0.0


def run_5m_tournament(
    bars_map: Dict[str, Dict[str, List[Dict[str, Any]]]],
    dates: List[str],
    adv_map: Dict[str, float],
    daily_atr_map: Dict[Tuple[str, str], float],
) -> Dict[str, Any]:
    """Run all 5m intraday strategies cleanly on the combined ~54-day 5m dataset."""
    eq_syms = [s for s in sorted(CORE_SECTOR_MAP.keys()) if s in bars_map]

    def run_variant(
        variant_name: str,
        enable_e1_orb: bool = True,
        enable_e1_overgap: bool = True,
        enable_e2: bool = False,
        enable_passive_ttl: int = 0,          # 0=market, 1 or 2 bars passive limit retest
        enable_closing_flow: bool = False,
        enable_gap_fade_exp: bool = False,
        rank1_override: bool = False,
        ortho_ranker: bool = False,
        q_cutoff: float = 70.0,
        rvol_mult_scale: float = 1.0,
        extra_latency_bps: float = 0.0,
        gap_z_min: float = 1.65,
        e2_fast_fail: bool = True,
    ) -> List[Dict[str, Any]]:
        trades: List[Dict[str, Any]] = []
        # Precompute 20-day ToD average volume profile per (sym, m)
        tod_vol_hist: Dict[Tuple[str, int], List[float]] = defaultdict(list)

        for d_idx, d_str in enumerate(dates):
            n_bars = bars_map.get("^NSEI", {}).get(d_str, [])
            if len(n_bars) < 25:
                continue
            n_prev = _day_prev_close(bars_map["^NSEI"], d_str, dates)
            if n_prev <= 0:
                continue
            n_enr = _enrich_day_bars(n_bars)
            tim = get_session_timings(d_str)
            eod_min = int(tim["eod_flatten_min"])

            # Sector intraday returns at each minute bucket
            sec_bar_chg: Dict[str, Dict[int, float]] = {}
            sec_vwap_ok: Dict[str, Dict[int, bool]] = {}
            for sec, idx_sym in SECTOR_TO_IDX.items():
                sb = bars_map.get(idx_sym, {}).get(d_str, [])
                sp = _day_prev_close(bars_map.get(idx_sym, {}), d_str, dates)
                if not sb or sp <= 0:
                    continue
                se = _enrich_day_bars(sb)
                sec_bar_chg[sec] = {b["minutesIst"]: ((b["c"] - sp) / sp) * 100.0 for b in se}
                sec_vwap_ok[sec] = {b["minutesIst"]: (b["c"] >= b["vwap"]) for b in se}

            used_today: set[str] = set()
            open_until_by_sector: Dict[str, int] = {}
            trades_today = 0

            # Pre-enrich stocks for this date
            day_stocks: Dict[str, Tuple[List[Dict[str, Any]], float, float, float, float]] = {}
            for sym in eq_syms:
                sb = bars_map[sym].get(d_str, [])
                if len(sb) < 20:
                    continue
                pc = _day_prev_close(bars_map[sym], d_str, dates)
                if pc <= 0:
                    continue
                enr = _enrich_day_bars(sb)
                atr_pct = daily_atr_map.get((sym, d_str), 2.4)
                if not (1.4 <= atr_pct <= 7.5):
                    continue
                or_bars = [b for b in enr if b["minutesIst"] <= 565]
                if len(or_bars) < 2:
                    continue
                or_h = max(b["h"] for b in or_bars)
                or_l = min(b["l"] for b in or_bars)
                day_stocks[sym] = (enr, pc, atr_pct, or_h, or_l)

            # Build per-bar candidate scan chronologically
            n_by_min = {b["minutesIst"]: b for b in n_enr}
            scan_mins = sorted(n_by_min.keys())
            for m in scan_mins:
                if trades_today >= 3 or m < 565 or m >= (eod_min - 20):
                    continue
                nb = n_by_min[m]
                n_chg = ((nb["c"] - n_prev) / n_prev) * 100.0
                # Rank sectors at minute m
                sec_ranks_now = sorted(
                    [(sec, chg_map.get(m, 0.0)) for sec, chg_map in sec_bar_chg.items()],
                    key=lambda x: x[1],
                    reverse=True,
                )
                sec_rank_idx = {sec: i + 1 for i, (sec, _) in enumerate(sec_ranks_now)}
                n_secs = len(sec_ranks_now)

                cands = []
                for sym, (enr, pc, atr_pct, or_h, or_l) in day_stocks.items():
                    if sym in used_today:
                        continue
                    sec = CORE_SECTOR_MAP[sym]
                    if open_until_by_sector.get(sec, -1) > m:
                        continue
                    # Locate bar index at minute m
                    b_idx = None
                    for ii, bb in enumerate(enr):
                        if bb["minutesIst"] == m:
                            b_idx = ii
                            break
                    if b_idx is None or b_idx < 3 or b_idx >= len(enr) - 2:
                        continue
                    b = enr[b_idx]
                    rng = max(0.05, b["h"] - b["l"])
                    clv = ((b["c"] - b["l"]) - (b["h"] - b["c"])) / rng
                    upper_wick = (b["h"] - max(b["o"], b["c"])) / rng
                    lower_wick = (min(b["o"], b["c"]) - b["l"]) / rng
                    gap_pct = ((enr[0]["o"] - pc) / pc) * 100.0
                    gap_z = gap_pct / max(0.6, atr_pct * 0.55)
                    day_chg = ((b["c"] - pc) / pc) * 100.0
                    rs_nifty = day_chg - n_chg
                    sec_chg = sec_bar_chg.get(sec, {}).get(m, n_chg)
                    rs_sec = day_chg - sec_chg
                    hist_v = tod_vol_hist[(sym, m)]
                    med_v = float(np.median(hist_v[-15:])) if len(hist_v) >= 3 else float(np.mean([x["v"] for x in enr[:b_idx + 1]]) or 1.0)
                    rvol = b["v"] / max(1.0, med_v)
                    ext_vwap_atr = (b["c"] - b["vwap"]) / max(b["c"] * 0.002, b["atr5"])
                    open_move_atr = abs(b["c"] - enr[0]["o"]) / max(0.5, pc * atr_pct / 100.0)
                    sr = sec_rank_idx.get(sec, max(1, n_secs // 2))

                    # --- FAMILY CHECKS ---
                    # 1. E1_ORB_DRIVE
                    if enable_e1_orb and 580 <= m <= 630 and rvol >= (1.65 * rvol_mult_scale):
                        if b["c"] > or_h and b["c"] > b["vwap"] and clv >= 0.35 and upper_wick <= 0.30 and ext_vwap_atr <= 1.25 and open_move_atr <= 0.55 and abs(gap_pct) <= 0.85 * atr_pct:
                            r1_ok = rank1_override and (sr == 1) and (sec_chg >= 1.0) and sec_vwap_ok.get(sec, {}).get(m, False) and (rs_nifty >= 1.8) and (rvol >= 2.2) and (n_chg > -0.35)
                            if (n_chg >= 0.15 and sec_vwap_ok.get(sec, {}).get(m, True)) or r1_ok:
                                q_sc = (70.0 + min(22.0, (rvol - 1.5) * 6 + max(0.0, rs_nifty) * 5 + (2.0 if sr <= 3 else 0.0)))
                                if ortho_ranker:
                                    ortho = (rs_sec / max(1.0, atr_pct)) * math.log1p(rvol)
                                    score = 70.0 + ortho * 10.0
                                else:
                                    score = q_sc
                                if score >= q_cutoff:
                                    raw_sl = min(or_l, b["l"]) - 0.25 * b["atr5"]
                                    sl_cl = max(b["c"] * (1.0 - 0.0185), min(b["c"] * (1.0 - 0.0085), raw_sl))
                                    cands.append((score, sym, sec, "LONG", "E1_ORB_DRIVE", b_idx, enr, nudge_odd_stop(sl_cl, "LONG"), or_h, b["l"]))
                        elif b["c"] < or_l and b["c"] < b["vwap"] and (-clv) >= 0.35 and lower_wick <= 0.30 and (-ext_vwap_atr) <= 1.25 and open_move_atr <= 0.55 and abs(gap_pct) <= 0.85 * atr_pct:
                            if n_chg <= -0.15 and not sec_vwap_ok.get(sec, {}).get(m, False):
                                score = (70.0 + min(22.0, (rvol - 1.5) * 6 + max(0.0, -rs_nifty) * 5 + (2.0 if sr >= n_secs - 2 else 0.0)))
                                if ortho_ranker:
                                    score = 70.0 + ((-rs_sec) / max(1.0, atr_pct)) * math.log1p(rvol) * 10.0
                                if score >= q_cutoff:
                                    raw_sl = max(or_h, b["h"]) + 0.25 * b["atr5"]
                                    sl_cl = min(b["c"] * (1.0 + 0.0185), max(b["c"] * (1.0 + 0.0085), raw_sl))
                                    cands.append((score, sym, sec, "SHORT", "E1_ORB_DRIVE", b_idx, enr, nudge_odd_stop(sl_cl, "SHORT"), or_l, b["h"]))

                    # 2. E1_OVERGAP_EXHAUSTION (and Family B expanded gap fade)
                    if (enable_e1_overgap or enable_gap_fade_exp) and 565 <= m <= 630 and rvol >= (1.60 if enable_gap_fade_exp else 1.80) * rvol_mult_scale:
                        gz_thr = 1.10 if enable_gap_fade_exp else gap_z_min
                        if gap_z >= gz_thr and n_chg <= 0.85 and upper_wick >= (0.25 if enable_gap_fade_exp else 0.28) and clv <= -0.25:
                            sl_cl = min(b["c"] * (1.0 + 0.0185), max(b["c"] * (1.0 + 0.0085), max(b["h"], or_h) + 0.20 * b["atr5"]))
                            score = 74.0 + min(18.0, (gap_z - 1.0) * 6 + (rvol - 1.5) * 4)
                            cands.append((score, sym, sec, "SHORT", "GAP_FADE_EXP" if enable_gap_fade_exp else "E1_OVERGAP_EXHAUSTION", b_idx, enr, nudge_odd_stop(sl_cl, "SHORT"), b["c"], b["h"]))
                        elif enable_gap_fade_exp and gap_z <= -gz_thr and n_chg >= -0.85 and lower_wick >= 0.25 and clv >= 0.25:
                            sl_cl = max(b["c"] * (1.0 - 0.0185), min(b["c"] * (1.0 - 0.0085), min(b["l"], or_l) - 0.20 * b["atr5"]))
                            score = 74.0 + min(18.0, (-gap_z - 1.0) * 6 + (rvol - 1.5) * 4)
                            cands.append((score, sym, sec, "LONG", "GAP_FADE_EXP", b_idx, enr, nudge_odd_stop(sl_cl, "LONG"), b["c"], b["l"]))

                    # 3. E2_VWAP_RELOAD diagnostic
                    if enable_e2 and 615 <= m <= 815 and rvol >= 1.45 * rvol_mult_scale and abs(day_chg) >= 1.10 and -0.45 <= ext_vwap_atr <= 0.45:
                        if day_chg > 0 and clv >= 0.35 and b["c"] > b["vwap"] and n_chg >= 0.15:
                            sl_cl = max(b["c"] * (1.0 - 0.0185), min(b["c"] * (1.0 - 0.0085), b["vwap"] - 0.65 * b["atr5"]))
                            cands.append((72.0 + rvol * 3, sym, sec, "LONG", "E2_VWAP_RELOAD", b_idx, enr, nudge_odd_stop(sl_cl, "LONG"), b["c"], b["l"]))
                        elif day_chg < 0 and (-clv) >= 0.35 and b["c"] < b["vwap"] and n_chg <= -0.15:
                            sl_cl = min(b["c"] * (1.0 + 0.0185), max(b["c"] * (1.0 + 0.0085), b["vwap"] + 0.65 * b["atr5"]))
                            cands.append((72.0 + rvol * 3, sym, sec, "SHORT", "E2_VWAP_RELOAD", b_idx, enr, nudge_odd_stop(sl_cl, "SHORT"), b["c"], b["h"]))

                    # 4. Family E: Closing Flow Momentum (13:45-14:40 IST)
                    if enable_closing_flow and 825 <= m <= 880 and rvol >= 1.60 * rvol_mult_scale:
                        day_hi = max(x["h"] for x in enr[:b_idx + 1])
                        day_lo = min(x["l"] for x in enr[:b_idx + 1])
                        if (day_hi - b["c"]) / b["c"] <= 0.0035 and day_chg >= 1.0 and clv >= 0.40 and n_chg >= 0.10:
                            sl_cl = max(b["c"] * (1.0 - 0.015), min(b["c"] * (1.0 - 0.0085), b["c"] - 1.5 * b["atr5"]))
                            cands.append((73.0 + rvol * 3 + day_chg, sym, sec, "LONG", "CLOSING_FLOW_MOM", b_idx, enr, nudge_odd_stop(sl_cl, "LONG"), b["c"], b["l"]))
                        elif (b["c"] - day_lo) / b["c"] <= 0.0035 and day_chg <= -1.0 and (-clv) >= 0.40 and n_chg <= -0.10:
                            sl_cl = min(b["c"] * (1.0 + 0.015), max(b["c"] * (1.0 + 0.0085), b["c"] + 1.5 * b["atr5"]))
                            cands.append((73.0 + rvol * 3 - day_chg, sym, sec, "SHORT", "CLOSING_FLOW_MOM", b_idx, enr, nudge_odd_stop(sl_cl, "SHORT"), b["c"], b["h"]))

                cands.sort(key=lambda x: x[0], reverse=True)
                for score, sym, sec, direction, pb_name, b_idx, enr, sl_px, lvl, sig_ext in cands:
                    if trades_today >= 3 or sym in used_today or open_until_by_sector.get(sec, -1) > m:
                        continue
                    sig_bar = enr[b_idx]
                    next_bar = enr[b_idx + 1]

                    # Passive limit retest staging (Family C)
                    fill_idx = b_idx + 1
                    fill_px = float(next_bar["o"])
                    if enable_passive_ttl > 0 and pb_name == "E1_ORB_DRIVE":
                        mid = (sig_bar["h"] + sig_bar["l"]) / 2.0
                        limit_px = round(max(lvl * 1.0005, mid) if direction == "LONG" else min(lvl * 0.9995, mid), 2)
                        filled = False
                        for off in range(1, min(enable_passive_ttl + 1, len(enr) - b_idx)):
                            tb = enr[b_idx + off]
                            # DeLise strict trade-through fill
                            if (direction == "LONG" and tb["l"] < limit_px) or (direction == "SHORT" and tb["h"] > limit_px):
                                fill_idx = b_idx + off
                                fill_px = limit_px
                                filled = True
                                break
                        if not filled:
                            continue
                    # Re-check sizing with contract [650, 1100] clamped risk & 125k cap
                    entry_hhmm = (enr[fill_idx]["minutesIst"] // 60) * 100 + (enr[fill_idx]["minutesIst"] % 60)
                    sz = size_vol_parity_v21(
                        entry_px=fill_px, sl_px=sl_px, gross_risk_inr=850.0,
                        max_leverage=5.0, equity=100000.0, direction=direction,
                        rem_atr_pct=daily_atr_map.get((sym, d_str), 2.5),
                        adv_inr=adv_map.get(sym, 2e9), hhmm=entry_hhmm,
                    )
                    if not sz.get("ok"):
                        continue
                    qty = int(sz["qty"])
                    t1_px = float(sz["t1_px"])
                    fut = enr[fill_idx + 1:]
                    if not fut:
                        continue
                    res = _simulate_5m_exit(
                        direction=direction, entry_px=fill_px, sl_px=sl_px, t1_px=t1_px,
                        qty=qty, future_bars=fut, eod_min=eod_min,
                        use_fast_fail_20m=(e2_fast_fail if pb_name == "E2_VWAP_RELOAD" else True),
                        use_stagnation_65m=True, adv_inr=adv_map.get(sym, 2e9),
                        entry_min=int(enr[fill_idx]["minutesIst"]),
                        extra_latency_bps=extra_latency_bps,
                    )
                    used_today.add(sym)
                    open_until_by_sector[sec] = int(res["exit_min"])
                    trades_today += 1
                    trades.append({
                        "date": d_str, "symbol": sym, "sector": sec, "direction": direction,
                        "playbook": pb_name, "entry_min": int(enr[fill_idx]["minutesIst"]),
                        "entry_px": round(fill_px, 2), "t1_px": t1_px, "qty": qty,
                        "notional": round(fill_px * qty, 2), "score": round(score, 1),
                        **res,
                    })

            # Update ToD volume history strictly AFTER day ends (zero lookahead!)
            for sym, (enr, *_) in day_stocks.items():
                for bb in enr:
                    tod_vol_hist[(sym, bb["minutesIst"])].append(float(bb["v"]))

        return trades

    # Run core contestants + sensitivity perturbations
    configs = [
        ("V24_1_E1_BASELINE", dict(enable_e1_orb=True, enable_e1_overgap=True)),
        ("FAMILY_B_GAP_FADE_5M", dict(enable_e1_orb=False, enable_e1_overgap=False, enable_gap_fade_exp=True)),
        ("FAMILY_C_PASSIVE_RETEST_1BAR", dict(enable_e1_orb=True, enable_e1_overgap=True, enable_passive_ttl=1)),
        ("FAMILY_C_PASSIVE_RETEST_2BAR", dict(enable_e1_orb=True, enable_e1_overgap=True, enable_passive_ttl=2)),
        ("FAMILY_E_CLOSING_FLOW_MOM", dict(enable_e1_orb=False, enable_e1_overgap=False, enable_closing_flow=True)),
        ("ADDON_E2_VWAP_NO_20M", dict(enable_e1_orb=False, enable_e1_overgap=False, enable_e2=True, e2_fast_fail=False)),
        ("ADDON_E2_VWAP_WITH_20M", dict(enable_e1_orb=False, enable_e1_overgap=False, enable_e2=True, e2_fast_fail=True)),
        ("ADDON_RANK1_LEADER_OVERRIDE", dict(enable_e1_orb=True, enable_e1_overgap=True, rank1_override=True)),
        ("ADDON_ORTHO_2FACTOR_RANKER", dict(enable_e1_orb=True, enable_e1_overgap=True, ortho_ranker=True)),
    ]

    results = {}
    trade_logs = {}
    n_trials = len(configs) + 6  # include 3yr families + parameter perturbations in DSR count

    for name, kw in configs:
        tr = run_variant(name, **kw)
        tr_35s = run_variant(name + "_35S", extra_latency_bps=5.0, **kw)
        gas_net = sum(t["net"] for t in tr_35s)
        ps = {}
        if name == "V24_1_E1_BASELINE":
            for label, rscale, qc in [("rvol_m15", 0.85, 70.0), ("rvol_p15", 1.15, 70.0), ("q_65", 1.0, 65.0), ("q_75", 1.0, 75.0)]:
                t_s = run_variant(f"{name}_{label}", rvol_mult_scale=rscale, q_cutoff=qc, **kw)
                ps[label] = {"N": len(t_s), "Net": round(sum(x["net"] for x in t_s), 2)}
        results[name] = compute_scorecard(name, f"5m_{len(dates)}d", tr, n_trials=n_trials, gas_delayed_net=gas_net, param_sens=ps)
        trade_logs[name] = tr
        print(f"  [{name}] N={results[name]['N']} WR={results[name]['WR']}% Net=Rs{results[name]['Net']} PF={results[name]['PF']} DSR={results[name]['DSR']} 35sNet=Rs{results[name]['Gas35s_Net']}")

    return {"scorecards": results, "trades": trade_logs, "dates_count": len(dates), "date_min": dates[0] if dates else "", "date_max": dates[-1] if dates else ""}


# ---------------------------------------------------------------------------
# 3-Year Official Daily Families (A: Pairs, B: Gap Fade)
# ---------------------------------------------------------------------------
def run_3yr_daily_families(daily_df: pd.DataFrame, n_trials: int = 15) -> Dict[str, Any]:
    eq_df = daily_df[(~daily_df["symbol"].str.startswith("^")) & (~daily_df["Corp_Action_Cliff"])].copy()
    eq_df = eq_df.sort_values(["symbol", "date_str"]).reset_index(drop=True)
    idx_df = daily_df[daily_df["symbol"].str.startswith("^")].copy()
    idx_df = idx_df.sort_values(["symbol", "date_str"]).reset_index(drop=True)

    # Strictly causal T-1 sector return for ranking (zero lookahead!)
    idx_df["Prev_Ret_Pct"] = idx_df["Day_Ret_Pct"].shift(1)
    idx_df["Prev_5d_Pct"] = (idx_df["Prev_Close"] / idx_df["Close"].shift(6) - 1.0) * 100.0
    sec_rev = {v: k for k, v in SECTOR_TO_IDX.items()}
    sec_dates_rank: Dict[str, Tuple[str, str]] = {}
    for d_str, grp in idx_df[idx_df["symbol"].isin(sec_rev.keys())].groupby("date_str"):
        g = grp.dropna(subset=["Prev_5d_Pct"]).sort_values("Prev_5d_Pct", ascending=False)
        if len(g) >= 4:
            top_s = sec_rev[g.iloc[0]["symbol"]]
            bot_s = sec_rev[g.iloc[-1]["symbol"]]
            sec_dates_rank[str(d_str)] = (top_s, bot_s)

    # FAMILY A: Market-Neutral Sector Pairs (Rs 60k Long #1 Sector Leader + Rs 60k Short #1 Sector Laggard)
    pairs_trades = []
    eq_by_date = {str(d): g for d, g in eq_df.groupby("date_str")}
    for d_str, (top_sec, bot_sec) in sorted(sec_dates_rank.items()):
        g = eq_by_date.get(d_str)
        if g is None or g.empty:
            continue
        top_g = g[(g["sector"] == top_sec) & (g["ADV20_INR"] >= 5e8) & (g["Open"] >= 150) & (g["Open"] <= 15000)].dropna(subset=["Ret_5d_Pct"])
        bot_g = g[(g["sector"] == bot_sec) & (g["ADV20_INR"] >= 5e8) & (g["Open"] >= 150) & (g["Open"] <= 15000)].dropna(subset=["Ret_5d_Pct"])
        if top_g.empty or bot_g.empty:
            continue
        l_row = top_g.sort_values("Ret_5d_Pct", ascending=False).iloc[0]
        s_row = bot_g.sort_values("Ret_5d_Pct", ascending=True).iloc[0]
        l_qty = int(60000.0 // float(l_row["Open"]))
        s_qty = int(60000.0 // float(s_row["Open"]))
        if l_qty < 2 or s_qty < 2:
            continue
        lp = _calc_trade_pnl("LONG", l_qty, float(l_row["Open"]), float(l_row["Close"]), float(l_row["ADV20_INR"]), 920, 1515)
        sp = _calc_trade_pnl("SHORT", s_qty, float(s_row["Open"]), float(s_row["Close"]), float(s_row["ADV20_INR"]), 920, 1515)
        pairs_trades.append({
            "date": d_str, "symbol": f"{l_row['symbol']}/{s_row['symbol']}",
            "direction": "PAIR_LS", "playbook": "SECTOR_PAIRS_3YR",
            "gross": round(lp["gross"] + sp["gross"], 2),
            "friction": round(lp["friction"] + sp["friction"], 2),
            "slippage": round(lp["slippage"] + sp["slippage"], 2),
            "net": round(lp["net"] + sp["net"], 2),
        })

    # FAMILY B: 3-Year Daily Gap Exhaustion Fade (|Gap| >= 1.1 * ATR14%, fade Open->Close)
    def run_gap_fade_daily(atr_mult: float = 1.10) -> List[Dict[str, Any]]:
        out = []
        valid = eq_df.dropna(subset=["ATR14_Pct", "ADV20_INR", "Gap_Pct"]).copy()
        valid = valid[(valid["ADV20_INR"] >= 5e8) & (valid["Open"] >= 150) & (valid["Open"] <= 15000)]
        valid["Gap_ATR"] = valid["Gap_Pct"] / valid["ATR14_Pct"].clip(lower=0.8)
        for d_str, g in valid[valid["Gap_ATR"].abs() >= atr_mult].groupby("date_str"):
            g = g.reindex(g["Gap_ATR"].abs().sort_values(ascending=False).index).head(2)
            for r in g.itertuples(index=False):
                direction = "SHORT" if r.Gap_ATR > 0 else "LONG"
                qty = int(min(100000.0, 100000.0) // float(r.Open))
                if qty < 2:
                    continue
                pnl = _calc_trade_pnl(direction, qty, float(r.Open), float(r.Close), float(r.ADV20_INR), 920, 1515)
                out.append({
                    "date": str(d_str), "symbol": str(r.symbol), "direction": direction,
                    "playbook": "GAP_FADE_3YR", **pnl,
                })
        return out

    gap_base = run_gap_fade_daily(1.10)
    gap_sens = {}
    for lbl, am in [("atr_m15", 0.935), ("atr_p15", 1.265)]:
        gt = run_gap_fade_daily(am)
        gap_sens[lbl] = {"N": len(gt), "Net": round(sum(x["net"] for x in gt), 2)}

    sc_pairs = compute_scorecard("FAMILY_A_MARKET_NEUTRAL_PAIRS_3YR", "daily_3yr_977d", pairs_trades, n_trials=n_trials)
    sc_gap = compute_scorecard("FAMILY_B_GAP_EXHAUSTION_FADE_3YR", "daily_3yr_977d", gap_base, n_trials=n_trials, param_sens=gap_sens)
    print(f"  [FAMILY_A_PAIRS_3YR] N={sc_pairs['N']} WR={sc_pairs['WR']}% Net=Rs{sc_pairs['Net']} PF={sc_pairs['PF']} DSR={sc_pairs['DSR']}")
    print(f"  [FAMILY_B_GAP_FADE_3YR] N={sc_gap['N']} WR={sc_gap['WR']}% Net=Rs{sc_gap['Net']} PF={sc_gap['PF']} DSR={sc_gap['DSR']}")
    return {"scorecards": {sc_pairs["name"]: sc_pairs, sc_gap["name"]: sc_gap}}


# ---------------------------------------------------------------------------
# Family D: 6-Month Corporate Filings Event Study
# ---------------------------------------------------------------------------
def run_filings_study(daily_df: pd.DataFrame, filings_df: pd.DataFrame, n_trials: int = 15) -> Dict[str, Any]:
    if filings_df.empty:
        return {"scorecards": {}, "by_catalyst_type": {}}
    eq_df = daily_df[(~daily_df["symbol"].str.startswith("^")) & (~daily_df["Corp_Action_Cliff"])].copy()
    eq_lookup = eq_df.sort_values(["symbol", "date_str"]).groupby("symbol")
    sym_dates = {sym: g["date_str"].tolist() for sym, g in eq_lookup}
    sym_rows = {sym: {str(r.date_str): r for r in g.itertuples(index=False)} for sym, g in eq_lookup}

    all_trades = []
    by_cat: Dict[str, List[Dict[str, Any]]] = defaultdict(list)

    for f in filings_df.itertuples(index=False):
        sym = str(f.symbol)
        if sym not in sym_dates:
            continue
        try:
            dt = datetime.strptime(str(f.an_dt)[:11], "%d-%b-%Y")
        except Exception:
            continue
        f_date = dt.strftime("%Y-%m-%d")
        # If filing timestamp is after 15:15, enter next trading day Open->Close; else same day if >= open
        hh = 18
        m_tm = re.search(r"(\d{2}):(\d{2}):\d{2}", str(f.an_dt))
        if m_tm:
            hh = int(m_tm.group(1))
        d_list = sym_dates[sym]
        target_d = None
        for d in d_list:
            if (hh >= 9 and d > f_date) or (hh < 9 and d >= f_date):
                target_d = d
                break
        if not target_d:
            continue
        row = sym_rows[sym][target_d]
        adv = float(row.ADV20_INR) if pd.notna(row.ADV20_INR) else 2e9
        ret5 = float(row.Ret_5d_Pct) if pd.notna(row.Ret_5d_Pct) else 0.0
        cat = str(f.catalyst_type)
        # Directional hypothesis: ORDER_WIN/USFDA = LONG, BLOCK_OVERHANG/GUIDANCE_CUT = SHORT, EARNINGS = follow gap
        if cat in ("ORDER_WIN", "USFDA", "GUIDANCE_HIKE"):
            direction = "LONG"
        elif cat in ("BLOCK_OVERHANG", "GUIDANCE_CUT", "REGULATORY_SHOCK"):
            direction = "SHORT"
        elif cat == "EARNINGS":
            direction = "LONG" if float(row.Gap_Pct or 0) >= 0 else "SHORT"
        else:
            continue
        qty = int(80000.0 // float(row.Open))
        if qty < 2:
            continue
        pnl = _calc_trade_pnl(direction, qty, float(row.Open), float(row.Close), adv, 920, 1515)
        rec = {"date": target_d, "symbol": sym, "direction": direction, "playbook": f"FILING_{cat}", "ret5": round(ret5, 2), **pnl}
        by_cat[cat].append(rec)
        all_trades.append(rec)

    cat_summary = {}
    for cat, tlist in sorted(by_cat.items()):
        nets = np.array([x["net"] for x in tlist], dtype=float)
        gp, gl = float(nets[nets > 0].sum()), float(abs(nets[nets <= 0].sum()))
        cat_summary[cat] = {
            "N": int(len(tlist)),
            "WR": round(100.0 * float((nets > 0).mean()), 1),
            "Net": round(float(nets.sum()), 2),
            "Avg": round(float(nets.mean()), 2),
            "PF": round(gp / gl, 2) if gl > 0 else (9.99 if gp > 0 else 0.0),
        }
    sc = compute_scorecard("FAMILY_D_FILINGS_CATALYST_6M", "filings_6m", all_trades, n_trials=n_trials)
    print(f"  [FAMILY_D_FILINGS_6M] N={sc['N']} WR={sc['WR']}% Net=Rs{sc['Net']} PF={sc['PF']} DSR={sc['DSR']}")
    return {"scorecards": {sc["name"]: sc}, "by_catalyst_type": cat_summary}


def write_markdown_report(report: Dict[str, Any]) -> None:
    lines = [
        "# Phase 1 — 5-Family Intraday Alpha Tournament Report",
        "",
        f"**Generated (IST):** `{report['generated_ist']}`  ",
        f"**3-Year Daily Dataset:** `{report['daily_meta']['rows']}` rows, `{report['daily_meta']['trading_days']}` Nifty days (`{report['daily_meta']['min']}` .. `{report['daily_meta']['max']}`, `{report['daily_meta']['cliffs']}` corp-action cliffs excluded)  ",
        f"**Combined 5m Intraday Dataset:** `{report['m5_meta']['dates']}` days (`{report['m5_meta']['min']}` .. `{report['m5_meta']['max']}`)  ",
        f"**Historical Filings:** `{report['filings_meta']['rows']}` classified NSE announcements  ",
        "**Cost Basis:** Exact Zerodha 2026 MIS (`0.00307%` NSE txn) + `ADV_TIERED_BPS` slippage (`1.15x` sell asymmetry) + `+35s` GAS lag (`5 bps` stress)",
        "",
        "## Tournament Scorecard",
        "",
        "| Strategy | Dataset | N | WR % | Gross (₹) | Friction (% Gross) | Net (₹) | PF | Sharpe | DSR | 2x Slip Net | +35s GAS Net | DropTop10 PF | MC95 DD% |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for sc in report["scorecards"].values():
        g35 = f"₹{sc['Gas35s_Net']:,.0f}" if sc["Gas35s_Net"] is not None else "—"
        lines.append(
            f"| `{sc['name']}` | {sc['dataset']} | {sc['N']} | {sc['WR']:.1f}% | ₹{sc['Gross']:,.0f} | "
            f"₹{sc['Friction']:,.0f} ({sc['Fric_Pct_Gross']:.1f}%) | **₹{sc['Net']:,.0f}** | **{sc['PF']:.2f}** | "
            f"{sc['Sharpe']:.2f} | {sc['DSR']:.3f} | ₹{sc['Slip2x_Net']:,.0f} | {g35} | {sc['DropTop10_PF']:.2f} | {sc['MC95_DD_Pct']:.2f}% |"
        )

    lines += ["", "## Year-by-Year Split (3-Year Daily Families)", ""]
    for nm in ["FAMILY_A_MARKET_NEUTRAL_PAIRS_3YR", "FAMILY_B_GAP_EXHAUSTION_FADE_3YR"]:
        sc = report["scorecards"].get(nm)
        if not sc or not sc.get("By_Year"):
            continue
        lines.append(f"### `{nm}`")
        lines.append("| Year | N | WR % | Net (₹) | PF |")
        lines.append("|---|---:|---:|---:|---:|")
        for yr, st in sorted(sc["By_Year"].items()):
            lines.append(f"| {yr} | {st['N']} | {st['WR']:.1f}% | ₹{st['Net']:,.2f} | {st['PF']:.2f} |")
        lines.append("")

    if report.get("filings_by_catalyst_type"):
        lines += ["## Family D — Catalyst Base Rates (6-Month Open-to-Close)", "", "| Catalyst Type | N | WR % | Net (₹) | Avg (₹) | PF |", "|---|---:|---:|---:|---:|---:|"]
        for cat, st in report["filings_by_catalyst_type"].items():
            lines.append(f"| `{cat}` | {st['N']} | {st['WR']:.1f}% | ₹{st['Net']:,.2f} | ₹{st['Avg']:,.2f} | {st['PF']:.2f} |")
        lines.append("")

    OUT_MD.parent.mkdir(parents=True, exist_ok=True)
    OUT_MD.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> None:
    print("Loading datasets...")
    daily_df = pd.read_parquet(DAILY_3YR_PATH)
    daily_atr_map = _get_daily_atr_map(daily_df)
    filings_df = pd.read_parquet(FILINGS_PATH) if FILINGS_PATH.exists() else pd.DataFrame()
    bars_map, m5_dates, adv_map = load_combined_5m()
    print(f"5m dates={len(m5_dates)} ({m5_dates[0]}..{m5_dates[-1]}) | 3yr rows={len(daily_df)} | filings={len(filings_df)}")

    print("\nRunning 5m intraday contestants...")
    res_5m = run_5m_tournament(bars_map, m5_dates, adv_map, daily_atr_map)

    print("\nRunning 3-year daily families...")
    res_3yr = run_3yr_daily_families(daily_df, n_trials=15)

    print("\nRunning 6-month filings catalyst study...")
    res_fil = run_filings_study(daily_df, filings_df, n_trials=15)

    all_sc = {}
    all_sc.update(res_5m["scorecards"])
    all_sc.update(res_3yr["scorecards"])
    all_sc.update(res_fil["scorecards"])

    n_eq = daily_df[~daily_df["symbol"].str.startswith("^")]
    report = {
        "generated_ist": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"),
        "daily_meta": {
            "rows": int(len(daily_df)),
            "trading_days": int(daily_df[daily_df["symbol"] == "^NSEI"]["date_str"].nunique()),
            "min": str(daily_df["date_str"].min()),
            "max": str(daily_df["date_str"].max()),
            "cliffs": int(n_eq["Corp_Action_Cliff"].sum()),
        },
        "m5_meta": {"dates": res_5m["dates_count"], "min": res_5m["date_min"], "max": res_5m["date_max"]},
        "filings_meta": {"rows": int(len(filings_df))},
        "scorecards": all_sc,
        "filings_by_catalyst_type": res_fil["by_catalyst_type"],
        "baseline_trades": res_5m["trades"].get("V24_1_E1_BASELINE", []),
        "passive_trades": res_5m["trades"].get("FAMILY_C_PASSIVE_RETEST_2BAR", []),
        "e2_no20m_trades": res_5m["trades"].get("ADDON_E2_VWAP_NO_20M", []),
        "e2_20m_trades": res_5m["trades"].get("ADDON_E2_VWAP_WITH_20M", []),
    }
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(report, indent=2), encoding="utf-8")
    write_markdown_report(report)
    print(f"\nSaved:\n  {OUT_JSON}\n  {OUT_MD}")


if __name__ == "__main__":
    main()
