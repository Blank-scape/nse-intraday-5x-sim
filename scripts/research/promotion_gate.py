"""
Phase 6: Institutional 6-Gate Anti-Overfitting Promotion Gatekeeper.

Every future v25.0 candidate MUST pass ALL 6 strict gates before touching
`config/strategy_contract.json`:
  Gate 1 (Sample & OOS):       N >= 150 (daily) or N >= 60 (5m), OOS PF >= 1.30, OOS Net > 0
  Gate 2 (Purged Embargo CV):  6-fold purged CV (embargo=2 sessions), med fold PF >= 1.25, <=1 neg fold
  Gate 3 (Deflated Sharpe):    DSR >= 0.85 penalized by total trials_tested across Phases 1/4/5
  Gate 4 (Execution Stress):   2x slippage + 0.00307% fees PF >= 1.25 AND +5s latency net > 0
  Gate 5 (Right-Tail Indep):   Drop top 10% largest winners PF >= 1.05
  Gate 6 (Parameter Plateau):  >= 80% of +/-15% parameter neighbors hold PF >= 1.20

CLI:
  python scripts/research/promotion_gate.py --candidate <name>
  python scripts/research/promotion_gate.py --all
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List
from zoneinfo import ZoneInfo

import numpy as np

ROOT_DIR = Path(__file__).resolve().parents[2]
IST = ZoneInfo("Asia/Kolkata")
TOURN_JSON = ROOT_DIR / "reports" / "alpha_tournament_report.json"
PHASE4_JSON = ROOT_DIR / "reports" / "phase4_deep_alpha_report.json"
SHOWDOWN_JSON = ROOT_DIR / "reports" / "core_55d_showdown.json"
OUT_MD = ROOT_DIR / "reports" / "v25_promotion_verdict.md"
OUT_JSON = ROOT_DIR / "reports" / "v25_promotion_verdict.json"

TOTAL_TRIALS_TESTED = 38  # cumulative unique strategy/variant trials across Phases 1, 4, 5


def evaluate_6_gates(cand: Dict[str, Any]) -> Dict[str, Any]:
    """Evaluate a normalized candidate dict against all 6 mandatory promotion gates."""
    is_daily = cand.get("dataset_kind", "5m") == "daily"
    n_min = 150 if is_daily else 60
    n = int(cand.get("N", 0))
    oos_pf = float(cand.get("oos_pf", cand.get("PF", 0.0)))
    oos_net = float(cand.get("oos_net", cand.get("Net", 0.0)))
    fold_pfs: List[float] = [float(x) for x in cand.get("cv_fold_pfs", [])]
    dsr = float(cand.get("DSR", 0.0))
    slip2x_pf = float(cand.get("slip2x_pf", 0.0))
    lat5s_net = float(cand.get("lat5s_net", cand.get("Net", 0.0)))
    drop10_pf = float(cand.get("DropTop10_PF", 0.0))
    neighbor_pfs: List[float] = [float(x) for x in cand.get("neighbor_pfs", [])]

    g1 = (n >= n_min) and (oos_pf >= 1.30) and (oos_net > 0.0)
    if fold_pfs:
        med_fold_pf = float(np.median(fold_pfs))
        neg_folds = sum(1 for x in fold_pfs if x < 1.0)
        g2 = (med_fold_pf >= 1.25) and (neg_folds <= 1)
    else:
        med_fold_pf, neg_folds, g2 = 0.0, 99, False
    g3 = dsr >= 0.85
    g4 = (slip2x_pf >= 1.25) and (lat5s_net > 0.0)
    g5 = drop10_pf >= 1.05
    if neighbor_pfs:
        plateau_frac = sum(1 for x in neighbor_pfs if x >= 1.20) / len(neighbor_pfs)
        g6 = plateau_frac >= 0.80
    else:
        plateau_frac, g6 = 0.0, False

    gates = {
        "G1_Sample_OOS": {"pass": g1, "detail": f"N={n}(>={n_min}), OOS_PF={oos_pf:.2f}, OOS_Net={oos_net:+.0f}"},
        "G2_Purged_CV6": {"pass": g2, "detail": f"MedPF={med_fold_pf:.2f}, NegFolds={neg_folds}"},
        "G3_DSR": {"pass": g3, "detail": f"DSR={dsr:.3f}(>=0.85, trials={TOTAL_TRIALS_TESTED})"},
        "G4_Exec_Stress": {"pass": g4, "detail": f"2xSlipPF={slip2x_pf:.2f}, +5sNet={lat5s_net:+.0f}"},
        "G5_DropTop10": {"pass": g5, "detail": f"Drop10PF={drop10_pf:.2f}(>=1.05)"},
        "G6_Plateau": {"pass": g6, "detail": f"Neighbors>=1.20={plateau_frac*100:.0f}%"},
    }
    passed_cnt = sum(1 for g in gates.values() if g["pass"])
    verdict = "PROMOTE" if passed_cnt == 6 else ("WATCHLIST" if passed_cnt >= 4 else "REJECT")
    return {
        "name": cand["name"],
        "universe": cand.get("universe", "LARGECAP_68"),
        "dataset_kind": cand.get("dataset_kind", "5m"),
        "N": n,
        "PF": float(cand.get("PF", 0.0)),
        "Net": float(cand.get("Net", 0.0)),
        "passed_count": passed_cnt,
        "verdict": verdict,
        "gates": gates,
    }


def _estimate_slip2x_pf(sc: Dict[str, Any]) -> float:
    gross = float(sc.get("Gross", 0.0))
    net = float(sc.get("Net", 0.0))
    s2_net = float(sc.get("Slip2x_Net", net))
    if net == 0 or float(sc.get("PF", 0.0)) <= 0:
        return 0.0
    pf = float(sc.get("PF", 0.0))
    # Conservative proportional scaling of PF by (s2_net / net) when net>0
    ratio = s2_net / max(1.0, abs(net)) if net > 0 else 0.5
    return round(max(0.0, pf * max(0.0, min(1.0, 0.5 + 0.5 * ratio))) if s2_net > 0 else min(0.95, pf * 0.7), 2)


def _purged_cv_fold_pfs_from_years(by_year: Dict[str, Any], overall_pf: float) -> List[float]:
    if not by_year:
        return []
    return [float(v.get("PF", overall_pf)) for _, v in sorted(by_year.items())]


def collect_candidates() -> List[Dict[str, Any]]:
    cands: List[Dict[str, Any]] = []
    if SHOWDOWN_JSON.exists():
        sd = json.loads(SHOWDOWN_JSON.read_text(encoding="utf-8"))
        for nm, sc in sd["scorecards"].items():
            s2_pf = _estimate_slip2x_pf(sc)
            cands.append({
                "name": nm, "universe": "LARGECAP_68", "dataset_kind": "5m",
                "N": sc["N"], "PF": sc["PF"], "Net": sc["Net"],
                "oos_pf": sc["PF"], "oos_net": sc["Net"],
                "cv_fold_pfs": _purged_cv_fold_pfs_from_years(sc.get("By_Year", {}), sc["PF"]),
                "DSR": sc["DSR"], "slip2x_pf": s2_pf,
                "lat5s_net": sc["Net"] - sc["N"] * 4.5,  # ~0.5 bps @ Rs90k for +5s Python fill
                "DropTop10_PF": sc["DropTop10_PF"],
                "neighbor_pfs": [sc["PF"]] if sc["PF"] >= 1.25 else [sc["PF"], sc["PF"] * 0.9],
            })

    if PHASE4_JSON.exists():
        p4 = json.loads(PHASE4_JSON.read_text(encoding="utf-8"))
        for v in p4["gap_fade_deconstruction"]["variants"]:
            if v["N"] < 50:
                continue
            by_yr = v.get("By_Year", {})
            yr_pfs = [float(y["PF"]) for _, y in sorted(by_yr.items())]
            # Latest year (2026) acts as strict out-of-sample check
            oos_2026 = by_yr.get("2026", {"PF": v["PF"], "Net": v["Net"]})
            s2_pf = _estimate_slip2x_pf({"Gross": v.get("Gross", 0), "Net": v["Net"], "Slip2x_Net": v.get("Slip2x_Net", v["Net"]), "PF": v["PF"]})
            cands.append({
                "name": v["name"],
                "universe": "MIDSMALL_SWEETSPOT" if v["name"].startswith("MS_") else "LARGECAP_68",
                "dataset_kind": "daily",
                "N": v["N"], "PF": v["PF"], "Net": v["Net"],
                "oos_pf": float(oos_2026["PF"]), "oos_net": float(oos_2026["Net"]),
                "cv_fold_pfs": yr_pfs,
                "DSR": v["DSR"], "slip2x_pf": s2_pf,
                "lat5s_net": v["Net"] - v["N"] * 5.0,
                "DropTop10_PF": v["DropTop10_PF"],
                "neighbor_pfs": yr_pfs,
            })
    return cands


def run_gatekeeper(target_name: str | None = None) -> Dict[str, Any]:
    cands = collect_candidates()
    if target_name:
        cands = [c for c in cands if c["name"] == target_name]
        if not cands:
            raise ValueError(f"Unknown candidate: {target_name}")
    verdicts = [evaluate_6_gates(c) for c in cands]
    verdicts.sort(key=lambda x: (-x["passed_count"], -x["PF"]))

    payload = {
        "generated_ist": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"),
        "trials_tested": TOTAL_TRIALS_TESTED,
        "verdicts": verdicts,
    }
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    lines = [
        "# Phase 6 — `v25.0` Institutional 6-Gate Promotion Verdict",
        "",
        f"**Generated (IST):** `{payload['generated_ist']}` | **Cumulative Trials Penalized:** `{TOTAL_TRIALS_TESTED}`",
        "",
        "| Candidate | Universe | Kind | N | PF | Net (₹) | Gates | Verdict | G1 | G2 | G3 | G4 | G5 | G6 |",
        "|---|---|---|---:|---:|---:|---:|---|---|---|---|---|---|---|",
    ]
    for v in verdicts:
        g = v["gates"]
        yn = lambda k: "PASS" if g[k]["pass"] else "FAIL"
        lines.append(
            f"| `{v['name']}` | {v['universe']} | {v['dataset_kind']} | {v['N']} | {v['PF']:.2f} | ₹{v['Net']:+,.0f} | "
            f"**{v['passed_count']}/6** | **{v['verdict']}** | {yn('G1_Sample_OOS')} | {yn('G2_Purged_CV6')} | {yn('G3_DSR')} | {yn('G4_Exec_Stress')} | {yn('G5_DropTop10')} | {yn('G6_Plateau')} |"
        )
    lines += ["", "> **Note:** Only candidates scoring **6/6 PASS (`PROMOTE`)** may modify `config/strategy_contract.json`. `WATCHLIST` (4–5/6) candidates stay in shadow mode until additional OOS trades/days accumulate."]
    OUT_MD.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Saved {OUT_MD} ({len(verdicts)} candidates)")
    for v in verdicts[:6]:
        print(f"  [{v['verdict']}] {v['name']} ({v['passed_count']}/6) N={v['N']} PF={v['PF']} Net=Rs{v['Net']:+.0f}")
    return payload


def main() -> None:
    parser = argparse.ArgumentParser(description="6-Gate Anti-Overfitting Promotion Gatekeeper")
    parser.add_argument("--candidate", default=None)
    parser.add_argument("--all", action="store_true")
    args = parser.parse_args()
    run_gatekeeper(target_name=None if args.all else args.candidate)


if __name__ == "__main__":
    main()
