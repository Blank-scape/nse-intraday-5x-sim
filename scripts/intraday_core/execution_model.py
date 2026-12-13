"""
Zero-Illusion NSE/BSE Execution Model & 2026 Session Calendar (Step 0, v22.0).

Implements:
1. Date-switched 3-regime 2026 NSE/BSE session calendar (<2026-08-03, 2026-08-03..2026-12-06, >=2026-12-07).
2. Ardia, Guidotti, & Kroencke (JFE, 2024) EDGE OHLC bid-ask spread estimator in pure NumPy.
3. Yang-Zhang (2000) 20-day overnight + Rogers-Satchell volatility estimator.
4. Dynamic one-way market impact + half-spread execution cost with 1.2x sell-side asymmetry.
5. DeLise (arXiv:2407.16527) strict trade-through + Rf=0.30 exact-touch limit fill evaluator.
6. Next-bar-open (`Open_{t+1}` + optional review delay) zero-lookahead trade simulator.
"""

from __future__ import annotations

import math
import warnings
from typing import Any, Dict, List, Optional, Sequence

import numpy as np

from .zerodha_friction import ZerodhaMisFriction


def _hhmm_to_minutes(hhmm: int) -> int:
    return (int(hhmm) // 100) * 60 + (int(hhmm) % 100)


def get_session_timings(date_str: str) -> Dict[str, Any]:
    """
    Return exact 2026 NSE/BSE 3-regime session cutoffs (both HHMM ints and IST total minutes).

    - Regime 1 (< 2026-08-03): Continuous to 15:30; close VWAP 15:00-15:30; sim flatten 15:20, audit 15:40.
    - Regime 2 (2026-08-03 .. 2026-12-06): F&O/CAS continuous ends 15:15 (MIS 15:12); CAS 15:15-15:35;
      sim flatten 15:07, audit 15:36.
    - Regime 3 (>= 2026-12-07): Continuous restored to 15:30 (MIS 15:25); pre-CAS sim flatten 15:20;
      CAS 15:30-15:40 (ref 15:15-15:30 VWAP); F&O 15:45 (expiring index F&O ends 15:30); EOD audit 15:46.
    """
    d = str(date_str or "")[:10]
    if d and d < "2026-08-03":
        cfg = {
            "regime": 1,
            "new_entry_cutoff": 1445,
            "eod_tighten": 1455,
            "eod_trim": 1510,
            "eod_1m_trail": 1518,
            "eod_mlimit": 1520,
            "eod_flatten": 1520,
            "eod_hard_kill": 1522,
            "flat_sleep": 1525,
            "eod_audit": 1540,
            "continuous_end": 1530,
            "mis_sqoff": 1520,
            "cas_end": 1530,
            "fno_end": 1530,
        }
    elif d and d < "2026-12-07":
        cfg = {
            "regime": 2,
            "new_entry_cutoff": 1435,
            "eod_tighten": 1440,
            "eod_trim": 1455,
            "eod_1m_trail": 1505,
            "eod_mlimit": 1507,
            "eod_flatten": 1507,
            "eod_hard_kill": 1509,
            "flat_sleep": 1510,
            "eod_audit": 1535,
            "continuous_end": 1515,
            "mis_sqoff": 1512,
            "cas_end": 1535,
            "fno_end": 1535,
        }
    else:
        cfg = {
            "regime": 3,
            "new_entry_cutoff": 1445,
            "eod_tighten": 1455,
            "eod_trim": 1510,
            "eod_1m_trail": 1513,
            "eod_mlimit": 1515,
            "eod_flatten": 1515,
            "eod_hard_kill": 1517,
            "flat_sleep": 1520,
            "eod_audit": 1546,
            "continuous_end": 1530,
            "mis_sqoff": 1520,
            "cas_end": 1540,
            "fno_end": 1545,
        }

    cfg["new_entry_cutoff_min"] = _hhmm_to_minutes(cfg["new_entry_cutoff"])
    cfg["eod_tighten_min"] = _hhmm_to_minutes(cfg["eod_tighten"])
    cfg["eod_trim_min"] = _hhmm_to_minutes(cfg["eod_trim"])
    cfg["eod_1m_trail_min"] = _hhmm_to_minutes(cfg["eod_1m_trail"])
    cfg["eod_mlimit_min"] = _hhmm_to_minutes(cfg["eod_mlimit"])
    cfg["eod_flatten_min"] = _hhmm_to_minutes(cfg["eod_flatten"])
    cfg["eod_hard_kill_min"] = _hhmm_to_minutes(cfg["eod_hard_kill"])
    cfg["flat_sleep_min"] = _hhmm_to_minutes(cfg["flat_sleep"])
    cfg["eod_audit_min"] = _hhmm_to_minutes(cfg["eod_audit"])
    return cfg


def edge_spread(
    opens: Sequence[float],
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    sign: bool = False,
) -> float:
    """
    Efficient Estimation of Bid-Ask Spreads from OHLC Prices (Ardia, Guidotti, & Kroencke, JFE 2024).

    Returns fractional spread (e.g. 0.001 = 10 bps). Returns NaN when fewer than 3 valid bars
    or degenerate constant OHLC bars occur. When sign=False, always >= 0.0.
    """
    o_arr = np.asarray(opens, dtype=float)
    h_arr = np.asarray(highs, dtype=float)
    l_arr = np.asarray(lows, dtype=float)
    c_arr = np.asarray(closes, dtype=float)
    nobs = len(o_arr)
    if len(h_arr) != nobs or len(l_arr) != nobs or len(c_arr) != nobs:
        raise ValueError("Open, high, low, and close arrays must have the same length")
    if nobs < 3:
        return float("nan")

    with np.errstate(divide="ignore", invalid="ignore"):
        o = np.where(o_arr > 0.0, np.log(o_arr), np.nan)
        h = np.where(h_arr > 0.0, np.log(h_arr), np.nan)
        l = np.where(l_arr > 0.0, np.log(l_arr), np.nan)
        c = np.where(c_arr > 0.0, np.log(c_arr), np.nan)
    m = (h + l) / 2.0

    h1, l1, c1, m1 = h[:-1], l[:-1], c[:-1], m[:-1]
    o, h, l, c, m = o[1:], h[1:], l[1:], c[1:], m[1:]

    r1 = m - o
    r2 = o - m1
    r3 = m - c1
    r4 = c1 - m1
    r5 = o - c1

    tau = np.where(np.isnan(h) | np.isnan(l) | np.isnan(c1), np.nan, (h != l) | (l != c1))
    po1 = tau * np.where(np.isnan(o) | np.isnan(h), np.nan, o != h)
    po2 = tau * np.where(np.isnan(o) | np.isnan(l), np.nan, o != l)
    pc1 = tau * np.where(np.isnan(c1) | np.isnan(h1), np.nan, c1 != h1)
    pc2 = tau * np.where(np.isnan(c1) | np.isnan(l1), np.nan, c1 != l1)

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        pt = np.nanmean(tau)
        po = np.nanmean(po1) + np.nanmean(po2)
        pc = np.nanmean(pc1) + np.nanmean(pc2)

        if np.isnan(pt) or pt == 0.0 or np.nansum(tau) < 2 or po == 0.0 or pc == 0.0:
            return float("nan")

        d1 = r1 - np.nanmean(r1) / pt * tau
        d3 = r3 - np.nanmean(r3) / pt * tau
        d5 = r5 - np.nanmean(r5) / pt * tau

        x1 = -4.0 / po * d1 * r2 + -4.0 / pc * d3 * r4
        x2 = -4.0 / po * d1 * r5 + -4.0 / pc * d5 * r4

        e1 = np.nanmean(x1)
        e2 = np.nanmean(x2)
        v1 = np.nanmean(x1 ** 2) - e1 ** 2
        v2 = np.nanmean(x2 ** 2) - e2 ** 2

    if np.isnan(e1) or np.isnan(e2):
        return float("nan")

    vt = v1 + v2
    s2 = (v2 * e1 + v1 * e2) / vt if (np.isfinite(vt) and vt > 0.0) else (e1 + e2) / 2.0
    if np.isnan(s2):
        return float("nan")

    s = float(np.sqrt(np.abs(s2)))
    if sign and s2 < 0.0:
        s = -s
    return s


def edge_rolling(
    opens: Sequence[float],
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    window: int = 20,
    sign: bool = False,
) -> np.ndarray:
    """Rolling Ardia-Guidotti-Kroencke (2024) EDGE spread over strictly causal trailing windows."""
    n = len(opens)
    out = np.full(n, np.nan, dtype=float)
    w = max(3, int(window))
    for i in range(w - 1, n):
        start = i - w + 1
        out[i] = edge_spread(opens[start:i + 1], highs[start:i + 1], lows[start:i + 1], closes[start:i + 1], sign=sign)
    return out


def _bar_ohlc(bar: Dict[str, Any]) -> tuple[float, float, float, float]:
    o = float(bar.get("o", bar.get("open", 0.0)))
    h = float(bar.get("h", bar.get("high", 0.0)))
    l = float(bar.get("l", bar.get("low", 0.0)))
    c = float(bar.get("c", bar.get("close", 0.0)))
    return o, h, l, c


def yang_zhang_vol(daily_bars: Sequence[Dict[str, Any]], window: int = 20) -> float:
    """
    Yang-Zhang (2000) daily fractional volatility estimator over trailing `window` sessions.

    Requires at least 2 valid daily bars (uses up to `window + 1` trailing bars).
    """
    if not daily_bars or len(daily_bars) < 2:
        return float("nan")
    w = max(2, int(window))
    slice_bars = list(daily_bars[-(w + 1):])
    o_rets: List[float] = []
    c_rets: List[float] = []
    rs_terms: List[float] = []

    for i in range(1, len(slice_bars)):
        _, _, _, prev_c = _bar_ohlc(slice_bars[i - 1])
        o, h, l, c = _bar_ohlc(slice_bars[i])
        if min(prev_c, o, h, l, c) <= 0.0:
            continue
        o_i = math.log(o / prev_c)
        c_i = math.log(c / o)
        # Unadjusted corporate split / bonus ex-date guard (e.g., 1:1 bonus -> ~2x overnight gap while intraday move is normal)
        if abs(o_i) > 0.35 and abs(math.log(h / l)) < 0.15:
            o_i = 0.0
        u_i = math.log(h / o)
        d_i = math.log(l / o)
        rs_i = u_i * (u_i - c_i) + d_i * (d_i - c_i)
        o_rets.append(o_i)
        c_rets.append(c_i)
        rs_terms.append(rs_i)

    n = len(o_rets)
    if n < 2:
        if n == 1:
            return math.sqrt(max(0.0, o_rets[0] ** 2 + max(0.0, rs_terms[0])))
        return float("nan")

    o_arr = np.asarray(o_rets, dtype=float)
    c_arr = np.asarray(c_rets, dtype=float)
    rs_arr = np.asarray(rs_terms, dtype=float)

    var_o = float(np.var(o_arr, ddof=1))
    var_c = float(np.var(c_arr, ddof=1))
    var_rs = float(np.mean(rs_arr))
    k = 0.34 / (1.34 + (n + 1.0) / (n - 1.0))
    yz_var = max(0.0, var_o + k * var_c + (1.0 - k) * var_rs)
    return float(math.sqrt(yz_var))


def estimate_oneway_exec_cost(
    price: float,
    edge_s: float,
    yz_vol: float,
    order_qty: float,
    adv_shares: float,
    side: str = "BUY",
    sell_asymmetry: float = 1.2,
    impact_coeff: float = 0.7,
) -> Dict[str, float]:
    """
    Dynamic one-way execution cost rate:
        C_exec = 0.5 * S_EDGE + side_mult * 0.7 * sigma_YZ * sqrt(Q / V_D)
    where sell/short executions carry a 1.2x asymmetric impact multiplier.
    """
    px = max(0.0, float(price))
    qty = max(0.0, float(order_qty))
    s = 0.0 if (edge_s is None or not math.isfinite(float(edge_s))) else max(0.0, float(edge_s))
    yz = 0.0 if (yz_vol is None or not math.isfinite(float(yz_vol))) else max(0.0, float(yz_vol))
    part = (qty / float(adv_shares)) if (adv_shares and float(adv_shares) > 0.0) else 0.0

    side_u = str(side or "BUY").upper()
    side_mult = float(sell_asymmetry) if side_u in ("SELL", "SHORT", "EXIT_LONG") else 1.0
    half_spread = 0.5 * s
    impact = float(impact_coeff) * yz * math.sqrt(max(0.0, part)) * side_mult
    rate = half_spread + impact

    return {
        "oneway_rate": rate,
        "bps": rate * 10000.0,
        "per_share_inr": px * rate,
        "total_inr": px * qty * rate,
        "half_spread_rate": half_spread,
        "impact_rate": impact,
        "side_mult": side_mult,
    }


DEFAULT_ADV_TIERS_CR = (
    (500.0, 2.0),
    (150.0, 3.5),
    (50.0, 5.5),
    (0.0, 8.0),
)


def estimate_adv_tiered_exec_cost(
    price: float,
    order_qty: float,
    adv_inr: float = 5e8,
    side: str = "BUY",
    hhmm: int = 1000,
    sell_asymmetry: float = 1.15,
    open_burst_mult: float = 1.35,
    open_burst_hhmm_end: int = 940,
    adv_tiers_cr: Sequence[tuple] = DEFAULT_ADV_TIERS_CR,
) -> Dict[str, float]:
    """
    Deterministic v24.0 ADV_TIERED_BPS one-way slippage model matching config/strategy_contract.json.
    """
    px = max(0.0, float(price))
    qty = max(0.0, float(order_qty))
    adv_cr = (float(adv_inr) / 1e7) if (adv_inr and float(adv_inr) > 0.0) else 50.0
    base_bps = 8.0
    for min_cr, bps in adv_tiers_cr:
        if adv_cr >= float(min_cr):
            base_bps = float(bps)
            break

    side_u = str(side or "BUY").upper()
    side_mult = float(sell_asymmetry) if side_u in ("SELL", "SHORT", "EXIT_LONG") else 1.0
    burst_mult = float(open_burst_mult) if (hhmm is not None and int(hhmm) < int(open_burst_hhmm_end)) else 1.0
    rate = round((base_bps / 10000.0) * side_mult * burst_mult, 6)
    return {
        "oneway_rate": rate,
        "bps": rate * 10000.0,
        "base_bps": base_bps,
        "side_mult": side_mult,
        "burst_mult": burst_mult,
        "per_share_inr": px * rate,
        "total_inr": px * qty * rate,
    }


def evaluate_delise_limit_fill(
    side: str,
    limit_px: float,
    next_bar: Dict[str, Any],
    tick: float = 0.05,
    edge_s: float = 0.0,
    touch_fill_prob: float = 0.30,
    rng_draw: Optional[float] = None,
) -> Dict[str, Any]:
    """
    DeLise (arXiv:2407.16527) OHLC limit-fill model:
    - Guaranteed fill only on strict trade-through (`L <= limit - tick` for BUY, `H >= limit + tick` for SELL).
    - Exact touch fills stochastically with probability `touch_fill_prob` (default Rf=0.30; deterministic
      default rng_draw=0.50 refuses unconfirmed touch fills) and applies a `0.5 * EDGE` adverse close penalty
      when the bar close finishes adversely beyond the limit.
    """
    side_u = str(side or "BUY").upper()
    lim = float(limit_px)
    t = max(0.01, float(tick))
    s = 0.0 if (edge_s is None or not math.isfinite(float(edge_s))) else max(0.0, float(edge_s))
    o, h, l, c = _bar_ohlc(next_bar)
    draw = 0.50 if rng_draw is None else float(rng_draw)
    eps = 1e-9

    if side_u == "BUY":
        if l <= lim - t + eps:
            fill_px = min(lim, o) if o < lim else lim
            return {"filled": True, "fill_px": round(fill_px, 4), "fill_type": "STRICT_TRADE_THROUGH"}
        if l <= lim + eps:
            if draw < float(touch_fill_prob):
                adverse = 0.5 * s * lim if c > lim else 0.0
                return {"filled": True, "fill_px": round(lim + adverse, 4), "fill_type": "EXACT_TOUCH"}
            return {"filled": False, "fill_px": None, "fill_type": "TOUCH_MISSED"}
        return {"filled": False, "fill_px": None, "fill_type": "NO_TOUCH"}

    if side_u == "SELL":
        if h >= lim + t - eps:
            fill_px = max(lim, o) if o > lim else lim
            return {"filled": True, "fill_px": round(fill_px, 4), "fill_type": "STRICT_TRADE_THROUGH"}
        if h >= lim - eps:
            if draw < float(touch_fill_prob):
                adverse = 0.5 * s * lim if c < lim else 0.0
                return {"filled": True, "fill_px": round(lim - adverse, 4), "fill_type": "EXACT_TOUCH"}
            return {"filled": False, "fill_px": None, "fill_type": "TOUCH_MISSED"}
        return {"filled": False, "fill_px": None, "fill_type": "NO_TOUCH"}

    raise ValueError(f"Unsupported side '{side}'; expected BUY or SELL")


def simulate_next_open_trade(
    signal: Dict[str, Any],
    future_5m_bars: Sequence[Dict[str, Any]],
    date_str: str,
    review_delay_bars: int = 0,
    edge_s: float = 0.0,
    yz_vol: float = 0.0,
    adv_shares: float = 0.0,
    tick: float = 0.05,
) -> Dict[str, Any]:
    """
    Zero-lookahead `Open_{t+1}` simulator over strictly future 5m bars.

    `future_5m_bars[0]` is bar `t+1` (immediately after signal bar `t`). An optional
    `review_delay_bars` shifts execution to `future_5m_bars[review_delay_bars]`.
    Applies dynamic `C_exec` on entry & exit and exact statutory Zerodha MIS friction.
    """
    delay = max(0, int(review_delay_bars))
    if not future_5m_bars or delay >= len(future_5m_bars):
        return {"traded": False, "reason": "NO_NEXT_BAR", "net_pnl": 0.0}

    direction = str(signal.get("direction", "LONG")).upper()
    qty = int(signal.get("qty", 0))
    if qty <= 0:
        return {"traded": False, "reason": "ZERO_QTY", "net_pnl": 0.0}

    timings = get_session_timings(date_str)
    flatten_min = int(timings["eod_flatten_min"])
    eb = future_5m_bars[delay]
    eb_min = int(eb.get("minutes_ist", eb.get("minutesIst", 0)))
    if eb_min >= flatten_min:
        return {"traded": False, "reason": "PAST_EOD_FLATTEN", "net_pnl": 0.0}

    entry_open = float(eb.get("o", eb.get("open", 0.0)))
    if entry_open <= 0.0:
        return {"traded": False, "reason": "INVALID_OPEN", "net_pnl": 0.0}

    entry_side = "BUY" if direction == "LONG" else "SELL"
    exit_side = "SELL" if direction == "LONG" else "BUY"
    c_in = estimate_oneway_exec_cost(entry_open, edge_s, yz_vol, qty, adv_shares, side=entry_side)
    entry_fill = entry_open + c_in["per_share_inr"] if direction == "LONG" else entry_open - c_in["per_share_inr"]

    sl_px = float(signal["sl_px"])
    tgt_px = signal.get("tgt_px")
    tgt_f = float(tgt_px) if tgt_px is not None else None

    raw_exit_px = float(future_5m_bars[-1].get("c", entry_open))
    exit_reason = "EOD_FORCE_FLATTEN"
    exit_min = int(future_5m_bars[-1].get("minutes_ist", future_5m_bars[-1].get("minutesIst", eb_min)))
    peak_fav = entry_fill
    max_adv = 0.0

    for idx in range(delay, len(future_5m_bars)):
        b = future_5m_bars[idx]
        b_min = int(b.get("minutes_ist", b.get("minutesIst", eb_min)))
        o, h, l, c = _bar_ohlc(b)

        if direction == "LONG":
            peak_fav = max(peak_fav, h)
            max_adv = max(max_adv, entry_fill - l)
            if o <= sl_px:
                raw_exit_px, exit_reason, exit_min = o, "HARD_SL_GAP", b_min
                break
            if l <= sl_px:
                raw_exit_px, exit_reason, exit_min = sl_px, "HARD_SL_HIT", b_min
                break
            if b_min >= flatten_min:
                raw_exit_px, exit_reason, exit_min = c, f"EOD_FLATTEN_{timings['eod_flatten']}", b_min
                break
            if tgt_f is not None:
                tgt_chk = evaluate_delise_limit_fill("SELL", tgt_f, b, tick=tick, edge_s=edge_s)
                if tgt_chk["filled"]:
                    raw_exit_px, exit_reason, exit_min = float(tgt_chk["fill_px"]), "TARGET_TRADE_THROUGH", b_min
                    break
        else:
            peak_fav = min(peak_fav, l)
            max_adv = max(max_adv, h - entry_fill)
            if o >= sl_px:
                raw_exit_px, exit_reason, exit_min = o, "HARD_SL_GAP", b_min
                break
            if h >= sl_px:
                raw_exit_px, exit_reason, exit_min = sl_px, "HARD_SL_HIT", b_min
                break
            if b_min >= flatten_min:
                raw_exit_px, exit_reason, exit_min = c, f"EOD_FLATTEN_{timings['eod_flatten']}", b_min
                break
            if tgt_f is not None:
                tgt_chk = evaluate_delise_limit_fill("BUY", tgt_f, b, tick=tick, edge_s=edge_s)
                if tgt_chk["filled"]:
                    raw_exit_px, exit_reason, exit_min = float(tgt_chk["fill_px"]), "TARGET_TRADE_THROUGH", b_min
                    break

    c_out = estimate_oneway_exec_cost(raw_exit_px, edge_s, yz_vol, qty, adv_shares, side=exit_side)
    exit_fill = raw_exit_px - c_out["per_share_inr"] if direction == "LONG" else raw_exit_px + c_out["per_share_inr"]
    exit_fill = max(0.05, exit_fill)

    gross_pnl = (exit_fill - entry_fill) * qty if direction == "LONG" else (entry_fill - exit_fill) * qty
    fric = ZerodhaMisFriction.calculate(direction, qty, entry_fill, exit_fill, include_slippage=False, exit_legs=1)
    net_pnl = round(gross_pnl - fric.statutory, 2)

    return {
        "traded": True,
        "symbol": signal.get("symbol", ""),
        "direction": direction,
        "qty": qty,
        "entry_open": entry_open,
        "entry_fill": round(entry_fill, 4),
        "exit_raw": raw_exit_px,
        "exit_fill": round(exit_fill, 4),
        "entry_cost_inr": round(c_in["total_inr"], 2),
        "exit_cost_inr": round(c_out["total_inr"], 2),
        "statutory_inr": fric.statutory,
        "gross_pnl": round(gross_pnl, 2),
        "net_pnl": net_pnl,
        "exit_reason": exit_reason,
        "exit_minutes_ist": exit_min,
        "regime": timings["regime"],
    }


def realized_semivariance_and_bns_jump(bars_5m: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Compute Barndorff-Nielsen & Shephard realized semivariances (RS+, RS-) and
    jump z-stat (`z_BNS > 2.326` indicates an intraday price discontinuity/jump at 99% confidence).
    """
    if not bars_5m or len(bars_5m) < 6:
        return {"rs_pos": 0.0, "rs_neg": 0.0, "rv": 0.0, "bv": 0.0, "z_bns": 0.0, "jump_detected": False}
    rets: List[float] = []
    for i in range(1, len(bars_5m)):
        c0 = float(bars_5m[i - 1].get("c", bars_5m[i - 1].get("close", 0.0)))
        c1 = float(bars_5m[i].get("c", bars_5m[i].get("close", 0.0)))
        if c0 > 0.0 and c1 > 0.0:
            rets.append(math.log(c1 / c0))
    m = len(rets)
    if m < 5:
        return {"rs_pos": 0.0, "rs_neg": 0.0, "rv": 0.0, "bv": 0.0, "z_bns": 0.0, "jump_detected": False}

    r_arr = np.asarray(rets, dtype=float)
    rs_pos = float(np.sum(r_arr[r_arr > 0.0] ** 2))
    rs_neg = float(np.sum(r_arr[r_arr < 0.0] ** 2))
    rv = rs_pos + rs_neg
    mu1_sq = 2.0 / math.pi
    abs_r = np.abs(r_arr)
    bv = float((1.0 / mu1_sq) * np.sum(abs_r[1:] * abs_r[:-1]))
    tri = np.sum((abs_r[2:] ** (4.0 / 3.0)) * (abs_r[1:-1] ** (4.0 / 3.0)) * (abs_r[:-2] ** (4.0 / 3.0)))
    mu_4_3 = 2.0 ** (2.0 / 3.0) * math.gamma(7.0 / 6.0) / math.gamma(0.5)
    tq = float(m * (mu_4_3 ** -3) * tri) if len(abs_r) >= 3 else 0.0
    if rv <= 1e-12 or bv <= 1e-12:
        return {"rs_pos": rs_pos, "rs_neg": rs_neg, "rv": rv, "bv": bv, "z_bns": 0.0, "jump_detected": False}

    theta = (math.pi ** 2) / 4.0 + math.pi - 5.0
    denom_var = max(1e-16, theta * max(1.0, tq / max(1e-16, bv ** 2)) / m)
    z_bns = float(((rv - bv) / rv) / math.sqrt(denom_var))
    return {
        "rs_pos": rs_pos,
        "rs_neg": rs_neg,
        "rv": rv,
        "bv": bv,
        "z_bns": round(z_bns, 3),
        "jump_detected": z_bns > 2.326,
    }

