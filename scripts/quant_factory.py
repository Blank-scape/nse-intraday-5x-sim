"""
Layer 1 Overnight / Pre-Market / Pre-Open Quant Factory (v22.0).

Runs inside GitHub Actions (workflow_dispatch: eod | premarket | preopen) or locally:
- Warm NSE session cookies against filings page (no hardcoded GCP tarpit exposure in GAS).
- Downloads UDiFF CM Bhavcopy (ISIN), sec_bhavdata_full (20d Avg_Trade_Size z-score),
  fo_secban.csv (F&O ban list), corporates-pit-gg (Pledge LTV stress vs 52w drawdown),
  and market-data-pre-open?key=FO (for preopen mode).
- Computes strictly T-1 causal Ardia-Guidotti-Kroencke (2024) EDGE spread,
  20d Yang-Zhang volatility, 14d opening Noise Area, 20d >=0.65 correlation peers,
  and lightweight pure-NumPy 5-feature L2 Logistic Regression meta-weights.
- Writes compact `cache/quant_daily_cache.json` + rolling `cache/bhav_ats_history.json`
  for Google Apps Script Option 1 raw pull into the hidden `Quant_Daily_Cache` sheet.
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

from intraday_core.calibration import (
    AgaciConformalTracker,
    extract_5_meta_features,
    fit_beta_calibration,
    fit_meta_logistic,
    predict_meta_proba,
)
from intraday_core.execution_model import edge_spread, yang_zhang_vol

IST = ZoneInfo("Asia/Kolkata")
CACHE_DIR = ROOT_DIR / "cache"
CACHE_JSON_PATH = CACHE_DIR / "quant_daily_cache.json"
ATS_HIST_PATH = CACHE_DIR / "bhav_ats_history.json"
LOCAL_PKL_PATH = ROOT_DIR / "scripts" / "yf_v21_nse5m_cache.pkl"

UNIVERSE_SYMBOLS = [
    "TCS", "INFY", "HCLTECH", "TECHM", "WIPRO", "PERSISTENT", "COFORGE",
    "HDFCBANK", "ICICIBANK", "SBIN", "AXISBANK", "KOTAKBANK", "INDUSINDBK",
    "BAJFINANCE", "BAJAJFINSV", "CHOLAFIN", "SHRIRAMFIN",
    "MARUTI", "M&M", "BAJAJ-AUTO", "EICHERMOT", "BHARATFORG", "ASHOKLEY",
    "SUNPHARMA", "CIPLA", "DRREDDY", "DIVISLAB", "LUPIN", "MAXHEALTH", "AUROPHARMA",
    "TATASTEEL", "HINDALCO", "JSWSTEEL", "VEDL", "NATIONALUM", "JINDALSTEL",
    "RELIANCE", "ONGC", "NTPC", "POWERGRID", "COALINDIA", "TATAPOWER", "BPCL", "IOC", "GAIL",
    "ITC", "HINDUNILVR", "TATACONSUM", "DABUR",
    "DLF", "GODREJPROP", "LODHA",
    "TRENT", "HAL", "BEL", "LT", "SIEMENS", "INDIGO", "ASIANPAINT",
]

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
    "SHRIRAM FINANCE": "SHRIRAMFIN", "MARUTI SUZUKI": "MARUTI", "MAHINDRA & MAHINDRA": "M&M",
    "MAHINDRA AND MAHINDRA": "M&M", "BAJAJ AUTO": "BAJAJ-AUTO", "EICHER MOTORS": "EICHERMOT",
    "BHARAT FORGE": "BHARATFORG", "ASHOK LEYLAND": "ASHOKLEY", "SUN PHARMACEUTICAL": "SUNPHARMA",
    "CIPLA": "CIPLA", "DR. REDDY": "DRREDDY", "DR REDDY": "DRREDDY", "DIVI'S LABORATORIES": "DIVISLAB",
    "LUPIN": "LUPIN", "MAX HEALTHCARE": "MAXHEALTH", "AUROBINDO PHARMA": "AUROPHARMA",
    "TATA STEEL": "TATASTEEL", "HINDALCO": "HINDALCO", "JSW STEEL": "JSWSTEEL",
    "VEDANTA": "VEDL", "NATIONAL ALUMINIUM": "NATIONALUM", "JINDAL STEEL": "JINDALSTEL",
    "RELIANCE INDUSTRIES": "RELIANCE", "OIL AND NATURAL GAS": "ONGC", "NTPC": "NTPC",
    "POWER GRID": "POWERGRID", "COAL INDIA": "COALINDIA", "TATA POWER": "TATAPOWER",
    "BHARAT PETROLEUM": "BPCL", "INDIAN OIL CORPORATION": "IOC", "GAIL (INDIA)": "GAIL",
    "ITC LIMITED": "ITC", "HINDUSTAN UNILEVER": "HINDUNILVR", "TATA CONSUMER": "TATACONSUM",
    "DABUR INDIA": "DABUR", "DLF LIMITED": "DLF", "GODREJ PROPERTIES": "GODREJPROP",
    "MACROTECH DEVELOPERS": "LODHA", "TRENT LIMITED": "TRENT", "HINDUSTAN AERONAUTICS": "HAL",
    "BHARAT ELECTRONICS": "BEL", "LARSEN & TOUBRO": "LT", "LARSEN AND TOUBRO": "LT",
    "SIEMENS": "SIEMENS", "INTERGLOBE AVIATION": "INDIGO", "ASIAN PAINTS": "ASIANPAINT",
}

HIGH_SIGNAL_FILING_RX = re.compile(
    r"(order|contract|acquisition|merger|bonus|split|dividend|result|financial|sebi|fda|usfda|block|pledge|penalty|resignation|guidance|capacity)",
    re.I,
)
NOISE_FILING_RX = re.compile(
    r"(mutual fund|interval fund|declaration of nav|idcw|exchange traded fund|\betf\b|\bfmp\b|scheme information|nfo)",
    re.I,
)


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
                close = float(str(row.get(" CLOSE_PRICE", row.get("CLOSE_PRICE", "0"))).strip() or 0)
                ats = (qty / trades) if trades > 0 else 0.0
                out[sym] = {"qty": qty, "trades": trades, "ats": ats, "deliv_pct": deliv, "close": close}
            if out:
                return d.strftime("%Y-%m-%d"), out
        except Exception:
            continue
    return None, {}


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
    out: Dict[str, float] = {}
    try:
        r = s.get("https://www.nseindia.com/api/corporates-pit-gg", timeout=15)
        if r.status_code != 200:
            return out
        data = r.json()
        rows = data if isinstance(data, list) else data.get("data", [])
        for item in rows:
            if not isinstance(item, dict):
                continue
            sym = str(item.get("symbol", "")).strip().upper()
            if not sym:
                continue
            raw_pct = item.get("promoterPledge", item.get("percPromoterShares", item.get("pledgePct", 0)))
            try:
                pct = float(str(raw_pct or 0).replace("%", "").strip())
            except Exception:
                pct = 0.0
            if pct > out.get(sym, 0.0):
                out[sym] = pct
    except Exception:
        pass
    return out


def fetch_preopen_fo(s: requests.Session) -> Dict[str, Dict[str, float]]:
    out: Dict[str, Dict[str, float]] = {}
    try:
        r = s.get("https://www.nseindia.com/api/market-data-pre-open?key=FO", timeout=15)
        if r.status_code != 200:
            return out
        payload = r.json()
        for item in payload.get("data", []):
            md = item.get("metadata", {}) if isinstance(item, dict) else {}
            sym = str(md.get("symbol", "")).strip().upper()
            if not sym:
                continue
            iep = float(md.get("iep", md.get("lastPrice", 0)) or 0)
            p_chg = float(md.get("pChange", 0) or 0)
            out[sym] = {"iep": round(iep, 2), "gap_pct": round(p_chg, 3)}
    except Exception:
        pass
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
        if not sym and not HIGH_SIGNAL_FILING_RX.search(f"{title} {desc}"):
            continue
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
    out: List[Dict[str, Any]] = []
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
        if symbols_set and sym not in symbols_set and notional_cr < 100.0:
            continue
        side = str(row.get("Buy/Sell", "")).strip().upper()
        client = str(row.get("Client Name", "")).strip()[:60]
        out.append({
            "sym": sym,
            "source": "NSE_BULK_25CR",
            "pub_ist": str(row.get("Date", "")).strip(),
            "notional_cr": round(notional_cr, 2),
            "title": f"{sym} {side} Rs{notional_cr:.1f}Cr Bulk Deal ({client})",
            "excerpt": f"Qty={int(qty)} @ Rs{px:.2f} | Client={client}",
            "link": "",
        })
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

    # Enrich top XBRL links on high-signal announcement matches cleanly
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
    catalyst_events: List[Dict[str, Any]] = []
    bhav_date: Optional[str] = None
    bhav_today: Dict[str, Dict[str, float]] = {}

    if not offline:
        sess = build_nse_session()
        bhav_date, bhav_today = fetch_latest_sec_bhav(sess, now_ist)
        isin_map = fetch_latest_udiff_isin(sess, now_ist)
        fo_ban = fetch_fo_ban(sess)
        pledge_map = fetch_pledge_map(sess)
        catalyst_events = harvest_primary_filings(sess, UNIVERSE_SYMBOLS, limit=20)
        if mode == "preopen":
            preopen_map = fetch_preopen_fo(sess)
        if bhav_date and bhav_today:
            ats_hist[bhav_date] = {sym: round(v["ats"], 2) for sym, v in bhav_today.items() if sym in UNIVERSE_SYMBOLS}
            # Keep trailing 25 trading dates compactly
            keep_dates = sorted(ats_hist.keys())[-25:]
            ats_hist = {d: ats_hist[d] for d in keep_dates}
            ATS_HIST_PATH.write_text(json.dumps(ats_hist, indent=2), encoding="utf-8")

    # Strictly < as_of_date to prevent lookahead leakage on backtests / live premarket
    daily_map, bars5_map = load_daily_and_5m_history(UNIVERSE_SYMBOLS, cutoff_date=as_of_date, offline=offline)

    # 20d pairwise return correlation matrix (for 0.65 same-direction slot veto; filter unadjusted split jumps)
    ret_series: Dict[str, pd.Series] = {}
    for sym, df1 in daily_map.items():
        if len(df1) >= 21:
            r = df1["Close"].pct_change().dropna().tail(20)
            r = r[r.abs() < 0.30]
            if len(r) >= 15:
                ret_series[sym] = r
    corr_peers: Dict[str, List[str]] = {}
    if len(ret_series) >= 2:
        corr_df = pd.DataFrame(ret_series).corr()
        for sym in corr_df.columns:
            peers = [
                f"{p}:{corr_df.at[sym, p]:.2f}"
                for p in corr_df.columns
                if p != sym and np.isfinite(corr_df.at[sym, p]) and corr_df.at[sym, p] >= 0.65
            ]
            peers.sort(key=lambda x: -float(x.split(":")[1]))
            corr_peers[sym] = peers[:5]

    stocks_rows: List[Dict[str, Any]] = []
    meta_X: List[List[float]] = []
    meta_y: List[int] = []
    agaci_obs: List[float] = []
    ban_set = set(fo_ban)

    for sym in UNIVERSE_SYMBOLS:
        df1 = daily_map.get(sym)
        df5 = bars5_map.get(sym)
        if df1 is None or len(df1) < 5:
            continue

        d_bars = [{"o": float(r["Open"]), "h": float(r["High"]), "l": float(r["Low"]), "c": float(r["Close"])} for _, r in df1.iterrows()]
        yz_20 = yang_zhang_vol(d_bars, window=20)
        if not math.isfinite(yz_20):
            yz_20 = 0.0

        # Use last 40 5m bars (strictly < as_of_date) if available, else 20d daily OHLC EDGE
        s_edge = float("nan")
        if df5 is not None and len(df5) >= 20:
            sub5 = df5.tail(40)
            s_edge = edge_spread(sub5["Open"].values, sub5["High"].values, sub5["Low"].values, sub5["Close"].values)
        if not math.isfinite(s_edge):
            sub1 = df1.tail(22)
            s_edge = edge_spread(sub1["Open"].values, sub1["High"].values, sub1["Low"].values, sub1["Close"].values)
        if not math.isfinite(s_edge):
            s_edge = 0.0

        # 20d Avg_Trade_Size z-score (fallback to cross-day volume z-score when bhav history warming)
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

        # Pledge LTV stress flag: guard unadjusted split drops in 52w High vs Close
        last_close = float(df1["Close"].iloc[-1])
        df1_tail25 = df1.tail(25)
        adj_ratios = (df1_tail25["Open"] / df1_tail25["Close"].shift(1)).dropna()
        has_unadj_split = bool((adj_ratios < 0.65).any() or (adj_ratios > 1.55).any())
        high_52w = float(df1["High"].tail(10).max() if has_unadj_split else df1["High"].max())
        dd_52w = (last_close - high_52w) / high_52w if high_52w > 0 else 0.0
        pledge_pct = float(pledge_map.get(sym, 0.0))
        if pledge_pct >= 25.0 and dd_52w <= -0.25:
            pledge_flag = f"HIGH_STRESS({pledge_pct:.0f}%/DD{dd_52w*100:.0f}%)"
        elif pledge_pct >= 20.0:
            pledge_flag = f"WATCH({pledge_pct:.0f}%)"
        else:
            pledge_flag = "OK"

        noise_14 = compute_noise_area_14d(df5, df1)
        pre = preopen_map.get(sym, {})
        prev_ret = float((df1["Close"].iloc[-1] / df1["Close"].iloc[-2] - 1.0) * 100.0) if len(df1) >= 2 else 0.0
        if len(df1) >= 25:
            # Causal 1-day-lagged proxy sample for light L2 + Beta/AgACI shadow calibration
            r_prev = float(df1["Close"].iloc[-2] / df1["Close"].iloc[-3] - 1.0)
            r_intraday = float(df1["Close"].iloc[-1] / df1["Open"].iloc[-1] - 1.0)
            r_target = 1 if r_intraday > 0.004 else 0
            r_norm = (r_intraday / max(0.008, yz_20 * 0.5)) if yz_20 > 0 else 0.0
            meta_X.append(extract_5_meta_features(1.5, yz_20 * 100.0, s_edge * 10000.0, ats_z, r_prev * 100.0))
            meta_y.append(r_target)
            agaci_obs.append(round(r_norm, 3))

        adv_inr_val = float((df1["Close"].tail(20) * df1["Volume"].tail(20)).mean()) if ("Volume" in df1.columns and len(df1) >= 20) else 5e8
        stocks_rows.append({
            "Symbol": sym,
            "ISIN": isin_map.get(sym, ""),
            "EDGE_Spread": round(float(s_edge), 6),
            "YZ_Vol": round(float(yz_20), 6),
            "Avg_Trade_Size_Z": round(float(ats_z), 3),
            "Noise_Area_pct": round(float(noise_14), 3),
            "Pledge_LTV_Flag": pledge_flag,
            "FO_Ban": sym in ban_set,
            "PreOpen_IEP": float(pre.get("iep", 0.0)),
            "PreOpen_Gap_pct": float(pre.get("gap_pct", round(prev_ret * 0.0, 3))),
            "Corr_Peers_065": ",".join(corr_peers.get(sym, [])),
            "Sector": str(pre.get("sector", "GENERAL")),
            "MWPL_Pct": float(pre.get("mwpl_pct", 0.0)),
            "ADV_INR": round(adv_inr_val, 2),
            "PreOpen_Basis_Shock_bps": float(pre.get("basis_shock_bps", 0.0)),
            "Updated_IST": now_ist.strftime("%Y-%m-%d %H:%M:%S"),
        })

    X_mat = np.asarray(meta_X, dtype=float)
    y_vec = np.asarray(meta_y, dtype=float)
    model_params = fit_meta_logistic(X_mat, y_vec, l2=2.5)
    p_in = predict_meta_proba(X_mat, model_params) if len(X_mat) > 0 else np.asarray([])
    beta_params = fit_beta_calibration(p_in, y_vec, prior_strength=25.0)
    agaci_tracker = AgaciConformalTracker(alpha=0.20)
    center_r = round(float(np.median(agaci_obs)), 3) if agaci_obs else 0.0
    for val_r in agaci_obs:
        agaci_tracker.update(val_r, center=center_r)
    agaci_summary = agaci_tracker.summary()
    agaci_summary["center_r"] = center_r
    base_rate_val = round(float(np.mean(y_vec)), 4) if len(y_vec) > 0 else 0.5

    payload = {
        "schema_version": "v22.0",
        "as_of_date": as_of_date,
        "bhav_date": bhav_date or "",
        "generated_ist": now_ist.strftime("%Y-%m-%d %H:%M:%S"),
        "mode": mode,
        "fo_ban": fo_ban,
        "catalyst_events": catalyst_events,
        "model_params": {
            "l2_logistic": model_params,
            "beta_calibration": beta_params,
            "agaci": agaci_summary,
            "idx_rel_scale": 0.85,
            "base_rate": base_rate_val,
            "base_shrink": 0.20,
        },
        "stocks": stocks_rows,
    }
    target_path = Path(out_path) if out_path else CACHE_JSON_PATH
    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    return payload


def main() -> None:
    parser = argparse.ArgumentParser(description="NSE Layer 1 Quant Daily Factory (v22.0)")
    parser.add_argument("--mode", choices=["eod", "premarket", "preopen"], default="premarket")
    parser.add_argument("--offline", action="store_true", help="Use local yf_v21_nse5m_cache.pkl instead of live HTTP")
    parser.add_argument("--as-of-date", default=None, help="Override cutoff YYYY-MM-DD (strictly T-1 features)")
    args = parser.parse_args()

    out = build_quant_daily_cache(mode=args.mode, offline=args.offline, as_of_date=args.as_of_date)
    print(f"Quant Factory OK | mode={out['mode']} | as_of={out['as_of_date']} | stocks={len(out['stocks'])} | size_bytes={CACHE_JSON_PATH.stat().st_size}")


if __name__ == "__main__":
    main()
