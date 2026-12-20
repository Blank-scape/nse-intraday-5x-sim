"""
Phase 1: 6-12 Month Historical NSE Corporate Announcements Collector.

Queries NSE's public corporate announcements endpoint in monthly windows
with warmed session cookies, classifies items by catalyst_type for our
68-stock CORE_SECTOR_MAP universe, and logs exact HTTP status codes on any
blocked/failed window (zero silent mocking).

Outputs:
    data/research/nse_filings_history.parquet  (gitignored raw parquet)
    reports/nse_filings_audit.json             (lightweight committed audit)
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List
from zoneinfo import ZoneInfo

import pandas as pd
import requests

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR / "scripts"))

from quant_factory import CORE_SECTOR_MAP, HEADERS_NSE

IST = ZoneInfo("Asia/Kolkata")
OUT_PARQUET = ROOT_DIR / "data" / "research" / "nse_filings_history.parquet"
OUT_AUDIT = ROOT_DIR / "reports" / "nse_filings_audit.json"


def classify_catalyst(subject: str, desc: str) -> str:
    txt = f"{subject} {desc}".upper()
    if any(k in txt for k in ("USFDA", "ANDA", "FDA APPROVAL", "EIR", "FORM 483")):
        return "USFDA"
    if any(k in txt for k in ("ORDER", "CONTRACT", "AWARD", "L1 BIDDER", "LOA", "BAG")):
        return "ORDER_WIN"
    if any(k in txt for k in ("GUIDANCE", "REVISES OUTLOOK", "PROFIT WARNING")):
        return "GUIDANCE_CUT" if any(n in txt for n in ("CUT", "LOWER", "DOWNGRADE", "WARNING")) else "GUIDANCE_HIKE"
    if any(k in txt for k in ("BLOCK DEAL", "OFS", "OFFER FOR SALE", "PLEDGE", "STAKE SALE")):
        return "BLOCK_OVERHANG"
    if any(k in txt for k in ("FINANCIAL RESULT", "QUARTERLY RESULT", "UNAUDITED", "AUDITED RESULT")):
        return "EARNINGS"
    if any(k in txt for k in ("DIVIDEND", "BONUS", "SPLIT", "BUYBACK", "RECORD DATE")):
        return "CORP_ACTION"
    if any(k in txt for k in ("PENALTY", "SHOW CAUSE", "SEBI", "TAX DEMAND", "GST DEMAND", "LITIGATION")):
        return "REGULATORY_SHOCK"
    return "OTHER"


def extract_deal_cr(text: str) -> float:
    m = re.search(r"(?:RS\.?|INR|₹)\s*([\d,]+(?:\.\d+)?)\s*(CR|CRORE|CRORES)", text.upper())
    if not m:
        return 0.0
    try:
        return float(m.group(1).replace(",", ""))
    except Exception:
        return 0.0


def fetch_filings_history(months: int = 6, end_date: str = "2026-12-18", universe_mode: str = "core") -> Dict[str, Any]:
    end_dt = datetime.strptime(end_date, "%Y-%m-%d")
    if universe_mode == "midsmall":
        ms_p = ROOT_DIR / "data" / "research" / "nse_midsmall_3yr.parquet"
        if not ms_p.exists():
            raise FileNotFoundError(f"Run fetch_nse_midsmall_3yr.py first: {ms_p}")
        ms_df = pd.read_parquet(ms_p, columns=["symbol", "sector", "Sweet_Spot_Flag"])
        sub = ms_df[ms_df["Sweet_Spot_Flag"]].drop_duplicates(subset=["symbol"])
        if sub.empty:
            sub = ms_df.drop_duplicates(subset=["symbol"])
        sec_map = {str(r.symbol): str(r.sector) for r in sub.itertuples(index=False)}
        universe = set(sec_map.keys())
        out_pq = ROOT_DIR / "data" / "research" / "nse_midsmall_filings.parquet"
        out_aud = ROOT_DIR / "reports" / "nse_midsmall_filings_audit.json"
    else:
        sec_map = CORE_SECTOR_MAP
        universe = set(CORE_SECTOR_MAP.keys())
        out_pq = OUT_PARQUET
        out_aud = OUT_AUDIT

    sess = requests.Session()
    sess.headers.update(HEADERS_NSE)
    warm_status = None
    try:
        rw = sess.get("https://www.nseindia.com", timeout=12)
        warm_status = rw.status_code
        sess.get("https://www.nseindia.com/companies-listing/corporate-filings-announcements", timeout=12)
    except Exception as exc:
        warm_status = f"EXC:{type(exc).__name__}"

    rows: List[Dict[str, Any]] = []
    window_logs: List[Dict[str, Any]] = []

    for m_idx in range(months):
        w_end = end_dt - timedelta(days=m_idx * 30)
        w_start = w_end - timedelta(days=29)
        from_s = w_start.strftime("%d-%m-%Y")
        to_s = w_end.strftime("%d-%m-%Y")
        url = f"https://www.nseindia.com/api/corporate-announcements?index=equities&from_date={from_s}&to_date={to_s}"
        try:
            r = sess.get(url, timeout=20)
            st = r.status_code
            if st != 200:
                window_logs.append({"from": from_s, "to": to_s, "status": st, "kept": 0, "raw_len": len(r.text)})
                print(f"  Window {from_s}..{to_s}: HTTP {st} (raw_len={len(r.text)})")
                time.sleep(1.0)
                continue
            payload = r.json()
            kept = 0
            if isinstance(payload, list):
                for item in payload:
                    sym = str(item.get("symbol") or "").strip().upper()
                    if sym not in universe:
                        continue
                    subj = str(item.get("desc") or "").strip()
                    txt = str(item.get("attchmntText") or "").strip()
                    dt_raw = str(item.get("an_dt") or item.get("sort_date") or "").strip()
                    cat = classify_catalyst(subj, txt)
                    if cat == "OTHER":
                        continue
                    rows.append({
                        "symbol": sym,
                        "sector": sec_map.get(sym, "UNKNOWN"),
                        "an_dt": dt_raw,
                        "catalyst_type": cat,
                        "deal_cr": extract_deal_cr(f"{subj} {txt}"),
                        "subject": subj[:120],
                        "excerpt": txt[:240],
                    })
                    kept += 1
            window_logs.append({"from": from_s, "to": to_s, "status": st, "raw_count": len(payload) if isinstance(payload, list) else 0, "kept": kept})
            print(f"  Window {from_s}..{to_s}: HTTP {st} | raw={len(payload) if isinstance(payload, list) else 0} | kept={kept}")
        except Exception as exc:
            window_logs.append({"from": from_s, "to": to_s, "status": f"EXC:{type(exc).__name__}", "err": str(exc)[:100], "kept": 0})
            print(f"  Window {from_s}..{to_s}: EXC {type(exc).__name__}: {exc}")
        time.sleep(0.8)

    df = pd.DataFrame(rows)
    if not df.empty:
        df = df.drop_duplicates(subset=["symbol", "an_dt", "catalyst_type", "subject"]).reset_index(drop=True)
        out_pq.parent.mkdir(parents=True, exist_ok=True)
        df.to_parquet(out_pq, index=False)

    cat_counts = df["catalyst_type"].value_counts().to_dict() if not df.empty else {}
    audit = {
        "generated_ist": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"),
        "universe_mode": universe_mode,
        "universe_size": len(universe),
        "warm_status": warm_status,
        "months_requested": months,
        "end_date": end_date,
        "rows_kept": int(len(df)),
        "symbols_covered": int(df["symbol"].nunique()) if not df.empty else 0,
        "catalyst_counts": {str(k): int(v) for k, v in cat_counts.items()},
        "windows": window_logs,
        "parquet_saved": bool(not df.empty),
    }
    out_aud.parent.mkdir(parents=True, exist_ok=True)
    out_aud.write_text(json.dumps(audit, indent=2), encoding="utf-8")
    print(f"Filings audit saved -> {out_aud} (rows_kept={audit['rows_kept']}, symbols={audit['symbols_covered']})")
    return audit


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch 6-12m NSE corporate announcements history")
    parser.add_argument("--months", type=int, default=6)
    parser.add_argument("--end-date", default="2026-12-18")
    parser.add_argument("--universe", choices=["core", "midsmall"], default="core")
    args = parser.parse_args()
    fetch_filings_history(months=args.months, end_date=args.end_date, universe_mode=args.universe)


if __name__ == "__main__":
    main()
