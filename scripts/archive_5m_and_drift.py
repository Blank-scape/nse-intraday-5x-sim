"""
Daily 15:45 IST 5m Parquet Archiver & 16:00 IST Sim-vs-Live Drift Auditor (v24.2).
Grows `data/nse_5m_archive.parquet` across regimes using yfinance 5m bars,
pulls live executed Sheet trades via the zero-GCP Apps Script bridge when
`INTRADAY_BRIDGE_URL` and `INTRADAY_BRIDGE_SECRET` are configured, and emits
`cache/sim_vs_live_drift.json`.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Dict, Any, List, Optional
from zoneinfo import ZoneInfo

import pandas as pd
import requests

ROOT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT_DIR / "scripts"))

from quant_factory import UNIVERSE_SYMBOLS

IST = ZoneInfo("Asia/Kolkata")
ARCHIVE_PATH = ROOT_DIR / "data" / "nse_5m_archive.parquet"
ARCHIVE_PARTS_DIR = ROOT_DIR / "data" / "archive_5m"
DRIFT_JSON_PATH = ROOT_DIR / "cache" / "sim_vs_live_drift.json"
CONTRACT_PATH = ROOT_DIR / "config" / "strategy_contract.json"
CACHE_JSON_PATH = ROOT_DIR / "cache" / "quant_daily_cache.json"


def load_5m_archive(legacy_path: Path = ARCHIVE_PATH, parts_dir: Path = ARCHIVE_PARTS_DIR) -> pd.DataFrame:
    """Transparently merge legacy `data/nse_5m_archive.parquet` + monthly `data/archive_5m/YYYY-MM.parquet`."""
    frames: List[pd.DataFrame] = []
    if Path(legacy_path).exists():
        frames.append(pd.read_parquet(legacy_path))
    p_dir = Path(parts_dir)
    if p_dir.exists():
        for pf in sorted(p_dir.glob("*.parquet")):
            frames.append(pd.read_parquet(pf))
    if not frames:
        return pd.DataFrame()
    comb = pd.concat(frames, ignore_index=True)
    return comb.drop_duplicates(subset=["symbol", "ts_ist"], keep="last").sort_values(["date_str", "symbol", "ts_ist"]).reset_index(drop=True)


def append_5m_bars_to_archive(
    frames: Dict[str, pd.DataFrame],
    archive_path: Path = ARCHIVE_PATH,
    parts_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    Append symbol -> OHLCV DataFrame rows into deduplicated monthly Parquet partitions
    under `data/archive_5m/YYYY-MM.parquet` (so daily CI commits stay small).
    When a custom `archive_path` is passed without `parts_dir`, writes directly to `archive_path`
    for backward-compatible unit tests.
    """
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
    use_monthly = (parts_dir is not None) or (Path(archive_path) == ARCHIVE_PATH)
    if use_monthly:
        p_dir = Path(parts_dir) if parts_dir is not None else ARCHIVE_PARTS_DIR
        p_dir.mkdir(parents=True, exist_ok=True)
        written_parts: List[str] = []
        new_df["_ym"] = new_df["date_str"].str[:7]
        for ym, grp in new_df.groupby("_ym"):
            part_file = p_dir / f"{ym}.parquet"
            g_clean = grp.drop(columns=["_ym"])
            if part_file.exists():
                comb_p = pd.concat([pd.read_parquet(part_file), g_clean], ignore_index=True)
            else:
                comb_p = g_clean
            comb_p = comb_p.drop_duplicates(subset=["symbol", "ts_ist"], keep="last").sort_values(["date_str", "symbol", "ts_ist"]).reset_index(drop=True)
            comb_p.to_parquet(part_file, index=False, compression="snappy")
            written_parts.append(part_file.name)
        merged = load_5m_archive(archive_path, p_dir)
        return {
            "ok": True,
            "mode": "monthly_partitioned",
            "parts_updated": written_parts,
            "rows_total": int(len(merged)),
            "dates": sorted(merged["date_str"].unique().tolist()),
            "symbols_count": int(merged["symbol"].nunique()),
        }

    archive_path = Path(archive_path)
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    if archive_path.exists():
        combined = pd.concat([pd.read_parquet(archive_path), new_df], ignore_index=True)
    else:
        combined = new_df
    combined = combined.drop_duplicates(subset=["symbol", "ts_ist"], keep="last").sort_values(["date_str", "symbol", "ts_ist"]).reset_index(drop=True)
    combined.to_parquet(archive_path, index=False, compression="snappy")
    return {
        "ok": True,
        "mode": "single_file",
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


def fetch_bridge_state(bridge_url: Optional[str] = None, bridge_secret: Optional[str] = None, timeout: int = 20) -> Dict[str, Any]:
    """Fetch read-only live Sheet state from SheetBridge.gs (zero silent mocking)."""
    url = str(bridge_url or os.environ.get("INTRADAY_BRIDGE_URL", "")).strip()
    secret = str(bridge_secret or os.environ.get("INTRADAY_BRIDGE_SECRET", "")).strip()
    if not url or not secret:
        return {"ok": False, "reason": "BRIDGE_SECRETS_NOT_SET"}
    try:
        r = requests.get(url, params={"action": "export_state", "token": secret}, timeout=timeout)
        if r.status_code != 200:
            return {"ok": False, "reason": f"HTTP_{r.status_code}"}
        payload = r.json()
        if not isinstance(payload, dict) or not payload.get("ok"):
            return {"ok": False, "reason": str(payload.get("error", "INVALID_BRIDGE_RESPONSE"))}
        return payload
    except Exception as exc:
        return {"ok": False, "reason": f"EXC_{type(exc).__name__}:{str(exc)[:80]}"}


def analyze_live_trade_drift(ledger_rows: List[Dict[str, Any]], archive_df: Optional[pd.DataFrame]) -> Dict[str, Any]:
    """Compare executed live Sheet trades against archived 5m bar opens for slippage & latency drift."""
    latencies: List[float] = []
    entry_drifts_bps: List[float] = []
    phantom_fills: List[str] = []
    missing_archive: List[str] = []

    lookup_by_sym_date = {}
    if archive_df is not None and not archive_df.empty:
        for (sym, d), grp in archive_df.groupby(["symbol", "date_str"]):
            lookup_by_sym_date[(str(sym), str(d))] = grp.sort_values("ts_ist")

    for row in ledger_rows:
        tid = str(row.get("Trade_ID") or "")
        sym = str(row.get("Symbol") or "").strip().upper()
        d_str = str(row.get("Session_Date") or "")[:10]
        if not sym or not d_str:
            continue
        lat_raw = row.get("Fill_Latency_Sec")
        try:
            if lat_raw not in ("", None):
                latencies.append(float(lat_raw))
        except Exception:
            pass
        try:
            epx = float(str(row.get("Entry_Price") or 0).replace("₹", "").replace(",", ""))
        except Exception:
            epx = 0.0
        dt_issued = str(row.get("Date_Issued") or "")
        if len(dt_issued) < 16 or epx <= 0:
            continue
        bars = lookup_by_sym_date.get((sym, d_str))
        if bars is None or bars.empty:
            missing_archive.append(tid)
            continue
        hhmm = dt_issued[11:16]
        matched = bars[bars["ts_ist"].str[11:16] == hhmm]
        if matched.empty:
            # fallback: closest prior 5m bar
            prior = bars[bars["ts_ist"].str[11:16] <= hhmm]
            matched = prior.iloc[-1:] if not prior.empty else bars.iloc[:1]
        bar = matched.iloc[0]
        lo, hi, op = float(bar["Low"]), float(bar["High"]), float(bar["Open"])
        if lo * 0.995 <= epx <= hi * 1.005:
            drift_bps = ((epx - op) / op) * 10000.0 if op > 0 else 0.0
            entry_drifts_bps.append(drift_bps)
        else:
            phantom_fills.append(tid)

    return {
        "trades_inspected": int(len(ledger_rows)),
        "latency_samples": int(len(latencies)),
        "avg_fill_latency_sec": round(sum(latencies) / len(latencies), 2) if latencies else None,
        "max_fill_latency_sec": round(max(latencies), 2) if latencies else None,
        "avg_entry_vs_bar_open_bps": round(sum(entry_drifts_bps) / len(entry_drifts_bps), 2) if entry_drifts_bps else None,
        "phantom_fills": phantom_fills[:10],
        "missing_archive_dates": len(missing_archive),
    }


def compute_sim_vs_live_drift(offline: bool = False, bridge_payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    now_ist = datetime.now(IST)
    contract = json.loads(CONTRACT_PATH.read_text(encoding="utf-8")) if CONTRACT_PATH.exists() else {}
    cache_obj = json.loads(CACHE_JSON_PATH.read_text(encoding="utf-8")) if CACHE_JSON_PATH.exists() else {}

    df_arch: Optional[pd.DataFrame] = None
    archive_stats: Dict[str, Any] = {"exists": ARCHIVE_PATH.exists() or ARCHIVE_PARTS_DIR.exists(), "rows_total": 0, "dates_count": 0}
    merged_arch = load_5m_archive(ARCHIVE_PATH, ARCHIVE_PARTS_DIR)
    if not merged_arch.empty:
        df_arch = merged_arch
        archive_stats = {
            "exists": True,
            "rows_total": int(len(df_arch)),
            "dates_count": int(df_arch["date_str"].nunique()) if "date_str" in df_arch.columns else 0,
            "symbols_count": int(df_arch["symbol"].nunique()) if "symbol" in df_arch.columns else 0,
        }

    live_bridge = bridge_payload
    if live_bridge is None and not offline:
        live_bridge = fetch_bridge_state()

    effective_offline = bool(offline or not (live_bridge and live_bridge.get("ok")))
    live_audit = None
    bridge_status = "OFFLINE_FLAG" if offline else "UNCONFIGURED"
    if live_bridge:
        if live_bridge.get("ok"):
            bridge_status = "CONNECTED"
            live_audit = analyze_live_trade_drift(live_bridge.get("ledger_rows", []), df_arch)
        else:
            bridge_status = str(live_bridge.get("reason", "BRIDGE_ERROR"))

    drift = {
        "generated_ist": now_ist.strftime("%Y-%m-%d %H:%M:%S"),
        "contract_schema_version": contract.get("schema_version", ""),
        "cache_as_of_date": cache_obj.get("as_of_date", ""),
        "nse_txn_pct": contract.get("friction_zerodha_2026_mis", {}).get("nse_txn_pct"),
        "slippage_mode": contract.get("slippage_model", {}).get("mode"),
        "archive": archive_stats,
        "bridge_status": bridge_status,
        "live_audit": live_audit,
        "offline": effective_offline,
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
