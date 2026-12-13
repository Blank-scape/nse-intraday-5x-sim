"""
45-Day Real NSE 5m Walk-Forward Backtest & Calibration Harness (v20 Baseline vs v21.1 Grid).
Uses yf_v21_nse5m_cache.pkl (2026-09-21 -> 2026-11-26) with zero lookahead:
- Evaluates closed 5m bar t, enters on t+1 open with adverse impact + real 2026 Zerodha MIS friction
- Simulates realistic portfolio constraints (equity compounding, anti-ruin throttle, max slots, max 1 per industry, 36h cooldown w/ 1 Second Bullet)
"""

import pickle
import pandas as pd
import numpy as np
from pathlib import Path
from collections import defaultdict
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

from intraday_core import (
    compute_daily_atr_pct,
    compute_5m_primitives,
    is_nse_expiry_day,
    compute_decoupled_macro,
    compute_sector_rankings,
    evaluate_predictability_shield_v21,
    evaluate_v21_engines,
    anti_ruin_throttle,
    size_vol_parity_v21,
    simulate_trade_honest,
)

CACHE_PATH = Path(__file__).resolve().parent / "yf_v21_nse5m_cache.pkl"

UNIVERSE = {
    # IT
    "TCS.NS": ("IT", "IT_SERVICES", 1400000),
    "INFY.NS": ("IT", "IT_SERVICES", 750000),
    "HCLTECH.NS": ("IT", "IT_SERVICES", 480000),
    "TECHM.NS": ("IT", "IT_SERVICES", 160000),
    "WIPRO.NS": ("IT", "IT_SERVICES", 290000),
    "PERSISTENT.NS": ("IT", "IT_MID", 85000),
    "COFORGE.NS": ("IT", "IT_MID", 60000),
    # BANK
    "HDFCBANK.NS": ("BANK", "PVT_BANK", 1300000),
    "ICICIBANK.NS": ("BANK", "PVT_BANK", 920000),
    "SBIN.NS": ("BANK", "PSU_BANK", 750000),
    "AXISBANK.NS": ("BANK", "PVT_BANK", 360000),
    "KOTAKBANK.NS": ("BANK", "PVT_BANK", 360000),
    "INDUSINDBK.NS": ("BANK", "PVT_BANK", 80000),
    # FIN
    "BAJFINANCE.NS": ("FIN", "NBFC", 450000),
    "BAJAJFINSV.NS": ("FIN", "NBFC", 270000),
    "CHOLAFIN.NS": ("FIN", "NBFC", 110000),
    "SHRIRAMFIN.NS": ("FIN", "NBFC", 115000),
    # AUTO
    "MARUTI.NS": ("AUTO", "OEM_PV", 390000),
    "M&M.NS": ("AUTO", "OEM_PV", 370000),
    "BAJAJ-AUTO.NS": ("AUTO", "OEM_2W", 260000),
    "EICHERMOT.NS": ("AUTO", "OEM_2W", 140000),
    "BHARATFORG.NS": ("AUTO", "AUTO_ANC", 65000),
    "ASHOKLEY.NS": ("AUTO", "OEM_CV", 70000),
    # PHARMA
    "SUNPHARMA.NS": ("PHARMA", "PHARMA_LARGE", 440000),
    "CIPLA.NS": ("PHARMA", "PHARMA_LARGE", 130000),
    "DRREDDY.NS": ("PHARMA", "PHARMA_LARGE", 110000),
    "DIVISLAB.NS": ("PHARMA", "PHARMA_API", 160000),
    "LUPIN.NS": ("PHARMA", "PHARMA_MID", 95000),
    "MAXHEALTH.NS": ("PHARMA", "HOSPITALS", 100000),
    "AUROPHARMA.NS": ("PHARMA", "PHARMA_MID", 80000),
    # METAL
    "TATASTEEL.NS": ("METAL", "FERROUS", 190000),
    "HINDALCO.NS": ("METAL", "NON_FERROUS", 150000),
    "JSWSTEEL.NS": ("METAL", "FERROUS", 240000),
    "VEDL.NS": ("METAL", "NON_FERROUS", 180000),
    "NATIONALUM.NS": ("METAL", "NON_FERROUS", 42000),
    "JINDALSTEL.NS": ("METAL", "FERROUS", 95000),
    # ENERGY
    "RELIANCE.NS": ("ENERGY", "OIL_GAS_CONGLOM", 1750000),
    "ONGC.NS": ("ENERGY", "UPSTREAM_OIL", 320000),
    "NTPC.NS": ("ENERGY", "POWER_GEN", 360000),
    "POWERGRID.NS": ("ENERGY", "POWER_TRANS", 290000),
    "COALINDIA.NS": ("ENERGY", "MINING", 260000),
    "TATAPOWER.NS": ("ENERGY", "POWER_GEN", 130000),
    "BPCL.NS": ("ENERGY", "OMC", 130000),
    "IOC.NS": ("ENERGY", "OMC", 195000),
    "GAIL.NS": ("ENERGY", "GAS", 130000),
    # FMCG & REALTY & OTHERS
    "ITC.NS": ("FMCG", "FMCG_CORE", 580000),
    "HINDUNILVR.NS": ("FMCG", "FMCG_CORE", 580000),
    "TATACONSUM.NS": ("FMCG", "FMCG_FOOD", 100000),
    "DABUR.NS": ("FMCG", "FMCG_CORE", 95000),
    "DLF.NS": ("REALTY", "REAL_ESTATE", 200000),
    "GODREJPROP.NS": ("REALTY", "REAL_ESTATE", 75000),
    "LODHA.NS": ("REALTY", "REAL_ESTATE", 125000),
    # CAPGOODS / CONSUMER / AVIATION mapped appropriately (v21.2 fix)
    "TRENT.NS": ("CONSUMER", "RETAIL", 230000),
    "HAL.NS": ("CAP_GOODS", "DEFENSE_ENG", 290000),
    "BEL.NS": ("CAP_GOODS", "DEFENSE_ENG", 215000),
    "LT.NS": ("CAP_GOODS", "INFRA_EPC", 490000),
    "SIEMENS.NS": ("CAP_GOODS", "CAP_GOODS", 240000),
    "INDIGO.NS": ("AVIATION", "AVIATION", 170000),
    "ASIANPAINT.NS": ("CONSUMER", "PAINTS", 250000),
}

SECTOR_IDX = {
    "BANK": "^NSEBANK",
    "FIN": "^CNXFIN",
    "IT": "^CNXIT",
    "AUTO": "^CNXAUTO",
    "PHARMA": "^CNXPHARMA",
    "METAL": "^CNXMETAL",
    "ENERGY": "^CNXENERGY",
    "FMCG": "^CNXFMCG",
    "REALTY": "^CNXREALTY",
    "CAP_GOODS": None,
    "CONSUMER": None,
    "AVIATION": None,
}


def df_to_bars(df: pd.DataFrame):
    bars = []
    for ts, row in df.iterrows():
        m = ts.hour * 60 + ts.minute
        if m < 555 or m > 930:
            continue
        bars.append({
            "ts": int(ts.timestamp()),
            "dateStr": ts.strftime("%Y-%m-%d"),
            "minutesIst": m,
            "o": float(row["Open"]),
            "h": float(row["High"]),
            "l": float(row["Low"]),
            "c": float(row["Close"]),
            "v": float(row.get("Volume", 0.0) or 0.0),
        })
    return bars


from zoneinfo import ZoneInfo
from datetime import datetime


def get_eu_open_ist_min(date_str: str) -> int:
    # 08:00 Europe/London -> IST minutes (750 in summer BST, 810 in winter GMT)
    dt_lon = datetime.strptime(date_str[:10] + " 08:00", "%Y-%m-%d %H:%M").replace(tzinfo=ZoneInfo("Europe/London"))
    dt_ist = dt_lon.astimezone(ZoneInfo("Asia/Kolkata"))
    return dt_ist.hour * 60 + dt_ist.minute


def run_simulation(cache, q_cutoff=70.0, expiry_rvol_min=2.2, max_trades_day=3, v20_mode=False, prim_memo=None, allow_decoupled_uncarded=False):
    bars_5m = {s: df_to_bars(df) for s, df in cache["bars_5m"].items()}
    bars_1d = cache["bars_1d"]

    # Index bars by (symbol, dateStr)
    by_sym_date = defaultdict(lambda: defaultdict(list))
    for sym, blist in bars_5m.items():
        for b in blist:
            by_sym_date[sym][b["dateStr"]].append(b)

    all_dates = sorted(by_sym_date["^NSEI"].keys())
    if len(all_dates) < 3:
        return {}

    # Precompute daily ATR% up to each date
    daily_atr_map = {}
    for sym in UNIVERSE:
        if sym not in bars_1d:
            continue
        df1 = bars_1d[sym]
        d_bars = [{"h": float(r["High"]), "l": float(r["Low"]), "c": float(r["Close"])} for _, r in df1.iterrows()]
        dates_1d = [idx.strftime("%Y-%m-%d") for idx in df1.index]
        for i, d_str in enumerate(dates_1d):
            if i >= 14:
                daily_atr_map[(sym, d_str)] = compute_daily_atr_pct(d_bars[:i], 14)

    equity = 100000.0
    peak_eq = 100000.0
    max_dd_pct = 0.0
    trades = []
    daily_summary = []
    cooldown_loss_until_ts = {}  # symbol -> unlock timestamp
    if prim_memo is None:
        prim_memo = {}

    for d_idx in range(1, len(all_dates)):
        date_str = all_dates[d_idx]
        prev_date = all_dates[d_idx - 1]
        expiry_type = is_nse_expiry_day(date_str)
        eu_open_min = get_eu_open_ist_min(date_str)

        nifty_today = by_sym_date["^NSEI"][date_str]
        nifty_prev = by_sym_date["^NSEI"][prev_date]
        mid_today = by_sym_date.get("^NSEMDCP50", {}).get(date_str, [])
        mid_prev = by_sym_date.get("^NSEMDCP50", {}).get(prev_date, [])
        vix_today = by_sym_date.get("^INDIAVIX", {}).get(date_str, [])
        vix_prev = by_sym_date.get("^INDIAVIX", {}).get(prev_date, [])

        if len(nifty_today) < 6 or not nifty_prev:
            continue

        # Macro prev close references for external cues
        macro_prev = {}
        for m_sym in ["^NSEI", "^NSEBANK", "^NSEMDCP50", "ES=F", "NQ=F", "DX-Y.NYB", "BZ=F", "^TNX", "INR=X"]:
            prev_m = by_sym_date.get(m_sym, {}).get(prev_date, [])
            if prev_m:
                macro_prev[m_sym] = prev_m[-1]["c"]

        # Sector prev close
        sec_prev = {}
        for sec, isym in SECTOR_IDX.items():
            sb_prev = by_sym_date.get(isym, {}).get(prev_date, [])
            if sb_prev:
                sec_prev[sec] = sb_prev[-1]["c"]

        prev_gate = {}
        day_pnl = 0.0
        day_trades = []
        active_positions = []  # track end_min to manage slot limits realistically!
        used_industries_today = set()
        used_symbol_trades_today = defaultdict(int)
        rolling_pnls = [t["net_pnl"] for t in trades[-15:]]
        gross_win_15 = sum(p for p in rolling_pnls if p > 0)
        gross_loss_15 = abs(sum(p for p in rolling_pnls if p < 0))
        rolling_pf = (gross_win_15 / gross_loss_15) if gross_loss_15 > 0 else 1.2

        # Step bar-by-bar at each 5m closed clock
        nifty_clocks = [b["minutesIst"] for b in nifty_today]
        for clock in nifty_clocks:
            if clock < 560 or clock > 875:
                continue
            active_positions = [p for p in active_positions if p["exit_min"] > clock]

            if len(day_trades) >= max_trades_day:
                break

            throttle = anti_ruin_throttle(equity, rolling_pf, peak_eq)
            if throttle["paper_only"]:
                break

            nifty_up_to = nifty_prev + [b for b in nifty_today if b["minutesIst"] <= clock]
            mid_up_to = mid_prev + [b for b in mid_today if b["minutesIst"] <= clock]
            vix_bars_now = [b for b in vix_today if b["minutesIst"] <= clock]
            vix_c = vix_bars_now[-1]["c"] if vix_bars_now else (vix_prev[-1]["c"] if vix_prev else 15.0)
            vix_p = vix_prev[-1]["c"] if vix_prev else vix_c
            vix_chg = ((vix_c - vix_p) / vix_p) * 100.0 if vix_p > 0 else 0.0

            nifty_last_c = nifty_up_to[-1]["c"]
            nifty_chg_now = ((nifty_last_c - nifty_prev[-1]["c"]) / nifty_prev[-1]["c"]) * 100.0
            sec_chg_now = {}
            for sec, isym in SECTOR_IDX.items():
                sb_now = [b for b in by_sym_date.get(isym, {}).get(date_str, []) if b["minutesIst"] <= clock] if isym else []
                if isym and sb_now and sec in sec_prev and sec_prev[sec] > 0:
                    sec_chg_now[sec] = ((sb_now[-1]["c"] - sec_prev[sec]) / sec_prev[sec]) * 100.0
                else:
                    const_chgs = []
                    for sym, (s_name, _, _) in UNIVERSE.items():
                        if s_name != sec:
                            continue
                        s_now = [b for b in by_sym_date[sym].get(date_str, []) if b["minutesIst"] <= clock]
                        s_pr = by_sym_date[sym].get(prev_date, [])
                        if s_now and s_pr:
                            const_chgs.append(((s_now[-1]["c"] - s_pr[-1]["c"]) / s_pr[-1]["c"]) * 100.0)
                    sec_chg_now[sec] = sum(const_chgs) / len(const_chgs) if const_chgs else nifty_chg_now

            sec_analysis = compute_sector_rankings(sec_chg_now, nifty_chg_now)
            macro_quotes = {}
            for m_sym, p_close in macro_prev.items():
                mb_now = [b for b in by_sym_date.get(m_sym, {}).get(date_str, []) if b["minutesIst"] <= clock]
                if mb_now and p_close > 0:
                    macro_quotes[m_sym] = ((mb_now[-1]["c"] - p_close) / p_close) * 100.0
                else:
                    macro_quotes[m_sym] = 0.0
            macro_dec = compute_decoupled_macro(macro_quotes, use_eu=(clock >= eu_open_min))

            consec_losses_day = 0
            for t in reversed(day_trades):
                if t.get("sl_dist", 0) > 0 and t.get("qty", 0) > 0:
                    realized_r = t["net_pnl"] / max(1.0, t["sl_dist"] * t["qty"])
                    if realized_r <= -0.35:
                        consec_losses_day += 1
                    else:
                        break
                elif t["net_pnl"] < 0:
                    consec_losses_day += 1
                else:
                    break

            gate = evaluate_predictability_shield_v21(
                clock, date_str, nifty_up_to, mid_up_to,
                {"price": vix_c, "chgPct": vix_chg}, sec_analysis,
                {"daily_pnl_inr": day_pnl, "consec_losses": consec_losses_day},
                prev_gate
            )
            prev_gate = gate
            if gate["regime"] == "CASH_SHIELD":
                continue

            max_slots_now = min(gate["core_slots"], throttle["max_slots"])
            if len(active_positions) >= max_slots_now:
                continue

            # Scan universe at `clock` (enforcing T-1 causality & contract max 1 open slot per NSE Sector)
            bar_candidates = []
            open_sectors_now = {p["sector"] for p in active_positions}
            for sym, (sector, industry, mcap_cr) in UNIVERSE.items():
                if any(p["symbol"] == sym for p in active_positions):
                    continue
                if sector in open_sectors_now:
                    continue
                if used_symbol_trades_today[sym] >= 1:
                    continue
                cur_ts = nifty_up_to[-1]["ts"]
                if sym in cooldown_loss_until_ts and cur_ts < cooldown_loss_until_ts[sym]:
                    continue

                sym_today = by_sym_date[sym].get(date_str, [])
                sym_prev = by_sym_date[sym].get(prev_date, [])
                future_bars = [b for b in sym_today if b["minutesIst"] > clock]
                if len([b for b in sym_today if b["minutesIst"] <= clock]) < 2 or len(future_bars) < 2:
                    continue

                pk = (sym, date_str, clock, eu_open_min)
                if pk in prim_memo:
                    prim = prim_memo[pk]
                else:
                    # Include up to 2 prior days if available for cleaner Wilder ADX warmup while PDH stays 1-day scoped
                    prev_2_dates = [all_dates[d_idx - 2], prev_date] if d_idx >= 2 else [prev_date]
                    multi_prev = []
                    for pd_k in prev_2_dates:
                        multi_prev.extend(by_sym_date[sym].get(pd_k, []))
                    closed_now = multi_prev + [b for b in sym_today if b["minutesIst"] <= clock]
                    datr = daily_atr_map.get((sym, date_str), 2.5)
                    prim = compute_5m_primitives(closed_now, date_str, sym_prev[-1]["c"] if sym_prev else sym_today[0]["o"], datr, eu_open_min)
                    prim_memo[pk] = prim
                if not prim:
                    continue

                if v20_mode:
                    if sym_today[0]["c"] > 3500.0:
                        continue
                    if 630 <= clock < 810:
                        continue
                    if gate["orb_megaphone"]:
                        continue
                    if gate["regime"] == "SELECTIVE_ROTATION" and sec_analysis["ranks"].get(sector, 5) != 1:
                        continue

                cand = evaluate_v21_engines(
                    sym.replace(".NS", ""), prim, macro_dec, sec_analysis, gate,
                    thesis_card=None, expiry_type=expiry_type, is_fno=True,
                    sector=sector, industry=industry, mcap_cr=mcap_cr,
                    q_cutoff=(62.0 if v20_mode else q_cutoff),
                    expiry_rvol_min=expiry_rvol_min,
                    eu_open_min=eu_open_min,
                    allow_decoupled_uncarded=allow_decoupled_uncarded,
                )
                if not cand:
                    continue

                gross_risk = max(650.0, min(1100.0, gate["gross_risk"] * throttle["risk_mult"] * cand["macro_mult"]))
                sized = size_vol_parity_v21(
                    cand["entry_ref"], cand["sl_px"], gross_risk,
                    max_leverage=throttle["max_leverage"], equity=equity,
                    wide_thesis=cand["wide_thesis"], daily_atr_pct=prim["daily_atr_pct"],
                    direction=cand["direction"], rem_atr_pct=cand["rem_atr_pct"],
                    is_mean_rev=cand["is_mean_rev"],
                )
                if not sized["ok"]:
                    continue
                if v20_mode and sized["qty"] < 20:
                    continue

                cand["qty"] = sized["qty"]
                cand["t1_px"] = sized["t1_px"]
                cand["prev_close_day"] = prim["prev_close"]
                cand["future_bars"] = future_bars
                cand["full_sym"] = sym
                cand["signal_ts"] = cur_ts
                bar_candidates.append(cand)

            if not bar_candidates:
                continue

            bar_candidates.sort(key=lambda x: x["q_score"], reverse=True)
            chosen, sim = None, None
            for cand_try in bar_candidates[:2]:
                sim_try = simulate_trade_honest(cand_try, cand_try["future_bars"], is_fno=True, equity=equity)
                if sim_try.get("executed"):
                    chosen, sim = cand_try, sim_try
                    break
            if not sim:
                continue

            sim["date"] = date_str
            sim["expiry"] = expiry_type
            sim["clock_min"] = clock
            sim["regime"] = gate["regime"]
            sim["industry"] = chosen["industry"]
            trades.append(sim)
            day_trades.append(sim)

            exit_min = clock + sim["bars_held"] * 5
            active_positions.append({"symbol": chosen["full_sym"], "sector": chosen["sector"], "industry": chosen["industry"], "exit_min": exit_min})
            used_symbol_trades_today[chosen["full_sym"]] += 1

            equity += sim["net_pnl"]
            day_pnl += sim["net_pnl"]
            peak_eq = max(peak_eq, equity)
            dd = ((peak_eq - equity) / peak_eq) * 100.0
            max_dd_pct = max(max_dd_pct, dd)

            if sim["net_pnl"] < 0:
                cooldown_loss_until_ts[chosen["full_sym"]] = chosen["signal_ts"] + 36 * 3600

        daily_summary.append({
            "date": date_str,
            "expiry": expiry_type,
            "trades": len(day_trades),
            "net_pnl": round(day_pnl, 2),
            "equity": round(equity, 2),
        })

    if not trades:
        return {"trades": 0, "net_pnl": 0.0}

    gross_sum = sum(t["gross_pnl"] for t in trades)
    fric_sum = sum(t["friction"] for t in trades)
    net_sum = sum(t["net_pnl"] for t in trades)
    wins = [t for t in trades if t["net_pnl"] > 0]
    losses = [t for t in trades if t["net_pnl"] <= 0]
    gp = sum(t["net_pnl"] for t in wins)
    gl = abs(sum(t["net_pnl"] for t in losses))
    pf = round(gp / gl, 2) if gl > 0 else 9.99

    # Daily-return annualized Sharpe across all trading days (including 0-trade days!)
    d_rets = np.array([d["net_pnl"] / 100000.0 for d in daily_summary])
    daily_sharpe = round(float((np.mean(d_rets) / max(1e-9, np.std(d_rets))) * np.sqrt(252.0)), 2)

    return {
        "trades": len(trades),
        "win_rate": round(len(wins) / len(trades) * 100.0, 1),
        "profit_factor": pf,
        "gross_pnl": round(gross_sum, 2),
        "friction": round(fric_sum, 2),
        "fric_pct_gross": round((fric_sum / max(1.0, gross_sum)) * 100.0, 1),
        "net_pnl": round(net_sum, 2),
        "final_equity": round(equity, 2),
        "max_dd_pct": round(max_dd_pct, 2),
        "daily_sharpe": daily_sharpe,
        "avg_mfe_r": round(sum(t["mfe_r"] for t in trades) / len(trades), 2),
        "avg_mae_r": round(sum(t["mae_r"] for t in trades) / len(trades), 2),
        "trade_list": trades,
        "daily": daily_summary,
    }


def main():
    with open(CACHE_PATH, "rb") as f:
        cache = pickle.load(f)

    memo = {}
    print("=== 45-DAY FULL HONEST NSE 5M WALK-FORWARD (All Real Constraints + Audit Hardening) ===", flush=True)
    base = run_simulation(cache, q_cutoff=70.0, max_trades_day=3, v20_mode=True, prim_memo=memo)
    print(f"[v20.0 Baseline ] Trades={base['trades']} | WR={base.get('win_rate',0)}% | PF={base.get('profit_factor',0)} | Net=INR {base['net_pnl']} | Fric=INR {base.get('friction',0)} | MaxDD={base.get('max_dd_pct',0)}%", flush=True)

    def split_stats(res):
        tl = res.get("trade_list", [])
        dl = res.get("daily", [])
        is_dates = [d["date"] for d in dl[:30]]
        is_cut = is_dates[-1] if is_dates else "2026-11-05"
        out = {}
        for lbl, cond in [("IS_30D", lambda x: x <= is_cut), ("OOS_15D", lambda x: x > is_cut)]:
            sub_t = [t for t in tl if cond(t["date"])]
            sub_d = [d for d in dl if cond(d["date"])]
            w = [t for t in sub_t if t["net_pnl"] > 0]
            l = [t for t in sub_t if t["net_pnl"] <= 0]
            gp = sum(t["net_pnl"] for t in w)
            gl = abs(sum(t["net_pnl"] for t in l))
            pf = round(gp / gl, 2) if gl > 0 else (9.99 if gp > 0 else 0.0)
            eq, pk, mdd = 100000.0, 100000.0, 0.0
            for d in sub_d:
                eq += d["net_pnl"]
                pk = max(pk, eq)
                mdd = max(mdd, (pk - eq) / pk * 100.0)
            out[lbl] = {
                "trades": len(sub_t),
                "wr": round(len(w) / max(1, len(sub_t)) * 100.0, 1),
                "pf": pf,
                "net": round(sum(t["net_pnl"] for t in sub_t), 2),
                "mdd": round(mdd, 2),
            }
        return out

    configs = [
        (66.0, 2.2, 3, False, "v21.3 Q>=66.0"),
        (68.0, 2.2, 3, False, "v21.3 Q>=68.0"),
        (70.0, 2.2, 3, False, "v21.3 Q>=70.0 (CORE)"),
        (72.0, 2.2, 3, False, "v21.3 Q>=72.0"),
        (70.0, 2.2, 3, True,  "v21.3 Q>=70.0 + #24 Decoupled"),
    ]
    best_res = None
    best_cfg = None
    print("\n=== FIRST-30D (IN-SAMPLE) VS LAST-15D (OUT-OF-SAMPLE) WALK-FORWARD TABLE ===", flush=True)
    for q_cut, exp_rv, max_t, dec_unc, lbl in configs:
        r = run_simulation(cache, q_cutoff=q_cut, expiry_rvol_min=exp_rv, max_trades_day=max_t, v20_mode=False, prim_memo=memo, allow_decoupled_uncarded=dec_unc)
        sp = split_stats(r)
        is_s, oos_s = sp["IS_30D"], sp["OOS_15D"]
        print(
            f"[{lbl:28s}] ALL: N={r.get('trades',0):2d} WR={r.get('win_rate',0):4.1f}% PF={r.get('profit_factor',0):4.2f} Net={r.get('net_pnl',0):8.1f} DD={r.get('max_dd_pct',0):4.2f}% Sharpe={r.get('daily_sharpe',0):4.2f} "
            f"| IS(30d): N={is_s['trades']:2d} WR={is_s['wr']:4.1f}% PF={is_s['pf']:4.2f} Net={is_s['net']:7.1f} DD={is_s['mdd']:4.2f}% "
            f"| OOS(15d): N={oos_s['trades']:2d} WR={oos_s['wr']:4.1f}% PF={oos_s['pf']:4.2f} Net={oos_s['net']:7.1f} DD={oos_s['mdd']:4.2f}%",
            flush=True,
        )
        if q_cut == 70.0 and not dec_unc:
            best_res = r
            best_cfg = (q_cut, exp_rv, max_t)

    if best_res and best_res.get("trade_list"):
        print(f"\n--- TARGET PRODUCTION CANDIDATE BREAKDOWN: Q>={best_cfg[0]}, ExpRV>={best_cfg[1]}, MaxT={best_cfg[2]} ---")
        for d_lbl in ["LONG", "SHORT"]:
            lst = [x for x in best_res["trade_list"] if x["direction"] == d_lbl]
            w = sum(1 for x in lst if x["net_pnl"] > 0)
            gp = sum(x["net_pnl"] for x in lst if x["net_pnl"] > 0)
            gl = abs(sum(x["net_pnl"] for x in lst if x["net_pnl"] <= 0))
            print(f"  {d_lbl:24s}: N={len(lst):2d} | WR={w/max(1,len(lst))*100:5.1f}% | PF={(gp/gl if gl>0 else 9.99):4.2f} | Net=INR {sum(x['net_pnl'] for x in lst):8.2f}")
        by_eng = defaultdict(list)
        for t in best_res["trade_list"]:
            by_eng[t["engine"]].append(t)
        for eng, lst in sorted(by_eng.items()):
            w = sum(1 for x in lst if x["net_pnl"] > 0)
            net = sum(x["net_pnl"] for x in lst)
            gp = sum(x["net_pnl"] for x in lst if x["net_pnl"] > 0)
            gl = abs(sum(x["net_pnl"] for x in lst if x["net_pnl"] <= 0))
            print(f"  {eng:24s}: N={len(lst):2d} | WR={w/len(lst)*100:5.1f}% | PF={(gp/gl if gl>0 else 9.99):4.2f} | Net=INR {net:8.2f}")

        print("\n--- NOV 16 - NOV 26 RECENT TAPE TRACE ---")
        for d in best_res["daily"]:
            if d["date"] >= "2026-11-16":
                dt_trades = [f"{t['symbol']}({t['direction'][0]},{t['engine'][:8]},{t['net_pnl']:+.0f})" for t in best_res["trade_list"] if t["date"] == d["date"]]
                print(f"  {d['date']} [{d['expiry']:14s}] Trades={d['trades']} Net={d['net_pnl']:+8.2f} Eq={d['equity']:9.2f} | {', '.join(dt_trades)}")


if __name__ == "__main__":
    main()
