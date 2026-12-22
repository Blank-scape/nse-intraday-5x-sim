"""
Phase 10 Step 3.3: Unit & End-to-End Dry-Run Replay Tests for `v25.0-OPEN-DISLOCATION`.

Covers:
  - T-1 causality (no same-day/future bar leakage in `compute_t1_midsmall_state`)
  - Strictly causal `Idio_ATR` vs Nifty 50 IEP gap
  - Strict `PRICE_MIN`/`PRICE_MAX` and `qty >= 2` skip guard (never `max(2, ...)`)
  - `max 3 slots/day` and `max 1 per sector` ranking by `|Gap_ATR|`
  - Causal `< 09:08 IST` filing blackout (`>= 09:08` shifts to `T+1`)
  - Hard `SL` checked strictly BEFORE `15:15` flatten; zero `65m` stagnation cut
  - NSE pre-open parser + `realized_auction_slip_bps` sign check
  - Live SQLite WAL migration (`sleeve`, `iep_0909_px`, `v25_staged_picks`) & terminal state
  - Historical dry-run replay on 3 active dates from `ms_5m_60d_full321.parquet`
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import pandas as pd

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR / "scripts"))

from archive_5m_and_drift import append_5m_bars_to_archive, load_5m_archive
from intraday_core import (
    build_causal_pre0908_blackout_set,
    compute_t1_midsmall_state,
    evaluate_open_dislocation_exit,
    load_v25_contract,
    rank_preopen_dislocation_candidates,
    size_open_dislocation_ticket,
)
from live_feeds import (
    compute_realized_auction_slip_bps,
    filter_prev_close_split_anomalies,
    parse_nse_preopen_payload,
)
from live_runner import _load_v25_t1_state_fresh, _rehydrate_open_positions, replay_v25_dry_run_date
from live_state import LiveStateDB


def _mk_daily_df(sym: str, sector: str, dates: list[str], closes: list[float], atr: float = 3.0, adv: float = 5e8, mis: float = 5.0) -> pd.DataFrame:
    return pd.DataFrame({
        "date_str": dates,
        "symbol": sym,
        "sector": sector,
        "Open": closes,
        "High": [c * 1.01 for c in closes],
        "Low": [c * 0.99 for c in closes],
        "Close": closes,
        "ADV20_INR": adv,
        "ATR14_Pct": atr,
        "mis_leverage": mis,
        "Corp_Action_Cliff": False,
    })


def test_t1_causality_and_fno_ban_exclusion() -> None:
    dates = pd.date_range("2026-08-01", periods=55, freq="B").strftime("%Y-%m-%d").tolist()
    closes = [500.0 + i * 2.0 for i in range(55)]
    # Make today's bar absurdly huge — must NEVER leak into T-1 state
    closes[-1] = 99999.0
    df = pd.concat([
        _mk_daily_df("AAA", "AUTO", dates, closes),
        _mk_daily_df("BANCO", "METAL", dates, closes),
    ], ignore_index=True)
    st = compute_t1_midsmall_state(df, as_of_date=dates[-1], fno_ban_set={"BANCO"})
    assert "AAA" in st and "BANCO" not in st
    assert st["AAA"]["t1_date"] == dates[-2]
    assert st["AAA"]["prev_close"] < 1000.0
    assert st["AAA"]["above_50dma"] is True


def test_idio_atr_ranking_max3_and_one_per_sector() -> None:
    t1 = {
        "A1": {"symbol": "A1", "sector": "AUTO", "prev_close": 1000.0, "above_50dma": True, "ret_5d_pct": 1.0, "atr14_pct": 3.0, "adv_inr": 5e8, "mis_leverage": 5.0},
        "A2": {"symbol": "A2", "sector": "AUTO", "prev_close": 1000.0, "above_50dma": True, "ret_5d_pct": 1.0, "atr14_pct": 3.0, "adv_inr": 5e8, "mis_leverage": 5.0},
        "B1": {"symbol": "B1", "sector": "PHARMA", "prev_close": 1000.0, "above_50dma": True, "ret_5d_pct": 8.0, "atr14_pct": 3.0, "adv_inr": 5e8, "mis_leverage": 5.0},
        "C1": {"symbol": "C1", "sector": "IT", "prev_close": 1000.0, "above_50dma": True, "ret_5d_pct": 1.0, "atr14_pct": 3.0, "adv_inr": 5e8, "mis_leverage": 5.0},
        "D1": {"symbol": "D1", "sector": "BANK", "prev_close": 1000.0, "above_50dma": True, "ret_5d_pct": 1.0, "atr14_pct": 3.0, "adv_inr": 5e8, "mis_leverage": 5.0},
        "P1": {"symbol": "P1", "sector": "FMCG", "prev_close": 100.0, "above_50dma": True, "ret_5d_pct": 1.0, "atr14_pct": 3.0, "adv_inr": 5e8, "mis_leverage": 5.0},
    }
    ieps = {
        "A1": 950.0,   # -5.0% -> -1.67 ATR (AUTO)
        "A2": 940.0,   # -6.0% -> -2.00 ATR (AUTO, deeper -> beats A1, blocks A1)
        "B1": 1045.0,  # +4.5% -> +1.50 ATR, ret5=8% -> SHORT (PHARMA)
        "C1": 955.0,   # -4.5% -> -1.50 ATR (IT)
        "D1": 960.0,   # -4.0% -> -1.33 ATR (BANK, 4th slot -> dropped by max 3)
        "P1": 90.0,    # < PRICE_MIN 150 -> excluded
    }
    sel = rank_preopen_dislocation_candidates(t1, ieps, nifty_iep_gap_pct=-0.2, date_str="2026-11-10")
    syms = [x["symbol"] for x in sel]
    assert syms == ["A2", "B1", "C1"]
    assert sel[0]["direction"] == "LONG"
    assert sel[1]["direction"] == "SHORT"
    assert "A1" not in syms and "D1" not in syms and "P1" not in syms


def test_price_band_and_qty_lt2_strict_skip() -> None:
    cand = {"symbol": "HI", "sector": "IT", "sleeve": "MS_GAP_DN_ABOVE_50DMA", "direction": "LONG", "iep_0909_px": 14500.0, "sl_pct": 0.04, "adv_inr": 5e8, "mis_leverage": 4.0}
    # risk = 1000 / 0.04 = 25000 notional -> int(25000 // 14500) = 1 < 2 -> MUST SKIP!
    sz = size_open_dislocation_ticket(cand, fill_px_raw=14500.0, equity_inr=100000.0)
    assert sz["ok"] is False and sz["reason"] == "QTY_LT_MIN"
    # Out of price band
    sz_lo = size_open_dislocation_ticket({**cand, "iep_0909_px": 120.0}, fill_px_raw=120.0, equity_inr=100000.0)
    assert sz_lo["ok"] is False and sz_lo["reason"] == "PRICE_OUT_OF_BAND"


def test_causal_filing_blackout_boundary_0908() -> None:
    td = ["2026-11-09", "2026-11-10", "2026-11-11"]
    fil = pd.DataFrame([
        {"symbol": "EARLY", "catalyst_type": "EARNINGS", "an_dt": "10-Nov-2026 08:45:00"},
        {"symbol": "LATE", "catalyst_type": "EARNINGS", "an_dt": "10-Nov-2026 09:08:00"},
        {"symbol": "GOOD", "catalyst_type": "ORDER_WIN", "an_dt": "10-Nov-2026 08:00:00"},
    ])
    blk = build_causal_pre0908_blackout_set(fil, td)
    assert ("EARLY", "2026-11-10") in blk
    assert ("LATE", "2026-11-10") not in blk
    assert ("LATE", "2026-11-11") in blk
    assert ("GOOD", "2026-11-10") not in blk


def test_sl_checked_before_1515_and_no_65m_stagnation_cut() -> None:
    tkt = {"symbol": "X", "direction": "LONG", "entry_px": 1000.0, "sl_px": 980.0, "qty": 50, "adv_inr": 5e8}
    # Flat for 90 minutes, then rallies cleanly to 1030 at 15:15 -> MUST NOT cut at 65m!
    bars_win = [{"minutesIst": 560 + i * 5, "o": 1000.0, "h": 1002.0, "l": 998.0, "c": 1000.0} for i in range(20)]
    bars_win.append({"minutesIst": 915, "o": 1025.0, "h": 1032.0, "l": 1024.0, "c": 1030.0})
    r_win = evaluate_open_dislocation_exit(tkt, bars_win, eod_min=915, entry_min=555)
    assert r_win["exit_reason"] == "EOD_915" and r_win["net_pnl"] > 1000.0

    # Hits SL on exact 15:15 bar -> SL MUST win over EOD_915
    bars_sl = [{"minutesIst": 915, "o": 995.0, "h": 999.0, "l": 979.0, "c": 1020.0}]
    r_sl = evaluate_open_dislocation_exit(tkt, bars_sl, eod_min=915, entry_min=555)
    assert r_sl["exit_reason"] == "HARD_SL_HIT" and r_sl["exit_px"] == 980.0


def test_preopen_parser_slip_telemetry_and_sqlite_v25_schema() -> None:
    payload = {
        "niftyPreopenStatus": {"pChange": -0.35},
        "data": [{"metadata": {"symbol": "LTF", "iep": 279.5, "previousClose": 292.0}}],
    }
    p = parse_nse_preopen_payload(payload)
    assert p["count"] == 1 and p["iep_map"]["LTF"] == 279.5 and p["nifty_iep_gap_pct"] == -0.35
    assert compute_realized_auction_slip_bps(200.0, 200.30, "LONG") == 15.0
    assert compute_realized_auction_slip_bps(200.0, 200.30, "SHORT") == -15.0

    with tempfile.TemporaryDirectory() as td:
        db = LiveStateDB(Path(td) / "t.db")
        db.upsert_v25_staged_pick({"date": "2026-11-10", "symbol": "LTF", "sector": "FIN", "sleeve": "MS_GAP_DN_ABOVE_50DMA", "direction": "LONG", "iep_0909_px": 279.5, "gap_atr": -1.4, "idio_atr": 1.3, "sl_pct": 0.02, "status": "STAGED_0909"})
        db.upsert_shadow_trade({"Date": "2026-11-10", "Sleeve": "v25_open_dislocation", "Symbol": "LTF", "Direction": "LONG", "Playbook": "MS_GAP_DN_ABOVE_50DMA", "Entry_Ts": "2026-11-10 09:15:02", "Entry_Px": 279.5, "Exit_Ts": "2026-11-10 15:15:00", "Exit_Px": 286.0, "Qty": 100, "Exit_Reason": "EOD_915", "Friction": 95.0, "Net_PnL": 555.0})
        snap = db.get_snapshot()
        db.close()
        assert len(snap["v25_staged_picks"]) == 1
        assert snap["sleeve_pnl"]["v25_open_dislocation"] == 555.0


def test_v25_dry_run_replay_3_active_dates() -> None:
    cfg = load_v25_contract()
    assert cfg["schema_version"] == "25.1.0"
    assert cfg["sleeves"]["long_gap_dn"]["enabled"] is True
    assert cfg["sleeves"]["short_gap_up"]["enabled"] is True
    if not (ROOT_DIR / "data" / "research" / "ms_5m_60d_full321.parquet").exists():
        return
    # Verify deterministic replay on 3 trade-bearing sessions in the 60d window
    for d in ["2026-11-19", "2026-12-14", "2026-12-15"]:
        res = replay_v25_dry_run_date(d)
        assert res["ok"] is True
        assert res["contract_schema_version"] == "25.1.0"
        assert res["sleeve"] == "v25_open_dislocation"
        assert 1 <= len(res["trades"]) <= 3


def test_p11_no_double_counted_slippage_and_pessimistic_gap_stop() -> None:
    cand = {"date": "2026-12-10", "symbol": "TESTCO", "sector": "IT", "sleeve": "MS_GAP_DN_ABOVE_50DMA", "direction": "LONG", "iep_0909_px": 1000.0, "sl_pct": 0.02, "adv_inr": 1e9, "mis_leverage": 5.0}
    tkt = size_open_dislocation_ticket(cand, fill_px_raw=1000.0, equity_inr=100000.0)
    assert tkt["ok"] is True
    # Entry MUST remain unslipped at open_0915_px (15 bps booked ONCE in friction)
    assert tkt["entry_px"] == 1000.0
    assert tkt["modeled_entry_slip_bps"] == 15.0

    # Gap-through stop on LONG: bar opens at 970 below SL 979.65 -> fill at 970 (pessimistic!)
    # Also include stale bar from wrong date '2026-12-09' that must be ignored.
    bars = [
        {"d": "2026-12-09", "minutesIst": 600, "o": 500.0, "h": 505.0, "l": 495.0, "c": 500.0},
        {"d": "2026-12-10", "minutesIst": 560, "o": 970.0, "h": 985.0, "l": 965.0, "c": 975.0},
    ]
    ex = evaluate_open_dislocation_exit(tkt, bars, eod_min=915, entry_min=555)
    assert ex["exit_reason"] == "HARD_SL_HIT"
    assert ex["exit_px"] == 970.0
    assert ex["exit_min"] == 560

    # Short gap-through: opens at 1030 above SL 1020 -> fill at 1030
    tkt_s = {**tkt, "direction": "SHORT", "sl_px": 1020.0}
    ex_s = evaluate_open_dislocation_exit(tkt_s, [{"d": "2026-12-10", "minutesIst": 560, "o": 1030.0, "h": 1035.0, "l": 1010.0, "c": 1015.0}], eod_min=915, entry_min=555)
    assert ex_s["exit_reason"] == "HARD_SL_HIT"
    assert ex_s["exit_px"] == 1030.0


def test_p11_stale_t1_refusal_and_split_cliff_guard() -> None:
    import json

    with tempfile.TemporaryDirectory() as td:
        st_file = Path(td) / "v25_state.json"
        st_file.write_text(json.dumps({
            "t1_date": "2026-12-01",
            "stocks": {"AAA": {"symbol": "AAA", "prev_close": 1000.0}},
        }), encoding="utf-8")
        st, ban, note = _load_v25_t1_state_fresh("2026-12-22", load_v25_contract(), state_path=st_file, fallback_parquet=Path(td) / "none.parquet", max_stale_days=4)
        assert st == {} and "STALE_CACHE_JSON" in note

    # Split-cliff guard (>2% previousClose mismatch)
    clean, skipped = filter_prev_close_split_anomalies(
        {"OKCO": 100.0, "SPLITCO": 500.0},
        {"OKCO": 100.5, "SPLITCO": 500.0},
        {"OKCO": {"prev_close": 100.0}, "SPLITCO": {"prev_close": 1000.0}},
        max_pct_diff=2.0,
    )
    assert "OKCO" in clean and "SPLITCO" not in clean
    assert len(skipped) == 1 and skipped[0]["symbol"] == "SPLITCO"

    # Nifty 50 constituent-only IEP gap fallback (ignores non-Nifty penny noise)
    p = parse_nse_preopen_payload({
        "data": [
            {"metadata": {"symbol": "TCS", "iep": 4040.0, "previousClose": 4000.0}},
            {"metadata": {"symbol": "RANDOMPENNY", "iep": 200.0, "previousClose": 100.0}},
        ]
    })
    assert p["nifty_iep_gap_pct"] == 1.0


def test_p11_sqlite_restart_rehydration_and_monthly_parquet_merge() -> None:
    with tempfile.TemporaryDirectory() as td:
        db = LiveStateDB(Path(td) / "rehyd.db")
        db.upsert_shadow_position({"trade_id": "v24_1", "symbol": "TCS", "direction": "LONG", "playbook": "E1_ORB_DRIVE", "entry_ts": "2026-12-22 09:40:05", "entry_px": 4000.0, "sl_px": 3960.0, "t1_px": 4080.0, "qty": 10, "status": "OPEN", "sleeve": "v24_core"})
        db.upsert_shadow_position({"trade_id": "v25_1", "symbol": "MFSL", "direction": "LONG", "playbook": "MS_GAP_DN_ABOVE_50DMA", "entry_ts": "2026-12-22 09:15:02", "entry_px": 1400.0, "sl_px": 1372.0, "t1_px": 0.0, "qty": 35, "status": "OPEN", "sleeve": "v25_open_dislocation"})
        v24, v25 = _rehydrate_open_positions(db, "2026-12-22")
        db.close()
        assert "v24_1" in v24 and "v25_1" in v25

        # Monthly Parquet partition append + transparent legacy merge
        p_dir = Path(td) / "archive_5m"
        leg = Path(td) / "legacy.parquet"
        idx_nov = pd.date_range("2026-11-28 03:45", periods=2, freq="5min", tz="UTC")
        idx_dec = pd.date_range("2026-12-22 03:45", periods=2, freq="5min", tz="UTC")
        df_nov = pd.DataFrame({"Open": [100.0, 101.0], "High": [102.0, 102.0], "Low": [99.0, 100.0], "Close": [101.0, 101.5], "Volume": [10, 20]}, index=idx_nov)
        df_dec = pd.DataFrame({"Open": [200.0, 201.0], "High": [202.0, 202.0], "Low": [199.0, 200.0], "Close": [201.0, 201.5], "Volume": [30, 40]}, index=idx_dec)
        res = append_5m_bars_to_archive({"TCS.NS": pd.concat([df_nov, df_dec])}, archive_path=leg, parts_dir=p_dir)
        assert res["ok"] is True and res["mode"] == "monthly_partitioned"
        assert sorted(res["parts_updated"]) == ["2026-11.parquet", "2026-12.parquet"]
        merged = load_5m_archive(leg, p_dir)
        assert len(merged) == 4 and sorted(merged["date_str"].unique().tolist()) == ["2026-11-28", "2026-12-22"]


def test_p11_earnings_exempt_on_long_only() -> None:
    cfg = load_v25_contract()
    assert cfg["schema_version"] == "25.1.0"
    assert cfg["universe"]["adv_min_inr"] == 500000000.0
    td = ["2026-12-21", "2026-12-22"]
    fil = pd.DataFrame([
        {"symbol": "EARNCO", "catalyst_type": "EARNINGS", "an_dt": "21-Dec-2026 18:00:00"},
        {"symbol": "REGCO", "catalyst_type": "REGULATORY_SHOCK", "an_dt": "21-Dec-2026 18:00:00"},
    ])
    blk_l = build_causal_pre0908_blackout_set(fil, td, contract=cfg, direction="LONG")
    blk_s = build_causal_pre0908_blackout_set(fil, td, contract=cfg, direction="SHORT")
    assert ("EARNCO", "2026-12-22") not in blk_l
    assert ("EARNCO", "2026-12-22") in blk_s
    assert ("REGCO", "2026-12-22") in blk_l
    assert ("REGCO", "2026-12-22") in blk_s
