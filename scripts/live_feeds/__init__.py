"""Live market data feed adapters for the unified Python intraday runner."""

from .adapters import MarketDataAdapter, YahooAsyncAdapter, BrokerWebSocketAdapter
from .nse_preopen import (
    NIFTY50_CONSTITUENTS,
    NSEPreOpenAdapter,
    compute_realized_auction_slip_bps,
    fetch_preopen_neg_filings,
    fetch_yahoo_0915_open_fallback,
    filter_prev_close_split_anomalies,
    parse_nse_preopen_payload,
)

__all__ = [
    "MarketDataAdapter",
    "YahooAsyncAdapter",
    "BrokerWebSocketAdapter",
    "NIFTY50_CONSTITUENTS",
    "NSEPreOpenAdapter",
    "compute_realized_auction_slip_bps",
    "fetch_preopen_neg_filings",
    "fetch_yahoo_0915_open_fallback",
    "filter_prev_close_split_anomalies",
    "parse_nse_preopen_payload",
]
