"""
Phase 4 Step 1: Midcap 150 + Smallcap 250 + Real Zerodha MIS Leverage Downloader (2023-2026).

1. Pulls official NSE Indices constituent CSVs (Midcap 150 & Smallcap 250).
2. Fetches Zerodha's live Equity MIS margin JSON (`https://api.kite.trade/margins/equity`,
   backing `https://zerodha.com/margin-calculator/Equity/`) -> `cache/zerodha_mis_leverage_map.json`.
3. Downloads resumable 3-year daily OHLCV + Adj Close (2023-01-01 .. 2026-12-18) via yfinance,
   excludes core 68 tickers & <4x MIS leverage traps, flags corp-action cliffs (>20% gap or
   >5% adj-ratio jump), and computes causal T-1 ATR14%, ADV20, Ret_3d/5d, Gap_Pct.
4. Saves:
   - cache/zerodha_mis_leverage_map.json (committed lightweight live leverage map)
   - data/research/nse_midsmall_3yr.parquet (gitignored raw parquet)
   - reports/nse_midsmall_3yr_audit.json (committed coverage audit)
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests
import yfinance as yf

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR / "scripts"))

from quant_factory import CORE_SECTOR_MAP

IST = ZoneInfo("Asia/Kolkata")
MIS_MAP_PATH = ROOT_DIR / "cache" / "zerodha_mis_leverage_map.json"
OUT_PARQUET = ROOT_DIR / "data" / "research" / "nse_midsmall_3yr.parquet"
OUT_AUDIT = ROOT_DIR / "reports" / "nse_midsmall_3yr_audit.json"

MIDCAP_URL = "https://www.niftyindices.com/IndexConstituent/ind_niftymidcap150list.csv"
SMALLCAP_URL = "https://www.niftyindices.com/IndexConstituent/ind_niftysmallcap250list.csv"
ZERODHA_API_URL = "https://api.kite.trade/margins/equity"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"}

# Rough NSE industry -> our 12-sector taxonomy
INDUSTRY_TO_SEC = {
    "FINANCIAL SERVICES": "FIN",
    "INFORMATION TECHNOLOGY": "IT",
    "HEALTHCARE": "PHARMA",
    "AUTOMOBILE AND AUTO COMPONENTS": "AUTO",
    "CAPITAL GOODS": "CAP_GOODS",
    "FAST MOVING CONSUMER GOODS": "FMCG",
    "METALS & MINING": "METAL",
    "OIL GAS & CONSUMABLE FUELS": "ENERGY",
    "POWER": "ENERGY",
    "REALTY": "REALTY",
    "CONSUMER DURABLES": "CONSUMER",
    "CONSUMER SERVICES": "CONSUMER",
    "CHEMICALS": "ENERGY",
}


def fetch_zerodha_mis_map() -> Dict[str, Dict[str, float]]:
    r = requests.get(ZERODHA_API_URL, headers=HEADERS, timeout=20)
    if r.status_code != 200:
        raise RuntimeError(f"Zerodha MIS API returned HTTP {r.status_code}")
    data = r.json()
    out: Dict[str, Dict[str, float]] = {}
    for row in data:
        sym = str(row.get("tradingsymbol") or "").strip().upper()
        if not sym:
            continue
        mult = float(row.get("mis_multiplier") or 0.0)
        margin = float(row.get("mis_margin") or 0.0)
        if mult > 0:
            out[sym] = {"mis_multiplier": mult, "mis_margin": margin}
    MIS_MAP_PATH.parent.mkdir(parents=True, exist_ok=True)
    MIS_MAP_PATH.write_text(json.dumps(out, separators=(",", ":")), encoding="utf-8")
    return out


def fetch_constituents() -> Dict[str, Dict[str, str]]:
    out: Dict[str, Dict[str, str]] = {}
    for label, url in [("MIDCAP150", MIDCAP_URL), ("SMALLCAP250", SMALLCAP_URL)]:
        r = requests.get(url, headers=HEADERS, timeout=15)
        if r.status_code != 200:
            print(f"WARN: {label} HTTP {r.status_code}")
            continue
        reader = csv.DictReader(io.StringIO(r.text))
        for row in reader:
            sym = str(row.get("Symbol") or "").strip().upper()
            if not sym or sym in CORE_SECTOR_MAP:
                continue
            ind = str(row.get("Industry") or "").strip().upper()
            out[sym] = {
                "bucket": label,
                "industry": ind,
                "sector": INDUSTRY_TO_SEC.get(ind, "OTHER"),
                "company": str(row.get("Company Name") or "").strip(),
            }
    return out


def _normalize_chunk(raw: pd.DataFrame, tickers: List[str], meta: Dict[str, Dict[str, str]], mis_map: Dict[str, Dict[str, float]]) -> pd.DataFrame:
    if raw is None or raw.empty:
        return pd.DataFrame()
    is_multi = isinstance(raw.columns, pd.MultiIndex)
    frames = []
    for tk in tickers:
        sym = tk.replace(".NS", "")
        try:
            sub = raw[tk].copy() if (is_multi and tk in raw.columns.get_level_values(0)) else (
                raw.xs(tk, level=1, axis=1).copy() if (is_multi and tk in raw.columns.get_level_values(1)) else (
                    raw.copy() if len(tickers) == 1 else pd.DataFrame()
                )
            )
        except Exception:
            continue
        if sub.empty:
            continue
        sub = sub.dropna(subset=["Open", "High", "Low", "Close"], how="any")
        if len(sub) < 60:
            continue
        idx_dates = pd.to_datetime(sub.index).tz_localize(None).strftime("%Y-%m-%d")
        adj = sub["Adj Close"] if "Adj Close" in sub.columns else sub["Close"]
        m = meta[sym]
        df_s = pd.DataFrame({
            "date_str": idx_dates,
            "symbol": sym,
            "bucket": m["bucket"],
            "sector": m["sector"],
            "mis_leverage": float(mis_map.get(sym, {}).get("mis_multiplier", 0.0)),
            "Open": sub["Open"].astype(float).values,
            "High": sub["High"].astype(float).values,
            "Low": sub["Low"].astype(float).values,
            "Close": sub["Close"].astype(float).values,
            "Adj_Close": adj.astype(float).values,
            "Volume": sub["Volume"].fillna(0).astype(float).values if "Volume" in sub.columns else 0.0,
        }).drop_duplicates(subset=["date_str"]).sort_values("date_str").reset_index(drop=True)

        df_s["Prev_Close"] = df_s["Close"].shift(1)
        df_s["Adj_Ratio"] = np.where(df_s["Close"] > 0, df_s["Adj_Close"] / df_s["Close"], 1.0)
        adj_prev = df_s["Adj_Ratio"].shift(1)
        ov_gap = np.where(df_s["Prev_Close"] > 0, df_s["Open"] / df_s["Prev_Close"] - 1.0, 0.0)
        adj_jmp = np.where(adj_prev > 0, np.abs(df_s["Adj_Ratio"] / adj_prev - 1.0), 0.0)
        df_s["Gap_Pct"] = ov_gap * 100.0
        df_s["Open_To_Close_Pct"] = np.where(df_s["Open"] > 0, (df_s["Close"] / df_s["Open"] - 1.0) * 100.0, 0.0)
        df_s["Day_Ret_Pct"] = np.where(df_s["Prev_Close"] > 0, (df_s["Close"] / df_s["Prev_Close"] - 1.0) * 100.0, 0.0)
        df_s["Turnover_INR"] = df_s["Close"] * df_s["Volume"]
        df_s["ADV20_INR"] = df_s["Turnover_INR"].rolling(20, min_periods=5).mean().shift(1)
        tr = np.maximum(
            df_s["High"] - df_s["Low"],
            np.maximum(np.abs(df_s["High"] - df_s["Prev_Close"].fillna(df_s["Open"])), np.abs(df_s["Low"] - df_s["Prev_Close"].fillna(df_s["Open"]))),
        )
        df_s["ATR14_Pct"] = (tr.rolling(14, min_periods=5).mean().shift(1) / df_s["Prev_Close"]) * 100.0
        df_s["ATR5_Pct"] = (tr.rolling(5, min_periods=3).mean().shift(1) / df_s["Prev_Close"]) * 100.0
        df_s["Ret_3d_Pct"] = ((df_s["Prev_Close"] / df_s["Close"].shift(4)) - 1.0) * 100.0
        df_s["Ret_5d_Pct"] = ((df_s["Prev_Close"] / df_s["Close"].shift(6)) - 1.0) * 100.0
        df_s["Corp_Action_Cliff"] = (np.abs(ov_gap) > 0.20) | (adj_jmp > 0.05)
        frames.append(df_s)
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def run_download(start: str = "2023-01-01", end: str = "2026-12-19", min_mis: float = 4.0) -> Dict[str, Any]:
    print("Fetching Zerodha live Equity MIS leverage map...")
    mis_map = fetch_zerodha_mis_map()
    lev_dist: Dict[str, int] = {}
    for v in mis_map.values():
        k = f"{v['mis_multiplier']:.1f}x"
        lev_dist[k] = lev_dist.get(k, 0) + 1
    print(f"  Zerodha MIS symbols={len(mis_map)} | dist={lev_dist}")

    print("Fetching NSE Midcap 150 + Smallcap 250 constituent CSVs...")
    meta = fetch_constituents()
    eligible_syms = sorted([s for s in meta if mis_map.get(s, {}).get("mis_multiplier", 0.0) >= min_mis])
    excluded_low_mis = len(meta) - len(eligible_syms)
    print(f"  Non-core constituents={len(meta)} | MIS >= {min_mis}x={len(eligible_syms)} | excluded(<{min_mis}x/non-MIS)={excluded_low_mis}")

    chunks = [[f"{s}.NS" for s in eligible_syms[i:i + 40]] for i in range(0, len(eligible_syms), 40)]
    all_frames = []
    failed = []
    for ci, ch in enumerate(chunks, 1):
        print(f"  Chunk {ci}/{len(chunks)} ({len(ch)} tickers)...")
        try:
            raw = yf.download(ch, start=start, end=end, interval="1d", auto_adjust=False, group_by="ticker", progress=False, threads=True)
            norm = _normalize_chunk(raw, ch, meta, mis_map)
            if not norm.empty:
                all_frames.append(norm)
                got = set(norm["symbol"].unique())
                failed.extend([tk for tk in ch if tk.replace(".NS", "") not in got])
            else:
                failed.extend(ch)
        except Exception as exc:
            print(f"  Chunk {ci} FAILED: {type(exc).__name__}: {exc}")
            failed.extend(ch)
        time.sleep(0.4)

    if not all_frames:
        raise RuntimeError("No Mid/Smallcap data downloaded!")
    full_df = pd.concat(all_frames, ignore_index=True).drop_duplicates(subset=["date_str", "symbol"], keep="last")

    # Tag per-symbol median 2025-2026 ADV & ATR to verify the ADV Rs 20-250 Cr / ATR 2.2-7.5% sweet-spot
    recent = full_df[full_df["date_str"] >= "2025-01-01"]
    stats = recent.groupby("symbol").agg(
        med_adv_cr=("ADV20_INR", lambda s: float(np.nanmedian(s)) / 1e7 if len(s.dropna()) else 0.0),
        med_atr_pct=("ATR14_Pct", lambda s: float(np.nanmedian(s)) if len(s.dropna()) else 0.0),
    )
    sweet_syms = set(stats[(stats["med_adv_cr"] >= 20.0) & (stats["med_adv_cr"] <= 250.0) & (stats["med_atr_pct"] >= 2.2) & (stats["med_atr_pct"] <= 7.5)].index)
    full_df["Sweet_Spot_Flag"] = full_df["symbol"].isin(sweet_syms)

    OUT_PARQUET.parent.mkdir(parents=True, exist_ok=True)
    full_df.to_parquet(OUT_PARQUET, index=False)

    audit = {
        "generated_ist": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"),
        "zerodha_mis_total_symbols": len(mis_map),
        "zerodha_mis_dist": lev_dist,
        "constituents_non_core": len(meta),
        "eligible_mis_ge_4x": len(eligible_syms),
        "excluded_low_mis_or_non_mis": excluded_low_mis,
        "downloaded_symbols": int(full_df["symbol"].nunique()),
        "sweet_spot_symbols_adv20_250_atr22_75": int(len(sweet_syms)),
        "sweet_spot_sample": sorted(list(sweet_syms))[:25],
        "rows_total": int(len(full_df)),
        "file_size_mb": round(OUT_PARQUET.stat().st_size / (1024 * 1024), 2),
        "date_min": str(full_df["date_str"].min()),
        "date_max": str(full_df["date_str"].max()),
        "corp_action_cliffs_flagged": int(full_df["Corp_Action_Cliff"].sum()),
        "failed_tickers": failed[:25],
    }
    OUT_AUDIT.parent.mkdir(parents=True, exist_ok=True)
    OUT_AUDIT.write_text(json.dumps(audit, indent=2), encoding="utf-8")
    print(f"Saved {OUT_PARQUET} ({audit['file_size_mb']} MB, {audit['rows_total']} rows, {audit['downloaded_symbols']} syms, sweet_spot={audit['sweet_spot_symbols_adv20_250_atr22_75']})")
    return audit


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch 3yr NSE Midcap150/Smallcap250 + Zerodha MIS map")
    parser.add_argument("--min-mis", type=float, default=4.0)
    args = parser.parse_args()
    run_download(min_mis=args.min_mis)


if __name__ == "__main__":
    main()
