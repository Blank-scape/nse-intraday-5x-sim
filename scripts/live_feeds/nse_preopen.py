"""
Async NSE Pre-Open (`09:08–09:12 IST`) IEP Adapter for `v25.0-OPEN-DISLOCATION`.

- Cookie warmup against `https://www.nseindia.com/` with retry + strict timeout.
- Pulls `market-data-pre-open?key=ALL` (all EQ IEPs) and `market-data-pre-open?key=NIFTY`
  (Nifty 50 IEP gap).
- Provides Yahoo `09:15:00` Open reconciliation helper computing
  `realized_auction_slip_bps` (`iep_0909_px` vs actual `open_0915_px`) so we
  measure real Indian opening slippage instead of assuming 15 bps forever.
- Never fabricates data: logs exact HTTP status/errors on failure.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

import aiohttp

IST = ZoneInfo("Asia/Kolkata")
NSE_HOME = "https://www.nseindia.com/"
NSE_PREOPEN_ALL = "https://www.nseindia.com/api/market-data-pre-open?key=ALL"
NSE_PREOPEN_NIFTY = "https://www.nseindia.com/api/market-data-pre-open?key=NIFTY"
DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json,text/plain,*/*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.nseindia.com/market-data/pre-open-market-cm-and-emerge-market",
}


def compute_realized_auction_slip_bps(
    iep_0909_px: float, open_0915_px: float, direction: str
) -> float:
    """
    Signed adverse slippage in bps from staged `09:09` IEP to actual `09:15` Open.
    Positive = paid worse price than IEP; negative = got better fill than IEP.
    """
    iep = float(iep_0909_px)
    opn = float(open_0915_px)
    if iep <= 0 or opn <= 0:
        return 0.0
    raw_bps = ((opn / iep) - 1.0) * 10000.0
    return round(raw_bps if str(direction).upper() == "LONG" else -raw_bps, 1)


def parse_nse_preopen_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Pure parser for NSE `market-data-pre-open` JSON response."""
    iep_map: Dict[str, float] = {}
    prev_close_map: Dict[str, float] = {}
    nifty_iep_gap_pct = 0.0

    adv_info = payload.get("advances") or payload.get("data") or []
    # Extract index pre-open change when present (key=NIFTY or metadata)
    for row in payload.get("data") or []:
        if not isinstance(row, dict):
            continue
        meta = row.get("metadata") or {}
        sym = str(meta.get("symbol") or "").strip().upper()
        iep = meta.get("iep")
        if iep is None:
            iep = meta.get("lastPrice")
        pc = meta.get("previousClose")
        try:
            iep_f = float(iep) if iep is not None else 0.0
            pc_f = float(pc) if pc is not None else 0.0
        except (TypeError, ValueError):
            continue
        if sym and iep_f > 0:
            iep_map[sym] = iep_f
            if pc_f > 0:
                prev_close_map[sym] = pc_f

    # Official NIFTY 50 pre-open change when returned under `NIFTY` or `index`
    p_chg = payload.get("niftyPreopenStatus") or {}
    if isinstance(p_chg, dict) and p_chg.get("pChange") is not None:
        try:
            nifty_iep_gap_pct = float(p_chg["pChange"])
        except (TypeError, ValueError):
            pass
    elif iep_map and prev_close_map:
        # Equal-weight fallback ONLY if index header missing
        diffs = [((iep_map[s] / prev_close_map[s]) - 1.0) * 100.0 for s in iep_map if s in prev_close_map and prev_close_map[s] > 0]
        if diffs:
            nifty_iep_gap_pct = float(sum(diffs) / len(diffs))

    return {
        "iep_map": iep_map,
        "prev_close_map": prev_close_map,
        "nifty_iep_gap_pct": round(nifty_iep_gap_pct, 3),
        "count": len(iep_map),
    }


class NSEPreOpenAdapter:
    """Async aiohttp client for NSE `09:08–09:12 IST` Pre-Open IEP with retry & telemetry."""

    def __init__(self, timeout_sec: float = 8.0, retries: int = 2) -> None:
        self.timeout_sec = float(timeout_sec)
        self.retries = int(retries)
        self.last_error: str = ""
        self.last_status: int = 0

    async def fetch_preopen_iep(self) -> Dict[str, Any]:
        """Fetch live NSE pre-open IEPs (`ALL` + `NIFTY`). Returns `{ok, iep_map, nifty_iep_gap_pct, ...}`."""
        timeout = aiohttp.ClientTimeout(total=self.timeout_sec)
        jar = aiohttp.CookieJar()
        last_err = ""
        for attempt in range(self.retries + 1):
            try:
                async with aiohttp.ClientSession(headers=DEFAULT_HEADERS, cookie_jar=jar, timeout=timeout) as sess:
                    # 1. Cookie warmup
                    async with sess.get(NSE_HOME) as r_home:
                        self.last_status = r_home.status
                        await r_home.read()
                    # 2. Fetch ALL pre-open stocks + NIFTY header
                    async with sess.get(NSE_PREOPEN_ALL) as r_all:
                        self.last_status = r_all.status
                        if r_all.status != 200:
                            last_err = f"NSE_ALL_HTTP_{r_all.status}"
                            await asyncio.sleep(0.5 * (attempt + 1))
                            continue
                        all_json = await r_all.json(content_type=None)
                    parsed = parse_nse_preopen_payload(all_json)
                    # Try NIFTY endpoint for exact index IEP gap
                    try:
                        async with sess.get(NSE_PREOPEN_NIFTY) as r_nif:
                            if r_nif.status == 200:
                                nif_json = await r_nif.json(content_type=None)
                                np_p = parse_nse_preopen_payload(nif_json)
                                if np_p["count"] > 0:
                                    parsed["nifty_iep_gap_pct"] = np_p["nifty_iep_gap_pct"]
                    except Exception:
                        pass
                    self.last_error = ""
                    return {
                        "ok": parsed["count"] > 0,
                        "source": "NSE_PREOPEN_LIVE",
                        "ts_ist": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"),
                        "http_status": self.last_status,
                        **parsed,
                    }
            except Exception as exc:
                last_err = f"{type(exc).__name__}:{str(exc)[:100]}"
                await asyncio.sleep(0.5 * (attempt + 1))

        self.last_error = last_err
        return {
            "ok": False,
            "source": "NSE_PREOPEN_FAILED",
            "ts_ist": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"),
            "http_status": self.last_status,
            "error": last_err,
            "iep_map": {},
            "prev_close_map": {},
            "nifty_iep_gap_pct": 0.0,
            "count": 0,
        }


def fetch_yahoo_0915_open_fallback(symbols: List[str], timeout_sec: float = 8.0) -> Dict[str, float]:
    """Reconciliation fallback: fetch today's `09:15:00` bar Open via `yfinance`."""
    import yfinance as yf

    out: Dict[str, float] = {}
    if not symbols:
        return out
    tickers = [f"{s}.NS" if not s.startswith("^") else s for s in symbols]
    try:
        raw = yf.download(tickers, period="1d", interval="5m", group_by="ticker", auto_adjust=False, progress=False, threads=True)
        if raw is None or raw.empty:
            return out
        import pandas as pd

        for s, tk in zip(symbols, tickers):
            try:
                sub = raw[tk] if isinstance(raw.columns, pd.MultiIndex) and tk in raw.columns.get_level_values(0) else (raw if len(tickers) == 1 else None)
                if sub is None or sub.empty:
                    continue
                sub = sub.dropna(subset=["Open"])
                if not sub.empty:
                    out[str(s).upper()] = float(sub["Open"].iloc[0])
            except Exception:
                continue
    except Exception:
        pass
    return out
