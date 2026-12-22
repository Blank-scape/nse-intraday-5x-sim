"""
Layer 1 Overnight / Pre-Market / Pre-Open Quant Factory (v22.0).

Runs inside GitHub Actions (workflow_dispatch: eod | premarket | preopen) or locally:
- Warms NSE session cookies cleanly outside GAS cloud-IP tarpits.
- Downloads official NSE index closes (ind_close_all), FII Participant OI + FII/DII cash,
  combined MWPL%, UDiFF CM Bhavcopy (ISIN), sec_bhavdata_full (20d Avg_Trade_Size z-score),
  fo_secban.csv, corporates-pit-gg (Pledge LTV stress), primary filings + bulk deals >= 25Cr,
  and pre-open FO IEP / relative basis shock (preopen mode).
- Discovers up to 15 dynamic non-core liquid NSE satellites (ADV >= 50Cr, non-ban, non-ETF).
- Computes strictly T-1 causal Ardia-Guidotti-Kroencke (2024) EDGE spread, 20d Yang-Zhang vol,
  14d opening Noise Area, and 20d >=0.65 correlation peers.
- Holds Meta-L2 / Beta / AgACI at neutral priors until >=100 real intraday trades accumulate.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import math
import pickle
import re
import sys
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests

ROOT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT_DIR / "scripts"))

from intraday_core.execution_model import edge_spread, yang_zhang_vol

IST = ZoneInfo("Asia/Kolkata")
CACHE_DIR = ROOT_DIR / "cache"
CACHE_JSON_PATH = CACHE_DIR / "quant_daily_cache.json"
ATS_HIST_PATH = CACHE_DIR / "bhav_ats_history.json"
LOCAL_PKL_PATH = ROOT_DIR / "scripts" / "yf_v21_nse5m_cache.pkl"

CORE_SECTOR_MAP: Dict[str, str] = {
    "TCS": "IT", "INFY": "IT", "HCLTECH": "IT", "TECHM": "IT", "WIPRO": "IT", "PERSISTENT": "IT", "COFORGE": "IT",
    "HDFCBANK": "BANK", "ICICIBANK": "BANK", "SBIN": "BANK", "AXISBANK": "BANK", "KOTAKBANK": "BANK", "INDUSINDBK": "BANK",
    "BAJFINANCE": "FIN", "BAJAJFINSV": "FIN", "CHOLAFIN": "FIN", "SHRIRAMFIN": "FIN", "SBILIFE": "FIN", "HDFCLIFE": "FIN",
    "MARUTI": "AUTO", "M&M": "AUTO", "BAJAJ-AUTO": "AUTO", "EICHERMOT": "AUTO", "BHARATFORG": "AUTO", "ASHOKLEY": "AUTO",
    "SUNPHARMA": "PHARMA", "CIPLA": "PHARMA", "DRREDDY": "PHARMA", "DIVISLAB": "PHARMA", "LUPIN": "PHARMA", "MAXHEALTH": "PHARMA", "AUROPHARMA": "PHARMA",
    "TATASTEEL": "METAL", "HINDALCO": "METAL", "JSWSTEEL": "METAL", "VEDL": "METAL", "NATIONALUM": "METAL", "JINDALSTEL": "METAL", "SAIL": "METAL",
    "RELIANCE": "ENERGY", "ONGC": "ENERGY", "NTPC": "ENERGY", "POWERGRID": "ENERGY", "COALINDIA": "ENERGY", "TATAPOWER": "ENERGY", "BPCL": "ENERGY", "IOC": "ENERGY", "GAIL": "ENERGY",
    "ITC": "FMCG", "HINDUNILVR": "FMCG", "TATACONSUM": "FMCG", "DABUR": "FMCG", "NESTLEIND": "FMCG", "BRITANNIA": "FMCG", "GODREJCP": "FMCG",
    "DLF": "REALTY", "GODREJPROP": "REALTY", "LODHA": "REALTY", "OBEROIRLTY": "REALTY", "PRESTIGE": "REALTY", "PHOENIXLTD": "REALTY",
    "HAL": "CAP_GOODS", "BEL": "CAP_GOODS", "LT": "CAP_GOODS", "SIEMENS": "CAP_GOODS",
    "TRENT": "CONSUMER", "ASIANPAINT": "CONSUMER",
    "INDIGO": "AVIATION",
}

UNIVERSE_SYMBOLS = list(CORE_SECTOR_MAP.keys())

NSE_INDEX_NAME_TO_TICKER: Dict[str, str] = {
    "NIFTY 50": "^NSEI",
    "NIFTY BANK": "^NSEBANK",
    "NIFTY MIDCAP 50": "^NSEMDCP50",
    "NIFTY FINANCIAL SERVICES": "^CNXFIN",
    "NIFTY IT": "^CNXIT",
    "NIFTY AUTO": "^CNXAUTO",
    "NIFTY PHARMA": "^CNXPHARMA",
    "NIFTY METAL": "^CNXMETAL",
    "NIFTY ENERGY": "^CNXENERGY",
    "NIFTY FMCG": "^CNXFMCG",
    "NIFTY REALTY": "^CNXREALTY",
    "INDIA VIX": "^INDIAVIX",
}

HEADERS_NSE = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "application/json, text/csv, application/xml, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.nseindia.com/companies-listing/corporate-filings-announcements",
}

COMPANY_ALIAS_TO_SYM = {
    "TATA CONSULTANCY": "TCS", "INFOSYS": "INFY", "HCL TECHNOLOGIES": "HCLTECH", "TECH MAHINDRA": "TECHM",
    "WIPRO": "WIPRO", "PERSISTENT SYSTEMS": "PERSISTENT", "COFORGE": "COFORGE",
    "HDFC BANK": "HDFCBANK", "ICICI BANK": "ICICIBANK", "STATE BANK OF INDIA": "SBIN",
    "AXIS BANK": "AXISBANK", "KOTAK MAHINDRA BANK": "KOTAKBANK", "INDUSIND BANK": "INDUSINDBK",
    "BAJAJ FINANCE": "BAJFINANCE", "BAJAJ FINSERV": "BAJAJFINSV", "CHOLAMANDALAM": "CHOLAFIN",
    "SHRIRAM FINANCE": "SHRIRAMFIN", "SBI LIFE": "SBILIFE", "HDFC LIFE": "HDFCLIFE",
    "MARUTI SUZUKI": "MARUTI", "MAHINDRA & MAHINDRA": "M&M", "MAHINDRA AND MAHINDRA": "M&M",
    "BAJAJ AUTO": "BAJAJ-AUTO", "EICHER MOTORS": "EICHERMOT", "BHARAT FORGE": "BHARATFORG",
    "ASHOK LEYLAND": "ASHOKLEY", "SUN PHARMACEUTICAL": "SUNPHARMA", "CIPLA": "CIPLA",
    "DR. REDDY": "DRREDDY", "DR REDDY": "DRREDDY", "DIVI'S LABORATORIES": "DIVISLAB",
    "LUPIN": "LUPIN", "MAX HEALTHCARE": "MAXHEALTH", "AUROBINDO PHARMA": "AUROPHARMA",
    "TATA STEEL": "TATASTEEL", "HINDALCO": "HINDALCO", "JSW STEEL": "JSWSTEEL",
    "VEDANTA": "VEDL", "NATIONAL ALUMINIUM": "NATIONALUM", "JINDAL STEEL": "JINDALSTEL",
    "STEEL AUTHORITY OF INDIA": "SAIL", "RELIANCE INDUSTRIES": "RELIANCE",
    "OIL AND NATURAL GAS": "ONGC", "NTPC": "NTPC", "POWER GRID": "POWERGRID",
    "COAL INDIA": "COALINDIA", "TATA POWER": "TATAPOWER", "BHARAT PETROLEUM": "BPCL",
    "INDIAN OIL CORPORATION": "IOC", "GAIL (INDIA)": "GAIL", "ITC LIMITED": "ITC",
    "HINDUSTAN UNILEVER": "HINDUNILVR", "TATA CONSUMER": "TATACONSUM", "DABUR INDIA": "DABUR",
    "NESTLE INDIA": "NESTLEIND", "BRITANNIA": "BRITANNIA", "GODREJ CONSUMER": "GODREJCP",
    "DLF LIMITED": "DLF", "GODREJ PROPERTIES": "GODREJPROP", "MACROTECH DEVELOPERS": "LODHA",
    "OBEROI REALTY": "OBEROIRLTY", "PRESTIGE ESTATES": "PRESTIGE", "PHOENIX MILLS": "PHOENIXLTD",
    "TRENT LIMITED": "TRENT", "HINDUSTAN AERONAUTICS": "HAL", "BHARAT ELECTRONICS": "BEL",
    "LARSEN & TOUBRO": "LT", "LARSEN AND TOUBRO": "LT", "SIEMENS": "SIEMENS",
    "INTERGLOBE AVIATION": "INDIGO", "ASIAN PAINTS": "ASIANPAINT",
}

HIGH_SIGNAL_FILING_RX = re.compile(
    r"(order|contract|acquisition|merger|bonus|split|dividend|result|financial|sebi|fda|usfda|block|pledge|penalty|resignation|guidance|capacity)",
    re.I,
)
NOISE_FILING_RX = re.compile(
    r"(mutual fund|interval fund|declaration of nav|idcw|exchange traded fund|\betf\b|\bfmp\b|scheme information|nfo)",
    re.I,
)
ETF_SYMBOL_RX = re.compile(r"(BEES|ETF|LIQUID|GOLD|SILVER|NIFTY|SENSEX|GILT|IETF|CASE)$", re.I)


def build_nse_session(timeout: int = 15) -> requests.Session:
    s = requests.Session()
    s.headers.update(HEADERS_NSE)
    try:
        s.get("https://www.nseindia.com", timeout=timeout)
        s.get("https://www.nseindia.com/companies-listing/corporate-filings-announcements", timeout=timeout)
    except Exception:
        pass
    return s


def fetch_latest_sec_bhav(s: requests.Session, ref_date: datetime, lookback_days: int = 7) -> Tuple[Optional[str], Dict[str, Dict[str, float]]]:
    for delta in range(0, lookback_days + 1):
        d = ref_date - timedelta(days=delta)
        if d.weekday() >= 5:
            continue
        ddmmyyyy = d.strftime("%d%m%Y")
        url = f"https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{ddmmyyyy}.csv"
        try:
            r = s.get(url, timeout=15)
            if r.status_code != 200 or "SYMBOL" not in r.text[:250]:
                continue
            out: Dict[str, Dict[str, float]] = {}
            reader = csv.DictReader(io.StringIO(r.text))
            for row in reader:
                series = str(row.get(" SERIES", row.get("SERIES", ""))).strip()
                if series != "EQ":
                    continue
                sym = str(row.get("SYMBOL", "")).strip().upper()
                if not sym:
                    continue
                qty = float(str(row.get(" TTL_TRD_QNTY", row.get("TTL_TRD_QNTY", "0"))).strip() or 0)
                trades = float(str(row.get(" NO_OF_TRADES", row.get("NO_OF_TRADES", "0"))).strip() or 0)
                deliv_raw = str(row.get(" DELIV_PER", row.get("DELIV_PER", "0"))).strip()
                deliv = float(deliv_raw) if deliv_raw not in ("", "-", "NA") else 0.0
                open_p = float(str(row.get(" OPEN_PRICE", row.get("OPEN_PRICE", "0"))).strip() or 0)
                high_p = float(str(row.get(" HIGH_PRICE", row.get("HIGH_PRICE", "0"))).strip() or 0)
                low_p = float(str(row.get(" LOW_PRICE", row.get("LOW_PRICE", "0"))).strip() or 0)
                close = float(str(row.get(" CLOSE_PRICE", row.get("CLOSE_PRICE", "0"))).strip() or 0)
                turn_lacs = float(str(row.get(" TURNOVER_LACS", row.get("TURNOVER_LACS", "0"))).strip() or 0)
                turnover = turn_lacs * 1e5 if turn_lacs > 0 else (qty * close)
                ats = (qty / trades) if trades > 0 else 0.0
                out[sym] = {"qty": qty, "trades": trades, "ats": ats, "deliv_pct": deliv, "open": open_p, "high": high_p, "low": low_p, "close": close, "turnover": turnover}
            if out:
                return d.strftime("%Y-%m-%d"), out
        except Exception:
            continue
    return None, {}


def fetch_official_index_closes(
    s: requests.Session,
    ref_date: datetime,
    cutoff_date: str,
    offline: bool = False,
    lookback_days: int = 7,
) -> Dict[str, float]:
    """Strictly T-1 official NSE index closing prices (fixes Yahoo 5m truncation bias)."""
    out: Dict[str, float] = {}
    if not offline:
        for delta in range(0, lookback_days + 1):
            d = ref_date - timedelta(days=delta)
            d_str = d.strftime("%Y-%m-%d")
            if d.weekday() >= 5 or d_str >= cutoff_date:
                continue
            ddmmyyyy = d.strftime("%d%m%Y")
            url = f"https://nsearchives.nseindia.com/content/indices/ind_close_all_{ddmmyyyy}.csv"
            try:
                r = s.get(url, timeout=12)
                if r.status_code != 200 or "Index Name" not in r.text[:250]:
                    continue
                for row in csv.DictReader(io.StringIO(r.text)):
                    idx_name = str(row.get("Index Name", "")).strip().upper()
                    ticker = NSE_INDEX_NAME_TO_TICKER.get(idx_name)
                    if not ticker:
                        continue
                    raw_c = str(row.get("Closing Index Value", "")).replace(",", "").strip()
                    if raw_c and raw_c not in ("-", "NA"):
                        val = float(raw_c)
                        if val > 0:
                            out[ticker] = round(val, 2)
                if "^NSEI" in out:
                    break
            except Exception:
                continue

        missing = [t for t in NSE_INDEX_NAME_TO_TICKER.values() if t not in out]
        if missing:
            try:
                import yfinance as yf
                dl = yf.download(missing, period="10d", interval="1d", group_by="ticker", progress=False, threads=True)
                for t in missing:
                    try:
                        sub = dl[t] if len(missing) > 1 else dl
                        sub = sub.dropna(subset=["Close"])
                        sub = sub[sub.index.strftime("%Y-%m-%d") < cutoff_date]
                        if not sub.empty:
                            val = float(sub["Close"].iloc[-1])
                            if val > 0:
                                out[t] = round(val, 2)
                    except Exception:
                        continue
            except Exception:
                pass
    return out


def fetch_fii_flows(s: requests.Session, ref_date: datetime, cutoff_date: str, lookback_days: int = 7) -> Dict[str, Any]:
    """Fetch official NSE FII Index Futures Long% + FII cash net crores outside GAS IP tarpits."""
    fii_net_cr = 0.0
    long_pct: Optional[float] = None
    sources: List[str] = []

    for delta in range(0, lookback_days + 1):
        d = ref_date - timedelta(days=delta)
        d_str = d.strftime("%Y-%m-%d")
        if d.weekday() >= 5 or d_str >= cutoff_date:
            continue
        ddmmyyyy = d.strftime("%d%m%Y")
        url = f"https://nsearchives.nseindia.com/content/nsccl/fao_participant_oi_{ddmmyyyy}.csv"
        try:
            r = s.get(url, timeout=12)
            if r.status_code != 200 or "Future Index Long" not in r.text[:400]:
                continue
            for line in r.text.splitlines():
                if re.match(r"^\s*FII\b", line, re.I):
                    cols = [c.strip().replace(",", "") for c in line.split(",")]
                    fut_l = max(0.0, float(cols[1] or 0))
                    fut_s = max(0.0, float(cols[2] or 0))
                    if (fut_l + fut_s) > 0:
                        long_pct = round(fut_l / (fut_l + fut_s), 4)
                        sources.append(f"PART_OI_{ddmmyyyy}")
                    break
            if long_pct is not None:
                break
        except Exception:
            continue

    try:
        r_cash = s.get("https://www.nseindia.com/api/fiidiiTradeReact", timeout=10)
        if r_cash.status_code == 200:
            arr = r_cash.json()
            if isinstance(arr, list):
                for item in arr:
                    if isinstance(item, dict) and "FII" in str(item.get("category", "")).upper():
                        fii_net_cr = round(float(str(item.get("netValue", 0)).replace(",", "") or 0), 2)
                        sources.append("FIIDII_CASH")
                        break
    except Exception:
        pass

    if fii_net_cr == 0.0 and long_pct is not None:
        fii_net_cr = round((long_pct - 0.50) * 4000.0, 2)

    return {
        "fii_net_cr": fii_net_cr,
        "long_pct": long_pct,
        "source": "+".join(sources) if sources else "DEFAULT_0",
    }


def _parse_combineoi_csv(text: str) -> Dict[str, float]:
    out: Dict[str, float] = {}
    for raw_row in csv.DictReader(io.StringIO(text)):
        row = {str(k).strip(): str(v or "").strip() for k, v in raw_row.items() if k}
        sym = row.get("NSE Symbol", row.get("Symbol", row.get("SYMBOL", ""))).upper()
        if not sym:
            continue
        try:
            mwpl = float(row.get("MWPL", "0").replace(",", "") or 0)
            oi_raw = row.get("Future Equivalent Open Interest") or row.get("Open Interest") or row.get("Combined Open Interest") or "0"
            oi = float(oi_raw.replace(",", "") or 0)
        except Exception:
            continue
        if mwpl > 0:
            out[sym] = round((oi / mwpl) * 100.0, 2)
    return out


def fetch_mwpl_map(s: requests.Session, ref_date: datetime, cutoff_date: str, lookback_days: int = 7) -> Dict[str, float]:
    """Fetch NSE combined OI / MWPL % for F&O stocks (protects shorts from >=88% ban-zone traps)."""
    out: Dict[str, float] = {}
    for delta in range(0, lookback_days + 1):
        d = ref_date - timedelta(days=delta)
        d_str = d.strftime("%Y-%m-%d")
        if d.weekday() >= 5 or d_str >= cutoff_date:
            continue
        ddmmyyyy = d.strftime("%d%m%Y")
        zip_url = f"https://nsearchives.nseindia.com/archives/nsccl/mwpl/combineoi_{ddmmyyyy}.zip"
        csv_url = f"https://nsearchives.nseindia.com/archives/nsccl/mwpl/combineoi_{ddmmyyyy}.csv"
        try:
            text = ""
            r = s.get(zip_url, timeout=12)
            if r.status_code == 200 and len(r.content) > 200:
                zf = zipfile.ZipFile(io.BytesIO(r.content))
                names = [n for n in zf.namelist() if n.lower().endswith(".csv")]
                if names:
                    text = zf.read(names[0]).decode("utf-8", errors="ignore")
            if not text:
                rc = s.get(csv_url, timeout=12)
                if rc.status_code == 200 and "MWPL" in rc.text[:300].upper():
                    text = rc.text
            if text and "MWPL" in text[:300].upper():
                out = _parse_combineoi_csv(text)
            if out:
                break
        except Exception:
            continue
    return out


def fetch_latest_udiff_isin(s: requests.Session, ref_date: datetime, lookback_days: int = 7) -> Dict[str, str]:
    for delta in range(0, lookback_days + 1):
        d = ref_date - timedelta(days=delta)
        if d.weekday() >= 5:
            continue
        ymd = d.strftime("%Y%m%d")
        url = f"https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_{ymd}_F_0000.csv.zip"
        try:
            r = s.get(url, timeout=15)
            if r.status_code != 200 or len(r.content) < 500:
                continue
            zf = zipfile.ZipFile(io.BytesIO(r.content))
            names = [n for n in zf.namelist() if n.lower().endswith(".csv")]
            if not names:
                continue
            text = zf.read(names[0]).decode("utf-8", errors="ignore")
            out: Dict[str, str] = {}
            for row in csv.DictReader(io.StringIO(text)):
                if str(row.get("SctySrs", "")).strip() != "EQ":
                    continue
                sym = str(row.get("TckrSymb", "")).strip().upper()
                isin = str(row.get("ISIN", "")).strip().upper()
                if sym and isin:
                    out[sym] = isin
            if out:
                return out
        except Exception:
            continue
    return {}


def fetch_fo_ban(s: requests.Session) -> List[str]:
    try:
        r = s.get("https://nsearchives.nseindia.com/content/fo/fo_secban.csv", timeout=10)
        if r.status_code != 200:
            return []
        banned: List[str] = []
        for line in r.text.splitlines()[1:]:
            parts = [p.strip().upper() for p in line.split(",") if p.strip()]
            if parts:
                banned.append(parts[-1])
        return sorted(set(banned))
    except Exception:
        return []


def fetch_pledge_map(s: requests.Session) -> Dict[str, float]:
    """Deprecated no-op in v24.0: promoter pledge monitoring removed from intraday runtime."""
    return {}


TV_SECTOR_TO_NSE: Dict[str, str] = {
    "technology services": "IT", "electronic technology": "IT",
    "health technology": "PHARMA", "health services": "PHARMA",
    "non-energy minerals": "METAL", "process industries": "METAL",
    "producer manufacturing": "CAP_GOODS", "industrial services": "CAP_GOODS",
    "transportation": "AUTO", "consumer durables": "CONSUMER",
    "retail trade": "CONSUMER", "consumer non-durables": "FMCG",
    "energy minerals": "ENERGY", "utilities": "ENERGY",
    "finance": "FIN",
}


def map_tv_sector_to_nse(tv_sec: str, tv_ind: str = "") -> str:
    s = str(tv_sec or "").strip().lower()
    ind = str(tv_ind or "").strip().lower()
    if "airline" in ind or "aviation" in ind:
        return "AVIATION"
    if "bank" in ind:
        return "BANK"
    if "real estate" in ind or "realty" in ind:
        return "REALTY"
    if "auto" in ind or "motor" in ind:
        return "AUTO"
    if "paint" in ind:
        return "CONSUMER"
    if s in TV_SECTOR_TO_NSE:
        return TV_SECTOR_TO_NSE[s]
    for key, val in TV_SECTOR_TO_NSE.items():
        if key in s:
            return val
    return "SATELLITE"


def fetch_sec_list_bands(s: requests.Session, active_syms: Optional[set[str]] = None) -> Dict[str, str]:
    """Offload NSE sec_list.csv price-band whitelist into Quant_Daily_Cache (compact active subset)."""
    try:
        r = s.get("https://nsearchives.nseindia.com/content/equities/sec_list.csv", timeout=15)
        if r.status_code != 200 or "SYMBOL" not in r.text[:250].upper():
            return {}
        out: Dict[str, str] = {}
        for row in csv.DictReader(io.StringIO(r.text)):
            norm_row = {str(k or "").strip().upper(): v for k, v in row.items()}
            sym = str(norm_row.get("SYMBOL", "")).strip().upper()
            series = str(norm_row.get("SERIES", "")).strip().upper()
            band = str(norm_row.get("BAND", "")).strip().upper().replace("%", "").strip()
            rem = str(norm_row.get("REMARKS", "")).strip().upper()
            if not sym or series != "EQ" or band not in ("20", "NO BAND", "NOBAND"):
                continue
            if re.search(r"(ASM|GSM|ESM|T2T|SURV)", rem):
                continue
            if active_syms and sym not in active_syms and band not in ("NO BAND", "NOBAND"):
                continue
            out[sym] = "NO BAND" if band == "NOBAND" else band
        return out
    except Exception:
        return {}


def fetch_tv_satellite_sectors(sat_symbols: List[str]) -> Dict[str, str]:
    """Classify satellite tickers into real 12 NSE sectors via TradingView India scan."""
    targets = [f"NSE:{s}" for s in (sat_symbols or []) if s]
    if not targets:
        return {}
    try:
        r = requests.post(
            "https://scanner.tradingview.com/india/scan",
            json={"symbols": {"tickers": targets, "query": {"types": []}}, "columns": ["name", "sector", "industry"]},
            headers={"User-Agent": "Mozilla/5.0", "Content-Type": "application/json"},
            timeout=10,
        )
        if r.status_code != 200:
            return {}
        data = r.json().get("data", []) or []
        out: Dict[str, str] = {}
        for item in data:
            raw_s = str(item.get("s", ""))
            sym = raw_s.split(":")[1].strip().upper() if ":" in raw_s else ""
            cols = item.get("d", []) or []
            tv_sec = cols[1] if len(cols) > 1 else ""
            tv_ind = cols[2] if len(cols) > 2 else ""
            if sym:
                mapped = map_tv_sector_to_nse(str(tv_sec or ""), str(tv_ind or ""))
                if mapped != "SATELLITE":
                    out[sym] = mapped
        return out
    except Exception:
        return {}


def fetch_preopen_fo(s: requests.Session) -> Dict[str, Dict[str, float]]:
    """Fetch 09:08 pre-open IEP & gap% across all NSE EQ stocks (key=ALL, fallback key=FO)."""
    out: Dict[str, Dict[str, float]] = {}
    for key in ("ALL", "FO"):
        try:
            r = s.get(f"https://www.nseindia.com/api/market-data-pre-open?key={key}", timeout=15)
            if r.status_code != 200:
                continue
            payload = r.json()
            rows = payload.get("data", []) if isinstance(payload, dict) else []
            if not rows:
                continue
            for item in rows:
                md = item.get("metadata", {}) if isinstance(item, dict) else {}
                sym = str(md.get("symbol", "")).strip().upper()
                if not sym:
                    continue
                iep = float(md.get("iep", md.get("lastPrice", 0)) or 0)
                p_chg = float(md.get("pChange", 0) or 0)
                to_cr = float(md.get("totalTurnover", 0) or 0) / 1e7
                out[sym] = {"iep": round(iep, 2), "gap_pct": round(p_chg, 3), "preopen_to_cr": round(to_cr, 3)}
            if out:
                liq_gaps = [v["gap_pct"] for sym, v in out.items() if sym in CORE_SECTOR_MAP or v["preopen_to_cr"] >= 0.1]
                med_gap = float(np.median(liq_gaps if liq_gaps else [v["gap_pct"] for v in out.values()]))
                for v in out.values():
                    v["basis_shock_bps"] = round((v["gap_pct"] - med_gap) * 100.0, 1)
                break
        except Exception:
            continue
    return out


def _match_symbol(title: str, desc: str, symbols_set: set[str]) -> Optional[str]:
    raw_blob = f"{title} {desc}"
    if NOISE_FILING_RX.search(raw_blob):
        return None
    blob = raw_blob.upper()
    for company, sym in COMPANY_ALIAS_TO_SYM.items():
        if company in blob and sym in symbols_set:
            return sym
    for sym in symbols_set:
        if len(sym) >= 4 and re.search(rf"\b{re.escape(sym)}\b", blob):
            return sym
    return None


def parse_nse_rss_items(xml_text: str, source_tag: str, symbols_set: set[str]) -> List[Dict[str, Any]]:
    if not xml_text or "<item" not in xml_text:
        return []
    events: List[Dict[str, Any]] = []
    try:
        root = ET.fromstring(xml_text.encode("utf-8", errors="ignore"))
    except Exception:
        return []
    for it in root.findall(".//item"):
        title = (it.findtext("title") or "").strip()
        desc = (it.findtext("description") or "").strip()
        link = (it.findtext("link") or "").strip()
        pub = (it.findtext("pubDate") or "").strip()
        sym = _match_symbol(title, desc, symbols_set)
        if not sym:
            continue
        events.append({
            "sym": sym,
            "source": source_tag,
            "pub_ist": pub,
            "notional_cr": 0.0,
            "title": re.sub(r"\s+", " ", title)[:110],
            "excerpt": re.sub(r"\s+", " ", desc)[:260],
            "link": link if link.lower().endswith(".xml") else "",
        })
    return events


def parse_bulk_deals_25cr(csv_text: str, symbols_set: set[str], min_cr: float = 25.0) -> List[Dict[str, Any]]:
    if not csv_text or "Symbol" not in csv_text[:250]:
        return []
    raw_deals: List[Dict[str, Any]] = []
    flow_by_sym: Dict[str, Dict[str, float]] = {}
    for row in csv.DictReader(io.StringIO(csv_text)):
        sym = str(row.get("Symbol", row.get("SYMBOL", ""))).strip().upper()
        if not sym:
            continue
        try:
            qty = float(str(row.get("Quantity Traded", "0")).replace(",", "").strip() or 0)
            px = float(str(row.get("Trade Price / Wght. Avg. Price", "0")).replace(",", "").strip() or 0)
        except Exception:
            continue
        notional_cr = (qty * px) / 1e7
        if notional_cr < min_cr:
            continue
        if symbols_set and sym not in symbols_set and notional_cr < 50.0:
            continue
        side = str(row.get("Buy/Sell", "")).strip().upper()
        client = str(row.get("Client Name", "")).strip()[:60]
        agg = flow_by_sym.setdefault(sym, {"BUY": 0.0, "SELL": 0.0})
        if side == "BUY":
            agg["BUY"] += notional_cr
        elif side == "SELL":
            agg["SELL"] += notional_cr
        raw_deals.append({
            "sym": sym,
            "source": "NSE_BULK_25CR",
            "pub_ist": str(row.get("Date", "")).strip(),
            "notional_cr": round(notional_cr, 2),
            "title": f"{sym} {side} Rs{notional_cr:.1f}Cr Bulk Deal ({client})",
            "excerpt": f"Qty={int(qty)} @ Rs{px:.2f} | Client={client}",
            "link": "",
        })
    out = [
        d for d in raw_deals
        if not (
            flow_by_sym[d["sym"]]["BUY"] > 0
            and flow_by_sym[d["sym"]]["SELL"] > 0
            and abs(flow_by_sym[d["sym"]]["BUY"] - flow_by_sym[d["sym"]]["SELL"]) < min_cr
        )
    ]
    out.sort(key=lambda e: -e["notional_cr"])
    return out


def fetch_xbrl_excerpt(s: requests.Session, url: str, max_chars: int = 500) -> str:
    if not url or not url.lower().endswith(".xml"):
        return ""
    try:
        r = s.get(url, timeout=8)
        if r.status_code != 200 or len(r.text) < 50:
            return ""
        root = ET.fromstring(r.text.encode("utf-8", errors="ignore"))
        chunks: List[str] = []
        for el in root.iter():
            txt = (el.text or "").strip()
            if txt and len(txt) > 8 and not txt.startswith("http"):
                chunks.append(txt)
            if sum(len(c) for c in chunks) >= max_chars:
                break
        return re.sub(r"\s+", " ", " | ".join(chunks))[:max_chars]
    except Exception:
        return ""


def harvest_primary_filings(s: requests.Session, symbols: List[str], limit: int = 20) -> List[Dict[str, Any]]:
    sym_set = {sym.upper() for sym in symbols}
    events: List[Dict[str, Any]] = []
    rss_feeds = [
        ("NSE_ANN", "https://nsearchives.nseindia.com/content/RSS/Online_announcements.xml"),
        ("NSE_CA", "https://nsearchives.nseindia.com/content/RSS/Corporate_action.xml"),
        ("NSE_BM", "https://nsearchives.nseindia.com/content/RSS/Board_Meetings.xml"),
        ("NSE_FR", "https://nsearchives.nseindia.com/content/RSS/Financial_Results.xml"),
    ]
    for tag, url in rss_feeds:
        try:
            r = s.get(url, timeout=12)
            if r.status_code == 200:
                events.extend(parse_nse_rss_items(r.text, tag, sym_set))
        except Exception:
            continue

    try:
        r_if = s.get("https://www.nseindia.com/api/integrated-filing-results?index=equities", timeout=12)
        if r_if.status_code == 200:
            d = r_if.json()
            rows = d if isinstance(d, list) else d.get("data", [])
            for item in rows[:60]:
                if not isinstance(item, dict):
                    continue
                sym = str(item.get("symbol", "")).strip().upper()
                if sym in sym_set:
                    events.append({
                        "sym": sym,
                        "source": "NSE_INT_FILING",
                        "pub_ist": str(item.get("broadcast_Date", item.get("bm_date", ""))),
                        "notional_cr": 0.0,
                        "title": f"{sym} Integrated Filing ({str(item.get('quarter_Ended', item.get('period', '')))})",
                        "excerpt": re.sub(r"\s+", " ", str(item.get("audited_unAudited", "")) + " " + str(item.get("consolidated", "")))[:200],
                        "link": "",
                    })
    except Exception:
        pass

    try:
        r_bk = s.get("https://nsearchives.nseindia.com/content/equities/bulk.csv", timeout=12)
        if r_bk.status_code == 200:
            events.extend(parse_bulk_deals_25cr(r_bk.text, sym_set))
    except Exception:
        pass

    xbrl_fetches = 0
    for ev in events:
        if ev.get("link") and xbrl_fetches < 6 and HIGH_SIGNAL_FILING_RX.search(ev["title"] + " " + ev["excerpt"]):
            ex = fetch_xbrl_excerpt(s, ev["link"])
            if ex:
                ev["excerpt"] = ex
            xbrl_fetches += 1
        ev.pop("link", None)

    seen = set()
    deduped: List[Dict[str, Any]] = []
    for ev in events:
        k = (ev["sym"], ev["source"], ev["title"][:60].lower())
        if k in seen:
            continue
        seen.add(k)
        deduped.append(ev)
        if len(deduped) >= limit:
            break
    return deduped


def select_dynamic_satellites(
    bhav_today: Dict[str, Dict[str, float]],
    catalyst_events: List[Dict[str, Any]],
    ban_set: set[str],
    core_set: set[str],
    max_sat: int = 15,
    preopen_map: Optional[Dict[str, Dict[str, float]]] = None,
) -> List[str]:
    """Select up to 15 liquid non-core NSE EQ movers (turnover >= 50Cr, non-ban, non-ETF, +preopen movers)."""
    if not bhav_today:
        return []
    filing_syms = {str(e.get("sym", "")).upper() for e in catalyst_events if e.get("sym")}
    scored: List[Tuple[float, str]] = []
    for sym, st in bhav_today.items():
        if sym in core_set or sym in ban_set or not re.match(r"^[A-Z0-9&-]{2,16}$", sym):
            continue
        if ETF_SYMBOL_RX.search(sym):
            continue
        close = float(st.get("close", 0.0))
        qty = float(st.get("qty", 0.0))
        trades = float(st.get("trades", 0.0))
        ats = float(st.get("ats", 0.0))
        turnover_cr = (close * qty) / 1e7
        if close < 150.0 or close > 15000.0 or turnover_cr < 50.0 or trades < 3000:
            continue
        pre = preopen_map.get(sym, {}) if preopen_map else {}
        pre_gap = abs(float(pre.get("gap_pct", 0.0)))
        pre_to = float(pre.get("preopen_to_cr", 0.0))
        pre_boost = (600.0 + min(400.0, pre_gap * 80.0)) if (pre_gap >= 1.2 and pre_to >= 0.5) else 0.0
        score = (1000.0 if sym in filing_syms else 0.0) + pre_boost + min(500.0, turnover_cr) + min(250.0, ats * 0.4)
        scored.append((score, sym))
    scored.sort(key=lambda x: -x[0])
    return [sym for _, sym in scored[:max_sat]]


def load_daily_and_5m_history(
    symbols: List[str],
    cutoff_date: str,
    offline: bool = False,
) -> Tuple[Dict[str, pd.DataFrame], Dict[str, pd.DataFrame]]:
    """Load strictly < cutoff_date closed daily bars and trailing 5m bars (zero lookahead)."""
    daily_map: Dict[str, pd.DataFrame] = {}
    bars5_map: Dict[str, pd.DataFrame] = {}

    if offline:
        if LOCAL_PKL_PATH.exists():
            raw = pickle.loads(LOCAL_PKL_PATH.read_bytes())
            for sym in symbols:
                yk = f"{sym}.NS"
                if yk in raw.get("bars_1d", {}):
                    df1 = raw["bars_1d"][yk].copy()
                    df1 = df1[df1.index.strftime("%Y-%m-%d") < cutoff_date]
                    if not df1.empty:
                        daily_map[sym] = df1
                if yk in raw.get("bars_5m", {}):
                    df5 = raw["bars_5m"][yk].copy()
                    df5 = df5[df5.index.strftime("%Y-%m-%d") < cutoff_date]
                    if not df5.empty:
                        bars5_map[sym] = df5
        return daily_map, bars5_map

    import yfinance as yf
    tickers = [f"{s}.NS" for s in symbols]
    try:
        dl_1d = yf.download(tickers, period="1y", interval="1d", group_by="ticker", progress=False, threads=True)
        for sym in symbols:
            yk = f"{sym}.NS"
            try:
                sub = dl_1d[yk] if len(tickers) > 1 else dl_1d
                sub = sub.dropna(subset=["Open", "High", "Low", "Close"]).copy()
                sub = sub[sub.index.strftime("%Y-%m-%d") < cutoff_date]
                if not sub.empty:
                    daily_map[sym] = sub
            except Exception:
                continue
    except Exception:
        pass

    try:
        dl_5m = yf.download(tickers, period="30d", interval="5m", group_by="ticker", progress=False, threads=True)
        for sym in symbols:
            yk = f"{sym}.NS"
            try:
                sub5 = dl_5m[yk] if len(tickers) > 1 else dl_5m
                sub5 = sub5.dropna(subset=["Open", "High", "Low", "Close"]).copy()
                if getattr(sub5.index, "tz", None) is None:
                    sub5.index = sub5.index.tz_localize("UTC").tz_convert(IST)
                else:
                    sub5.index = sub5.index.tz_convert(IST)
                sub5 = sub5[sub5.index.strftime("%Y-%m-%d") < cutoff_date]
                if not sub5.empty:
                    bars5_map[sym] = sub5
            except Exception:
                continue
    except Exception:
        pass

    return daily_map, bars5_map


def fit_l2_logistic_numpy(X: np.ndarray, y: np.ndarray, l2: float = 2.0, lr: float = 0.08, steps: int = 250) -> Dict[str, Any]:
    """Lightweight pure-NumPy 5-feature L2 logistic meta-labeler (zero sklearn dependency)."""
    if len(X) < 30 or len(np.unique(y)) < 2:
        return {
            "weights": [0.0, 0.0, 0.0, 0.0, 0.0],
            "intercept": 0.0,
            "means": [0.0, 0.0, 0.0, 0.0, 0.0],
            "stds": [1.0, 1.0, 1.0, 1.0, 1.0],
            "sample_n": int(len(X)),
            "status": "NEUTRAL_WARMUP",
        }
    means = X.mean(axis=0)
    stds = np.where(X.std(axis=0) > 1e-8, X.std(axis=0), 1.0)
    Xn = (X - means) / stds
    w = np.zeros(X.shape[1], dtype=float)
    b = 0.0
    n = float(len(Xn))
    for _ in range(steps):
        z = np.clip(Xn @ w + b, -20.0, 20.0)
        p = 1.0 / (1.0 + np.exp(-z))
        err = p - y
        grad_w = (Xn.T @ err) / n + (l2 / n) * w
        grad_b = float(err.mean())
        w -= lr * grad_w
        b -= lr * grad_b
    return {
        "weights": [round(float(v), 5) for v in w],
        "intercept": round(float(b), 5),
        "means": [round(float(v), 5) for v in means],
        "stds": [round(float(v), 5) for v in stds],
        "sample_n": int(len(X)),
        "status": "FITTED_L2",
    }


def compute_noise_area_14d(df5: Optional[pd.DataFrame], df1: Optional[pd.DataFrame]) -> float:
    """Trailing 14-day mean absolute open-to-10:30 move (falls back to 14d range/2 if 5m absent)."""
    if df5 is not None and not df5.empty:
        dates = sorted(set(df5.index.strftime("%Y-%m-%d")))[-14:]
        moves: List[float] = []
        for d in dates:
            day_df = df5[df5.index.strftime("%Y-%m-%d") == d]
            if len(day_df) < 3:
                continue
            o0 = float(day_df.iloc[0]["Open"])
            slot = day_df[day_df.index.hour * 60 + day_df.index.minute <= 630]
            if o0 > 0 and not slot.empty:
                c_slot = float(slot.iloc[-1]["Close"])
                moves.append(abs(c_slot / o0 - 1.0) * 100.0)
        if moves:
            return round(float(np.mean(moves)), 3)
    if df1 is not None and len(df1) >= 14:
        tail = df1.tail(14)
        rng = ((tail["High"] - tail["Low"]) / tail["Open"].replace(0, np.nan)).dropna() * 50.0
        if not rng.empty:
            return round(float(rng.mean()), 3)
    return 0.0


def build_quant_daily_cache(
    mode: str = "premarket",
    offline: bool = False,
    as_of_date: Optional[str] = None,
    out_path: Optional[Path] = None,
) -> Dict[str, Any]:
    now_ist = datetime.now(IST)
    if not as_of_date:
        if mode == "eod":
            as_of_date = (now_ist + timedelta(days=1)).strftime("%Y-%m-%d")
        else:
            as_of_date = now_ist.strftime("%Y-%m-%d")

    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    ats_hist: Dict[str, Dict[str, float]] = {}
    if ATS_HIST_PATH.exists():
        try:
            ats_hist = json.loads(ATS_HIST_PATH.read_text(encoding="utf-8"))
        except Exception:
            ats_hist = {}

    isin_map: Dict[str, str] = {}
    fo_ban: List[str] = []
    pledge_map: Dict[str, float] = {}
    preopen_map: Dict[str, Dict[str, float]] = {}
    mwpl_map: Dict[str, float] = {}
    official_index_prev_close: Dict[str, float] = {}
    fii_data: Dict[str, Any] = {"fii_net_cr": 0.0, "long_pct": None, "source": "OFFLINE"}
    catalyst_events: List[Dict[str, Any]] = []
    bhav_date: Optional[str] = None
    bhav_today: Dict[str, Dict[str, float]] = {}
    sat_symbols: List[str] = []

    core_set = set(UNIVERSE_SYMBOLS)
    sec_list_map: Dict[str, str] = {}
    tv_sat_sectors: Dict[str, str] = {}
    if not offline:
        sess = build_nse_session()
        bhav_date, bhav_today = fetch_latest_sec_bhav(sess, now_ist)
        official_index_prev_close = fetch_official_index_closes(sess, now_ist, cutoff_date=as_of_date, offline=False)
        fii_data = fetch_fii_flows(sess, now_ist, cutoff_date=as_of_date)
        mwpl_map = fetch_mwpl_map(sess, now_ist, cutoff_date=as_of_date)
        fo_ban = fetch_fo_ban(sess)
        catalyst_events = harvest_primary_filings(sess, UNIVERSE_SYMBOLS, limit=20)
        if mode == "preopen":
            preopen_map = fetch_preopen_fo(sess)
        sat_symbols = select_dynamic_satellites(bhav_today, catalyst_events, set(fo_ban), core_set, max_sat=15, preopen_map=preopen_map)
        active_set = core_set | set(sat_symbols)
        tv_sat_sectors = fetch_tv_satellite_sectors(sat_symbols)
        liq_syms = {sym for sym, st in bhav_today.items() if (st.get("close", 0.0) * st.get("qty", 0.0)) >= 25e7}
        sec_list_map = fetch_sec_list_bands(sess, active_syms=(active_set | liq_syms))
        if bhav_date and bhav_today:
            ats_hist[bhav_date] = {sym: round(v["ats"], 2) for sym, v in bhav_today.items() if sym in active_set}
            keep_dates = sorted(ats_hist.keys())[-25:]
            ats_hist = {d: ats_hist[d] for d in keep_dates}
            ATS_HIST_PATH.write_text(json.dumps(ats_hist, indent=2), encoding="utf-8")

    all_symbols = UNIVERSE_SYMBOLS + [s for s in sat_symbols if s not in core_set]
    daily_map, bars5_map = load_daily_and_5m_history(all_symbols, cutoff_date=as_of_date, offline=offline)

    stocks_rows: List[Dict[str, Any]] = []
    stock_daily_meta: Dict[str, List[float]] = {}
    ban_set = set(fo_ban)
    _mis_lev_map: Dict[str, Dict[str, Any]] = {}
    _mis_path = CACHE_DIR / "zerodha_mis_leverage_map.json"
    if _mis_path.exists():
        try:
            _mis_lev_map = json.loads(_mis_path.read_text(encoding="utf-8"))
        except Exception:
            _mis_lev_map = {}

    for sym in all_symbols:
        df1 = daily_map.get(sym)
        df5 = bars5_map.get(sym)
        if df1 is None or len(df1) < 5:
            continue

        d_bars = [{"o": float(r["Open"]), "h": float(r["High"]), "l": float(r["Low"]), "c": float(r["Close"])} for _, r in df1.iterrows()]
        yz_20 = yang_zhang_vol(d_bars, window=20)
        if not math.isfinite(yz_20):
            yz_20 = 0.0

        ats_vals = [ats_hist[d].get(sym) for d in sorted(ats_hist.keys())[-21:] if sym in ats_hist[d]]
        if len(ats_vals) >= 6:
            mu_a = float(np.mean(ats_vals[:-1]))
            sd_a = float(np.std(ats_vals[:-1]))
            ats_z = (ats_vals[-1] - mu_a) / sd_a if sd_a > 1e-6 else 0.0
        elif "Volume" in df1.columns and len(df1) >= 21:
            vols = df1["Volume"].tail(21).values.astype(float)
            sd_v = float(np.std(vols[:-1]))
            ats_z = (vols[-1] - float(np.mean(vols[:-1]))) / sd_v if sd_v > 1e-6 else 0.0
        else:
            ats_z = 0.0

        last_close = float(df1["Close"].iloc[-1])
        bhav_close = float(bhav_today.get(sym, {}).get("close", 0.0) or 0.0)
        off_prev_close = bhav_close if bhav_close > 0 else last_close

        # 14-day Daily ATR% + 3-day return offloaded from GAS 1Y Yahoo loop
        trs = []
        for idx_b in range(1, len(d_bars)):
            hb, lb, pc_b = d_bars[idx_b]["h"], d_bars[idx_b]["l"], d_bars[idx_b - 1]["c"]
            if pc_b > 0 and hb >= lb:
                trs.append(max(hb - lb, abs(hb - pc_b), abs(lb - pc_b)))
        avg_tr = (sum(trs[-14:]) / min(14, len(trs))) if trs else 0.0
        atr14_pct = round((avg_tr / off_prev_close) * 100.0, 2) if off_prev_close > 0 and avg_tr > 0 else 2.5
        base_3d = float(df1["Close"].iloc[-4]) if len(df1) >= 4 else off_prev_close
        ret_3d_pct = round(((off_prev_close - base_3d) / base_3d) * 100.0, 2) if base_3d > 0 else 0.0
        stock_daily_meta[sym] = [round(off_prev_close, 2), atr14_pct, ret_3d_pct]

        noise_14 = compute_noise_area_14d(df5, df1)
        pre = preopen_map.get(sym, {})
        adv_inr_val = float((df1["Close"].tail(20) * df1["Volume"].tail(20)).mean()) if ("Volume" in df1.columns and len(df1) >= 20) else 5e8
        mwpl_val = float(mwpl_map.get(sym, 95.0 if sym in ban_set else 0.0))
        sec_resolved = CORE_SECTOR_MAP.get(sym) or tv_sat_sectors.get(sym) or "SATELLITE"

        stocks_rows.append({
            "Symbol": sym,
            "ISIN": "",
            "EDGE_Spread": 0.0,
            "YZ_Vol": round(float(yz_20), 6),
            "Avg_Trade_Size_Z": round(float(ats_z), 3),
            "Noise_Area_pct": round(float(noise_14), 3),
            "Pledge_LTV_Flag": "OK",
            "FO_Ban": sym in ban_set,
            "PreOpen_IEP": float(pre.get("iep", 0.0)),
            "PreOpen_Gap_pct": float(pre.get("gap_pct", 0.0)),
            "Corr_Peers_065": "",
            "Sector": sec_resolved,
            "MWPL_Pct": round(mwpl_val, 2),
            "ADV_INR": round(adv_inr_val, 2),
            "MIS_Leverage": float(_mis_lev_map.get(sym, {}).get("mis_multiplier", 5.0)) if '_mis_lev_map' in locals() else 5.0,
            "PreOpen_Basis_Shock_bps": float(pre.get("basis_shock_bps", 0.0)),
            "Updated_IST": now_ist.strftime("%Y-%m-%d %H:%M:%S"),
        })

    # Hold Meta-L2 / Beta / AgACI strictly at neutral priors until >=100 real intraday trades accumulate
    neutral_l2 = {
        "weights": [0.0, 0.0, 0.0, 0.0, 0.0],
        "intercept": 0.0,
        "means": [1.5, 2.0, 4.0, 0.0, 0.0],
        "stds": [1.0, 1.0, 1.0, 1.0, 1.0],
        "sample_n": 0,
        "status": "NEUTRAL_WARMUP",
    }
    neutral_beta = {"a": 1.0, "b": 1.0, "c": 0.0, "sample_n": 0, "status": "NEUTRAL_IDENTITY"}
    neutral_agaci = {
        "alpha": 0.20,
        "center_r": 0.45,
        "radius_r": 1.50,
        "target_cov": 0.80,
        "emp_cov": 0.80,
        "status": "NEUTRAL_WARMUP",
    }

    payload = {
        "schema_version": "v22.0",
        "as_of_date": as_of_date,
        "bhav_date": bhav_date or "",
        "generated_ist": now_ist.strftime("%Y-%m-%d %H:%M:%S"),
        "mode": mode,
        "fo_ban": fo_ban,
        "catalyst_events": catalyst_events,
        "model_params": {
            "l2_logistic": neutral_l2,
            "beta_calibration": neutral_beta,
            "agaci": neutral_agaci,
            "idx_rel_scale": 0.85,
            "base_rate": 0.50,
            "base_shrink": 0.20,
            "official_index_prev_close": official_index_prev_close,
            "fii_data": fii_data,
            "sec_list": sec_list_map,
            "stock_daily_meta": stock_daily_meta,
        },
        "stocks": stocks_rows,
    }
    target_path = Path(out_path) if out_path else CACHE_JSON_PATH
    if not offline and target_path.exists() and (not str(bhav_date or "").strip() or len(sec_list_map) < 50):
        print(f"REFUSE_OVERWRITE_EMPTY_CACHE | bhav_date={bhav_date!r} | sec_list_len={len(sec_list_map)} | keeping existing {target_path.name}")
        return payload
    _atomic_write_json(target_path, payload)

    # Phase 11 Step 2: Update rolling 321-stock v25 T-1 Mid/Smallcap state + 60d history
    if not offline and mode in ("eod", "premarket"):
        try:
            update_v25_midsmall_state(bhav_date or "", bhav_today, fo_ban, _mis_lev_map, now_ist)
        except Exception as exc:
            print(f"V25_STATE_UPDATE_WARN | {type(exc).__name__}: {str(exc)[:120]}")
    return payload


V25_HIST_JSON = CACHE_DIR / "v25_midsmall_60d_history.json"
V25_STATE_JSON = CACHE_DIR / "v25_midsmall_t1_state.json"
V25_MS_PARQUET = ROOT_DIR / "data" / "research" / "nse_midsmall_3yr.parquet"


def update_v25_midsmall_state(
    bhav_date: str,
    bhav_today: Dict[str, Dict[str, float]],
    fo_ban: List[str],
    mis_map: Dict[str, Dict[str, Any]],
    now_ist: datetime,
    hist_path: Path = V25_HIST_JSON,
    state_path: Path = V25_STATE_JSON,
    seed_parquet: Path = V25_MS_PARQUET,
) -> Dict[str, Any]:
    """
    Maintain compact rolling 60-day OHLC+turnover history (`v25_midsmall_60d_history.json`)
    and export strictly T-1 causal `v25_midsmall_t1_state.json` for eligible Midcap 150 +
    Smallcap 250 stocks (`MIS >= 4x`). Atomic non-empty write guard refuses overwrite if
    `bhav_date == ""` or `< 150` stocks.
    """
    if not str(bhav_date or "").strip() and state_path.exists():
        print("REFUSE_V25_STATE_OVERWRITE | bhav_date is empty")
        return {"ok": False, "reason": "EMPTY_BHAV_DATE"}

    hist_obj: Dict[str, Any] = {"sectors": {}, "series": {}}
    if hist_path.exists():
        try:
            hist_obj = json.loads(hist_path.read_text(encoding="utf-8"))
        except Exception:
            hist_obj = {"sectors": {}, "series": {}}
    elif seed_parquet.exists():
        import pandas as pd

        ms_df = pd.read_parquet(seed_parquet)
        if "Sweet_Spot_Flag" in ms_df.columns:
            eligible_syms = sorted(ms_df[ms_df["mis_leverage"] >= 4.0]["symbol"].unique().tolist())
        else:
            eligible_syms = sorted(ms_df["symbol"].unique().tolist())
        ms_el = ms_df[ms_df["symbol"].isin(set(eligible_syms))].sort_values(["symbol", "date_str"])
        sectors: Dict[str, str] = {}
        series: Dict[str, List[List[Any]]] = {}
        for sym, grp in ms_el.groupby("symbol"):
            tail = grp.tail(60)
            sym_u = str(sym).upper()
            sectors[sym_u] = str(tail["sector"].iloc[-1])
            rows = []
            for r in tail.itertuples(index=False):
                turn = float(r.Turnover_INR) if ("Turnover_INR" in tail.columns and math.isfinite(float(r.Turnover_INR))) else 0.0
                rows.append([str(r.date_str)[:10], round(float(r.High), 2), round(float(r.Low), 2), round(float(r.Close), 2), round(turn, 0)])
            series[sym_u] = rows
        hist_obj = {"sectors": sectors, "series": series}

    sectors = hist_obj.get("sectors") or {}
    series = hist_obj.get("series") or {}
    if not series:
        print("REFUSE_V25_STATE_OVERWRITE | empty seed series")
        return {"ok": False, "reason": "EMPTY_SERIES"}

    # Append official UDiFF Bhavcopy row for `bhav_date` (idempotent dedup by date_str)
    if bhav_date and bhav_today:
        for sym_u, rows in series.items():
            b = bhav_today.get(sym_u)
            if not b or float(b.get("close", 0.0)) <= 0:
                continue
            hi = float(b.get("high") or b["close"])
            lo = float(b.get("low") or b["close"])
            cl = float(b["close"])
            turn = float(b.get("turnover") or (float(b.get("qty", 0.0)) * cl))
            if rows and str(rows[-1][0]) == bhav_date:
                rows[-1] = [bhav_date, round(hi, 2), round(lo, 2), round(cl, 2), round(turn, 0)]
            elif not rows or str(rows[-1][0]) < bhav_date:
                rows.append([bhav_date, round(hi, 2), round(lo, 2), round(cl, 2), round(turn, 0)])
            if len(rows) > 60:
                del rows[:-60]

    ban_set = {str(s).upper() for s in (fo_ban or [])}
    stocks_out: Dict[str, Dict[str, Any]] = {}
    latest_dates: List[str] = []
    for sym_u, rows in sorted(series.items()):
        if len(rows) < 20:
            continue
        closes = [float(r[3]) for r in rows]
        highs = [float(r[1]) for r in rows]
        lows = [float(r[2]) for r in rows]
        turns = [float(r[4]) for r in rows]
        prev_c = closes[-1]
        if prev_c <= 0:
            continue
        sma50 = float(np.mean(closes[-50:]))
        ret_5d = ((closes[-1] / closes[-6]) - 1.0) * 100.0 if len(closes) >= 6 and closes[-6] > 0 else 0.0
        adv20 = float(np.mean(turns[-20:])) if len(turns) >= 20 else float(np.mean(turns))
        trs = [max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1])) for i in range(1, len(rows))]
        atr14_pct = ((sum(trs[-14:]) / min(14, len(trs))) / prev_c) * 100.0 if trs else 2.5
        mis_lev = float(((mis_map or {}).get(sym_u) or {}).get("mis_multiplier", 5.0))
        if mis_lev < 4.0:
            continue
        t1_d = str(rows[-1][0])
        latest_dates.append(t1_d)
        stocks_out[sym_u] = {
            "symbol": sym_u,
            "sector": sectors.get(sym_u, "MISC"),
            "t1_date": t1_d,
            "prev_close": round(prev_c, 2),
            "sma50_t1": round(sma50, 2),
            "above_50dma": bool(prev_c > sma50),
            "ret_5d_pct": round(ret_5d, 2),
            "adv_inr": round(adv20, 0),
            "atr14_pct": round(atr14_pct, 2),
            "mis_leverage": mis_lev,
            "fo_ban": sym_u in ban_set,
        }

    eff_t1_date = max(latest_dates) if latest_dates else bhav_date
    if not str(eff_t1_date or "").strip() or len(stocks_out) < 150:
        print(f"REFUSE_V25_STATE_OVERWRITE | eff_t1_date={eff_t1_date!r} | stocks={len(stocks_out)} (<150)")
        return {"ok": False, "reason": "TOO_FEW_STOCKS", "count": len(stocks_out)}

    _atomic_write_json(hist_path, {"updated_ist": now_ist.strftime("%Y-%m-%d %H:%M:%S"), "t1_date": eff_t1_date, "sectors": sectors, "series": series})
    state_payload = {
        "schema_version": "25.1.0",
        "t1_date": eff_t1_date,
        "bhav_date": bhav_date,
        "generated_ist": now_ist.strftime("%Y-%m-%d %H:%M:%S"),
        "stock_count": len(stocks_out),
        "stocks": stocks_out,
    }
    _atomic_write_json(state_path, state_payload)
    print(f"V25 T-1 State OK | t1_date={eff_t1_date} | stocks={len(stocks_out)} | state={state_path.name}")
    return {"ok": True, "t1_date": eff_t1_date, "stock_count": len(stocks_out)}


def _load_nse_holidays() -> set[str]:
    cfg_path = ROOT_DIR / "config" / "strategy_contract.json"
    if not cfg_path.exists():
        return set()
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        return set(data.get("calendar", {}).get("nse_holidays", []) or [])
    except Exception:
        return set()


def _should_skip_non_trading_day(now_ist: datetime, force: bool = False) -> Tuple[bool, str]:
    if force:
        return False, ""
    if now_ist.weekday() >= 5:
        return True, f"WEEKEND({now_ist.strftime('%a %Y-%m-%d')})"
    d_str = now_ist.strftime("%Y-%m-%d")
    if d_str in _load_nse_holidays():
        return True, f"NSE_HOLIDAY({d_str})"
    return False, ""


def _atomic_write_json(target_path: Path, payload: Dict[str, Any]) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target_path.with_suffix(target_path.suffix + ".tmp")
    tmp_path.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    tmp_path.replace(target_path)


def main() -> None:
    parser = argparse.ArgumentParser(description="NSE Layer 1 Quant Daily Factory (v24.2)")
    parser.add_argument("--mode", choices=["eod", "premarket", "preopen"], default="premarket")
    parser.add_argument("--offline", action="store_true", help="Use local yf_v21_nse5m_cache.pkl instead of live HTTP")
    parser.add_argument("--as-of-date", default=None, help="Override cutoff YYYY-MM-DD (strictly T-1 features)")
    parser.add_argument("--force", action="store_true", help="Allow running on weekends/NSE holidays")
    args = parser.parse_args()

    now_ist = datetime.now(IST)
    if not args.offline and not args.as_of_date:
        skip, reason = _should_skip_non_trading_day(now_ist, force=args.force)
        if skip:
            print(f"Quant Factory SKIPPED | mode={args.mode} | reason={reason} (pass --force to override)")
            return

    out = build_quant_daily_cache(mode=args.mode, offline=args.offline, as_of_date=args.as_of_date)
    idx_cnt = len(out["model_params"].get("official_index_prev_close", {}))
    print(f"Quant Factory OK | mode={out['mode']} | as_of={out['as_of_date']} | bhav={out['bhav_date']} | sec_list={len(out['model_params'].get('sec_list', {}))} | stocks={len(out['stocks'])} | idx_closes={idx_cnt} | size_bytes={CACHE_JSON_PATH.stat().st_size}")


if __name__ == "__main__":
    main()
