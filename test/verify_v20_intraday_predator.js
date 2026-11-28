const assert = require("assert");
const path = require("path");

const engine = require(path.join("..", "Code.gs"));

function buildMock5mSessionBars(dateStr, openPx, patternFn, countBars) {
  const out = [];
  // Yesterday 20 bars first so ATR/RVOL denominator is populated
  const prevDate = "2026-11-24";
  for (let i = 0; i < 20; i++) {
    const mins = 555 + i * 5;
    out.push({
      ts: 1763955900 + i * 300,
      dateStr: prevDate,
      minutesIst: mins,
      o: openPx * 0.99,
      h: openPx * 0.994,
      l: openPx * 0.986,
      c: openPx * 0.99,
      v: 10000
    });
  }
  const n = countBars || 16;
  for (let i = 0; i < n; i++) {
    const mins = 555 + i * 5;
    const bar = patternFn(i, mins, openPx);
    out.push(Object.assign({
      ts: 1764042300 + i * 300,
      dateStr: dateStr,
      minutesIst: mins
    }, bar));
  }
  return out;
}

function runAll() {
  console.log("=== v20.0 INTRADAY APEX VERIFICATION SUITE ===");

  // 1. Built-in V8 Preflight Contract Suite (7 invariants)
  assert.strictEqual(engine.runPreflightSuite_(), true);
  console.log("[PASS] Test 1: All 7 Contract_And_Tests preflight invariants passed.");

  // 2. Verified 2026 Zerodha MIS Cost Baseline (0.00307% NSE -> ~Rs 206.33 on Rs 1,66,667)
  const fricExact = engine.calculateZerodhaMisFriction_("LONG", 1000, 166.667, 166.667, true);
  assert(Math.abs(fricExact.statutory - 106.33) <= 0.10, `Expected ~106.33 statutory, got ${fricExact.statutory}`);
  assert(Math.abs(fricExact.total - 206.33) <= 0.15, `Expected ~206.33 total, got ${fricExact.total}`);
  console.log(`[PASS] Test 2: Exact 2026 Zerodha MIS drag verified: statutory=Rs ${fricExact.statutory}, totalRT=Rs ${fricExact.total}`);

  // 3. Dynamic European Open DST (BST vs GMT)
  const summerMin = engine.getEuOpenIstMinutes_(new Date("2026-07-15T07:00:00Z"));
  const winterMin = engine.getEuOpenIstMinutes_(new Date("2026-11-25T07:00:00Z"));
  assert.strictEqual(summerMin, 750, "EU Summer must be 12:30 IST (750)");
  assert.strictEqual(winterMin, 810, "EU Winter must be 13:30 IST (810)");
  console.log("[PASS] Test 3: Dynamic EU_OPEN_IST shifts accurately (750 summer / 810 winter).");

  // 4. M_global Composite & 9-Sector SRS Ranking
  const macroQuotes = {
    "^NSEI": { price: 25980, prevClose: 25800 },
    "ES=F": { price: 6045, prevClose: 6000 },
    "NQ=F": { price: 21200, prevClose: 21000 },
    "BZ=F": { price: 71.0, prevClose: 72.0 },
    "DX-Y.NYB": { price: 105.0, prevClose: 105.4 },
    "^TNX": { price: 4.15, prevClose: 4.22 },
    "^GDAXI": { price: 20100, prevClose: 20000 },
    "^FTSE": { price: 8240, prevClose: 8200 }
  };
  const mGlobal = engine.computeMGlobalComposite_(macroQuotes, { totalMinutes: 600 });
  assert(mGlobal.mGlobal >= 0.40 && mGlobal.gate.regime === "RISK_ON", `Expected RISK_ON, got ${mGlobal.mGlobal}`);

  const sectorBars = {
    "^CNXIT": { prevClose: 40000, bars: [{ dateStr: "2026-11-25", h: 40700, l: 40000, c: 40650, v: 5000 }] },
    "^NSEBANK": { prevClose: 52000, bars: [{ dateStr: "2026-11-25", h: 52200, l: 51900, c: 52100, v: 5000 }] },
    "^CNXMETAL": { prevClose: 9000, bars: [{ dateStr: "2026-11-25", h: 9010, l: 8800, c: 8820, v: 5000 }] }
  };
  const secRes = engine.computeNineSectorRankings_(sectorBars, null, 0.70, mGlobal);
  assert.strictEqual(secRes.sectors[0].id, "IT", "IT must rank #1 SRS");
  assert.strictEqual(secRes.sectors[secRes.sectors.length - 1].id, "METAL", "Metal must rank bottom SRS");
  console.log("[PASS] Test 4: M_global RISK_ON & 9-Sector SRS rankings accurate.");

  // 5. 5-Factor Predictability Cash Shield + Hysteresis
  const trendingNiftyBars = {
    prevClose: 25800,
    bars: Array.from({ length: 16 }, (_, i) => ({
      dateStr: "2026-11-25", minutesIst: 555 + i * 5,
      o: 25820 + i * 15, h: 25840 + i * 15, l: 25815 + i * 15, c: 25835 + i * 15, v: 10000
    }))
  };
  const choppyNiftyBars = {
    prevClose: 25800,
    bars: Array.from({ length: 16 }, (_, i) => {
      const sign = i % 2 === 0 ? 1 : -1;
      return {
        dateStr: "2026-11-25", minutesIst: 555 + i * 5,
        o: 25800, h: 25880, l: 25720, c: 25800 + sign * 65, v: 10000
      };
    })
  };
  const goodGate = engine.evaluatePredictabilityShield_(
    { dateStr: "2026-11-25", totalMinutes: 615 }, trendingNiftyBars, trendingNiftyBars, { price: 14.5, prevClose: 15.0 }, secRes, { netPnl: 0, openMtm: 0 }, null
  );
  assert(goodGate.pScore >= 68, `Expected clean score >= 68, got ${goodGate.pScore}`);

  const shieldGate = engine.evaluatePredictabilityShield_(
    { dateStr: "2026-11-25", totalMinutes: 615 }, choppyNiftyBars, choppyNiftyBars, { price: 25.2, prevClose: 21.0 }, secRes, { netPnl: -2600, openMtm: 0 }, null
  );
  assert.strictEqual(shieldGate.regime, "UNPREDICTABLE_CASH_SHIELD", "Must lock into CASH_SHIELD on DD/VIX/Chop");
  console.log("[PASS] Test 5: 5-Factor Predictability Shield & Hard Breakers verified.");

  // 6. Volatility-Parity Sizing & P1 Opening Drive Long Evaluation
  const vpSized = engine.sizeVolatilityParityEven_(1000, 10, 1050);
  assert.strictEqual(vpSized.ok, true);
  assert.strictEqual(vpSized.qty, 104, "1050/10=105 floored to even 104");
  assert.strictEqual(vpSized.qty % 2, 0, "Qty must be even");

  const p1Bars = buildMock5mSessionBars("2026-11-25", 1010, (i, mins, openPx) => {
    if (i < 3) {
      // Strong 15m ORB formation ending in top 30% of [1005, 1020]
      return { o: 1006 + i * 4, h: 1009 + i * 4, l: 1005 + i * 2, c: i === 2 ? 1018 : 1011, v: 18000 };
    }
    // Continuation close above ORH (1017), VWAP, POC with RVOL >= 1.5
    return { o: 1019, h: 1026, l: 1018, c: 1025, v: 24000 };
  }, 5);
  const setupP1 = engine.evaluatePlaybooksV20_(
    "TCS", p1Bars, 1000, { dateStr: "2026-11-25", hhmm: 940, totalMinutes: 580 },
    mGlobal, secRes, { regime: "TREND_FULL", grossRisk: 1050, niftyChgPct: 0.7 }, 100000, 2.4, null
  );
  assert(setupP1 && setupP1.playbook === "P1_ORB_LONG", `Expected P1_ORB_LONG setup, got ${JSON.stringify(setupP1)}`);
  assert(setupP1.qty >= 20 && setupP1.qty % 2 === 0, "Scaled even share qty >= 20 required");
  assert(setupP1.feeMultiple >= 4.2, "Must clear 4.2x fee hurdle");

  // Block entries during 09:15-09:30 lockout & >= 14:35 cutoff
  const blockedEarly = engine.evaluatePlaybooksV20_("TCS", p1Bars, 1000, { dateStr: "2026-11-25", hhmm: 920, totalMinutes: 560 }, mGlobal, secRes, { regime: "TREND_FULL", grossRisk: 1050 }, 100000, 2.4, null);
  const blockedLate = engine.evaluatePlaybooksV20_("TCS", p1Bars, 1000, { dateStr: "2026-11-25", hhmm: 1435, totalMinutes: 875 }, mGlobal, secRes, { regime: "TREND_FULL", grossRisk: 1050 }, 100000, 2.4, null);
  assert.strictEqual(blockedEarly, null);
  assert.strictEqual(blockedLate, null);
  console.log("[PASS] Test 6: Volatility-Parity Sizing, P1 Playbook, News/Time Lockouts verified.");

  // 7. Retest + Confirm Absorption Guard
  const staged = { direction: "LONG", stageHigh: 1026, stageLow: 1018 };
  const badRetestBar = { o: 1024, h: 1025, l: 1015, c: 1016, v: 15000 }; // Breaks VWAP & Stage Low
  const goodRetestBar = { o: 1020, h: 1025, l: 1018.5, c: 1024, v: 18000 }; // Pulls into mid & closes strong green
  assert.strictEqual(engine.checkRetestConfirm_(staged, badRetestBar, 1019, 3).ready, false);
  assert.strictEqual(engine.checkRetestConfirm_(staged, goodRetestBar, 1019, 3).ready, true);
  console.log("[PASS] Test 7: Anti-Adverse-Selection Staged Retest + Confirm verified.");

  // 8. APEX-PHASE Exit State Machine (BREATHE -> RISK_CUT_SHIELD -> T1_HARVEST -> 15:07 FLATTEN)
  const baseTicket = {
    direction: "LONG", entryTrigger: 1000, entryPrice: 1000, stopLoss: 990.35, target1: 1015, qty: 100, status: "ACTIVE_LIVE", exitState: "BREATHE", stageInitTs: 1764042300
  };
  const wm = { initSl: 990.35, filledMs: Date.now() - 10 * 60000, entryMin: 580 };
  // At +0.85R (1008.2), shifts to RISK_CUT_SHIELD (-0.35R => ~996.6)
  const stepShield = engine.evaluateApexExitStep_(baseTicket, 1008.5, p1Bars, null, 3.0, 1002, 1.0, { hhmm: 1005 }, wm);
  assert.strictEqual(stepShield.nextState, "RISK_CUT_SHIELD");
  assert(stepShield.nextSl > 996 && stepShield.nextSl < 998, `Expected -0.35R SL ~996.62, got ${stepShield.nextSl}`);

  // At +1.50R (1015.0), books 50% (50 shares) & moves SL above entry (True Net BE)
  const stepT1 = engine.evaluateApexExitStep_(Object.assign({}, baseTicket, { stopLoss: stepShield.nextSl }), 1015.0, p1Bars, null, 3.0, 1002, 1.5, { hhmm: 1020 }, wm);
  assert.strictEqual(stepT1.action, "BOOK_HALF");
  assert.strictEqual(stepT1.qty, 50);
  assert(stepT1.nextSl > 1000, `True Net BE SL must be > 1000, got ${stepT1.nextSl}`);

  // At 15:07 IST -> EOD_1507_MARKETABLE_FLATTEN (well before 15:12 Zerodha & 15:15 CAS)
  const step1507 = engine.evaluateApexExitStep_(Object.assign({}, baseTicket, { status: "PARTIAL_T1_BOOKED", qty: 50, stopLoss: stepT1.nextSl }), 1018.0, p1Bars, null, 3.0, 1002, 1.8, { hhmm: 1507 }, wm);
  assert.strictEqual(step1507.action, "CLOSE_FULL");
  assert.strictEqual(step1507.reason, "EOD_1507_MARKETABLE_FLATTEN");
  console.log("[PASS] Test 8: APEX-PHASE Exit State Machine & 15:07 Pre-CAS Close verified.");

  console.log("\nALL 8 v20.0 VERIFICATION SUITES PASSED (0 FAILURES).");
}

runAll();
