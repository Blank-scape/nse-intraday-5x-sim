# NSE Intraday 5x Sim

Google Apps Script and Python simulation engine for Indian NSE intraday equity trading (up to 5x MIS leverage, long/short), pairing a 7-tab Google Sheets ledger (`v24.1-APEX-PRIME`) with an automated T-1 market-data pipeline and 5-minute walk-forward backtester.

---

## Architecture

- **Shared Contract (`config/strategy_contract.json`, `Contract_And_Tests.gs`)**: Canonical `v24.1.0` specification for timings (`15:15` post-CAS flatten), NSE 2026–2027 holiday shifts, `[₹650, ₹1,100]` clamped risk (`₹1.25L` max notional), `ADV_TIERED_BPS` slippage, and playbook toggles.
- **Apps Script Execution Engine (`Code.gs`, `Contract_And_Tests.gs`, `appsscript.json`)**:
  - Exits-FIRST 1m execution + detached 5m entry loop (`LockService` strictly on state commits) with zero hot-path intraday AI delay.
  - Active `E1_OPEN_STRUCTURE` playbooks (`E1_ORB_DRIVE`, `E1_SCALPER_FLUSH_DIP`, `E1_OVERGAP_EXHAUSTION`), `nudgeOddStop_` `.00`/`.50` cluster avoidance, `max 1 open slot per NSE sector`, `30m` flash-spike freeze, `42 -> 52` Cash Shield hysteresis, and idle-afternoon scan cutoff.
  - `T1_LOCK_AND_TRAIL` (zero split rows / no `14:55` trim), decoupled post-fill `1m` `initSl` wick check, and `20m`/`65m` fast-failure + green-safe stagnation exits.
  - Zerodha 2026 MIS statutory friction modeling (`0.00307%` NSE txn) + `ADV_TIERED_BPS` slippage.
  - Single-shot `08:45 IST` Pre-Market `P0B` catalyst & trap screen with `FrameCheck`, materiality context (`mcap_cr`, `ret_3d_pct`, `age_hrs`), and key-redacted Gemini rotation.
- **GitHub Actions Data Pipeline (`scripts/quant_factory.py`, `scripts/archive_5m_and_drift.py`, `.github/workflows/quant_factory.yml`)**:
  - Pulls NSE index closes, FII/DII flows, `MWPL%`, Bhavcopy `stock_daily_meta`, filtered `sec_list`, corporate filings, satellites, and pre-open data into `cache/quant_daily_cache.json`.
  - Archives daily 5m Parquet bars and logs contract/drift checks in `cache/sim_vs_live_drift.json`.
- **Python Backtesting & Microstructure Core (`scripts/intraday_core/`)**:
  - `baselines.py`, `calibration.py`, `execution_model.py`, `microstructure.py`, `regime_and_engines.py`, `risk_and_exits.py`, `zerodha_friction.py`.

---

## Repository Layout

```text
nse-intraday-5x-sim/
├── .github/workflows/
│   └── quant_factory.yml          # Manual dispatch workflow (eod | premarket | preopen)
├── Code.gs                        # Google Apps Script intraday engine
├── Contract_And_Tests.gs          # Tab schemas, cache helpers & V8 preflight checks
├── appsscript.json                # Apps Script manifest (Asia/Kolkata)
├── cache/                         # Cached daily NSE microstructure & ablation reports
├── scripts/
│   ├── intraday_core/             # Python microstructure, execution, risk & friction core
│   ├── tests/test_intraday_core.py # 25 Python unit & parity tests
│   ├── quant_factory.py           # Daily NSE data & feature builder
│   ├── archive_5m_and_drift.py    # Daily 5m Parquet archiver & drift check
│   ├── fetch_nse_history.py       # 5m/1d Yahoo Finance history downloader
│   ├── run_v21_backtest.py        # 45-day 5m walk-forward backtest runner
│   ├── run_step1_baselines.py     # Baseline ablation runner
│   ├── run_step2_ablation.py      # Feature ablation runner
│   └── run_step4_calibration.py   # Calibration runner
├── config/
│   └── strategy_contract.json     # Shared v24.1.0 strategy contract
├── test/
│   ├── golden_parity_fixtures.json # 15 cross-language parity fixtures
│   └── verify_v23_lean_apex.js    # 26-suite Node.js verification harness
├── ARCHITECTURE.md                # Detailed engine, sheet contract, risk & factory spec
└── CHANGELOG.md                   # Release history (Step 0 - v24.1)
```

---

## Verification

### JavaScript / Apps Script Suite (26 Suites)

```bash
node test/verify_v23_lean_apex.js
```

### Python Core Suite (25 Tests)

```bash
pip install -r requirements.txt
pytest -v scripts/tests/test_intraday_core.py
```

---

## Setup Notes

1. Create a Google Sheet and open **Extensions -> Apps Script**.
2. Copy `Code.gs`, `Contract_And_Tests.gs`, and `appsscript.json` into the Apps Script project.
3. Configure Script Properties as needed (`GEMINI_API_KEYS`, `GITHUB_PAT`, `GITHUB_REPO`).
4. Run `scripts/quant_factory.py` locally or via the `quant_factory.yml` workflow to refresh `cache/quant_daily_cache.json`.
