"""
Step 1 - 4 Dumb Rule-Based Intraday Baselines (v22.0 Benchmark Lock).

Baselines evaluated strictly on the Step 0 Zero-Illusion Execution Model (`Open_{t+1}` entry,
dynamic EDGE + Yang-Zhang market impact w/ 1.2x sell asymmetry, 3-regime 2026 clock,
exact 2026 Zerodha MIS statutory charges):
  1. B1_OR15_BREAKOUT         : Break above/below 09:15-09:30 range after 09:30 with RVOL >= 1.2.
  2. B2_VWAP_PULLBACK         : Strong intraday trend reclaiming causal VWAP after >= 10:00 IST.
  3. B3_GAP_FADE              : Exhaustion fade at 09:30 IST against large >= 1.5% overnight gaps.
  4. B4_OPENING_GAP_FILL      : 09:20 IST mean-reversion toward prev_close on 0.5%-1.4% moderate gaps.
"""

from __future__ import annotations

import math
from collections import defaultdict
from typing import Any, Dict, List, Optional, Sequence

from .execution_model import (
    edge_spread,
    get_session_timings,
    simulate_next_open_trade,
    yang_zhang_vol,
)
from .microstructure import compute_daily_atr_pct


def _bmin(b: Dict[str, Any]) -> int:
    return int(b.get("minutes_ist", b.get("minutesIst", 0)))


def _causal_vwap(bars_up_to_t: Sequence[Dict[str, Any]]) -> float:
    pv = 0.0
    vv = 0.0
    for b in bars_up_to_t:
        v = float(b.get("v", 0.0))
        tp = (float(b["h"]) + float(b["l"]) + float(b["c"])) / 3.0
        pv += tp * max(1.0, v)
        vv += max(1.0, v)
    return pv / vv if vv > 0.0 else float(bars_up_to_t[-1]["c"])


def _risk_qty(entry_ref: float, sl_dist: float, equity: float = 100000.0, risk_budget: float = 1050.0) -> int:
    if entry_ref <= 0 or sl_dist <= 0:
        return 0
    raw_q = int(math.floor(risk_budget / sl_dist))
    max_notional_q = int(math.floor((equity * 5.0 * 0.33) / entry_ref))
    qty = min(raw_q, max_notional_q)
    if qty < 4:
        return 0
    return qty - (qty % 2)


def evaluate_baseline_day(
    baseline_id: str,
    symbol: str,
    date_str: str,
    day_5m: Sequence[Dict[str, Any]],
    prev_close: float,
    prior_daily_bars: Sequence[Dict[str, Any]],
    trailing_5m_for_edge: Sequence[Dict[str, Any]],
    adv_shares: float,
    equity: float = 100000.0,
) -> Optional[Dict[str, Any]]:
    """Evaluate a single deterministic baseline on one symbol-day with strict Open_{t+1} fill."""
    if not day_5m or len(day_5m) < 8 or prev_close <= 0.0 or len(prior_daily_bars) < 15:
        return None

    timings = get_session_timings(date_str)
    cutoff_min = int(timings["new_entry_cutoff_min"])
    atr_pct = compute_daily_atr_pct(prior_daily_bars, 14)
    yz = yang_zhang_vol(prior_daily_bars, window=20)
    edge_s = 0.0
    if len(trailing_5m_for_edge) >= 15:
        es = edge_spread(
            [b["o"] for b in trailing_5m_for_edge],
            [b["h"] for b in trailing_5m_for_edge],
            [b["l"] for b in trailing_5m_for_edge],
            [b["c"] for b in trailing_5m_for_edge],
        )
        if math.isfinite(es):
            edge_s = es

    or15_bars = [b for b in day_5m if _bmin(b) <= 565]
    if len(or15_bars) < 3:
        return None
    or15_h = max(b["h"] for b in or15_bars)
    or15_l = min(b["l"] for b in or15_bars)
    or15_r = or15_h - or15_l
    open_px = float(day_5m[0]["o"])
    gap_pct = (open_px - prev_close) / prev_close

    signal: Optional[Dict[str, Any]] = None
    sig_idx: int = -1

    if baseline_id == "B1_OR15_BREAKOUT":
        if or15_r <= 0:
            return None
        avg_or_v = sum(b.get("v", 0.0) for b in or15_bars) / max(1, len(or15_bars))
        for idx in range(3, len(day_5m) - 1):
            b = day_5m[idx]
            if _bmin(b) > cutoff_min:
                break
            vol_ok = avg_or_v <= 0 or b.get("v", 0.0) >= 1.15 * avg_or_v
            if not vol_ok:
                continue
            if b["c"] > or15_h and b["o"] <= or15_h * 1.004:
                sl_dist = min(max(b["c"] * 0.008, or15_r * 0.8), b["c"] * 0.0185)
                qty = _risk_qty(b["c"], sl_dist, equity)
                if qty > 0:
                    signal = {"symbol": symbol, "direction": "LONG", "qty": qty, "sl_px": b["c"] - sl_dist, "tgt_px": b["c"] + 2.0 * sl_dist}
                    sig_idx = idx
                    break
            elif b["c"] < or15_l and b["o"] >= or15_l * 0.996:
                sl_dist = min(max(b["c"] * 0.008, or15_r * 0.8), b["c"] * 0.0185)
                qty = _risk_qty(b["c"], sl_dist, equity)
                if qty > 0:
                    signal = {"symbol": symbol, "direction": "SHORT", "qty": qty, "sl_px": b["c"] + sl_dist, "tgt_px": b["c"] - 2.0 * sl_dist}
                    sig_idx = idx
                    break

    elif baseline_id == "B2_VWAP_PULLBACK":
        for idx in range(9, len(day_5m) - 1):
            b = day_5m[idx]
            prev_b = day_5m[idx - 1]
            if _bmin(b) > cutoff_min:
                break
            vwap_t = _causal_vwap(day_5m[:idx + 1])
            ret_open = (b["c"] - open_px) / open_px
            sl_dist = min(max(b["c"] * 0.008, b["c"] * (atr_pct / 100.0) * 0.45), b["c"] * 0.0185)
            if ret_open >= 0.007 and prev_b["l"] <= vwap_t * 1.001 and b["c"] > vwap_t:
                qty = _risk_qty(b["c"], sl_dist, equity)
                if qty > 0:
                    signal = {"symbol": symbol, "direction": "LONG", "qty": qty, "sl_px": b["c"] - sl_dist, "tgt_px": b["c"] + 1.85 * sl_dist}
                    sig_idx = idx
                    break
            elif ret_open <= -0.007 and prev_b["h"] >= vwap_t * 0.999 and b["c"] < vwap_t:
                qty = _risk_qty(b["c"], sl_dist, equity)
                if qty > 0:
                    signal = {"symbol": symbol, "direction": "SHORT", "qty": qty, "sl_px": b["c"] + sl_dist, "tgt_px": b["c"] - 1.85 * sl_dist}
                    sig_idx = idx
                    break

    elif baseline_id == "B3_GAP_FADE":
        if abs(gap_pct) >= 0.015 and len(day_5m) > 4:
            b = day_5m[2]  # 09:25 close -> enters at 09:30 Open
            sl_dist = max(b["c"] * 0.010, abs(or15_h - or15_l) * 0.75)
            sl_dist = min(sl_dist, b["c"] * 0.0185)
            if gap_pct > 0 and b["c"] < or15_h and b["c"] > prev_close * 1.005:
                qty = _risk_qty(b["c"], sl_dist, equity)
                if qty > 0:
                    tgt = max(prev_close, b["c"] - 1.85 * sl_dist)
                    signal = {"symbol": symbol, "direction": "SHORT", "qty": qty, "sl_px": b["c"] + sl_dist, "tgt_px": tgt}
                    sig_idx = 2
            elif gap_pct < 0 and b["c"] > or15_l and b["c"] < prev_close * 0.995:
                qty = _risk_qty(b["c"], sl_dist, equity)
                if qty > 0:
                    tgt = min(prev_close, b["c"] + 1.85 * sl_dist)
                    signal = {"symbol": symbol, "direction": "LONG", "qty": qty, "sl_px": b["c"] - sl_dist, "tgt_px": tgt}
                    sig_idx = 2

    elif baseline_id == "B4_OPENING_GAP_FILL":
        if 0.005 <= abs(gap_pct) <= 0.014 and len(day_5m) > 2:
            b = day_5m[0]  # 09:15 bar close -> enters at 09:20 Open
            sl_dist = max(b["c"] * 0.0085, abs(gap_pct) * b["c"] * 0.9)
            sl_dist = min(sl_dist, b["c"] * 0.0185)
            if gap_pct > 0 and b["c"] < b["o"] and b["c"] > prev_close * 1.002:
                qty = _risk_qty(b["c"], sl_dist, equity)
                if qty > 0:
                    signal = {"symbol": symbol, "direction": "SHORT", "qty": qty, "sl_px": b["c"] + sl_dist, "tgt_px": prev_close}
                    sig_idx = 0
            elif gap_pct < 0 and b["c"] > b["o"] and b["c"] < prev_close * 0.998:
                qty = _risk_qty(b["c"], sl_dist, equity)
                if qty > 0:
                    signal = {"symbol": symbol, "direction": "LONG", "qty": qty, "sl_px": b["c"] - sl_dist, "tgt_px": prev_close}
                    sig_idx = 0

    if not signal or sig_idx < 0 or sig_idx + 1 >= len(day_5m):
        return None

    res = simulate_next_open_trade(
        signal,
        day_5m[sig_idx + 1:],
        date_str,
        review_delay_bars=0,
        edge_s=edge_s,
        yz_vol=yz,
        adv_shares=adv_shares,
    )
    if res.get("traded"):
        res["baseline"] = baseline_id
        res["date"] = date_str
    return res if res.get("traded") else None


def summarize_baseline_trades(trades: Sequence[Dict[str, Any]], all_dates: Sequence[str], split_idx: int) -> Dict[str, Any]:
    """Summarize total, IS (first split_idx dates), and OOS Sharpe, PF, Net P&L, and MaxDD%."""
    is_dates = set(all_dates[:split_idx])
    oos_dates = set(all_dates[split_idx:])

    def _calc(sub: Sequence[Dict[str, Any]], dates_sub: Sequence[str]) -> Dict[str, Any]:
        daily_pnl = defaultdict(float)
        for t in sub:
            daily_pnl[t["date"]] += float(t["net_pnl"])
        series = [daily_pnl.get(d, 0.0) / 100000.0 for d in dates_sub]
        n = len(sub)
        net = sum(t["net_pnl"] for t in sub)
        wins = [t["net_pnl"] for t in sub if t["net_pnl"] > 0]
        losses = [t["net_pnl"] for t in sub if t["net_pnl"] <= 0]
        gp = sum(wins)
        gl = abs(sum(losses))
        pf = (gp / gl) if gl > 0 else (99.0 if gp > 0 else 0.0)
        wr = (len(wins) / n * 100.0) if n > 0 else 0.0
        mean_r = sum(series) / len(series) if series else 0.0
        var_r = sum((x - mean_r) ** 2 for x in series) / max(1, len(series) - 1) if len(series) > 1 else 0.0
        sd_r = math.sqrt(var_r)
        sharpe = (mean_r / sd_r) * math.sqrt(252.0) if sd_r > 1e-12 else 0.0
        eq = 100000.0
        pk = 100000.0
        max_dd = 0.0
        for d in dates_sub:
            eq += daily_pnl.get(d, 0.0)
            pk = max(pk, eq)
            max_dd = max(max_dd, (pk - eq) / pk * 100.0)
        return {
            "trades": n,
            "net_pnl": round(net, 2),
            "win_rate": round(wr, 1),
            "pf": round(pf, 2),
            "sharpe": round(sharpe, 2),
            "max_dd_pct": round(max_dd, 2),
        }

    return {
        "total": _calc(trades, all_dates),
        "is": _calc([t for t in trades if t["date"] in is_dates], all_dates[:split_idx]),
        "oos": _calc([t for t in trades if t["date"] in oos_dates], all_dates[split_idx:]),
    }
