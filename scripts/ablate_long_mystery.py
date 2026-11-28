"""
Diagnostic comparing why LONG had PF=2.16 in discover_nse_intraday_edge vs PF=0.76 in run_v21_backtest.
Tests:
1. Ranking key: Q_Score (heavy RVOL spike bias) vs Clean Trend Rank (narrow extension + ADX + SecRank) vs Random/First
2. Entry start time: 09:30 (OR15) vs 09:45 (OR30) vs RVOL ceiling (<= 3.5x to avoid 5m blowoff spikes)
3. Fixed T1=1.65R/1.85R vs rem_atr cap vs clean SL=0.48*DailyATR without -0.68R early cut!
"""

import pickle
from pathlib import Path
from collections import defaultdict
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_v21_backtest as rvb
from intraday_core import simulate_trade_honest


def run_ablation_matrix():
    with open(rvb.CACHE_PATH, "rb") as f:
        cache = pickle.load(f)

    # First print all 34 LONG trades from current Q>=68 run so we see EVERY LONG!
    res = rvb.run_simulation(cache, q_cutoff=68.0, expiry_rvol_min=2.2, max_trades_day=3, v20_mode=False)
    print("=== ALL 34 LONG TRADES IN CURRENT Q>=68 RUN ===")
    for t in res["trade_list"]:
        if t["direction"] == "LONG":
            hr, mn = t["clock_min"] // 60, t["clock_min"] % 60
            print(f"  {t['date']} {hr:02d}:{mn:02d} {t['symbol']:11s} {t['engine']:15s} Q={t['q_score']:4.1f} MFE={t['mfe_r']:4.2f} MAE={t['mae_r']:4.2f} Net={t['net_pnl']:+7.1f} | {t['exit_reason']}")

    print("\n=== ALL 36 SHORT TRADES IN CURRENT Q>=68 RUN ===")
    for t in res["trade_list"]:
        if t["direction"] == "SHORT":
            hr, mn = t["clock_min"] // 60, t["clock_min"] % 60
            print(f"  {t['date']} {hr:02d}:{mn:02d} {t['symbol']:11s} {t['engine']:15s} Q={t['q_score']:4.1f} MFE={t['mfe_r']:4.2f} MAE={t['mae_r']:4.2f} Net={t['net_pnl']:+7.1f} | {t['exit_reason']}")


if __name__ == "__main__":
    run_ablation_matrix()
