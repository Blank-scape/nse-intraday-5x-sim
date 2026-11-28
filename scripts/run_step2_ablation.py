"""
Step 2 - Zero-AI Backtest & Ablation against Locked Step 1 Baselines (v22.0).

Uses strictly the Step 0 Zero-Illusion Execution Model (`Open_{t+1}` entry, causal T-1
Ardia-Guidotti-Kroencke EDGE spread & Yang-Zhang volatility with split guard, 1.2x sell-side
asymmetry, 3-regime 2026 clock, exact Zerodha MIS statutory friction) plus T-1 20d >=0.65
correlation cluster slot veto & optional BNS Jump guard.
"""

from __future__ import annotations

import json
import math
import pickle
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

ROOT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT_DIR / "scripts"))

from intraday_core import (
    anti_ruin_throttle,
    compute_5m_primitives,
    compute_daily_atr_pct,
    compute_decoupled_macro,
    compute_sector_rankings,
    edge_spread,
    evaluate_predictability_shield_v21,
    evaluate_v21_engines,
    is_nse_expiry_day,
    realized_semivariance_and_bns_jump,
    simulate_next_open_trade,
    size_vol_parity_v21,
    yang_zhang_vol,
)
from intraday_core.baselines import summarize_baseline_trades
from run_v21_backtest import CACHE_PATH, SECTOR_IDX, UNIVERSE, df_to_bars, get_eu_open_ist_min

REPORT_PATH = ROOT_DIR / "cache" / "step2_ablation_report.json"


def _precompute_daily_features(bars_1d, all_dates):
    """Strictly causal T-1 daily ATR, Yang-Zhang vol, and 20d pairwise correlations (< date_str)."""
    atr_map = {}
    yz_map = {}
    adv_map = {}
    ret_series = {}

    for sym in UNIVERSE:
        if sym not in bars_1d:
            continue
        df1 = bars_1d[sym]
        dates_1d = [idx.strftime("%Y-%m-%d") for idx in df1.index]
        d_rows = [{"o": float(r["Open"]), "h": float(r["High"]), "l": float(r["Low"]), "c": float(r["Close"])} for _, r in df1.iterrows()]
        vols = [float(r.get("Volume", 0.0) or 0.0) for _, r in df1.iterrows()]
        rets = df1["Close"].pct_change()
        rets = rets.where(rets.abs() < 0.30, 0.0)
        ret_series[sym] = (dates_1d, rets)
        for i, d_str in enumerate(dates_1d):
            if i >= 15:
                atr_map[(sym, d_str)] = compute_daily_atr_pct(d_rows[:i], 14)
                yz = yang_zhang_vol(d_rows[:i], window=20)
                yz_map[(sym, d_str)] = yz if math.isfinite(yz) else 0.02
                adv_map[(sym, d_str)] = sum(vols[max(0, i - 20):i]) / max(1, min(20, i))

    # Build T-1 20d >=0.65 correlation peers per date
    corr_map = defaultdict(dict)
    for d_str in all_dates:
        cols = {}
        for sym, (d_list, r_ser) in ret_series.items():
            mask = [dt < d_str for dt in d_list]
            sub = r_ser[mask].dropna().tail(20)
            if len(sub) >= 15:
                cols[sym.replace(".NS", "")] = sub
        if len(cols) >= 2:
            cdf = pd.DataFrame(cols).corr()
            for s1 in cdf.columns:
                corr_map[d_str][s1] = {s2 for s2 in cdf.columns if s2 != s1 and np.isfinite(cdf.at[s1, s2]) and cdf.at[s1, s2] >= 0.65}
    return atr_map, yz_map, adv_map, corr_map


def run_ablation_variant(cache, label: str, prim_memo: dict, by_sym_date, all_dates, daily_feats, **cfg):
    atr_map, yz_map, adv_map, corr_map = daily_feats
    v22_mode = cfg.get("v22_mode", False)
    q_cutoff = cfg.get("q_cutoff", 70.0)
    use_corr_veto = cfg.get("use_corr_veto", False)
    use_bns_guard = cfg.get("use_bns_guard", False)
    engine_kwargs = {k: cfg[k] for k in ("fix_official_rank", "unstarve_q", "unlock_top3_trend", "unlock_e3_steady") if k in cfg}

    equity = 100000.0
    peak_eq = 100000.0
    trades = []
    cooldown_loss_until_ts = {}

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

        macro_prev = {m: by_sym_date[m][prev_date][-1]["c"] for m in ["^NSEI", "^NSEBANK", "^NSEMDCP50", "ES=F", "NQ=F", "DX-Y.NYB", "BZ=F", "^TNX", "INR=X"] if by_sym_date.get(m, {}).get(prev_date)}
        sec_prev = {sec: by_sym_date[isym][prev_date][-1]["c"] for sec, isym in SECTOR_IDX.items() if isym and by_sym_date.get(isym, {}).get(prev_date)}

        prev_gate = {}
        day_pnl = 0.0
        day_trades = []
        active_positions = []
        used_symbol_trades_today = defaultdict(int)
        rolling_pnls = [t["net_pnl"] for t in trades[-15:]]
        gw = sum(p for p in rolling_pnls if p > 0)
        gl = abs(sum(p for p in rolling_pnls if p < 0))
        rolling_pf = (gw / gl) if gl > 0 else 1.2

        for clock in [b["minutesIst"] for b in nifty_today]:
            if clock < 565 or clock > 875:
                continue
            active_positions = [p for p in active_positions if p["exit_min"] > clock]
            if len(day_trades) >= 3:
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
            nifty_chg_now = ((nifty_up_to[-1]["c"] - nifty_prev[-1]["c"]) / nifty_prev[-1]["c"]) * 100.0

            sec_chg_now = {}
            for sec, isym in SECTOR_IDX.items():
                sb_now = [b for b in by_sym_date.get(isym, {}).get(date_str, []) if b["minutesIst"] <= clock] if isym else []
                if isym and sb_now and sec in sec_prev and sec_prev[sec] > 0:
                    sec_chg_now[sec] = ((sb_now[-1]["c"] - sec_prev[sec]) / sec_prev[sec]) * 100.0
                else:
                    vals = [((by_sym_date[s][date_str][-1]["c"] - by_sym_date[s][prev_date][-1]["c"]) / by_sym_date[s][prev_date][-1]["c"]) * 100.0
                            for s, (sn, _, _) in UNIVERSE.items() if sn == sec and by_sym_date[s].get(date_str) and by_sym_date[s].get(prev_date)]
                    sec_chg_now[sec] = sum(vals) / len(vals) if vals else nifty_chg_now

            sec_analysis = compute_sector_rankings(sec_chg_now, nifty_chg_now)
            macro_quotes = {}
            for m_sym, pc in macro_prev.items():
                mb = [b for b in by_sym_date.get(m_sym, {}).get(date_str, []) if b["minutesIst"] <= clock]
                macro_quotes[m_sym] = ((mb[-1]["c"] - pc) / pc) * 100.0 if mb and pc > 0 else 0.0
            macro_dec = compute_decoupled_macro(macro_quotes, use_eu=(clock >= eu_open_min))

            consec_losses = 0
            for t in reversed(day_trades):
                if t["net_pnl"] < 0:
                    consec_losses += 1
                else:
                    break
            gate = evaluate_predictability_shield_v21(
                clock, date_str, nifty_up_to, mid_up_to, {"price": vix_c, "chgPct": vix_chg}, sec_analysis,
                {"daily_pnl_inr": day_pnl, "consec_losses": consec_losses}, prev_gate
            )
            prev_gate = gate
            if gate["regime"] == "CASH_SHIELD":
                continue

            max_slots_now = min(gate["core_slots"], throttle["max_slots"])
            if len(active_positions) >= max_slots_now:
                continue

            bar_candidates = []
            open_industries = {p["industry"] for p in active_positions}
            for sym, (sector, industry, mcap_cr) in UNIVERSE.items():
                short_sym = sym.replace(".NS", "")
                if any(p["symbol"] == short_sym for p in active_positions) or industry in open_industries or used_symbol_trades_today[short_sym] >= 1:
                    continue
                cur_ts = nifty_up_to[-1]["ts"]
                if short_sym in cooldown_loss_until_ts and cur_ts < cooldown_loss_until_ts[short_sym]:
                    continue
                if use_corr_veto:
                    peers = corr_map.get(date_str, {}).get(short_sym, set())
                else:
                    peers = set()

                sym_today = by_sym_date[sym].get(date_str, [])
                sym_prev = by_sym_date[sym].get(prev_date, [])
                today_closed = [b for b in sym_today if b["minutesIst"] <= clock]
                future_bars = [b for b in sym_today if b["minutesIst"] > clock]
                if len(today_closed) < 2 or len(future_bars) < 2:
                    continue

                pk = (sym, date_str, clock, eu_open_min)
                if pk in prim_memo:
                    prim = prim_memo[pk]
                else:
                    prev2 = [all_dates[d_idx - 2], prev_date] if d_idx >= 2 else [prev_date]
                    multi_prev = []
                    for pdk in prev2:
                        multi_prev.extend(by_sym_date[sym].get(pdk, []))
                    datr = atr_map.get((sym, date_str), 2.5)
                    prim = compute_5m_primitives(multi_prev + today_closed, date_str, sym_prev[-1]["c"] if sym_prev else sym_today[0]["o"], datr, eu_open_min)
                    prim_memo[pk] = prim
                if not prim:
                    continue

                cand = evaluate_v21_engines(
                    short_sym, prim, macro_dec, sec_analysis, gate,
                    thesis_card=None, expiry_type=expiry_type, is_fno=True,
                    sector=sector, industry=industry, mcap_cr=mcap_cr,
                    q_cutoff=q_cutoff, expiry_rvol_min=2.2, eu_open_min=eu_open_min,
                    v22_mode=v22_mode, **engine_kwargs,
                )
                if not cand:
                    continue
                if use_corr_veto and any(p["direction"] == cand["direction"] and p["symbol"] in peers for p in active_positions):
                    continue
                if use_bns_guard and not cand["is_mean_rev"] and len(today_closed) >= 6:
                    bns = realized_semivariance_and_bns_jump(today_closed[-12:])
                    if bns["jump_detected"] and abs(prim["ext_atr"]) >= 1.25:
                        continue

                gross_risk = gate["gross_risk"] * throttle["risk_mult"] * cand["macro_mult"]
                sized = size_vol_parity_v21(
                    cand["entry_ref"], cand["sl_px"], gross_risk,
                    max_leverage=throttle["max_leverage"], equity=equity,
                    wide_thesis=cand["wide_thesis"], daily_atr_pct=prim["daily_atr_pct"],
                    direction=cand["direction"], rem_atr_pct=cand["rem_atr_pct"], is_mean_rev=cand["is_mean_rev"],
                )
                if not sized["ok"]:
                    continue

                edge_s = 0.0
                edge_bars = (sym_prev + today_closed)[-30:]
                if len(edge_bars) >= 10:
                    es = edge_spread([b["o"] for b in edge_bars], [b["h"] for b in edge_bars], [b["l"] for b in edge_bars], [b["c"] for b in edge_bars])
                    if math.isfinite(es):
                        edge_s = es

                cand["qty"] = sized["qty"]
                cand["tgt_px"] = sized["t1_px"]
                cand["yz_vol"] = yz_map.get((sym, date_str), 0.02)
                cand["adv_shares"] = adv_map.get((sym, date_str), 250000.0)
                cand["edge_s"] = edge_s
                cand["future_bars"] = future_bars
                cand["signal_ts"] = cur_ts
                bar_candidates.append(cand)

            if not bar_candidates:
                continue
            bar_candidates.sort(key=lambda x: x["q_score"], reverse=True)
            c_best = bar_candidates[0]
            sim = simulate_next_open_trade(
                c_best, c_best["future_bars"], date_str, review_delay_bars=0,
                edge_s=c_best["edge_s"], yz_vol=c_best["yz_vol"], adv_shares=c_best["adv_shares"],
            )
            if not sim.get("traded"):
                continue

            sim["date"] = date_str
            sim["engine"] = c_best["engine"]
            trades.append(sim)
            day_trades.append(sim)
            day_pnl += sim["net_pnl"]
            equity += sim["net_pnl"]
            peak_eq = max(peak_eq, equity)
            used_symbol_trades_today[c_best["symbol"]] += 1
            active_positions.append({
                "symbol": c_best["symbol"], "industry": c_best["industry"],
                "direction": c_best["direction"], "exit_min": sim["exit_minutes_ist"],
            })
            if sim["net_pnl"] < 0:
                cooldown_loss_until_ts[c_best["symbol"]] = c_best["signal_ts"] + 36 * 3600

    split_idx = max(1, len(all_dates) // 2)
    summ = summarize_baseline_trades(trades, all_dates, split_idx)
    tot, is_s, oos_s = summ["total"], summ["is"], summ["oos"]
    print(
        f"{label:<22} | ALL: n={tot['trades']:3d} Net={tot['net_pnl']:8.2f} WR={tot['win_rate']:4.1f}% PF={tot['pf']:4.2f} Sh={tot['sharpe']:5.2f} DD={tot['max_dd_pct']:4.2f}% "
        f"| IS Sh={is_s['sharpe']:5.2f} | OOS: n={oos_s['trades']:3d} Net={oos_s['net_pnl']:8.2f} PF={oos_s['pf']:4.2f} Sh={oos_s['sharpe']:5.2f}"
    )
    return summ


def main():
    cache = pickle.loads(CACHE_PATH.read_bytes())
    bars_5m = {s: df_to_bars(df) for s, df in cache["bars_5m"].items()}
    by_sym_date = defaultdict(lambda: defaultdict(list))
    for sym, blist in bars_5m.items():
        for b in blist:
            by_sym_date[sym][b["dateStr"]].append(b)
    all_dates = sorted(by_sym_date["^NSEI"].keys())
    daily_feats = _precompute_daily_features(cache["bars_1d"], all_dates)
    memo_path = ROOT_DIR / "scripts" / "step2_prim_memo_tmp.pkl"
    memo = pickle.loads(memo_path.read_bytes()) if memo_path.exists() else {}

    variants = [
        ("V21_3_STRICT", dict(v22_mode=False, q_cutoff=70.0)),
        ("T1_OFF9_RANK_ONLY", dict(v22_mode=False, fix_official_rank=True, q_cutoff=70.0)),
        ("T2_UNSTARVE_Q_70", dict(v22_mode=False, fix_official_rank=True, unstarve_q=True, q_cutoff=70.0)),
        ("T3_CUTOFF_65_ONLY", dict(v22_mode=False, fix_official_rank=True, q_cutoff=65.0)),
        ("T4_TOP3_TREND_ONLY", dict(v22_mode=False, fix_official_rank=True, unlock_top3_trend=True, q_cutoff=70.0)),
        ("T5_E3_STEADY_ONLY", dict(v22_mode=False, fix_official_rank=True, unlock_e3_steady=True, q_cutoff=70.0)),
        ("T6_CORR065_ONLY", dict(v22_mode=False, fix_official_rank=True, use_corr_veto=True, q_cutoff=70.0)),
        ("T7_BNS_GUARD_ONLY", dict(v22_mode=False, fix_official_rank=True, use_bns_guard=True, q_cutoff=70.0)),
    ]
    out = {}
    for lbl, kw in variants:
        out[lbl] = run_ablation_variant(cache, lbl, memo, by_sym_date, all_dates, daily_feats, **kw)
        if not memo_path.exists():
            memo_path.write_bytes(pickle.dumps(memo))
    REPORT_PATH.write_text(json.dumps(out, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
