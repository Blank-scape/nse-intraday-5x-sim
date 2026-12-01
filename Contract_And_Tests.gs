/**
 * ============================================================================
 * CONTRACT, SCHEMA BINDER, SAFE CACHE & V8 PREFLIGHT SUITE (v23.0 LEAN-APEX)
 * Pure Apps Script V8 + Node.js compatible (zero I/O unit verification)
 * 7 Visible Tabs (+ 2 Hidden System Tabs: _STATE_STORE, Quant_Daily_Cache)
 * ============================================================================
 */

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
  assert(schemaKeys.length === 7, "Lean v23.0 must have exactly 7 TAB_SCHEMAS");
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

  if (typeof Logger !== "undefined") Logger.log("ALL V23.0 LEAN CONTRACT PREFLIGHT INVARIANT TESTS PASSED.");
  return true;
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = {
    TAB_SCHEMAS: TAB_SCHEMAS,
    bindSchema_: bindSchema_,
    assertFinite_: assertFinite_,
    numSanitize_: numSanitize_,
    calculateZerodhaMisFriction_: calculateZerodhaMisFriction_,
    aggregateClosed5mBars_: aggregateClosed5mBars_,
    safeCachePut_: safeCachePut_,
    runPreflightSuite_: runPreflightSuite_
  };
}
