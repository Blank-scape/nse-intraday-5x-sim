# Phase 8 Diagnostic Audit Report — `nse-intraday-5x-sim`

**Date:** 2026-12-20 IST  
**Scope:** Read-only research audit (Sections 1 & 2) + `scripts/live_runner.py` 1:1 `intraday_core` parity upgrade (Section 3). Zero changes to `Code.gs`, `Contract_And_Tests.gs`, `SheetBridge.gs`, `appsscript.json`, `config/strategy_contract.json`, `clasp`, GitHub secrets, or Windows scheduled tasks.

---

## 1. Explaining the `-₹4,833` Gap: `run_v21_backtest.py` (`N=15, +₹4,737.54`) vs `core_55d_showdown.py` (`N=27, -₹78.60`)

### 1.1 Exact Root Causes (Code-Level Diff)
Five concrete divergences explain the entire gap:

1. **Date Window (Dec 2026 Degradation):** `run_v21_backtest.py` ends on **`2026-11-26`** (44 days). `core_55d_showdown.py` runs through **`2026-12-18`** (55 days). In `core_55d_showdown.json`'s exact equity curve:
   - `2026-09-21..2026-11-26` (`N=19`): `₹100,000.00 -> ₹101,202.27` (**`+₹1,202.27`**)
   - `2026-11-27..2026-12-18` (`N=8`): `₹101,202.27 -> ₹99,921.40` (**`-₹1,280.87`**)
   - Full 55d (`N=27`): **`-₹78.60` (`WR=40.7%`, `PF=0.99`)**
   - In the 4-way sensitivity script (`audit_sd_only.py`, note below), Dec 2026 was even harsher (`N=7`, **`-₹2,656.19`, `PF=0.07`**). **December 2026 genuinely degraded.**
2. **Sector Rank Mode (`fix_official_rank`):** `run_v21_backtest.py` L347 uses default `fix_official_rank=False` (legacy 12-sector rank); `core_55d_showdown.py` L237 passes `fix_official_rank=True` (official 9-sector rank). This alone introduced new losing entries that `run_v21_backtest.py` skipped (`TRENT 2026-10-06 -₹1,014.68`, `JSWSTEEL 2026-09-23 -₹248.50`, `BAJAJFINSV 2026-11-03 -₹86.67`) and flipped `ASIANPAINT 2026-10-13` / `TRENT 2026-10-30`.
3. **Exit Engine & `FAST_FAILURE_CUT_20M`:** `run_v21_backtest.py` L386 calls `simulate_trade_honest()` (`1.35R BE`, `70% T1_HARVEST`, **no `20m` cut**, legacy slippage); `core_55d_showdown.py` L282 calls `_simulate_5m_exit()` (`FAST_FAILURE_CUT_20M`, `+1.0R -> -0.25R`, `+1.20R Net BE`, `T1_LOCK_AND_TRAIL`, `ADV_TIERED_BPS` + `1.35x` open-burst multiplier).
   - **Controlled `20m` cut delta (Config A vs Config B):**
     - `Sep 21–Nov 26`: `+₹1,969.40` (with 20m cut, WR 45.0%, PF 1.50) vs `+₹2,267.70` (no 20m cut, WR 50.0%, PF 1.59) -> **`-₹298.30` drag** (notably flipping `DLF 2026-11-04` from **`+₹140.23 EOD_907`** to **`-₹212.20 FAST_FAILURE_CUT_20M`**, a `-₹352.43` swing).
     - `Nov 27–Dec 18`: `-₹2,656.19` vs `-₹2,468.87` -> **`-₹187.32` drag** (total 55d drag **`-₹485.62`**).
4. **Top-3 Trend Unlock (`unlock_top3_trend`):** `run_v21_backtest.py` L347 defaults to `False`; `core_55d_showdown.py` L237 passes `True`.
5. **Post-Loss Cooldown & Sizing Clamping:** `run_v21_backtest.py` L412 enforces a **36h post-loss cooldown** and clamps `gross_risk` *after* `throttle["risk_mult"] * cand["macro_mult"]`, omitting `adv_inr` and `hhmm` (`ADV_TIERED_BPS` / `1.35x` opening burst). `core_55d_showdown.py` L269 clamps `base_risk` first, multiplies `throttle["risk_mult"]`, enforces no 36h cooldown, and includes full `ADV_TIERED_BPS` slippage.

> **Transparency Note (4-way script positional arg check):** `audit_sd_only.py` passed 1 positional boolean shifted (`v22_mode=True, fix_official_rank=False, unstarve_q=unlock_top3`), producing `N=27, Net=-₹686.79` (`+₹1,969.40` Sep–Nov, `-₹2,656.19` Nov–Dec) vs `core_55d_showdown.json`'s `N=27, Net=-₹78.60` (`+₹1,202.27` Sep–Nov, `-₹1,280.87` Nov–Dec). All 23 overlapping trades match `core_55d_showdown.json`'s equity curve to the paisa; the ₹608.19 difference comes purely from 2 extra winners (`2026-12-08 +₹1,375.75`, `2026-11-23 +₹291.45`) minus 2 omitted trades (`2026-09-23 LODHA +₹15.71`, `2026-11-18 NATIONALUM +₹1,042.87`).

### 1.2 Summary Matrix (E2=OFF, E3=OFF, Q>=70)

| Variant | Window | N | WR % | PF | Net (₹) |
|---|---|---:|---:|---:|---:|
| `run_v21_backtest.py` (`simulate_trade_honest`, legacy rank, 36h CD) | `2026-09-21..2026-11-26` | 15 | 80.0% | — | **+₹4,737.54** |
| `core_55d_showdown.json` (`REAL_V24_2_E1_ONLY`, 9-sec, 20m cut) | `2026-09-21..2026-11-26` | 19 | — | — | **+₹1,202.27** |
| `core_55d_showdown.json` (`REAL_V24_2_E1_ONLY`, 9-sec, 20m cut) | `2026-11-27..2026-12-18` | 8 | — | — | **-₹1,280.87** |
| `core_55d_showdown.json` (`REAL_V24_2_E1_ONLY`, full 55d) | `2026-09-21..2026-12-18` | 27 | 40.7% | 0.99 | **-₹78.60** |
| `A_SD_TOP3_20M` (with `20m` cut) | `2026-09-21..2026-11-26` | 20 | 45.0% | 1.50 | **+₹1,969.40** |
| `B_SD_TOP3_NO20M` (no `20m` cut) | `2026-09-21..2026-11-26` | 20 | 50.0% | 1.59 | **+₹2,267.70** |
| `C_SD_TOP2_20M` (TOP2, with `20m` cut) | `2026-09-21..2026-11-26` | 16 | 43.8% | 1.47 | **+₹1,580.84** |
| `D_SD_TOP2_NO20M_36H` (TOP2, no `20m` cut, 36h CD) | `2026-09-21..2026-11-26` | 16 | 50.0% | 1.54 | **+₹1,773.40** |
| `A_SD_TOP3_20M` (with `20m` cut) | `2026-11-27..2026-12-18` | 7 | 28.6% | 0.07 | **-₹2,656.19** |
| `B_SD_TOP3_NO20M` (no `20m` cut) | `2026-11-27..2026-12-18` | 6 | 33.3% | 0.08 | **-₹2,468.87** |

### 1.3 Trade-by-Trade Diff (`2026-09-21..2026-11-26`)

| Date | Symbol | Dir | `run_v21_backtest.py` (Exit / Net) | `A_SD_TOP3_20M` (Entry / Exit / Net) | `B_SD_TOP3_NO20M` (Exit / Net) | `20m` Cut Δ |
|---|---|---|---|---|---|---:|
| 2026-09-23 | JSWSTEEL | LONG | — (not entered) | 10:05 `MFE_TIME_STOP_65M` `-₹248.50` | `MFE_TIME_STOP_65M` `-₹248.50` | ₹0.00 |
| 2026-09-23 | LODHA | LONG | — (not entered) | 10:35 `EOD_907` `+₹15.71` | `EOD_907` `+₹15.71` | ₹0.00 |
| 2026-09-28 | GODREJPROP | SHORT | `EOD_1507_FLATTEN` `+₹151.67` | 10:25 `FAST_FAILURE_CUT_20M` `-₹212.92` | `MFE_TIME_STOP_65M` `-₹287.79` | **+₹74.87** |
| 2026-10-06 | TRENT | SHORT | — (not entered) | 10:05 `HARD_SL_HIT` `-₹1,014.68` | `HARD_SL_HIT` `-₹1,014.68` | ₹0.00 |
| 2026-10-13 | PERSISTENT | LONG | `EOD_1507_FLATTEN` `+₹655.49` | 09:50 `EOD_907` `+₹657.69` | `EOD_907` `+₹657.69` | ₹0.00 |
| 2026-10-13 | ASIANPAINT | LONG | `EOD_1507_FLATTEN` `+₹146.09` | 09:55 `FAST_FAILURE_CUT_20M` `-₹327.90` | `MFE_TIME_STOP_65M` `-₹260.77` | **-₹67.13** |
| 2026-10-23 | JSWSTEEL | SHORT | `EOD_1507_FLATTEN` `+₹938.76` | 10:35 `EOD_907` `+₹866.32` | `EOD_907` `+₹866.32` | ₹0.00 |
| 2026-10-26 | TRENT | SHORT | `HARD_SL_HIT` `-₹962.54` | 09:50 `HARD_SL_HIT` `-₹832.83` | `HARD_SL_HIT` `-₹832.83` | ₹0.00 |
| 2026-10-28 | LT | SHORT | `EOD_1507_FLATTEN` `+₹269.60` | 09:40 `EOD_907` `+₹334.40` | `EOD_907` `+₹334.40` | ₹0.00 |
| 2026-10-30 | TRENT | SHORT | `EOD_1507_FLATTEN` `+₹10.83` | 09:35 `FAST_FAILURE_CUT_20M` `-₹256.27` | `MFE_TIME_STOP_65M` `-₹408.40` | **+₹152.13** |
| 2026-11-02 | JINDALSTEL | LONG | `T1_HARVEST+TRAIL` `+₹1,234.17` | 09:50 `T1_LOCK_TRAIL_HIT` `+₹955.06` | `T1_LOCK_TRAIL_HIT` `+₹955.06` | ₹0.00 |
| 2026-11-03 | BAJAJFINSV | LONG | — (not entered) | 09:55 `MFE_TIME_STOP_65M` `-₹86.67` | `MFE_TIME_STOP_65M` `-₹86.67` | ₹0.00 |
| 2026-11-04 | DLF | LONG | `EOD_1507_FLATTEN` `+₹114.99` | 10:05 `FAST_FAILURE_CUT_20M` `-₹212.20` | `EOD_907` `+₹140.23` | **-₹352.43** |
| 2026-11-05 | PERSISTENT | LONG | `EOD_1507_FLATTEN` `-₹549.72` | 10:10 `FAST_FAILURE_CUT_20M` `-₹141.64` | `MFE_TIME_STOP_65M` `-₹225.56` | **+₹83.92** |
| 2026-11-09 | DIVISLAB | SHORT | `EOD_1507_FLATTEN` `+₹562.19` | 09:40 `EOD_907` `+₹390.57` | `EOD_907` `+₹390.57` | ₹0.00 |
| 2026-11-12 | LODHA | LONG | `T1_HARVEST+TRAIL` `+₹1,552.86` | 09:45 `T1_LOCK_TRAIL_HIT` `+₹1,216.74` | `T1_LOCK_TRAIL_HIT` `+₹1,216.74` | ₹0.00 |
| 2026-11-18 | NATIONALUM | SHORT | — (not entered) | 10:35 `T1_LOCK_TRAIL_HIT` `+₹1,042.87` | `T1_LOCK_TRAIL_HIT` `+₹1,042.87` | ₹0.00 |
| 2026-11-19 | ASIANPAINT | LONG | `EOD_1507_FLATTEN` `-₹53.05` | 10:00 `FAST_FAILURE_CUT_20M` `-₹477.68` | `MFE_TIME_STOP_65M` `-₹288.02` | **-₹189.66** |
| 2026-11-19 | BHARATFORG | LONG | `EOD_1507_FLATTEN` `+₹517.59` | 10:25 `EOD_907` `+₹467.43` | `EOD_907` `+₹467.43` | ₹0.00 |
| 2026-11-23 | NATIONALUM | SHORT | `EOD_1507_FLATTEN` `+₹148.61` | 10:00 `MFE_TIME_STOP_65M` `-₹166.10` | `MFE_TIME_STOP_65M` `-₹166.10` | ₹0.00 |

### 1.4 Separate `2026-11-27..2026-12-18` Trades (`A_SD_TOP3_20M` vs `B_SD_TOP3_NO20M`)

| Date | Symbol | Dir | Entry | `A_SD_TOP3_20M` (Exit / Qty / Net) | `B_SD_TOP3_NO20M` (Exit / Qty / Net) |
|---|---|---|---|---|---|
| 2026-12-07 | AUROPHARMA | SHORT | 09:35 | `EOD_915` q=48 **`+₹2.37`** | `EOD_915` q=48 `+₹2.37` |
| 2026-12-07 | HAL | SHORT | 10:00 | `EOD_915` q=16 **`+₹208.14`** | `EOD_915` q=16 `+₹208.14` |
| 2026-12-08 | BHARATFORG | SHORT | 09:40 | `HARD_SL_HIT` q=26 **`-₹1,023.77`** | `HARD_SL_HIT` q=26 `-₹1,023.77` |
| 2026-12-11 | JSWSTEEL | SHORT | 10:25 | `FAST_FAILURE_CUT_20M` q=58 **`-₹403.25`** | `MFE_TIME_STOP_65M` q=58 `-₹507.68` |
| 2026-12-15 | LODHA | SHORT | 09:55 | `FAST_FAILURE_CUT_20M` q=42 **`-₹978.11`** | `HARD_SL_HIT` q=42 `-₹1,062.19` |
| 2026-12-16 | WIPRO | SHORT | 09:55 | `MFE_TIME_STOP_65M` q=410 **`-₹134.34`** | `MFE_TIME_STOP_65M` q=246 `-₹85.74` |
| 2026-12-17 | BAJAJ-AUTO | SHORT | 09:50 | `FAST_FAILURE_CUT_20M` q=4 **`-₹327.23`** | — (not taken) |

---

## 2. Survivorship, Timestamp & Sizing Audit on `MS_GAP_DN` (`upgrade_ms_gap_dn.py`)

### 2.1 Filing Timestamp Lookahead Check (`NO_NEG_FILING` — INVALIDATED)
**9 of 10 filtered 2026 trades (`90%`) were released AFTER `09:15:00 IST`.** Only `IIFL` (`2026-08-25 00:52:40`) was causal pre-open.

| Date | Symbol | Category | `filing_timestamp_ist` | After `09:15`? | O2C % |
|---|---|---|---|---|---:|
| 2026-07-07 | COCHINSHIP | BLOCK_OVERHANG | `07-Jul-2026 17:23:03` | **YES (LOOKAHEAD)** | -0.38% |
| 2026-07-22 | BANDHANBNK | EARNINGS | `22-Jul-2026 18:11:14` | **YES (LOOKAHEAD)** | -7.69% |
| 2026-08-04 | LICI | BLOCK_OVERHANG | `04-Aug-2026 17:35:20` / `20:36:11` | **YES (LOOKAHEAD)** | -0.18% |
| 2026-08-04 | JAINREC | EARNINGS | `04-Aug-2026 17:58:20` | **YES (LOOKAHEAD)** | +1.71% |
| 2026-08-11 | TRITURBINE | EARNINGS | `11-Aug-2026 18:16:23` | **YES (LOOKAHEAD)** | +1.75% |
| 2026-08-11 | KEC | REGULATORY_SHOCK / EARNINGS | `11-Aug-2026 14:14:05` / `17:20:15` / `17:29:31` | **YES (LOOKAHEAD)** | -2.01% |
| 2026-08-25 | **IIFL** | REGULATORY_SHOCK | `25-Aug-2026 00:52:40` | **NO (causal)** | -0.11% |
| 2026-08-25 | HINDCOPPER | BLOCK_OVERHANG | `25-Aug-2026 17:42:29` | **YES (LOOKAHEAD)** | -1.73% |
| 2026-11-03 | KEC | EARNINGS | `03-Nov-2026 17:56:02` | **YES (LOOKAHEAD)** | -4.43% |
| 2026-11-05 | PIIND | EARNINGS | `05-Nov-2026 17:33:57` | **YES (LOOKAHEAD)** | -13.96% |

**Verdict:** `MS_GAP_DN_NO_NEG_FILING` and `MS_GAP_DN_COMBO_ATR65_NEG` are **invalid due to lookahead bias** and must be rejected.

### 2.2 Survivorship Split & Opening-Auction Slippage Stress (Zero Filings — 100% Causal T-1)
Median 2023–2026 cumulative return across 375 MS symbols: **`+84.3%`** (`top=188`, `bot=187`).

| Variant / Stress Test | N | WR % | Net (₹) | PF |
|---|---:|---:|---:|---:|
| `ABOVE_50DMA (ALL)` | 227 | 48.0% | +₹109,253 | **2.04** |
| `ABOVE_50DMA (TOP-HALF 3Y WINNERS)` | 129 | 51.2% | +₹76,805 | **2.29** |
| `ABOVE_50DMA (BOT-HALF 3Y LAGGARDS)` | 117 | 46.2% | +₹48,258 | **1.89** |
| `ABOVE_50DMA (+30bps OPEN AUCTION)` | 227 | 44.9% | +₹75,625 | **1.61** |
| `ABOVE_50DMA (+50bps OPEN AUCTION)` | 227 | 43.2% | +₹53,207 | **1.39** |
| `ATR65 (TOP-HALF 3Y WINNERS)` | 212 | 51.9% | +₹109,182 | **2.20** |
| `ATR65 (BOT-HALF 3Y LAGGARDS)` | 249 | 44.2% | +₹83,981 | **1.64** |
| `ATR65 (+30bps OPEN AUCTION)` | 426 | 45.1% | +₹95,826 | **1.39** |
| `ATR65 (+50bps OPEN AUCTION)` | 426 | 42.7% | +₹52,865 | **1.20** |

**Verdict:** The causal T-1 `ABOVE_50DMA` edge **survives both** the bottom-half 3Y laggard split (`PF 1.89`) and `50 bps` opening-auction entry slippage (`PF 1.39`).

### 2.3 Explaining the `₹37–₹65` 5m Sizing Bug (`qty=2` Double-Division)
In `scripts/research/upgrade_ms_gap_dn.py`:
- **Daily loop (L149–150, CORRECT):** `notional = min(100000.0, risk_inr / sl_pct); qty = max(2, int(notional // op))`
- **60d 5m loop (L368 & L381, BUG):**
  - L368: `qty = max(2, int(min(100000.0, 950.0 / sl_d) // op))` (`950.0 / sl_d` is already shares, then divided by `op` a second time, forcing **`qty=2`** on every trade!)
  - L381: `q_c = max(2, int(min(100000.0, 950.0 / max(1e-4, s_d)) // fpx))` (same double-division bug)

**All 10 trades of `MS_GAP_DN_BLIND_0915` — Buggy (`qty=2`) vs Fixed Sizing:**

| Date | Symbol | Open | SL | Buggy `qty=2` Notional | Buggy Net (₹) | Fixed `qty` | Fixed Notional | Exit Reason | Fixed Net (₹) |
|---|---|---:|---:|---:|---:|---:|---:|---|---:|
| 2026-09-24 | LTF | 279.00 | 274.30 | ₹558 | +₹16.72 | 208 | ₹58,032 | `T1_LOCK_TRAIL_HIT` | **+₹1,738.11** |
| 2026-09-24 | NAUKRI | 1228.00 | 1205.70 | ₹2,456 | -₹0.81 | 42 | ₹51,576 | `BE_OR_STEP1_HIT` | **-₹17.50** |
| 2026-10-13 | RBLBANK | 400.45 | 393.25 | ₹801 | -₹16.52 | 131 | ₹52,459 | `HARD_SL_HIT` | **-₹1,081.31** |
| 2026-10-19 | JINDALSAW | 283.90 | 277.20 | ₹568 | +₹22.41 | 141 | ₹40,030 | `EOD_907` | **+₹1,580.84** |
| 2026-10-22 | KEI | 4060.10 | 3969.70 | ₹8,120 | -₹202.12 | 10 | ₹40,601 | `HARD_SL_HIT` | **-₹1,010.65** |
| 2026-10-30 | PARADEEP | 133.18 | 129.65 | ₹266 | -₹7.95 | 269 | ₹35,825 | `HARD_SL_HIT` | **-₹1,069.04** |
| 2026-11-06 | THERMAX | 3012.70 | 2947.30 | ₹6,025 | -₹146.63 | 14 | ₹42,178 | `HARD_SL_HIT` | **-₹1,026.42** |
| 2026-11-06 | CLEANMAX | 1155.10 | 1127.25 | ₹2,310 | +₹104.83 | 34 | ₹39,273 | `T1_LOCK_TRAIL_HIT` | **+₹1,782.13** |
| 2026-11-11 | COCHINSHIP | 1200.00 | 1170.65 | ₹2,400 | -₹9.85 | 32 | ₹38,400 | `EOD_907` | **-₹157.57** |
| 2026-11-25 | PPLPHARMA | 225.79 | 220.80 | ₹452 | +₹15.20 | 198 | ₹44,706 | `EOD_907` | **+₹1,505.61** |

- **`MS_GAP_DN_BLIND_0915 (FIXED QTY)`:** `N=10 | WR=40.0% | Net=+₹2,244.20 | PF=1.51`
- **`MS_GAP_DN_5M_RECLAIM (FIXED QTY)`:** `N=10 | WR=30.0% | Net=-₹2,898.85 | PF=0.43` (chasing the bounce destroyed expectancy).

### 2.4 Verbatim Core Simulation Loop (`scripts/research/upgrade_ms_gap_dn.py:121-162`)

```python
    base_pool = w[(w["Gap_ATR"] <= -1.1) & (w["Idio_ATR"] >= 1.0)].copy()

    def eval_cfg(
        name: str,
        df_in: pd.DataFrame,
        sl_mode: str = "FIXED_20",
        atr_sl_mult: float = 0.65,
        guard_mode: str = "NONE",
        blackout_neg: bool = False,
        risk_inr: float = 1000.0,
        gap_thr: float = 1.1,
    ) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
        sub = df_in[df_in["Gap_ATR"] <= -gap_thr].copy()
        if guard_mode == "NO_BOTH_BELOW_20DMA":
            sub = sub[~(sub["Mid_Below_20"] & sub["Nifty_Below_20"])]
        elif guard_mode == "ONLY_ABOVE_50DMA":
            sub = sub[sub["Stock_Above_50"].fillna(False)]
        elif guard_mode == "NO_HIGH_VIX_20":
            sub = sub[sub["VIX_T1"] < 20.0]
        if blackout_neg:
            sub = sub[~sub["Neg_Filing"]]

        trades = []
        for d_str, g in sub.groupby("date_str"):
            g = g.reindex(g["Gap_ATR"].abs().sort_values(ascending=False).index).head(2)
            for r in g.itertuples(index=False):
                op, lo, cl = float(r.Open), float(r.Low), float(r.Close)
                sl_pct = 0.020 if sl_mode == "FIXED_20" else max(0.012, min(0.040, (atr_sl_mult * float(r.ATR14_Pct)) / 100.0))
                notional = min(100000.0, risk_inr / sl_pct)
                qty = max(2, int(notional // op))
                sl_px = op * (1.0 - sl_pct)
                stopped = lo <= sl_px
                ex_px = sl_px if stopped else cl
                pnl = _calc_trade_pnl("LONG", qty, op, ex_px, float(r.ADV20_INR), 920, 1515)
                trades.append({
                    "date": str(d_str), "symbol": str(r.symbol), "stopped": stopped,
                    "vix": float(r.VIX_T1), "mid_below20": bool(r.Mid_Below_20),
                    "stock_above50": bool(r.Stock_Above_50) if pd.notna(r.Stock_Above_50) else False,
                    "gap_atr": float(r.Gap_ATR), "ret5": float(r.Ret_5d_Pct) if pd.notna(r.Ret_5d_Pct) else 0.0,
                    "neg_fil": bool(r.Neg_Filing), **pnl,
                })
```

---

## 3. `scripts/live_runner.py` 1:1 `intraday_core` Parity Upgrade & Dec 16–18 Replay

Upgraded `scripts/live_runner.py` from the simplified skeleton to call exact `intraday_core` functions (`compute_5m_primitives`, `compute_sector_rankings`, `compute_decoupled_macro`, `evaluate_predictability_shield_v21`, `evaluate_v21_engines`, `size_vol_parity_v21`, `anti_ruin_throttle`, `nudge_odd_stop`), reading `config/strategy_contract.json`, scanning **all 68 `CORE_SECTOR_MAP` stocks** (fixed stale 59-stock `UNIVERSE` omission of `BRITANNIA`, `GODREJCP`, `HDFCLIFE`, `NESTLEIND`, `OBEROIRLTY`, `PHOENIXLTD`, `PRESTIGE`, `SAIL`, `SBILIFE`), with a 5-day warmup window (`prev_dates[-5:]`).

| Date | Live GAS Trade (v24.1/v24.2) | Python `live_runner.py --mode dry-run` (68 Core, 5d Warmup) | Key Data/State Parity Notes |
|---|---|---|---|
| **2026-12-16** | `ICICIBANK SHORT E1_ORB_DRIVE` (Q=83.8, q=36, 1646.5 -> 1648.4, `FAST_FAILURE_CUT_20M`, **`-₹156.92`**, lag `34s`) | `WIPRO SHORT E1_ORB_DRIVE` (`10:00` 191.74 -> `11:10` 191.66, q=386, `MFE_TIME_STOP_65M`, **`-₹98.22`**, lag `1.5s`) + `BAJAJ-AUTO SHORT E1_ORB_DRIVE` (`09:55` 10633 -> `15:15` 10490, q=4, `EOD_915`, **`+₹495.27`**, lag `1.5s`) | Yahoo 5m archive had `v=0` on `ICICIBANK` `09:15` bar -> `rvol_tod=0.55` (suppressed vs live NSE vol); Dec 18 `stock_daily_meta` used instead of Dec 16 Bhavcopy `Prev_Close`; fresh `₹1L` equity (no live `DRAWDOWN_3X`). |
| **2026-12-17** | `PRESTIGE SHORT E1_ORB_DRIVE` (Q=74.9, q=12, MIS 3x, 1693.4 -> 1704.5, `FAST_FAILURE_CUT_20M`, **`-₹170.17`**, lag `36s`) | `BAJAJ-AUTO SHORT E1_ORB_DRIVE` (`09:50` 10337 -> `10:15` 10400, q=4, `FAST_FAILURE_CUT_20M`, **`-₹327.23`**, lag `1.5s`) | `PRESTIGE` fired `Q=75.1` at `09:55` with 2d warmup / zero macro quotes (within **0.2 pts** of live `74.9`), confirming `CORE_UNIVERSE` fix works; with 5d warmup + live macro quotes `BAJAJ-AUTO` (`Q=82.2` at `09:45`) took the slot first. |
| **2026-12-18** | **0 trades** (`₹0.00`) | **0 trades** (`₹0.00`) | Exact match. |

### Verification
- `pytest -v scripts/tests/test_intraday_core.py scripts/tests/test_live_runner.py scripts/tests/test_promotion_gate.py`: **34/34 passed** (and `test_live_runner.py` re-verified **5/5 passed** after the 68-core + 5d warmup edit).
- Clean repo check: only `scripts/live_runner.py` and `reports/phase8_diagnostic_audit.md` modified/added for commit (`cache/sim_vs_live_drift.json` restored after pytest touched it).
