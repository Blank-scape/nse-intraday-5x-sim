"""Unit & end-to-end dry-run tests for Phase 3 (live_runner, adapters, SheetBridge drift)."""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pandas as pd
import pytest

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR / "scripts"))

from archive_5m_and_drift import analyze_live_trade_drift, compute_sim_vs_live_drift
from live_feeds import BrokerWebSocketAdapter, YahooAsyncAdapter
from live_runner import append_shadow_rows, replay_dry_run_date


def test_yahoo_async_adapter_parse_and_staleness():
    now_ts = time.time()
    fresh_payload = {
        "chart": {
            "result": [{
                "meta": {"regularMarketPrice": 1525.5, "chartPreviousClose": 1500.0, "regularMarketTime": now_ts - 10},
                "timestamp": [int(now_ts - 300), int(now_ts - 10)],
                "indicators": {"quote": [{"open": [1510, 1520], "high": [1522, 1527], "low": [1508, 1519], "close": [1520, 1525.5], "volume": [1000, 1200]}]},
            }]
        }
    }
    parsed = YahooAsyncAdapter.parse_chart_payload("INFY", fresh_payload, now_epoch=now_ts, max_staleness_sec=90.0)
    assert parsed is not None
    assert parsed["symbol"] == "INFY"
    assert parsed["price"] == 1525.5
    assert parsed["stale"] is False
    assert len(parsed["bars"]) == 2

    stale_payload = {
        "chart": {
            "result": [{
                "meta": {"regularMarketPrice": 1525.5, "chartPreviousClose": 1500.0, "regularMarketTime": now_ts - 300},
                "timestamp": [], "indicators": {"quote": [{}]},
            }]
        }
    }
    parsed_stale = YahooAsyncAdapter.parse_chart_payload("INFY", stale_payload, now_epoch=now_ts, max_staleness_sec=90.0)
    assert parsed_stale is not None and parsed_stale["stale"] is True


def test_broker_ws_stub_interface():
    stub = BrokerWebSocketAdapter(broker="KITE")
    assert stub.name == "broker_ws_stub"


def test_live_bridge_drift_analysis_connected_mode(tmp_path):
    arch_df = pd.DataFrame([
        {"symbol": "ICICIBANK", "ts_ist": "2026-12-16 10:30:00", "date_str": "2026-12-16", "Open": 1647.0, "High": 1649.0, "Low": 1644.0, "Close": 1646.5, "Volume": 50000},
    ])
    fake_ledger = [
        {"Trade_ID": "20261216_ICICIBANK_SHORT_955_FINAL", "Symbol": "ICICIBANK", "Session_Date": "2026-12-16", "Date_Issued": "2026-12-16 10:30:34", "Entry_Price": 1646.5, "Fill_Latency_Sec": 34},
    ]
    audit = analyze_live_trade_drift(fake_ledger, arch_df)
    assert audit["trades_inspected"] == 1
    assert audit["avg_fill_latency_sec"] == 34.0
    assert audit["phantom_fills"] == []

    drift = compute_sim_vs_live_drift(offline=False, bridge_payload={"ok": True, "ledger_rows": fake_ledger})
    assert drift["offline"] is False
    assert drift["bridge_status"] == "CONNECTED"
    assert drift["live_audit"]["avg_fill_latency_sec"] == 34.0


def test_live_runner_dry_run_end_to_end(tmp_path):
    arch_p = ROOT_DIR / "data" / "nse_5m_archive.parquet"
    if not arch_p.exists():
        pytest.skip("nse_5m_archive.parquet missing")
    res = replay_dry_run_date("2026-12-16", archive_path=arch_p)
    assert res["ok"] is True
    assert res["contract_schema_version"] == "24.2.0"
    assert res["date"] == "2026-12-16"
    for tr in res["trades"]:
        assert tr["Fill_Latency_Sec"] <= 2.0

    out_csv = tmp_path / "shadow.csv"
    append_shadow_rows(res["trades"] or [{"Date": "2026-12-16", "Symbol": "TEST", "Direction": "SHORT", "Playbook": "E1", "Entry_Ts": "", "Entry_Px": 100, "Exit_Ts": "", "Exit_Px": 100, "Qty": 10, "Exit_Reason": "DRY", "Friction": 10, "Net_PnL": -10, "Fill_Latency_Sec": 1.5}], csv_path=out_csv)
    assert out_csv.exists()
