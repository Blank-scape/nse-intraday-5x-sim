# Architecture Reference — `nse-intraday-5x-sim`

Technical architecture for the 5x MIS NSE intraday trading simulator (`Code.gs`, `Contract_And_Tests.gs`), automated T-1 data factory (`scripts/quant_factory.py`), and Python backtesting core (`scripts/intraday_core/`).

---

## 1. System Components

| Component | Path | Responsibility |
| :--- | :--- | :--- |
| Apps Script Engine | `Code.gs` | Dual-cadence 5m entry + 1m execution/exit engine (`v23.0-LEAN-APEX`) |
| Schema & Preflight | `Contract_And_Tests.gs` | Strict 7-tab schema binder, safe `CacheService` wrapper, V8 preflight checks |
| Manifest | `appsscript.json` | Google Apps Script V8 runtime config (`Asia/Kolkata`) |
| T-1 Data Factory | `scripts/quant_factory.py` | GitHub Actions pipeline (`eod`, `premarket`, `preopen`) producing `cache/quant_daily_cache.json` |
| Python Core | `scripts/intraday_core/` | Parity backtest modules (`regime_and_engines.py`, `risk_and_exits.py`, `execution_model.py`, `microstructure.py`, `zerodha_friction.py`, `baselines.py`, `calibration.py`) |
| Verification | `test/verify_v23_lean_apex.js`, `scripts/tests/test_intraday_core.py` | 15 Node.js suites + 20 pytest unit/parity tests |

---

## 2. Google Sheets Contract (7 Visible + 2 Hidden Tabs)

Visible tabs enforced by `TAB_SCHEMAS` in `Contract_And_Tests.gs`:
1. `Portfolio_Dashboard` (includes `J5` mode selector: `AUTO_LIVE`, `PAUSED_CASH_ONLY`, `CONSERVATIVE_HALF_SIZE`, `FLATTEN_ALL`)
2. `Active_Trade_Tickets`
3. `Audited_Ledger_and_Friction`
4. `Opportunity_Rotation_Matrix`
5. `Pre_Market_Thesis`
6. `AI_Veto_Audit_Log`
7. `Daily_Session_Journal`

Hidden system tabs:
- `_STATE_STORE` (compact state persistence; keeps `ScriptProperties` `<= 7` keys)
- `Quant_Daily_Cache` (16-column T-1 NSE microstructure table synced from `cache/quant_daily_cache.json`)

---

## 3. Intraday Engines & Scoring (`scripts/intraday_core/regime_and_engines.py`)

Three deterministic intraday playbooks scored via `Q_Score` (`0–100`):
1. **`E1_OPEN_STRUCTURE` (`09:20–10:30 IST`)**: Opening drive / ORB, scalper-flush dip, and `Gap_Z >= 1.35` exhaustion short.
2. **`E2_VWAP_RELOAD_SYMPATHY` (`10:15–13:45 IST`)**: Trend pullback reload with expiry-aware time-of-day RVOL filter (`RVOL >= 2.5`).
3. **`E3_FIRST30M_FINAL_MOMENTUM` (`12:30–14:35 IST`)**: Afternoon momentum, EU open window, gamma unwind, and climax fade.

Macro & Microstructure Guards:
- **Decoupled Macro (`M_domestic` vs `M_external`)**: External cues scale sizing without blocking strong domestic tape; `VIX` +4% spike and 20–24 bands apply continuous penalties.
- **Calendar & Expiry (`is_nse_expiry_day`)**: Models 2026 Tuesday Nifty weekly/monthly expiry (holiday-shifted to Monday) and Thursday Sensex expiry, plus SEBI Dec 7 pre-CAS vs post-CAS session flatten cutoffs (`15:07` / `15:20 IST`).
- **Microstructure Guards (`microstructure.py`)**: Relative strength, 20-day Avg Trade Size z-score (`ATS_Z`), promoter pledge stress, `0.65` correlation clustering, chop gate, `-4.5%` gap-down guard, and `9.4%` / `14.4%` NSE F&O band-wall protection.

---

## 4. Risk, Execution & Exits (`risk_and_exits.py`, `execution_model.py`, `zerodha_friction.py`)

- **Anti-Ruin Drawdown Throttle (`anti_ruin_throttle`):**
  - Drawdown `> -2.5%` from HWM: `NORMAL_5X` (`5x` max leverage, `1.0x` risk, `3` slots)
  - Drawdown `-2.5%` to `-6.0%`: `DRAWDOWN_3X` (`3x` cap, `0.60x` risk, `1` slot)
  - Drawdown `<= -6.0%`: `SURVIVAL_PAPER_AUDIT` (`0` capital at risk)
- **Volatility-Parity Sizing (`size_vol_parity_v21`):** Dynamic `%` equity risk (`1.05%` / `0.90%` / `0.60%`), even integer quantities (`MIN_EVEN_QTY = 4`), `0.33x` slot cap, and live post-AI quote drift abort (`> 0.35%`) with SL-anchor re-sizing.
- **Zero-Lookahead Execution:** Signals evaluated on closed 5-minute bar `t` fill on bar `t+1` open with adverse impact (`1.2x` sell impact), SL checked before EOD flatten on the same bar.
- **Two-Playbook Exit Logic:**
  - **Playbook A:** Uncapped runner (`+1.0R` cuts risk to `-0.25R`, `+1.35R` ratchets stop to True Net Breakeven).
  - **Playbook B:** `65m` MFE stall check + `1.85R` Target 1 scale-out.
- **Zerodha 2026 MIS Friction:** `min(₹20, 0.03%)` brokerage per leg, `0.025%` sell-side STT, `0.00307%` NSE fee, `0.0001%` SEBI, `0.003%` buy stamp duty, `18%` GST, and slippage.

---

## 5. GitHub Actions T-1 Data Bridge (`scripts/quant_factory.py`)

Triggered via `.github/workflows/quant_factory.yml` (`workflow_dispatch`: `eod`, `premarket`, `preopen`):
- Downloads official NSE index closes (`ind_close_all`), FII Participant OI + FII/DII cash, combined `MWPL%`, UDiFF CM Bhavcopy (ISINs), `sec_bhavdata_full`, `fo_secban.csv`, pledge LTV (`corporates-pit-gg`), corporate filings, and bulk deals (`>= ₹25 Cr`).
- Discovers up to `15` dynamic non-core liquid satellites (`ADV >= ₹50 Cr`, non-ban, non-ETF).
- Computes strictly T-1 causal Ardia-Guidotti-Kroencke (2024) EDGE spread, 20-day Yang-Zhang volatility, 14-day opening noise area, and 20-day `>= 0.65` correlation peers.
- Holds Meta-L2, Beta calibration, and AgACI conformal intervals at neutral priors until `>= 100` live trades accumulate.

---

## 6. Verification

```bash
node test/verify_v23_lean_apex.js
pytest -v scripts/tests/test_intraday_core.py
```
