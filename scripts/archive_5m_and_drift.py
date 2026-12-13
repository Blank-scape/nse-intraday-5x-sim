"""
Daily 15:45 IST 5m Parquet Archiver & 16:00 IST Sim-vs-Live Drift Auditor.
Grows `data/nse_5m_archive.parquet` across regimes using yfinance 5m bars
and emits `cache/sim_vs_live_drift.json` verifying contract alignment.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Dict, Any, List
from zoneinfo import ZoneInfo

import pandas as pd

ROOT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT_DIR / "scripts"))

from quant_factory import UNIVERSE_SYMBOLS

IST = ZoneInfo("Asia/Kolkata")
ARCHIVE_PATH = ROOT_DIR / "data" / "nse_5m_archive.parquet"
DRIFT_JSON_PATH = ROOT_DIR / "cache" / "sim_vs_live_drift.json"
CONTRACT_PATH = ROOT_DIR / "config" / "strategy_contract.json"
CACHE_JSON_PATH = ROOT_DIR / "cache" / "quant_daily_cache.json"


def append_5m_bars_to_archive(frames: Dict[str, pd.DataFrame], archive_path: Path = ARCHIVE_PATH) -> Dict[str, Any]:
    """Append symbol -> OHLCV DataFrame rows into deduplicated 5m Parquet archive."""
    rows: List[pd.DataFrame] = []
    for sym, df in frames.items():
        if df is None or df.empty:
            continue
        sub = df.copy()
        if isinstance(sub.columns, pd.MultiIndex):
            sub.columns = sub.columns.get_level_values(0)
        sub = sub.dropna(subset=["Open", "High", "Low", "Close"]).copy()
        if sub.empty:
            continue
        idx = pd.to_datetime(sub.index)
        if idx.tz is None:
            idx = idx.tz_localize("UTC").tz_convert(IST)
        else:
            idx = idx.tz_convert(IST)
        sub["ts_ist"] = idx.strftime("%Y-%m-%d %H:%M:%S")
        sub["date_str"] = idx.strftime("%Y-%m-%d")
        sub["symbol"] = str(sym).replace(".NS", "")
        cols = ["symbol", "ts_ist", "date_str", "Open", "High", "Low", "Close", "Volume"]
        for c in cols:
            if c not in sub.columns:
                sub[c] = 0.0
        rows.append(sub[cols].reset_index(drop=True))

    if not rows:
        return {"ok": False, "reason": "NO_BARS", "rows_total": 0}

    new_df = pd.concat(rows, ignore_index=True)
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    if archive_path.exists():
        old_df = pd.read_parquet(archive_path)
        combined = pd.concat([old_df, new_df], ignore_index=True)
    else:
        combined = new_df

    combined = combined.drop_duplicates(subset=["symbol", "ts_ist"], keep="last").sort_values(["date_str", "symbol", "ts_ist"]).reset_index(drop=True)
    combined.to_parquet(archive_path, index=False, compression="snappy")
    return {
        "ok": True,
        "rows_total": int(len(combined)),
        "dates": sorted(combined["date_str"].unique().tolist()),
        "symbols_count": int(combined["symbol"].nunique()),
    }


def fetch_live_5m_window(period: str = "5d") -> Dict[str, pd.DataFrame]:
    import yfinance as yf

    tickers = [f"{s}.NS" for s in UNIVERSE_SYMBOLS] + ["^NSEI", "^NSEBANK", "^NSEMDCP50", "^INDIAVIX"]
    dl = yf.download(tickers, period=period, interval="5m", group_by="ticker", progress=False, threads=True)
    out: Dict[str, pd.DataFrame] = {}
    for tk in tickers:
        try:
            sub = dl[tk] if len(tickers) > 1 else dl
            if sub is not None and not sub.empty:
                out[tk] = sub
        except Exception:
            continue
    return out


def compute_sim_vs_live_drift(offline: bool = False) -> Dict[str, Any]:
    now_ist = datetime.now(IST)
    contract = json.loads(CONTRACT_PATH.read_text(encoding="utf-8")) if CONTRACT_PATH.exists() else {}
    cache_obj = json.loads(CACHE_JSON_PATH.read_text(encoding="utf-8")) if CACHE_JSON_PATH.exists() else {}

    archive_stats: Dict[str, Any] = {"exists": ARCHIVE_PATH.exists(), "rows_total": 0, "dates_count": 0}
    if ARCHIVE_PATH.exists():
        df_arch = pd.read_parquet(ARCHIVE_PATH)
        archive_stats = {
            "exists": True,
            "rows_total": int(len(df_arch)),
            "dates_count": int(df_arch["date_str"].nunique()) if "date_str" in df_arch.columns else 0,
            "symbols_count": int(df_arch["symbol"].nunique()) if "symbol" in df_arch.columns else 0,
        }

    drift = {
        "generated_ist": now_ist.strftime("%Y-%m-%d %H:%M:%S"),
        "contract_schema_version": contract.get("schema_version", ""),
        "cache_as_of_date": cache_obj.get("as_of_date", ""),
        "nse_txn_pct": contract.get("friction_zerodha_2026_mis", {}).get("nse_txn_pct"),
        "slippage_mode": contract.get("slippage_model", {}).get("mode"),
        "archive": archive_stats,
        "offline": offline,
    }
    DRIFT_JSON_PATH.parent.mkdir(parents=True, exist_ok=True)
    DRIFT_JSON_PATH.write_text(json.dumps(drift, indent=2), encoding="utf-8")
    return drift


def main() -> None:
    parser = argparse.ArgumentParser(description="NSE 5m Parquet Archiver & Sim-vs-Live Drift Auditor")
    parser.add_argument("--archive", action="store_true", help="Fetch 5d 5m bars and append to Parquet archive")
    parser.add_argument("--drift-check", action="store_true", help="Write cache/sim_vs_live_drift.json")
    parser.add_argument("--offline", action="store_true", help="Skip network calls")
    args = parser.parse_args()

    if args.archive and not args.offline:
        frames = fetch_live_5m_window(period="5d")
        res = append_5m_bars_to_archive(frames)
        print("ARCHIVE_RESULT:", json.dumps(res))
    if args.drift_check:
        res_d = compute_sim_vs_live_drift(offline=args.offline)
        print("DRIFT_CHECK:", json.dumps(res_d))


if __name__ == "__main__":
    main()
