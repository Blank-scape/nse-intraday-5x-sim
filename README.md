# NSE Intraday 5x Sim

Google Apps Script and Python simulation engine for Indian NSE intraday equity trading (up to 5x MIS leverage, long/short), pairing a 7-tab Google Sheets ledger with an automated T-1 market-data pipeline and 5-minute walk-forward backtester.

---

## Architecture

- **Apps Script Execution Engine (`Code.gs`, `Contract_And_Tests.gs`, `appsscript.json`)**:
  - Dual-cadence loop (5-minute entry evaluation + 1-minute execution/exit checks) with bounded `LockService` commits.
  - Three intraday playbooks: `E1` Open Structure (flush/overgap/ORB), `E2` VWAP Reload, and `E3` Afternoon Momentum.
  - Dynamic percentage-of-equity risk sizing (`1.05%` / `0.90%` / `0.60%`), high-water-mark drawdown throttle, `2.5%` daily loss cap, and `0.33x` slot cap.
  - Playbook-specific exit management (`+1.0R` risk cut, `+1.35R` net breakeven ratchet, and pre-closing-session flatten timings).
  - Zerodha 2026 MIS statutory friction modeling (brokerage, STT, exchange fees, SEBI, stamp duty, GST, and execution slippage).
  - Optional Gemini API catalyst screening (`P0B`, `P1`, `P2`) with key rotation, timeout caps, and key redaction.
- **GitHub Actions Data Pipeline (`scripts/quant_factory.py`, `.github/workflows/quant_factory.yml`)**:
  - Pulls NSE index closes, FII/DII flows, MWPL%, Bhavcopy, pledge data, corporate filings, and pre-open data into `cache/quant_daily_cache.json` and `cache/bhav_ats_history.json`.
  - Computes T-1 causal EDGE spreads, 20-day Yang-Zhang volatility, 14-day opening noise area, and 20-day correlation peers.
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
│   ├── tests/test_intraday_core.py # 20 Python unit tests
│   ├── quant_factory.py           # Daily NSE data & feature builder
│   ├── fetch_nse_history.py       # 5m/1d Yahoo Finance history downloader
│   ├── run_v21_backtest.py        # 45-day 5m walk-forward backtest runner
│   ├── run_step1_baselines.py     # Baseline ablation runner
│   ├── run_step2_ablation.py      # Feature ablation runner
│   └── run_step4_calibration.py   # Calibration runner
├── test/
│   └── verify_v23_lean_apex.js    # 15-suite Node.js verification harness
├── ARCHITECTURE.md                # Detailed engine, sheet contract, risk & factory spec
└── CHANGELOG.md                   # Release history (v22.0 - v23.0)
```

---

## Verification

### JavaScript / Apps Script Suite (15 Suites)

```bash
node test/verify_v23_lean_apex.js
```

### Python Core Suite (20 Tests)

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
