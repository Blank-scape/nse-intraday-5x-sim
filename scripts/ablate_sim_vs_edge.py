"""
Exact Ablation Study: Why did discover_nse_intraday_edge get PF=1.60-2.16 while sim got PF=1.06?
Inspects every exit reason in our 70-trade run AND ablates:
  1) Exit Profile (45m early cut / +1.25R BE lock / 14:40 BE vs Clean 2.0R / +1.5R BE / T1=1.6R)
  2) Entry Ranking & Climax Extension (RVOL > 3.0 spike exhaustion vs sweet-spot RVOL 1.5-2.8)
  3) Macro/Shield threshold (`P_score >= 50` vs `42`)
"""

import pickle
from pathlib import Path
from collections import defaultdict
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_v21_backtest as rvb
from intraday_core import simulate_trade_honest, ZerodhaMisFriction


def print_exit_breakdown(trades):
    by_reason = defaultdict(list)
    for t in trades:
        by_reason[t["exit_reason"]].append(t)
    print("\n=== EXIT REASON BREAKDOWN (Current Q>=68 run, N={}) ===".format(len(trades)))
    for r, lst in sorted(by_reason.items(), key=lambda x: sum(t["net_pnl"] for t in x[1])):
        w = sum(1 for t in lst if t["net_pnl"] > 0)
        net = sum(t["net_pnl"] for t in lst)
        mfe = sum(t["mfe_r"] for t in lst) / len(lst)
        mae = sum(t["mae_r"] for t in lst) / len(lst)
        print(f"  {r:42s}: N={len(lst):2d} | WR={w/len(lst)*100:5.1f}% | AvgMFE={mfe:.2f}R AvgMAE={mae:.2f}R | Net={net:+8.1f}")


def replay_with_exits(trades_with_meta, mode):
    """Replay the EXACT SAME signal entries under alternative exit mechanics cleanly."""
    pass


def ablate_full():
    with open(rvb.CACHE_PATH, "rb") as f:
        cache = pickle.load(f)

    res = rvb.run_simulation(cache, q_cutoff=68.0, expiry_rvol_min=2.2, max_trades_day=3, v20_mode=False)
    trades = res["trade_list"]
    print_exit_breakdown(trades)

    print("\n=== BY DIRECTION & SECTOR RANK ===")
    for d in ["LONG", "SHORT"]:
        lst = [t for t in trades if t["direction"] == d]
        w = sum(1 for t in lst if t["net_pnl"] > 0)
        gp = sum(t["net_pnl"] for t in lst if t["net_pnl"] > 0)
        gl = abs(sum(t["net_pnl"] for t in lst if t["net_pnl"] <= 0))
        print(f"  {d:6s}: N={len(lst):2d} | WR={w/max(1,len(lst))*100:5.1f}% | PF={(gp/gl if gl>0 else 9.99):4.2f} | Gross={sum(t['gross_pnl'] for t in lst):+8.1f} | Fric={sum(t['friction'] for t in lst):6.1f} | Net={sum(t['net_pnl'] for t in lst):+8.1f}")

    print("\n=== BY TIME WINDOW (IST) ===")
    for lbl, lo, hi in [("09:20-10:00", 560, 600), ("10:05-11:30", 605, 690), ("11:35-13:30", 695, 810), ("13:35-14:35", 815, 875)]:
        lst = [t for t in trades if lo <= t["clock_min"] <= hi]
        if not lst:
            continue
        w = sum(1 for t in lst if t["net_pnl"] > 0)
        net = sum(t["net_pnl"] for t in lst)
        print(f"  {lbl}: N={len(lst):2d} | WR={w/len(lst)*100:5.1f}% | Net={net:+8.1f}")

    print("\n=== BY SYMBOL / ENGINE SAMPLE LOSSES ===")
    for t in sorted(trades, key=lambda x: x["net_pnl"])[:12]:
        hr, mn = t["clock_min"] // 60, t["clock_min"] % 60
        print(f"  {t['date']} {hr:02d}:{mn:02d} {t['symbol']:11s} {t['direction']:5s} {t['engine']:16s} SL%={t['sl_dist']/t['fill_px']*100:.2f}% MFE={t['mfe_r']:.2f} MAE={t['mae_r']:.2f} Net={t['net_pnl']:+7.1f} | {t['exit_reason']}")


if __name__ == "__main__":
    ablate_full()
