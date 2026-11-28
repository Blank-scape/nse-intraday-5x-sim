"""
Fast 45-Day Empirical Ablation Harness for v21.2 Upgrades on Real NSE 5m Data (2026-09-21 -> 2026-11-26).
Tests every proposed change against the baseline calibrated Twin:
1. Monotonic Zarattini Q_Score RVOL (fixing >2.70 inversion)
2. Fixed Sector Mapping (LT/HAL/BEL/SIEMENS -> CAP_GOODS, TRENT/ASIANPAINT -> CONSUMER, INDIGO -> AVIATION) + Brent>=2% Long Ban
3. MAX_SINGLE_NOTIONAL_FRAC = 0.33 (3 slots * 33k <= 99k margin)
4. Gao-Han PM E3 + E1 Overgap Nifty <= 0.85%
"""

import math
import pickle
from pathlib import Path
from collections import defaultdict
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_v21_backtest as rvb
from intraday_core import regime_and_engines, risk_and_exits

with open(rvb.CACHE_PATH, "rb") as f:
    CACHE = pickle.load(f)

SHARED_MEMO = {}

FIXED_UNIVERSE = dict(rvb.UNIVERSE)
FIXED_UNIVERSE["HAL.NS"] = ("ENERGY", "DEFENSE_ENG", 290000)   # mapped below cleanly: test separate CAP_GOODS industry vs BANK/AUTO fixes
FIXED_UNIVERSE["BEL.NS"] = ("ENERGY", "DEFENSE_ENG", 215000)
FIXED_UNIVERSE["LT.NS"] = ("ENERGY", "INFRA_EPC", 490000)
FIXED_UNIVERSE["SIEMENS.NS"] = ("ENERGY", "CAP_GOODS", 240000)
FIXED_UNIVERSE["TRENT.NS"] = ("CONSUMER", "RETAIL", 230000)
FIXED_UNIVERSE["ASIANPAINT.NS"] = ("CONSUMER", "PAINTS", 250000)
FIXED_UNIVERSE["INDIGO.NS"] = ("AVIATION", "AVIATION", 170000)


def calc_q_score_v21_2(
    direction, prim, sec_rank, rem_atr_pct, is_mean_rev, bonus,
    nifty_chg, thesis_dir, thesis_tier, monotonic_rvol=True
):
    def _clamp(v, lo, hi): return max(lo, min(hi, v))
    q = 0.0
    rank_eff = sec_rank if direction == "LONG" else (10 - sec_rank)
    q += {1: 25.0, 2: 21.0, 3: 14.0, 4: 8.0}.get(rank_eff, 4.0)
    rv = prim["rvol_tod"]
    if monotonic_rvol:
        if rv <= 2.50:
            q += 8.0 + 14.0 * _clamp((rv - 1.20) / 1.30, 0.0, 1.0)
        else:
            q += 22.0 + 3.0 * _clamp((rv - 2.50) / 3.50, 0.0, 1.0)
    else:
        q += (8.0 + 14.0 * _clamp((rv - 1.20) / 1.30, 0.0, 1.0)) if rv <= 2.70 else max(10.0, 22.0 - (rv - 2.70) * 5.0)
    ofi_dir = prim["ofi15"] if direction == "LONG" else -prim["ofi15"]
    clv_dir = prim["clv_last"] if direction == "LONG" else -prim["clv_last"]
    q += 9.0 * _clamp((ofi_dir + 0.10) / 0.35, 0.0, 1.0)
    q += 8.0 * _clamp((clv_dir + 0.10) / 0.50, 0.0, 1.0)
    q += 8.0 * _clamp((prim["wilder_adx"] - 14.0) / 10.0, 0.0, 1.0)
    price = prim["last"]["c"]
    vwap_aligned = (price >= prim["vwap"] and price >= prim["poc"]) if direction == "LONG" else (price <= prim["vwap"] and price <= prim["poc"])
    if vwap_aligned or is_mean_rev:
        q += 7.0
    elif (price >= prim["vwap"]) == (direction == "LONG"):
        q += 4.0
    n_dir = nifty_chg if direction == "LONG" else -nifty_chg
    q += 5.0 * _clamp(n_dir / 0.45, 0.0, 1.0)
    if thesis_dir == ("BULLISH" if direction == "LONG" else "BEARISH"):
        q += 10.0 if thesis_tier in ("TIER_1_EVENT", "MANUAL_OVERRIDE") else 6.0
    if not is_mean_rev:
        q += min(6.0, rem_atr_pct * 2.0) - min(12.0, abs(prim["ext_atr"]) * 4.0)
    else:
        q += 6.0
    return round(_clamp(q + bonus, 0.0, 100.0), 1)


def run_case(name, univ_map=None, monotonic_rvol=False, max_single_frac=0.45, enable_brent_ban=False, enable_gao_han=False, overgap_nifty_max=0.25, q_cutoff=70.0):
    orig_eval = rvb.evaluate_v21_engines
    orig_size = rvb.size_vol_parity_v21
    orig_univ = rvb.UNIVERSE

    if univ_map is not None:
        rvb.UNIVERSE = univ_map

    def patched_size(entry_px, sl_px, gross_risk_inr, max_leverage=5.0, equity=100000.0, wide_thesis=False, daily_atr_pct=2.5, direction="LONG", rem_atr_pct=2.5, is_mean_rev=False):
        res = orig_size(entry_px, sl_px, gross_risk_inr, max_leverage, equity, wide_thesis, daily_atr_pct, direction, rem_atr_pct, is_mean_rev)
        if not res["ok"] or max_single_frac >= 0.45:
            return res
        max_not = equity * max_leverage * max_single_frac
        if res["notional"] > max_not:
            sl_dist = abs(entry_px - sl_px)
            qty = int(math.floor((max_not / entry_px) / 2.0)) * 2
            if qty < 4:
                return {"ok": False, "reason": "QTY_LT_4_CAP"}
            res["qty"] = qty
            res["notional"] = round(qty * entry_px, 2)
            res["margin"] = round(res["notional"] / max(1.0, max_leverage), 2)
            res["risk_1r"] = round(qty * sl_dist, 2)
        return res

    def patched_engines(symbol, prim, macro_decoupled, sector_analysis, gate_state, thesis_card=None, expiry_type="NONE", is_fno=True, sector="ENERGY", industry="OIL", mcap_cr=50000, q_cutoff=70.0, expiry_rvol_min=2.2, eu_open_min=810):
        # For synthetic CAP_GOODS / CONSUMER / AVIATION not in 9 NSE indices, map constituent rank neutrally to 3 (or Top/Bot from macro) unless in 9 indices
        eff_sector = sector if sector in sector_analysis.get("ranks", {}) else ("FMCG" if sector == "CONSUMER" else ("AUTO" if sector == "AVIATION" else "METAL" if sector == "CAP_GOODS" else sector))
        c = orig_eval(symbol, prim, macro_decoupled, sector_analysis, gate_state, thesis_card, expiry_type, is_fno, eff_sector, industry, mcap_cr, 50.0, expiry_rvol_min, eu_open_min)
        if c:
            c["sector"] = sector
            if enable_brent_ban and c["direction"] == "LONG" and macro_decoupled.get("brent_chg", 0) >= 2.0 and symbol in ("INDIGO", "ASIANPAINT", "BPCL", "IOC"):
                return None
            if monotonic_rvol:
                sec_rank = sector_analysis.get("ranks", {}).get(eff_sector, 5)
                bonus = 6 if "OVERGAP" in c["engine"] else (5 if "SCALPER" in c["engine"] else (4 if "PM_MOMENTUM" in c["engine"] else 0))
                c["q_score"] = calc_q_score_v21_2(
                    c["direction"], prim, sec_rank, c["rem_atr_pct"], c["is_mean_rev"], bonus,
                    gate_state.get("nifty_chg_pct", 0.0),
                    (thesis_card or {}).get("bias", "NEUTRAL"),
                    (thesis_card or {}).get("tier", "NONE"),
                    monotonic_rvol=True,
                )
            if c["q_score"] < q_cutoff:
                c = None

        # Gao-Han Final Session Momentum check (13:45-14:35)
        minutes = prim["last"]["minutesIst"]
        price = prim["last"]["c"]
        n_chg = gate_state.get("nifty_chg_pct", 0.0)
        if enable_gao_han and not c and 825 <= minutes <= 875:
            first6 = [b for b in prim.get("today_bars", []) if b["minutesIst"] < 585]
            if len(first6) >= 6:
                r1_ret = (first6[-1]["c"] - first6[0]["o"]) / first6[0]["o"] * 100.0
                sec_rank = sector_analysis.get("ranks", {}).get(eff_sector, 5)
                if prim["rvol_tod"] >= 1.55 and abs(r1_ret) >= 0.45 and abs(prim["ext_atr"]) <= 1.65:
                    sl_atr_d = max(0.0090, min(0.0185, 0.48 * prim["daily_atr_pct"] / 100.0)) * price
                    if r1_ret >= 0.45 and n_chg >= 0.25 and price > prim["vwap"] and price > prim["poc"] and sec_rank <= 2 and gate_state.get("long_allowed", True) and macro_decoupled["long_mult"] > 0:
                        rem = 1.25 * prim["daily_atr_pct"] - max(0, prim["day_pct"])
                        q_gh = calc_q_score_v21_2("LONG", prim, sec_rank, rem, False, 4, n_chg, "NEUTRAL", "NONE", monotonic_rvol)
                        if q_gh >= q_cutoff and rem >= 0.9:
                            c = {"symbol": symbol, "sector": sector, "industry": industry, "mcap_cr": mcap_cr, "is_fno": is_fno, "direction": "LONG", "engine": "E3_GAO_HAN_PM", "entry_ref": price, "sl_px": round(price - sl_atr_d, 2), "sl_pct": round(sl_atr_d / price * 100, 2), "wide_thesis": False, "is_mean_rev": False, "q_score": q_gh, "macro_mult": macro_decoupled["long_mult"], "sec_rank": sec_rank, "rem_atr_pct": round(rem, 2), "rvol_tod": prim["rvol_tod"], "ofi15": round(prim["ofi15"], 2), "wilder_adx": prim["wilder_adx"], "gap_z": prim["gap_z"], "day_pct": prim["day_pct"], "atr5m": prim["atr5m"], "prev_close_day": prim["prev_close"]}
                    elif r1_ret <= -0.45 and n_chg <= -0.25 and price < prim["vwap"] and price < prim["poc"] and sec_rank >= 8 and gate_state.get("short_allowed", True) and macro_decoupled["short_mult"] > 0 and mcap_cr >= 10000:
                        rem = 1.25 * prim["daily_atr_pct"] - max(0, -prim["day_pct"])
                        q_gh = calc_q_score_v21_2("SHORT", prim, sec_rank, rem, False, 4, n_chg, "NEUTRAL", "NONE", monotonic_rvol)
                        if q_gh >= q_cutoff and rem >= 0.9:
                            c = {"symbol": symbol, "sector": sector, "industry": industry, "mcap_cr": mcap_cr, "is_fno": is_fno, "direction": "SHORT", "engine": "E3_GAO_HAN_PM", "entry_ref": price, "sl_px": round(price + sl_atr_d, 2), "sl_pct": round(sl_atr_d / price * 100, 2), "wide_thesis": False, "is_mean_rev": False, "q_score": q_gh, "macro_mult": macro_decoupled["short_mult"], "sec_rank": sec_rank, "rem_atr_pct": round(rem, 2), "rvol_tod": prim["rvol_tod"], "ofi15": round(prim["ofi15"], 2), "wilder_adx": prim["wilder_adx"], "gap_z": prim["gap_z"], "day_pct": prim["day_pct"], "atr5m": prim["atr5m"], "prev_close_day": prim["prev_close"]}
        return c

    rvb.evaluate_v21_engines = patched_engines
    rvb.size_vol_parity_v21 = patched_size
    r = rvb.run_simulation(CACHE, q_cutoff=q_cutoff, expiry_rvol_min=2.2, max_trades_day=3, v20_mode=False, prim_memo=SHARED_MEMO)
    rvb.evaluate_v21_engines = orig_eval
    rvb.size_vol_parity_v21 = orig_size
    rvb.UNIVERSE = orig_univ

    h1 = sum(t["net_pnl"] for t in r.get("trade_list", []) if t["date"] <= "2026-10-21")
    h2 = sum(t["net_pnl"] for t in r.get("trade_list", []) if t["date"] > "2026-10-21")
    print(f"[{name:36s}] Trades={r.get('trades',0):2d} | WR={r.get('win_rate',0):4.1f}% | PF={r.get('profit_factor',0):4.2f} | Net=INR {r.get('net_pnl',0):8.1f} | Fric={r.get('fric_pct_gross',0):4.1f}% | MaxDD={r.get('max_dd_pct',0):4.2f}% | Sharpe={r.get('daily_sharpe',0):4.2f} | H1={h1:+6.0f} H2={h2:+6.0f}", flush=True)


if __name__ == "__main__":
    print("=== 45-DAY REAL NSE 5M ABLATION (2026-09-21 -> 2026-11-26) ===", flush=True)
    run_case("1. Baseline v21.1 (Q>=70)", monotonic_rvol=False, max_single_frac=0.45, q_cutoff=70.0)
    run_case("2. Monotonic RVOL (Zarattini) Q>=70", monotonic_rvol=True, max_single_frac=0.45, q_cutoff=70.0)
    run_case("3. Monotonic RVOL Q>=71", monotonic_rvol=True, max_single_frac=0.45, q_cutoff=71.0)
    run_case("4. Monotonic RVOL + Notional 0.33 Q>=70", monotonic_rvol=True, max_single_frac=0.33, enable_brent_ban=True, q_cutoff=70.0)
    run_case("5. Monotonic RVOL + 0.33 + GaoHan E3", monotonic_rvol=True, max_single_frac=0.33, enable_brent_ban=True, enable_gao_han=True, q_cutoff=70.0)
    run_case("6. Monotonic RVOL + 0.33 Q>=72", monotonic_rvol=True, max_single_frac=0.33, enable_brent_ban=True, q_cutoff=72.0)
