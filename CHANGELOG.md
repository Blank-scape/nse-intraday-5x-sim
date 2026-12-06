# Changelog — `nse-intraday-5x-sim`

Summary of key releases across the `v22.0` – `v23.0` intraday Apps Script engine, `quant_factory.py` pipeline, and `intraday_core` Python suite.

| Release / Milestone | Summary |
| :--- | :--- |
| **v23.0 (`LEAN-APEX`)** | Consolidated into 7 visible + 2 hidden sheet tabs (`Contract_And_Tests.gs`); added `SATELLITE` TV override, dynamic RS scoring, counter-index breakout gate, IEEE-754 SL-cap fix, wash-deal bulk filter, `MWPL` zip / `FutEqOI` parser fix, and 15 JS + 20 Python verification tests. |
| **v22.0 Audit & Calibration** | Fixed 20 audit items across `Code.gs` and `intraday_core`: Playbook A/B exits, FrameCheck / post-AI quote drift abort (`>0.35%`), Murphy calibration, `16`-column `Quant_Daily_Cache`, official T-1 NSE index `prevClose`, and full API key log redaction. |
| **Step 4 – Step 5 (Meta-L2 & Regime Stress)** | Added 5-feature Meta-L2 meta-labeler, Beta calibration, AgACI conformal bands (held at neutral priors until `>= 100` trades), MF/NAV filing noise filter, and Dec 7 Regime-3 session stress checks. |
| **Step 2 – Step 3 (Microstructure & Filings)** | Added official-9 short rank fix, `VolX`/1m tape, multi-RSS + NSE primary filings harvester, split guard, and out-of-sample feature ablation (`run_step2_ablation.py`). |
| **Step 0 – Step 1 (Execution Core & Factory)** | Built zero-lookahead 5m `execution_model.py`, exact-paisa `zerodha_friction.py`, baseline comparators (`run_step1_baselines.py`), `quant_factory.py`, and `.github/workflows/quant_factory.yml`. |
