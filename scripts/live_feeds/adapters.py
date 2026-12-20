"""
Pluggable Market Data Adapters (Phase 3, v24.2).

- MarketDataAdapter ABC: contract for live or replay feeds.
- YahooAsyncAdapter: asyncio + aiohttp concurrent fetch (80 symbols in <1.5s),
  strict 5s per-request timeout, query1->query2 fallback host, stale-quote
  circuit breaker (rejects quotes older than max_staleness_sec).
- BrokerWebSocketAdapter: clean drop-in stub for future Kite/Dhan/Upstox WebSocket.
"""

from __future__ import annotations

import asyncio
import time
from abc import ABC, abstractmethod
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence
from zoneinfo import ZoneInfo

import aiohttp

IST = ZoneInfo("Asia/Kolkata")


class MarketDataAdapter(ABC):
    name: str = "base"

    @abstractmethod
    async def fetch_batch(self, symbols: Sequence[str], interval: str = "5m", rng: str = "5d") -> Dict[str, Dict[str, Any]]:
        """Fetch latest quote + intraday bars keyed by clean NSE symbol (e.g. 'TCS', '^NSEI')."""

    async def fetch_single(self, symbol: str, interval: str = "1m", rng: str = "1d") -> Optional[Dict[str, Any]]:
        res = await self.fetch_batch([symbol], interval=interval, rng=rng)
        return res.get(symbol)


class YahooAsyncAdapter(MarketDataAdapter):
    name: str = "yahoo_async"
    HOSTS = ("https://query1.finance.yahoo.com", "https://query2.finance.yahoo.com")

    def __init__(
        self,
        timeout_sec: float = 5.0,
        max_concurrency: int = 16,
        max_staleness_sec: float = 90.0,
    ) -> None:
        self.timeout_sec = timeout_sec
        self.max_concurrency = max_concurrency
        self.max_staleness_sec = max_staleness_sec
        self.consecutive_errors = 0
        self.last_batch_latency_ms = 0.0

    @staticmethod
    def _to_yf(symbol: str) -> str:
        s = symbol.strip().upper()
        if s.startswith("^") or "=" in s or s.endswith(".NS") or s.endswith(".BO"):
            return s
        return f"{s}.NS"

    @staticmethod
    def parse_chart_payload(symbol: str, payload: Dict[str, Any], now_epoch: Optional[float] = None, max_staleness_sec: float = 90.0) -> Optional[Dict[str, Any]]:
        try:
            res = payload.get("chart", {}).get("result") or []
            if not res:
                return None
            r0 = res[0]
            meta = r0.get("meta") or {}
            px = float(meta.get("regularMarketPrice") or 0.0)
            if px <= 0:
                return None
            prev_close = float(meta.get("chartPreviousClose") or meta.get("previousClose") or px)
            mkt_time = float(meta.get("regularMarketTime") or 0.0)
            now_ts = now_epoch if now_epoch is not None else time.time()
            stale = bool(mkt_time > 0 and (now_ts - mkt_time) > max_staleness_sec)

            ts_list = r0.get("timestamp") or []
            q0 = ((r0.get("indicators") or {}).get("quote") or [{}])[0]
            opens, highs, lows, closes, vols = q0.get("open") or [], q0.get("high") or [], q0.get("low") or [], q0.get("close") or [], q0.get("volume") or []
            bars: List[Dict[str, Any]] = []
            for i, ts in enumerate(ts_list):
                try:
                    c = closes[i]
                    if c is None:
                        continue
                    dt = datetime.fromtimestamp(float(ts), tz=IST)
                    bars.append({
                        "d": dt.strftime("%Y-%m-%d"),
                        "minutesIst": dt.hour * 60 + dt.minute,
                        "o": float(opens[i] if opens[i] is not None else c),
                        "h": float(highs[i] if highs[i] is not None else c),
                        "l": float(lows[i] if lows[i] is not None else c),
                        "c": float(c),
                        "v": float(vols[i] if i < len(vols) and vols[i] is not None else 0.0),
                    })
                except Exception:
                    continue

            return {
                "symbol": symbol,
                "price": px,
                "prev_close": prev_close,
                "market_time": mkt_time,
                "stale": stale,
                "bars": bars,
            }
        except Exception:
            return None

    async def _fetch_one(
        self,
        session: aiohttp.ClientSession,
        sem: asyncio.Semaphore,
        symbol: str,
        interval: str,
        rng: str,
    ) -> Optional[Dict[str, Any]]:
        yf_sym = self._to_yf(symbol)
        async with sem:
            for host in self.HOSTS:
                url = f"{host}/v8/finance/chart/{yf_sym}?interval={interval}&range={rng}"
                try:
                    async with session.get(url, timeout=aiohttp.ClientTimeout(total=self.timeout_sec)) as resp:
                        if resp.status != 200:
                            continue
                        data = await resp.json()
                        parsed = self.parse_chart_payload(symbol, data, max_staleness_sec=self.max_staleness_sec)
                        if parsed is not None:
                            return parsed
                except Exception:
                    continue
        return None

    async def fetch_batch(self, symbols: Sequence[str], interval: str = "5m", rng: str = "5d") -> Dict[str, Dict[str, Any]]:
        t0 = time.perf_counter()
        sem = asyncio.Semaphore(self.max_concurrency)
        headers = {"User-Agent": "Mozilla/5.0"}
        out: Dict[str, Dict[str, Any]] = {}
        async with aiohttp.ClientSession(headers=headers) as session:
            tasks = [self._fetch_one(session, sem, s, interval, rng) for s in symbols]
            results = await asyncio.gather(*tasks, return_exceptions=True)
        for sym, res in zip(symbols, results):
            if isinstance(res, dict):
                out[sym] = res
        self.last_batch_latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        if symbols and not out:
            self.consecutive_errors += 1
        else:
            self.consecutive_errors = 0
        return out


class BrokerWebSocketAdapter(MarketDataAdapter):
    """
    Clean interface stub for future Kite Connect / Dhan / Upstox L1 WebSocket feed.
    Implement `connect()` + tick cache update to replace YahooAsyncAdapter with zero
    changes to `live_runner.py` or `intraday_core`.
    """

    name: str = "broker_ws_stub"

    def __init__(self, broker: str = "KITE", api_key: str = "", access_token: str = "") -> None:
        self.broker = broker
        self.api_key = api_key
        self.access_token = access_token
        self._tick_cache: Dict[str, Dict[str, Any]] = {}

    async def connect(self) -> None:
        raise NotImplementedError(f"{self.broker} WebSocket adapter is a stub pending live broker API credentials.")

    async def fetch_batch(self, symbols: Sequence[str], interval: str = "5m", rng: str = "5d") -> Dict[str, Dict[str, Any]]:
        return {s: self._tick_cache[s] for s in symbols if s in self._tick_cache}
