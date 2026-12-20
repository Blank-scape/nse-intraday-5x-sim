"""Unit tests for Phase 6 6-gate anti-overfitting promotion gatekeeper."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR / "scripts"))
sys.path.insert(0, str(ROOT_DIR / "scripts" / "research"))

from promotion_gate import evaluate_6_gates


def test_promotion_gate_promote_all_6_pass():
    cand = {
        "name": "SYNTH_STRONG",
        "dataset_kind": "daily",
        "N": 220,
        "PF": 1.65,
        "Net": 85000.0,
        "oos_pf": 1.48,
        "oos_net": 18000.0,
        "cv_fold_pfs": [1.35, 1.52, 1.28, 1.60, 1.41, 1.30],
        "DSR": 0.92,
        "slip2x_pf": 1.35,
        "lat5s_net": 78000.0,
        "DropTop10_PF": 1.22,
        "neighbor_pfs": [1.30, 1.45, 1.55, 1.40, 1.25],
    }
    res = evaluate_6_gates(cand)
    assert res["passed_count"] == 6
    assert res["verdict"] == "PROMOTE"


def test_promotion_gate_watchlist_and_reject():
    watch = {
        "name": "SYNTH_WATCH",
        "dataset_kind": "daily",
        "N": 220,
        "PF": 1.55,
        "Net": 50000.0,
        "oos_pf": 1.06,  # fails G1
        "oos_net": 2000.0,
        "cv_fold_pfs": [1.4, 1.8, 1.6, 1.06],
        "DSR": 0.96,
        "slip2x_pf": 1.32,
        "lat5s_net": 45000.0,
        "DropTop10_PF": 1.15,
        "neighbor_pfs": [1.22, 1.30, 1.10, 1.35, 1.25],
    }
    r_w = evaluate_6_gates(watch)
    assert r_w["passed_count"] == 5
    assert r_w["verdict"] == "WATCHLIST"

    rej = {
        "name": "SYNTH_WEAK",
        "dataset_kind": "5m",
        "N": 20,
        "PF": 0.85,
        "Net": -1500.0,
        "DSR": 0.05,
        "slip2x_pf": 0.50,
        "lat5s_net": -2000.0,
        "DropTop10_PF": 0.40,
    }
    r_r = evaluate_6_gates(rej)
    assert r_r["passed_count"] == 0
    assert r_r["verdict"] == "REJECT"
