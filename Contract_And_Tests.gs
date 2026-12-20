/**
 * ============================================================================
 * CONTRACT, SCHEMA BINDER, SAFE CACHE & V8 PREFLIGHT SUITE (v24.0 APEX-PRIME)
 * Pure Apps Script V8 + Node.js compatible (zero I/O unit verification)
 * 7 Visible Tabs (+ 2 Hidden System Tabs: _STATE_STORE, Quant_Daily_Cache)
 * ============================================================================
 */

const CONTRACT_SCHEMA_VERSION = "24.2.0";

const STRATEGY_CONTRACT = getStrategyContract_();

function getStrategyContract_() {
  return Object.freeze({
    schema_version: "24.2.0",
  engine_version: "v24.2-APEX-PRIME",
  timezone: "Asia/Kolkata",
  rounding: {
    price_decimals: 2,
    inr_decimals: 2,
    mode: "HALF_UP",
    stop_avoid_round_buffer_inr: 0.15,
    tick_size_default: 0.05
  },
  calendar: {
    nse_holidays: [
      "2026-01-26", "2026-03-03", "2026-03-26", "2026-03-31",
      "2026-04-03", "2026-04-14", "2026-05-01", "2026-05-28",
      "2026-06-26", "2026-09-14", "2026-10-02", "2026-10-20",
      "2026-11-10", "2026-11-24", "2026-12-25",
      "2027-01-26", "2027-03-06", "2027-03-10", "2027-03-22",
      "2027-03-26", "2027-04-14", "2027-04-15", "2027-04-19",
      "2027-05-01", "2027-05-17", "2027-06-16", "2027-08-15",
      "2027-10-02", "2027-10-10", "2027-10-29", "2027-11-14",
      "2027-12-25"
    ],
    macro_event_days: {
      "2026-12-04": "RBI_MPC",
      "2026-12-10": "MACRO_EVENT",
      "2027-02-01": "UNION_BUDGET",
      "2027-02-05": "RBI_MPC"
    },
    expiry_rules: {
      nifty_weekly_weekday_utc: 2,
      sensex_weekly_weekday_utc: 4,
      shift_to_prev_day_on_holiday: true
    }
  },
  session_timings: {
    pre_cas_before_date: "2026-12-07",
    pre_cas: {
      entry_start_hhmm: 925,
      new_entry_cutoff_hhmm: 1435,
      eod_flatten_hhmm: 1507,
      eod_hard_kill_hhmm: 1509,
      flat_sleep_hhmm: 1511,
      eod_audit_hhmm: 1535
    },
    post_cas: {
      entry_start_hhmm: 925,
      new_entry_cutoff_hhmm: 1445,
      eod_flatten_hhmm: 1515,
      eod_hard_kill_hhmm: 1517,
      flat_sleep_hhmm: 1520,
      eod_audit_hhmm: 1546
    },
    premarket_p0b_hhmm: 845,
    eod_front_run_trim_enabled: false,
    eod_1m_trail_enabled: false,
    eod_tighten_enabled: false
  },
  friction_zerodha_2026_mis: {
    brokerage_pct: 0.0003,
    brokerage_cap_per_order_inr: 20.0,
    stt_sell_pct: 0.00025,
    nse_txn_pct: 0.0000307,
    sebi_pct: 0.000001,
    stamp_duty_buy_pct: 0.00003,
    gst_pct: 0.18
  },
  slippage_model: {
    mode: "ADV_TIERED_BPS",
    entry_slip_baked_into_price: false,
    sell_asymmetry_mult: 1.15,
    open_burst_hhmm_end: 940,
    open_burst_mult: 1.35,
    adv_tiers_cr: [
      { min_adv_cr: 500, one_way_bps: 2.0 },
      { min_adv_cr: 150, one_way_bps: 3.5 },
      { min_adv_cr: 50, one_way_bps: 5.5 },
      { min_adv_cr: 0, one_way_bps: 8.0 }
    ]
  },
  regime_and_risk: {
    starting_capital_inr: 100000.0,
    leverage_max: 5,
    unified_pool_mode: true,
    max_trades_per_day: 3,
    max_trades_per_month: 45,
    max_entries_per_symbol_per_day: 1,
    max_open_slots_per_sector: 1,
    second_bullet_enabled: false,
    daily_max_loss_pct: 0.025,
    daily_max_loss_floor_inr: 1500.0,
    consecutive_loss_min_r: -0.35,
    consecutive_loss_cooldown_count: 2,
    consecutive_loss_hard_stop_count: 3,
    cooldown_minutes_before_1230: 45,
    cooldown_stops_afternoon_after_min: 750,
    vix_hard_max: 24.5,
    vix_spike_hard_pct: 12.0,
    p_score_trend_min: 68,
    p_score_selective_min: 42,
    cash_shield_exit_p_score: 52,
    cash_shield_exit_consec_bars: 2,
    flash_spike_atr_mult: 3.0,
    flash_spike_wick_pct: 0.60,
    flash_spike_freeze_mins: 30,
    profit_floor_enabled: false,
    profit_floor_trigger_r: 3.0,
    profit_floor_lock_frac: 0.50,
    hwm_throttle: {
      normal_dd_gt: -0.025,
      drawdown_3x_dd_gt: -0.060,
      rolling_pf_window: 20,
      rolling_pf_min_trades: 15,
      rolling_pf_threshold: 0.85,
      rolling_pf_start_date: "2026-12-16",
      rolling_pf_eq_dd_gate: 0.985,
      normal: { max_leverage: 5, risk_mult: 1.0, max_slots: 3 },
      drawdown_3x: { max_leverage: 3, risk_mult: 0.60, max_slots: 1 },
      survival: { max_leverage: 1, risk_mult: 0.0, max_slots: 0, paper_only: true }
    },
    regime_multipliers: {
      TREND_FULL: { core_slots: 2, be_bonus_slot: 1, risk_mult: 1.00, direction_max_trend: 2, direction_max_counter: 1 },
      SELECTIVE_ROTATION: { core_slots: 2, be_bonus_slot: 0, risk_mult: 0.80, direction_max_trend: 2, direction_max_counter: 1 },
      UNPREDICTABLE_CASH_SHIELD: { core_slots: 0, be_bonus_slot: 0, risk_mult: 0.00, direction_max_trend: 0, direction_max_counter: 0 }
    }
  },
  sizing: {
    base_risk_pct_equity: 0.0095,
    risk_inr_floor: 650.0,
    risk_inr_cap: 1100.0,
    notional_min_inr: 0,
    notional_max_inr: 125000.0,
    max_single_notional_bp_frac: 0.33,
    min_even_qty: 4,
    price_min_inr: 150.0,
    price_max_inr: 15000.0,
    sl_min_pct: 0.0085,
    sl_max_pct_tech: 0.0185,
    sl_max_pct_catalyst: 0.0220,
    sl_daily_atr_mult: 0.45,
    min_1r_to_friction_multiple: 5.0,
    min_t1_to_friction_multiple: 8.0,
    max_friction_to_1r_pct: 0.20,
    t1_target_r: 1.85,
    t1_min_r_after_atr_cap: 1.35,
    t1_room_atr_mult: 1.25,
    t2_target_r: 3.00
  },
  signals_and_playbooks: {
    synchronous_intraday_ai_enabled: false,
    premarket_p0b_ai_enabled: true,
    midday_p0b_ai_enabled: false,
    daily_atr_min_pct: 1.4,
    daily_atr_max_pct: 7.5,
    min_mcap_long_cr: 5000,
    min_mcap_short_cr: 10000,
    min_adv_cr: 50,
    q_score_cutoff_tech: 70.0,
    q_score_cutoff_catalyst: 70.0,
    counter_trend_long_override_enabled: false,
    nifty_min_chg_long_pct: 0.15,
    nifty_max_chg_short_pct: -0.15,
    require_sector_vwap_alignment: true,
    tod_rvol_window_mins: 10,
    expiry_midday_rvol_min: 2.2,
    e1_orb_drive: {
      start_min_ist: 580,
      end_min_ist: 630,
      min_rvol: 1.65,
      min_clv_dir: 0.35,
      max_adverse_wick_pct: 0.30,
      max_ext_vwap_atr: 1.25,
      max_open_move_atr_frac: 0.55,
      max_gap_atr_mult: 0.85,
      stop_anchor_mode: "STRUCTURAL_CLAMPED"
    },
    e1_overgap_exhaustion: {
      start_min_ist: 565,
      end_min_ist: 630,
      min_gap_z: 1.65,
      min_rvol: 1.80,
      max_nifty_chg_pct: 0.85,
      min_upper_wick_pct: 0.28,
      max_clv: -0.25
    },
    e2_vwap_reload: {
      enabled: false,
      start_min_ist: 615,
      end_min_ist: 815,
      min_adx: 21.0,
      midday_lull_min_adx: 23.0,
      min_rvol: 1.45,
      midday_lull_min_rvol: 1.65,
      min_day_chg_dir_pct: 1.10,
      vwap_ext_min_atr: -0.45,
      vwap_ext_max_atr: 0.45,
      min_clv_dir: 0.35
    },
    e3_pm_momentum: {
      enabled: false,
      min_rvol: 1.55,
      min_adx: 20.0,
      min_clv_dir: 0.35,
      max_ext_vwap_atr: 1.35,
      strong_morning_r1_pct: 0.60
    }
  },
  exits: {
    intrabar_1m_sl_before_mfe: true,
    update_mfe_mae_from_1m_bars: true,
    step1_lock_trigger_r: 1.00,
    step1_lock_sl_r: -0.25,
    true_net_be_trigger_r: 1.20,
    require_5m_close_for_trail: false,
    t1_mode: "LOCK_AND_TRAIL",
    t1_lock_sl_r: 1.20,
    t1_chandelier_atr_mult: 2.0,
    fast_failure_tech: {
      min_hold_mins: 20,
      max_peak_r: 0.20,
      consec_5m_wrong_vwap_closes: 2,
      or_cur_r_lte: -0.35
    },
    stagnation_tech: {
      min_hold_mins: 65,
      max_peak_r: 0.45,
      max_cur_r: 0.05
    },
    fast_failure_catalyst: {
      min_hold_mins: 35,
      max_peak_r: 0.20,
      cur_r_lte: -0.45
    },
    nse_band_wall_profit_r_min: 0.50
  },
  runtime_safety: {
    in_flight_lock_ttl_sec: 55,
    tick_wall_clock_budget_ms: 42000,
    lock_service_timeout_ms: 4000,
    quote_max_staleness_sec: 90,
    quote_jump_anomaly_pct: 0.035,
    auto_holiday_cache_ttl_sec: 21600,
    tv_prefilter_max_symbols: 25,
    tv_prefilter_min_abs_chg_pct: 0.55,
    tv_prefilter_min_rvol: 1.15
  }
  });
}

const TAB_SCHEMAS = Object.freeze({
  Active_Trade_Tickets: {
    headerRow: 4,
    required: [
      "Trade_ID", "Date_Issued", "Symbol", "Segment_Leverage", "Direction",
      "Playbook", "Entry_Trigger", "Entry_Price", "Live_CMP", "Stop_Loss",
      "Target_1", "Target_2", "Qty", "Total_Exposure", "Cash_Margin",
      "Status", "Exit_State", "Stage_Init_Ts", "Last_Tick_Ts",
      "Net_Unrealized_MTM", "Setup_Rationale"
    ]
  },
  Audited_Ledger_and_Friction: {
    headerRow: 4,
    required: [
      "Trade_ID", "Date_Issued", "Date_Exited", "Session_Date", "Symbol",
      "Segment", "Direction", "Playbook", "Exit_Qty", "Entry_Price",
      "Exit_Price", "Buy_Turnover", "Sell_Turnover", "Gross_PnL",
      "Brokerage", "STT", "Txn_Charges", "SEBI_Charges", "Stamp_Duty",
      "GST", "Slippage_Cost", "Total_Friction", "Net_PnL", "Net_ROI",
      "Exit_Reason", "Market_Regime", "MFE_R", "MAE_R", "Hold_Mins"
    ],
    optional: [
      "Parent_Trade_ID", "Entry_Regime", "Exit_Regime",
      "Signal_Bar_Ts", "Fill_Latency_Sec", "Intended_1R_Rs"
    ]
  },
  Opportunity_Rotation_Matrix: {
    headerRow: 4,
    required: [
      "Radar_Slot", "Symbol", "Verified_CMP", "Sector", "Playbook",
      "Entry_Retest", "Stop_Loss", "Target_1", "T1_Reward_%", "Risk_%",
      "RVOL_ToD", "Q_Score", "Thesis_State"
    ]
  },
  Pre_Market_Thesis: {
    headerRow: 10,
    required: [
      "Ticker", "Sector", "Catalyst_Tier", "Catalyst_Summary", "Bias",
      "Valid_Date", "Gap_Z_0909", "Final_Gap_Z_0916"
    ]
  },
  AI_Veto_Audit_Log: {
    headerRow: 1,
    required: [
      "Session_Date", "Ts_IST", "Persona_ID", "Interrupt_ID", "Symbol",
      "Cand_Hash", "Q_Score", "Regime_Mode", "AI_Decision", "Veto_Flags",
      "P_Fail", "Model_Used", "Latency_Ms", "Signal_Px", "Fill_Px_Post_AI",
      "Det_SL", "Det_Target", "Actual_Net_PnL_INR", "CF_Full_Net_PnL_INR",
      "Delta_PnL_vs_CF", "MFE_MAE_R"
    ]
  },
  Daily_Session_Journal: {
    headerRow: 1,
    required: [
      "Session_Date", "Regime", "P_Score", "M_Domestic", "M_External",
      "Nifty_Chg_%", "India_VIX", "Trades_Taken", "Vetoes_Count",
      "Gross_PnL", "Total_Friction", "Net_PnL", "Ending_Equity"
    ]
  },
  Quant_Daily_Cache: {
    headerRow: 1,
    required: [
      "Symbol", "ISIN", "EDGE_Spread", "YZ_Vol", "Avg_Trade_Size_Z",
      "Noise_Area_pct", "Pledge_LTV_Flag", "FO_Ban", "PreOpen_IEP",
      "PreOpen_Gap_pct", "Corr_Peers_065", "Sector", "MWPL_Pct",
      "ADV_INR", "PreOpen_Basis_Shock_bps", "Updated_IST"
    ]
  }
});

function bindSchema_(sheetName, headerValues) {
  const spec = TAB_SCHEMAS[sheetName];
  if (!spec) throw new Error("UNKNOWN_SCHEMA: " + sheetName);
  const colMap = Object.create(null);

  for (let idx = 0; idx < headerValues.length; idx++) {
    const key = String(headerValues[idx] || "").trim();
    if (!key) continue;
    if (colMap[key] !== undefined) {
      throw new Error("DUPLICATE_HEADER in " + sheetName + ': "' + key + '" at col ' + (idx + 1));
    }
    colMap[key] = idx;
  }

  const missing = spec.required.filter(function (col) { return colMap[col] === undefined; });
  if (missing.length > 0) {
    throw new Error("SCHEMA_DRIFT in " + sheetName + ": missing [" + missing.join(", ") + "]");
  }
  return Object.freeze(colMap);
}

function getLedgerExpectedHeaders_() {
  const spec = TAB_SCHEMAS.Audited_Ledger_and_Friction;
  return spec.required.concat(spec.optional || []);
}

function assertFinite_(val, label) {
  if (typeof val !== "number" || !Number.isFinite(val)) {
    throw new Error("NON_FINITE_GUARD_TRIPPED: " + label + "=" + val);
  }
  return val;
}

function numSanitize_(val, fallback) {
  if (typeof val === "number") return Number.isFinite(val) ? val : (fallback !== undefined ? fallback : 0);
  if (val == null || val === "") return fallback !== undefined ? fallback : 0;
  const cleaned = String(val).replace(/[\u20B9,%\s]/g, "").trim();
  if (!cleaned) return fallback !== undefined ? fallback : 0;
  const n = Number(cleaned);
  return Number.isFinite(n) ? n : (fallback !== undefined ? fallback : 0);
}

/**
 * Verified 2026 Zerodha MIS Statutory Charges + Optional Slippage:
 * - Brokerage: min(Rs 20, 0.03%) per order leg (supports exitLegs = 1, 2, ...)
 * - STT: 0.025% sell-side only
 * - NSE Txn Charge: 0.00307% on turnover
 * - SEBI: 0.0001% on turnover
 * - Stamp Duty: 0.003% buy-side only
 * - GST: 18% on (Brokerage + NSE Txn + SEBI)
 * - Slippage: 0.06% RT (0.03% of total turnover) when includeSlippage !== false
 */
function calculateZerodhaMisFriction_(side, qty, entryPrice, exitPrice, includeSlippage, exitLegs) {
  assertFinite_(qty, "qty");
  assertFinite_(entryPrice, "entryPrice");
  assertFinite_(exitPrice, "exitPrice");
  if (qty <= 0 || entryPrice <= 0 || exitPrice <= 0) {
    throw new Error("INVALID_TRADE_PARAMS: qty=" + qty + ", entry=" + entryPrice + ", exit=" + exitPrice);
  }

  const legsOut = Math.max(1, Math.floor(Number(exitLegs || 1)));
  const buyVal = (side === "LONG" ? entryPrice : exitPrice) * qty;
  const sellVal = (side === "LONG" ? exitPrice : entryPrice) * qty;
  const turnover = buyVal + sellVal;

  const entryVal = entryPrice * qty;
  const exitVal = exitPrice * qty;
  const brokEntry = Math.min(20, entryVal * 0.0003);
  const brokExit = legsOut <= 1
    ? Math.min(20, exitVal * 0.0003)
    : legsOut * Math.min(20, (exitVal / legsOut) * 0.0003);
  const brokerage = Number((brokEntry + brokExit).toFixed(2));

  const stt = Number((sellVal * 0.00025).toFixed(2));
  const txnCharges = Number((turnover * 0.0000307).toFixed(2));
  const sebiCharges = Number((turnover * 0.000001).toFixed(2));
  const stampDuty = Number((buyVal * 0.00003).toFixed(2));
  const gst = Number(((brokerage + txnCharges + sebiCharges) * 0.18).toFixed(2));
  const statutory = Number((brokerage + stt + txnCharges + sebiCharges + stampDuty + gst).toFixed(2));
  const slippage = includeSlippage === false ? 0 : Number((turnover * 0.0003).toFixed(2));
  const total = Number((statutory + slippage).toFixed(2));

  assertFinite_(total, "friction.total");
  return Object.freeze({
    buyTurnover: Number(buyVal.toFixed(2)),
    sellTurnover: Number(sellVal.toFixed(2)),
    brokerage: brokerage,
    stt: stt,
    txnCharges: txnCharges,
    sebiCharges: sebiCharges,
    stampDuty: stampDuty,
    gst: gst,
    statutory: statutory,
    slippage: slippage,
    total: total
  });
}

function aggregateClosed5mBars_(barsRaw, nowEpochSec, tzOffsetSec, opts) {
  const buckets = new Map();
  const offset = Number(tzOffsetSec || 19800);
  const nseOnly = Boolean(opts && opts.isNseSession);
  for (let i = 0; i < barsRaw.length; i++) {
    const b = barsRaw[i];
    if (!b || b.ts == null || b.o == null || b.h == null || b.l == null || b.c == null) continue;
    if (!Number.isFinite(b.ts) || !Number.isFinite(b.o) || !Number.isFinite(b.h) || !Number.isFinite(b.l) || !Number.isFinite(b.c)) continue;
    if (b.o <= 0 || b.l <= 0 || b.c <= 0 || b.h < b.l) continue;
    const rawTs = b.ts > 1e11 ? Math.floor(b.ts / 1000) : b.ts;
    const bucketStart = Math.floor(rawTs / 300) * 300;
    if (bucketStart + 300 > nowEpochSec) continue;
    let cur = buckets.get(bucketStart);
    if (!cur) {
      const istMs = (bucketStart + offset) * 1000;
      const dIst = new Date(istMs);
      const y = dIst.getUTCFullYear();
      const mo = dIst.getUTCMonth() + 1;
      const da = dIst.getUTCDate();
      const dateStr = y + "-" + (mo < 10 ? "0" + mo : mo) + "-" + (da < 10 ? "0" + da : da);
      const minutesIst = dIst.getUTCHours() * 60 + dIst.getUTCMinutes();
      if (nseOnly && (minutesIst < 555 || minutesIst > 930)) continue;
      cur = {
        ts: bucketStart,
        dateStr: dateStr,
        minutesIst: minutesIst,
        o: b.o,
        h: b.h,
        l: b.l,
        c: b.c,
        v: Math.max(0, Number(b.v || 0)),
        count: 1
      };
      buckets.set(bucketStart, cur);
    } else {
      cur.h = Math.max(cur.h, b.h);
      cur.l = Math.min(cur.l, b.l);
      cur.c = b.c;
      cur.v += Math.max(0, Number(b.v || 0));
      cur.count += 1;
    }
  }
  return Array.from(buckets.values()).sort(function (a, b) { return a.ts - b.ts; });
}

function safeCachePut_(cache, key, payloadObj, ttlSec) {
  const json = typeof payloadObj === "string" ? payloadObj : JSON.stringify(payloadObj);
  let byteLen;
  if (typeof Utilities !== "undefined" && Utilities.newBlob) {
    byteLen = Utilities.newBlob(json).getBytes().length;
  } else {
    byteLen = Buffer.byteLength(json, "utf8");
  }
  if (byteLen > 95000) {
    throw new Error("CACHE_OVERFLOW_PREVENTED: key=" + key + ", bytes=" + byteLen);
  }
  if (cache && typeof cache.put === "function") {
    cache.put(key, json, ttlSec);
  }
  return byteLen;
}

function runPreflightSuite_() {
  const assert = function (cond, msg) {
    if (!cond) throw new Error("PREFLIGHT_FAIL: " + msg);
  };

  let caughtDup = false;
  try {
    bindSchema_("Audited_Ledger_and_Friction", ["Trade_ID", "Net_PnL", "Net_PnL"]);
  } catch (e) {
    caughtDup = e.message.indexOf("DUPLICATE_HEADER") !== -1;
  }
  assert(caughtDup, "Must reject duplicate headers");
  const schemaKeys = Object.keys(TAB_SCHEMAS);
  assert(schemaKeys.length === 7, "v24.0 APEX-PRIME must have exactly 7 TAB_SCHEMAS");
  schemaKeys.forEach(function (tabName) {
    const colMap = bindSchema_(tabName, TAB_SCHEMAS[tabName].required);
    assert(colMap !== null && Object.keys(colMap).length === TAB_SCHEMAS[tabName].required.length, "Schema bind failed: " + tabName);
  });

  const base = 1764046800;
  const mockBars = [
    { ts: base, o: 100, h: 101, l: 99, c: 100.5, v: 1000 },
    { ts: base + 240, o: 100.5, h: 102, l: 100, c: 101.5, v: 2000 },
    { ts: base + 300, o: 101.5, h: 103, l: 101, c: 102, v: 300 }
  ];
  const closed5m = aggregateClosed5mBars_(mockBars, base + 420);
  assert(closed5m.length === 1 && closed5m[0].v === 3000, "Partial 5m bar was not excluded");

  const fLong = calculateZerodhaMisFriction_("LONG", 500, 1000, 1010, false, 1);
  const fShort = calculateZerodhaMisFriction_("SHORT", 500, 1010, 1000, false, 1);
  const fSplit = calculateZerodhaMisFriction_("LONG", 500, 1000, 1010, false, 2);
  assert(Number.isFinite(fLong.total) && fLong.total > 0, "Friction total must be finite > 0");
  assert(fLong.stt === fShort.stt && fLong.stampDuty === fShort.stampDuty, "Symmetric legs mismatch");
  assert(Math.abs(fLong.txnCharges - (500 * 1000 + 500 * 1010) * 0.0000307) <= 0.02, "NSE 0.00307% rate mismatch");
  assert(fSplit.brokerage === 60, "2 exit legs + 1 entry leg must charge Rs 60 brokerage");

  let caughtOverflow = false;
  try {
    safeCachePut_(null, "OVERFLOW", { pad: new Array(100000).join("x") }, 60);
  } catch (e2) {
    caughtOverflow = e2.message.indexOf("CACHE_OVERFLOW_PREVENTED") !== -1;
  }
  assert(caughtOverflow, "Cache UTF-8 byte limit >95KB must throw");

  assert(numSanitize_("\u20B91,02,450.75", 0) === 102450.75, "Must parse INR formatted currency cleanly");
  assert(numSanitize_("-1.45%", 0) === -1.45, "Must parse percent string cleanly");
  assert(numSanitize_("AUTO_LIVE", 100000) === 100000, "Non-numeric string must return safe fallback");

  if (typeof require !== "undefined" && typeof __dirname !== "undefined") {
    const fs = require("fs");
    const path = require("path");
    const cfgPath = path.join(__dirname, "config", "strategy_contract.json");
    if (fs.existsSync(cfgPath)) {
      const diskContract = JSON.parse(fs.readFileSync(cfgPath, "utf8"));
      assert(JSON.stringify(diskContract) === JSON.stringify(getStrategyContract_()), "Contract_And_Tests STRATEGY_CONTRACT drifted from config/strategy_contract.json");
    }
  }

  if (typeof Logger !== "undefined") Logger.log("ALL V24.0 APEX-PRIME CONTRACT PREFLIGHT INVARIANT TESTS PASSED.");
  return true;
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = {
    CONTRACT_SCHEMA_VERSION: CONTRACT_SCHEMA_VERSION,
    getStrategyContract_: getStrategyContract_,
    STRATEGY_CONTRACT: STRATEGY_CONTRACT,
    TAB_SCHEMAS: TAB_SCHEMAS,
    getLedgerExpectedHeaders_: getLedgerExpectedHeaders_,
    bindSchema_: bindSchema_,
    assertFinite_: assertFinite_,
    numSanitize_: numSanitize_,
    calculateZerodhaMisFriction_: calculateZerodhaMisFriction_,
    aggregateClosed5mBars_: aggregateClosed5mBars_,
    safeCachePut_: safeCachePut_,
    runPreflightSuite_: runPreflightSuite_
  };
}
