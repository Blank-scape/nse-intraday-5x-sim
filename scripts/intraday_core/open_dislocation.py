"""
`v25.0-OPEN-DISLOCATION` — Pure Deterministic Mid/Smallcap Open-Dislocation Module.

Completely decoupled from frozen `v24.2` (`config/strategy_contract.json`).
Reads `config/v25_open_dislocation_contract.json` and exposes:
  - `load_v25_contract()`
  - `compute_t1_midsmall_state()`
  - `rank_preopen_dislocation_candidates()`
  - `size_open_dislocation_ticket()`
  - `evaluate_open_dislocation_exit()`
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import numpy as np
import pandas as pd

from .execution_model import estimate_adv_tiered_exec_cost
from .risk_and_exits import nudge_odd_stop
from .zerodha_friction import ZerodhaMisFriction

ROOT_DIR = Path(__file__).resolve().parents[2]
V25_CONTRACT_PATH = ROOT_DIR / "config" / "v25_open_dislocation_contract.json"


def load_v25_contract(path: Path = V25_CONTRACT_PATH) -> Dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def build_causal_pre0908_blackout_set(
    filings_df: pd.DataFrame,
    trading_dates: List[str],
    contract: Optional[Dict[str, Any]] = None,
    direction: Optional[str] = None,
) -> Set[Tuple[str, str]]:
    """
    Build strictly causal `(symbol, target_date_str)` blackout pairs from NSE filings.
    Only filings in `excluded_categories` released strictly before `T 09:08:00 IST`
    affect `T`; filings at or after `09:08:00 IST` shift to the next trading day `T+1`.
    When `direction` is `"LONG"` or `"SHORT"`, honors `excluded_categories_long` /
    `excluded_categories_short` (v25.1: EARNINGS exempted on Longs).
    """
    cfg = contract or load_v25_contract()
    blk_cfg = cfg.get("filing_blackout") or {}
    if not blk_cfg.get("enabled", True) or filings_df is None or filings_df.empty or not trading_dates:
        return set()

    if direction and str(direction).upper() == "LONG" and blk_cfg.get("excluded_categories_long"):
        excl_cats = set(blk_cfg["excluded_categories_long"])
    elif direction and str(direction).upper() == "SHORT" and blk_cfg.get("excluded_categories_short"):
        excl_cats = set(blk_cfg["excluded_categories_short"])
    else:
        excl_cats = set(blk_cfg.get("excluded_categories") or ["REGULATORY_SHOCK", "BLOCK_OVERHANG", "GUIDANCE_CUT", "EARNINGS"])
    t_sorted = sorted(set(trading_dates))
    t_arr = np.array(t_sorted)
    out: Set[Tuple[str, str]] = set()

    for r in filings_df.itertuples(index=False):
        cat = str(getattr(r, "catalyst_type", ""))
        if cat not in excl_cats:
            continue
        ts_s = str(getattr(r, "an_dt", "")).strip()
        try:
            dt = datetime.strptime(ts_s, "%d-%b-%Y %H:%M:%S")
        except Exception:
            try:
                dt = datetime.strptime(ts_s[:11], "%d-%b-%Y")
            except Exception:
                continue
        d_s = dt.strftime("%Y-%m-%d")
        idx = int(np.searchsorted(t_arr, d_s, side="left"))
        if idx >= len(t_sorted):
            continue
        hhmm = dt.hour * 100 + dt.minute
        if t_sorted[idx] == d_s:
            if hhmm < 908:
                target_d = t_sorted[idx]
            else:
                if idx + 1 >= len(t_sorted):
                    continue
                target_d = t_sorted[idx + 1]
        else:
            target_d = t_sorted[idx]
        out.add((str(getattr(r, "symbol", "")).upper(), target_d))
    return out


def compute_t1_midsmall_state(
    ms_daily_df: pd.DataFrame,
    as_of_date: str,
    mis_map: Optional[Dict[str, Any]] = None,
    fno_ban_set: Optional[Set[str]] = None,
    contract: Optional[Dict[str, Any]] = None,
) -> Dict[str, Dict[str, Any]]:
    """
    Compute strictly causal T-1 state (`date_str < as_of_date`) per Mid/Smallcap symbol.
    Never reads any bar from `as_of_date` or later.
    """
    cfg = contract or load_v25_contract()
    u_cfg = cfg["universe"]
    ban_u = {str(s).upper() for s in (fno_ban_set or set())}

    hist = ms_daily_df[ms_daily_df["date_str"] < str(as_of_date)].copy()
    if hist.empty:
        return {}
    if "Corp_Action_Cliff" in hist.columns and u_cfg.get("exclude_corp_action_cliff", True):
        hist = hist[~hist["Corp_Action_Cliff"].fillna(False)]
    hist = hist.sort_values(["symbol", "date_str"])

    out: Dict[str, Dict[str, Any]] = {}
    adv_min = float(u_cfg["adv_min_inr"])
    adv_max = float(u_cfg["adv_max_inr"])
    atr_min = float(u_cfg["daily_atr_min_pct"])
    atr_max = float(u_cfg["daily_atr_max_pct"])
    min_mis = float(u_cfg["min_zerodha_mis_leverage"])

    for sym, grp in hist.groupby("symbol"):
        sym_u = str(sym).upper()
        if u_cfg.get("exclude_fno_ban", True) and sym_u in ban_u:
            continue
        if len(grp) < 20:
            continue
        closes = grp["Close"].astype(float).to_numpy()
        prev_c = float(closes[-1])
        if prev_c <= 0:
            continue
        sma50 = float(np.mean(closes[-50:])) if len(closes) >= 20 else prev_c
        ret_5d = ((closes[-1] / closes[-6]) - 1.0) * 100.0 if len(closes) >= 6 and closes[-6] > 0 else 0.0
        last = grp.iloc[-1]
        adv = float(last["ADV20_INR"]) if pd.notna(last.get("ADV20_INR")) else 0.0
        atr = float(last["ATR14_Pct"]) if pd.notna(last.get("ATR14_Pct")) else 0.0
        if not (adv_min <= adv <= adv_max) or not (atr_min <= atr <= atr_max):
            continue
        row_mis = float(last["mis_leverage"]) if pd.notna(last.get("mis_leverage")) else 5.0
        mis_lev = float(((mis_map or {}).get(sym_u) or {}).get("mis_multiplier", row_mis))
        if mis_lev < min_mis:
            continue
        out[sym_u] = {
            "symbol": sym_u,
            "sector": str(last.get("sector", "MISC")),
            "t1_date": str(last["date_str"]),
            "prev_close": prev_c,
            "sma50_t1": round(sma50, 2),
            "above_50dma": bool(prev_c > sma50),
            "ret_5d_pct": round(ret_5d, 2),
            "adv_inr": adv,
            "atr14_pct": round(atr, 2),
            "mis_leverage": mis_lev,
        }
    return out


def rank_preopen_dislocation_candidates(
    t1_state: Dict[str, Dict[str, Any]],
    iep_prices: Dict[str, float],
    nifty_iep_gap_pct: float,
    date_str: str,
    blackout_set: Optional[Set[Tuple[str, str]]] = None,
    blackout_long_set: Optional[Set[Tuple[str, str]]] = None,
    blackout_short_set: Optional[Set[Tuple[str, str]]] = None,
    fno_ban_set: Optional[Set[str]] = None,
    contract: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """
    Rank pre-open (`09:08–09:12 IST`) dislocation candidates strictly causally
    using ONLY T-1 state, stock IEP, Nifty 50 IEP gap, F&O ban list, and `< 09:08` filings.
    """
    cfg = contract or load_v25_contract()
    u_cfg = cfg["universe"]
    l_cfg = cfg["sleeves"]["long_gap_dn"]
    s_cfg = cfg["sleeves"]["short_gap_up"]
    p_cfg = cfg["portfolio"]
    blk_all = blackout_set or set()
    blk_l = blackout_long_set if blackout_long_set is not None else blk_all
    blk_s = blackout_short_set if blackout_short_set is not None else blk_all
    ban_u = {str(s).upper() for s in (fno_ban_set or set())}

    p_min = float(u_cfg["price_min_inr"])
    p_max = float(u_cfg["price_max_inr"])
    adv_min = float(u_cfg["adv_min_inr"])
    adv_max = float(u_cfg["adv_max_inr"])
    atr_min = float(u_cfg["daily_atr_min_pct"])
    atr_max = float(u_cfg["daily_atr_max_pct"])
    max_slots = int(p_cfg["max_slots_per_day"])
    max_per_sec = int(p_cfg["max_slots_per_sector"])

    cands: List[Dict[str, Any]] = []
    for sym, iep_px in iep_prices.items():
        sym_u = str(sym).upper()
        st = t1_state.get(sym_u)
        if not st:
            continue
        if u_cfg.get("exclude_fno_ban", True) and (sym_u in ban_u or bool(st.get("fo_ban", False))):
            continue
        adv_v = float(st.get("adv_inr", 0.0))
        atr_v = float(st.get("atr14_pct", 0.0))
        if not (adv_min <= adv_v <= adv_max) or not (atr_min <= atr_v <= atr_max):
            continue
        px = float(iep_px)
        if not (p_min <= px <= p_max):
            continue
        prev_c = float(st["prev_close"])
        atr = max(0.8, atr_v)
        if prev_c <= 0:
            continue
        gap_pct = (px / prev_c - 1.0) * 100.0
        gap_atr = gap_pct / atr
        idio_atr = abs(gap_pct - float(nifty_iep_gap_pct)) / atr

        direction = ""
        sleeve_name = ""
        sl_pct = 0.0
        if (
            l_cfg.get("enabled", True)
            and (sym_u, str(date_str)) not in blk_l
            and gap_atr <= float(l_cfg["gap_atr_max"])
            and idio_atr >= float(l_cfg["idio_atr_min_vs_nifty_iep"])
            and ((not l_cfg.get("require_prev_close_above_sma50", True)) or st["above_50dma"])
        ):
            direction = "LONG"
            sleeve_name = str(l_cfg["name"])
            sl_pct = float(l_cfg["sl_fixed_pct"]) if l_cfg.get("sl_mode") == "FIXED_PCT" else max(
                float(l_cfg["sl_min_pct"]), min(float(l_cfg["sl_max_pct"]), float(l_cfg.get("sl_atr_mult", 0.65)) * float(st["atr14_pct"]) / 100.0)
            )
        elif (
            s_cfg.get("enabled", True)
            and (sym_u, str(date_str)) not in blk_s
            and gap_atr >= float(s_cfg["gap_atr_min"])
            and idio_atr >= float(s_cfg["idio_atr_min_vs_nifty_iep"])
            and ((not s_cfg.get("require_prev_close_above_sma50", True)) or st["above_50dma"])
            and float(st["ret_5d_pct"]) > float(s_cfg["ret_5d_min_pct"])
        ):
            direction = "SHORT"
            sleeve_name = str(s_cfg["name"])
            sl_pct = max(
                float(s_cfg["sl_min_pct"]), min(float(s_cfg["sl_max_pct"]), float(s_cfg["sl_atr_mult"]) * float(st["atr14_pct"]) / 100.0)
            )

        if not direction:
            continue

        cands.append({
            "date": str(date_str),
            "symbol": sym_u,
            "sector": st["sector"],
            "sleeve": sleeve_name,
            "direction": direction,
            "iep_0909_px": round(px, 2),
            "prev_close": round(prev_c, 2),
            "gap_pct": round(gap_pct, 2),
            "gap_atr": round(gap_atr, 3),
            "idio_atr": round(idio_atr, 3),
            "nifty_iep_gap_pct": round(float(nifty_iep_gap_pct), 2),
            "atr14_pct": float(st["atr14_pct"]),
            "ret_5d_pct": float(st["ret_5d_pct"]),
            "adv_inr": float(st["adv_inr"]),
            "mis_leverage": float(st["mis_leverage"]),
            "sl_pct": round(sl_pct, 4),
        })

    cands.sort(key=lambda x: abs(x["gap_atr"]), reverse=True)
    selected: List[Dict[str, Any]] = []
    sec_counts: Dict[str, int] = {}
    for c in cands:
        if len(selected) >= max_slots:
            break
        sec = c["sector"]
        if sec_counts.get(sec, 0) >= max_per_sec:
            continue
        selected.append(c)
        sec_counts[sec] = sec_counts.get(sec, 0) + 1
    return selected


def size_open_dislocation_ticket(
    candidate: Dict[str, Any],
    fill_px_raw: float,
    equity_inr: float = 100000.0,
    margin_used_inr: float = 0.0,
    contract: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Size a `v25.0-OPEN-DISLOCATION` ticket with strict `PRICE_MIN/MAX`, `qty >= 2`,
    real Zerodha MIS leverage cap (`<= 0.33 * equity * mis_lev`), and odd-decimal SL.
    """
    cfg = contract or load_v25_contract()
    u_cfg = cfg["universe"]
    p_cfg = cfg["portfolio"]
    ex_cfg = cfg["execution_and_friction"]

    px = float(fill_px_raw)
    if not (float(u_cfg["price_min_inr"]) <= px <= float(u_cfg["price_max_inr"])):
        return {"ok": False, "reason": "PRICE_OUT_OF_BAND"}

    direction = str(candidate["direction"]).upper()
    sl_pct = float(candidate["sl_pct"])
    mis_lev = float(candidate.get("mis_leverage", 4.0))
    if mis_lev < float(u_cfg["min_zerodha_mis_leverage"]):
        return {"ok": False, "reason": "MIS_LEVERAGE_TOO_LOW"}

    risk_inr = float(equity_inr) * float(p_cfg["shadow_risk_pct_equity"])
    max_not = min(float(p_cfg["max_notional_inr"]), float(equity_inr) * mis_lev * float(p_cfg["max_leverage_slot_share"]))
    notional = min(max_not, risk_inr / max(1e-6, sl_pct))
    margin_rem = max(0.0, float(equity_inr) - float(margin_used_inr))
    if notional / mis_lev > margin_rem:
        notional = margin_rem * mis_lev

    qty = int(notional // px)
    if qty < int(p_cfg["min_qty"]):
        return {"ok": False, "reason": "QTY_LT_MIN"}

    raw_sl = px * (1.0 - sl_pct) if direction == "LONG" else px * (1.0 + sl_pct)
    sl_px = nudge_odd_stop(raw_sl, direction)

    # Keep entry_px unslipped at open_0915_px; modeled opening-auction slippage
    # is booked ONCE inside `evaluate_open_dislocation_exit()` friction (no double-counting).
    slip_bps = float(ex_cfg.get("modeled_opening_auction_slip_bps", 15.0))
    eff_entry = round(px, 2)
    iep_px = float(candidate.get("iep_0909_px") or px)
    realized_auction_slip_bps = round((((px / iep_px) - 1.0) * 10000.0) * (1.0 if direction == "LONG" else -1.0), 1) if iep_px > 0 else 0.0

    return {
        "ok": True,
        "date": str(candidate.get("date", "")),
        "symbol": candidate["symbol"],
        "sector": candidate["sector"],
        "sleeve": candidate["sleeve"],
        "direction": direction,
        "qty": qty,
        "iep_0909_px": round(iep_px, 2),
        "open_0915_px": round(px, 2),
        "entry_px": eff_entry,
        "sl_px": round(sl_px, 2),
        "notional_inr": round(qty * px, 2),
        "margin_used_inr": round((qty * px) / mis_lev, 2),
        "risk_inr": round(qty * abs(eff_entry - sl_px), 2),
        "mis_leverage": mis_lev,
        "adv_inr": float(candidate.get("adv_inr", 5e8)),
        "modeled_entry_slip_bps": slip_bps,
        "realized_auction_slip_bps": realized_auction_slip_bps,
    }


def evaluate_open_dislocation_exit(
    ticket: Dict[str, Any],
    bars_after: List[Dict[str, Any]],
    eod_min: int = 915,
    entry_min: int = 555,
    contract: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Evaluate `v25.0/v25.1-OPEN-DISLOCATION` exit over post-fill 1m/5m bars:
      - Filters strictly to `ticket["date"]` (when bar date is present) & `minutesIst >= entry_min`.
      - Pessimistic gap-through stop fill: `min(sl_px, b["o"])` Long, `max(sl_px, b["o"])` Short.
      - Zero `65m` stagnation cut.
      - Non-double-counted friction: Zerodha 2026 `0.00307%` + `modeled_opening_auction_slip_bps`
        (entry leg) + `ADV_TIERED_BPS` (exit leg).
    """
    cfg = contract or load_v25_contract()
    direction = str(ticket["direction"]).upper()
    entry_px = float(ticket["entry_px"])
    sl_px = float(ticket["sl_px"])
    qty = int(ticket["qty"])
    adv_inr = float(ticket.get("adv_inr", 5e8))
    tkt_date = str(ticket.get("date") or "")[:10]
    entry_slip_bps = float(ticket.get("modeled_entry_slip_bps", cfg["execution_and_friction"].get("modeled_opening_auction_slip_bps", 15.0)))

    exit_px = entry_px
    exit_min = entry_min
    exit_reason = f"EOD_{eod_min}"
    for b in bars_after:
        b_date = str(b.get("d") or b.get("dateStr") or "")[:10]
        if tkt_date and b_date and b_date != tkt_date:
            continue
        m = int(b["minutesIst"])
        if m < entry_min:
            continue
        bo = float(b.get("o", b.get("c", entry_px)))
        if direction == "LONG" and float(b["l"]) <= sl_px:
            exit_px = min(sl_px, bo)
            exit_min = m
            exit_reason = "HARD_SL_HIT"
            break
        if direction == "SHORT" and float(b["h"]) >= sl_px:
            exit_px = max(sl_px, bo)
            exit_min = m
            exit_reason = "HARD_SL_HIT"
            break
        exit_px = float(b["c"])
        exit_min = m
        if m >= eod_min:
            exit_reason = f"EOD_{eod_min}"
            break

    hhmm_out = (exit_min // 60) * 100 + (exit_min % 60)
    stat = ZerodhaMisFriction.calculate(direction, qty, entry_px, exit_px, include_slippage=False, exit_legs=1)
    entry_slip_inr = entry_px * qty * (entry_slip_bps / 10000.0)
    s_out = estimate_adv_tiered_exec_cost(exit_px, qty, adv_inr=adv_inr, side=("SELL" if direction == "LONG" else "BUY"), hhmm=hhmm_out)
    friction = float(stat.total) + entry_slip_inr + float(s_out["total_inr"])
    gross = ((exit_px - entry_px) if direction == "LONG" else (entry_px - exit_px)) * qty
    net = gross - friction

    return {
        "exit_px": round(exit_px, 2),
        "exit_min": exit_min,
        "exit_reason": exit_reason,
        "gross": round(gross, 2),
        "friction": round(friction, 2),
        "net_pnl": round(net, 2),
    }
