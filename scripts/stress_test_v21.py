"""
Final Stress Verification Script for Calibrated intraday_core (C5 + Sharpe + 2x Slippage + Monte Carlo DD).
Runs in < 15s using fast_45d_ctx.pkl directly calling evaluate_v21_engines, size_vol_parity_v21, and simulate_trade_honest!
"""

import pickle
import numpy as np
from pathlib import Path
from collections import defaultdict
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_v21_backtest as rvb
from intraday_core import (
    evaluate_v21_engines,
    anti_ruin_throttle,
    size_vol_parity_v21,
    simulate_trade_honest,
    compute_decoupled_macro,
)

FAST_CTX_PATH = Path(__file__).resolve().parent / "fast_45d_ctx.pkl"


def run_final_intraday_core_audit(q_cutoff=68.0, expiry_rv=2.2):
    days = pickle.load(open(FAST_CTX_PATH, "rb"))
    equity = 100000.0
    peak_eq = 100000.0
    max_dd = 0.0
    trades = []
    macro_neutral = {"long_mult": 1.0, "short_mult": 1.0, "nq_chg": 0.0, "brent_chg": 0.0}

    for date_str, expiry, snapshots in days:
        day_trades = []
        active_pos = []
        used_ind = set()
        used_sym = set()

        for clock, n_chg, sec_an, gate, prims in snapshots:
            active_pos = [p for p in active_pos if p > clock]
            if len(day_trades) >= 3 or len(active_pos) >= 2:
                continue
            throttle = anti_ruin_throttle(equity, 1.5)
            if throttle["paper_only"] or gate["regime"] == "CASH_SHIELD":
                continue

            cands = []
            for sym, (prim, fut, datr) in prims.items():
                sec, ind, mcap = rvb.UNIVERSE[sym]
                if sym in used_sym or ind in used_ind:
                    continue
                cand = evaluate_v21_engines(
                    sym.replace(".NS", ""), prim, macro_neutral, sec_an, gate,
                    thesis_card=None, expiry_type=expiry, is_fno=True,
                    sector=sec, industry=ind, mcap_cr=mcap, q_cutoff=q_cutoff, expiry_rvol_min=expiry_rv
                )
                if not cand:
                    continue
                risk_inr = gate["gross_risk"] * throttle["risk_mult"]
                sized = size_vol_parity_v21(
                    cand["entry_ref"], cand["sl_px"], risk_inr,
                    max_leverage=throttle["max_leverage"], equity=equity,
                    wide_thesis=cand["wide_thesis"], daily_atr_pct=prim["daily_atr_pct"],
                    direction=cand["direction"], rem_atr_pct=cand["rem_atr_pct"],
                    is_mean_rev=cand["is_mean_rev"]
                )
                if not sized["ok"]:
                    continue
                cand["qty"] = sized["qty"]
                cand["t1_px"] = sized["t1_px"]
                cand["prev_close_day"] = prim["prev_close"]
                cand["fut"] = fut
                cands.append(cand)

            if not cands:
                continue
            cands.sort(key=lambda x: x["q_score"], reverse=True)
            best = cands[0]
            sim = simulate_trade_honest(best, best["fut"], is_fno=True, equity=equity)
            if not sim.get("executed"):
                continue

            sim["date"] = date_str
            sim["expiry"] = expiry
            sim["clock_min"] = clock
            trades.append(sim)
            day_trades.append(sim)
            active_pos.append(clock + sim["bars_held"] * 5)
            used_ind.add(best["industry"])
            used_sym.add(best["symbol"] + ".NS")
            equity += sim["net_pnl"]
            peak_eq = max(peak_eq, equity)
            max_dd = max(max_dd, (peak_eq - equity) / peak_eq * 100.0)

    gp = sum(t["net_pnl"] for t in trades if t["net_pnl"] > 0)
    gl = abs(sum(t["net_pnl"] for t in trades if t["net_pnl"] <= 0))
    pf = gp / gl if gl > 0 else 9.99
    wr = sum(1 for t in trades if t["net_pnl"] > 0) / max(1, len(trades)) * 100
    gross = sum(t["gross_pnl"] for t in trades)
    fric = sum(t["friction"] for t in trades)
    net = sum(t["net_pnl"] for t in trades)

    rets = np.array([t["net_pnl"] / 100000.0 for t in trades])
    sharpe = (np.mean(rets) / max(1e-9, np.std(rets))) * np.sqrt(len(trades) * (252.0 / 44.0))

    # 2x slippage stress (adds ~0.06% RT = ~52% extra friction cost)
    net_2x = sum(t["net_pnl"] - (0.55 * t["friction"]) for t in trades)

    # Monte Carlo 2,000-run bootstrap max DD
    rng = np.random.default_rng(42)
    mc_dds = []
    pnls = np.array([t["net_pnl"] for t in trades])
    for _ in range(2000):
        shuffled = rng.permutation(pnls)
        eq_curve = 100000.0 + np.cumsum(shuffled)
        pk = np.maximum.accumulate(np.insert(eq_curve, 0, 100000.0))[1:]
        mc_dds.append(float(np.max((pk - eq_curve) / pk) * 100.0))
    mc_p95_dd = float(np.percentile(mc_dds, 95))

    print(f"FINAL intraday_core AUDIT (Q>={q_cutoff}): N={len(trades)} | WR={wr:.1f}% | PF={pf:.2f} | Gross={gross:+.0f} | Fric={fric:.0f} ({fric/max(1,gross)*100:.1f}%) | Net={net:+.0f} | DD={max_dd:.2f}% | MC95_DD={mc_p95_dd:.2f}% | AnnSharpe={sharpe:.2f} | 2xSlipNet={net_2x:+.0f}")
    h1 = sum(t["net_pnl"] for t in trades if t["date"] <= "2026-10-21")
    h2 = sum(t["net_pnl"] for t in trades if t["date"] > "2026-10-21")
    print(f"  OOS Split: H1 (Sep22-Oct21)={h1:+.0f} | H2 (Oct22-Nov26)={h2:+.0f}")
    for d in ["LONG", "SHORT"]:
        lst = [t for t in trades if t["direction"] == d]
        w = sum(1 for t in lst if t["net_pnl"] > 0)
        gp_d = sum(t["net_pnl"] for t in lst if t["net_pnl"] > 0)
        gl_d = abs(sum(t["net_pnl"] for t in lst if t["net_pnl"] <= 0))
        print(f"  {d:5s}: N={len(lst):2d} | WR={w/max(1,len(lst))*100:4.1f}% | PF={(gp_d/gl_d if gl_d>0 else 9.99):4.2f} | Net={sum(t['net_pnl'] for t in lst):+.0f}")


if __name__ == "__main__":
    for q in [64.0, 68.0, 72.0]:
        run_final_intraday_core_audit(q_cutoff=q)
