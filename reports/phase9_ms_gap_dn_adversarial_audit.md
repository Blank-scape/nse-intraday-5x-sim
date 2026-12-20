# Phase 9 — Adversarial Stress Test on `MS_GAP_DN_ABOVE_50DMA`

**Date:** 2026-12-20 IST | **Cumulative Trials (DSR):** `62` (`Phases 1+4+5+8+9`)  
**Scope:** Pure research only (`scripts/research/` & `reports/`). Zero changes to `Code.gs`, `Contract_And_Tests.gs`, `SheetBridge.gs`, `appsscript.json`, `config/strategy_contract.json`, `clasp`, secrets, or scheduled tasks.

---

## 1. Clustering, Capital-Cap & Tail-Risk Audit (`scripts/research/stress_ms_gap_dn_v25.py`)

### 1.1 Top 10 Concurrent Uncapped Signal Dates (2023–2026, `977` trading days)

| Date | Concurrent Signals | Uncapped Net P&L (₹) |
|---|---:|---:|
| `2025-04-07` | **56** | +₹179,436.01 |
| `2026-03-02` | **17** | +₹32,541.00 |
| `2026-02-02` | **12** | +₹1,724.84 |
| `2024-08-05` | 7 | +₹12,464.35 |
| `2024-04-15` | 6 | +₹11,131.05 |
| `2025-06-13` | 5 | +₹7,829.16 |
| `2025-10-29` | 4 | -₹2,948.16 |
| `2024-01-23` | 4 | +₹123.68 |
| `2024-05-21` | 3 | -₹2,802.62 |
| `2025-04-28` | 3 | -₹1,047.17 |

**Key Finding:** Uncapped `N=330, PF=3.40, +₹304,982` was heavily skewed by **`2025-04-07`** (56 concurrent signals, `+₹179,436` = 59% of uncapped profit). Enforcing realistic `max 2–3 slots/day` + `max 1/sector` + real Zerodha MIS leverage margin cap eliminates single-day clustering distortion.

### 1.2 Capital-Capped & Gap-Through-Stop Stress (`MS_GAP_DN_ABOVE_50DMA`, `0.65×ATR` SL)

All capped rows rank strictly causally by deepest `Idiosyncratic_Gap_Z` (`Idio_ATR`) at `09:08` IEP, enforce `₹1L` equity margin cap across concurrent `09:15` slots with real Zerodha MIS leverage (`>= 4x`), and pay exact Zerodha 2026 MIS `0.00307%` + `ADV_TIERED_BPS` friction.

| Config | N | WR % | PF | Net (₹) | 2023 PF | 2024 PF | 2025 PF | 2026 PF | MC95 DD% | DSR (62) | GapThru | Avg/Max Margin |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `UNCAPPED_ALL` | 330 | 59.1% | 3.40 | +₹304,982 | 1.46 | 2.92 | 6.75 | 2.07 | 11.7% | 0.008 | 45 | — |
| `MAX2_SLOTS_NO_SEC_CAP` | 227 | 48.5% | 1.88 | +₹94,512 | 1.46 | 2.49 | 2.45 | 1.36 | 13.1% | 0.822 | 40 | — |
| **`MAX2_SLOTS_1PER_SEC`** | 221 | 48.4% | **1.89** | **+₹92,998** | 1.54 | 2.19 | 2.62 | 1.41 | **12.9%** | 0.830 | 38 | 12.5% / 28.3% |
| `MAX3_SLOTS_NO_SEC_CAP` | 243 | 48.6% | 1.87 | +₹100,595 | 1.46 | 2.50 | 2.30 | 1.37 | 13.1% | 0.853 | 42 | 13.9% / 38.4% |
| **`MAX3_SLOTS_1PER_SEC`** | 232 | 49.1% | **1.90** | **+₹97,810** | 1.54 | 2.29 | 2.29 | 1.53 | **12.3%** | **0.874** | 40 | 13.1% / 36.3% |
| `MAX2_1PER_SEC_HARSH_A` (SL-50bps) | 221 | 48.4% | 1.73 | +₹83,254 | 1.39 | 2.02 | 2.46 | 1.27 | 15.6% | 0.667 | 38 | 12.5% / 28.3% |
| `MAX2_1PER_SEC_HARSH_B` (0.5*(SL+Close)) | 221 | 48.4% | 1.50 | +₹65,928 | 1.21 | 1.50 | 2.25 | 1.20 | 22.4% | 0.346 | 38 | 12.5% / 28.3% |
| `MAX3_1PER_SEC_HARSH_A` (SL-50bps) | 232 | 49.1% | 1.73 | +₹87,564 | 1.39 | 2.10 | 2.14 | 1.39 | 15.0% | 0.725 | 40 | 13.1% / 36.3% |
| `MAX3_1PER_SEC_HARSH_B` (0.5*(SL+Close)) | 232 | 49.1% | 1.50 | +₹68,806 | 1.21 | 1.56 | 1.93 | 1.31 | 22.0% | 0.382 | 40 | 13.1% / 36.3% |

**Tail-Risk Verdict:** `MAX3_SLOTS_1PER_SEC` clears **6/6 gates** (`DSR=0.874`, `MedPF=1.90`, `NegFolds=0`, `2xSlipPF=1.68`, `Drop10PF=1.34`, `Neighbors>=1.20=100%`). Even under extreme **Harsh B** (`0.5*(SL+Close)` gap-through stop fill on all 40 gap-through trades), it remains profitable in **all 4 years** (`PF 1.50, +₹68,806, 2026 PF 1.31`).

### 1.3 Strict Causal Pre-Open Filing Check (`T-1 >= 15:30 IST` to `T < 09:08 IST`)
- Filings parsed (`REGULATORY_SHOCK`, `BLOCK_OVERHANG`, `GUIDANCE_CUT`, `EARNINGS`): **`3,051` rows** (`2026-06-22..2026-12-18`), mapping to `2,715` strictly causal `(symbol, T)` pairs (`306` pre-09:08/holiday, `986` intraday shifted to `T+1`, `1,748` post-15:30 shifted to `T+1`).
- **2026 Coverage Window (`>= 2026-06-22`):**
  - Unfiltered `BASE`: `N=36 | PF=1.36 | Net=+₹6,979.17`
  - Strict Causal Pre-09:08 `FILTERED`: **`N=19 | PF=1.74 | Net=+₹5,963.92`**
- **Interpretation:** Even without lookahead, causal negative-filing filtering **cut 10 stop-outs** (`ICICIGI`, `CEATLTD`, `BANDHANBNK`, `ANTHEM`, `DALBHARAT`, `TENNIND`, `IIFL`, `RBLBANK`, `JINDALSAW`, plus `OLECTRA`/`HBLENGINE` non-SL losers) and lifted PF `1.36 -> 1.74`, though it also skipped `GLENMARK +₹4,587` and halved sample size (`36 -> 19`).

---

## 2. Full 321-Ticker 60-Day 5m Execution Timing & Exit Study (`scripts/research/ms_gap_dn_5m_full.py`)

- **Dataset:** **`321 / 321` sweet-spot tickers downloaded** (`failed_syms: []`, `1,467,939` rows, `21.55 MB` gitignored `data/research/ms_5m_60d_full321.parquet`, `60` trading days `2026-09-22..2026-12-18`).
- **Yahoo `09:15` `v=0` Anomaly:** **`96.3%`** of `09:15` bars (`19,260` bars) print `Volume == 0`. Our guard retained all **`9 / 15`** `v=0` gap-down signals (15 raw signals across 12 active dates).
- **09:15 -> 09:20 Open Drift (Missed-Bounce Cost):** `mean = -6.4 bps`, `median = -21.7 bps`, `40.0%` bounced up by `09:20`.

### 2.1 Execution Timing & Exit Matrix (`CAPPED_2SLOTS_1SEC` | Fixed Integer Shares + Zerodha `0.00307%` + `ADV_TIERED_BPS`)

| Config | N | WR % | PF | Net (₹) | Friction (₹) | Avg Win (₹) | Avg Loss (₹) |
|---|---:|---:|---:|---:|---:|---:|---:|
| **`0915_OPEN_15BPS_FLAT1515`** | 13 | 46.2% | **1.35** | **+₹2,651** | ₹1,730 | +₹1,693 | -₹1,072 |
| `0915_OPEN_30BPS_FLAT1515` | 13 | 46.2% | **1.20** | **+₹1,632** | ₹1,731 | +₹1,621 | -₹1,156 |
| `0915_OPEN_15BPS_TRAIL15R` | 13 | 46.2% | 1.33 | +₹2,492 | ₹1,729 | +₹1,666 | -₹1,072 |
| `0915_OPEN_15BPS_TRAIL20R` | 13 | 46.2% | 1.33 | +₹2,492 | ₹1,729 | +₹1,666 | -₹1,072 |
| `0915_OPEN_15BPS_STAG65M` | 13 | 38.5% | 1.01 | +₹66 | ₹1,726 | +₹1,638 | -₹1,016 |
| `0920_OPEN_0BPS_FLAT1515` | 13 | 53.8% | **0.99** | **-₹101** | ₹1,696 | +₹966 | -₹1,144 |
| `0920_OPEN_15BPS_FLAT1515` | 13 | 53.8% | **0.85** | **-₹1,118** | ₹1,697 | +₹893 | -₹1,228 |
| `0920_OPEN_15BPS_TRAIL20R` | 13 | 53.8% | 0.85 | -₹1,118 | ₹1,697 | +₹893 | -₹1,228 |
| `0920_OPEN_15BPS_STAG65M` | 13 | 30.8% | **0.22** | **-₹6,461** | ₹1,690 | +₹458 | -₹921 |

*(Uncapped 15 signals confirm the exact same ranking: `0915_15BPS_FLAT1515` **`PF=1.48, +₹3,740`** vs `0915_30BPS_FLAT1515` `PF=1.30, +₹2,579` vs `0915_15BPS_TRAIL20R` `PF=1.43, +₹3,340` vs `0920_0BPS_FLAT1515` `PF=1.06, +₹463` vs `0920_15BPS_FLAT1515` `PF=0.91, -₹696`.)*

**Execution Takeaway:** This edge **MUST enter at `09:15:00` Open** (e.g., `09:08–09:12` IEP limit/ATO order) and **hold to `15:15`** (or `>= +2.0R` trail). Entering 5 minutes late at `09:20:00` cuts average winners from `+₹1,693` to `+₹966` (`-₹2,752` net), and a `65m` stagnation cut destroys mean-reversion recovery (`PF 1.35 -> 1.01`).

---

## 3. Symmetric Two-Way Mid/Smallcap Portfolio (`Long Gap-Dn + Short Gap-Up`)

### 3.1 Short Sleeve Selection (`MS_GAP_UP_SHORT_IDIO`, `0.65×ATR` SL, `max 2/day, 1/sec`)

| Short Variant | N | WR % | PF | Net (₹) | 2023 | 2024 | 2025 | 2026 | MC95 DD% | DSR (62) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `MS_GAP_UP_SHORT_ALL` | 602 | 44.0% | 1.28 | +₹93,090 | 1.40 | 1.66 | 1.38 | 0.81 | 26.1% | 0.554 |
| `MS_GAP_UP_SHORT_BELOW50DMA` | 255 | 43.5% | 1.08 | +₹12,756 | 1.43 | 0.96 | 1.47 | 0.68 | 40.7% | 0.030 |
| **`MS_GAP_UP_SHORT_ABV50_RET5GT6`** | 148 | 42.6% | **1.56** | **+₹38,102** | **2.86** | **1.64** | **1.51** | **1.00** | **12.1%** | 0.407 |

**Daily return correlation (`MS_GAP_DN_ABOVE_50DMA` Long vs `MS_GAP_UP_SHORT_ABV50_RET5GT6` Short):** **`-0.068`** (uncorrelated / slightly hedged).

### 3.2 Combined Two-Way Portfolio & 6-Gate Verdict (`promotion_gate.py`)

| Portfolio | N | WR % | PF | Net (₹) | 2023 | 2024 | 2025 | 2026 | MC95 DD% | DSR (62) | 6-Gate Verdict |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `TWOWAY_MAX2_1PER_SEC` | 352 | 46.3% | 1.79 | +₹129,848 | 1.95 | 2.09 | 2.24 | 1.20 | 13.0% | 0.973 | `5/6 WATCHLIST` (2026 PF 1.20 < 1.30) |
| **`TWOWAY_MAX3_1PER_SEC`** | **371** | **47.2%** | **1.81** | **+₹138,450** | **1.92** | **2.16** | **2.05** | **1.33** | **12.3%** | **0.987** | **`6/6 PROMOTE`** |
| `TWOWAY_MAX3_1PER_SEC_HARSH_A` (50bps SL) | 371 | 47.2% | 1.66 | +₹123,099 | 1.74 | 2.01 | 1.89 | 1.21 | 15.0% | 0.934 | `5/6 WATCHLIST` (OOS PF 1.21) |
| `TWOWAY_MAX3_1PER_SEC_HARSH_B` (0.5*(SL+Cl)) | 371 | 47.2% | 1.44 | +₹94,785 | 1.55 | 1.61 | 1.59 | 1.13 | 22.0% | 0.614 | `4/6 WATCHLIST` (OOS/DSR) |

`TWOWAY_MAX3_1PER_SEC` exact gate breakdown: `G1=PASS (N=371, OOS_PF=1.33, +₹18,809)` | `G2=PASS (MedPF=1.81, NegFolds=0, [1.24, 2.25, 2.74, 1.99, 1.64, 1.28])` | `G3=PASS (DSR=0.987, trials=62)` | `G4=PASS (2xSlipPF=1.61, +5sNet=+₹136,780)` | `G5=PASS (Drop10PF=1.32)` | `G6=PASS (Neighbors>=1.20=100%)`.

### 3.3 10,000x Block-Bootstrap Weekly Velocity Ladder (`block=5, horizon=252d`)

| Sleeve / Risk Tier | Trades/Wk | Med Weekly % | Med Ann % | Med MaxDD % | MC95 MaxDD % | P(DD>=25%) | P(DD>=30%) | P(DD>=40%) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **`TWOWAY_MAX3` @ `0.95%`** | 1.9 | +0.63% | +37.2% | 6.2% | 11.4% | 0.00% | 0.00% | 0.00% |
| **`TWOWAY_MAX3` @ `1.50%`** | 1.9 | +0.97% | +63.1% | 9.6% | 17.6% | 0.41% | 0.03% | 0.00% |
| **`TWOWAY_MAX3` @ `2.00%`** | 1.9 | **+1.25%** | **+87.1%** | 12.7% | **22.8%** | 2.95% | **0.79%** | 0.02% |
| `TWOWAY_MAX3` @ `4.00%` (Half-Kelly) | 1.9 | +2.22% | +203.1% | 24.3% | 41.3% | 46.25% | 25.72% | 6.22% |
| `TWOWAY_MAX3_HARSH_A` @ `1.50%` | 1.9 | +0.86% | +53.7% | 11.0% | 20.2% | 1.39% | 0.28% | 0.00% |
| `TWOWAY_MAX3_HARSH_A` @ `2.00%` | 1.9 | +1.09% | +72.8% | 14.5% | 26.2% | 6.49% | 2.26% | 0.16% |
| `LONG_MAX2` @ `0.95%` | 1.1 | +0.41% | +22.9% | 5.6% | 11.1% | 0.00% | 0.00% | 0.00% |
| `LONG_MAX2` @ `1.50%` | 1.1 | +0.63% | +37.2% | 8.8% | 17.0% | 0.26% | 0.02% | 0.00% |
| `LONG_MAX2` @ `2.00%` | 1.1 | +0.80% | +49.2% | 11.6% | 22.2% | 2.25% | 0.44% | 0.01% |

**Optimal Risk Tier (keeping `P(DD >= 30%) < 5%` even under Harsh A 50bps gap-through stops):** **`TWOWAY_MAX3_1PER_SEC` @ `1.50%–2.00%` risk/trade** (`+0.86%` to `+1.25%` median weekly, `+53.7%` to `+87.1%` annualized, `MC95 DD 17.6%–26.2%`, `P(DD>=30%) = 0.03%–2.26%`).
