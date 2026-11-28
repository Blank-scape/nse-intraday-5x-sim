"""
Step 4 - Anchored Purged Walk-Forward Meta-Labeling, Beta Calibration & AgACI Study.

Generates Step-2 (`T1_OFF9_RANK_ONLY`) trades across the 45-day NSE cache on the Step 0
Zero-Illusion Harness, extracts strictly causal entry-time features (`rvol_tod`, `yz_vol_pct`,
`edge_bps`, `ats_z`, `idx_rel_ret_pct`), and evaluates strictly out-of-sample with a 1-session
purge gap between train and test folds.
"""

from __future__ import annotations

import json
import math
import pickle
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

ROOT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT_DIR / "scripts"))

from intraday_core import (
    AgaciConformalTracker,
    anti_ruin_throttle,
    apply_beta_calibration,
    brier_and_ece,
    compute_5m_primitives,
    compute_decoupled_macro,
    compute_sector_rankings,
    edge_spread,
    evaluate_predictability_shield_v21,
    evaluate_v21_engines,
    extract_5_meta_features,
    fit_beta_calibration,
    fit_meta_logistic,
    is_nse_expiry_day,
    predict_meta_proba,
    simulate_next_open_trade,
    size_vol_parity_v21,
)
from run_step2_ablation import _precompute_daily_features
from run_v21_backtest import CACHE_PATH, SECTOR_IDX, UNIVERSE, df_to_bars, get_eu_open_ist_min

REPORT_PATH = ROOT_DIR / "cache" / "step4_calibration_report.json"


def collect_step2_trades_with_features():
    cache = pickle.loads(CACHE_PATH.read_bytes())
    bars_5m = {s: df_to_bars(df) for s, df in cache["bars_5m"].items()}
    bars_1d = cache["bars_1d"]
    by_sym_date = defaultdict(lambda: defaultdict(list))
    for sym, blist in bars_5m.items():
        for b in blist:
            by_sym_date[sym][b["dateStr"]].append(b)
    all_dates = sorted(by_sym_date["^NSEI"].keys())
    atr_map, yz_map, adv_map, _ = _precompute_daily_features(bars_1d, all_dates)

    # Precompute causal T-1 volume z-score proxy (ATS proxy on historical Yahoo daily bars)
    volz_map = {}
    for sym, df1 in bars_1d.items():
        d_list = [idx.strftime("%Y-%m-%d") for idx in df1.index]
        vols = df1["Volume"].values.astype(float)
        for i, d_str in enumerate(d_list):
            if i >= 21:
                mu = float(np.mean(vols[i - 21:i - 1]))
                sd = float(np.std(vols[i - 21:i - 1]))
                volz_map[(sym, d_str)] = (vols[i - 1] - mu) / sd if sd > 1e-6 else 0.0

    equity = 100000.0
    peak_eq = 100000.0
    records = []
    cooldown_loss_until_ts = {}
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

        macro_prev = {m: by_sym_date[m][prev_date][-1]["c"] for m in ["^NSEI", "^NSEBANK", "^NSEMDCP50", "ES=F", "NQ=F", "DX-Y.NYB", "BZ=F", "^TNX", "INR=X"] if by_sym_date.get(m, {}).get(prev_date)}
        sec_prev = {sec: by_sym_date[isym][prev_date][-1]["c"] for sec, isym in SECTOR_IDX.items() if isym and by_sym_date.get(isym, {}).get(prev_date)}

        prev_gate = {}
        day_pnl = 0.0
        day_trades = []
        active_positions = []
        used_symbol_trades_today = defaultdict(int)
        rolling_pnls = [t["net_pnl"] for t in records[-15:]]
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
                    q_cutoff=70.0, expiry_rvol_min=2.2, eu_open_min=eu_open_min,
                    fix_official_rank=True, unstarve_q=False, unlock_top3_trend=False,
                )
                if not cand:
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

                yz_v = yz_map.get((sym, date_str), 0.02)
                ats_z = volz_map.get((sym, date_str), 0.0)
                idx_rel = (prim["day_pct"] - nifty_chg_now) * (1.0 if cand["direction"] == "LONG" else -1.0)
                cand["features"] = extract_5_meta_features(prim["rvol_tod"], yz_v * 100.0, edge_s * 10000.0, ats_z, idx_rel)
                cand["qty"] = sized["qty"]
                cand["tgt_px"] = sized["t1_px"]
                cand["sl_dist"] = abs(cand["entry_ref"] - cand["sl_px"])
                cand["yz_vol"] = yz_v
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

            r_mult = sim["net_pnl"] / max(1.0, c_best["qty"] * c_best["sl_dist"])
            rec = {
                "date_idx": d_idx,
                "date": date_str,
                "symbol": c_best["symbol"],
                "direction": c_best["direction"],
                "q_score": c_best["q_score"],
                "features": c_best["features"],
                "net_pnl": sim["net_pnl"],
                "y": 1.0 if sim["net_pnl"] > 0 else 0.0,
                "r_mult": round(r_mult, 3),
            }
            records.append(rec)
            day_trades.append(rec)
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

    return records, all_dates


def run_purged_walkforward():
    records, all_dates = collect_step2_trades_with_features()
    n_tot = len(records)
    mid_date_idx = max(2, len(all_dates) // 2)
    # 1-session purge embargo between IS train (<= mid_date_idx - 1) and OOS test (>= mid_date_idx + 1)
    train_recs = [r for r in records if r["date_idx"] <= mid_date_idx - 1]
    oos_recs = [r for r in records if r["date_idx"] >= mid_date_idx + 1]

    X_tr = np.asarray([r["features"] for r in train_recs], dtype=float)
    y_tr = np.asarray([r["y"] for r in train_recs], dtype=float)
    X_oos = np.asarray([r["features"] for r in oos_recs], dtype=float)
    y_oos = np.asarray([r["y"] for r in oos_recs], dtype=float)

    meta = fit_meta_logistic(X_tr, y_tr, l2=2.5)
    p_tr_raw = predict_meta_proba(X_tr, meta)
    beta = fit_beta_calibration(p_tr_raw, y_tr, prior_strength=25.0)

    p_oos_raw = predict_meta_proba(X_oos, meta)
    p_oos_cal = apply_beta_calibration(p_oos_raw, beta)

    raw_metrics = brier_and_ece(p_oos_raw, y_oos)
    cal_metrics = brier_and_ece(p_oos_cal, y_oos)

    # Sequential online AgACI conformal tracker over resolved OOS trades (initialized causally on IS residuals)
    tracker = AgaciConformalTracker(alpha=0.20)
    center_r = float(np.median([r["r_mult"] for r in train_recs])) if train_recs else 0.5
    for r in train_recs:
        tracker.update(r["r_mult"], center=center_r)
    oos_cov_hits = 0
    oos_widths = []
    for r in oos_recs:
        lo, hi = tracker.predict_interval(center=center_r)
        oos_widths.append(hi - lo)
        res_u = tracker.update(r["r_mult"], center=center_r)
        if res_u["covered"]:
            oos_cov_hits += 1

    oos_emp_cov = (oos_cov_hits / len(oos_recs)) if oos_recs else 0.0
    out = {
        "total_trades": n_tot,
        "train_n": len(train_recs),
        "purge_embargo_sessions": 1,
        "oos_n": len(oos_recs),
        "oos_base_win_rate": round(float(np.mean(y_oos)), 4) if len(y_oos) else 0.0,
        "oos_raw_l2": raw_metrics,
        "oos_beta_cal": cal_metrics,
        "meta_model": meta,
        "beta_params": beta,
        "agaci_oos": {
            "target_cov": 0.80,
            "emp_cov": round(oos_emp_cov, 4),
            "mean_width_r": round(float(np.mean(oos_widths)), 3) if oos_widths else 0.0,
            "final_summary": tracker.summary(),
        },
        "shadow_only_recommendation": "SHADOW_LOGGING (awaiting n>=100-200 resolved live trades before hard gating)",
    }
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(f"STEP 4 CALIBRATION | IS n={len(train_recs)} -> OOS n={len(oos_recs)} (1d purge)")
    print(f"  OOS Raw L2    : Brier={raw_metrics['brier']} ECE={raw_metrics['ece']}")
    print(f"  OOS Beta-Cal  : Brier={cal_metrics['brier']} ECE={cal_metrics['ece']} | Beta={beta}")
    print(f"  OOS AgACI(80%): EmpCov={out['agaci_oos']['emp_cov']*100:.1f}% MeanWidth={out['agaci_oos']['mean_width_r']}R")
    return out


if __name__ == "__main__":
    run_purged_walkforward()
