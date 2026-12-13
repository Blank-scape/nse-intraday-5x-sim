"""
v21.1 Regime Classifier, Macro Decoupler, NSE Expiry Calendar, and 3 Core Intraday Engines.
Synthesizes:
- Decoupled M_domestic vs M_external (external cues scale size, never hard-block strong domestic tape)
- Fixed ORB Megaphone penalty (+10 TRAP_REVERSAL_TREND when decisive directional reclaim succeeds)
- VIX +4% spike asymmetry and VIX 20-24 penalty (-10 instead of hard block)
- 3 Core Intraday Engines:
  1. E1_OPEN_STRUCTURE (09:20-10:30): Scalper-Flush Dip, Gap_Z >= 1.35 Exhaustion Short, ORB Drive
  2. E2_VWAP_RELOAD_SYMPATHY (10:15-13:45): Trend Pullback Reload (Expiry-filtered RVOL >= 2.5)
  3. E3_FIRST30M_FINAL_MOMENTUM (12:30-14:35): Gao-Han First-30m / EU Open / Gamma Unwind / Climax Fade
- Deterministic Institutional Q_Score (0..100)
"""

from datetime import datetime
from typing import Dict, List, Any, Optional, Set
import math


DEFAULT_NSE_HOLIDAYS = {
    "2026-01-26", "2026-03-03", "2026-03-26", "2026-03-31",
    "2026-04-03", "2026-04-14", "2026-05-01", "2026-05-28",
    "2026-06-26", "2026-09-14", "2026-10-02", "2026-10-20",
    "2026-11-08", "2026-11-10", "2026-11-24", "2026-12-25",
    "2027-01-26", "2027-03-06", "2027-03-10", "2027-03-22",
    "2027-03-26", "2027-04-14", "2027-04-15", "2027-04-19",
    "2027-05-01", "2027-05-17", "2027-06-16", "2027-08-15",
    "2027-10-02", "2027-10-10", "2027-10-29", "2027-11-14",
    "2027-12-25",
}


def is_nse_expiry_day(date_str: str, holiday_dates: Optional[Set[str]] = None) -> str:
    """
    2026/2027 SEBI Expiry Calendar (multi-day holiday shift aware):
    - NSE Nifty Weekly / Monthly on Tuesday (walks backward past consecutive holidays/weekends).
    - BSE Sensex Weekly on Thursday (walks backward past consecutive holidays/weekends).
    """
    holidays = holiday_dates if holiday_dates is not None else DEFAULT_NSE_HOLIDAYS
    ds = str(date_str or "")[:10]
    dt = datetime.strptime(ds, "%Y-%m-%d").date()
    if ds in holidays or dt.weekday() >= 5:
        return "NONE"

    def _effective_trading_day(target_dt):
        cur = target_dt
        while cur.weekday() >= 5 or cur.strftime("%Y-%m-%d") in holidays:
            cur = cur.fromordinal(cur.toordinal() - 1)
        return cur

    for offset in range(7):
        cand = dt.fromordinal(dt.toordinal() + offset)
        if cand.weekday() == 1 and _effective_trading_day(cand) == dt:
            next_tue = cand.fromordinal(cand.toordinal() + 7)
            return "MONTHLY_EXPIRY" if next_tue.month != cand.month else "NIFTY_WEEKLY"

    for offset in range(7):
        cand = dt.fromordinal(dt.toordinal() + offset)
        if cand.weekday() == 3 and _effective_trading_day(cand) == dt:
            return "SENSEX_WEEKLY"

    return "NONE"


def _get_chg(macro_quotes: Dict[str, Any], sym: str) -> float:
    val = macro_quotes.get(sym)
    if val is None:
        return 0.0
    if isinstance(val, (int, float)):
        return float(val)
    return float(val.get("chgPct", 0.0))


def _clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def compute_decoupled_macro(
    macro_quotes: Dict[str, Any],
    fii_net_cr: float = 0.0,
    use_eu: bool = False,
) -> Dict[str, Any]:
    """
    Separates live Indian domestic tape (M_domestic) from overnight global drift (M_external).
    Strong domestic tape (|M_domestic| >= 0.45) overrides stalling/conflicting US/DXY cues!
    """
    nifty = _get_chg(macro_quotes, "^NSEI")
    bank = _get_chg(macro_quotes, "^NSEBANK")
    midcap = _get_chg(macro_quotes, "^NSEMDCP50")
    dom_raw = (0.45 * nifty + 0.30 * bank + 0.25 * midcap) / 1.25
    fii_boost = _clamp(fii_net_cr / 4000.0, -0.20, 0.20) if fii_net_cr else 0.0
    m_domestic = round(_clamp(dom_raw + fii_boost, -1.0, 1.0), 3)

    es = _get_chg(macro_quotes, "ES=F")
    nq = _get_chg(macro_quotes, "NQ=F")
    dxy = _get_chg(macro_quotes, "DX-Y.NYB")
    brent = _get_chg(macro_quotes, "BZ=F")
    tnx = _get_chg(macro_quotes, "^TNX")
    inr = _get_chg(macro_quotes, "INR=X")

    ext_score = 0.30 * (es / 1.0) + 0.25 * (nq / 1.2) - 0.20 * (dxy / 0.7) - 0.15 * (brent / 2.5) - 0.10 * (tnx / 2.0)
    if use_eu:
        dax = _get_chg(macro_quotes, "^GDAXI")
        ftse = _get_chg(macro_quotes, "^FTSE")
        ext_score = 0.70 * ext_score + 0.30 * ((0.6 * dax + 0.4 * ftse) / 1.2)
    m_external = round(_clamp(ext_score, -1.0, 1.0), 3)

    decoupling_active = abs(m_domestic) >= 0.45
    long_mult = 1.0
    short_mult = 1.0

    if decoupling_active:
        # Domestic tape dominates; conflicting external only scales 0.75x
        if m_domestic > 0 and m_external <= -0.35:
            long_mult = 0.75
        elif m_domestic < 0 and m_external >= 0.35:
            short_mult = 0.75
        # Suppress counter-domestic entries heavily when domestic trend is clear
        if m_domestic >= 0.55:
            short_mult = 0.65
        elif m_domestic <= -0.55:
            long_mult = 0.65
    else:
        if m_external <= -0.55 and m_domestic <= 0.10:
            long_mult = 0.0
        elif m_external >= 0.55 and m_domestic >= -0.10:
            short_mult = 0.0
        elif m_external <= -0.25:
            long_mult = 0.75
        elif m_external >= 0.25:
            short_mult = 0.75

    # Kept for telemetry display clarity
    m_composite = round(0.65 * m_domestic + 0.35 * m_external, 3)

    return {
        "m_domestic": m_domestic,
        "m_external": m_external,
        "m_composite": m_composite,
        "long_mult": long_mult,
        "short_mult": short_mult,
        "brent_chg": round(brent, 2),
        "nq_chg": round(nq, 2),
        "inr_chg": round(inr, 2),
        "dxy_chg": round(dxy, 2),
        "decoupling_active": decoupling_active,
    }


OFFICIAL_9_SECTORS = ("BANK", "FIN", "IT", "AUTO", "PHARMA", "METAL", "ENERGY", "FMCG", "REALTY")


def compute_sector_rankings(
    sector_bars_5m: Dict[str, float],
    nifty_chg_pct: float,
    tv_sector_fallback: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    """
    Ranks the 9 official NSE Index Sectors dynamically via SRS (Sector % - Nifty %),
    deriving Top2/3 & Bot2/3 SRS cutoffs strictly from official 9 indices.
    Non-index baskets (CAP_GOODS, CONSUMER, AVIATION) qualify on their own stocks
    when exceeding official SRS boundaries without displacing the 9 official sectors.
    """
    merged = {}
    for s in OFFICIAL_9_SECTORS:
        if s in sector_bars_5m and sector_bars_5m[s] is not None:
            merged[s] = float(sector_bars_5m[s])
        elif tv_sector_fallback and s in tv_sector_fallback:
            merged[s] = float(tv_sector_fallback[s])
        else:
            merged[s] = nifty_chg_pct

    # Include any non-index synthetic baskets present in sector_bars_5m
    extra_baskets = []
    for k, val in sector_bars_5m.items():
        if k not in merged and val is not None:
            merged[k] = float(val)
            extra_baskets.append(k)

    ranked_official = sorted(
        [{"sector": s, "chg_pct": round(merged[s], 2), "srs": round(merged[s] - nifty_chg_pct, 2)} for s in OFFICIAL_9_SECTORS],
        key=lambda x: x["srs"],
        reverse=True,
    )
    srs_cut_top2 = ranked_official[1]["srs"] if len(ranked_official) >= 2 else 0.0
    srs_cut_top3 = ranked_official[2]["srs"] if len(ranked_official) >= 3 else 0.0
    srs_cut_bot2 = ranked_official[-2]["srs"] if len(ranked_official) >= 2 else 0.0
    srs_cut_bot3 = ranked_official[-3]["srs"] if len(ranked_official) >= 3 else 0.0

    ranked = sorted(
        [{"sector": k, "chg_pct": round(v, 2), "srs": round(v - nifty_chg_pct, 2)} for k, v in merged.items()],
        key=lambda x: x["srs"],
        reverse=True,
    )
    ranks = {item["sector"]: idx + 1 for idx, item in enumerate(ranked)}
    official_ranks = {item["sector"]: idx + 1 for idx, item in enumerate(ranked_official)}
    for b in extra_baskets:
        b_srs = round(merged[b] - nifty_chg_pct, 2)
        beats = sum(1 for item in ranked_official if item["srs"] > b_srs)
        official_ranks[b] = min(9, beats + 1)

    top_long = {item["sector"] for item in ranked_official[:2]}
    top_long_3 = {item["sector"] for item in ranked_official[:3]}
    top_short = {item["sector"] for item in ranked_official[-2:]}
    top_short_3 = {item["sector"] for item in ranked_official[-3:]}

    for b in extra_baskets:
        b_srs = round(merged[b] - nifty_chg_pct, 2)
        if b_srs >= srs_cut_top2:
            top_long.add(b)
        if b_srs >= srs_cut_top3:
            top_long_3.add(b)
        if b_srs <= srs_cut_bot2:
            top_short.add(b)
        if b_srs <= srs_cut_bot3:
            top_short_3.add(b)

    chgs = [item["chg_pct"] for item in ranked_official]
    spread_sec = round(max(chgs) - min(chgs), 2) if chgs else 0.0
    if nifty_chg_pct >= 0.15:
        confirming = sum(1 for c in chgs if c > 0.15)
    elif nifty_chg_pct <= -0.15:
        confirming = sum(1 for c in chgs if c < -0.15)
    else:
        confirming = sum(1 for c in chgs if abs(c) >= 0.45)
    b_sec = round(confirming / max(1, len(ranked_official)), 2)

    return {
        "ranked": ranked,
        "ranked_official": ranked_official,
        "ranks": ranks,
        "official_ranks": official_ranks,
        "changes": merged,
        "top_long_2": top_long,
        "top_long_3": top_long_3,
        "top_short_2": top_short,
        "top_short_3": top_short_3,
        "srs_cut_top2": srs_cut_top2,
        "srs_cut_top3": srs_cut_top3,
        "srs_cut_bot2": srs_cut_bot2,
        "srs_cut_bot3": srs_cut_bot3,
        "b_sec": b_sec,
        "spread_sec": spread_sec,
        "sectoral_dispersion": spread_sec >= 1.50,
    }


def _efficiency_ratio(closes: List[float], lookback: int) -> float:
    if len(closes) < 3:
        return 0.0
    seg = closes[-min(len(closes), lookback):]
    net = abs(seg[-1] - seg[0])
    path = sum(abs(seg[i] - seg[i - 1]) for i in range(1, len(seg)))
    return round(net / path, 3) if path > 1e-9 else 0.0


def evaluate_predictability_shield_v21(
    clock_min: int,
    date_str: str,
    nifty_bars_5m: List[Dict[str, Any]],
    midcap_bars_5m: List[Dict[str, Any]],
    vix_quote: Dict[str, float],
    sector_analysis: Dict[str, Any],
    day_stats: Dict[str, Any],
    prev_gate: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    v21.1 Predictability Shield:
    - Fixed orbMegaphone: pure whipsaw docks -20, Trap Reversal + directional reclaim adds +10
    - Fixed VIX spike asymmetry: +4% VIX spike only docks Longs (-15) & doesn't kill Bears
    - VIX 20-24 applies -10 penalty instead of blanket lock; >= 24.5 triggers Cash Shield
    - Strict 2-consecutive-bar upgrade hysteresis
    """
    prev_gate = prev_gate or {}
    vix_val = float(vix_quote.get("price", 15.0))
    vix_chg_pct = float(vix_quote.get("chgPct", 0.0))

    today_nifty = [b for b in nifty_bars_5m if b["dateStr"] == date_str]
    today_mid = [b for b in midcap_bars_5m if b["dateStr"] == date_str]
    prev_nifty = [b for b in nifty_bars_5m if b["dateStr"] != date_str]

    nifty_prev_c = prev_nifty[-1]["c"] if prev_nifty else (today_nifty[0]["o"] if today_nifty else 25000.0)
    nifty_last = today_nifty[-1] if today_nifty else {"c": nifty_prev_c, "h": nifty_prev_c, "l": nifty_prev_c, "o": nifty_prev_c}
    nifty_chg_pct = ((nifty_last["c"] - nifty_prev_c) / nifty_prev_c) * 100.0 if nifty_prev_c > 0 else 0.0

    # Compute Efficiency Ratio across 10-bar & 18-bar Nifty + Midcap
    closes_n = [b["c"] for b in today_nifty]
    closes_m = [b["c"] for b in today_mid]
    er_10 = _efficiency_ratio(closes_n, 10)
    er_18 = _efficiency_ratio(closes_n, 18)
    er_mid = _efficiency_ratio(closes_m, 14)
    er_max = max(er_10, er_18, er_mid)

    # Nifty OR30 Megaphone detection & Trap Reversal fix (filter strictly by minutesIst >= 585!)
    or30 = [b for b in today_nifty if 555 <= b["minutesIst"] < 585]
    post = [b for b in today_nifty if b["minutesIst"] >= 585]
    orb_megaphone = False
    trap_reversal_trend = False
    if len(or30) >= 3 and post:
        or_h = max(b["h"] for b in or30)
        or_l = min(b["l"] for b in or30)
        post_h = max(b["h"] for b in post)
        post_l = min(b["l"] for b in post)
        broke_both = (post_h > or_h * 1.0008) and (post_l < or_l * 0.9992)
        if broke_both:
            last2_c = closes_n[-2:]
            clean_above = len(last2_c) == 2 and all(c > or_h for c in last2_c) and er_max >= 0.42
            clean_below = len(last2_c) == 2 and all(c < or_l for c in last2_c) and er_max >= 0.42
            if clean_above or clean_below:
                trap_reversal_trend = True
            else:
                orb_megaphone = True

    # Causal Nifty running-VWAP crossings (compares each bar i against VWAP up to bar i, zero lookahead)
    vwap_crossings = 0
    if len(today_nifty) >= 4:
        run_pv, run_v = 0.0, 0.0
        prev_side = None
        for b in today_nifty:
            w = max(1.0, float(b["v"]))
            run_pv += ((b["h"] + b["l"] + b["c"]) / 3.0) * w
            run_v += w
            vw_i = run_pv / run_v if run_v > 0 else b["c"]
            side = b["c"] >= vw_i
            if prev_side is not None and side != prev_side:
                vwap_crossings += 1
            prev_side = side

    # Compute Base P_Score (0..100)
    score = 35
    if er_max >= 0.60:
        score += 25
    elif er_max >= 0.45:
        score += 18
    elif er_max >= 0.32:
        score += 10
    elif er_max < 0.22 and len(today_nifty) >= 6:
        score -= 12

    b_sec = sector_analysis.get("b_sec", 0.4)
    spread_sec = sector_analysis.get("spread_sec", 0.0)
    if b_sec >= 0.65:
        score += 20
    elif b_sec >= 0.44:
        score += 12
    else:
        score -= 5

    if spread_sec >= 2.2:
        score += 15
    elif spread_sec >= 1.5:
        score += 10

    if abs(nifty_chg_pct) >= 0.65:
        score += 10
    elif abs(nifty_chg_pct) >= 0.35:
        score += 5

    if trap_reversal_trend:
        score += 10
    elif orb_megaphone:
        score -= 20

    if vwap_crossings >= 5:
        score -= 10
    elif vwap_crossings <= 2 and len(today_nifty) >= 6:
        score += 5

    # VIX checks
    if 20.0 <= vix_val < 24.5:
        score -= 10
    long_vix_penalty = -15 if vix_chg_pct >= 4.0 else 0

    p_score = int(_clamp(score, 0, 100))
    long_p_score = int(_clamp(score + long_vix_penalty, 0, 100))

    # Circuit Breakers
    daily_pnl = float(day_stats.get("daily_pnl_inr", 0.0))
    consec_losses = int(day_stats.get("consec_losses", 0))
    hard_cash = (
        daily_pnl <= -2500.0
        or consec_losses >= 3
        or vix_val >= 24.5
    )

    # 30m Nifty flash-spike freeze: wide spike bar (>= 3.0 * ATR5m) with >= 60% wick fraction
    flash_freeze = False
    if len(today_nifty) >= 3:
        trs_n = []
        for idx_n, bn in enumerate(today_nifty):
            rng_n = float(bn["h"]) - float(bn["l"])
            if idx_n > 0:
                pc_n = float(today_nifty[idx_n - 1]["c"])
                trs_n.append(max(rng_n, abs(float(bn["h"]) - pc_n), abs(float(bn["l"]) - pc_n)))
            else:
                trs_n.append(rng_n)
        atr5m_n = sum(trs_n[-14:]) / max(1, min(14, len(trs_n)))
        if atr5m_n > 0:
            for bn in today_nifty[-6:]:
                rng_b = float(bn["h"]) - float(bn["l"])
                if rng_b >= (3.0 * atr5m_n) and rng_b > 0:
                    wick_b = max(float(bn["h"]) - max(float(bn["o"]), float(bn["c"])), min(float(bn["o"]), float(bn["c"])) - float(bn["l"]))
                    if (wick_b / rng_b) >= 0.60:
                        flash_freeze = True
                        break

    # Raw regime from current score
    if hard_cash or flash_freeze:
        raw_regime = "CASH_SHIELD"
    elif p_score >= 68 and not orb_megaphone:
        raw_regime = "TREND_FULL"
    elif p_score >= 42 or (spread_sec >= 2.0 and er_max >= 0.35):
        raw_regime = "SELECTIVE_ROTATION"
    else:
        raw_regime = "CASH_SHIELD"

    # Hysteresis on upgrades + 42 -> 52 2-bar exit deadband from CASH_SHIELD
    prev_reg = prev_gate.get("regime", "SELECTIVE_ROTATION")
    consec_up = int(prev_gate.get("consec_up", 0))
    order = {"CASH_SHIELD": 0, "SELECTIVE_ROTATION": 1, "TREND_FULL": 2}
    if hard_cash or flash_freeze:
        regime = "CASH_SHIELD"
        consec_up = 0
    elif order[raw_regime] > order.get(prev_reg, 0):
        if prev_reg == "CASH_SHIELD":
            if p_score >= 52 and (consec_up + 1) >= 2:
                regime = raw_regime
                consec_up = 0
            elif p_score >= 52:
                regime = "CASH_SHIELD"
                consec_up += 1
            else:
                regime = "CASH_SHIELD"
                consec_up = 0
        elif clock_min <= 580 or consec_up + 1 >= 2:
            regime = raw_regime
            consec_up = 0
        else:
            regime = prev_reg
            consec_up += 1
    else:
        regime = raw_regime
        consec_up = 0

    # Crash-day Nifty <= -2.5% blocks Longs only (never kills Shorts!)
    long_allowed = not hard_cash and regime != "CASH_SHIELD" and nifty_chg_pct > -2.5 and (long_p_score >= 42 or long_vix_penalty == 0)
    short_allowed = not hard_cash and regime != "CASH_SHIELD"

    if regime == "TREND_FULL":
        gross_risk, core_slots = 1050.0, 2
    elif regime == "SELECTIVE_ROTATION":
        gross_risk, core_slots = 900.0, 2
    else:
        gross_risk, core_slots = 0.0, 0

    return {
        "regime": regime,
        "p_score": p_score,
        "long_p_score": long_p_score,
        "gross_risk": gross_risk,
        "core_slots": core_slots,
        "er_max": round(er_max, 2),
        "b_sec": b_sec,
        "spread_sec": spread_sec,
        "nifty_chg_pct": round(nifty_chg_pct, 2),
        "vix": round(vix_val, 2),
        "vix_chg_pct": round(vix_chg_pct, 2),
        "orb_megaphone": orb_megaphone,
        "trap_reversal_trend": trap_reversal_trend,
        "vwap_crossings": vwap_crossings,
        "long_allowed": long_allowed,
        "short_allowed": short_allowed,
        "consec_up": consec_up,
    }


def evaluate_v21_engines(
    symbol: str,
    prim: Dict[str, Any],
    macro_decoupled: Dict[str, Any],
    sector_analysis: Dict[str, Any],
    gate_state: Dict[str, Any],
    thesis_card: Optional[Dict[str, Any]] = None,
    expiry_type: str = "NONE",
    is_fno: bool = True,
    sector: str = "MISC",
    industry: str = "GENERAL",
    mcap_cr: float = 50000.0,
    q_cutoff: float = 70.0,
    expiry_rvol_min: float = 2.5,
    eu_open_min: int = 810,
    allow_decoupled_uncarded: bool = False,
    v22_mode: bool = False,
    fix_official_rank: Optional[bool] = True,
    unstarve_q: Optional[bool] = False,
    unlock_top3_trend: Optional[bool] = False,
    unlock_e3_steady: Optional[bool] = False,
    enable_e2: bool = False,
    enable_e3: bool = False,
) -> Optional[Dict[str, Any]]:
    """
    Evaluates the 3 Core Intraday Engines & computes deterministic Q_Score (0..100).
    Supports independent toggles (defaulting to v22_mode when omitted) for strict OOS ablation.
    """
    use_off_rank = v22_mode if fix_official_rank is None else fix_official_rank
    use_unstarve = v22_mode if unstarve_q is None else unstarve_q
    use_top3 = v22_mode if unlock_top3_trend is None else unlock_top3_trend
    use_e3_steady = v22_mode if unlock_e3_steady is None else unlock_e3_steady

    regime = gate_state.get("regime", "CASH_SHIELD")
    if regime == "CASH_SHIELD":
        return None

    last = prim["last"]
    prev_c = prim["prev_closed"]
    minutes = int(last["minutesIst"])
    price = float(last["c"])

    # Hard entry cutoff: 09:20 IST (560) to 14:35 IST (875)
    if minutes < 560 or minutes > 875:
        return None
    if price < 150.0 or price > 15000.0:
        return None

    sec_rank = sector_analysis.get("ranks", {}).get(sector, 5)
    off_rank = sector_analysis.get("official_ranks", {}).get(sector, min(9, sec_rank))
    is_top2_long = sector in sector_analysis.get("top_long_2", set())
    is_top3_long = sector in sector_analysis.get("top_long_3", set())
    is_top2_short = sector in sector_analysis.get("top_short_2", set())
    is_top3_short = sector in sector_analysis.get("top_short_3", set())
    qual_long = is_top3_long if (use_top3 and regime == "TREND_FULL") else is_top2_long
    qual_short = is_top3_short if (use_top3 and regime == "TREND_FULL") else is_top2_short

    thesis_dir = (thesis_card or {}).get("bias", "NEUTRAL").upper()
    thesis_tier = (thesis_card or {}).get("tier", "NONE").upper()
    in_last_30 = minutes >= 885
    from .microstructure import detect_nse_band_wall
    from .risk_and_exits import nudge_odd_stop
    band = detect_nse_band_wall(prim["day_pct"], is_fno, in_last_30)

    candidates = []

    def try_add(direction: str, engine: str, sl_raw: float, wide_thesis: bool, bonus: int = 0, is_mean_rev: bool = False):
        if direction == "LONG":
            if not gate_state.get("long_allowed", True) or macro_decoupled.get("long_mult", 1.0) <= 0.0:
                return
            if mcap_cr < 5000.0:
                return
            if symbol in ("INDIGO", "ASIANPAINT", "BPCL", "IOC") and macro_decoupled.get("brent_chg", 0.0) >= 2.0:
                return
            if band["near_wall"] and not is_mean_rev and prim["day_pct"] > 0:
                return
        else:
            if not gate_state.get("short_allowed", True) or macro_decoupled.get("short_mult", 1.0) <= 0.0:
                return
            if mcap_cr < 10000.0:
                return
            if band["near_wall"] and not is_mean_rev and prim["day_pct"] < 0:
                return

        sl_dist = abs(price - sl_raw)
        atr_sl_floor = max(0.0085, min(0.0155, 0.45 * prim["daily_atr_pct"] / 100.0)) * price
        sl_dist = max(sl_dist, atr_sl_floor)
        max_sl_pct = 0.0220 if wide_thesis else 0.0185
        if sl_dist > price * max_sl_pct:
            return
        sl_px_raw = round(price - sl_dist, 2) if direction == "LONG" else round(price + sl_dist, 2)
        sl_px = nudge_odd_stop(sl_px_raw, direction)
        max_sl_abs = price * max_sl_pct + 1e-6
        min_sl_abs = price * 0.0085 - 1e-6
        if abs(price - sl_px) > max_sl_abs:
            sl_alt = nudge_odd_stop(sl_px_raw, "SHORT" if direction == "LONG" else "LONG")
            alt_dist = abs(price - sl_alt)
            sl_px = sl_alt if (min_sl_abs <= alt_dist <= max_sl_abs) else sl_px_raw
        sl_dist = abs(price - sl_px)
        sl_pct = (sl_dist / price) * 100.0

        # Remaining Daily ATR Room Guard for trend continuations
        room_cap_pct = 1.25 * prim["daily_atr_pct"]
        used_in_dir = prim["day_pct"] if direction == "LONG" else -prim["day_pct"]
        rem_atr_pct = room_cap_pct - max(0.0, used_in_dir)
        if not is_mean_rev:
            if rem_atr_pct < max(0.85, 1.0 * sl_pct):
                return

        n_chg = gate_state.get("nifty_chg_pct", 0.0)
        # Expiry midday friction/pin protection
        if expiry_type in ("MONTHLY_EXPIRY", "NIFTY_WEEKLY") and 615 <= minutes <= 810 and prim["rvol_tod"] < expiry_rvol_min:
            return

        if engine == "E1_OVERGAP_EXHAUSTION":
            # Dedicated contrarian reversal Q_Score (Part 1 #6 + Part 2C #1: no double bonus!)
            pts_gap = 20.0 + 12.0 * _clamp((prim["gap_z"] - 1.65) / 1.15, 0.0, 1.0)
            pts_wick = (
                16.0 * _clamp((prim["upper_wick_pct"] - 0.20) / 0.30, 0.0, 1.0)
                + 14.0 * _clamp((-prim["clv_last"] - 0.15) / 0.40, 0.0, 1.0)
            )
            pts_rvol = 12.0 + 8.0 * _clamp((prim["rvol_tod"] - 1.80) / 1.20, 0.0, 1.0)
            pts_ofi = 12.0 * _clamp((-prim["ofi15"]) / 0.30, 0.0, 1.0)
            pts_mkt = 6.0 if n_chg <= 0.25 else 4.0
            q_final = round(_clamp(pts_gap + pts_wick + pts_rvol + pts_ofi + pts_mkt, 0.0, 100.0), 1)
        else:
            # Compute smooth piecewise-linear Q_Score (0..100) — eliminates step cliffs & card starvation!
            q = 0.0
            # 1. Official-9 Sector Strength (0..25): prevents non-index baskets from docking ranks
            if use_off_rank:
                rank_eff = off_rank if direction == "LONG" else (10 - off_rank)
            else:
                n_sec = max(9, len(sector_analysis.get("ranks", {})))
                rank_eff = sec_rank if direction == "LONG" else (n_sec + 1 - sec_rank)
            q += {1: 25.0, 2: 21.0, 3: 15.0 if use_unstarve else 14.0, 4: 9.0 if use_unstarve else 8.0}.get(rank_eff, 4.0)

            # 2. Ext-Gated RVOL_ToD (0..24 in unstarve / 0..22 legacy)
            rvol = prim["rvol_tod"]
            rvol_span = 16.0 if use_unstarve else 14.0
            rvol_cap = 24.0 if use_unstarve else 22.0
            if rvol <= 3.50 or is_mean_rev or abs(prim["ext_atr"]) <= 0.80:
                q += 8.0 + rvol_span * _clamp((rvol - 1.20) / 1.30, 0.0, 1.0)
            else:
                q += max(12.0, rvol_cap - (rvol - 3.50) * 4.0)

            # 3. Piecewise-Linear OFI15 & Candle CLV (0..19 in unstarve / 0..17 legacy)
            ofi_dir = prim["ofi15"] if direction == "LONG" else -prim["ofi15"]
            clv_dir = prim["clv_last"] if direction == "LONG" else -prim["clv_last"]
            q += (10.0 if use_unstarve else 9.0) * _clamp((ofi_dir + 0.10) / 0.35, 0.0, 1.0)
            q += (9.0 if use_unstarve else 8.0) * _clamp((clv_dir + 0.10) / 0.50, 0.0, 1.0)

            # 4. Continuous Wilder ADX + VWAP/POC confluence + Nifty alignment (0..22 in unstarve / 0..20 legacy)
            adx = prim["wilder_adx"]
            q += (9.0 if use_unstarve else 8.0) * _clamp((adx - 14.0) / 10.0, 0.0, 1.0)
            vwap_aligned = (price >= prim["vwap"] and price >= prim["poc"]) if direction == "LONG" else (price <= prim["vwap"] and price <= prim["poc"])
            if vwap_aligned or is_mean_rev:
                q += 7.0
            elif (price >= prim["vwap"]) == (direction == "LONG"):
                q += 4.0
            n_dir = n_chg if direction == "LONG" else -n_chg
            q += (6.0 if use_unstarve else 5.0) * _clamp(n_dir / 0.45, 0.0, 1.0)

            # 5. Room / Extension + Thesis Card boost
            if thesis_dir == ("BULLISH" if direction == "LONG" else "BEARISH"):
                if use_unstarve:
                    q += 8.0 if thesis_tier in ("TIER_1_EVENT", "MANUAL_OVERRIDE") else 5.0
                else:
                    q += 10.0 if thesis_tier in ("TIER_1_EVENT", "MANUAL_OVERRIDE") else 6.0
            if not is_mean_rev:
                q += min(10.0 if use_unstarve else 6.0, rem_atr_pct * (3.0 if use_unstarve else 2.0))
                q -= min(12.0, abs(prim["ext_atr"]) * 4.0)
            else:
                q += (10.0 if use_unstarve else 6.0)

            # Strict Top-2 / Bottom-2 focus in SELECTIVE_ROTATION
            if regime == "SELECTIVE_ROTATION" and not is_mean_rev:
                in_focus = is_top2_long if direction == "LONG" else is_top2_short
                if not in_focus and rvol < 2.2:
                    return

            q_final = round(_clamp(q + bonus, 0, 100), 1)

        if q_final < q_cutoff:
            return

        macro_mult = macro_decoupled["long_mult"] if direction == "LONG" else macro_decoupled["short_mult"]
        if sector == "IT" and abs(macro_decoupled["nq_chg"]) >= 0.8:
            if (direction == "LONG" and macro_decoupled["nq_chg"] > 0) or (direction == "SHORT" and macro_decoupled["nq_chg"] < 0):
                macro_mult = max(macro_mult, 1.0)
        if sector == "ENERGY" and macro_decoupled["brent_chg"] >= 2.0 and symbol in ("ONGC", "GAIL"):
            if direction == "LONG":
                macro_mult = 1.0

        candidates.append({
            "symbol": symbol,
            "sector": sector,
            "industry": industry,
            "mcap_cr": mcap_cr,
            "is_fno": is_fno,
            "direction": direction,
            "engine": engine,
            "entry_ref": price,
            "sl_px": sl_px,
            "sl_pct": round(sl_pct, 2),
            "wide_thesis": wide_thesis,
            "is_mean_rev": is_mean_rev,
            "q_score": q_final,
            "macro_mult": macro_mult,
            "sec_rank": sec_rank,
            "rem_atr_pct": round(rem_atr_pct, 2),
            "rvol_tod": prim["rvol_tod"],
            "ofi15": round(prim["ofi15"], 2),
            "wilder_adx": prim["wilder_adx"],
            "gap_z": prim["gap_z"],
            "day_pct": prim["day_pct"],
            "atr5m": prim["atr5m"],
            "prev_close_day": prim["prev_close"],
        })

    n_chg = gate_state.get("nifty_chg_pct", 0.0)

    # =========================================================================
    # ENGINE 1: E1_OPEN_STRUCTURE (09:40 - 10:30 IST calibrated window)
    # =========================================================================
    if 565 <= minutes <= 630:
        atr5m = prim["atr5m"]
        # A. Catalyst-Backed Flush Dip Reclaim (plus optional Walk-Forward Decoupled Absorption test)
        has_bull_catalyst = thesis_dir == "BULLISH" and thesis_tier in ("TIER_1_EVENT", "MANUAL_OVERRIDE")
        decoupled_rank1 = (
            allow_decoupled_uncarded
            and macro_decoupled.get("m_domestic", 0.0) >= 0.45
            and macro_decoupled.get("m_external", 0.0) <= -0.35
            and sec_rank == 1
        )
        if (has_bull_catalyst or decoupled_rank1) and is_top3_long and -1.20 <= prim["gap_z"] <= 1.05 and prim["rvol_tod"] >= 1.45:
            bull_reclaim = last["c"] > last["o"] and (prim["lower_wick_pct"] >= 0.28 or prim["clv_last"] >= 0.25)
            if bull_reclaim and last["l"] <= max(prim["or15_l"] * 1.002, prim["vwap"] + 0.35 * atr5m):
                sl_wide = min(last["l"], prev_c["l"]) - 0.40 * atr5m
                try_add("LONG", "E1_SCALPER_FLUSH_DIP", sl_wide, wide_thesis=True, bonus=5, is_mean_rev=True)

        # B. Extreme Over-Gap Exhaustion Short (Gap_Z >= +1.65 & RVOL >= 1.8; F&O cooling wall protected)
        if prim["gap_z"] >= 1.65 and prim["rvol_tod"] >= 1.80 and n_chg <= 0.85 and not (is_fno and 9.4 <= prim["day_pct"] <= 10.2):
            bear_reject = last["c"] < last["o"] and (prim["upper_wick_pct"] >= 0.28 or prim["clv_last"] <= -0.25)
            if bear_reject and last["c"] < max(prim["or15_h"], prim["day_hi"]) * 0.998:
                sl_wide = max(last["h"], prim["day_hi"]) + 0.30 * atr5m
                try_add("SHORT", "E1_OVERGAP_EXHAUSTION", sl_wide, wide_thesis=True, bonus=0, is_mean_rev=True)

        # C. Contract-Synced v24.0 Post-Open Drive (09:40 - 10:30, CLV >= 0.35, wick <= 0.30, ext <= 1.25, openMove <= 0.55*ATR)
        if minutes >= 580 and prim["rvol_tod"] >= 1.65:
            open_move_atr = (abs(price - prim["day_open"]) / max(1e-6, price * prim["daily_atr_pct"] / 100.0))
            if open_move_atr <= 0.55:
                if qual_long and n_chg >= 0.15 and price > prim["or15_h"] and price > prim["vwap"] and prim["clv_last"] >= 0.35 and prim["upper_wick_pct"] <= 0.30 and prim["ext_atr"] <= 1.25:
                    struct_sl_l = min(prim["or15_l"], last["l"]) - 0.25 * atr5m
                    d_l = max(0.0085 * price, min(0.0185 * price, price - struct_sl_l))
                    try_add("LONG", "E1_ORB_DRIVE", price - d_l, wide_thesis=False)
                if qual_short and n_chg <= -0.15 and price < prim["or15_l"] and price < prim["vwap"] and prim["clv_last"] <= -0.35 and prim["lower_wick_pct"] <= 0.30 and prim["ext_atr"] >= -1.25:
                    struct_sl_s = max(prim["or15_h"], last["h"]) + 0.25 * atr5m
                    d_s = max(0.0085 * price, min(0.0185 * price, struct_sl_s - price))
                    try_add("SHORT", "E1_ORB_DRIVE", price + d_s, wide_thesis=False)

    # =========================================================================
    # ENGINE 2: E2_VWAP_RELOAD_SYMPATHY (Disabled by default in v24.1: PF 0.28)
    # =========================================================================
    if enable_e2 and 615 <= minutes <= 815:
        is_lull = 705 <= minutes < 780
        e2_adx = 23.0 if is_lull else 21.0
        e2_rvol = 1.65 if is_lull else 1.45
        if prim["wilder_adx"] >= e2_adx and prim["rvol_tod"] >= e2_rvol:
            if qual_long and n_chg >= 0.15 and prim["day_pct"] >= 1.10 and -0.45 <= prim["ext_atr"] <= 0.45:
                if prim["clv_last"] >= 0.35 and last["c"] > last["o"]:
                    sl_atr = price - max(0.0085, min(0.0185, 0.45 * prim["daily_atr_pct"] / 100.0)) * price
                    try_add("LONG", "E2_VWAP_RELOAD", sl_atr, wide_thesis=False)
            if qual_short and n_chg <= -0.15 and prim["day_pct"] <= -1.10 and -0.45 <= prim["ext_atr"] <= 0.45:
                if prim["clv_last"] <= -0.35 and last["c"] < last["o"]:
                    sl_atr = price + max(0.0085, min(0.0185, 0.45 * prim["daily_atr_pct"] / 100.0)) * price
                    try_add("SHORT", "E2_VWAP_RELOAD", sl_atr, wide_thesis=False)

    # =========================================================================
    # ENGINE 3: E3_FIRST30M_FINAL_MOMENTUM (Disabled by default in v24.1: 0 triggers)
    # =========================================================================
    pm_start = max(765, eu_open_min - 30)
    if enable_e3 and pm_start <= minutes <= 870:
        coil_ratio = 0.65 if (minutes >= 825 and expiry_type != "NONE") else 0.50
        tight_midday = prim["midday_range"] > 0 and prim["midday_range"] <= coil_ratio * prim["morning_range"]
        r30 = prim.get("r1_first30_pct", 0.0)
        steady_trend = use_e3_steady and regime == "TREND_FULL" and prim["wilder_adx"] >= 22.0 and abs(r30) >= 0.45
        if (tight_midday or steady_trend) and prim["rvol_tod"] >= 1.55 and prim["wilder_adx"] >= 20.0:
            if qual_long and n_chg >= 0.15 and price > max(prim["midday_h"], prim["vwap"]) and prim["clv_last"] >= 0.35 and prim["ext_atr"] <= 1.35:
                sl_atr = price - max(0.0085, min(0.0185, 0.45 * prim["daily_atr_pct"] / 100.0)) * price
                try_add("LONG", "E3_PM_MOMENTUM", sl_atr, wide_thesis=False, bonus=(9 if r30 >= 0.60 else 4))
            if qual_short and n_chg <= -0.15 and price < min(prim["midday_l"], prim["vwap"]) and prim["clv_last"] <= -0.35 and prim["ext_atr"] >= -1.35:
                sl_atr = price + max(0.0085, min(0.0185, 0.45 * prim["daily_atr_pct"] / 100.0)) * price
                try_add("SHORT", "E3_PM_MOMENTUM", sl_atr, wide_thesis=False, bonus=(9 if r30 <= -0.60 else 4))

    if not candidates:
        return None
    candidates.sort(key=lambda c: c["q_score"], reverse=True)
    return candidates[0]
