"""
Step 4 - Statistical Meta-Labeling, Beta Calibration & AgACI Conformal Bands (v22.0).

Pure NumPy / SciPy implementations (zero sklearn/mapie dependency drift):
1. 5-feature L2-regularized Logistic Meta-Labeler (rvol_tod, yz_vol_pct, edge_bps, ats_z, idx_rel_ret_pct).
2. 3-parameter Beta Calibration (Kull et al., AISTATS 2017) with small-sample shrinkage toward identity.
3. AgACI (Zaffran et al., 2022) multi-gamma online Adaptive Conformal Inference return intervals.
4. Expected Calibration Error (ECE) & Brier score helpers + strictly purged walk-forward splitter.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
from scipy.optimize import minimize


def _sigmoid(z: np.ndarray) -> np.ndarray:
    zc = np.clip(z, -25.0, 25.0)
    return 1.0 / (1.0 + np.exp(-zc))


def extract_5_meta_features(
    rvol_tod: float,
    yz_vol_pct: float,
    edge_bps: float,
    ats_z: float,
    idx_rel_ret_pct: float,
    idx_rel_scale: float = 0.85,
) -> List[float]:
    """Canonical 5-feature vector matching Quant_Daily_Cache & Apps Script inference."""
    rv = max(0.2, min(8.0, float(rvol_tod)))
    yz = max(0.2, min(10.0, float(yz_vol_pct)))
    ed = max(0.0, min(80.0, float(edge_bps)))
    az = max(-4.0, min(4.0, float(ats_z)))
    rel = max(-6.0, min(6.0, float(idx_rel_ret_pct))) * float(idx_rel_scale)  # zero-mean shrinkage (0.85x)
    return [rv, yz, ed, az, rel]


def fit_meta_logistic(
    X: np.ndarray,
    y: np.ndarray,
    l2: float = 2.5,
    lr: float = 0.08,
    steps: int = 350,
) -> Dict[str, Any]:
    """Fit L2-regularized 5-feature logistic regression with strictly training-split scaling."""
    X_arr = np.asarray(X, dtype=float)
    y_arr = np.asarray(y, dtype=float)
    n_obs = len(X_arr)
    n_feat = X_arr.shape[1] if X_arr.ndim == 2 else 5
    base_rate = float(np.mean(y_arr)) if n_obs > 0 else 0.5

    if n_obs < 20 or len(np.unique(y_arr)) < 2:
        return {
            "weights": [0.0] * n_feat,
            "intercept": round(math.log(max(1e-4, min(1 - 1e-4, base_rate)) / (1.0 - max(1e-4, min(1 - 1e-4, base_rate)))), 5),
            "means": [0.0] * n_feat,
            "stds": [1.0] * n_feat,
            "base_rate": round(base_rate, 4),
            "sample_n": int(n_obs),
            "status": "NEUTRAL_WARMUP",
        }

    means = X_arr.mean(axis=0)
    stds = np.where(X_arr.std(axis=0) > 1e-8, X_arr.std(axis=0), 1.0)
    Xn = (X_arr - means) / stds
    w = np.zeros(n_feat, dtype=float)
    b = math.log(max(1e-4, min(1 - 1e-4, base_rate)) / (1.0 - max(1e-4, min(1 - 1e-4, base_rate))))
    n_f = float(n_obs)

    for _ in range(steps):
        p = _sigmoid(Xn @ w + b)
        err = p - y_arr
        grad_w = (Xn.T @ err) / n_f + (l2 / n_f) * w
        grad_b = float(err.mean())
        w -= lr * grad_w
        b -= lr * grad_b

    return {
        "weights": [round(float(v), 5) for v in w],
        "intercept": round(float(b), 5),
        "means": [round(float(v), 5) for v in means],
        "stds": [round(float(v), 5) for v in stds],
        "base_rate": round(base_rate, 4),
        "sample_n": int(n_obs),
        "status": "FITTED_L2" if n_obs >= 50 else "SHADOW_LOW_N",
    }


def predict_meta_proba(X: np.ndarray, model: Dict[str, Any]) -> np.ndarray:
    X_arr = np.asarray(X, dtype=float)
    if X_arr.ndim == 1:
        X_arr = X_arr.reshape(1, -1)
    means = np.asarray(model["means"], dtype=float)
    stds = np.where(np.asarray(model["stds"], dtype=float) > 1e-8, np.asarray(model["stds"], dtype=float), 1.0)
    w = np.asarray(model["weights"], dtype=float)
    b = float(model.get("intercept", 0.0))
    Xn = (X_arr - means) / stds
    return np.clip(_sigmoid(Xn @ w + b), 1e-4, 1.0 - 1e-4)


def fit_beta_calibration(
    raw_probs: Sequence[float],
    y_true: Sequence[float],
    prior_strength: float = 25.0,
) -> Dict[str, Any]:
    """
    Fit 3-parameter Beta Calibration (Kull et al., AISTATS 2017):
        logit(p_cal) = a * ln(p) - b * ln(1 - p) + c
    with non-negative constraints (a >= 0, b >= 0) and shrinkage toward identity (a=1, b=1, c=0)
    proportional to `prior_strength / n` so small samples (<100-200) never overfit.
    """
    p = np.clip(np.asarray(raw_probs, dtype=float), 1e-4, 1.0 - 1e-4)
    y = np.asarray(y_true, dtype=float)
    n = len(p)
    if n < 25 or len(np.unique(y)) < 2:
        return {"a": 1.0, "b": 1.0, "c": 0.0, "sample_n": int(n), "status": "SHADOW_WARMUP"}

    ln_p = np.log(p)
    ln_1mp = np.log(1.0 - p)
    reg = float(prior_strength) / max(1.0, float(n))

    def _loss(params: np.ndarray) -> float:
        a, b, c = params
        z = a * ln_p - b * ln_1mp + c
        q = _sigmoid(z)
        nll = -float(np.mean(y * np.log(np.clip(q, 1e-7, 1.0)) + (1.0 - y) * np.log(np.clip(1.0 - q, 1e-7, 1.0))))
        shrink = reg * ((a - 1.0) ** 2 + (b - 1.0) ** 2 + (c - 0.0) ** 2)
        return nll + shrink

    res = minimize(
        _loss,
        x0=np.array([1.0, 1.0, 0.0], dtype=float),
        bounds=[(0.0, 5.0), (0.0, 5.0), (-4.0, 4.0)],
        method="L-BFGS-B",
    )
    a, b, c = [float(v) for v in res.x] if res.success else (1.0, 1.0, 0.0)
    return {
        "a": round(a, 5),
        "b": round(b, 5),
        "c": round(c, 5),
        "sample_n": int(n),
        "status": "BETA_CALIBRATED" if n >= 100 else "BETA_SHRUNK_SHADOW",
    }


def apply_beta_calibration(raw_probs: Sequence[float] | float, beta_params: Dict[str, Any]) -> np.ndarray | float:
    scalar = np.isscalar(raw_probs)
    p = np.clip(np.asarray(raw_probs, dtype=float), 1e-4, 1.0 - 1e-4)
    a = float(beta_params.get("a", 1.0))
    b = float(beta_params.get("b", 1.0))
    c = float(beta_params.get("c", 0.0))
    z = a * np.log(p) - b * np.log(1.0 - p) + c
    out = np.clip(_sigmoid(z), 1e-4, 1.0 - 1e-4)
    return float(out.item()) if scalar else out


def brier_and_ece(probs: Sequence[float], y_true: Sequence[float], n_bins: int = 5) -> Dict[str, float]:
    p = np.clip(np.asarray(probs, dtype=float), 0.0, 1.0)
    y = np.asarray(y_true, dtype=float)
    if len(p) == 0:
        return {"brier": 0.0, "ece": 0.0}
    brier = float(np.mean((p - y) ** 2))
    edges = np.linspace(0.0, 1.0, n_bins + 1)
    ece = 0.0
    n = float(len(p))
    for i in range(n_bins):
        mask = (p >= edges[i]) & (p <= edges[i + 1] if i == n_bins - 1 else p < edges[i + 1])
        cnt = int(np.sum(mask))
        if cnt > 0:
            ece += (cnt / n) * abs(float(np.mean(p[mask])) - float(np.mean(y[mask])))
    return {"brier": round(brier, 5), "ece": round(ece, 5)}


class AgaciConformalTracker:
    """
    Multi-expert Adaptive Conformal Inference (AgACI, Zaffran et al. 2022) for 1D return bands.

    Maintains `K` parallel Adaptive Conformal Inference (ACI) trajectories across learning rates
    `gammas` and aggregates their adaptive alpha levels via online Hedge weighting on pinball loss.
    Strictly causal: `predict_interval(center)` uses only resolved past residuals; `update(y_obs)` runs
    strictly post-trade.
    """

    def __init__(
        self,
        alpha: float = 0.20,
        gammas: Sequence[float] = (0.005, 0.015, 0.03, 0.06, 0.12),
        window: int = 80,
        eta: float = 0.05,
    ):
        self.alpha = float(alpha)
        self.gammas = [float(g) for g in gammas]
        self.window = max(10, int(window))
        self.eta = float(eta)
        self.alphas = [self.alpha for _ in self.gammas]
        self.weights = [1.0 / len(self.gammas) for _ in self.gammas]
        self.residuals: List[float] = []
        self.coverage_history: List[int] = []

    def effective_alpha(self) -> float:
        a = sum(w * al for w, al in zip(self.weights, self.alphas))
        return float(max(0.01, min(0.95, a)))

    def current_radius(self) -> float:
        if len(self.residuals) < 5:
            return 1.50  # neutral conservative fallback half-width in R multiples
        q_level = max(0.0, min(1.0, 1.0 - self.effective_alpha()))
        return float(np.quantile(np.asarray(self.residuals[-self.window:], dtype=float), q_level))

    def predict_interval(self, center: float = 0.0) -> Tuple[float, float]:
        rad = self.current_radius()
        return round(center - rad, 3), round(center + rad, 3)

    def update(self, y_obs: float, center: float = 0.0) -> Dict[str, Any]:
        score = abs(float(y_obs) - float(center))
        lo, hi = self.predict_interval(center)
        covered = 1 if (lo <= y_obs <= hi) else 0
        self.coverage_history.append(covered)

        if len(self.residuals) >= 5:
            buf = np.asarray(self.residuals[-self.window:], dtype=float)
            new_weights = []
            for idx, (g, al, w) in enumerate(zip(self.gammas, self.alphas, self.weights)):
                rad_k = float(np.quantile(buf, max(0.0, min(1.0, 1.0 - max(0.01, min(0.95, al))))))
                err_k = 1.0 if score > rad_k else 0.0
                # Pinball-style miss penalty around target coverage (1 - alpha)
                loss_k = abs(err_k - self.alpha)
                self.alphas[idx] = max(0.01, min(0.95, al + g * (self.alpha - err_k)))
                new_weights.append(w * math.exp(-self.eta * loss_k))
            w_sum = sum(new_weights)
            if w_sum > 1e-12:
                self.weights = [nw / w_sum for nw in new_weights]

        self.residuals.append(score)
        if len(self.residuals) > self.window * 2:
            self.residuals = self.residuals[-self.window:]

        return {"covered": bool(covered), "lo": lo, "hi": hi, "eff_alpha": round(self.effective_alpha(), 4)}

    def summary(self) -> Dict[str, Any]:
        emp_cov = (sum(self.coverage_history) / len(self.coverage_history)) if self.coverage_history else (1.0 - self.alpha)
        rad = self.current_radius()
        return {
            "alpha": round(self.alpha, 3),
            "eff_alpha": round(self.effective_alpha(), 4),
            "target_cov": round(1.0 - self.alpha, 3),
            "emp_cov": round(emp_cov, 4),
            "radius_r": round(rad, 3),
            "sample_n": len(self.residuals),
            "status": "AGACI_ACTIVE" if len(self.residuals) >= 20 else "SHADOW_WARMUP",
        }
