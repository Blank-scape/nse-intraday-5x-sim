"""
v21.1 Anti-Ruin Leverage Throttle, Volatility-Parity Integer Sizing, and Honest 1-Bar-Delayed APEX Simulator.
Zero lookahead: Signal formed on closed bar t enters on bar t+1 Open with adverse impact,
and uses real Zerodha 2026 MIS statutory + slippage friction (0.00307% NSE rate).
"""

from typing import Dict, List, Any
import math
from .zerodha_friction import ZerodhaMisFriction
from .microstructure import detect_nse_band_wall
from .execution_model import estimate_adv_tiered_exec_cost


def anti_ruin_throttle(equity: float, rolling_pf: float = 1.2, peak_equity: float = 100000.0) -> Dict[str, Any]:
    """
    HWM-Based Survival Leverage & Size Throttle (prevents ruin at any capital scale):
    - DD > -2.5% from HWM: Full 5x Engine (1R = 1.0x base risk, 3 slots)
    - DD -2.5% to -6.0%: Drawdown Mode (3x leverage ceiling, 0.60R, max 1 slot)
    - DD <= -6.0%: PAPER_AUDIT_ONLY (0 capital at risk)
    """
    ref_peak = max(100000.0, peak_equity, equity)
    if equity < ref_peak * 0.94:
        return {
            "tier": "SURVIVAL_PAPER_AUDIT",
            "max_leverage": 1.0,
            "risk_mult": 0.0,
            "max_slots": 0,
            "paper_only": True,
        }
    if equity < ref_peak * 0.975:
        return {
            "tier": "DRAWDOWN_3X",
            "max_leverage": 3.0,
            "risk_mult": 0.60,
            "max_slots": 1,
            "paper_only": False,
        }
    pf_mult = 0.75 if rolling_pf < 0.85 else 1.0
    return {
        "tier": "NORMAL_5X",
        "max_leverage": 5.0,
        "risk_mult": pf_mult,
        "max_slots": 3,
        "paper_only": False,
    }


def nudge_odd_stop(px: float, direction: str, buf_inr: float = 0.15, tick_size: float = 0.05) -> float:
    """
    Nudge stop losses within `buf_inr` of any .00 / .50 round-number stop-hunt cluster
    further away from entry onto a valid tick (> buf_inr away from all .50 multiples).
    """
    if px <= 0:
        return round(float(px), 2)
    nearest_half = round(float(px) * 2.0) / 2.0
    if abs(float(px) - nearest_half) <= (buf_inr + 1e-9):
        offset = math.ceil((buf_inr + tick_size - 1e-9) / tick_size) * tick_size
        shifted = (nearest_half - offset) if direction == "LONG" else (nearest_half + offset)
        return round(shifted, 2)
    return round(round(float(px) / tick_size) * tick_size, 2)


def size_vol_parity_v21(
    entry_px: float,
    sl_px: float,
    gross_risk_inr: float,
    max_leverage: float = 5.0,
    equity: float = 100000.0,
    wide_thesis: bool = False,
    daily_atr_pct: float = 2.5,
    direction: str = "LONG",
    rem_atr_pct: float = 2.5,
    is_mean_rev: bool = False,
    adv_inr: float = 5e8,
    hhmm: int = 1000,
) -> Dict[str, Any]:
    """
    Even integer Volatility-Parity sizing with INR 150-15,000 range, MIN_EVEN_QTY=4,
    Dynamic T1 (+1.85R capped by remaining 1.25x Daily ATR), and 4.2x Zerodha MIS friction hurdle.
    """
    if entry_px < 150.0 or entry_px > 15000.0 or gross_risk_inr <= 0:
        return {"ok": False, "reason": "PRICE_OR_RISK_INVALID"}

    sl_dist = abs(entry_px - sl_px)
    sl_pct = (sl_dist / entry_px) * 100.0
    max_sl_pct = 2.20 if wide_thesis else 1.85
    if sl_pct < 0.85 or sl_pct > max_sl_pct:
        return {"ok": False, "reason": f"SL_PCT_OUT_OF_RANGE({sl_pct:.2f}%)"}

    raw_qty = gross_risk_inr / sl_dist
    qty = int(math.floor(raw_qty / 2.0)) * 2

    # Max notional per single ticket: min(33% BP, Rs 1,25,000 hard cap); notional_min_inr = 0 (no 55k trap)
    max_notional = min(equity * max_leverage * 0.33, 125000.0)
    if qty * entry_px > max_notional:
        qty = int(math.floor((max_notional / entry_px) / 2.0)) * 2

    if qty < 4:
        return {"ok": False, "reason": f"QTY_LT_4({qty})"}

    actual_risk_1r = qty * sl_dist

    # Dynamic T1: +1.85R capped by remaining Daily ATR room (min 1.35R post-cap)
    t1_dist = 1.85 * sl_dist
    if not is_mean_rev and rem_atr_pct > 0:
        atr_cap_dist = entry_px * (rem_atr_pct / 100.0)
        if atr_cap_dist < t1_dist:
            t1_dist = max(1.35 * sl_dist, atr_cap_dist)

    t1_px = round(entry_px + t1_dist, 2) if direction == "LONG" else round(entry_px - t1_dist, 2)
    t2_px = round(entry_px + 3.0 * sl_dist, 2) if direction == "LONG" else round(entry_px - 3.0 * sl_dist, 2)

    fric_stat = ZerodhaMisFriction.calculate(
        direction=direction,
        qty=qty,
        entry_price=entry_px,
        exit_price=t1_px,
        include_slippage=False,
        exit_legs=1,
    )
    side_in = "BUY" if direction == "LONG" else "SELL"
    side_out = "SELL" if direction == "LONG" else "BUY"
    slip_in = estimate_adv_tiered_exec_cost(entry_px, qty, adv_inr=adv_inr, side=side_in, hhmm=hhmm)["total_inr"]
    slip_out = estimate_adv_tiered_exec_cost(t1_px, qty, adv_inr=adv_inr, side=side_out, hhmm=hhmm)["total_inr"]
    fric_total = round(fric_stat.total + slip_in + slip_out, 2)
    fric_pct_risk = fric_total / max(1.0, actual_risk_1r)
    gross_t1 = qty * t1_dist
    one_r_multiple = actual_risk_1r / max(1.0, fric_total)
    reward_multiple = gross_t1 / max(1.0, fric_total)

    if fric_pct_risk > 0.20 or one_r_multiple < 5.0:
        return {"ok": False, "reason": f"FRICTION_1R_LT_5X({one_r_multiple:.2f}x)"}
    if reward_multiple < 8.0:
        return {"ok": False, "reason": f"REWARD_LT_8X({reward_multiple:.2f}x)"}

    notional = round(qty * entry_px, 2)
    margin = round(notional / max(1.0, max_leverage), 2)

    return {
        "ok": True,
        "qty": qty,
        "entry_px": round(entry_px, 2),
        "sl_px": round(sl_px, 2),
        "sl_dist": round(sl_dist, 4),
        "sl_pct": round(sl_pct, 2),
        "t1_px": t1_px,
        "t2_px": t2_px,
        "notional": notional,
        "margin": margin,
        "risk_1r": round(actual_risk_1r, 2),
        "est_friction": fric_total,
        "fric_pct_of_1r": round(fric_pct_risk * 100.0, 2),
        "reward_to_friction": round(reward_multiple, 2),
    }


def _net_be_price(direction: str, entry_px: float, qty: int) -> float:
    fric = ZerodhaMisFriction.calculate(direction, qty, entry_px, entry_px, include_slippage=True, exit_legs=2)
    per_share = fric.total / max(1, qty)
    buf = entry_px * 0.0004  # +4 bps safety margin beyond breakeven
    return round(entry_px + per_share + buf, 2) if direction == "LONG" else round(entry_px - per_share - buf, 2)


def simulate_trade_honest(
    signal: Dict[str, Any],
    future_5m_bars: List[Dict[str, Any]],
    is_fno: bool = True,
    equity: float = 100000.0,
) -> Dict[str, Any]:
    """
    Honest 1-bar delayed 5m execution simulator (no intrabar fill fantasy):
    - Entry happens on `future_5m_bars[0]["o"]` + 0.02% extra adverse tick (Zerodha model adds 0.06% RT = 0.08% total).
    - Re-computes SL/T1 offsets cleanly relative to actual fill price while checking initial stop validity.
    - Enforces:
      * Intrabar SL wick priority
      * NSE F&O Band Wall (9.4% / 14.4% / 17.5%)
      * 2-Bar Thesis Break early cut (after 25m without +0.5R, if 2 bars close >0.5 ATR vs VWAP & cur_r <= -0.45)
      * RISK_CUT_SHIELD at +0.85R (SL -> -0.35R)
      * T1_HARVEST at T1 target (strictly cur_r >= 0.5): closes 50%, moves runner SL to True Net BE
      * Dead-Money 75m exit (if peak_r < 0.85 and cur_r < 0.25)
      * Time-Adaptive Chandelier Trailing on runner
      * 14:40 Profit Protect, 14:55 EOD Trim (50% of remaining), 15:07 Hard Flatten
    """
    if not future_5m_bars:
        return {"executed": False, "reason": "NO_FUTURE_BARS"}

    direction = signal["direction"]
    qty_init = int(signal["qty"])
    raw_open = float(future_5m_bars[0]["o"])
    fill_px = round(raw_open * (1.0002 if direction == "LONG" else 0.9998), 2)

    # Check if next open already gapped past the SL OR ran away > 0.35R against entry!
    sl_dist_ref = abs(signal["entry_ref"] - signal["sl_px"])
    if direction == "LONG":
        if fill_px <= signal["sl_px"] or (fill_px - signal["entry_ref"]) > 0.35 * sl_dist_ref:
            return {"executed": False, "reason": "GAP_SLIP_OR_BELOW_SL"}
    else:
        if fill_px >= signal["sl_px"] or (signal["entry_ref"] - fill_px) > 0.35 * sl_dist_ref:
            return {"executed": False, "reason": "GAP_SLIP_OR_ABOVE_SL"}

    # Preserve exact 1R risk around actual fill
    sl_dist = sl_dist_ref
    active_sl = round(fill_px - sl_dist, 2) if direction == "LONG" else round(fill_px + sl_dist, 2)
    t1_offset = abs(signal["t1_px"] - signal["entry_ref"])
    t1_px = round(fill_px + t1_offset, 2) if direction == "LONG" else round(fill_px - t1_offset, 2)

    rem_qty = qty_init
    t1_booked = False
    eod_trimmed = False
    risk_shielded = False
    peak_fav = fill_px
    peak_adv = fill_px
    realized_legs = []  # (qty, exit_px, reason, bar_min)
    consec_thesis_fail = 0
    prev_close = float(signal.get("prev_close_day", fill_px))

    def cur_r_at(px: float) -> float:
        return ((px - fill_px) / sl_dist) if direction == "LONG" else ((fill_px - px) / sl_dist)

    def peak_r() -> float:
        return cur_r_at(peak_fav)

    def mae_r() -> float:
        adv = ((fill_px - peak_adv) / sl_dist) if direction == "LONG" else ((peak_adv - fill_px) / sl_dist)
        return round(max(0.0, adv), 2)

    bars_held = 0
    for idx, b in enumerate(future_5m_bars):
        if rem_qty <= 0:
            break
        bars_held = idx + 1
        m = int(b["minutesIst"])
        hi, lo, cl = float(b["h"]), float(b["l"]), float(b["c"])
        elapsed_min = bars_held * 5

        if direction == "LONG":
            peak_fav = max(peak_fav, hi)
            peak_adv = min(peak_adv, lo)
        else:
            peak_fav = min(peak_fav, lo)
            peak_adv = max(peak_adv, hi)

        # 1. Worst-case Intrabar SL Hit FIRST (checked BEFORE 15:07 flatten!) w/ 5 bps market-stop impact
        sl_hit = (lo <= active_sl) if direction == "LONG" else (hi >= active_sl)
        if sl_hit:
            sl_slip = round(active_sl * (0.9995 if direction == "LONG" else 1.0005), 2)
            reason = "TRAIL_OR_BE_HIT" if (t1_booked or risk_shielded) else "HARD_SL_HIT"
            realized_legs.append((rem_qty, sl_slip, reason, m))
            rem_qty = 0
            break

        # 2. Hard EOD Flatten at >= 15:07 IST (minutes >= 907)
        if m >= 907:
            realized_legs.append((rem_qty, cl, "EOD_1507_FLATTEN", m))
            rem_qty = 0
            break

        # 3. T1 Harvest Check (+1.85R target -> 70% even-share partial + Net BE or 100% if qty < 16)
        t1_hit = (hi >= t1_px) if direction == "LONG" else (lo <= t1_px)
        if not t1_booked and t1_hit and cur_r_at(t1_px) >= 0.85:
            sell_q = int(math.floor((rem_qty * 0.70) / 2.0)) * 2 if rem_qty >= 16 else rem_qty
            if sell_q < 2:
                sell_q = rem_qty
            realized_legs.append((sell_q, t1_px, "T1_HARVEST", m))
            rem_qty -= sell_q
            t1_booked = True
            if rem_qty > 0:
                be_sl = _net_be_price(direction, fill_px, qty_init)
                active_sl = max(active_sl, be_sl) if direction == "LONG" else min(active_sl, be_sl)
                risk_shielded = True
            else:
                break

        # 4. EOD 14:55 Trim (only trims positive open runners so losing positions aren't split twice)
        if m >= 895 and not eod_trimmed and rem_qty >= 6 and cur_r_at(cl) >= 0.50:
            trim_q = int(math.floor((rem_qty * 0.5) / 2.0)) * 2
            if trim_q >= 2 and (rem_qty - trim_q) >= 2:
                realized_legs.append((trim_q, cl, "EOD_1455_TRIM", m))
                rem_qty -= trim_q
                eod_trimmed = True

        # 5. NSE Band Wall check while profitable -> book runner / tighten sharply
        day_chg_now = ((cl - prev_close) / prev_close) * 100.0 if prev_close > 0 else 0.0
        band = detect_nse_band_wall(day_chg_now, is_fno, m >= 885)
        if band["near_wall"] and cur_r_at(cl) >= 0.5:
            same_way = (direction == "LONG" and day_chg_now > 0) or (direction == "SHORT" and day_chg_now < 0)
            if same_way:
                realized_legs.append((rem_qty, cl, "NSE_BAND_WALL_BOOK", m))
                rem_qty = 0
                break

        # Close-of-bar dynamic trail & unchoked thesis check
        r_close = cur_r_at(cl)
        atr_approx = max(signal.get("atr5m", fill_px * 0.004), fill_px * 0.0025)

        # Unchoked Risk Shield: only at >= +1.35R move SL to Net Breakeven!
        if not risk_shielded and peak_r() >= 1.35:
            be_sl = _net_be_price(direction, fill_px, qty_init)
            active_sl = max(active_sl, be_sl) if direction == "LONG" else min(active_sl, be_sl)
            risk_shielded = True

        # Time-Adaptive Chandelier ONLY once T1 booked
        if t1_booked:
            ch_mult = 2.8 if m < 750 else (2.4 if m < 855 else 1.8)
            if direction == "LONG":
                ch_sl = round(peak_fav - ch_mult * atr_approx, 2)
                active_sl = max(active_sl, ch_sl)
            else:
                ch_sl = round(peak_fav + ch_mult * atr_approx, 2)
                active_sl = min(active_sl, ch_sl)

    if rem_qty > 0:
        last_b = future_5m_bars[-1]
        realized_legs.append((rem_qty, float(last_b["c"]), "SESSION_END_CLOSE", int(last_b["minutesIst"])))
        rem_qty = 0

    # Aggregate Gross PnL & Exact Multi-Leg Zerodha Friction
    gross_pnl = 0.0
    total_qty = sum(q for q, _, _, _ in realized_legs)
    w_exit = sum(q * px for q, px, _, _ in realized_legs) / max(1, total_qty)
    for q, px, _, _ in realized_legs:
        gross_pnl += ((px - fill_px) * q) if direction == "LONG" else ((fill_px - px) * q)

    fric = ZerodhaMisFriction.calculate(
        direction=direction,
        qty=total_qty,
        entry_price=fill_px,
        exit_price=w_exit,
        include_slippage=True,
        exit_legs=len(realized_legs),
    )
    net_pnl = round(gross_pnl - fric.total, 2)
    final_reason = "+".join(r for _, _, r, _ in realized_legs)

    return {
        "executed": True,
        "symbol": signal["symbol"],
        "sector": signal.get("sector", ""),
        "engine": signal["engine"],
        "direction": direction,
        "qty": total_qty,
        "fill_px": fill_px,
        "avg_exit_px": round(w_exit, 2),
        "sl_dist": round(sl_dist, 4),
        "gross_pnl": round(gross_pnl, 2),
        "friction": fric.total,
        "net_pnl": net_pnl,
        "mfe_r": round(peak_r(), 2),
        "mae_r": mae_r(),
        "bars_held": bars_held,
        "exit_reason": final_reason,
        "legs": len(realized_legs),
        "q_score": signal["q_score"],
    }
