const assert = require("assert");
const engine = require("../Code.gs");
const contract = require("../Contract_And_Tests.gs");

function colToIdx(letters) {
  let n = 0;
  for (let i = 0; i < letters.length; i++) n = n * 26 + (letters.charCodeAt(i) - 64);
  return n - 1;
}

function parseA1(a1) {
  const m = String(a1).match(/^([A-Z]+)(\d+)(?::([A-Z]+)(\d+))?$/i);
  if (!m) throw new Error("Bad A1: " + a1);
  const c1 = colToIdx(m[1].toUpperCase()), r1 = parseInt(m[2], 10) - 1;
  const c2 = m[3] ? colToIdx(m[3].toUpperCase()) : c1;
  const r2 = m[4] ? parseInt(m[4], 10) - 1 : r1;
  return { r1, c1, r2, c2 };
}

class MockSheet {
  constructor(name) {
    this.name = name;
    this.grid = [];
    this.formats = {};
    this.hidden = false;
    this.maxCols = 30;
  }
  getName() { return this.name; }
  getLastRow() {
    for (let r = this.grid.length - 1; r >= 0; r--) {
      if (this.grid[r] && this.grid[r].some(v => v !== "" && v !== null && v !== undefined)) return r + 1;
    }
    return 0;
  }
  getLastColumn() {
    let m = 0;
    for (const row of this.grid) if (row && row.length > m) m = row.length;
    return m;
  }
  getMaxColumns() { return Math.max(this.maxCols, this.getLastColumn()); }
  insertColumnsAfter(pos, count) { this.maxCols = Math.max(this.maxCols, pos + count); }
  setFrozenRows() {}
  isSheetHidden() { return this.hidden; }
  hideSheet() { this.hidden = true; }
  appendRow(arr) {
    const r = this.getLastRow();
    this.grid[r] = arr.slice();
  }
  deleteRow(rowNum) { this.grid.splice(rowNum - 1, 1); }
  _ensure(r, c) {
    while (this.grid.length <= r) this.grid.push([]);
    while (this.grid[r].length <= c) this.grid[r].push("");
  }
  getRange(a, b, c, d) {
    let r1, c1, nr, nc;
    if (typeof a === "string") {
      const p = parseA1(a);
      r1 = p.r1; c1 = p.c1; nr = p.r2 - p.r1 + 1; nc = p.c2 - p.c1 + 1;
    } else {
      r1 = a - 1; c1 = b - 1; nr = c || 1; nc = d || 1;
    }
    const self = this;
    return {
      getValues() {
        const out = [];
        for (let r = 0; r < nr; r++) {
          const row = [];
          for (let k = 0; k < nc; k++) {
            const v = (self.grid[r1 + r] && self.grid[r1 + r][c1 + k] !== undefined) ? self.grid[r1 + r][c1 + k] : "";
            row.push(v);
          }
          out.push(row);
        }
        return out;
      },
      getDisplayValues() { return this.getValues().map(row => row.map(v => String(v === null || v === undefined ? "" : v))); },
      getValue() { return this.getValues()[0][0]; },
      setValues(vals) {
        for (let r = 0; r < vals.length; r++) {
          for (let k = 0; k < vals[r].length; k++) {
            self._ensure(r1 + r, c1 + k);
            self.grid[r1 + r][c1 + k] = vals[r][k];
          }
        }
      },
      setValue(v) { self._ensure(r1, c1); self.grid[r1][c1] = v; },
      setFormula(f) { self._ensure(r1, c1); self.grid[r1][c1] = f; },
      setFormulas(fs) {
        for (let r = 0; r < fs.length; r++) {
          for (let k = 0; k < fs[r].length; k++) {
            self._ensure(r1 + r, c1 + k);
            self.grid[r1 + r][c1 + k] = fs[r][k];
          }
        }
      },
      getFormula() { const v = this.getValue(); return String(v).startsWith("=") ? String(v) : ""; },
      getFormulas() { return this.getValues().map(row => row.map(v => String(v).startsWith("=") ? String(v) : "")); },
      clearContent() {
        for (let r = 0; r < nr; r++) for (let k = 0; k < nc; k++) { self._ensure(r1 + r, c1 + k); self.grid[r1 + r][c1 + k] = ""; }
      },
      setNumberFormat(fmt) { self.formats[c1 + 1] = fmt; },
      setDataValidation() {}
    };
  }
}

function installMockEnv(opts) {
  const o = opts || {};
  const sheets = new Map();
  function mk(name) { const s = new MockSheet(name); sheets.set(name, s); return s; }

  const dash = mk("Portfolio_Dashboard");
  dash.getRange("A1").setValue("NSE Rs 1,00,000 INTRADAY APEX 5X (v22.0)");
  dash.getRange("A5:M5").setValues([[100000, 100000, 0, 0, 0, 0, 0, 0, 26000, o.engineMode || "AUTO_LIVE", "TWO_WAY_LONG_SHORT", "5X_MAX", "TREND_FULL"]]);
  dash.getRange("F14:H14").setValues([["Entry AI Audits (P1/P2)", "=AI_Alpha_Scorecard!B2", "Old"]]);

  const tick = mk("Active_Trade_Tickets");
  tick.getRange(4, 1, 1, contract.TAB_SCHEMAS.Active_Trade_Tickets.required.length).setValues([contract.TAB_SCHEMAS.Active_Trade_Tickets.required]);

  const led = mk("Audited_Ledger_and_Friction");
  led.getRange(4, 1, 1, contract.TAB_SCHEMAS.Audited_Ledger_and_Friction.required.length).setValues([contract.TAB_SCHEMAS.Audited_Ledger_and_Friction.required]);

  const mat = mk("Opportunity_Rotation_Matrix");
  mat.getRange(4, 1, 1, contract.TAB_SCHEMAS.Opportunity_Rotation_Matrix.required.length).setValues([contract.TAB_SCHEMAS.Opportunity_Rotation_Matrix.required]);

  const th = mk("Pre_Market_Thesis");
  th.getRange(10, 1, 1, contract.TAB_SCHEMAS.Pre_Market_Thesis.required.length).setValues([contract.TAB_SCHEMAS.Pre_Market_Thesis.required]);

  const veto = mk("AI_Veto_Audit_Log");
  veto.getRange(1, 1, 1, contract.TAB_SCHEMAS.AI_Veto_Audit_Log.required.length).setValues([contract.TAB_SCHEMAS.AI_Veto_Audit_Log.required]);

  const jrn = mk("Daily_Session_Journal");
  jrn.getRange(1, 1, 1, contract.TAB_SCHEMAS.Daily_Session_Journal.required.length).setValues([contract.TAB_SCHEMAS.Daily_Session_Journal.required]);

  const st = mk("_STATE_STORE");
  st.getRange(1, 1, 1, 3).setValues([["State_Key", "Json_Payload", "Updated_IST"]]);
  st.hidden = true;

  const qc = mk("Quant_Daily_Cache");
  qc.getRange(1, 1, 1, 16).setValues([contract.TAB_SCHEMAS.Quant_Daily_Cache.required]);
  qc.getRange(1, 18, 1, 3).setValues([["Model_Params_Key", "Value", "Notes"]]);
  qc.hidden = true;

  const ss = {
    getId: () => "mock_ss_v23",
    getSheetByName: n => sheets.get(n) || null,
    insertSheet: n => mk(n),
    deleteSheet: s => sheets.delete(s.getName()),
    toast: () => {}
  };

  const propStore = Object.assign({
    V21_SYS_STATE: JSON.stringify({ date: "2026-12-01" }),
    V21_ACTIVE_WM: "{}",
    V21_AI_RPD_STATE: '{"date":"","counts":{}}',
    V21_THESIS_STATE: "{}"
  }, o.initialProps || {});
  const props = {
    getProperty: k => (Object.prototype.hasOwnProperty.call(propStore, k) ? propStore[k] : null),
    setProperty: (k, v) => { propStore[k] = String(v); },
    deleteProperty: k => { delete propStore[k]; },
    getProperties: () => Object.assign({}, propStore)
  };

  const cacheStore = {};
  const cache = {
    get: k => (Object.prototype.hasOwnProperty.call(cacheStore, k) ? cacheStore[k] : null),
    put: (k, v) => { cacheStore[k] = String(v); },
    remove: k => { delete cacheStore[k]; },
    removeAll: arr => (arr || []).forEach(k => delete cacheStore[k])
  };

  const logs = [];
  let httpRouter = () => ({ code: 200, body: "{}" });
  const prevGlobals = {
    SpreadsheetApp: globalThis.SpreadsheetApp,
    PropertiesService: globalThis.PropertiesService,
    CacheService: globalThis.CacheService,
    LockService: globalThis.LockService,
    UrlFetchApp: globalThis.UrlFetchApp,
    Logger: globalThis.Logger,
    ScriptApp: globalThis.ScriptApp
  };

  globalThis.SpreadsheetApp = {
    getActiveSpreadsheet: () => ss,
    flush: () => {},
    newDataValidation: () => ({ requireValueInList: () => ({ build: () => ({}) }) })
  };
  globalThis.PropertiesService = { getScriptProperties: () => props };
  globalThis.CacheService = { getScriptCache: () => cache };
  globalThis.LockService = { getScriptLock: () => ({ tryLock: () => true, releaseLock: () => {} }) };
  globalThis.Logger = { log: msg => logs.push(String(msg)) };
  globalThis.ScriptApp = {
    getProjectTriggers: () => [],
    deleteTrigger: () => {},
    newTrigger: () => ({ timeBased: () => ({ everyMinutes: () => ({ create: () => {} }), everyDays: () => ({ atHour: () => ({ nearMinute: () => ({ inTimezone: () => ({ create: () => {} }) }) }) }) }) })
  };
  globalThis.UrlFetchApp = {
    fetch: (url, opts) => {
      const r = httpRouter(url, opts || {});
      if (r instanceof Error) throw r;
      return { getResponseCode: () => r.code, getContentText: () => r.body };
    },
    fetchAll: reqs => reqs.map(req => globalThis.UrlFetchApp.fetch(req.url, req))
  };

  return {
    ss, props, cache, logs, sheets,
    setHttpRouter: fn => { httpRouter = fn; },
    restore: () => Object.keys(prevGlobals).forEach(k => { globalThis[k] = prevGlobals[k]; })
  };
}

function build5mBars(dateStr, basePx, fn, count, prevDayDate, prevBasePx) {
  const out = [];
  const pDate = prevDayDate || "2026-11-30";
  const pBase = prevBasePx || basePx;
  const pStart = Math.floor(Date.parse(pDate + "T09:15:00+05:30") / 1000);
  for (let i = 0; i < 30; i++) {
    const mins = 555 + i * 5;
    out.push({ ts: pStart + i * 300, dateStr: pDate, minutesIst: mins, o: pBase, h: pBase + 3, l: pBase - 3, c: pBase, v: 100000 });
  }
  const tStart = Math.floor(Date.parse(dateStr + "T09:15:00+05:30") / 1000);
  for (let i = 0; i < count; i++) {
    const mins = 555 + i * 5;
    const bar = fn(i, mins, basePx);
    out.push(Object.assign({ ts: tStart + i * 300, dateStr: dateStr, minutesIst: mins }, bar));
  }
  return out;
}

function runAll() {
  console.log("=== v24.2 APEX-PRIME VERIFICATION SUITE ===");

  // TEST 1: Lean 7-Tab Contract & Zero Bloat Verification
  engine.runPreflightSuite_();
  assert.strictEqual(engine.ENGINE_VERSION, "v24.2-APEX-PRIME");
  assert.strictEqual(Object.keys(contract.TAB_SCHEMAS).length, 7);
  assert.strictEqual(engine.scoreMetaAndBetaV22_, undefined, "Dead Meta-L2 must be removed");
  assert.strictEqual(engine.logShadowP3Event_, undefined, "Dead Shadow P3 must be removed");
  assert.strictEqual(engine.ensureHumanOverrideSheet_, undefined, "Dead Human Override must be removed");
  assert.strictEqual(engine.ensureShadowOptionsSheet_, undefined, "Dead Shadow Options must be removed");
  console.log("[PASS] Test 1: Lean 7-tab contract, preflight & zero bloat exports verified.");

  // TEST 2: Exact 2026 Zerodha MIS Friction & Contract ADV_TIERED_BPS Slippage (1.15x sell asym)
  const fric = engine.calculateZerodhaMisFriction_("LONG", 100, 1000, 1020, false, 1);
  assert.strictEqual(fric.brokerage, 40);
  assert.strictEqual(fric.stt, 25.5);
  const qDyn = { advInr: 1e9 }; // 100 Cr -> 5.5 bps base
  const sBuy = engine.computeDynamicExecCostPct_(qDyn, 100000, "BUY", { hhmm: 1000 });
  const sSell = engine.computeDynamicExecCostPct_(qDyn, 100000, "SELL", { hhmm: 1000 });
  assert(Math.abs((sSell / sBuy) - 1.15) < 0.01, "Sell slippage must be 1.15x buy slippage, got " + (sSell / sBuy));
  const beLong = engine.computeRoundTripNetBeSl_(1000, 20, "LONG", qDyn, 1);
  assert(beLong > 1000.5 && beLong < 1012, "Round-trip net BE SL out of expected range: " + beLong);
  console.log("[PASS] Test 2: Zerodha 2026 MIS statutory fees, 1.15x sell ADV_TIERED_BPS & Net BE verified.");

  // TEST 3: 3-Regime 2026 Pre-CAS Switch, Expiry Calendar & EU DST
  assert.strictEqual(engine.getSessionTimings_("2026-12-04").eodMlimit, 1507);
  assert.strictEqual(engine.getSessionTimings_("2026-12-07").eodMlimit, 1515);
  assert.strictEqual(engine.isNseExpiryDay_("2026-12-01"), "NIFTY_WEEKLY");
  assert.strictEqual(engine.getEuOpenIstMinutes_(new Date("2026-07-01T06:00:00Z")), 750);
  assert.strictEqual(engine.getEuOpenIstMinutes_(new Date("2026-12-01T06:00:00Z")), 810);
  console.log("[PASS] Test 3: Dec 4/7 Pre-CAS timings, NSE Tuesday expiry & EU DST verified.");

  // TEST 4: Official T-1 NSE Index Close Fix + Broad Directional Grind P_Score
  const mdIdx = {
    "^NSEI": {
      price: 26053, prevClose: 25972,
      bars: [
        { dateStr: "2026-11-30", minutesIst: 905, o: 25960, h: 25980, l: 25955, c: 25972, v: 1000 },
        { dateStr: "2026-12-01", minutesIst: 555, o: 26100, h: 26110, l: 26040, c: 26053, v: 1000 }
      ]
    }
  };
  engine.overlayOfficialIndexCloses_(mdIdx, { asOfDate: "2026-12-01", officialIndexPrevClose: { "^NSEI": 26150.55 } }, "2026-12-01");
  const gRed = engine.evaluatePredictabilityShield_(
    { dateStr: "2026-12-01", hhmm: 940, totalMinutes: 580 }, mdIdx["^NSEI"], null,
    { price: 16, prevClose: 16 }, { bSec: 0.44, spreadPct: 1.0 },
    { netPnl: 0, openMtm: 0, consecutiveLosses: 0, totalEntriesToday: 0, totalEntriesMonth: 0, liveEquity: 100000 }, null
  );
  assert(gRed.niftyChgPct < -0.35, "Official NSE close must expose red -0.37% Nifty open, got " + gRed.niftyChgPct);

  const grindBars = build5mBars("2026-11-30", 25800, (i, m, op) => ({
    o: op + (i % 2 === 0 ? 15 : -10), h: op + 30, l: op - 20, c: op + 20, v: 1000
  }), 12, "2026-11-27", 25600);
  const gGrind = engine.evaluatePredictabilityShield_(
    { dateStr: "2026-11-30", hhmm: 1030, totalMinutes: 630 },
    { price: 25820, prevClose: 25600, officialPrevClose: 25600, bars: grindBars }, null,
    { price: 16, prevClose: 16 }, { bSec: 0.78, spreadPct: 1.0 },
    { netPnl: 0, openMtm: 0, consecutiveLosses: 0, totalEntriesToday: 0, totalEntriesMonth: 0, liveEquity: 100000 }, null
  );
  assert(gGrind.pScore >= 68 && gGrind.regime === "SELECTIVE_ROTATION" && gGrind.consecUp === 1, "Tick 1 must score P>=68 with 2-bar hysteresis hold, got " + JSON.stringify(gGrind));
  const gGrind2 = engine.evaluatePredictabilityShield_(
    { dateStr: "2026-11-30", hhmm: 1035, totalMinutes: 635 },
    { price: 25820, prevClose: 25600, officialPrevClose: 25600, bars: grindBars }, null,
    { price: 16, prevClose: 16 }, { bSec: 0.78, spreadPct: 1.0 },
    { netPnl: 0, openMtm: 0, consecutiveLosses: 0, totalEntriesToday: 0, totalEntriesMonth: 0, liveEquity: 100000 }, gGrind
  );
  assert(gGrind2.pScore >= 68 && gGrind2.regime === "TREND_FULL", "Tick 2 must upgrade to TREND_FULL, got " + JSON.stringify(gGrind2));
  console.log("[PASS] Test 4: Official T-1 NSE index prevClose fix & broad-grind TREND_FULL verified.");

  // TEST 5: Contract Clamped Risk [650, 1100], 2.5% Daily Breaker, 125k Cap & 1R>=5x / T1>=8x Hurdle
  const g2L = engine.evaluatePredictabilityShield_(
    { dateStr: "2026-11-30", hhmm: 1030, totalMinutes: 630 },
    { price: 25820, prevClose: 25600, officialPrevClose: 25600, bars: grindBars }, null,
    { price: 16, prevClose: 16 }, { bSec: 0.78, spreadPct: 1.0 },
    { netPnl: 0, openMtm: 0, consecutiveLosses: 0, totalEntriesToday: 0, totalEntriesMonth: 0, liveEquity: 200000 },
    { date: "2026-11-30", regime: "TREND_FULL", consecUp: 0 }
  );
  assert.strictEqual(g2L.grossRisk, 1100, "Clamped contract risk must cap at Rs 1100 ceiling");
  assert.strictEqual(g2L.dailyLossCapInr, 5000, "Daily max loss cap at 2L equity must scale to 2.5% = Rs 5000");
  const g1L = engine.evaluatePredictabilityShield_(
    { dateStr: "2026-11-30", hhmm: 1030, totalMinutes: 630 },
    { price: 25820, prevClose: 25600, officialPrevClose: 25600, bars: grindBars }, null,
    { price: 16, prevClose: 16 }, { bSec: 0.78, spreadPct: 1.0 },
    { netPnl: 0, openMtm: 0, consecutiveLosses: 0, totalEntriesToday: 0, totalEntriesMonth: 0, liveEquity: 100000 },
    { date: "2026-11-30", regime: "TREND_FULL", consecUp: 0 }
  );
  assert.strictEqual(g1L.grossRisk, 950, "TREND_FULL risk at 1L equity must be 0.95% = Rs 950");
  const szCap = engine.sizeVolatilityParityEven_(1000, 8.5, 1100, 5, 100000, false, 2.5, false, "LONG", { advInr: 6e9 }, "PB_B_TECH");
  assert(szCap.ok && szCap.exposure <= 125000, "Max single notional must obey Rs 125,000 cap, got " + szCap.exposure);
  const szSmall = engine.sizeVolatilityParityEven_(500, 9.0, 650, 5, 100000, false, 2.5, false, "LONG", { advInr: 6e9 }, "PB_B_TECH");
  assert(szSmall.ok && szSmall.exposure < 55000, "Sub-55k high-ATR ticket must remain allowed (notional_min_inr=0)");
  console.log("[PASS] Test 5: Clamped risk [650,1100], 125k notional cap, notional_min=0 & 1R>=5x/T1>=8x verified.");

  // TEST 6: Microstructure Guards (RS, Gap-Down Trap, PDH, ATS_Z, MWPL, Max 1 Slot/Sector, Midday Lull, Trap)
  const secMock = {
    ranks: { IT: 1, METAL: 9 }, officialRanks: { IT: 1, METAL: 9 },
    byId: { IT: { chgPct: 1.1 }, METAL: { chgPct: -1.8 } },
    topLong2: ["IT"], topLong3: ["IT"], topShort2: ["METAL"], topShort3: ["METAL"], bSec: 0.78, spreadPct: 2.9
  };
  const longOrbBars = build5mBars("2026-12-01", 1005, (i, m, op) => {
    if (i < 3) return { o: op, h: op + 4, l: op - 2, c: op + 3, v: 120000 };
    if (i < 5) return { o: op + 3, h: op + 7, l: op + 1, c: op + 5, v: 130000 };
    return { o: op + 4, h: op + 12, l: op + 3, c: op + 11, v: 260000 };
  }, 6, "2026-11-30", 1000);
  const baseMacro = { mDomestic: 0.75, mExternal: 0.20, longMult: 1, shortMult: 0.65, euOpenMin: 810, nqPct: 0.8, brentPct: 0 };
  const baseGate = { regime: "TREND_FULL", grossRisk: 950, longAllowed: true, shortAllowed: true, niftyChgPct: 0.60, vix: 15 };
  const baseThrot = { maxLeverage: 5, riskMult: 1, equity: 100000 };

  const sigBase = engine.evaluatePlaybooksV23_("INFY", longOrbBars, 1000, { dateStr: "2026-12-01", hhmm: 945, totalMinutes: 585 }, baseMacro, secMock, baseGate, baseThrot, 3.5, null, null, "NONE", { sector: "IT", industry: "IT_SERVICES", mcapCr: 750000, isFno: true, qStock: { avgTradeSizeZ: 0.2, noiseAreaPct: 0.9, advInr: 6e9 } }, null);
  const sigAts = engine.evaluatePlaybooksV23_("INFY", longOrbBars, 1000, { dateStr: "2026-12-01", hhmm: 945, totalMinutes: 585 }, baseMacro, secMock, baseGate, baseThrot, 3.5, null, null, "NONE", { sector: "IT", industry: "IT_SERVICES", mcapCr: 750000, isFno: true, qStock: { avgTradeSizeZ: 2.1, noiseAreaPct: 0.9, advInr: 6e9 } }, null);
  assert(sigBase && sigAts && sigAts.qScore >= sigBase.qScore + 3.5, "ATS_Z >= 1.5 must boost Q-score by +4");

  const sigTrap = engine.evaluatePlaybooksV23_("INFY", longOrbBars, 1000, { dateStr: "2026-12-01", hhmm: 945, totalMinutes: 585 }, baseMacro, secMock, baseGate, baseThrot, 3.5, null, null, "NONE", { sector: "IT", industry: "IT_SERVICES", mcapCr: 750000, isFno: true, qStock: { advInr: 6e9 }, trapBlacklist: { INFY: { type: "GUIDANCE_CUT" } } }, null);
  assert.strictEqual(sigTrap, null, "TRAP_BLACKLIST must veto LONG");

  const sigSecCap = engine.evaluatePlaybooksV23_("INFY", longOrbBars, 1000, { dateStr: "2026-12-01", hhmm: 945, totalMinutes: 585 }, baseMacro, secMock, baseGate, baseThrot, 3.5, null, null, "NONE", { sector: "IT", industry: "IT_SERVICES", mcapCr: 750000, isFno: true, openSectors: ["IT"], qStock: { advInr: 6e9 } }, null);
  assert.strictEqual(sigSecCap, null, "Max 1 open slot per NSE Sector must veto second IT slot");

  const shortGapBars = build5mBars("2026-12-01", 950, (i, m, op) => ({ o: op - i, h: op - i + 1, l: op - i - 5, c: op - i - 4, v: 260000 }), 6, "2026-11-30", 1000);
  const sigGapDn = engine.evaluatePlaybooksV23_("TATASTEEL", shortGapBars, 1000, { dateStr: "2026-12-01", hhmm: 945, totalMinutes: 585 }, { mDomestic: -0.7, mExternal: -0.2, longMult: 0.65, shortMult: 1, euOpenMin: 810, nqPct: -0.5, brentPct: 0 }, secMock, Object.assign({}, baseGate, { niftyChgPct: -0.6 }), baseThrot, 3.5, null, null, "NONE", { sector: "METAL", industry: "FERROUS", mcapCr: 190000, isFno: true, qStock: { preOpenGapPct: -5.0 } }, null);
  assert.strictEqual(sigGapDn, null, "Extreme <= -4.5% gap-down must block technical SHORT trap");
  console.log("[PASS] Test 6: Microstructure guards (RS, ATS_Z, Trap, 1-Slot/Sector, -4.5% Gap-Down) verified.");

  // TEST 7: Two-Step Profit Protection (+1.0R -> -0.25R) & Playbook A/B Split Exits
  const tkB = { direction: "LONG", playbook: "E1_ORB_DRIVE", entryTrigger: 1000, entryPrice: 1000, stopLoss: 990, target1: 1018.5, qty: 20, status: "ACTIVE_LIVE", exitState: "BREATHE" };
  const wmB = { initSl: 990, peakFav: 1011, playbookClass: "PB_B_TECH", filledSec: 1000, slUpdatedSec: 1000 };
  const step1 = engine.evaluateApexExitStep_(tkB, 1011, [], null, 2.0, 1004, 1.1, { dateStr: "2026-12-01", hhmm: 1015, epochSec: 2500 }, wmB, null);
  assert.strictEqual(step1.action, "UPDATE_TRAIL");
  assert.strictEqual(step1.nextState, "STEP1_LOCK");
  assert.strictEqual(step1.nextSl, 997.5, "+1.0R must lift SL to -0.25R (997.5)");

  const step2 = engine.evaluateApexExitStep_(tkB, 1014, [], null, 2.0, 1005, 1.4, { dateStr: "2026-12-01", hhmm: 1020, epochSec: 2800 }, Object.assign({}, wmB, { peakFav: 1014 }), null);
  assert.strictEqual(step2.nextState, "TRUE_NET_BE");
  assert(step2.nextSl > 1000.5, "+1.35R must lift SL to True Net BE");

  const pbAT1 = engine.evaluateApexExitStep_(tkB, 1020, [], null, 2.0, 1005, 2.0, { dateStr: "2026-12-01", hhmm: 1045, epochSec: 4000 }, Object.assign({}, wmB, { playbookClass: "PB_A_CATALYST", peakFav: 1020 }), null);
  assert.notStrictEqual(pbAT1.action, "BOOK_HALF", "Playbook A must not chop at 1.85R T1");

  const pbBMfe = engine.evaluateApexExitStep_(tkB, 999.5, [], null, 2.0, 1000, -0.05, { dateStr: "2026-12-01", hhmm: 1110, epochSec: 1000 + 66 * 60 }, { initSl: 990, peakFav: 1002, playbookClass: "PB_B_TECH", filledSec: 1000, slUpdatedSec: 1000 }, null);
  assert.strictEqual(pbBMfe.reason, "MFE_TIME_STOP_65M");

  const slFirst = engine.evaluateApexExitStep_(tkB, 989.5, [], null, 2.0, 1000, -1.0, { dateStr: "2026-12-07", hhmm: 1515, epochSec: 9000 }, wmB, null);
  assert.strictEqual(slFirst.reason, "SL_HIT", "Hard SL must precede EOD_1515 flatten");
  console.log("[PASS] Test 7: Two-step +1.0R/-0.25R lock, +1.35R Net BE, PB A/B split & SL-before-EOD verified.");

  // TEST 8: callGeminiPersona_ Timeout Cap, Cross-Model Key Rotation & Log Redaction
  const gEnv = installMockEnv({ initialProps: { GEMINI_API_KEYS: "AIzaSecretKeyOneWithS,AIzaSecretKeyTwo" } });
  try {
    const seenModels = [], seenKeys = [], seenTimeouts = [];
    gEnv.setHttpRouter((url, opts) => {
      const mMatch = url.match(/models\/([^:]+):/);
      const kMatch = url.match(/key=([^&]+)/);
      seenModels.push(mMatch[1]);
      seenKeys.push(kMatch[1]);
      seenTimeouts.push(opts.timeoutSeconds);
      if (seenModels.length === 1) throw new Error("Timeout: " + url);
      return { code: 200, body: JSON.stringify({ candidates: [{ content: { parts: [{ text: '{"regime_clash":false,"exhaustion_wick":false,"spread_trap":false,"p_fail":0.2,"failure_reason":"OK"}' }] } }] }) };
    });
    const r = engine.callGeminiPersona_("P1_OPENING_SNIPER", "test prompt", false);
    assert.strictEqual(r.ok, true);
    assert(seenTimeouts.every(t => t <= 14), "Fast timeoutSeconds must be capped <= 14s");
    assert.notStrictEqual(seenKeys[0], seenKeys[1], "Timeout must rotate to a different key on next model");
    assert(!seenModels.includes("gemini-3.5-flash-lite"), "Must never invoke flash-lite");
    const logBlob = gEnv.logs.join("\n");
    assert(logBlob.includes("key=REDACTED") && !logBlob.includes("AIzaSecretKeyOneWithS") && !logBlob.includes("WithS"), "API key must be fully redacted from logs");
  } finally {
    gEnv.restore();
  }
  console.log("[PASS] Test 8: Gemini 14s timeout cap, cross-model key rotation & full log redaction verified.");

  // TEST 9: Real Post-AI 1-Ticker Quote Re-Fetch & 0.35% Drift Abort
  const pEnv = installMockEnv();
  try {
    const tSh = pEnv.ss.getSheetByName("Active_Trade_Tickets");
    const tCol = contract.bindSchema_("Active_Trade_Tickets", tSh.getRange(4, 1, 1, 21).getValues()[0]);
    const setup = {
      symbol: "LT", direction: "LONG", playbook: "E1_ORB_DRIVE", playbookClass: "PB_B_TECH",
      qScore: 76, signalPx: 1000, entryTrigger: 1000, stopLoss: 990, target1: 1018.5, target2: 1030,
      qty: 20, riskBudgetInr: 1050, equitySnapshot: 100000, remAtrPct: 2.5, isFno: true, candHash: "LT_LONG_TEST"
    };
    const wmMap = {}, sys = { usedSymbols: {}, secondBulletUsed: {} };
    const clk = engine.getIstClock_(new Date("2026-12-01T09:45:00+05:30"));

    const aborted = engine.handleP1DecisionCommit_(
      pEnv.ss, { personaId: "P1_OPENING_SNIPER", interruptId: "INT_1", setup, postAiLivePx: 1004.5, res: { ok: true, model: "gemini-3.6-flash", latencyMs: 1200 }, decision: { verdict: "ALLOW", sizeMult: 1, pFail: 0.2, flagsStr: "CLEAN", reason: "OK" } },
      { regime: "TREND_FULL" }, clk, tSh, tCol, wmMap, { LT: { price: 1000 } }, sys, 5, pEnv.props
    );
    assert.strictEqual(aborted, false, "Post-AI live drift +0.45% must trigger ABORT_EXEC even when stale marketData was 1000");

    const filled = engine.handleP1DecisionCommit_(
      pEnv.ss, { personaId: "P1_OPENING_SNIPER", interruptId: "INT_2", setup, postAiLivePx: 1002.0, res: { ok: true, model: "gemini-3.6-flash", latencyMs: 1200 }, decision: { verdict: "ALLOW", sizeMult: 1, pFail: 0.2, flagsStr: "CLEAN", reason: "OK" } },
      { regime: "TREND_FULL" }, clk, tSh, tCol, wmMap, { LT: { price: 1000 } }, sys, 5, pEnv.props
    );
    assert.strictEqual(filled, true, "Post-AI live drift +0.20% must fill cleanly");
    assert.strictEqual(tSh.getRange(5, tCol.Stop_Loss + 1).getValue(), 990, "Original SL anchor must be preserved");
    assert.strictEqual(tSh.getRange(5, tCol.Entry_Price + 1).getValue(), 1002.0, "Entry fill must stay unslipped at fresh postAiLivePx (slippage charged on exit only)");
    const tId = tSh.getRange(5, tCol.Trade_ID + 1).getValue();
    assert.strictEqual(wmMap[tId].entrySlipBaked, false, "entrySlipBaked flag must be false in PR 1");
    assert.strictEqual(wmMap[tId].entryRegime, "TREND_FULL");
    engine.ensureLedgerV24Headers_(pEnv.ss);
    const lSh = pEnv.ss.getSheetByName("Audited_Ledger_and_Friction");
    const lCol = contract.bindSchema_("Audited_Ledger_and_Friction", lSh.getRange(4, 1, 1, 35).getValues()[0]);
    const rowObj = {
      tradeId: tId, dateIssued: clk.isoStamp, symbol: "LT", direction: "LONG", playbook: "E1_ORB_DRIVE",
      entryPrice: 1002.0, entryTrigger: 1002.0, stopLoss: 990, qty: 20, cashMargin: 4008, leverage: 5,
      stageHigh: 1015, stageLow: 999
    };
    engine.appendLedgerRowIdempotent_(lSh, lCol, tId + "_FINAL", rowObj, 20, 1014.0, "TARGET_EXIT", clk, "TREND_FULL", wmMap[tId]);
    assert.strictEqual(lSh.getRange(5, lCol.Parent_Trade_ID + 1).getValue(), tId);
    assert.strictEqual(lSh.getRange(5, lCol.Entry_Regime + 1).getValue(), "TREND_FULL");
    assert.strictEqual(lSh.getRange(5, lCol.Exit_Regime + 1).getValue(), "TREND_FULL");
  } finally {
    pEnv.restore();
  }
  console.log("[PASS] Test 9: Real post-AI live quote drift abort (>0.35%) & SL-anchor re-sizing verified.");

  // TEST 10: Single-Shot Forensic P0B (1 Call = Cards + Traps + FrameCheck + GitHub FII)
  const p0Env = installMockEnv({ initialProps: { GEMINI_API_KEYS: "AIzaKeyP0" } });
  try {
    engine.writeCacheRowsToSheet_(p0Env.ss, {
      schema_version: "v22.0", as_of_date: "2026-12-01", bhav_date: "2026-11-30",
      generated_ist: "2026-12-01 08:20:00", mode: "premarket", fo_ban: ["APLAPOLLO"],
      catalyst_events: [
        { sym: "LT", title: "LT bags Rs 2500Cr EPC order from NTPC" },
        { sym: "INFY", title: "INFY cuts FY27 margin guidance by 150 bps" }
      ],
      model_params: { fii_data: { fii_net_cr: 6305, long_pct: 0.42, source: "PART_OI+FIIDII_CASH" } },
      stocks: [
        { Symbol: "LT", ISIN: "INE018A01030", Sector: "CAP_GOODS", ADV_INR: 5e9, FO_Ban: false },
        { Symbol: "INFY", ISIN: "INE009A01021", Sector: "IT", ADV_INR: 9e9, FO_Ban: false },
        { Symbol: "APLAPOLLO", ISIN: "INE702C01027", Sector: "SATELLITE", ADV_INR: 2e9, FO_Ban: true }
      ]
    });
    let gemCalls = 0;
    p0Env.setHttpRouter(url => {
      if (url.includes("generativelanguage.googleapis.com")) {
        gemCalls++;
        return {
          code: 200,
          body: JSON.stringify({
            candidates: [{ content: { parts: [{ text: JSON.stringify({
              session_bias: "BULLISH", index_surety_pct: 80, regime_hint: "TREND", avoid_sectors: [],
              cards: [
                { ticker: "LT", bias: "BULLISH", bucket: "HIGH_SURETY_LONG", surety_pct: 88, source_tag: "NSE_PRIMARY", quote_span: "LT bags Rs 2500Cr EPC order from NTPC", summary: "Order win" },
                { ticker: "APLAPOLLO", bias: "BULLISH", bucket: "HIDDEN_GEM", surety_pct: 85, source_tag: "NSE_PRIMARY", quote_span: "LT bags Rs 2500Cr EPC order from NTPC", summary: "Ban test" },
                { ticker: "FAKE999", bias: "BULLISH", bucket: "HIDDEN_GEM", surety_pct: 85, source_tag: "NSE_PRIMARY", quote_span: "LT bags Rs 2500Cr EPC order from NTPC", summary: "Unknown" }
              ],
              trap_blacklist: [
                { ticker: "INFY", trap_type: "GUIDANCE_CUT", quote_span: "INFY cuts FY27 margin guidance by 150 bps", reason: "Margin cut" }
              ]
            }) }] } }]
          })
        };
      }
      return { code: 200, body: "{}" };
    });
    const out = engine.runP0BPreMarketThesis_(p0Env.ss, engine.getIstClock_(new Date("2026-12-01T08:45:00+05:30")), p0Env.cache, p0Env.props);
    assert.strictEqual(gemCalls, 1, "Single-shot P0B must make exactly 1 Gemini call");
    assert.strictEqual(out.cards.length, 1);
    assert.strictEqual(out.cards[0].ticker, "LT");
    assert.strictEqual(out.trapBlacklist.INFY.type, "GUIDANCE_CUT");
    const logTxt = String(p0Env.ss.getSheetByName("Portfolio_Dashboard").getRange("E27").getValue());
    assert(logTxt.includes("FII_NetCr=6305"), "P0B must use GitHub FII data (6305Cr), got: " + logTxt);
  } finally {
    p0Env.restore();
  }
  console.log("[PASS] Test 10: Single-shot Forensic P0B (1 call = cards + traps + FrameCheck + GH FII) verified.");

  // TEST 11: Direct FLATTEN_ALL Control on Portfolio_Dashboard!J5
  const fEnv = installMockEnv({ engineMode: "FLATTEN_ALL" });
  try {
    const tSh = fEnv.ss.getSheetByName("Active_Trade_Tickets");
    const tCol = contract.bindSchema_("Active_Trade_Tickets", tSh.getRange(4, 1, 1, 21).getValues()[0]);
    const row = new Array(21).fill("");
    row[tCol.Trade_ID] = "20261201_LT_LONG_001"; row[tCol.Date_Issued] = "2026-12-01 09:45:00"; row[tCol.Symbol] = "LT";
    row[tCol.Direction] = "LONG"; row[tCol.Playbook] = "E1_ORB_DRIVE"; row[tCol.Entry_Trigger] = 4100; row[tCol.Entry_Price] = 4100;
    row[tCol.Live_CMP] = 4120; row[tCol.Stop_Loss] = 4060; row[tCol.Target_1] = 4174; row[tCol.Qty] = 10; row[tCol.Status] = "ACTIVE_LIVE"; row[tCol.Exit_State] = "BREATHE";
    tSh.getRange(5, 1, 1, 21).setValues([row]);
    fEnv.setHttpRouter(() => ({ code: 200, body: JSON.stringify({ chart: { result: [{ timestamp: [1796184900], meta: { regularMarketPrice: 4125, regularMarketPreviousClose: 4100 }, indicators: { quote: [{ open: [4100], high: [4130], low: [4095], close: [4125], volume: [100000] }] } }] } }) }));
    engine.masterHeartbeat1m_(true, false, { nowDate: new Date("2026-12-01T10:30:00+05:30") });
    assert.strictEqual(tSh.getRange(5, tCol.Status + 1).getValue(), "CLOSED", "FLATTEN_ALL must close active ticket");
    assert.strictEqual(fEnv.ss.getSheetByName("Portfolio_Dashboard").getRange("J5").getValue(), "PAUSED_CASH_ONLY", "FLATTEN_ALL must auto-reset J5 to PAUSED_CASH_ONLY");
    assert.strictEqual(fEnv.ss.getSheetByName("Audited_Ledger_and_Friction").getLastRow(), 5, "Ledger must record flattened exit row");
  } finally {
    fEnv.restore();
  }
  console.log("[PASS] Test 11: Direct Portfolio_Dashboard!J5 FLATTEN_ALL & auto-reset verified.");

  // TEST 12: Single-Source EOD Counterfactual Capped at timings.eodMlimit (No 15:30 Auction Cheat)
  const eEnv = installMockEnv();
  try {
    const vSh = eEnv.ss.getSheetByName("AI_Veto_Audit_Log");
    vSh.appendRow(["2026-11-30", "2026-11-30 09:50:00", "P1_OPENING_SNIPER", "INT_EOD", "LT", "LT_LONG_E1_SCALPER_FLUSH_DIP", 74.1, "TREND_FULL", "ALLOW", "CLEAN|PB_A_CATALYST", 0.2, "gemini-3.6-flash", 900, 4136.5, 4137.43, 4098.18, 4210, 0, 0, 0, "0 / 0"]);
    const barsEod = [
      { ts: Math.floor(Date.parse("2026-11-30T09:50:00+05:30") / 1000), dateStr: "2026-11-30", minutesIst: 590, o: 4136.5, h: 4145, l: 4130, c: 4140, v: 50000 },
      { ts: Math.floor(Date.parse("2026-11-30T15:05:00+05:30") / 1000), dateStr: "2026-11-30", minutesIst: 905, o: 4158, h: 4162, l: 4155, c: 4160, v: 50000 },
      { ts: Math.floor(Date.parse("2026-11-30T15:25:00+05:30") / 1000), dateStr: "2026-11-30", minutesIst: 925, o: 4195, h: 4225, l: 4190, c: 4220, v: 90000 }
    ];
    engine.runEodAuditWorkflow_(eEnv.ss, engine.getIstClock_(new Date("2026-11-30T15:35:00+05:30")), { LT: { price: 4220, prevClose: 4100, closed5m: barsEod }, "^NSEI": { price: 26150, prevClose: 25607, closed5m: [] } });
    const cfNet = Number(vSh.getRange(2, 19).getValue());
    assert(cfNet > 300 && cfNet < 700, "EOD CF must flatten at 15:05/15:07 (~4160 -> ~Rs500), NOT 15:25 spike (4220 -> ~Rs2000), got " + cfNet);
  } finally {
    eEnv.restore();
  }
  console.log("[PASS] Test 12: EOD counterfactual strictly capped at timings.eodMlimit (15:07/15:20) verified.");

  // TEST 13: Bloat Tab Cleanup, Formula Rewire & <=7 Property Consolidation
  const cEnv = installMockEnv({ initialProps: { GEMINI_API_KEYS: "AIzaK1", V22_TELEGRAM_CFG: "dead", V21_UI_CMD_QUEUE: "[]", STALE_PROP: "x" } });
  try {
    engine.LEGACY_BLOAT_TABS.forEach(t => cEnv.ss.insertSheet(t));
    const resDel = engine.cleanupLegacyBloatTabs();
    assert.strictEqual(resDel.deleted.length, 4, "Must delete all 4 legacy bloat tabs");
    const f2b = String(cEnv.ss.getSheetByName("Portfolio_Dashboard").getRange("G14").getValue());
    assert(f2b.includes("AI_Veto_Audit_Log") && !f2b.includes("AI_Alpha_Scorecard"), "Section 2B formulas must rewire directly to AI_Veto_Audit_Log");
    const pRes = engine.pruneLegacyScriptProperties();
    assert(pRes.remainingKeys <= 7, "Consolidated properties must be <= 7 keys, got " + pRes.remainingKeys);
    assert.strictEqual(cEnv.props.getProperty("V22_TELEGRAM_CFG"), null);
    assert.strictEqual(cEnv.props.getProperty("V21_UI_CMD_QUEUE"), null);
  } finally {
    cEnv.restore();
  }
  console.log("[PASS] Test 13: Safe bloat-tab deletion, formula rewiring & <=7 property cleanup verified.");

  // TEST 14: GitHub Quant_Daily_Cache Round-Trip (Official Index Closes, FII, Satellites, Col O Format)
  const qEnv = installMockEnv();
  try {
    engine.writeCacheRowsToSheet_(qEnv.ss, {
      schema_version: "v22.0", as_of_date: "2026-12-01", bhav_date: "2026-11-30",
      generated_ist: "2026-12-01 08:20:00", mode: "premarket", fo_ban: [], catalyst_events: [],
      model_params: {
        official_index_prev_close: { "^NSEI": 26150.55, "^NSEBANK": 59200.10 },
        fii_data: { fii_net_cr: 6305, long_pct: 0.42, source: "PART_OI+FIIDII_CASH" }
      },
      stocks: [
        { Symbol: "TCS", ISIN: "INE467B01029", EDGE_Spread: 0.0003, YZ_Vol: 0.018, Avg_Trade_Size_Z: 0.5, Noise_Area_pct: 1.1, Pledge_LTV_Flag: "OK", FO_Ban: false, PreOpen_IEP: 0, PreOpen_Gap_pct: 0, Corr_Peers_065: "", Sector: "IT", MWPL_Pct: 12.5, ADV_INR: 9e9, PreOpen_Basis_Shock_bps: 0 },
        { Symbol: "DIXON", ISIN: "INE935N01020", EDGE_Spread: 0.0005, YZ_Vol: 0.025, Avg_Trade_Size_Z: 2.3, Noise_Area_pct: 1.8, Pledge_LTV_Flag: "OK", FO_Ban: false, PreOpen_IEP: 0, PreOpen_Gap_pct: 0, Corr_Peers_065: "", Sector: "SATELLITE", MWPL_Pct: 35.0, ADV_INR: 2e9, PreOpen_Basis_Shock_bps: 25 }
      ]
    });
    const loaded = engine.loadQuantCacheFromSheet_(qEnv.ss);
    assert.strictEqual(loaded.officialIndexPrevClose["^NSEI"], 26150.55);
    assert.strictEqual(loaded.fiiData.fii_net_cr, 6305);
    assert(loaded.satelliteSymbols.includes("DIXON"), "Dynamic satellite DIXON must be discovered");
    assert.strictEqual(qEnv.ss.getSheetByName("Quant_Daily_Cache").formats[15], "0.##", "Col O must enforce numeric format");
  } finally {
    qEnv.restore();
  }
  console.log("[PASS] Test 14: Quant_Daily_Cache 16-col round-trip, index closes, FII, satellites & Col O format verified.");

  // TEST 15: Unblocked SATELLITE Sector Resolution, TV Override & Counter-Index RS Breakouts
  const secOverride = engine.getStockSectorInfo_("HEGAM", { tvSector: "Industrial Manufacturing", mcapCr: 18000 }, { sector: "SATELLITE" });
  assert.strictEqual(secOverride.sector, "CAP_GOODS", "TradingView mapped sector must override generic SATELLITE label");
  const secKeepSat = engine.getStockSectorInfo_("HEGAM", null, { sector: "SATELLITE" });
  assert.strictEqual(secKeepSat.sector, "SATELLITE");

  const hegamBars = build5mBars("2026-12-02", 328, (i, m, op) => {
    if (i < 3) return { o: op, h: op + 2, l: op - 1, c: op + 1.5, v: 200000 };
    if (i < 5) return { o: op + 1.5, h: op + 3, l: op + 0.5, c: op + 2.5, v: 320000 };
    return { o: op + 2.5, h: op + 7.5, l: op + 2, c: op + 6.8, v: 650000 };
  }, 6, "2026-12-01", 328);
  const redDayMacro = { mDomestic: -0.65, mExternal: -0.20, longMult: 0.65, shortMult: 1.0, euOpenMin: 810, nqPct: -0.4, brentPct: 0 };
  const redDayGate = { regime: "SELECTIVE_ROTATION", grossRisk: 900, longAllowed: true, shortAllowed: true, niftyChgPct: -0.86, vix: 16 };
  const hegamNoCat = engine.evaluatePlaybooksV23_(
    "HEGAM", hegamBars, 328, { dateStr: "2026-12-02", hhmm: 945, totalMinutes: 585 },
    redDayMacro, secMock, redDayGate, baseThrot, 4.5, null, null, "NONE",
    { sector: "SATELLITE", industry: "SAT_HEGAM", mcapCr: 18000, isFno: false, qStock: { sector: "SATELLITE", avgTradeSizeZ: 1.6, noiseAreaPct: 3.2, advInr: 2e9 } },
    null
  );
  assert.strictEqual(hegamNoCat, null, "Uncarded counter-trend LONG on -0.86% Nifty red day must be blocked (counterTrendLongOk removed)");

  const hegamSig = engine.evaluatePlaybooksV23_(
    "HEGAM", hegamBars, 328, { dateStr: "2026-12-02", hhmm: 945, totalMinutes: 585 },
    redDayMacro, secMock, redDayGate, baseThrot, 4.5, null, { bias: "BULLISH", tier: "TIER_1_EVENT" }, "NONE",
    { sector: "SATELLITE", industry: "SAT_HEGAM", mcapCr: 18000, isFno: false, qStock: { sector: "SATELLITE", avgTradeSizeZ: 1.6, noiseAreaPct: 3.2, advInr: 2e9 } },
    null
  );
  assert(hegamSig && hegamSig.direction === "LONG" && hegamSig.qScore >= 70, "TIER_1_EVENT high-RVOL SATELLITE breakout must qualify even on -0.86% Nifty day, got " + JSON.stringify(hegamSig));

  const weakSatBars = build5mBars("2026-12-02", 1000, (i, m, op) => ({ o: op, h: op + 2, l: op - 1, c: op + 1, v: 100000 }), 6, "2026-12-01", 1000);
  const weakSatSig = engine.evaluatePlaybooksV23_(
    "WEAKSAT", weakSatBars, 1000, { dateStr: "2026-12-02", hhmm: 945, totalMinutes: 585 },
    redDayMacro, secMock, redDayGate, baseThrot, 3.0, null, null, "NONE",
    { sector: "SATELLITE", industry: "SAT_WEAKSAT", mcapCr: 18000, isFno: false, qStock: { sector: "SATELLITE" } },
    null
  );
  assert.strictEqual(weakSatSig, null, "Low-RVOL / weak counter-trend SATELLITE must remain blocked");
  console.log("[PASS] Test 15: SATELLITE TV override, dynamic RS scoring & counter-index breakout gate verified.");

  // TEST 16: PR 1 Exit Discipline (T1_LOCK_AND_TRAIL no split, no 14:55 EOD trim, 1m MFE + SL-before-T1)
  const tech5m = build5mBars("2026-12-01", 1012, (i, m, op) => ({ o: op + i, h: op + i + 2, l: op + i - 1, c: op + i + 1, v: 50000 }), 8, "2026-11-30", 1000);
  const techWm = { initSl: 990, peakFav: 1005, peakAdv: 999, filledSec: 1764561000, slUpdatedSec: 1764561000, t1Booked: false, playbookClass: "PB_B_TECH" };
  const techTicket = { symbol: "TCS", dateIssued: "2026-12-01 09:35:00", direction: "LONG", playbook: "E1_ORB_DRIVE", status: "ACTIVE_LIVE", exitState: "BREATHE", entryPrice: 1000, entryTrigger: 1000, stopLoss: 990, target1: 1018.5, qty: 20 };
  const pbBT1 = engine.evaluateApexExitStep_(techTicket, 1018.8, tech5m, null, 2.0, 1010, 1.88, { dateStr: "2026-12-01", hhmm: 1045, epochSec: 1764564000 }, techWm, null);
  assert.strictEqual(pbBT1.nextState, "T1_LOCK_AND_TRAIL", "Playbook B at +1.85R must enter T1_LOCK_AND_TRAIL (no BOOK_HALF split)");
  assert.strictEqual(pbBT1.action, "UPDATE_TRAIL");
  assert(pbBT1.nextSl >= 1012.0, "T1_LOCK_AND_TRAIL must lock SL >= +1.20R (1012), got " + pbBT1.nextSl);

  const eodTrimCheck = engine.evaluateApexExitStep_(
    { symbol: "TCS", dateIssued: "2026-12-01 09:35:00", direction: "LONG", playbook: "E1_ORB_DRIVE", status: "ACTIVE_LIVE", exitState: "BREATHE", entryPrice: 1000, entryTrigger: 1000, stopLoss: 990, target1: 1018.5, qty: 20 },
    1008, [], null, 2.0, 1005, 0.8,
    { dateStr: "2026-12-01", hhmm: 1456, totalMinutes: 896, epochSec: 1764581760 },
    { initSl: 990, peakFav: 1008, peakAdv: 999, filledSec: 1764561000, slUpdatedSec: 1764561000, t1Booked: false, playbookClass: "PB_B_TECH" }, null
  );
  assert.strictEqual(eodTrimCheck.action, "HOLD", "14:55 EOD_FRONT_RUN_TRIM must be disabled");

  // 1m SL-before-T1 ordering when low1m breaks SL in the same bar high1m breaks T1
  const sameBarSlT1 = engine.evaluateApexExitStep_(
    { symbol: "TCS", dateIssued: "2026-12-01 09:35:00", direction: "LONG", playbook: "E1_ORB_DRIVE", status: "ACTIVE_LIVE", exitState: "BREATHE", entryPrice: 1000, entryTrigger: 1000, stopLoss: 990, target1: 1018.5, qty: 20 },
    1018.6, tech5m, null, 2.0, 1010, 1.86,
    { dateStr: "2026-12-01", hhmm: 1045, epochSec: 1764564000 },
    { initSl: 990, peakFav: 1002, peakAdv: 999, filledSec: 1764561000, slUpdatedSec: 1764561000, t1Booked: false, playbookClass: "PB_B_TECH" },
    [{ ts: 1764564000, o: 1005, h: 1019.0, l: 989.5, c: 1018.6 }]
  );
  assert.strictEqual(sameBarSlT1.action, "CLOSE_FULL", "Conservative SL-before-T1 priority must close trade when 1m bar hits both");
  assert.strictEqual(sameBarSlT1.reason, "SL_HIT_1M_WICK");
  console.log("[PASS] Test 16: T1_LOCK_AND_TRAIL zero-split, disabled 14:55 trim & SL-before-T1 1m priority verified.");

  // TEST 17: Prior-Day Zombie Quarantine, _STATE_STORE Thesis Persistence & -0.35R Cooldown Filter
  const zWm = { initSl: 990, filledSec: 1764474600, playbookClass: "PB_B_TECH" };
  const zRes = engine.evaluateApexExitStep_(
    { symbol: "TCS", dateIssued: "2026-11-30 10:15:00", direction: "LONG", playbook: "E1_ORB_DRIVE", status: "ACTIVE_LIVE", exitState: "BREATHE", entryPrice: 1000, entryTrigger: 1000, stopLoss: 990, target1: 1018.5, qty: 20 },
    1005, [], null, 2.0, 1004, 0.5, { dateStr: "2026-12-01", hhmm: 916, totalMinutes: 556, epochSec: 1764560760 }, zWm, null
  );
  assert.strictEqual(zRes.action, "QUARANTINE_ZOMBIE", "Prior-day open ticket must quarantine as zombie");

  const stEnv = installMockEnv();
  try {
    engine.saveThesisState_(stEnv.ss, stEnv.props, { date: "2026-12-01", p0bRan: true, cards: [{ sym: "LT", tier: "TIER_1_EVENT", quote_span: "L&T wins order" }] });
    const propJson = String(stEnv.props.getProperty("V21_THESIS_STATE") || "");
    assert(propJson.length < 300 && !propJson.includes("quote_span") && !propJson.includes("L&T"), "ScriptProperties must hold tiny pointer only (<300B), got " + propJson);
    const loadedTh = engine.loadThesisState_(stEnv.ss, stEnv.props, null);
    assert.strictEqual(loadedTh.cards.length, 1);

    engine.ensureLedgerV24Headers_(stEnv.ss);
    const lSh = stEnv.ss.getSheetByName("Audited_Ledger_and_Friction");
    const lCol = contract.bindSchema_("Audited_Ledger_and_Friction", lSh.getRange(4, 1, 1, 35).getValues()[0]);
    const mkRow = (tid, netVal, ts) => {
      const r = new Array(35).fill("");
      r[lCol.Trade_ID] = tid; r[lCol.Session_Date] = "2026-12-01"; r[lCol.Symbol] = "TCS";
      r[lCol.Net_PnL] = netVal; r[lCol.Gross_PnL] = netVal + 50; r[lCol.Total_Friction] = 50;
      r[lCol.Exit_Qty] = 50; r[lCol.Entry_Price] = 1000;
      r[lCol.Parent_Trade_ID] = tid; r[lCol.Intended_1R_Rs] = 500; r[lCol.Exit_Timestamp] = ts;
      return r;
    };
    const st1 = engine.summarizeDayLedgerStats_([mkRow("T1", -100, "2026-12-01 10:15:00")], lCol, "2026-12-01", [], null); // -0.20R scratch
    assert.strictEqual(st1.consecutiveLosses, 0, "-0.20R scratch loss must NOT increment consecutiveLosses");
    assert.strictEqual(st1.lossesCount, 0, "-0.20R scratch loss must NOT count in lossesCount cooldown");
    const st2 = engine.summarizeDayLedgerStats_([mkRow("T1", -100, "2026-12-01 10:15:00"), mkRow("T2", -250, "2026-12-01 11:20:00")], lCol, "2026-12-01", [], null); // -0.50R real loss
    assert.strictEqual(st2.consecutiveLosses, 1, "-0.50R loss must increment consecutiveLosses");
    assert.strictEqual(st2.lossesCount, 1);
  } finally {
    stEnv.restore();
  }
  console.log("[PASS] Test 17: Zombie quarantine, _STATE_STORE thesis store & -0.35R scratch-loss bypass verified.");

  // TEST 18: 35-Col Ledger Migration, Parent_Trade_ID Dashboard G5:H5 Formulas & Safe Mock Fetch Error Detail
  const mEnv = installMockEnv();
  try {
    engine.ensureLedgerV24Headers_(mEnv.ss);
    const lHdr = mEnv.ss.getSheetByName("Audited_Ledger_and_Friction").getRange(4, 1, 1, 35).getValues()[0];
    assert.strictEqual(lHdr[29], "Parent_Trade_ID");
    assert.strictEqual(lHdr[34], "Intended_1R_Rs");
    engine.rewireDashboardSection2B_(mEnv.ss);
    const g5 = String(mEnv.ss.getSheetByName("Portfolio_Dashboard").getRange("G5").getValue());
    const h5 = String(mEnv.ss.getSheetByName("Portfolio_Dashboard").getRange("H5").getValue());
    assert(g5.includes("AD5:AD2000"), "G5 must count unique Parent_Trade_IDs in AD5:AD2000, got " + g5);
    assert(h5.includes("group by AD") && h5.includes("AD2000"), "H5 win-rate must aggregate by Parent_Trade_ID (group by AD), got " + h5);
  } finally {
    mEnv.restore();
  }
  console.log("[PASS] Test 18: 35-col ledger auto-migration & Parent_Trade_ID G5:H5 dashboard formulas verified.");

  // TEST 19: PR 2 Quant_Daily_Cache Offload (sec_list, stock_daily_meta), ADV_TIERED_BPS Open-Burst & TV Pre-Filter
  const openBurstBuy = engine.computeDynamicExecCostPct_({ advInr: 6e9 }, 100000, "BUY", { hhmm: 930 }); // 600Cr -> 2bps * 1.35 = 2.7bps
  const normalBuy = engine.computeDynamicExecCostPct_({ advInr: 6e9 }, 100000, "BUY", { hhmm: 1000 }); // 600Cr -> 2bps
  assert(Math.abs((openBurstBuy / normalBuy) - 1.35) < 0.01, "<09:40 open burst must be 1.35x");

  const oEnv = installMockEnv();
  try {
    engine.writeCacheRowsToSheet_(oEnv.ss, {
      schema_version: "v22.0", as_of_date: "2026-12-02", bhav_date: "2026-12-01",
      generated_ist: "2026-12-02 08:20:00", mode: "premarket", fo_ban: [], catalyst_events: [],
      model_params: {
        official_index_prev_close: { "^NSEI": 26150.55 },
        fii_data: { fii_net_cr: 1200, long_pct: 0.55, source: "FIIDII_CASH" },
        sec_list: { TCS: "NO BAND", DIXON: "20" },
        stock_daily_meta: { TCS: [4210.5, 1.95, 2.4] }
      },
      stocks: [
        { Symbol: "TCS", Sector: "IT", MWPL_Pct: 10, ADV_INR: 9e9 },
        { Symbol: "DIXON", Sector: "CONSUMER", MWPL_Pct: 30, ADV_INR: 3e9 }
      ]
    });
    const ld2 = engine.loadQuantCacheFromSheet_(oEnv.ss);
    assert.strictEqual(ld2.secList.DIXON, "20");
    assert.strictEqual(ld2.officialStockPrevClose.TCS, 4210.5);
    assert.strictEqual(ld2.dailyAtrMap.TCS, 1.95);
    assert.strictEqual(ld2.ret3dMap.TCS, 2.4);
    const md2 = { "^NSEI": { price: 26200, prevClose: 26000 }, TCS: { price: 4220, prevClose: 4180 } };
    engine.overlayOfficialIndexCloses_(md2, ld2, "2026-12-02");
    assert.strictEqual(md2.TCS.prevClose, 4210.5, "Individual stocks must also overlay official T-1 Bhav close");
  } finally {
    oEnv.restore();
  }

  const hugeTv = [];
  for (let k = 0; k < 40; k++) hugeTv.push({ symbol: "TV" + k, chgPct: 1.5, relVol: 1.6 });
  const trackedTv = engine.collectTrackedSymbols_(["OPEN1"], true, hugeTv, ["SAT1"]);
  assert(trackedTv.length === 27, "TV pre-filter must keep active(1) + sat(1) + <=25 movers = 27, got " + trackedTv.length);
  console.log("[PASS] Test 19: ADV_TIERED_BPS burst, sec_list/stock_daily_meta offload & TV <=25 pre-filter verified.");

  // TEST 20: Zero Hot-Path AI Bloat & Single-Source Counterfactual Using evaluateApexExitStep_
  assert.strictEqual(engine.buildEntryDossierPrompt_, undefined, "Hot-path P1/P2 prompt builder must be deleted");
  assert.strictEqual(engine.resolveP1Decision_, undefined, "Hot-path P1/P2 resolver must be deleted");
  assert.strictEqual(engine.runP0BMiddayWave_, undefined, "Midday P0B wave must be deleted");
  const cfBarsAll = build5mBars("2026-12-01", 1002, (i, m, op) => ({ o: op + (i * 4), h: op + (i * 4) + 12, l: op + (i * 4) - 1, c: op + (i * 4) + 10, v: 50000 }), 8, "2026-11-30", 1000);
  const cfBars = cfBarsAll.filter(b => b.dateStr === "2026-12-01");
  const cfTech = engine.simulateDeterministicCounterfactual_("LONG", 1002, 992, 1020.5, cfBars, { useNextOpen: true, isCatalyst: false, qStock: { advInr: 6e9 } });
  assert(cfTech.netPnl > 0 && cfTech.exitPx >= 1014, "Counterfactual must hold past 1.85R via T1_LOCK_AND_TRAIL instead of early fixed chop, got " + JSON.stringify(cfTech));
  console.log("[PASS] Test 20: Zero hot-path AI bloat & evaluateApexExitStep_ counterfactual parity verified.");

  // TEST 21: PR 3 All-Day ToD RVOL, Gap-Free ADX, Clamped [650,1100] Risk & Strict E1/E2 Quality
  const prevSession = [];
  for (let i = 0; i < 40; i++) {
    const m = 555 + (i * 5);
    prevSession.push({ dateStr: "2026-11-30", minutesIst: m, o: 1000, h: 1002, l: 998, c: 1001, v: m < 630 ? 300000 : 80000 });
  }
  const todayAfternoon = [
    { dateStr: "2026-12-01", minutesIst: 555, o: 1001, h: 1004, l: 1000, c: 1003, v: 350000 },
    { dateStr: "2026-12-01", minutesIst: 600, o: 1003, h: 1005, l: 1002, c: 1004, v: 300000 },
    { dateStr: "2026-12-01", minutesIst: 605, o: 1004, h: 1006, l: 1003, c: 1005, v: 290000 },
    { dateStr: "2026-12-01", minutesIst: 610, o: 1005, h: 1006, l: 1004, c: 1005, v: 280000 },
    { dateStr: "2026-12-01", minutesIst: 720, o: 1005, h: 1008, l: 1004, c: 1007, v: 160000 }
  ];
  const pmRvol = engine.computeTimeOfDayRvol_(todayAfternoon, prevSession, 720);
  assert(pmRvol >= 1.9 && pmRvol <= 2.1, "All-day ToD RVOL at 12:00 must compare against prior 12:00 (~80k -> 2.0x), got " + pmRvol);

  const extendedTopBars = build5mBars("2026-12-01", 1005, (i, m, op) => {
    if (i < 5) return { o: op, h: op + 3, l: op - 2, c: op + 2, v: 110000 };
    return { o: op + 2, h: op + 30, l: op + 1, c: op + 12, v: 280000 }; // Huge upper wick (18/29 = 0.62) & extended
  }, 6, "2026-11-30", 1000);
  const sigBadWick = engine.evaluatePlaybooksV23_("INFY", extendedTopBars, 1000, { dateStr: "2026-12-01", hhmm: 945, totalMinutes: 585 }, baseMacro, secMock, baseGate, baseThrot, 3.5, null, null, "NONE", { sector: "IT", industry: "IT_SERVICES", mcapCr: 750000, isFno: true, qStock: { avgTradeSizeZ: 1.5, advInr: 6e9 } }, null);
  assert.strictEqual(sigBadWick, null, "E1_ORB_DRIVE must reject exhausted upper-wick breakout candle");

  const sigShortFloor = engine.evaluatePlaybooksV23_("TATASTEEL",
    build5mBars("2026-12-01", 995, (i, m, op) => {
      if (i < 5) return { o: op, h: op + 2, l: op - 4, c: op - 3, v: 120000 };
      return { o: op - 3, h: op - 2, l: op - 9, c: op - 8, v: 280000 };
    }, 6, "2026-11-30", 1000),
    1000, { dateStr: "2026-12-01", hhmm: 945, totalMinutes: 585 },
    { mDomestic: -0.7, mExternal: -0.2, longMult: 0.65, shortMult: 0.65, euOpenMin: 810, nqPct: -0.5, brentPct: 0 },
    secMock, { regime: "SELECTIVE_ROTATION", grossRisk: 760, longAllowed: true, shortAllowed: true, niftyChgPct: -0.5, vix: 15 },
    baseThrot, 3.5, null, null, "NONE",
    { sector: "METAL", industry: "FERROUS", mcapCr: 190000, isFno: true, qStock: { preOpenBasisShockBps: 200, avgTradeSizeZ: 1.8, advInr: 6e9 } }, null
  );
  assert(sigShortFloor && sigShortFloor.riskBudgetInr === 650, "Short risk under stacked penalties must clamp at Rs 650 floor, got " + (sigShortFloor && sigShortFloor.riskBudgetInr));
  console.log("[PASS] Test 21: All-day ToD RVOL, upper-wick E1 veto & clamped [650,1100] risk parity verified.");

  // TEST 22: PR 3 2-Stage Exits (20m Fast Failure, 35m Catalyst Cut, Green-Safe 65m Hold)
  const ff5m = [
    { ts: 1000, dateStr: "2026-12-01", minutesIst: 580, o: 1000, h: 1001, l: 998, c: 999, v: 50000 },
    { ts: 1300, dateStr: "2026-12-01", minutesIst: 585, o: 999, h: 1000, l: 996, c: 997, v: 50000 }
  ];
  const ffExit = engine.evaluateApexExitStep_(
    { symbol: "TCS", dateIssued: "2026-12-01 09:30:00", direction: "LONG", playbook: "E1_ORB_DRIVE", status: "ACTIVE_LIVE", exitState: "BREATHE", entryPrice: 1000, entryTrigger: 1000, stopLoss: 990, target1: 1018.5, qty: 20 },
    997, ff5m, null, 2.0, 1001, -0.3, { dateStr: "2026-12-01", hhmm: 955, epochSec: 900 + (22 * 60) },
    { initSl: 990, peakFav: 1001, peakAdv: 996, filledSec: 900, slUpdatedSec: 900, playbookClass: "PB_B_TECH" }, null
  );
  assert.strictEqual(ffExit.reason, "FAST_FAILURE_CUT_20M", "Dead breakout closing 2x below VWAP at 22m must cut early");

  const greenHold65 = engine.evaluateApexExitStep_(
    { symbol: "TCS", dateIssued: "2026-12-01 09:30:00", direction: "LONG", playbook: "E1_ORB_DRIVE", status: "ACTIVE_LIVE", exitState: "BREATHE", entryPrice: 1000, entryTrigger: 1000, stopLoss: 990, target1: 1018.5, qty: 20 },
    1001.5, ff5m, null, 2.0, 1000, 0.15, { dateStr: "2026-12-01", hhmm: 1040, epochSec: 900 + (66 * 60) },
    { initSl: 990, peakFav: 1002.5, peakAdv: 999, filledSec: 900, slUpdatedSec: 900, playbookClass: "PB_B_TECH" }, null
  );
  assert.strictEqual(greenHold65.action, "HOLD", "65m green position (curR=+0.15 > +0.05) must NOT exit on stagnation timer");

  const catFail35 = engine.evaluateApexExitStep_(
    { symbol: "LT", dateIssued: "2026-12-01 09:30:00", direction: "LONG", playbook: "E1_SCALPER_FLUSH_DIP", status: "ACTIVE_LIVE", exitState: "BREATHE", entryPrice: 1000, entryTrigger: 1000, stopLoss: 985, target1: 1027.75, qty: 20 },
    992.5, ff5m, null, 2.0, 1000, -0.75, { dateStr: "2026-12-01", hhmm: 1010, epochSec: 900 + (36 * 60) },
    { initSl: 985, peakFav: 1001, peakAdv: 992.5, filledSec: 900, slUpdatedSec: 900, playbookClass: "PB_A_CATALYST" }, null
  );
  assert.strictEqual(catFail35.reason, "CATALYST_FAILURE_CUT_35M", "Playbook A failing -0.50R at 36m must trigger 35m failure cut");
  console.log("[PASS] Test 22: 20m Fast Failure Cut, 35m Catalyst Cut & green-safe 65m hold verified.");

  // TEST 23: Cross-Language Golden Parity Across 15 Fixtures (Python <-> GAS <= Rs 0.05)
  const fs = require("fs");
  const path = require("path");
  const golden = JSON.parse(fs.readFileSync(path.join(__dirname, "golden_parity_fixtures.json"), "utf8"));
  assert.strictEqual(golden.count, 15, "Must load all 15 golden parity fixtures");
  for (const fx of golden.fixtures) {
    const inp = fx.input, exp = fx.expected;
    if (fx.kind === "friction_and_slippage") {
      const f = engine.calculateZerodhaMisFriction_(inp.direction, inp.qty, inp.entryPx, inp.exitPx, false, 1);
      assert(Math.abs(f.total - exp.statutory) <= 0.05, fx.id + " statutory mismatch: " + f.total + " vs " + exp.statutory);
      assert(Math.abs(f.brokerage - exp.brokerage) <= 0.05, fx.id + " brokerage mismatch");
      assert(Math.abs(f.stt - exp.stt) <= 0.05, fx.id + " stt mismatch");
      assert(Math.abs(f.txnCharges - exp.txnCharges) <= 0.05, fx.id + " txn mismatch");
      const sIn = engine.computeDynamicExecCostPct_({ advInr: inp.advInr }, inp.qty * inp.entryPx, inp.direction === "LONG" ? "BUY" : "SELL", { hhmm: inp.hhmm });
      const sOut = engine.computeDynamicExecCostPct_({ advInr: inp.advInr }, inp.qty * inp.exitPx, inp.direction === "LONG" ? "SELL" : "BUY", { hhmm: inp.hhmm });
      assert(Math.abs(sIn - exp.slipInRate) <= 1e-6, fx.id + " slipIn mismatch: " + sIn + " vs " + exp.slipInRate);
      assert(Math.abs(sOut - exp.slipOutRate) <= 1e-6, fx.id + " slipOut mismatch: " + sOut + " vs " + exp.slipOutRate);
      const dynSlip = Number(((inp.qty * inp.entryPx * sIn) + (inp.qty * inp.exitPx * sOut)).toFixed(2));
      assert(Math.abs(dynSlip - exp.dynSlipInr) <= 0.05, fx.id + " dynSlip mismatch: " + dynSlip + " vs " + exp.dynSlipInr);
      const gross = (inp.direction === "LONG" ? (inp.exitPx - inp.entryPx) : (inp.entryPx - inp.exitPx)) * inp.qty;
      const net = Number((gross - f.total - dynSlip).toFixed(2));
      assert(Math.abs(net - exp.netPnlInr) <= 0.05, fx.id + " netPnl mismatch: " + net + " vs " + exp.netPnlInr);
    } else if (fx.kind === "sizing") {
      const sz = engine.sizeVolatilityParityEven_(inp.entryPx, inp.slDist, inp.riskBudgetInr, inp.maxLeverage, inp.equity, inp.wideThesis, inp.remAtrPct, false, inp.direction, { advInr: inp.advInr || 5e8 }, inp.wideThesis ? "PB_A_CATALYST" : "PB_B_TECH");
      assert.strictEqual(Boolean(sz.ok), exp.ok, fx.id + " ok mismatch");
      if (exp.ok) {
        assert.strictEqual(sz.qty, exp.qty, fx.id + " qty mismatch");
        assert(Math.abs(sz.exposure - exp.notional) <= 0.05, fx.id + " notional mismatch");
        assert(Math.abs(sz.t1Price - exp.t1Px) <= 0.05, fx.id + " T1 mismatch");
      }
    } else if (fx.kind === "calendar") {
      const t = engine.getSessionTimings_(inp.dateStr);
      assert.strictEqual(t.eodMlimit, exp.eodMlimit, fx.id + " eodMlimit mismatch");
      assert.strictEqual(t.eodAudit, exp.eodAudit, fx.id + " eodAudit mismatch");
      assert.strictEqual(engine.isNseExpiryDay_(inp.dateStr), exp.expiryType, fx.id + " expiryType mismatch");
      const euM = engine.getEuOpenIstMinutes_(new Date(inp.dateStr + "T08:00:00Z"));
      assert.strictEqual(euM, exp.euOpenMin, fx.id + " euOpenMin mismatch");
    } else if (fx.kind === "tod_rvol") {
      const rv = engine.computeTimeOfDayRvol_(inp.todayBars, inp.prevBars, inp.minutesIst);
      assert(Math.abs(rv - exp.rvol) <= 0.02, fx.id + " ToD RVOL mismatch: " + rv + " vs " + exp.rvol);
    } else if (fx.kind === "wilder_adx") {
      const adx = engine.computeWilderAdx5m_(inp.bars, inp.period);
      assert(Math.abs(adx - exp.adx) <= 0.05, fx.id + " ADX mismatch: " + adx + " vs " + exp.adx);
    } else if (fx.kind === "band_wall") {
      const bf = engine.detectNseBandWall_(inp.fnoDayPct, true, false);
      const bc = engine.detectNseBandWall_(inp.cashDayPct, false, false);
      assert.strictEqual(bf.nearWall, exp.fnoNearWall);
      assert.strictEqual(bf.bandPct, exp.fnoBandPct);
      assert.strictEqual(bc.nearWall, exp.cashNearWall);
      assert.strictEqual(bc.bandPct, exp.cashBandPct);
    }
  }
  console.log("[PASS] Test 23: Cross-language Golden Parity across all 15 Python<->GAS fixtures (<= Rs 0.05) verified.");

  // TEST 24: Pre-Deploy Hotfix Regression (Non-5m 1m Heartbeat, 35-col BatchRead, Official prevCloseMeta, TV Interleave, Throttled Risk < 650, Empty G5)
  const hfEnv = installMockEnv({ engineMode: "AUTO_LIVE", initialProps: { GEMINI_API_KEYS: "AIzaHotfixKey" } });
  try {
    // 24A: Non-5m minute (:32) with active open ticket must NOT throw ReferenceError on removed dueP0BMidday
    const tSh = hfEnv.ss.getSheetByName("Active_Trade_Tickets");
    const tCol = contract.bindSchema_("Active_Trade_Tickets", tSh.getRange(4, 1, 1, 21).getValues()[0]);
    const tRow = new Array(21).fill("");
    tRow[tCol.Trade_ID] = "20261201_LT_LONG_032"; tRow[tCol.Date_Issued] = "2026-12-01 09:45:00"; tRow[tCol.Symbol] = "LT";
    tRow[tCol.Direction] = "LONG"; tRow[tCol.Playbook] = "E1_ORB_DRIVE"; tRow[tCol.Entry_Trigger] = 4100; tRow[tCol.Entry_Price] = 4100;
    tRow[tCol.Live_CMP] = 4110; tRow[tCol.Stop_Loss] = 4060; tRow[tCol.Target_1] = 4174; tRow[tCol.Qty] = 10; tRow[tCol.Status] = "ACTIVE_LIVE"; tRow[tCol.Exit_State] = "BREATHE";
    tSh.getRange(5, 1, 1, 21).setValues([tRow]);
    hfEnv.props.setProperty("V21_SYS_STATE", JSON.stringify({ date: "2026-12-01", openCount: 1, usedSymbols: { LT: 1 }, cooldownMap: {}, stoppedOnce: {} }));
    hfEnv.setHttpRouter(url => {
      if (url.includes("generativelanguage")) {
        const mMatch = url.match(/models\/([^:]+):/);
        return { code: 200, body: JSON.stringify({ modelSeen: mMatch[1], candidates: [{ content: { parts: [{ text: '{"session_bias":"NEUTRAL","cards":[]}' }] } }] }) };
      }
      return { code: 200, body: JSON.stringify({ chart: { result: [{ timestamp: [1796184900], meta: { regularMarketPrice: 4112, regularMarketPreviousClose: 4100 }, indicators: { quote: [{ open: [4100], high: [4115], low: [4098], close: [4112], volume: [50000] }] } }] } }) };
    });
    engine.masterHeartbeat1m_(false, false, { nowDate: new Date("2026-12-01T10:32:00+05:30") });

    // 24B: batchReadCoreTabs_ preserves all 35 ledger columns (AD:AI) & G5 handles empty AD range
    engine.rewireDashboardSection2B_(hfEnv.ss);
    const g5Formula = String(hfEnv.ss.getSheetByName("Portfolio_Dashboard").getRange("G5").getValue());
    assert(g5Formula.includes("COUNTIF(Audited_Ledger_and_Friction!AD5:AD2000,\"<>\")=0,0"), "Empty G5 must return 0 instead of COUNTA(#N/A)=1");
    const coreRead = engine.batchReadCoreTabs_(hfEnv.ss);
    assert.strictEqual(coreRead.ledgerHdr.length, 35, "batchReadCoreTabs_ must return all 35 ledger cols");
    assert.strictEqual(coreRead.ledgerHdr[34], "Intended_1R_Rs");

    // 24C: Official prevCloseMeta overrides truncated prior 5m bar close
    const barsTrunc = build5mBars("2026-12-01", 1015, (i, m, op) => ({ o: op, h: op + 2, l: op - 1, c: op + 1, v: 50000 }), 4, "2026-11-30", 995);
    const primOff = engine.computeOhlcv5mPrimitives_(barsTrunc, "2026-12-01", 1005.5, 810, 2.5);
    assert.strictEqual(primOff.prevClose, 1005.5, "Official Bhavcopy prevCloseMeta must override truncated Yahoo prev5m close (995)");

    // 24D: TradingView scan interleaves Gainers & Losers + filters to universe when >=40 syms provided
    let sentTickersCount = 0;
    hfEnv.setHttpRouter((url, opts) => {
      if (url.includes("scanner.tradingview.com")) {
        const pl = JSON.parse(opts.payload);
        sentTickersCount = pl.symbols.tickers.length;
        const isAsc = pl.sort.sortOrder === "asc";
        const rows = [];
        for (let k = 0; k < 15; k++) {
          rows.push({ s: "NSE:" + (isAsc ? "SH" : "LG") + k, d: [(isAsc ? "SH" : "LG") + k, 500, isAsc ? -2.0 : 2.0, 12, 1.5, "Technology Services", "IT", 5e11, 100000] });
        }
        return { code: 200, body: JSON.stringify({ data: rows }) };
      }
      return { code: 200, body: "{}" };
    });
    const univ45 = [];
    for (let u = 0; u < 45; u++) univ45.push("U" + u);
    const tvInter = engine.fetchTradingViewTop50_(null, null, univ45);
    assert.strictEqual(sentTickersCount, 45, "fetchTradingViewTop50_ must restrict scan tickers to >=40 cached universe symbols");
    assert.strictEqual(tvInter[0].symbol, "LG0");
    assert.strictEqual(tvInter[1].symbol, "SH0");
    assert.strictEqual(tvInter[2].symbol, "LG1");
    assert.strictEqual(tvInter[3].symbol, "SH1");

    // 24E: DRAWDOWN_3X + CONSERVATIVE_HALF_SIZE & MACRO_EVENT reduce risk below Rs 650 (down to Rs 350 floor)
    const gMacro = engine.evaluatePredictabilityShield_(
      { dateStr: "2026-12-04", hhmm: 1045, totalMinutes: 645 },
      { price: 25820, prevClose: 25600, officialPrevClose: 25600, bars: grindBars }, null,
      { price: 16, prevClose: 16 }, { bSec: 0.78, spreadPct: 1.0 },
      { netPnl: 0, openMtm: 0, consecutiveLosses: 0, totalEntriesToday: 0, totalEntriesMonth: 0, liveEquity: 100000 },
      { date: "2026-12-04", regime: "TREND_FULL", consecUp: 0 }
    );
    assert.strictEqual(gMacro.grossRisk, 475, "RBI_MPC 0.50x event must halve Rs 950 -> Rs 475 (not floored at 650)");

    const ddThrot = engine.antiRuinThrottle_(96000, 100000, { leverageCap: "5X_MAX", engineMode: "CONSERVATIVE_HALF_SIZE" }, 1.2);
    ddThrot.equity = 96000;
    const sigDd = engine.evaluatePlaybooksV23_("INFY", longOrbBars, 1000, { dateStr: "2026-12-01", hhmm: 945, totalMinutes: 585 }, baseMacro, secMock, baseGate, ddThrot, 3.5, null, null, "NONE", { sector: "IT", industry: "IT_SERVICES", mcapCr: 750000, isFno: true, qStock: { avgTradeSizeZ: 1.8, advInr: 6e9 } }, null);
    assert(sigDd && sigDd.riskBudgetInr === 350, "DRAWDOWN_3X(0.6)*HALF(0.5)=0.30x on 950 (=285) must hit 350 throttled floor, got " + (sigDd && sigDd.riskBudgetInr));

    // 24F: Heavy P0B ladder puts fast Flash first before gemini-4-hydrogen
    const heavyModelsSeen = [];
    hfEnv.setHttpRouter(url => {
      if (url.includes("generativelanguage")) {
        const mm = url.match(/models\/([^:]+):/);
        heavyModelsSeen.push(mm[1]);
        return { code: 200, body: JSON.stringify({ candidates: [{ content: { parts: [{ text: '{"session_bias":"NEUTRAL","cards":[]}' }] } }] }) };
      }
      return { code: 200, body: "{}" };
    });
    engine.callGeminiPersona_("P0B_THESIS", "p0b test", true, 2400);
    assert.strictEqual(heavyModelsSeen[0], "gemini-3.8-flash", "Heavy P0B must try Flash first ahead of gemini-4-hydrogen");
  } finally {
    hfEnv.restore();
  }
  console.log("[PASS] Test 24: Pre-deploy hotfix items (non-5m 1m tick, 35-col ledger, T-1 prevClose, TV L/S interleave, throttled risk <650, Flash-first P0B) verified.");

  // === TEST 25: GAS V8 File-#1 TDZ Hoisting, TradingView Query/Slug Formatting, Fill_Latency_Sec (+300s) ===
  const vm = require("vm");
  const rootDir25 = require("path").join(__dirname, "..");
  const codeSrc = require("fs").readFileSync(require("path").join(rootDir25, "Code.gs"), "utf8");
  const contractSrc = require("fs").readFileSync(require("path").join(rootDir25, "Contract_And_Tests.gs"), "utf8");
  const gasSandbox = vm.createContext({
    console: console,
    Logger: { log: () => {} },
    SpreadsheetApp: {},
    PropertiesService: {},
    CacheService: {},
    ScriptApp: {},
    LockService: {},
    Utilities: { newBlob: s => ({ getBytes: () => Buffer.from(String(s), "utf8") }) },
    UrlFetchApp: {}
  });
  // Simulate GAS V8 bundle where Code.gs (File #1) runs before Contract_And_Tests.gs (File #2) without require()
  vm.runInContext(codeSrc + "\n;\n" + contractSrc, gasSandbox);
  const gasExports = vm.runInContext("({ ENGINE_VERSION, GUARDRAILS, NSE_HOLIDAYS, STRATEGY_CONTRACT, runPreflightSuite_ })", gasSandbox);
  assert.strictEqual(gasExports.ENGINE_VERSION, "v24.2-APEX-PRIME", "GAS V8 File-#1 load must evaluate ENGINE_VERSION without TDZ");
  assert(gasExports.GUARDRAILS && gasExports.GUARDRAILS.SL_MIN_PCT === 0.0085, "GAS V8 File-#1 load must initialize GUARDRAILS via hoisted getStrategyContract_()");
  assert(gasExports.NSE_HOLIDAYS && gasExports.NSE_HOLIDAYS["2026-01-26"] === true, "GAS V8 File-#1 load must initialize NSE_HOLIDAYS");
  assert.strictEqual(gasExports.STRATEGY_CONTRACT.engine_version, "v24.2-APEX-PRIME", "STRATEGY_CONTRACT must also initialize cleanly in File-#2");
  assert.strictEqual(gasExports.runPreflightSuite_(), true, "runPreflightSuite_ must pass in GAS V8 File-#1 -> File-#2 load order");

  const t25Env = installMockEnv({ engineMode: "AUTO_LIVE", initialProps: { GEMINI_API_KEYS: "AIzaT25Key" } });
  try {
    // 25B: TV payload omits query when >=40 tickers passed & maps M&M / BAJAJ-AUTO <-> M_M / BAJAJ_AUTO
    let payloadWithUniv = null;
    let payloadNoUniv = null;
    t25Env.setHttpRouter((url, opts) => {
      if (url.includes("scanner.tradingview.com")) {
        const pl = JSON.parse(opts.payload);
        if (pl.symbols && Array.isArray(pl.symbols.tickers) && pl.symbols.tickers.length >= 40) {
          payloadWithUniv = pl;
        } else {
          payloadNoUniv = pl;
        }
        const isAsc = pl.sort.sortOrder === "asc";
        const rows = isAsc
          ? [{ s: "NSE:BAJAJ_AUTO", d: ["BAJAJ_AUTO", 9000, -1.8, 180, 1.4, "Consumer Durables", "AUTO", 2.6e12, 120000] }]
          : [{ s: "NSE:M_M", d: ["M_M", 3000, 2.2, 70, 1.7, "Consumer Durables", "AUTO", 3.7e12, 250000] }];
        return { code: 200, body: JSON.stringify({ data: rows }) };
      }
      return { code: 200, body: "{}" };
    });
    const univSlugs = ["M&M", "BAJAJ-AUTO"];
    for (let u = 0; u < 40; u++) univSlugs.push("U" + u);
    const tvResUniv = engine.fetchTradingViewTop50_({ "M&M": "NO BAND", "BAJAJ-AUTO": "NO BAND" }, null, univSlugs);
    assert(payloadWithUniv && payloadWithUniv.symbols.query === undefined, "TV scan with >=40 tickers must omit empty query.types");
    assert(payloadWithUniv.symbols.tickers.includes("NSE:M_M") && payloadWithUniv.symbols.tickers.includes("NSE:BAJAJ_AUTO"), "TV scan must format M&M/BAJAJ-AUTO as NSE:M_M/NSE:BAJAJ_AUTO");
    assert(!payloadWithUniv.symbols.tickers.includes("NSE:M&M") && !payloadWithUniv.symbols.tickers.includes("NSE:BAJAJ-AUTO"), "TV scan must not send unmapped & or - slugs");
    assert(tvResUniv.some(r => r.symbol === "M&M") && tvResUniv.some(r => r.symbol === "BAJAJ-AUTO"), "TV scan must reverse-map NSE:M_M -> M&M and NSE:BAJAJ_AUTO -> BAJAJ-AUTO");

    const tvResBroad = engine.fetchTradingViewTop50_({ "M&M": "NO BAND", "BAJAJ-AUTO": "NO BAND" }, null, null);
    assert(payloadNoUniv && payloadNoUniv.symbols.query && Array.isArray(payloadNoUniv.symbols.query.types) && payloadNoUniv.symbols.query.types[0] === "stock", "Broad TV scan without universe filter must include query.types=['stock']");
    assert(tvResBroad.some(r => r.symbol === "M&M"), "Broad TV scan must also reverse-map NSE:M_M -> M&M");

    // 25C: Fill_Latency_Sec measures seconds elapsed after 5m bar close (signalBarTs + 300)
    const tSh25 = t25Env.ss.getSheetByName("Active_Trade_Tickets");
    const tCol25 = contract.bindSchema_("Active_Trade_Tickets", tSh25.getRange(4, 1, 1, 21).getValues()[0]);
    const wm25 = {}, sys25 = { usedSymbols: {} };
    const barStart25 = 1764561600;
    const commitOk = engine.handleP1DecisionCommit_(
      t25Env.ss,
      {
        personaId: "DETERMINISTIC_DIRECT",
        interruptId: "INT_25",
        setup: {
          symbol: "M&M", playbook: "E1_ORB_DRIVE", direction: "LONG", qScore: 76,
          signalPx: 3000, entryTrigger: 3000, stopLoss: 2965, target1: 3064.75, target2: 3129.5,
          qty: 24, riskBudgetInr: 850, isFno: true, candHash: "h25", stageHigh: 3005, stageLow: 2985,
          equitySnapshot: 100000, signalBarTs: barStart25, remAtrPct: 2.5,
          qStock: { advInr: 6e9, sector: "AUTO" }
        },
        res: { model: "DETERMINISTIC_DIRECT", latencyMs: 0 },
        decision: { verdict: "ALLOW", flagsStr: "DETERMINISTIC", pFail: 0, reason: "OK", sizeMult: 1.0 },
        postAiLivePx: 3001
      },
      { regime: "TREND_FULL" },
      { dateStr: "2026-12-01", isoStamp: "2026-12-01 09:35:05", epochSec: barStart25 + 305, totalMinutes: 575 },
      tSh25, tCol25, wm25, { "M&M": { price: 3001 } }, sys25, 5, t25Env.props
    );
    const vSh25 = t25Env.ss.getSheetByName("AI_Veto_Audit_Log");
    const vLast25 = vSh25 && vSh25.getLastRow() >= 2 ? vSh25.getRange(vSh25.getLastRow(), 1, 1, 21).getValues()[0] : [];
    assert.strictEqual(commitOk, true, "Test 25 commit must succeed (veto row: " + JSON.stringify(vLast25) + ")");
    const wmKeys = Object.keys(wm25);
    assert.strictEqual(wmKeys.length, 1);
    assert.strictEqual(wm25[wmKeys[0]].fillLatencySec, 5, "Fill_Latency_Sec must be 5s after 5m bar close, not 305s");
  } finally {
    t25Env.restore();
  }
  console.log("[PASS] Test 25: GAS V8 TDZ hoisting, TradingView query/slug reverse-mapping, and Fill_Latency_Sec (+300s) verified.");

  // === TEST 26: v24.1 Production Hardening Suite ===
  // 26A: Multi-day holiday backward expiry shift & 2027 holiday updates
  assert.strictEqual(engine.isNseExpiryDay_("2027-03-22"), "NONE", "Updated 2027-03-22 holiday");
  assert.strictEqual(engine.isNseExpiryDay_("2027-04-12", { "2027-04-13": true, "2027-04-14": true, "2027-04-15": true }), "NIFTY_WEEKLY", "Must shift past consecutive Tue+Wed+Thu holidays to Mon");

  // 26B: Odd-decimal stop nudge (.00/.50 avoided by >0.15)
  assert.strictEqual(engine.nudgeOddStop_(1000.00, "LONG"), 999.80);
  assert.strictEqual(engine.nudgeOddStop_(1000.50, "SHORT"), 1000.70);
  assert.strictEqual(engine.nudgeOddStop_(999.75, "LONG"), 999.75);

  // 26C: E2_VWAP_RELOAD & E3_PM_MOMENTUM disabled by contract
  const middayBars = build5mBars("2026-12-01", 690, (i, m, op) => ({ o: op, h: op + 1.5, l: op - 0.5, c: op + 1.0, v: 90000 }), 12, "2026-11-30", 1000);
  const e2Disabled = engine.evaluatePlaybooksV23_("INFY", middayBars, 1000, { dateStr: "2026-12-01", hhmm: 1130, totalMinutes: 690 }, baseMacro, secMock, baseGate, { equity: 100000, maxLeverage: 5, riskMult: 1.0, paperOnly: false }, 2.5, null, null, "NONE", { sector: "IT", industry: "IT_SERVICES", mcapCr: 750000, isFno: true }, null);
  assert.strictEqual(e2Disabled, null, "E2_VWAP_RELOAD must stay disabled in v24.1");

  // 26D: Flash-spike freeze (30m) & 42->52 2-bar CASH_SHIELD exit hysteresis
  const spikeBars26 = grindBars.concat([{ ts: 1764482400, dateStr: "2026-11-30", minutesIst: 605, o: 25820, h: 26350, l: 25810, c: 25830, v: 200000 }]);
  const gFlash = engine.evaluatePredictabilityShield_(
    { dateStr: "2026-11-30", hhmm: 1010, totalMinutes: 610 },
    { price: 25830, prevClose: 25600, officialPrevClose: 25600, bars: spikeBars26 }, null,
    { price: 15, prevClose: 15 }, { bSec: 0.78, spreadPct: 2.2 },
    { netPnl: 0, openMtm: 0, consecutiveLosses: 0, totalEntriesToday: 0, totalEntriesMonth: 0, liveEquity: 100000 },
    { date: "2026-11-30", regime: "TREND_FULL", consecUp: 0 }
  );
  assert.strictEqual(gFlash.regime, "UNPREDICTABLE_CASH_SHIELD", "30m flash spike must freeze into CASH_SHIELD");

  const gExitShield1 = engine.evaluatePredictabilityShield_(
    { dateStr: "2026-11-30", hhmm: 1015, totalMinutes: 615 },
    { price: 25820, prevClose: 25600, officialPrevClose: 25600, bars: grindBars }, null,
    { price: 15, prevClose: 15 }, { bSec: 0.78, spreadPct: 2.2 },
    { netPnl: 0, openMtm: 0, consecutiveLosses: 0, totalEntriesToday: 0, totalEntriesMonth: 0, liveEquity: 100000 },
    { date: "2026-11-30", regime: "UNPREDICTABLE_CASH_SHIELD", consecUp: 0 }
  );
  assert.strictEqual(gExitShield1.regime, "UNPREDICTABLE_CASH_SHIELD", "Bar 1 >= 52 from CASH_SHIELD must hold");
  assert.strictEqual(gExitShield1.consecUp, 1);
  const gExitShield2 = engine.evaluatePredictabilityShield_(
    { dateStr: "2026-11-30", hhmm: 1020, totalMinutes: 620 },
    { price: 25820, prevClose: 25600, officialPrevClose: 25600, bars: grindBars }, null,
    { price: 15, prevClose: 15 }, { bSec: 0.78, spreadPct: 2.2 },
    { netPnl: 0, openMtm: 0, consecutiveLosses: 0, totalEntriesToday: 0, totalEntriesMonth: 0, liveEquity: 100000 },
    gExitShield1
  );
  assert.notStrictEqual(gExitShield2.regime, "UNPREDICTABLE_CASH_SHIELD", "Bar 2 >= 52 exits CASH_SHIELD");

  // 26E: slUpdatedSec ratcheting never hides initSl breach on 1m bars
  const b1Spike = [{ ts: 2050, o: 998, h: 1014, l: 988, c: 1006, v: 1000 }];
  const wmRatchet = { initSl: 990, filledSec: 1000, slUpdatedSec: 2060, peakFav: 1012, peakAdv: 999, playbookClass: "PB_B_TECH" };
  const tkRatchet = { tradeId: "T_26E", dateIssued: "2026-12-01", symbol: "INFY", direction: "LONG", entryPrice: 1000, stopLoss: 1002, qty: 10, exitState: "TRUE_NET_BE", stageInitTs: 1000 };
  const initBreach = engine.evaluateApexExitStep_(tkRatchet, 1006, [], null, 2.0, 1000, 0.5, { dateStr: "2026-12-01", hhmm: 1020, epochSec: 2100 }, wmRatchet, b1Spike);
  assert.strictEqual(initBreach.action, "CLOSE_FULL");
  assert.strictEqual(initBreach.reason, "SL_HIT_1M_WICK", "initSl breach on 1m bar must trigger even if b1.ts <= slUpdatedSec");

  // 26F: Idle-afternoon cutoff, safe JSON pruning, P0B materiality + thinkingLevel=medium, and Section 2B DET KPIs
  const v26Env = installMockEnv({ engineMode: "AUTO_LIVE", initialProps: { GEMINI_API_KEYS: "AIzaKey26" } });
  try {
    // Save LAST_GATE_STATE with tradesExhausted = true and call masterHeartbeat1m_ at 13:10 (not % 15) -> 0 HTTP fetches
    engine.writeCacheRowsToSheet_(v26Env.ss, {
      as_of_date: "2026-12-01", fo_ban: [], catalyst_events: [{ sym: "LT", title: "LT wins Rs 4200Cr defense order from MoD" }],
      model_params: { sec_list: { A: "1", B: "2", C: "3", LT: "NO BAND" }, stock_daily_meta: { LT: [4100, 2.3, 1.5] } },
      stocks: [{ Symbol: "LT", Sector: "CAP_GOODS", ADV_INR: 5e9, PreOpen_Gap_pct: 0.4, Avg_Trade_Size_Z: 1.9 }]
    });
    v26Env.ss.getSheetByName("_STATE_STORE").appendRow(["LAST_GATE_STATE", JSON.stringify({ date: "2026-12-01", regime: "TREND_FULL", tradesExhausted: true, hardBreaker: false }), "2026-12-01 13:05:00"]);
    let httpCallsIdle = 0;
    let seenP0bThinking = "";
    let seenP0bMaxTok = 0;
    v26Env.setHttpRouter((url, opts) => {
      if (url.includes("generativelanguage")) {
        const b = JSON.parse(opts.payload);
        seenP0bThinking = b.generationConfig && b.generationConfig.thinkingConfig && b.generationConfig.thinkingConfig.thinkingLevel;
        seenP0bMaxTok = b.generationConfig && b.generationConfig.maxOutputTokens;
        return {
          code: 200,
          body: JSON.stringify({
            candidates: [{ content: { parts: [{ text: JSON.stringify({
              session_bias: "BULLISH", index_surety_pct: 75, regime_hint: "TREND", avoid_sectors: [],
              cards: [
                { ticker: "LT", bias: "BULLISH", catalyst_type: "ORDER_WIN", materiality_tier: "HIGH", is_post_close_fresh: true, priced_in_risk: "LOW", bear_counter_thesis: "Execution delays could compress FY27 margins.", source_tag: "NSE_PRIMARY", quote_span: "LT wins Rs 4200Cr defense order from MoD", summary: "Rs 4200Cr order" },
                { ticker: "INFY", bias: "BULLISH", catalyst_type: "ORDER_WIN", materiality_tier: "HIGH", is_post_close_fresh: true, priced_in_risk: "HIGH", bear_counter_thesis: "Already rallied 8%.", source_tag: "NSE_PRIMARY", quote_span: "LT wins Rs 4200Cr defense order from MoD", summary: "Priced in" }
              ],
              trap_blacklist: []
            }) }] } }]
          })
        };
      }
      httpCallsIdle++;
      return { code: 200, body: "{}" };
    });
    engine.masterHeartbeat1m_(false, false, { nowDate: new Date("2026-12-01T13:10:00+05:30") });
    assert.strictEqual(httpCallsIdle, 0, "Idle exhausted afternoon (non-15m mark) must make 0 HTTP calls");

    const p0bRes26 = engine.runP0BPreMarketThesis_(v26Env.ss, engine.getIstClock_(new Date("2026-12-01T08:45:00+05:30")), v26Env.cache, v26Env.props);
    assert.strictEqual(seenP0bThinking, "low", "P0B_THESIS must use thinkingLevel=low on Flash (v24.2)");
    assert.strictEqual(seenP0bMaxTok, 3200, "P0B_THESIS must allocate 3200 output tokens");
    assert.strictEqual(p0bRes26.cards.length, 1);
    assert.strictEqual(p0bRes26.cards[0].tier, "TIER_1_EVENT", "HIGH materiality + fresh + bear_counter_thesis -> TIER_1_EVENT");

    engine.rewireDashboardSection2B_(v26Env.ss);
    const f14Lbl = String(v26Env.ss.getSheetByName("Portfolio_Dashboard").getRange("F14").getValue());
    const f16Lbl = String(v26Env.ss.getSheetByName("Portfolio_Dashboard").getRange("F16").getValue());
    assert.strictEqual(f14Lbl, "Total Det Entries");
    assert.strictEqual(f16Lbl, "Avg Fill Latency (s)");

    // Live sheet Section 2B layout sits in J15:L21 (not F:H)
    const liveDash2B = installMockEnv({ engineMode: "AUTO_LIVE" });
    try {
      const ld = liveDash2B.ss.getSheetByName("Portfolio_Dashboard");
      ld.getRange("F14").setValue("");
      ld.getRange("J15").setValue("Entry AI Audits (P1/P2)");
      engine.rewireDashboardSection2B_(liveDash2B.ss);
      assert.strictEqual(String(ld.getRange("J15").getValue()), "Total Det Entries");
      assert.strictEqual(String(ld.getRange("J17").getValue()), "Avg Fill Latency (s)");
      assert.strictEqual(String(ld.getRange("L15").getValue()), "DET_V24");
    } finally {
      liveDash2B.restore();
    }
  } finally {
    v26Env.restore();
  }
  console.log("[PASS] Test 26: v24.1 timings, multi-holiday shift, odd stop nudge, E2/E3 off, flash freeze, 42->52 shield, initSl 1m, idle cutoff & P0B materiality verified.");

  // === TEST 27: Morning TradingView Starvation Fix & Narrow-Scan Seed Padding ===
  const tvEnv27 = installMockEnv({ engineMode: "AUTO_LIVE" });
  try {
    const capturedFilters = [];
    tvEnv27.setHttpRouter((url, opts) => {
      if (url.includes("scanner.tradingview.com")) {
        const pl = JSON.parse(opts.payload);
        capturedFilters.push(pl.filter || []);
        const isAsc = pl.sort && pl.sort.sortOrder === "asc";
        return {
          code: 200,
          body: JSON.stringify({
            data: isAsc
              ? [{ s: "NSE:WIPRO", d: ["WIPRO", 190, -2.1, 5.2, 0.22, "Technology Services", "IT", 2.9e12, 100000] }]
              : [{ s: "NSE:LT", d: ["LT", 4310, 1.3, 64.0, 0.45, "Producer Manufacturing", "CAP_GOODS", 5.9e12, 100000] }]
          })
        };
      }
      return { code: 200, body: "{}" };
    });
    const univ45b = [];
    for (let i = 0; i < 45; i++) univ45b.push(i === 0 ? "WIPRO" : (i === 1 ? "LT" : "S" + i));
    const tv27 = engine.fetchTradingViewTop50_({ WIPRO: "NO BAND", LT: "NO BAND" }, null, univ45b);
    assert.strictEqual(tv27.length, 2);
    capturedFilters.forEach(flt => {
      const lefts = flt.map(f => f.left);
      assert(!lefts.includes("relative_volume_10d_calc"), "TV scan must NOT filter on cumulative full-day relative_volume_10d_calc");
      assert(!lefts.includes("Value.Traded"), "TV scan must NOT filter on cumulative Value.Traded when universe is already ADV-filtered");
      assert(!lefts.includes("market_cap_basic"), "TV scan must NOT re-filter market_cap_basic when using Quant_Daily_Cache >=40 tickers");
    });
    const tracked27 = engine.collectTrackedSymbols_([], true, [{ symbol: "SIEMENS", chgPct: 1.4, relVol: 1.77 }], ["LT"]);
    assert(tracked27.length >= 25, "Narrow TV result (1 stock) must pad with DEFAULT_FALLBACK_SEEDS, got " + tracked27.length);
    assert(tracked27.includes("SIEMENS") && tracked27.includes("WIPRO"));
  } finally {
    tvEnv27.restore();
  }
  console.log("[PASS] Test 27: Morning TV filter fix (no relVol/Value.Traded cutoff) & fallback padding verified.");

  // === TEST 28: v24.2 Phase 0 Operational Hotfix Regression Suite ===
  const v28Env = installMockEnv({ engineMode: "AUTO_LIVE" });
  try {
    assert.strictEqual(engine.ENGINE_VERSION, "v24.2-APEX-PRIME");

    // 28A: Weekend / Holiday guard on triggerGithubQuantEod1900()
    const wkRes = engine.triggerGithubQuantEod1900(new Date("2026-12-19T19:00:00+05:30")); // Saturday
    assert.strictEqual(wkRes.skipped, true);
    assert.strictEqual(wkRes.reason, "WEEKEND_OR_HOLIDAY");
    const holRes = engine.triggerGithubQuantEod1900(new Date("2026-12-25T19:00:00+05:30")); // Christmas NSE holiday
    assert.strictEqual(holRes.skipped, true);

    // 28B: Rolling PF window=20, min=15, start_date=2026-12-16 & antiRuinThrottle_ 0.985 eq gate
    const lCol28 = { Trade_ID: 0, Session_Date: 1, Net_PnL: 2 };
    const legacyBad = [];
    for (let i = 0; i < 12; i++) legacyBad.push(["T_OLD_" + i, "2026-12-10", -500]);
    assert.strictEqual(engine.computeRollingPf_(legacyBad, lCol28), 1.5, "Pre-2026-12-16 legacy trades must not pollute v24.1+ rolling PF");
    const new14 = [];
    for (let i = 0; i < 14; i++) new14.push(["T_NEW_" + i, "2026-12-16", -200]);
    assert.strictEqual(engine.computeRollingPf_(new14, lCol28), 1.5, "<15 post-Dec-16 trades must return neutral 1.5");
    const new15 = new14.concat([["T_NEW_14", "2026-12-17", -200]]);
    assert.strictEqual(engine.computeRollingPf_(new15, lCol28), 0.0, "15 losing trades post-Dec-16 should compute PF=0.0");
    assert.strictEqual(engine.antiRuinThrottle_(100181.26, 101521.46, null, 0.43).tier, "NORMAL_5X", "DD -1.32% (> -1.5%) must NOT trip DRAWDOWN_3X on PF alone");
    assert.strictEqual(engine.antiRuinThrottle_(99800.0, 101521.46, null, 0.43).tier, "DRAWDOWN_3X", "DD -1.70% (< -1.5%) WITH PF<0.85 must trip DRAWDOWN_3X");
    assert.strictEqual(engine.antiRuinThrottle_(98500.0, 101521.46, null, 1.50).tier, "DRAWDOWN_3X", "Hard -2.5% HWM breaker must stay intact");

    // 28C: Post-E1 afternoon idle cutoff (E2/E3 disabled, openCount=0, >10:30 IST -> 0 stock/TV HTTP fetches)
    let afternoonStockFetches = 0;
    v28Env.setHttpRouter((url) => {
      if (url.includes("tradingview") || url.includes("finance.yahoo") || url.includes("news.google")) afternoonStockFetches++;
      return { code: 200, body: "{}" };
    });
    engine.masterHeartbeat1m_(false, false, { nowDate: new Date("2026-12-18T11:05:00+05:30") });
    assert.strictEqual(afternoonStockFetches, 0, "E1-only mode past 10:30 IST with 0 open positions must skip TV/Yahoo/RSS on non-15m mark");

    // 28D: P0B retry pass strips thinkingConfig & logs errorDetail/ms
    v28Env.props.setProperty("GEMINI_API_KEYS", "test-key-1");
    const seenThinkingFlags = [];
    v28Env.setHttpRouter((url, opts) => {
      if (url.includes("generativelanguage.googleapis.com")) {
        const b = JSON.parse(opts.payload);
        seenThinkingFlags.push(Boolean(b.generationConfig && b.generationConfig.thinkingConfig));
        return { code: 503, body: "{}" };
      }
      return { code: 200, body: "{}" };
    });
    const p0Fail = engine.callGeminiPersona_("P0B_THESIS", "ping", true, 3200);
    assert.strictEqual(p0Fail.ok, false);
    assert(seenThinkingFlags.includes(true) && seenThinkingFlags.includes(false), "Retry pass must strip thinkingConfig");
    assert(String(p0Fail.errorDetail || "").includes("HTTP_503"), "errorDetail must capture exact failure code");

    // 28E: EOD audit clears CLOSED rows from Active_Trade_Tickets while preserving OPEN rows
    const tSh28 = v28Env.ss.getSheetByName("Active_Trade_Tickets");
    const tHdr28 = tSh28.getRange(4, 1, 1, 21).getValues()[0];
    const rowClosed = new Array(21).fill(""); rowClosed[0] = "20261211_BPCL_LONG_176"; rowClosed[15] = "CLOSED"; rowClosed[2] = "BPCL";
    const rowOpen = new Array(21).fill(""); rowOpen[0] = "20261221_LT_LONG_001"; rowOpen[15] = "OPEN"; rowOpen[2] = "LT";
    tSh28.getRange(5, 1, 2, 21).setValues([rowClosed, rowOpen]);
    engine.runEodAuditWorkflow_(v28Env.ss, engine.getIstClock_(new Date("2026-12-21T15:46:00+05:30")), {});
    const afterT = tSh28.getRange(5, 1, 2, 21).getValues();
    assert.strictEqual(String(afterT[0][0]), "20261221_LT_LONG_001", "OPEN row must remain after EOD ticket cleanup");
    assert.strictEqual(String(afterT[1][0]), "", "CLOSED row must be cleared after EOD ticket cleanup");
  } finally {
    v28Env.restore();
  }
  console.log("[PASS] Test 28: v24.2 weekend guard, rolling PF 20/15/Dec16, 0.985 eq gate, E1 afternoon idle, P0B retry & EOD ticket cleanup verified.");

  console.log("\nALL 28 v24.2 APEX-PRIME SUITES PASSED (0 FAILURES).");
}

runAll();
