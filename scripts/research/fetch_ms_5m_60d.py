"""
Phase 8 Step 2.3: Download 60 days of 5m intraday bars for top 100 eligible
Mid/Smallcap sweet-spot tickers (MIS >= 4x, ADV Rs 20-250 Cr, ATR 2.5%-7.5%)
using `cache/zerodha_mis_leverage_map.json` and `data/research/nse_midsmall_3yr.parquet`.

Outputs (raw parquet gitignored):
    data/research/ms_5m_60d.parquet
    reports/ms_5m_60d_audit.json
"""

from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import yfinance as yf

ROOT_DIR = Path(__file__).resolve().parents[2]
IST = ZoneInfo("Asia/Kolkata")
MS_DAILY_PQ = ROOT_DIR / "data" / "research" / "nse_midsmall_3yr.parquet"
MIS_MAP_PATH = ROOT_DIR / "cache" / "zerodha_mis_leverage_map.json"
OUT_PARQUET = ROOT_DIR / "data" / "research" / "ms_5m_60d.parquet"
OUT_AUDIT = ROOT_DIR / "reports" / "ms_5m_60d_audit.json"


def select_top_100_sweet_spot() -> list[str]:
    ms = pd.read_parquet(MS_DAILY_PQ)
    mis_map = json.loads(MIS_MAP_PATH.read_text(encoding="utf-8"))
    recent = ms[(ms["date_str"] >= "2026-01-01") & (~ms["Corp_Action_Cliff"])]
    agg = recent.groupby("symbol").agg(
        med_adv_cr=("ADV20_INR", lambda s: float(np.nanmedian(s)) / 1e7 if len(s.dropna()) else 0.0),
        med_atr_pct=("ATR14_Pct", lambda s: float(np.nanmedian(s)) if len(s.dropna()) else 0.0),
    ).reset_index()
    agg["mis_lev"] = [float(mis_map.get(s, {}).get("mis_multiplier", 0.0)) for s in agg["symbol"]]
    elig = agg[
        (agg["mis_lev"] >= 4.0)
        & (agg["med_adv_cr"] >= 20.0)
        & (agg["med_adv_cr"] <= 250.0)
        & (agg["med_atr_pct"] >= 2.5)
        & (agg["med_atr_pct"] <= 7.5)
    ].copy()
    # Rank by liquidity * volatility product (ideal small-cap intraday candidates)
    elig["score"] = np.log1p(elig["med_adv_cr"]) * elig["med_atr_pct"]
    top = elig.sort_values("score", ascending=False).head(100)
    return top["symbol"].tolist()


def fetch_ms_5m() -> dict:
    syms = select_top_100_sweet_spot()
    tickers = [f"{s}.NS" for s in syms] + ["^NSEI", "^NSEMDCP50", "^INDIAVIX"]
    print(f"Fetching 60d 5m bars for {len(syms)} Mid/Smallcap sweet-spot tickers + 3 indices...")
    frames = []
    failed = []
    chunks = [tickers[i:i + 25] for i in range(0, len(tickers), 25)]
    for ci, ch in enumerate(chunks, 1):
        print(f"  Chunk {ci}/{len(chunks)} ({len(ch)} tickers)...")
        try:
            raw = yf.download(ch, period="60d", interval="5m", group_by="ticker", progress=False, threads=True)
            is_multi = isinstance(raw.columns, pd.MultiIndex)
            for tk in ch:
                sym = tk.replace(".NS", "")
                try:
                    sub = raw[tk].copy() if (is_multi and tk in raw.columns.get_level_values(0)) else (
                        raw.copy() if len(ch) == 1 else pd.DataFrame()
                    )
                except Exception:
                    failed.append(tk)
                    continue
                if sub is None or sub.empty:
                    failed.append(tk)
                    continue
                sub = sub.dropna(subset=["Open", "High", "Low", "Close"]).copy()
                if sub.empty:
                    failed.append(tk)
                    continue
                idx = pd.to_datetime(sub.index)
                idx = idx.tz_localize("UTC").tz_convert(IST) if idx.tz is None else idx.tz_convert(IST)
                frames.append(pd.DataFrame({
                    "symbol": sym,
                    "ts_ist": idx.strftime("%Y-%m-%d %H:%M:%S"),
                    "date_str": idx.strftime("%Y-%m-%d"),
                    "minutes_ist": idx.hour * 60 + idx.minute,
                    "Open": sub["Open"].astype(float).values,
                    "High": sub["High"].astype(float).values,
                    "Low": sub["Low"].astype(float).values,
                    "Close": sub["Close"].astype(float).values,
                    "Volume": sub["Volume"].fillna(0).astype(float).values if "Volume" in sub.columns else 0.0,
                }))
        except Exception as exc:
            print(f"  Chunk {ci} FAILED: {type(exc).__name__}: {exc}")
            failed.extend(ch)
        time.sleep(0.5)

    if not frames:
        raise RuntimeError("No 60d Mid/Smallcap 5m data fetched!")
    full = pd.concat(frames, ignore_index=True).drop_duplicates(subset=["symbol", "ts_ist"], keep="last").sort_values(["symbol", "ts_ist"]).reset_index(drop=True)
    OUT_PARQUET.parent.mkdir(parents=True, exist_ok=True)
    full.to_parquet(OUT_PARQUET, index=False, compression="snappy")

    n_dates = int(full[full["symbol"] == "^NSEI"]["date_str"].nunique())
    audit = {
        "generated_ist": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"),
        "parquet_path": str(OUT_PARQUET.relative_to(ROOT_DIR)).replace("\\", "/"),
        "file_size_mb": round(OUT_PARQUET.stat().st_size / (1024 * 1024), 2),
        "rows_total": int(len(full)),
        "symbols_fetched": int(full["symbol"].nunique()),
        "target_equities": len(syms),
        "nifty_dates": n_dates,
        "date_min": str(full["date_str"].min()),
        "date_max": str(full["date_str"].max()),
        "failed_tickers": failed,
        "symbols_sample": syms[:20],
    }
    OUT_AUDIT.parent.mkdir(parents=True, exist_ok=True)
    OUT_AUDIT.write_text(json.dumps(audit, indent=2), encoding="utf-8")
    print(f"Saved {OUT_PARQUET} ({audit['file_size_mb']} MB, {audit['rows_total']} rows, {audit['symbols_fetched']} syms, {n_dates} Nifty days)")
    return audit


if __name__ == "__main__":
    fetch_ms_5m()
