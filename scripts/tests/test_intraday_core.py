import math
import pytest
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from intraday_core import (
    ZerodhaMisFriction,
    compute_daily_atr_pct,
    compute_time_of_day_rvol,
    compute_wilder_adx,
    compute_5m_primitives,
    build_symbolic_tape_packet,
    detect_nse_band_wall,
    is_nse_expiry_day,
    compute_decoupled_macro,
    compute_sector_rankings,
    evaluate_predictability_shield_v21,
    evaluate_v21_engines,
    anti_ruin_throttle,
    nudge_odd_stop,
    size_vol_parity_v21,
    simulate_trade_honest,
    edge_rolling,
    edge_spread,
    estimate_oneway_exec_cost,
    evaluate_delise_limit_fill,
    get_session_timings,
    realized_semivariance_and_bns_jump,
    simulate_next_open_trade,
    yang_zhang_vol,
)


def _bar(m_ist: int, o: float, h: float, l: float, c: float, v: float = 100000.0, d: str = "2026-11-26"):
    return {"dateStr": d, "minutesIst": m_ist, "o": o, "h": h, "l": l, "c": c, "v": v}


def test_zerodha_2026_mis_friction_exact():
    # ₹1,66,667 notional (e.g. qty=100 @ 1666.67, exit 1686.67)
    res = ZerodhaMisFriction.calculate("LONG", 100, 1666.67, 1686.67, include_slippage=True, exit_legs=1)
    assert res.brokerage == 40.0  # ₹20 entry + ₹20 exit
    # NSE rate 0.00307% on turnover ~335334 -> ~10.29 (not old 0.00297%)
    expected_txn = round((166667.0 + 168667.0) * 0.0000307, 2)
    assert math.isclose(res.txn_charges, expected_txn, abs_tol=0.05)
    assert res.stt == round(168667.0 * 0.00025, 2)
    assert res.slippage > 95.0
    assert res.total == round(res.statutory + res.slippage, 2)

    # 3-order split caps brokerage at ₹60 (₹20 entry + 2 * ₹20 exit if each leg >= 66667)
    split = ZerodhaMisFriction.calculate("LONG", 200, 1000.0, 1020.0, include_slippage=False, exit_legs=2)
    assert split.brokerage == 60.0


def test_expiry_calendar_tuesday_and_holiday_shift():
    # Nov 2026 verified NSE holidays: Nov 10 (Diwali Balipratipada) & Nov 24 (Guru Nanak Jayanti)
    assert is_nse_expiry_day("2026-11-03") == "NIFTY_WEEKLY"
    assert is_nse_expiry_day("2026-11-10") == "NONE"  # Diwali holiday
    assert is_nse_expiry_day("2026-11-09") == "NIFTY_WEEKLY"  # Shifted to Monday
    assert is_nse_expiry_day("2026-11-24") == "NONE"  # Guru Nanak Jayanti holiday
    assert is_nse_expiry_day("2026-11-23") == "MONTHLY_EXPIRY"  # Monthly expiry shifted to Monday!
    assert is_nse_expiry_day("2026-11-26") == "SENSEX_WEEKLY"  # Thursday
    assert is_nse_expiry_day("2026-11-25") == "NONE"


def test_decoupled_macro_overrides_external_when_domestic_strong():
    # US futures red -0.8% & DXY strong +0.5%, but India up strongly +0.9%
    macro = compute_decoupled_macro(
        {"^NSEI": 0.90, "^NSEBANK": 1.05, "^NSEMDCP50": 1.15, "ES=F": -0.75, "NQ=F": -0.90, "DX-Y.NYB": 0.55, "BZ=F": 0.2},
        fii_net_cr=1200.0,
    )
    assert macro["decoupling_active"] is True
    assert macro["m_domestic"] >= 0.45
    assert macro["long_mult"] == 0.75  # Scales size, NEVER hard-blocks to 0.0!

    # Weak domestic + strong negative external -> hard block longs
    macro_bad = compute_decoupled_macro(
        {"^NSEI": -0.25, "^NSEBANK": -0.20, "^NSEMDCP50": -0.10, "ES=F": -1.5, "NQ=F": -1.8, "DX-Y.NYB": 0.9, "BZ=F": 2.5},
        fii_net_cr=-2000.0,
    )
    assert macro_bad["long_mult"] == 0.0


def test_time_of_day_rvol_prevents_morning_bias():
    prev = [_bar(555 + i * 5, 100, 101, 99, 100.5, v=500000.0, d="2026-11-25") for i in range(12)]
    prev += [_bar(630 + i * 5, 100, 100.3, 99.8, 100.1, v=50000.0, d="2026-11-25") for i in range(12)]
    today = [_bar(560, 100, 101.5, 99.8, 101.2, v=1000000.0, d="2026-11-26")]
    rvol = compute_time_of_day_rvol(today, prev, 560)
    # 1,000,000 / 500,000 = 2.0x (NOT inflated 20x against 14:00 bar 50k volume!)
    assert 1.8 <= rvol <= 2.2


def test_orb_megaphone_vs_trap_reversal_trend():
    # Build morning OR30 where Nifty swept below OR30_L, then broke clean above OR30_H and held 2 bars cleanly
    prev = [_bar(555 + i * 5, 25000, 25020, 24980, 25000, d="2026-11-25") for i in range(20)]
    or30 = [_bar(555 + i * 5, 25000, 25030, 24980, 25010, d="2026-11-26") for i in range(6)]
    # Post OR30: first dip below 24980 (24950 trap sweep), then strong uptrend above 25030
    post = [
        _bar(585, 25005, 25010, 24950, 24970, v=200000, d="2026-11-26"),
        _bar(590, 24975, 25050, 24975, 25045, v=220000, d="2026-11-26"),
        _bar(595, 25045, 25090, 25040, 25085, v=250000, d="2026-11-26"),
        _bar(600, 25085, 25140, 25080, 25135, v=260000, d="2026-11-26"),
    ]
    sec = compute_sector_rankings({"IT": 1.8, "REALTY": 1.4, "METAL": 1.1, "BANK": 0.7, "FIN": 0.6, "AUTO": 0.4, "ENERGY": 0.5, "PHARMA": 0.1, "FMCG": -0.3}, 0.55)
    gate = evaluate_predictability_shield_v21(
        600, "2026-11-26", prev + or30 + post, prev + or30 + post,
        {"price": 17.3, "chgPct": -2.0}, sec, {"daily_pnl_inr": 0.0, "consec_losses": 0}, {}
    )
    assert gate["trap_reversal_trend"] is True
    assert gate["orb_megaphone"] is False
    assert gate["regime"] in ("SELECTIVE_ROTATION", "TREND_FULL")


def test_nse_band_wall_and_symbolic_tape_anonymization():
    fno = detect_nse_band_wall(9.6, is_fno=True)
    assert fno["near_wall"] is True
    assert fno["band_pct"] == 10.0

    cash = detect_nse_band_wall(12.0, is_fno=False)
    assert cash["near_wall"] is False
    assert cash["band_pct"] == 20.0

    bars = [_bar(555 + i * 5, 100 + i, 101 + i, 99.5 + i, 100.8 + i) for i in range(10)]
    prev = [_bar(555 + i * 5, 99, 100, 98.5, 99.5, d="2026-11-25") for i in range(15)]
    prim = compute_5m_primitives(prev + bars, "2026-11-26", 99.5, daily_atr_pct=2.5)
    sym_pkt = build_symbolic_tape_packet(prim, sector_rank=1, is_fno=True, anon_id="ASSET_1")
    assert "ASSET_1" in sym_pkt
    assert "RELIANCE" not in sym_pkt
    assert "GapZ=" in sym_pkt
    assert "RVOL_ToD=" in sym_pkt


def test_anti_ruin_and_wide_thesis_vol_parity_and_honest_sim():
    assert anti_ruin_throttle(102000)["max_leverage"] == 5.0
    assert anti_ruin_throttle(96000)["max_leverage"] == 3.0
    assert anti_ruin_throttle(92000)["paper_only"] is True

    # Test high-priced stock MARUTI/TRENT ~ ₹5000 with wide 2.2% thesis stop -> qty >= 4 allowed!
    sz = size_vol_parity_v21(
        entry_px=2500.0, sl_px=2445.0, gross_risk_inr=1050.0,
        max_leverage=5.0, equity=100000.0, wide_thesis=True, direction="LONG", rem_atr_pct=4.5
    )
    assert sz["ok"] is True
    assert sz["qty"] >= 16 and sz["qty"] % 2 == 0
    assert sz["reward_to_friction"] >= 4.2

    # Honest sim: enters on bar 0 OPEN (not signal close!), hits T1 then exits EOD 14:55 / 15:07
    sig = {
        "symbol": "TEST", "sector": "IT", "engine": "E1_ORB_DRIVE", "direction": "LONG",
        "qty": 20, "entry_ref": 1000.0, "sl_px": 990.0, "t1_px": 1015.0,
        "atr5m": 4.0, "q_score": 82.0, "prev_close_day": 995.0,
    }
    fut = [
        _bar(585, 1001.0, 1006.0, 999.0, 1005.0),
        _bar(590, 1005.0, 1016.0, 1004.0, 1015.5),  # T1 touched!
        _bar(895, 1015.5, 1020.0, 1014.0, 1018.0),  # 14:55 trim
        _bar(907, 1018.0, 1019.0, 1016.0, 1017.0),  # 15:07 flatten
    ]
    res = simulate_trade_honest(sig, fut, is_fno=True)
    assert res["executed"] is True
    assert res["fill_px"] > 1001.0  # Filled at bar 0 open + adverse tick!
    assert "T1_HARVEST" in res["exit_reason"]
    assert res["net_pnl"] > 0
    assert res["mfe_r"] >= 1.5


def test_audit_fixes_hwm_adx_gap_and_sl_before_eod():
    # 1. HWM Drawdown Throttle scales cleanly above 1L equity (peak 150k -> -4% drops to 3x!)
    assert anti_ruin_throttle(144000, peak_equity=150000)["max_leverage"] == 3.0
    assert anti_ruin_throttle(140000, peak_equity=150000)["paper_only"] is True

    # 2. Overnight gap doesn't distort compute_wilder_adx & 5d history scopes PDH to latest prior day
    d1 = [_bar(555 + i * 5, 100, 101, 99, 100, d="2026-11-24") for i in range(20)]
    d1[5]["h"] = 150.0  # Old day anomaly should NOT leak into PDH of 2026-11-26!
    d2 = [_bar(555 + i * 5, 110, 111, 109, 110, d="2026-11-25") for i in range(20)]
    d3 = [_bar(555 + i * 5, 120, 121, 119, 120, d="2026-11-26") for i in range(5)]
    prim = compute_5m_primitives(d1 + d2 + d3, "2026-11-26", 110.0)
    assert prim["pdh"] == 111.0  # Strictly yesterday (2026-11-25), ignoring 150.0 from 2026-11-24!

    # 3. F&O band wall handles 10% -> 15% -> 18% -> 20% flex levels
    assert detect_nse_band_wall(14.5, is_fno=True)["band_pct"] == 15.0
    assert detect_nse_band_wall(17.6, is_fno=True)["band_pct"] == 18.0

    # 4. Worst-case tie break: SL hit checked BEFORE EOD 15:07 flatten
    sig = {
        "symbol": "SLFIRST", "sector": "IT", "engine": "E1_ORB_DRIVE", "direction": "LONG",
        "qty": 20, "entry_ref": 1000.0, "sl_px": 990.0, "t1_px": 1018.5,
        "atr5m": 4.0, "q_score": 76.0, "prev_close_day": 995.0,
    }
    fut_sl_at_1507 = [
        _bar(905, 1000.0, 1002.0, 998.0, 1000.5),
        _bar(907, 1000.5, 1001.0, 988.0, 1001.0),
    ]
    r_sl = simulate_trade_honest(sig, fut_sl_at_1507)
    assert "HARD_SL_HIT" in r_sl["exit_reason"]


def test_step0_worked_zerodha_friction_exact_paisa():
    res = ZerodhaMisFriction.calculate("LONG", 400, 1000.0, 1100.0, include_slippage=False, exit_legs=1)
    assert res.buy_turnover == 400000.0
    assert res.sell_turnover == 440000.0
    assert res.brokerage == 40.0
    assert res.stt == 110.0
    assert res.txn_charges == 25.79
    assert res.sebi_charges == 0.84
    assert res.stamp_duty == 12.0
    assert res.gst == 11.99
    assert res.statutory == 200.62
    assert res.slippage == 0.0
    assert res.total == 200.62


def test_step0_three_regime_2026_session_calendar():
    r1 = get_session_timings("2026-07-31")
    r2_start = get_session_timings("2026-08-03")
    r2_end = get_session_timings("2026-12-04")
    r3 = get_session_timings("2026-12-07")

    assert r1["regime"] == 1 and r1["continuous_end"] == 1530 and r1["eod_flatten"] == 1520 and r1["eod_flatten_min"] == 920
    assert r2_start["regime"] == 2 and r2_start["continuous_end"] == 1515 and r2_start["mis_sqoff"] == 1512
    assert r2_end["regime"] == 2 and r2_end["eod_flatten"] == 1507 and r2_end["eod_audit"] == 1535
    assert r3["regime"] == 3 and r3["continuous_end"] == 1530 and r3["mis_sqoff"] == 1520
    assert r3["eod_flatten"] == 1515 and r3["eod_hard_kill"] == 1517 and r3["eod_audit"] == 1546 and r3["fno_end"] == 1545


def test_step0_edge_yang_zhang_and_sell_asymmetry():
    # Synthetic bid-ask bounce + drift OHLC series (non-degenerate, non-flat midpoints)
    opens, highs, lows, closes = [], [], [], []
    mid = 1000.0
    for i in range(25):
        mid *= 1.0 + (0.002 if i % 2 == 0 else -0.001)
        half = 1.5 + (i % 3) * 0.4
        o = mid + (0.5 if i % 2 == 0 else -0.5)
        c = mid + (-0.6 if i % 2 == 0 else 0.6)
        h = max(o, c) + half
        l = min(o, c) - half
        opens.append(o)
        highs.append(h)
        lows.append(l)
        closes.append(c)

    s = edge_spread(opens, highs, lows, closes)
    assert math.isfinite(s)
    assert 0.0 <= s < 0.05
    roll = edge_rolling(opens, highs, lows, closes, window=15)
    assert len(roll) == 25 and math.isfinite(roll[-1]) and math.isnan(roll[0])

    # Insufficient bars returns NaN safely; exec cost treats NaN EDGE as 0
    assert math.isnan(edge_spread([100.0, 101.0], [102.0, 103.0], [99.0, 100.0], [101.0, 102.0]))

    daily_bars = []
    px = 1000.0
    for i in range(22):
        gap = 1.003 if i % 3 == 0 else 0.998
        o = px * gap
        c = o * (1.006 if i % 2 == 0 else 0.995)
        daily_bars.append({"o": o, "h": max(o, c) * 1.005, "l": min(o, c) * 0.995, "c": c})
        px = c
    yz = yang_zhang_vol(daily_bars, window=20)
    assert math.isfinite(yz) and 0.0 < yz < 0.10

    c_buy = estimate_oneway_exec_cost(1000.0, s, yz, order_qty=1000, adv_shares=200000, side="BUY")
    c_sell = estimate_oneway_exec_cost(1000.0, s, yz, order_qty=1000, adv_shares=200000, side="SELL")
    assert c_sell["impact_rate"] == pytest.approx(1.2 * c_buy["impact_rate"])
    assert c_sell["oneway_rate"] > c_buy["oneway_rate"]


def test_step0_delise_limit_fill_strict_vs_touch():
    # Exact touch refused under deterministic default (rng_draw=None -> 0.50 >= Rf=0.30)
    bar_touch_buy = {"o": 1002.0, "h": 1003.0, "l": 1000.0, "c": 1002.0}
    assert evaluate_delise_limit_fill("BUY", 1000.0, bar_touch_buy, tick=0.05)["filled"] is False

    # Touch fill accepted when rng_draw < 0.30, applying 0.5*EDGE adverse bounce penalty
    hit_touch = evaluate_delise_limit_fill("BUY", 1000.0, bar_touch_buy, tick=0.05, edge_s=0.002, rng_draw=0.10)
    assert hit_touch["filled"] is True
    assert hit_touch["fill_type"] == "EXACT_TOUCH"
    assert hit_touch["fill_px"] == pytest.approx(1001.0)

    # Strict trade-through (L <= limit - tick) fills cleanly without synthetic touch penalty
    bar_through_buy = {"o": 1000.2, "h": 1003.0, "l": 999.95, "c": 1002.0}
    hit_through = evaluate_delise_limit_fill("BUY", 1000.0, bar_through_buy, tick=0.05, edge_s=0.002)
    assert hit_through["filled"] is True
    assert hit_through["fill_type"] == "STRICT_TRADE_THROUGH"
    assert hit_through["fill_px"] == 1000.0

    # Symmetric SELL checks
    bar_touch_sell = {"o": 998.0, "h": 1000.0, "l": 997.0, "c": 998.0}
    sell_touch = evaluate_delise_limit_fill("SELL", 1000.0, bar_touch_sell, tick=0.05, edge_s=0.002, rng_draw=0.10)
    assert sell_touch["filled"] is True and sell_touch["fill_px"] == pytest.approx(999.0)
    bar_through_sell = {"o": 999.8, "h": 1000.05, "l": 997.0, "c": 998.0}
    sell_through = evaluate_delise_limit_fill("SELL", 1000.0, bar_through_sell, tick=0.05, edge_s=0.002)
    assert sell_through["filled"] is True and sell_through["fill_px"] == 1000.0


def test_step0_shifted_timestamp_zero_lookahead():
    sig = {"symbol": "RELIANCE", "direction": "LONG", "qty": 100, "sl_px": 990.0, "tgt_px": 1020.0}
    base_future = [
        _bar(605, 1002.0, 1004.0, 1000.0, 1003.0),  # t+1: signal enters at Open_{t+1}=1002.0
        _bar(610, 1003.0, 1006.0, 1001.0, 1005.0),  # t+2
        _bar(615, 1005.0, 1025.0, 1004.0, 1022.0),  # t+3 hits tgt
    ]
    mutated_future = [
        _bar(605, 1002.0, 1004.0, 1000.0, 1003.0),  # identical t+1
        _bar(610, 1003.0, 1099.0, 995.0, 1050.0),   # future bar t+2 wildly mutated
        _bar(615, 1050.0, 1060.0, 1045.0, 1055.0),
    ]
    r1 = simulate_next_open_trade(sig, base_future, "2026-11-27", edge_s=0.0005, yz_vol=0.015, adv_shares=500000)
    r2 = simulate_next_open_trade(sig, mutated_future, "2026-11-27", edge_s=0.0005, yz_vol=0.015, adv_shares=500000)
    assert r1["traded"] is True and r2["traded"] is True
    assert r1["entry_open"] == 1002.0
    assert r1["entry_fill"] == r2["entry_fill"]  # zero lookahead from t+2..t+N into entry

    # Review delay=1 strictly shifts entry execution to Open_{t+2}
    r_delay = simulate_next_open_trade(sig, base_future, "2026-11-27", review_delay_bars=1)
    assert r_delay["traded"] is True and r_delay["entry_open"] == 1003.0


def test_step1_baselines_and_quant_factory_offline(tmp_path):
    import json
    import numpy as np
    from intraday_core.baselines import evaluate_baseline_day, summarize_baseline_trades
    from quant_factory import CACHE_JSON_PATH, LOCAL_PKL_PATH, build_quant_daily_cache, fit_l2_logistic_numpy

    if LOCAL_PKL_PATH.exists():
        # Offline T-1 cache build isolated to tmp_path (never clobbers live cache/)
        tmp_cache = tmp_path / "test_quant_daily_cache.json"
        out = build_quant_daily_cache(mode="premarket", offline=True, as_of_date="2026-11-26", out_path=tmp_cache)
        assert out["schema_version"] == "v22.0"
        assert out["as_of_date"] == "2026-11-26"
        assert len(out["stocks"]) >= 40
        assert out["model_params"]["idx_rel_scale"] == 0.85
        assert out["model_params"]["base_shrink"] == 0.20
        sample_row = out["stocks"][0]
        for col_name in ("Sector", "MWPL_Pct", "ADV_INR", "PreOpen_Basis_Shock_bps"):
            assert col_name in sample_row
        assert tmp_cache.exists()
    elif CACHE_JSON_PATH.exists():
        loaded = json.loads(CACHE_JSON_PATH.read_text(encoding="utf-8"))
        assert loaded["schema_version"] == "v22.0"
        assert len(loaded["stocks"]) >= 40

    # Verify pure-NumPy L2 logistic meta-labeler fits deterministically
    rng = np.random.default_rng(7)
    X_syn = rng.normal(size=(60, 5))
    y_syn = (X_syn[:, 0] + 0.5 * X_syn[:, 1] > 0).astype(float)
    meta = fit_l2_logistic_numpy(X_syn, y_syn)
    assert meta["status"] == "FITTED_L2" and len(meta["weights"]) == 5

    # Verify B1_OR15_BREAKOUT uses Open_{t+1} after 09:15-09:30 range break
    day_bars = [
        _bar(555, 1000.0, 1004.0, 998.0, 1002.0, v=10000),
        _bar(560, 1002.0, 1005.0, 999.0, 1003.0, v=10000),
        _bar(565, 1003.0, 1006.0, 1000.0, 1004.0, v=10000),
        _bar(570, 1004.5, 1012.0, 1004.0, 1010.0, v=18000),  # signal breaks 1006.0
        _bar(575, 1011.0, 1035.0, 1009.0, 1032.0, v=15000),  # enters at Open=1011.0 and hits tgt
        _bar(580, 1032.0, 1034.0, 1028.0, 1030.0, v=12000),
        _bar(585, 1030.0, 1033.0, 1027.0, 1031.0, v=11000),
        _bar(590, 1031.0, 1034.0, 1029.0, 1032.0, v=11000),
    ]
    prior_daily = [{"o": 990 + i, "h": 996 + i, "l": 985 + i, "c": 992 + i} for i in range(22)]
    tr = evaluate_baseline_day(
        "B1_OR15_BREAKOUT", "TCS", "2026-11-26", day_bars, prev_close=998.0,
        prior_daily_bars=prior_daily, trailing_5m_for_edge=day_bars, adv_shares=500000.0,
    )
    assert tr is not None and tr["traded"] is True
    assert tr["entry_open"] == 1011.0
    summ = summarize_baseline_trades([tr], ["2026-11-25", "2026-11-26"], split_idx=1)
    assert summ["oos"]["trades"] == 1


def test_step2_official_ranks_bns_jump_and_split_guard():
    # 1. Official-9 ranks immune to weaker non-index baskets on short side
    sec = compute_sector_rankings(
        {"BANK": 0.4, "IT": 0.8, "AUTO": 0.2, "PHARMA": 0.1, "METAL": -1.5, "ENERGY": -0.2, "FMCG": 0.0, "REALTY": -0.4, "FIN": 0.3, "AVIATION": -2.5},
        nifty_chg_pct=0.0,
    )
    assert sec["official_ranks"]["METAL"] == 9
    assert sec["ranks"]["AVIATION"] == 10

    # 2. Unadjusted split overnight jump (e.g. TECHM 1750 -> 863) does not inflate Yang-Zhang vol to 0.16+
    bars_split = [{"o": 1750.0, "h": 1765.0, "l": 1734.0, "c": 1750.0} for _ in range(10)]
    bars_split += [{"o": 863.0, "h": 875.0, "l": 855.0, "c": 868.0} for _ in range(11)]
    yz_clean = yang_zhang_vol(bars_split, window=20)
    assert math.isfinite(yz_clean) and yz_clean < 0.03

    # 3. BNS Jump z-stat flags large single-bar 5m discontinuity
    flat_5m = [_bar(555 + i * 5, 100.0 + i * 0.05, 100.2 + i * 0.05, 99.9 + i * 0.05, 100.1 + i * 0.05) for i in range(11)]
    flat_5m.append(_bar(610, 100.6, 105.0, 100.6, 104.8))
    bns = realized_semivariance_and_bns_jump(flat_5m)
    assert bns["rs_pos"] > bns["rs_neg"]
    assert bns["jump_detected"] is True and bns["z_bns"] > 2.326


def test_step3_primary_nse_filings_and_bulk_25cr_parser():
    from quant_factory import parse_bulk_deals_25cr, parse_nse_rss_items

    sym_set = {"TCS", "TECHM", "RELIANCE", "LT"}
    rss_xml = """<rss><channel>
      <item><title>Tech Mahindra Limited - Ex-Date: 30-Nov-2026</title><description>PURPOSE:BONUS 1:1 | RECORD DATE:30-Nov-2026</description><pubDate>27-Nov-2026 06:11:55</pubDate></item>
      <item><title>Larsen &amp; Toubro Limited</title><description>Bagging of mega EPC order contract worth Rs 2500 Cr</description><link>https://nsearchives.nseindia.com/corporate/xbrl/REG30.xml</link></item>
      <item><title>Unknown Microcap Ltd</title><description>Routine compliance notice</description></item>
    </channel></rss>"""
    parsed = parse_nse_rss_items(rss_xml, "NSE_CA", sym_set)
    assert len(parsed) == 2
    assert parsed[0]["sym"] == "TECHM" and "BONUS" in parsed[0]["excerpt"]
    assert parsed[1]["sym"] == "LT" and parsed[1]["link"].endswith(".xml")

    bulk_csv = (
        "Date,Symbol,Security Name,Client Name,Buy/Sell,Quantity Traded,Trade Price / Wght. Avg. Price,Remarks\n"
        "27-NOV-2026,TCS,Tata Consultancy Services,FII FUND A,BUY,100000,3500.00,-\n"  # 35.0 Cr (>= 25 Cr)
        "27-NOV-2026,RELIANCE,Reliance Industries,SMALL TRADER,SELL,50000,1300.00,-\n"  # 6.5 Cr (< 25 Cr)
    )
    deals = parse_bulk_deals_25cr(bulk_csv, sym_set, min_cr=25.0)
    assert len(deals) == 1
    assert deals[0]["sym"] == "TCS" and deals[0]["notional_cr"] == 35.0 and deals[0]["source"] == "NSE_BULK_25CR"


def test_step4_meta_l2_beta_calibration_and_agaci():
    import numpy as np
    from intraday_core.calibration import (
        AgaciConformalTracker,
        apply_beta_calibration,
        brier_and_ece,
        extract_5_meta_features,
        fit_beta_calibration,
        fit_meta_logistic,
        predict_meta_proba,
    )

    f = extract_5_meta_features(2.1, 1.8, 3.2, 0.9, 1.5)
    assert len(f) == 5 and f[4] == pytest.approx(1.5 * 0.85)

    rng = np.random.default_rng(42)
    X_tr = rng.normal(size=(80, 5))
    y_tr = (X_tr[:, 0] - 0.6 * X_tr[:, 1] + 0.4 * X_tr[:, 4] > 0).astype(float)
    X_oos = rng.normal(size=(40, 5))
    y_oos = (X_oos[:, 0] - 0.6 * X_oos[:, 1] + 0.4 * X_oos[:, 4] > 0).astype(float)

    meta = fit_meta_logistic(X_tr, y_tr, l2=2.5)
    assert meta["status"] == "FITTED_L2"
    p_tr = predict_meta_proba(X_tr, meta)
    p_oos = predict_meta_proba(X_oos, meta)
    beta = fit_beta_calibration(p_tr, y_tr, prior_strength=25.0)
    p_cal = apply_beta_calibration(p_oos, beta)
    m_raw = brier_and_ece(p_oos, y_oos)
    m_cal = brier_and_ece(p_cal, y_oos)
    assert 0.0 < m_raw["brier"] < 0.25 and 0.0 < m_cal["brier"] < 0.25

    # Small sample < 25 falls back cleanly to identity Beta parameters
    beta_small = fit_beta_calibration([0.5] * 10, [0, 1] * 5)
    assert beta_small["a"] == 1.0 and beta_small["b"] == 1.0 and beta_small["c"] == 0.0

    # AgACI online adaptive coverage stays well-calibrated around target 80%
    tracker = AgaciConformalTracker(alpha=0.20)
    res_seq = rng.normal(loc=0.3, scale=1.0, size=90)
    hits = 0
    for idx, val in enumerate(res_seq):
        out = tracker.update(float(val), center=0.3)
        if idx >= 25 and out["covered"]:
            hits += 1
    emp_cov = hits / (len(res_seq) - 25)
    assert 0.65 <= emp_cov <= 0.95
    assert tracker.summary()["status"] == "AGACI_ACTIVE"


def test_step5_noise_filing_filter_and_dec7_regime3_switch():
    from quant_factory import parse_nse_rss_items

    sym_set = {"RELIANCE"}
    rss_xml = """<rss><channel>
      <item><title>Reliance MF - Reliance Interval Fund - QIF</title><description>Declaration of NAV is Rs. 13.72</description></item>
      <item><title>Reliance Industries Limited</title><description>Acquisition of clean energy asset worth Rs 3200 Cr</description></item>
    </channel></rss>"""
    parsed = parse_nse_rss_items(rss_xml, "NSE_ANN", sym_set)
    assert len(parsed) == 1 and "Acquisition" in parsed[0]["excerpt"]

    sig = {"symbol": "TCS", "direction": "LONG", "qty": 20, "sl_px": 950.0, "tgt_px": 1100.0}
    bars = [
        _bar(900, 1000.0, 1002.0, 999.0, 1001.0),
        _bar(907, 1001.0, 1003.0, 1000.0, 1002.0),  # 15:07 -> Regime 2 flattens here
        _bar(915, 1002.0, 1005.0, 1001.0, 1004.0),  # 15:15 -> Regime 3 flattens safely before 15:20 auto-sqoff
        _bar(920, 1004.0, 1006.0, 1003.0, 1005.0),
    ]
    r_dec4 = simulate_next_open_trade(sig, bars, "2026-12-04")
    r_dec7 = simulate_next_open_trade(sig, bars, "2026-12-07")
    assert r_dec4["exit_reason"] == "EOD_FLATTEN_1507" and r_dec4["exit_minutes_ist"] == 907
    assert r_dec7["exit_reason"] == "EOD_FLATTEN_1515" and r_dec7["exit_minutes_ist"] == 915


def test_combineoi_mwpl_leading_space_futeq_parser():
    from quant_factory import _parse_combineoi_csv

    csv_sample = (
        "Date, ISIN, Scrip Name, NSE Symbol, MWPL, Open Interest, Future Equivalent Open Interest, Limit for Next Day\n"
        "30-NOV-2026,INE702C01027,APL APOLLO TUBES LTD,APLAPOLLO,22910401,52678850,21493382.17,No Fresh Positions\n"
        "30-NOV-2026,INE522D01027,MANAPPURAM FINANCE LTD,MANAPPURAM,82205057,86592000,68286190.82,No Fresh Positions\n"
        "30-NOV-2026,INE466L01038,360 ONE WAM LIMITED,360ONE,57218515,7833500,4876083.48,49481505\n"
    )
    mwpl = _parse_combineoi_csv(csv_sample)
    assert mwpl["APLAPOLLO"] == 93.81
    assert mwpl["MANAPPURAM"] == 83.07
    assert mwpl["360ONE"] == 8.52


def test_wash_bulk_filter_and_preopen_satellite_promotion():
    from quant_factory import parse_bulk_deals_25cr, select_dynamic_satellites

    bulk_csv = (
        "Date,Symbol,Security Name,Client Name,Buy/Sell,Quantity Traded,Trade Price / Wght. Avg. Price,Remarks\n"
        "01-DEC-2026,TEJASNET,Tejas Networks,HFT PROP,BUY,1000000,730.00,-\n"
        "01-DEC-2026,TEJASNET,Tejas Networks,HFT PROP,SELL,1001000,730.00,-\n"
        "01-DEC-2026,CORONA,Corona Remedies,SEPIA,SELL,5000000,1024.80,-\n"
        "01-DEC-2026,CORONA,Corona Remedies,AXIS MF,BUY,2638563,1024.80,-\n"
    )
    deals = parse_bulk_deals_25cr(bulk_csv, {"CORONA", "TEJASNET"}, min_cr=25.0)
    syms = {d["sym"] for d in deals}
    assert "TEJASNET" not in syms, "Paired wash buy+sell churn must be suppressed"
    assert "CORONA" in syms, "Net directional institutional flow >=25Cr must remain"

    bhav = {
        "QUIETCO": {"close": 500.0, "qty": 4000000, "trades": 12000, "ats": 333.0},  # 200Cr T-1
        "PAYTM": {"close": 1800.0, "qty": 600000, "trades": 8000, "ats": 75.0},      # 108Cr T-1 + huge pre-open gap
    }
    pre = {"PAYTM": {"iep": 1750.0, "gap_pct": -2.78, "preopen_to_cr": 4.2, "basis_shock_bps": -220.0}}
    sats = select_dynamic_satellites(bhav, [], set(), set(), max_sat=1, preopen_map=pre)
    assert sats == ["PAYTM"], f"Liquid pre-open shock mover must be promoted to top satellite, got {sats}"


def test_pr2_adv_tiered_slippage_and_satellite_sector_mapping():
    from intraday_core import estimate_adv_tiered_exec_cost
    from quant_factory import map_tv_sector_to_nse

    c_buy = estimate_adv_tiered_exec_cost(1000.0, 100, adv_inr=1e9, side="BUY", hhmm=1000)
    c_sell = estimate_adv_tiered_exec_cost(1000.0, 100, adv_inr=1e9, side="SELL", hhmm=1000)
    c_burst = estimate_adv_tiered_exec_cost(1000.0, 100, adv_inr=6e9, side="BUY", hhmm=930)
    assert c_buy["base_bps"] == 5.5
    assert c_sell["oneway_rate"] == pytest.approx(round((5.5 / 10000.0) * 1.15, 6))
    assert c_burst["oneway_rate"] == pytest.approx(round((2.0 / 10000.0) * 1.35, 6))

    assert map_tv_sector_to_nse("Technology Services", "Packaged Software") == "IT"
    assert map_tv_sector_to_nse("Finance", "Major Banks") == "BANK"
    assert map_tv_sector_to_nse("Electronic Technology", "Aerospace & Defense") == "IT"
    assert map_tv_sector_to_nse("Transportation", "Airlines") == "AVIATION"


def test_pr3_tod_rvol_adx_and_contract_sizing():
    prev = [_bar(555 + i * 5, 100, 101, 99, 100.5, v=300000.0, d="2026-11-25") for i in range(15)]
    prev += [_bar(700 + i * 5, 100, 101, 99, 100.5, v=80000.0, d="2026-11-25") for i in range(10)]
    today = [_bar(555 + i * 5, 100, 101, 99, 100.5, v=300000.0, d="2026-11-26") for i in range(6)]
    today += [_bar(720, 100, 101, 99, 100.5, v=160000.0, d="2026-11-26")]
    assert 1.9 <= compute_time_of_day_rvol(today, prev, 720) <= 2.1

    sz_cap = size_vol_parity_v21(entry_px=1000.0, sl_px=991.5, gross_risk_inr=1100.0, max_leverage=5.0, equity=100000.0, adv_inr=6e9)
    assert sz_cap["ok"] is True and sz_cap["notional"] <= 125000.0
    assert sz_cap["reward_to_friction"] >= 8.0


def test_pr4_golden_cross_language_parity_15_fixtures():
    import json
    from pathlib import Path
    from tests.generate_golden_parity import build_golden_fixtures

    fix_path = Path(__file__).resolve().parents[2] / "test" / "golden_parity_fixtures.json"
    disk = json.loads(fix_path.read_text(encoding="utf-8"))
    live = build_golden_fixtures()
    assert disk["count"] == 15
    assert disk == live, "golden_parity_fixtures.json must match current intraday_core math"


def test_pr4_5m_parquet_archiver_and_drift(tmp_path):
    import pandas as pd
    import importlib.util
    from archive_5m_and_drift import append_5m_bars_to_archive, compute_sim_vs_live_drift

    drift = compute_sim_vs_live_drift(offline=True)
    assert drift["contract_schema_version"] == "24.2.0"
    assert drift["nse_txn_pct"] == 0.0000307

    if importlib.util.find_spec("pyarrow") is not None:
        idx = pd.date_range("2026-12-01 09:15", periods=3, freq="5min", tz="Asia/Kolkata")
        df = pd.DataFrame({"Open": [100.0, 101.0, 102.0], "High": [102.0, 103.0, 104.0], "Low": [99.0, 100.0, 101.0], "Close": [101.0, 102.0, 103.0], "Volume": [1000, 1100, 1200]}, index=idx)
        arch_p = tmp_path / "test_5m.parquet"
        r1 = append_5m_bars_to_archive({"TCS.NS": df}, archive_path=arch_p)
        r2 = append_5m_bars_to_archive({"TCS.NS": df}, archive_path=arch_p)
        assert r1["ok"] is True and r1["rows_total"] == 3
        assert r2["rows_total"] == 3, "Duplicate timestamps must deduplicate cleanly"


def test_v24_1_timings_multiholiday_nudge_and_shield():
    # 1. Multi-day holiday shift (e.g., Wed+Thu holidays when Tue wasn't Nifty or synthetic Wed/Thu holiday)
    syn_hols = {"2027-04-14", "2027-04-15", "2027-04-13"}
    assert is_nse_expiry_day("2027-04-12", syn_hols) == "NIFTY_WEEKLY"
    syn_sensex_2day = {"2027-05-06", "2027-05-07"}  # Thu + Fri synthetic holidays -> Wed not Nifty -> Sensex shifts to Wed
    assert is_nse_expiry_day("2027-05-05", {"2027-05-06"}) == "SENSEX_WEEKLY"
    assert is_nse_expiry_day("2027-03-22") == "NONE"  # Updated 2027 Holi holiday
    assert is_nse_expiry_day("2027-04-19") == "NONE"  # Added 2027 Mahavir Jayanti

    # 2. Odd-decimal stop nudge avoids .00 / .50 by > 0.15
    assert nudge_odd_stop(1000.00, "LONG") == 999.80
    assert nudge_odd_stop(1000.50, "LONG") == 1000.30
    assert nudge_odd_stop(1000.00, "SHORT") == 1000.20
    assert nudge_odd_stop(1000.50, "SHORT") == 1000.70
    assert nudge_odd_stop(999.75, "LONG") == 999.75

    # 3. 30m flash-spike freeze & 42 -> 52 2-bar CASH_SHIELD exit hysteresis
    normal_bars = [_bar(555 + i * 5, 26000 + i * 10, 26015 + i * 10, 25995 + i * 10, 26010 + i * 10, d="2026-12-08") for i in range(10)]
    spike_bars = list(normal_bars) + [_bar(605, 26100, 26320, 26095, 26105, d="2026-12-08")]  # range 225 vs ~20 avg, upper wick 95%
    sec_strong = {"b_sec": 0.78, "spread_sec": 2.4}
    g_freeze = evaluate_predictability_shield_v21(
        610, "2026-12-08", spike_bars, spike_bars, {"price": 15.0, "chgPct": 0.0}, sec_strong, {}, None
    )
    assert g_freeze["regime"] == "CASH_SHIELD"

    # Exiting CASH_SHIELD requires P_Score >= 52 for 2 consecutive bars (not just >= 42)
    flat_bars = [_bar(555 + i * 5, 26000 + i * 3, 26012 + i * 3, 25995 + i * 3, 26003 + i * 3, d="2026-12-08") for i in range(10)]
    sec_mid = {"b_sec": 0.40, "spread_sec": 1.0}
    g_low = evaluate_predictability_shield_v21(
        610, "2026-12-08", flat_bars, flat_bars, {"price": 21.0, "chgPct": 0.0}, sec_mid, {}, {"regime": "CASH_SHIELD", "consec_up": 0}
    )
    assert 42 <= g_low["p_score"] < 52, f"Expected p_score in [42, 51], got {g_low['p_score']}"
    assert g_low["regime"] == "CASH_SHIELD"

    g_exit1 = evaluate_predictability_shield_v21(
        615, "2026-12-08", normal_bars, normal_bars, {"price": 15.0, "chgPct": 0.0}, sec_strong, {}, {"regime": "CASH_SHIELD", "consec_up": 0}
    )
    assert g_exit1["p_score"] >= 52 and g_exit1["regime"] == "CASH_SHIELD" and g_exit1["consec_up"] == 1
    g_exit2 = evaluate_predictability_shield_v21(
        620, "2026-12-08", normal_bars, normal_bars, {"price": 15.0, "chgPct": 0.0}, sec_strong, {}, g_exit1
    )
    assert g_exit2["regime"] in ("SELECTIVE_ROTATION", "TREND_FULL")


def test_sec_list_mixed_case_header_parser(monkeypatch):
    from quant_factory import fetch_sec_list_bands

    class FakeResp:
        status_code = 200
        text = 'Symbol,Series,Security Name,Band,Remarks\nWIPRO,EQ,WIPRO LTD,NO BAND,"-"\nCUPID,EQ,CUPID LTD,20,"-"\nFOO,BE,FOO,5,"-"\n'

    class FakeSess:
        def get(self, url, timeout=15):
            return FakeResp()

    res = fetch_sec_list_bands(FakeSess(), active_syms={"WIPRO", "CUPID"})
    assert res == {"WIPRO": "NO BAND", "CUPID": "20"}


def test_v24_2_phase0_operational_fixes(tmp_path):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from quant_factory import _should_skip_non_trading_day, _atomic_write_json

    ist = ZoneInfo("Asia/Kolkata")
    assert _should_skip_non_trading_day(datetime(2026, 12, 19, 19, 0, tzinfo=ist), force=False)[0] is True
    assert _should_skip_non_trading_day(datetime(2026, 12, 25, 9, 0, tzinfo=ist), force=False)[0] is True
    assert _should_skip_non_trading_day(datetime(2026, 12, 19, 19, 0, tzinfo=ist), force=True)[0] is False
    assert _should_skip_non_trading_day(datetime(2026, 12, 21, 9, 0, tzinfo=ist), force=False)[0] is False

    tgt = tmp_path / "cache.json"
    _atomic_write_json(tgt, {"ok": True})
    assert tgt.exists() and not tgt.with_suffix(".json.tmp").exists()

    # anti_ruin_throttle requires equity < 0.985*peak before rolling_pf < 0.85 trips DRAWDOWN_3X
    assert anti_ruin_throttle(100181.26, rolling_pf=0.43, peak_equity=101521.46)["tier"] == "NORMAL_5X"
    assert anti_ruin_throttle(99800.0, rolling_pf=0.43, peak_equity=101521.46)["tier"] == "DRAWDOWN_3X"
    assert anti_ruin_throttle(98500.0, rolling_pf=1.50, peak_equity=101521.46)["tier"] == "DRAWDOWN_3X"












