# Architecture Reference — `nse-intraday-5x-sim`

Technical architecture for the 5x MIS NSE intraday trading simulator (`Code.gs`, `Contract_And_Tests.gs`, `config/strategy_contract.json`), automated T-1 data factory (`scripts/quant_factory.py`), and Python backtesting core (`scripts/intraday_core/`).

---

## 1. System Components

| Component | Path | Responsibility |
| :--- | :--- | :--- |
| Shared Strategy Contract | `config/strategy_contract.json` | Canonical `24.1.0` schema (calendar, session timings, sizing, exits, slippage, playbook toggles) |
| Apps Script Engine | `Code.gs` | Exits-FIRST 1m + detached 5m scan engine (`v24.1-APEX-PRIME`), zero hot-path AI |
| Schema & Preflight | `Contract_And_Tests.gs` | Hoisted `getStrategyContract_()`, strict 7-tab `TAB_SCHEMAS` binder, safe `CacheService` wrapper |
| Manifest | `appsscript.json` | Google Apps Script V8 runtime config (`Asia/Kolkata`) |
| T-1 Data Factory | `scripts/quant_factory.py` | GitHub Actions pipeline (`eod`, `premarket`, `preopen`) producing `cache/quant_daily_cache.json` |
| Daily Archive & Drift | `scripts/archive_5m_and_drift.py` | Appends 5m Parquet bars and audits contract/drift telemetry into `cache/sim_vs_live_drift.json` |
| Python Core | `scripts/intraday_core/` | Parity modules (`regime_and_engines.py`, `risk_and_exits.py`, `execution_model.py`, `microstructure.py`, `zerodha_friction.py`, `baselines.py`, `calibration.py`) |
| Verification | `test/verify_v23_lean_apex.js`, `scripts/tests/test_intraday_core.py`, `test/golden_parity_fixtures.json` | 26 Node.js suites + 25 pytest tests + 15 cross-language Golden Parity fixtures (`<= ₹0.05`) |

---

## 2. Google Sheets Contract (7 Visible + 2 Hidden Tabs)

Visible tabs enforced by `TAB_SCHEMAS` in `Contract_And_Tests.gs`:
1. `Portfolio_Dashboard` (`J5` mode selector: `AUTO_LIVE`, `PAUSED_CASH_ONLY`, `CONSERVATIVE_HALF_SIZE`, `FLATTEN_ALL`; Section 2B `DET_V24` telemetry)
2. `Active_Trade_Tickets`
3. `Audited_Ledger_and_Friction` (35 columns `A:AI`, adding `Parent_Trade_ID`, `Entry_Regime`, `Exit_Regime`, `Signal_Bar_Ts`, `Fill_Latency_Sec`, `Intended_1R_Rs`)
4. `Opportunity_Rotation_Matrix`
5. `Pre_Market_Thesis`
6. `AI_Veto_Audit_Log`
7. `Daily_Session_Journal`

Hidden system tabs:
- `_STATE_STORE` (compact state & `THESIS_STATE` persistence; keeps `ScriptProperties <= 7` keys)
- `Quant_Daily_Cache` (16-column T-1 NSE microstructure table synced from `cache/quant_daily_cache.json`)

---

## 3. Intraday Engines, Shield & AI (`Code.gs`, `regime_and_engines.py`)

- **Zero Hot-Path Intraday AI:** All `09:15–15:20 IST` entries run deterministically from `Quant_Daily_Cache` + live quotes; live quote re-fetch guards `> 0.35%` slippage abort with `0ms` LLM entry delay.
- **`08:45 IST` Pre-Market `P0B` Only:** Single-shot Gemini catalyst & trap screen (`thinkingLevel: "medium"`, `maxOutputTokens: 3200`) fed `<stock_context>` (`mcap_cr`, `atr14_pct`, `ret_3d_pct`, `ret_1d_pct`, `ats_z`) and RSS `age_hrs`, requiring verbatim `FrameCheck` `quote_span`, `bear_counter_thesis`, and deterministic materiality gating (`materiality_tier`, `priced_in_risk`, `is_post_close_fresh`).
- **Active Playbooks (`E1_OPEN_STRUCTURE`):**
  - **`E1_ORB_DRIVE` (`09:40–10:30 IST`)**: Structural-clamped stops (`min(or15L, last.l) - 0.25 * atr5m`), `CLV >= 0.35`, adverse wick `<= 0.30`, `|extAtr| <= 1.25`, `openMove <= 0.55 * ATR`, `Gap <= 0.85 * ATR`, `Q_tech >= 70.0`.
  - **`E1_SCALPER_FLUSH_DIP`** (Playbook A `TIER_1_EVENT` aligned) & **`E1_OVERGAP_EXHAUSTION`** (`Gap_Z >= 1.65`, `Q >= 70.0`).
  - *(`E2_VWAP_RELOAD` and `E3_PM_MOMENTUM` are disabled by contract in `v24.1` via `enabled: false` after walk-forward verification.)*
- **Predictability Cash Shield (`evaluatePredictabilityShield_`):**
  - `30m` Nifty flash-spike freeze (`range >= 3.0 * atr5m` & wick `>= 60%`) forces `CASH_SHIELD`.
  - Exiting `UNPREDICTABLE_CASH_SHIELD` requires `P_Score >= 52` for `2` consecutive 5m bars (`42 -> 52` hysteresis).
  - Idle-afternoon guard: when `openCount === 0` and `(tradesExhausted || hardBreaker)`, skips TV/RSS/stock fetches and polls `^NSEI`/`^INDIAVIX` every `15m`.
- **Calendar & Expiry (`isNseExpiryDay_`, `getSessionTimings_`):** Supports multi-day consecutive holiday backward shifts across 2026–2027 holidays and 3-regime CAS flatten timings (`15:07/09` pre-CAS Dec 4; `15:15/17` post-CAS from Dec 7 ahead of `15:20` broker auto-square-off).

---

## 4. Risk, Execution & Exits (`risk_and_exits.py`, `execution_model.py`, `zerodha_friction.py`)

- **Anti-Ruin Throttle:** `NORMAL_5X` (`>-2.5%` HWM, `5x`, `3` slots), `DRAWDOWN_3X` (`-2.5%..-6.0%`, `3x`, `0.60x` risk, `1` slot), `SURVIVAL_PAPER_AUDIT` (`<= -6.0%`, `0` risk).
- **Contract-Clamped Sizing:** Base `0.95%` equity risk clamped to `[₹650, ₹1,100]` pre-throttle (`₹350` throttled/event floor), `₹1,25,000` max notional (`notional_min_inr = 0`), `SL ∈ [0.85%, 1.85%]` tech / `2.20%` catalyst, `1R >= 5x` & `T1 >= 8x` total friction hurdle, `max 1 open slot per NSE sector`, and `nudgeOddStop_` (`₹0.15` round-number buffer around `.00`/`.50`).
- **Exits-FIRST Single-Row Discipline:** Intrabar `1m` catastrophic `initSl` is evaluated across ALL post-fill bars (`b1.ts > filledSec`), followed by `slGuardSec`-gated trailed `stopLoss`; `+1.0R -> -0.25R` `STEP1_LOCK`, `+1.20R` True Net BE, `T1_LOCK_AND_TRAIL` at `+1.85R` (zero `14:55` trim / zero split rows), `20m` Playbook B fast-failure cut, `35m` Playbook A failure cut, and green-safe `65m` stagnation cut (`curR <= 0.10`).
- **Zerodha 2026 MIS Friction + `ADV_TIERED_BPS`:** `min(₹20, 0.03%)` brokerage/leg, `0.025%` sell STT, `0.00307%` NSE txn fee, `0.0001%` SEBI, `0.003%` buy stamp duty, `18%` GST, plus `ADV`-tiered slippage (`1.15x` sell asymmetry, `1.35x` `<=09:40` open burst).

---

## 5. GitHub Actions Data & Verification (`scripts/quant_factory.py`)

- Offloads official NSE T-1 index closes (`ind_close_all`), FII Participant OI + FII/DII cash, `sec_bhavdata_full`, combined `MWPL%`, `fo_secban.csv`, filtered `sec_list` (`active_set | liq_syms`), `stock_daily_meta`, corporate filings, up to `15` mapped satellites, and `NSE_18H` pre-market context.

```bash
node test/verify_v23_lean_apex.js
pytest -v scripts/tests/test_intraday_core.py
```
