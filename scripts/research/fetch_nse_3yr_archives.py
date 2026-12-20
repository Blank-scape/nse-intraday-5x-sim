"""
Phase 1: Resumable 3-Year NSE Daily Data Engine (2023-01-01 .. 2026-12-18).

- Downloads daily OHLCV + Adj Close for all 68 CORE_SECTOR_MAP equities,
  Nifty 50, Midcap 50, 9 NSE Sector Indices, and India VIX via yfinance.
- Flags & marks unadjusted overnight corporate-action cliffs (|Open/PrevClose - 1| > 20%
  or AdjClose/Close ratio jump > 5%) so downstream backtests can cleanly exclude them.
- Probes NSE FII Participant OI archive availability cleanly and logs exact HTTP status
  (never fabricates missing data).
- Outputs:
    data/research/nse_daily_3yr.parquet  (gitignored raw parquet)
    reports/nse_daily_3yr_audit.json     (lightweight committed metadata audit)
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests
import yfinance as yf

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR / "scripts"))

from quant_factory import CORE_SECTOR_MAP, NSE_INDEX_NAME_TO_TICKER, HEADERS_NSE

IST = ZoneInfo("Asia/Kolkata")
OUT_PARQUET = ROOT_DIR / "data" / "research" / "nse_daily_3yr.parquet"
OUT_AUDIT = ROOT_DIR / "reports" / "nse_daily_3yr_audit.json"


def _to_yf_symbol(sym: str) -> str:
    if sym.startswith("^"):
        return sym
    return f"{sym}.NS"


def _probe_fii_archive(dates: List[str], max_sample: int = 5) -> Dict[str, Any]:
    """Quickly probe NSE participant OI CSV availability on recent trading dates."""
    sess = requests.Session()
    sess.headers.update(HEADERS_NSE)
    warm_status = None
    try:
        rw = sess.get("https://www.nseindia.com", timeout=10)
        warm_status = rw.status_code
    except Exception as exc:
        return {"warm_status": f"EXC:{type(exc).__name__}", "samples": []}

    samples = []
    for d in dates[-max_sample:]:
        ddmmyyyy = f"{d[8:10]}{d[5:7]}{d[0:4]}"
        url = f"https://nsearchives.nseindia.com/content/nsccl/fao_participant_oi_{ddmmyyyy}.csv"
        try:
            r = sess.get(url, timeout=10)
            samples.append({"date": d, "status": r.status_code, "bytes": len(r.content)})
        except Exception as exc:
            samples.append({"date": d, "status": f"EXC:{type(exc).__name__}", "bytes": 0})
        time.sleep(0.25)
    return {"warm_status": warm_status, "samples": samples}


def _fetch_fii_recent_oi(dates: List[str], max_days: int = 60) -> pd.DataFrame:
    """Fetch recent FII Index Futures net contracts / long% from NSE archives (best effort, zero mocking)."""
    sess = requests.Session()
    sess.headers.update(HEADERS_NSE)
    try:
        sess.get("https://www.nseindia.com", timeout=10)
    except Exception:
        pass
    rows = []
    for d in dates[-max_days:]:
        ddmmyyyy = f"{d[8:10]}{d[5:7]}{d[0:4]}"
        url = f"https://nsearchives.nseindia.com/content/nsccl/fao_participant_oi_{ddmmyyyy}.csv"
        try:
            r = sess.get(url, timeout=8)
            if r.status_code != 200 or "FII" not in r.text:
                continue
            for line in r.text.splitlines():
                if line.strip().startswith("FII"):
                    parts = [p.strip().replace('"', "") for p in line.split(",")]
                    if len(parts) >= 3:
                        fut_idx_long = float(parts[1])
                        fut_idx_short = float(parts[2])
                        tot = fut_idx_long + fut_idx_short
                        rows.append({
                            "date_str": d,
                            "fii_fut_idx_long": fut_idx_long,
                            "fii_fut_idx_short": fut_idx_short,
                            "fii_long_pct": round(fut_idx_long / tot, 4) if tot > 0 else np.nan,
                        })
                    break
        except Exception:
            continue
        time.sleep(0.1)
    return pd.DataFrame(rows)


def _normalize_yf_multi(raw: pd.DataFrame, tickers: List[str], ticker_to_sym: Dict[str, str]) -> pd.DataFrame:
    records = []
    if raw is None or raw.empty:
        return pd.DataFrame()

    is_multi = isinstance(raw.columns, pd.MultiIndex)
    for t in tickers:
        try:
            if is_multi:
                if t in raw.columns.get_level_values(0):
                    sub = raw[t].copy()
                elif t in raw.columns.get_level_values(1):
                    sub = raw.xs(t, level=1, axis=1).copy()
                else:
                    continue
            else:
                if len(tickers) == 1:
                    sub = raw.copy()
                else:
                    continue
        except Exception:
            continue

        if sub.empty:
            continue
        sub = sub.dropna(subset=["Open", "High", "Low", "Close"], how="any")
        if sub.empty:
            continue

        sym = ticker_to_sym[t]
        idx_dates = pd.to_datetime(sub.index).tz_localize(None).strftime("%Y-%m-%d")
        adj_col = sub["Adj Close"] if "Adj Close" in sub.columns else sub["Close"]
        df_sym = pd.DataFrame({
            "date_str": idx_dates,
            "symbol": sym,
            "sector": CORE_SECTOR_MAP.get(sym, "INDEX"),
            "Open": sub["Open"].astype(float).values,
            "High": sub["High"].astype(float).values,
            "Low": sub["Low"].astype(float).values,
            "Close": sub["Close"].astype(float).values,
            "Adj_Close": adj_col.astype(float).values,
            "Volume": sub["Volume"].fillna(0).astype(float).values if "Volume" in sub.columns else 0.0,
        })
        df_sym = df_sym.drop_duplicates(subset=["date_str"]).sort_values("date_str").reset_index(drop=True)

        # Compute causal T-1 features & corporate-action cliff flags
        df_sym["Prev_Close"] = df_sym["Close"].shift(1)
        df_sym["Adj_Ratio"] = np.where(df_sym["Close"] > 0, df_sym["Adj_Close"] / df_sym["Close"], 1.0)
        adj_ratio_prev = df_sym["Adj_Ratio"].shift(1)
        overnight_gap = np.where(df_sym["Prev_Close"] > 0, (df_sym["Open"] / df_sym["Prev_Close"]) - 1.0, 0.0)
        adj_jump = np.where(adj_ratio_prev > 0, np.abs(df_sym["Adj_Ratio"] / adj_ratio_prev - 1.0), 0.0)

        df_sym["Gap_Pct"] = overnight_gap * 100.0
        df_sym["Open_To_Close_Pct"] = np.where(df_sym["Open"] > 0, (df_sym["Close"] / df_sym["Open"] - 1.0) * 100.0, 0.0)
        df_sym["Day_Ret_Pct"] = np.where(df_sym["Prev_Close"] > 0, (df_sym["Close"] / df_sym["Prev_Close"] - 1.0) * 100.0, 0.0)
        df_sym["Turnover_INR"] = df_sym["Close"] * df_sym["Volume"]
        df_sym["ADV20_INR"] = df_sym["Turnover_INR"].rolling(20, min_periods=5).mean().shift(1)

        tr = np.maximum(
            df_sym["High"] - df_sym["Low"],
            np.maximum(
                np.abs(df_sym["High"] - df_sym["Prev_Close"].fillna(df_sym["Open"])),
                np.abs(df_sym["Low"] - df_sym["Prev_Close"].fillna(df_sym["Open"])),
            ),
        )
        df_sym["ATR14_Pct"] = (tr.rolling(14, min_periods=5).mean().shift(1) / df_sym["Prev_Close"]) * 100.0
        df_sym["Ret_5d_Pct"] = ((df_sym["Prev_Close"] / df_sym["Close"].shift(6)) - 1.0) * 100.0
        df_sym["Corp_Action_Cliff"] = ((np.abs(overnight_gap) > 0.20) | (adj_jump > 0.05)) & (df_sym["symbol"] != "^INDIAVIX")
        records.append(df_sym)

    if not records:
        return pd.DataFrame()
    return pd.concat(records, ignore_index=True)


def fetch_3yr_dataset(start: str = "2023-01-01", end: str = "2026-12-19", chunk_size: int = 20, resume: bool = True) -> Dict[str, Any]:
    eq_syms = sorted(CORE_SECTOR_MAP.keys())
    idx_syms = sorted(set(NSE_INDEX_NAME_TO_TICKER.values()))
    all_syms = eq_syms + idx_syms
    ticker_to_sym = {_to_yf_symbol(s): s for s in all_syms}
    all_tickers = list(ticker_to_sym.keys())

    existing_df = pd.DataFrame()
    existing_syms: set[str] = set()
    if resume and OUT_PARQUET.exists():
        try:
            existing_df = pd.read_parquet(OUT_PARQUET)
            existing_syms = set(existing_df["symbol"].unique())
        except Exception:
            existing_df = pd.DataFrame()

    todo_tickers = [t for t in all_tickers if ticker_to_sym[t] not in existing_syms]
    print(f"3yr fetch | total_syms={len(all_syms)} | cached={len(existing_syms)} | todo={len(todo_tickers)} | range={start}..{end}")

    chunks = [todo_tickers[i:i + chunk_size] for i in range(0, len(todo_tickers), chunk_size)]
    new_frames = []
    failed_tickers: List[str] = []

    for ci, ch in enumerate(chunks, 1):
        print(f"  Chunk {ci}/{len(chunks)} ({len(ch)} tickers)...")
        try:
            raw = yf.download(
                ch,
                start=start,
                end=end,
                interval="1d",
                auto_adjust=False,
                group_by="ticker",
                progress=False,
                threads=True,
            )
            df_c = _normalize_yf_multi(raw, ch, ticker_to_sym)
            if not df_c.empty:
                new_frames.append(df_c)
                got_syms = set(df_c["symbol"].unique())
                for t in ch:
                    if ticker_to_sym[t] not in got_syms:
                        failed_tickers.append(t)
            else:
                failed_tickers.extend(ch)
        except Exception as exc:
            print(f"  Chunk {ci} FAILED: {type(exc).__name__}: {exc}")
            failed_tickers.extend(ch)
        time.sleep(0.5)

    frames = [f for f in [existing_df] + new_frames if f is not None and not f.empty]
    if not frames:
        raise RuntimeError("No 3-year data downloaded!")
    merged = pd.concat(frames, ignore_index=True)
    merged = merged.drop_duplicates(subset=["date_str", "symbol"], keep="last").sort_values(["symbol", "date_str"]).reset_index(drop=True)

    # Probe & fetch recent FII participant OI (best effort, 60 trading days)
    nifty_dates = sorted(merged[merged["symbol"] == "^NSEI"]["date_str"].unique())
    fii_probe = _probe_fii_archive(nifty_dates, max_sample=5)
    fii_df = _fetch_fii_recent_oi(nifty_dates, max_days=60)
    if not fii_df.empty:
        fii_out = ROOT_DIR / "data" / "research" / "nse_fii_oi_recent.parquet"
        fii_out.parent.mkdir(parents=True, exist_ok=True)
        fii_df.to_parquet(fii_out, index=False)

    OUT_PARQUET.parent.mkdir(parents=True, exist_ok=True)
    merged.to_parquet(OUT_PARQUET, index=False)

    # Audit summary
    eq_only = merged[~merged["symbol"].str.startswith("^")]
    cliffs = eq_only[eq_only["Corp_Action_Cliff"]]
    n_days_nifty = len(nifty_dates)
    sym_counts = eq_only.groupby("symbol")["date_str"].count().to_dict()
    low_cov = {k: int(v) for k, v in sym_counts.items() if v < n_days_nifty - 25}
    audit = {
        "generated_ist": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"),
        "source": "yfinance_1d_unadjusted_plus_adjclose_with_cliff_guard",
        "parquet_path": str(OUT_PARQUET.relative_to(ROOT_DIR)).replace("\\", "/"),
        "file_size_mb": round(OUT_PARQUET.stat().st_size / (1024 * 1024), 2),
        "rows_total": int(len(merged)),
        "date_min": str(merged["date_str"].min()),
        "date_max": str(merged["date_str"].max()),
        "nifty_trading_days": int(n_days_nifty),
        "equities_covered": int(eq_only["symbol"].nunique()),
        "indices_covered": int(merged[merged["symbol"].str.startswith("^")]["symbol"].nunique()),
        "missing_or_failed_tickers": failed_tickers,
        "low_coverage_symbols": low_cov,
        "corp_action_cliffs_flagged": int(len(cliffs)),
        "sample_cliffs": cliffs[["date_str", "symbol", "Gap_Pct", "Corp_Action_Cliff"]].head(15).to_dict(orient="records"),
        "fii_archive_probe": fii_probe,
        "fii_recent_rows": int(len(fii_df)),
    }
    OUT_AUDIT.parent.mkdir(parents=True, exist_ok=True)
    OUT_AUDIT.write_text(json.dumps(audit, indent=2), encoding="utf-8")
    print(f"Saved {OUT_PARQUET} ({audit['file_size_mb']} MB, {audit['rows_total']} rows, {audit['nifty_trading_days']} Nifty days, {audit['equities_covered']} eq, {audit['indices_covered']} idx, {audit['corp_action_cliffs_flagged']} cliffs)")
    return audit


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch 3-year NSE daily dataset (resumable)")
    parser.add_argument("--start", default="2023-01-01")
    parser.add_argument("--end", default="2026-12-19")
    parser.add_argument("--no-resume", action="store_true")
    args = parser.parse_args()
    fetch_3yr_dataset(start=args.start, end=args.end, resume=not args.no_resume)


if __name__ == "__main__":
    main()
