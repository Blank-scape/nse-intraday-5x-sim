"""
Phase 9 Step 2: Full 321-Ticker 60-Day 5m Execution Timing & Exit Study
for `MS_GAP_DN_ABOVE_50DMA`.

- Extends existing `data/research/ms_5m_60d.parquet` (103 syms) via `yfinance`
  to cover ALL 321 Mid/Smallcap sweet-spot tickers (`MIS >= 4x`, `ADV ₹20-250 Cr`,
  `Daily ATR 2.2%-7.5%`), saved to `data/research/ms_5m_60d_full321.parquet`
  (gitignored). Leaves `ms_5m_60d.parquet` intact.
- Compares:
    * Entry at 09:15:00 Open (+15 bps and +30 bps opening slippage)
    * Entry at 09:20:00 Open (5-minute delayed fill, tests missed-bounce cost)
    * Exits: `15:15` flat hold vs `+1.5R` T1 lock-and-trail vs `+2.0R` T1
      lock-and-trail vs `65m` stagnation cut.
- Fixed integer share sizing (`notional = min(100000, risk_inr / sl_pct)`,
  `qty = max(2, int(notional // entry_px))`) + real Zerodha 2026 `0.00307%` +
  `ADV_TIERED_BPS` slippage.
- Explicitly guards against Yahoo's `09:15` `v=0` anomaly.

Outputs: `reports/phase9_step2_5m_results.json`
"""

from __future__ import annotations

import json
import math
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import yfinance as yf

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR / "scripts"))
sys.path.insert(0, str(ROOT_DIR / "scripts" / "research"))

from intraday_core import (
    ZerodhaMisFriction,
    estimate_adv_tiered_exec_cost,
    get_session_timings,
    nudge_odd_stop,
)

IST = ZoneInfo("Asia/Kolkata")
CORE_DAILY_PQ = ROOT_DIR / "data" / "research" / "nse_daily_3yr.parquet"
MS_DAILY_PQ = ROOT_DIR / "data" / "research" / "nse_midsmall_3yr.parquet"
MIS_MAP_PATH = ROOT_DIR / "cache" / "zerodha_mis_leverage_map.json"
OLD_5M_PQ = ROOT_DIR / "data" / "research" / "ms_5m_60d.parquet"
FULL_5M_PQ = ROOT_DIR / "data" / "research" / "ms_5m_60d_full321.parquet"
OUT_JSON = ROOT_DIR / "reports" / "phase9_step2_5m_results.json"


def _download_5m_batch(syms: List[str], batch_size: int = 20) -> Tuple[pd.DataFrame, List[str]]:
    frames: List[pd.DataFrame] = []
    failed: List[str] = []
    total = len(syms)
    for start in range(0, total, batch_size):
        chunk = syms[start:start + batch_size]
        yf_tickers = [f"{s}.NS" for s in chunk]
        print(f"  Fetching 60d 5m batch {start + 1}..{start + len(chunk)}/{total} ({len(chunk)} syms)...", flush=True)
        try:
            raw = yf.download(
                yf_tickers,
                period="60d",
                interval="5m",
                group_by="ticker",
                auto_adjust=False,
                progress=False,
                threads=True,
            )
        except Exception as exc:
            print(f"    BATCH ERROR: {type(exc).__name__}: {str(exc)[:100]}", flush=True)
            failed.extend(chunk)
            time.sleep(2.0)
            continue

        if raw is None or raw.empty:
            failed.extend(chunk)
            continue

        for s, yft in zip(chunk, yf_tickers):
            try:
                if isinstance(raw.columns, pd.MultiIndex):
                    if yft not in raw.columns.get_level_values(0):
                        failed.append(s)
                        continue
                    sub = raw[yft].copy()
                else:
                    sub = raw.copy()
                sub = sub.dropna(subset=["Open", "High", "Low", "Close"])
                if sub.empty:
                    failed.append(s)
                    continue
                idx = pd.to_datetime(sub.index)
                if idx.tz is None:
                    idx = idx.tz_localize("UTC").tz_convert(IST)
                else:
                    idx = idx.tz_convert(IST)
                df_s = pd.DataFrame({
                    "symbol": s,
                    "ts_ist": idx.strftime("%Y-%m-%d %H:%M:%S"),
                    "date_str": idx.strftime("%Y-%m-%d"),
                    "minutes_ist": (idx.hour * 60 + idx.minute).astype(int),
                    "Open": sub["Open"].astype(float).to_numpy(),
                    "High": sub["High"].astype(float).to_numpy(),
                    "Low": sub["Low"].astype(float).to_numpy(),
                    "Close": sub["Close"].astype(float).to_numpy(),
                    "Volume": sub["Volume"].fillna(0.0).astype(float).to_numpy(),
                })
                # Keep regular session 09:15..15:30 IST
                df_s = df_s[(df_s["minutes_ist"] >= 555) & (df_s["minutes_ist"] <= 925)]
                if len(df_s) >= 20:
                    frames.append(df_s)
                else:
                    failed.append(s)
            except Exception as exc:
                print(f"    PARSE ERROR {s}: {type(exc).__name__}: {str(exc)[:80]}", flush=True)
                failed.append(s)
        time.sleep(0.6)

    out = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    return out, failed


def _ensure_full_321_parquet(target_syms: List[str]) -> Tuple[pd.DataFrame, Dict[str, Any]]:
    base_df = pd.DataFrame()
    if FULL_5M_PQ.exists():
        base_df = pd.read_parquet(FULL_5M_PQ)
    elif OLD_5M_PQ.exists():
        base_df = pd.read_parquet(OLD_5M_PQ)

    have_syms = set(base_df["symbol"].unique().tolist()) if not base_df.empty else set()
    missing = [s for s in target_syms if s not in have_syms]
    print(f"5m parquet check: target={len(target_syms)} | have={len(have_syms & set(target_syms))} | missing={len(missing)}", flush=True)

    failed_1: List[str] = []
    if missing:
        new_df, failed_1 = _download_5m_batch(missing, batch_size=20)
        # Single retry on failed symbols in smaller batches
        if failed_1:
            print(f"  Retrying {len(failed_1)} failed syms...", flush=True)
            retry_df, failed_2 = _download_5m_batch(failed_1, batch_size=8)
            if not retry_df.empty:
                new_df = pd.concat([new_df, retry_df], ignore_index=True) if not new_df.empty else retry_df
            failed_1 = failed_2
        if not new_df.empty:
            base_df = pd.concat([base_df, new_df], ignore_index=True) if not base_df.empty else new_df
            base_df = base_df.drop_duplicates(subset=["symbol", "ts_ist"], keep="last")
            base_df = base_df.sort_values(["symbol", "ts_ist"]).reset_index(drop=True)
            FULL_5M_PQ.parent.mkdir(parents=True, exist_ok=True)
            base_df.to_parquet(FULL_5M_PQ, index=False)

    # Check coverage & Yahoo 09:15 v=0 anomaly
    eq_df = base_df[base_df["symbol"].isin(set(target_syms))].copy()
    b915 = eq_df[eq_df["minutes_ist"] == 555]
    v0_pct = round(100.0 * float((b915["Volume"] <= 0).mean()), 1) if len(b915) else 0.0
    meta = {
        "target_syms": len(target_syms),
        "downloaded_syms": int(eq_df["symbol"].nunique()),
        "failed_syms": sorted(failed_1),
        "total_rows": int(len(base_df)),
        "size_mb": round(FULL_5M_PQ.stat().st_size / (1024 * 1024), 2) if FULL_5M_PQ.exists() else 0.0,
        "date_min": str(eq_df["date_str"].min()) if not eq_df.empty else "",
        "date_max": str(eq_df["date_str"].max()) if not eq_df.empty else "",
        "trading_days": int(eq_df["date_str"].nunique()) if not eq_df.empty else 0,
        "bar_0915_count": int(len(b915)),
        "bar_0915_vol_zero_pct": v0_pct,
    }
    print(f"Full 321 parquet ready: {meta}", flush=True)
    return base_df, meta


def _sim_5m_custom_exit(
    entry_px: float,
    sl_px: float,
    qty: int,
    bars_after: List[Dict[str, Any]],
    eod_min: int,
    entry_min: int,
    adv_inr: float,
    exit_mode: str,  # "FLAT_1515", "TRAIL_15R", "TRAIL_20R", "STAG_65M"
    extra_entry_bps: float = 0.0,
) -> Dict[str, Any]:
    eff_entry = entry_px * (1.0 + extra_entry_bps / 10000.0)
    sl_dist = max(eff_entry * 0.005, abs(eff_entry - sl_px))
    cur_sl = sl_px
    peak_r = 0.0
    t1_locked = False
    trail_r = 1.5 if exit_mode == "TRAIL_15R" else (2.0 if exit_mode == "TRAIL_20R" else 999.0)
    lock_r = 0.85 if exit_mode == "TRAIL_15R" else 1.20
    exit_px = bars_after[-1]["c"] if bars_after else eff_entry
    exit_min = bars_after[-1]["minutesIst"] if bars_after else entry_min
    exit_reason = f"EOD_{eod_min}"

    for b in bars_after:
        m = int(b["minutesIst"])
        # Check hard stop FIRST (conservative ordering)
        if b["l"] <= cur_sl:
            exit_px = cur_sl
            exit_min = m
            exit_reason = "T1_LOCK_TRAIL_HIT" if t1_locked else "HARD_SL_HIT"
            break
        hi_r = (b["h"] - eff_entry) / sl_dist
        cur_r = (b["c"] - eff_entry) / sl_dist
        peak_r = max(peak_r, hi_r)

        if exit_mode in ("TRAIL_15R", "TRAIL_20R"):
            if (not t1_locked) and peak_r >= trail_r:
                t1_locked = True
                cur_sl = max(cur_sl, eff_entry + lock_r * sl_dist)
            elif t1_locked:
                # Trail on closed 5m bar using max(2*atr5, 0.5*sl_dist)
                trail_gap = max(2.0 * b["atr5"], 0.5 * sl_dist)
                cur_sl = max(cur_sl, b["c"] - trail_gap)

        if exit_mode == "STAG_65M" and (m - entry_min) >= 65 and peak_r < 0.40 and cur_r <= 0.10:
            exit_px = b["c"]
            exit_min = m
            exit_reason = "STAG_65M_CUT"
            break

        if m >= eod_min:
            exit_px = b["c"]
            exit_min = m
            exit_reason = f"EOD_{eod_min}"
            break

    hhmm_in = (entry_min // 60) * 100 + (entry_min % 60)
    hhmm_out = (exit_min // 60) * 100 + (exit_min % 60)
    stat = ZerodhaMisFriction.calculate("LONG", qty, eff_entry, exit_px, include_slippage=False, exit_legs=1)
    s_in = estimate_adv_tiered_exec_cost(eff_entry, qty, adv_inr=adv_inr, side="BUY", hhmm=hhmm_in)
    s_out = estimate_adv_tiered_exec_cost(exit_px, qty, adv_inr=adv_inr, side="SELL", hhmm=hhmm_out)
    fric = float(stat.total) + float(s_in["total_inr"]) + float(s_out["total_inr"])
    slip_inr = float(s_in["total_inr"]) + float(s_out["total_inr"]) + (eff_entry - entry_px) * qty
    gross = (exit_px - eff_entry) * qty
    net = gross - fric
    return {
        "entry_px": round(eff_entry, 2),
        "exit_px": round(exit_px, 2),
        "exit_min": exit_min,
        "exit_reason": exit_reason,
        "gross": round(gross, 2),
        "friction": round(fric, 2),
        "slippage": round(slip_inr, 2),
        "net": round(net, 2),
    }


def _enrich_bars(g: pd.DataFrame) -> List[Dict[str, Any]]:
    trs: List[float] = []
    out: List[Dict[str, Any]] = []
    for row in g.itertuples(index=False):
        o, h, l, c, v = float(row.Open), float(row.High), float(row.Low), float(row.Close), float(row.Volume or 0.0)
        pc = out[-1]["c"] if out else o
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
        atr5 = max(c * 0.0025, float(np.mean(trs[-10:])))
        out.append({"minutesIst": int(row.minutes_ist), "o": o, "h": h, "l": l, "c": c, "v": v, "atr5": atr5})
    return out


def _summarize(name: str, trs: List[Dict[str, Any]]) -> Dict[str, Any]:
    if not trs:
        return {"name": name, "N": 0, "WR": 0.0, "Net": 0.0, "PF": 0.0}
    arr = np.array([t["net"] for t in trs], dtype=float)
    fric = float(sum(t["friction"] for t in trs))
    gross = float(sum(t["gross"] for t in trs))
    gp, gl = float(arr[arr > 0].sum()), float(abs(arr[arr <= 0].sum()))
    pf = round(gp / gl, 2) if gl > 0 else 9.99
    ex_counts: Dict[str, int] = {}
    for t in trs:
        ex_counts[t["exit_reason"]] = ex_counts.get(t["exit_reason"], 0) + 1
    avg_w = round(float(arr[arr > 0].mean()), 2) if (arr > 0).any() else 0.0
    avg_l = round(float(arr[arr <= 0].mean()), 2) if (arr <= 0).any() else 0.0
    return {
        "name": name,
        "N": int(len(arr)),
        "WR": round(100.0 * float((arr > 0).mean()), 1),
        "Gross": round(gross, 2),
        "Friction": round(fric, 2),
        "Net": round(float(arr.sum()), 2),
        "PF": pf,
        "Avg_Win": avg_w,
        "Avg_Loss": avg_l,
        "Exit_Breakdown": ex_counts,
    }


def main() -> None:
    core_df = pd.read_parquet(CORE_DAILY_PQ)
    ms_df = pd.read_parquet(MS_DAILY_PQ)
    mis_map = json.loads(MIS_MAP_PATH.read_text(encoding="utf-8"))

    # Exact 321 sweet-spot tickers
    ss_syms = sorted(ms_df[ms_df["Sweet_Spot_Flag"]]["symbol"].unique().tolist())
    df5, meta = _ensure_full_321_parquet(ss_syms)

    # Daily T-1 lookup for 60d window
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

    w = ms_df[(~ms_df["Corp_Action_Cliff"]) & (ms_df["Sweet_Spot_Flag"])].sort_values(["symbol", "date_str"]).copy()
    w["SMA50_T1"] = w.groupby("symbol")["Prev_Close"].transform(lambda s: s.rolling(50, min_periods=20).mean())
    w["Stock_Above_50"] = w["Prev_Close"] > w["SMA50_T1"]
    w = w.merge(n[["date_str", "Nifty_Gap_Pct"]], on="date_str", how="left")
    w = w.dropna(subset=["Prev_Close", "ATR14_Pct", "ADV20_INR"]).copy()
    daily_lu: Dict[Tuple[str, str], Tuple[float, float, float, bool, float, float, str]] = {}
    for r in w.itertuples(index=False):
        sec_gap = idx_gaps.get((str(r.sector), str(r.date_str)), float(r.Nifty_Gap_Pct) if pd.notna(r.Nifty_Gap_Pct) else 0.0)
        mis_lev = float((mis_map.get(str(r.symbol)) or {}).get("mis_multiplier", float(r.mis_leverage)))
        daily_lu[(str(r.symbol), str(r.date_str))] = (
            float(r.Prev_Close), float(r.ATR14_Pct), float(r.ADV20_INR),
            bool(r.Stock_Above_50) if pd.notna(r.Stock_Above_50) else False,
            sec_gap, mis_lev, str(r.sector),
        )

    # Index 5m bars
    eq5 = df5[df5["symbol"].isin(set(ss_syms))].copy()
    dates = sorted(eq5["date_str"].unique().tolist())
    grouped = {(str(s), str(d)): g.sort_values("minutes_ist") for (s, d), g in eq5.groupby(["symbol", "date_str"])}
    print(f"Scanning MS_GAP_DN_ABOVE_50DMA across {eq5['symbol'].nunique()} tickers x {len(dates)} dates ({dates[0]}..{dates[-1]})...", flush=True)

    # Build causal daily candidate pool (guarding against Yahoo 09:15 v=0 anomaly: NEVER drop on v=0!)
    candidates_by_day: Dict[str, List[Tuple[float, str, List[Dict[str, Any]], float, float, float, str]]] = {}
    v0_signal_count = 0
    for d_str in dates:
        day_cands = []
        for sym in ss_syms:
            g = grouped.get((sym, d_str))
            if g is None or len(g) < 20:
                continue
            dl = daily_lu.get((sym, d_str))
            if not dl:
                continue
            prev_c, atr_pct, adv_inr, abv50, sec_gap, mis_lev, sec = dl
            if (not abv50) or mis_lev < 4.0 or adv_inr < 2e8 or prev_c <= 0 or atr_pct < 1.5:
                continue
            bars = _enrich_bars(g)
            # Ensure first bar is 09:15 (555)
            b0 = bars[0]
            if b0["minutesIst"] != 555:
                continue
            op0 = b0["o"]
            if op0 < 150.0 or op0 > 15000.0:
                continue
            gap_pct = (op0 / prev_c - 1.0) * 100.0
            gap_atr = gap_pct / max(0.8, atr_pct)
            idio_atr = abs(gap_pct - sec_gap) / max(0.8, atr_pct)
            if gap_atr <= -1.1 and idio_atr >= 1.0:
                if b0["v"] <= 0:
                    v0_signal_count += 1
                day_cands.append((idio_atr, sym, bars, atr_pct, adv_inr, mis_lev, sec))
        if day_cands:
            day_cands.sort(key=lambda x: x[0], reverse=True)
            candidates_by_day[d_str] = day_cands

    total_raw_signals = sum(len(v) for v in candidates_by_day.values())
    print(f"Found {total_raw_signals} raw signals across {len(candidates_by_day)} active dates (09:15 v=0 signals retained: {v0_signal_count})", flush=True)

    # Compare timing & exit matrix with realistic portfolio cap (max 2/day, max 1/sector, real MIS leverage)
    # Also run UNCAPPED across all signals for pure statistical sample power!
    specs = [
        ("0915_OPEN_15BPS_FLAT1515", 0, 15.0, "FLAT_1515"),
        ("0915_OPEN_30BPS_FLAT1515", 0, 30.0, "FLAT_1515"),
        ("0915_OPEN_15BPS_TRAIL15R", 0, 15.0, "TRAIL_15R"),
        ("0915_OPEN_15BPS_TRAIL20R", 0, 15.0, "TRAIL_20R"),
        ("0915_OPEN_15BPS_STAG65M", 0, 15.0, "STAG_65M"),
        ("0920_OPEN_0BPS_FLAT1515", 1, 0.0, "FLAT_1515"),
        ("0920_OPEN_15BPS_FLAT1515", 1, 15.0, "FLAT_1515"),
        ("0920_OPEN_15BPS_TRAIL20R", 1, 15.0, "TRAIL_20R"),
        ("0920_OPEN_15BPS_STAG65M", 1, 15.0, "STAG_65M"),
    ]

    capped_results: Dict[str, Any] = {}
    uncapped_results: Dict[str, Any] = {}
    sample_trades_0915_flat: List[Dict[str, Any]] = []

    for mode_lbl, max_slots, one_sec, target_dict in [
        ("CAPPED_2SLOTS_1SEC", 2, True, capped_results),
        ("UNCAPPED_ALL", 0, False, uncapped_results),
    ]:
        print(f"\n=== {mode_lbl} ===", flush=True)
        for nm, entry_idx, extra_bps, ex_mode in specs:
            trs: List[Dict[str, Any]] = []
            for d_str in sorted(candidates_by_day.keys()):
                eod_m = int(get_session_timings(d_str)["eod_flatten_min"])
                used_secs: set[str] = set()
                margin_used = 0.0
                taken = 0
                for idio_atr, sym, bars, atr_pct, adv_inr, mis_lev, sec in candidates_by_day[d_str]:
                    if max_slots > 0 and taken >= max_slots:
                        break
                    if one_sec and sec in used_secs:
                        continue
                    if len(bars) <= entry_idx + 2:
                        continue
                    eb = bars[entry_idx]
                    # For 09:20 entry verify bar timestamp is 560 (allow 560..565 fallback)
                    if entry_idx == 1 and eb["minutesIst"] > 565:
                        continue
                    epx = float(eb["o"])
                    sl_pct = max(0.012, min(0.040, 0.65 * atr_pct / 100.0))
                    max_not = min(100000.0, 100000.0 * mis_lev)
                    notional = min(max_not, 1000.0 / sl_pct)
                    if max_slots > 0:
                        m_rem = 100000.0 - margin_used
                        if m_rem < 5000.0:
                            continue
                        if notional / mis_lev > m_rem:
                            notional = m_rem * mis_lev
                    qty = max(2, int(notional // epx))
                    sl_px = nudge_odd_stop(epx * (1.0 - sl_pct), "LONG")
                    r = _sim_5m_custom_exit(epx, sl_px, qty, bars[entry_idx + 1:], eod_m, eb["minutesIst"], adv_inr, ex_mode, extra_bps)
                    rec = {"date": d_str, "symbol": sym, "sector": sec, "qty": qty, "notional": round(qty * epx, 2), "entry_min": eb["minutesIst"], **r}
                    trs.append(rec)
                    used_secs.add(sec)
                    margin_used += (qty * epx) / mis_lev
                    taken += 1
            sm = _summarize(nm, trs)
            target_dict[nm] = sm
            if mode_lbl == "CAPPED_2SLOTS_1SEC" and nm == "0915_OPEN_15BPS_FLAT1515":
                sample_trades_0915_flat = trs
            print(f"  {nm:26s} | N={sm['N']:3d} WR={sm['WR']:4.1f}% PF={sm['PF']:4.2f} Net=Rs{sm['Net']:+9.0f} Fric=Rs{sm['Friction']:6.0f} AvgW={sm['Avg_Win']:+7.0f} AvgL={sm['Avg_Loss']:+7.0f}", flush=True)

    # Also measure exact 09:15 -> 09:20 open drift on all raw signals (missed-bounce metric)
    drifts_bps = [((bars[1]["o"] / bars[0]["o"]) - 1.0) * 10000.0 for day in candidates_by_day.values() for _, _, bars, _, _, _, _ in day if len(bars) > 1]
    drift_stats = {
        "n_signals": len(drifts_bps),
        "mean_0915_to_0920_bps": round(float(np.mean(drifts_bps)), 1) if drifts_bps else 0.0,
        "median_0915_to_0920_bps": round(float(np.median(drifts_bps)), 1) if drifts_bps else 0.0,
        "pct_bounced_up_by_0920": round(100.0 * float(np.mean([x > 0 for x in drifts_bps])), 1) if drifts_bps else 0.0,
    }
    print(f"\n09:15 -> 09:20 drift across all {len(drifts_bps)} signals: {drift_stats}", flush=True)

    out = {
        "generated_ist": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"),
        "parquet_meta": meta,
        "raw_signal_count": total_raw_signals,
        "active_dates": len(candidates_by_day),
        "v0_0915_signals_retained": v0_signal_count,
        "drift_0915_to_0920": drift_stats,
        "capped_2slots_1sec": capped_results,
        "uncapped_all": uncapped_results,
        "sample_trades_0915_flat": sample_trades_0915_flat[:15],
    }
    OUT_JSON.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(f"Saved {OUT_JSON}", flush=True)


if __name__ == "__main__":
    main()
