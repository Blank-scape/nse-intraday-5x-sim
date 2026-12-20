"""
Generate 15 cross-language Golden Parity Fixtures (Python <-> Google Apps Script Contract).
Verifies <= Rs 0.05 rupee parity across statutory fees, ADV_TIERED_BPS slippage, clamped sizing,
calendars, ToD RVOL, Wilder ADX, and NSE dynamic flex bands.
"""

from __future__ import annotations

import json
import math
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR / "scripts"))

from intraday_core import (
    ZerodhaMisFriction,
    compute_time_of_day_rvol,
    compute_wilder_adx,
    detect_nse_band_wall,
    estimate_adv_tiered_exec_cost,
    get_session_timings,
    is_nse_expiry_day,
    size_vol_parity_v21,
)


def _eu_open_min(date_str: str) -> int:
    dt_lon = datetime.strptime(date_str[:10] + " 08:00", "%Y-%m-%d %H:%M").replace(tzinfo=ZoneInfo("Europe/London"))
    dt_ist = dt_lon.astimezone(ZoneInfo("Asia/Kolkata"))
    return dt_ist.hour * 60 + dt_ist.minute


def build_golden_fixtures() -> dict:
    fixtures = []

    # Cases 1-5: Zerodha 2026 MIS statutory fees + ADV_TIERED_BPS slippage
    friction_cases = [
        ("case_01_small_long_subcap", "LONG", 20, 500.0, 510.0, 1e9, 1015),
        ("case_02_mid_long_exit_cap", "LONG", 60, 1100.0, 1120.0, 2e9, 1100),
        ("case_03_nifty50_short_open_burst", "SHORT", 90, 1000.0, 988.0, 8e9, 930),
        ("case_04_midcap_long_loss", "LONG", 40, 1000.0, 990.0, 8e8, 1130),
        ("case_05_small_adv_highpx_long", "LONG", 8, 4500.0, 4560.0, 3e8, 1330),
    ]
    for cid, direction, qty, entry_px, exit_px, adv_inr, hhmm in friction_cases:
        stat = ZerodhaMisFriction.calculate(direction, qty, entry_px, exit_px, include_slippage=False, exit_legs=1)
        s_in = estimate_adv_tiered_exec_cost(entry_px, qty, adv_inr=adv_inr, side=("BUY" if direction == "LONG" else "SELL"), hhmm=hhmm)
        s_out = estimate_adv_tiered_exec_cost(exit_px, qty, adv_inr=adv_inr, side=("SELL" if direction == "LONG" else "BUY"), hhmm=hhmm)
        dyn_slip = round(s_in["total_inr"] + s_out["total_inr"], 2)
        gross = round(((exit_px - entry_px) if direction == "LONG" else (entry_px - exit_px)) * qty, 2)
        net = round(gross - stat.total - dyn_slip, 2)
        fixtures.append({
            "id": cid,
            "kind": "friction_and_slippage",
            "input": {
                "direction": direction, "qty": qty, "entryPx": entry_px,
                "exitPx": exit_px, "advInr": adv_inr, "hhmm": hhmm,
            },
            "expected": {
                "statutory": stat.total, "brokerage": stat.brokerage, "stt": stat.stt,
                "txnCharges": stat.txn_charges, "sebiCharges": stat.sebi_charges,
                "stampDuty": stat.stamp_duty, "gst": stat.gst,
                "slipInRate": s_in["oneway_rate"], "slipOutRate": s_out["oneway_rate"],
                "dynSlipInr": dyn_slip, "netPnlInr": net,
            },
        })

    # Cases 6-9: Contract clamped sizing [650, 1100], 125k max notional, 1R >= 5x & T1 >= 8x
    sizing_cases = [
        ("case_06_trend_normal_125k_ok", 1000.0, 991.0, 950.0, 5.0, 100000.0, False, "LONG", 2.5, 6e9),
        ("case_07_short_floor_650_ok", 1200.0, 1215.0, 650.0, 5.0, 100000.0, False, "SHORT", 2.5, 2e9),
        ("case_08_sub_55k_high_atr_allowed", 420.0, 412.0, 650.0, 5.0, 100000.0, False, "LONG", 3.2, 2e9),
        ("case_09_tight_sl_below_min_reject", 1000.0, 993.0, 950.0, 5.0, 100000.0, False, "LONG", 2.5, 5e8),
    ]
    for cid, epx, slpx, risk_inr, lev, eq, wide, d, rem_atr, adv_inr in sizing_cases:
        res = size_vol_parity_v21(
            entry_px=epx, sl_px=slpx, gross_risk_inr=risk_inr, max_leverage=lev,
            equity=eq, wide_thesis=wide, direction=d, rem_atr_pct=rem_atr, adv_inr=adv_inr,
        )
        fixtures.append({
            "id": cid,
            "kind": "sizing",
            "input": {
                "entryPx": epx, "slPx": slpx, "slDist": round(abs(epx - slpx), 6),
                "riskBudgetInr": risk_inr, "maxLeverage": lev, "equity": eq,
                "wideThesis": wide, "direction": d, "remAtrPct": rem_atr, "advInr": adv_inr,
            },
            "expected": {
                "ok": bool(res["ok"]),
                "qty": int(res.get("qty", 0)),
                "notional": float(res.get("notional", 0.0)),
                "t1Px": float(res.get("t1_px", 0.0)),
            },
        })

    # Cases 10-12: Session calendar, expiry & EU DST
    cal_cases = [
        ("case_10_pre_cas_dec04", "2026-12-04"),
        ("case_11_post_cas_tue_expiry_dec08", "2026-12-08"),
        ("case_12_diwali_holiday_nov10", "2026-11-10"),
    ]
    for cid, d_str in cal_cases:
        t = get_session_timings(d_str)
        exp = is_nse_expiry_day(d_str)
        eu_m = _eu_open_min(d_str)
        fixtures.append({
            "id": cid,
            "kind": "calendar",
            "input": {"dateStr": d_str},
            "expected": {
                "eodMlimit": int(t["eod_flatten"]),
                "eodAudit": int(t["eod_audit"]),
                "expiryType": exp,
                "euOpenMin": int(eu_m),
            },
        })

    # Case 13: All-day ToD RVOL at 12:00 IST (720m)
    prev_tod = [
        {"dateStr": "2026-11-30", "minutesIst": 560, "o": 100, "h": 101, "l": 99, "c": 100.5, "v": 300000.0},
        {"dateStr": "2026-11-30", "minutesIst": 715, "o": 100, "h": 101, "l": 99, "c": 100.5, "v": 80000.0},
        {"dateStr": "2026-11-30", "minutesIst": 720, "o": 100, "h": 101, "l": 99, "c": 100.5, "v": 90000.0},
        {"dateStr": "2026-11-30", "minutesIst": 725, "o": 100, "h": 101, "l": 99, "c": 100.5, "v": 80000.0},
    ]
    today_tod = [
        {"dateStr": "2026-12-01", "minutesIst": 555, "o": 100, "h": 101, "l": 99, "c": 100.5, "v": 350000.0},
        {"dateStr": "2026-12-01", "minutesIst": 720, "o": 100, "h": 102, "l": 100, "c": 101.8, "v": 160000.0},
    ]
    fixtures.append({
        "id": "case_13_tod_rvol_1200",
        "kind": "tod_rvol",
        "input": {"prevBars": prev_tod, "todayBars": today_tod, "minutesIst": 720},
        "expected": {"rvol": compute_time_of_day_rvol(today_tod, prev_tod, 720)},
    })

    # Case 14: Overnight-gap safe Wilder ADX
    adx_bars = []
    for i in range(18):
        adx_bars.append({"dateStr": "2026-11-30", "minutesIst": 555 + i * 5, "o": 100 + i * 0.5, "h": 102 + i * 0.5, "l": 99 + i * 0.5, "c": 101 + i * 0.5, "v": 50000})
    for i in range(18):
        adx_bars.append({"dateStr": "2026-12-01", "minutesIst": 555 + i * 5, "o": 130 + i * 0.7, "h": 132 + i * 0.7, "l": 129 + i * 0.7, "c": 131 + i * 0.7, "v": 60000})
    fixtures.append({
        "id": "case_14_wilder_adx_gap_safe",
        "kind": "wilder_adx",
        "input": {"bars": adx_bars, "period": 14},
        "expected": {"adx": compute_wilder_adx(adx_bars, 14)},
    })

    # Case 15: NSE Band Wall F&O Flex vs Cash
    bw_fno = detect_nse_band_wall(9.6, is_fno=True)
    bw_cash = detect_nse_band_wall(12.0, is_fno=False)
    fixtures.append({
        "id": "case_15_nse_band_wall",
        "kind": "band_wall",
        "input": {"fnoDayPct": 9.6, "cashDayPct": 12.0},
        "expected": {
            "fnoNearWall": bool(bw_fno["near_wall"]), "fnoBandPct": float(bw_fno["band_pct"]),
            "cashNearWall": bool(bw_cash["near_wall"]), "cashBandPct": float(bw_cash["band_pct"]),
        },
    })

    return {"schema_version": "24.2.0", "count": len(fixtures), "fixtures": fixtures}


def main() -> None:
    out_path = ROOT_DIR / "test" / "golden_parity_fixtures.json"
    payload = build_golden_fixtures()
    assert payload["count"] == 15
    out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"Wrote {payload['count']} golden parity fixtures -> {out_path}")


if __name__ == "__main__":
    main()
