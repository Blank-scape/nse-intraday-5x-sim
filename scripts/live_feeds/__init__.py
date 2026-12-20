"""Live market data feed adapters for the unified Python intraday runner."""

from .adapters import MarketDataAdapter, YahooAsyncAdapter, BrokerWebSocketAdapter
from .nse_preopen import (
    NSEPreOpenAdapter,
    compute_realized_auction_slip_bps,
    fetch_yahoo_0915_open_fallback,
    parse_nse_preopen_payload,
)

__all__ = [
    "MarketDataAdapter",
    "YahooAsyncAdapter",
    "BrokerWebSocketAdapter",
    "NSEPreOpenAdapter",
    "compute_realized_auction_slip_bps",
    "fetch_yahoo_0915_open_fallback",
    "parse_nse_preopen_payload",
]
