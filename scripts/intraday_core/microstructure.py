"""
Closed-5m Intraday Microstructure Primitives & Symbolic Tape Formatter.
Eliminates lookahead, fixes RVOL morning distortion, computes real Wilder ADX,
models NSE F&O 10% dynamic flex walls vs 20% Non-F&O bands, and converts raw
numeric arrays into FinTradeBench-safe Symbolic Tape Language.
"""

from typing import Dict, List, Any, Optional
import math


def compute_daily_atr_pct(daily_bars: List[Dict[str, float]], period: int = 14) -> float:
    if not daily_bars or len(daily_bars) < 2:
        return 2.5
    trs = []
    for i in range(1, len(daily_bars)):
        b = daily_bars[i]
        pc = daily_bars[i - 1]["c"]
        trs.append(max(b["h"] - b["l"], abs(b["h"] - pc), abs(b["l"] - pc)))
    win = trs[-period:]
    atr = sum(win) / max(1, len(win))
    last_c = daily_bars[-1]["c"]
    return round((atr / last_c) * 100.0, 2) if last_c > 0 else 2.5


def compute_wilder_adx(bars: List[Dict[str, float]], period: int = 14) -> float:
    """True 14-period Wilder-smoothed ADX skipping overnight inter-session gaps."""
    if not bars or len(bars) < period * 2:
        return 20.0
    trs, pdms, mdms = [], [], []
    for i in range(1, len(bars)):
        cur, prev = bars[i], bars[i - 1]
        is_new_day = cur.get("dateStr") and prev.get("dateStr") and cur["dateStr"] != prev["dateStr"]
        if is_new_day:
            # Do not inject overnight gap spikes into intraday Wilder DM/TR
            pdms.append(0.0)
            mdms.append(0.0)
            trs.append(max(cur["h"] - cur["l"], 1e-6))
            continue
        up = cur["h"] - prev["h"]
        dn = prev["l"] - cur["l"]
        pdms.append(up if (up > dn and up > 0) else 0.0)
        mdms.append(dn if (dn > up and dn > 0) else 0.0)
        trs.append(max(cur["h"] - cur["l"], abs(cur["h"] - prev["c"]), abs(cur["l"] - prev["c"])))

    sm_tr = sum(trs[:period])
    sm_p = sum(pdms[:period])
    sm_m = sum(mdms[:period])
    dx_list = []
    for i in range(period, len(trs)):
        sm_tr = sm_tr - (sm_tr / period) + trs[i]
        sm_p = sm_p - (sm_p / period) + pdms[i]
        sm_m = sm_m - (sm_m / period) + mdms[i]
        if sm_tr <= 0:
            dx_list.append(0.0)
            continue
        pdi = 100.0 * (sm_p / sm_tr)
        mdi = 100.0 * (sm_m / sm_tr)
        dx_list.append((100.0 * abs(pdi - mdi) / (pdi + mdi)) if (pdi + mdi) > 0 else 0.0)

    if not dx_list:
        return 20.0
    if len(dx_list) < period:
        return round(sum(dx_list) / len(dx_list), 2)
    adx = sum(dx_list[:period]) / period
    for d in dx_list[period:]:
        adx = ((adx * (period - 1)) + d) / period
    return round(adx, 2)


def compute_time_of_day_rvol(
    today_bars: List[Dict[str, Any]],
    prev_bars: List[Dict[str, Any]],
    minutes_ist: int,
) -> float:
    """
    Time-of-day normalized RVOL:
    - Before 10:15 IST (< 615): compares latest closed bar volume against yesterday's 09:15-10:15 bars
      matching similar morning time window (avoids 14:00 sleepy bar denominator bias).
    - After 10:15 IST (>= 615): compares against today's rolling median excluding first 3 opening bars.
    """
    if not today_bars:
        return 1.0
    last_v = max(0.0, float(today_bars[-1]["v"]))
    if minutes_ist < 615:
        ref = [
            float(b["v"])
            for b in prev_bars
            if 555 <= b["minutesIst"] <= 615 and abs(b["minutesIst"] - minutes_ist) <= 15 and b["v"] > 0
        ]
        if not ref:
            ref = [float(b["v"]) for b in prev_bars if 555 <= b["minutesIst"] <= 615 and b["v"] > 0]
    else:
        mid_bars = today_bars[3:-1]
        ref = [float(b["v"]) for b in mid_bars if b["v"] > 0]
        if len(ref) < 5:
            ref = [float(b["v"]) for b in prev_bars if 615 <= b["minutesIst"] <= 870 and b["v"] > 0]

    if not ref:
        return 1.0
    ref_sorted = sorted(ref)
    med = ref_sorted[len(ref_sorted) // 2]
    return round(last_v / max(1.0, med), 2)


def compute_12bin_poc(today_bars: List[Dict[str, Any]], day_lo: float, day_hi: float) -> float:
    if not today_bars or day_hi <= day_lo:
        return today_bars[-1]["c"] if today_bars else 0.0
    bins = [0.0] * 12
    step = (day_hi - day_lo) / 12.0
    for b in today_bars:
        b0 = max(0, min(11, int((b["l"] - day_lo) / step)))
        b1 = max(0, min(11, int((b["h"] - day_lo) / step)))
        span = max(1, b1 - b0 + 1)
        share = max(1.0, float(b["v"])) / span
        for k in range(b0, b1 + 1):
            bins[k] += share
    best = max(range(12), key=lambda k: bins[k])
    return day_lo + (best + 0.5) * step


def compute_5m_primitives(
    closed_bars: List[Dict[str, Any]],
    date_str: str,
    prev_close_meta: float,
    daily_atr_pct: float = 2.5,
    eu_open_min: int = 810,
) -> Optional[Dict[str, Any]]:
    today_bars = [b for b in closed_bars if b["dateStr"] == date_str]
    all_prev_bars = [b for b in closed_bars if b["dateStr"] != date_str]
    if len(today_bars) < 2:
        return None

    # Scope PDH/PDL/prev_close strictly to the single most recent prior trading day (safe for 5d range warmup!)
    latest_prev_date = all_prev_bars[-1]["dateStr"] if all_prev_bars else None
    prev_bars = [b for b in all_prev_bars if b["dateStr"] == latest_prev_date] if latest_prev_date else []

    prev_close = prev_bars[-1]["c"] if prev_bars else (prev_close_meta or today_bars[0]["o"])
    pdh = max((b["h"] for b in prev_bars), default=today_bars[0]["o"] * 1.01)
    pdl = min((b["l"] for b in prev_bars), default=today_bars[0]["o"] * 0.99)

    cum_pv, cum_v = 0.0, 0.0
    day_hi, day_lo = -math.inf, math.inf
    or15_h, or15_l, c0930 = -math.inf, math.inf, today_bars[0]["c"]
    or30_h, or30_l = -math.inf, math.inf
    morning_h, morning_l = -math.inf, math.inf
    midday_h, midday_l = -math.inf, math.inf
    tps = []

    for b in today_bars:
        tp = (b["h"] + b["l"] + b["c"]) / 3.0
        wv = max(1.0, float(b["v"]))
        cum_pv += tp * wv
        cum_v += wv
        day_hi = max(day_hi, b["h"])
        day_lo = min(day_lo, b["l"])
        tps.append((tp, wv))

        m = b["minutesIst"]
        if 555 <= m < 570:
            or15_h = max(or15_h, b["h"])
            or15_l = min(or15_l, b["l"])
            c0930 = b["c"]
        if 555 <= m < 585:
            or30_h = max(or30_h, b["h"])
            or30_l = min(or30_l, b["l"])
        if 555 <= m < 630:
            morning_h = max(morning_h, b["h"])
            morning_l = min(morning_l, b["l"])
        if 630 <= m < eu_open_min:
            midday_h = max(midday_h, b["h"])
            midday_l = min(midday_l, b["l"])

    vwap = cum_pv / cum_v if cum_v > 0 else today_bars[-1]["c"]
    var_num = sum(v * ((tp - vwap) ** 2) for tp, v in tps)
    sigma = math.sqrt(var_num / max(1.0, cum_v))

    last = today_bars[-1]
    prev_closed = today_bars[-2] if len(today_bars) >= 2 else last
    z_vwap = (last["c"] - vwap) / max(sigma, 0.001 * last["c"])

    # Compute rolling ATR(14) 5m skipping overnight inter-session gap TRs
    trs = []
    for i in range(1, len(closed_bars)):
        b, pc_bar = closed_bars[i], closed_bars[i - 1]
        if b.get("dateStr") != pc_bar.get("dateStr"):
            trs.append(max(b["h"] - b["l"], 1e-6))
        else:
            pc = pc_bar["c"]
            trs.append(max(b["h"] - b["l"], abs(b["h"] - pc), abs(b["l"] - pc)))
    atr5m = max(last["c"] * 0.002, sum(trs[-14:]) / max(1, len(trs[-14:]))) if trs else last["c"] * 0.004

    ofi_win = today_bars[-15:]
    ofi_num, ofi_den = 0.0, 0.0
    for b in ofi_win:
        clv = (2.0 * b["c"] - b["h"] - b["l"]) / max(b["h"] - b["l"], 1e-6)
        w = max(1.0, float(b["v"]))
        ofi_num += clv * w
        ofi_den += w
    ofi15 = ofi_num / ofi_den if ofi_den > 0 else 0.0

    # Last 5-bar thrust OFI for Exit Interrupt X1 (strictly today's bars)
    ofi5_num, ofi5_den = 0.0, 0.0
    for b in today_bars[-5:]:
        clv = (2.0 * b["c"] - b["h"] - b["l"]) / max(b["h"] - b["l"], 1e-6)
        w = max(1.0, float(b["v"]))
        ofi5_num += clv * w
        ofi5_den += w
    ofi5 = ofi5_num / ofi5_den if ofi5_den > 0 else 0.0

    rvol_tod = compute_time_of_day_rvol(today_bars, prev_bars, last["minutesIst"])
    poc = compute_12bin_poc(today_bars, day_lo, day_hi)
    wilder_adx = compute_wilder_adx(closed_bars, 14)

    gap_pct = ((today_bars[0]["o"] - prev_close) / prev_close) * 100.0 if prev_close > 0 else 0.0
    day_pct = ((last["c"] - prev_close) / prev_close) * 100.0 if prev_close > 0 else 0.0
    eff_atr_pct = daily_atr_pct if daily_atr_pct > 0 else 2.5
    gap_z = gap_pct / eff_atr_pct
    atr_used_pct = (abs(day_pct) / eff_atr_pct) * 100.0

    rng = max(last["h"] - last["l"], 1e-6)
    clv_last = (2.0 * last["c"] - last["h"] - last["l"]) / rng
    lower_wick = (min(last["o"], last["c"]) - last["l"]) / rng
    upper_wick = (last["h"] - max(last["o"], last["c"])) / rng

    # Gao-Han First 30m return (09:15-09:45) and 13:15-13:45 penultimate momentum check
    b0945 = [b for b in today_bars if b["minutesIst"] < 585]
    r1_first30_pct = ((b0945[-1]["c"] - today_bars[0]["o"]) / today_bars[0]["o"]) * 100.0 if b0945 else 0.0

    return {
        "today_bars": today_bars,
        "last": last,
        "prev_closed": prev_closed,
        "day_open": today_bars[0]["o"],
        "prev_close": prev_close,
        "gap_pct": round(gap_pct, 2),
        "gap_z": round(gap_z, 2),
        "day_pct": round(day_pct, 2),
        "daily_atr_pct": eff_atr_pct,
        "atr_used_pct": round(atr_used_pct, 1),
        "pdh": pdh,
        "pdl": pdl,
        "or15_h": or15_h if or15_h > -math.inf else today_bars[0]["h"],
        "or15_l": or15_l if or15_l < math.inf else today_bars[0]["l"],
        "c0930": c0930,
        "or30_h": or30_h if or30_h > -math.inf else today_bars[0]["h"],
        "or30_l": or30_l if or30_l < math.inf else today_bars[0]["l"],
        "morning_range": max(1e-6, morning_h - morning_l) if morning_h > -math.inf else 0.0,
        "midday_h": midday_h if midday_h > -math.inf else last["h"],
        "midday_l": midday_l if midday_l < math.inf else last["l"],
        "midday_range": (midday_h - midday_l) if midday_h > -math.inf else math.inf,
        "vwap": vwap,
        "z_vwap": z_vwap,
        "ext_atr": (last["c"] - vwap) / atr5m,
        "rvol_tod": rvol_tod,
        "ofi15": ofi15,
        "ofi5": ofi5,
        "poc": poc,
        "atr5m": atr5m,
        "wilder_adx": wilder_adx,
        "clv_last": clv_last,
        "lower_wick_pct": lower_wick,
        "upper_wick_pct": upper_wick,
        "r1_first30_pct": round(r1_first30_pct, 2),
        "day_hi": day_hi,
        "day_lo": day_lo,
    }


def detect_nse_band_wall(day_pct: float, is_fno: bool, in_last_30_mins: bool = False) -> Dict[str, Any]:
    """
    NSE F&O Dynamic Price Band vs Non-F&O Fixed Cash Band detector (Apr 2026 Circular).
    - F&O: +-10% starting operating range (flexes +5% after cooling-off, then +3%, +2% up to 20%).
    - Non-F&O Cash: fixed up to 20% circuit band.
    """
    abs_chg = abs(day_pct)
    if is_fno:
        if abs_chg < 10.2:
            wall = 10.0
        elif abs_chg < 15.2:
            wall = 15.0
        elif abs_chg < 18.2:
            wall = 18.0
        else:
            wall = 20.0
        warn_thresh = wall - 0.60
        dist_to_wall = round(wall - abs_chg, 2)
        near_wall = abs_chg >= warn_thresh
        cool_mins = 5 if in_last_30_mins else 15
        return {"band_pct": wall, "near_wall": near_wall, "dist_to_wall_pct": dist_to_wall, "cool_mins": cool_mins}
    wall = 20.0
    dist_to_wall = round(wall - abs_chg, 2)
    return {"band_pct": wall, "near_wall": abs_chg >= 17.5, "dist_to_wall_pct": dist_to_wall, "cool_mins": 0}


def build_symbolic_tape_packet(
    prim: Dict[str, Any], sector_rank: int, is_fno: bool, anon_id: str = "ASSET_X", total_secs: int = 9
) -> str:
    """
    FinTradeBench & arXiv:2611.22177 fix:
    Never sends raw OHLCV number tables or real ticker names into P1/P2/P3.
    Encodes price action into compact Symbolic Tape Language.
    """
    recent5 = prim["today_bars"][-5:]
    bar_tokens = []
    for b in recent5:
        rng = max(b["h"] - b["l"], 1e-6)
        clv = (2.0 * b["c"] - b["h"] - b["l"]) / rng
        dir_ch = "G" if b["c"] >= b["o"] else "R"
        body_pct = round(abs(b["c"] - b["o"]) / rng * 100)
        bar_tokens.append(f"{dir_ch}(body={body_pct}%,clv={clv:+.2f})")

    vwap_side = "ABOVE_VWAP" if prim["last"]["c"] >= prim["vwap"] else "BELOW_VWAP"
    poc_side = "ABOVE_POC" if prim["last"]["c"] >= prim["poc"] else "BELOW_POC"
    band_info = detect_nse_band_wall(prim["day_pct"], is_fno)
    return (
        f"{anon_id} | F&O={'YES' if is_fno else 'NO'} | SecRank={sector_rank}/{total_secs} | "
        f"GapZ={prim['gap_z']:+.2f} | RVOL_ToD={prim['rvol_tod']:.2f}x | OFI15={prim['ofi15']:+.2f} | "
        f"ADX14={prim['wilder_adx']:.1f} | {vwap_side}({prim['ext_atr']:+.2f} ATR) | {poc_side} | "
        f"DailyATR_Used={prim['atr_used_pct']:.0f}% | BandWallDist={band_info['dist_to_wall_pct']:.1f}% | "
        f"Tape5m=[{' -> '.join(bar_tokens)}]"
    )
