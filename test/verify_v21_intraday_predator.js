const assert = require("assert");
const path = require("path");

const engine = require(path.join("..", "Code.gs"));

function buildMock5mSessionBars(dateStr, openPx, patternFn, countBars) {
  const out = [];
  const prevDate = "2026-11-25";
  for (let i = 0; i < 35; i++) {
    const mins = 555 + i * 5;
    out.push({
      ts: 1764042300 + i * 300,
      dateStr: prevDate,
      minutesIst: mins,
      o: openPx * 0.99,
      h: openPx * 0.994,
      l: openPx * 0.986,
      c: openPx * 0.99,
      v: 100000
    });
  }
  const n = countBars || 10;
  for (let i = 0; i < n; i++) {
    const mins = 555 + i * 5;
    const bar = patternFn(i, mins, openPx);
    out.push(Object.assign({
      ts: 1764128700 + i * 300,
      dateStr: dateStr,
      minutesIst: mins
    }, bar));
  }
  return out;
}

function runAll() {
  console.log("=== v21.3 QUANTUM-APEX PURE INTRADAY VERIFICATION SUITE ===");

  // 1. Contract_And_Tests 7 Preflight Invariants + all 7 Tab Schemas
  assert.strictEqual(engine.runPreflightSuite_(), true);
  console.log("[PASS] Test 1: All 7 Contract schemas & preflight invariants passed.");

  // 2. Verified 2026 Zerodha MIS Drag & Multi-Leg Split Brokerage
  const fricExact = engine.calculateZerodhaMisFriction_("LONG", 1000, 166.667, 166.667, true, 1);
  assert(Math.abs(fricExact.statutory - 106.33) <= 0.10, `Expected ~106.33 statutory, got ${fricExact.statutory}`);
  assert(Math.abs(fricExact.total - 206.33) <= 0.15, `Expected ~206.33 total, got ${fricExact.total}`);
  const fricSplit = engine.calculateZerodhaMisFriction_("LONG", 500, 1000, 1020, false, 2);
  assert.strictEqual(fricSplit.brokerage, 60, "2 exit legs + 1 entry leg must charge Rs 60 brokerage");
  console.log("[PASS] Test 2: Exact 2026 Zerodha MIS statutory + multi-leg brokerage verified.");

  // 3. NSE 2026 Tuesday & Holiday-Shifted Monday Expiry Calendar + EU DST
  assert.strictEqual(engine.isNseExpiryDay_("2026-11-03"), "NIFTY_WEEKLY");
  assert.strictEqual(engine.isNseExpiryDay_("2026-11-09"), "NIFTY_WEEKLY");     // Shifted from Diwali Nov 10
  assert.strictEqual(engine.isNseExpiryDay_("2026-11-10"), "NONE");             // Holiday
  assert.strictEqual(engine.isNseExpiryDay_("2026-11-23"), "MONTHLY_EXPIRY");   // Shifted from Nov 24 Guru Nanak Jayanti
  assert.strictEqual(engine.isNseExpiryDay_("2026-11-26"), "SENSEX_WEEKLY");    // Thursday
  assert.strictEqual(engine.getEuOpenIstMinutes_(new Date("2026-07-15T07:00:00Z")), 750);
  assert.strictEqual(engine.getEuOpenIstMinutes_(new Date("2026-11-25T07:00:00Z")), 810);
  console.log("[PASS] Test 3: NSE Expiry Calendar (Tuesday/Shifted Mon/Thu) & EU DST verified.");

  // 4. Decoupled Macro: Strong domestic India rally (M_dom >= 0.45) NEVER hard-blocked by red US futures
  const decStrong = engine.computeDecoupledMacro_({
    "^NSEI": { price: 26050, prevClose: 25800 },
    "^NSEBANK": { price: 52600, prevClose: 52000 },
    "^NSEMDCP50": { price: 15150, prevClose: 15000 },
    "ES=F": { price: 5950, prevClose: 6000 },
    "NQ=F": { price: 20800, prevClose: 21000 },
    "DX-Y.NYB": { price: 105.6, prevClose: 105.0 },
    "BZ=F": { price: 72.5, prevClose: 72.0 },
    "^TNX": { price: 4.25, prevClose: 4.20 }
  }, { totalMinutes: 600 }, 0);
  assert.strictEqual(decStrong.decouplingActive, true);
  assert.strictEqual(decStrong.longMult, 0.75, "Domestic rally vs weak US must scale 0.75x, never hard-block 0");
  console.log("[PASS] Test 4: Decoupled Macro M_domestic vs M_external verified.");

  // 5. 9-Sector SRS Ranking + Constituent Fallback when index Yahoo feed is null
  const marketWithMissingIdx = {
    "^CNXIT": null, // Missing Yahoo index -> falls back to constituent TCS/INFY!
    TCS: { price: 4120, prevClose: 4000, bars: [] },
    INFY: { price: 1960, prevClose: 1900, bars: [] },
    "^CNXMETAL": { prevClose: 9000, bars: [{ dateStr: "2026-11-26", h: 9010, l: 8800, c: 8820, v: 5000 }] }
  };
  const secRes = engine.computeNineSectorRankings_(marketWithMissingIdx, null, 0.50, decStrong, {}, "2026-11-26");
  assert.strictEqual(secRes.sectors[0].id, "IT", "IT constituent fallback must rank IT #1");
  assert.strictEqual(secRes.sectors[secRes.sectors.length - 1].id, "METAL", "Metal must rank bottom SRS");
  console.log("[PASS] Test 5: 9-Sector SRS + constituent median fallback verified.");

  // 6. Fixed Predictability Shield: Trap Reversal Trend (+10) & VIX +4% Long-Only Asymmetry
  const or30SweepUp = {
    prevClose: 25800,
    bars: [
      ...Array.from({ length: 6 }, (_, i) => ({ dateStr: "2026-11-26", minutesIst: 555 + i * 5, o: 25820, h: 25850, l: 25790, c: 25830, v: 10000 })),
      { dateStr: "2026-11-26", minutesIst: 585, o: 25825, h: 25840, l: 25740, c: 25760, v: 20000 }, // sweep below OR30L!
      { dateStr: "2026-11-26", minutesIst: 590, o: 25770, h: 25880, l: 25770, c: 25875, v: 25000 },
      { dateStr: "2026-11-26", minutesIst: 595, o: 25875, h: 25920, l: 25870, c: 25915, v: 26000 },
      { dateStr: "2026-11-26", minutesIst: 600, o: 25915, h: 25965, l: 25910, c: 25960, v: 27000 }
    ]
  };
  const trapGate = engine.evaluatePredictabilityShield_(
    { dateStr: "2026-11-26", totalMinutes: 605 }, or30SweepUp, or30SweepUp, { price: 17.3, prevClose: 17.0 }, secRes, { netPnl: 0, openMtm: 0 }, null
  );
  assert.strictEqual(trapGate.trapReversalTrend, true);
  assert.strictEqual(trapGate.orbMegaphone, false);
  assert(trapGate.regime !== "UNPREDICTABLE_CASH_SHIELD", "Trap Reversal Trend must NOT lock Cash Shield");
  console.log("[PASS] Test 6: Trap Reversal Trend & Causal VWAP Shield verified.");

  // 7. Time-of-Day Normalized RVOL, Gap-Free Wilder ADX & 1-Day Scoped PDH
  const dOld = Array.from({ length: 20 }, (_, i) => ({ dateStr: "2026-11-24", minutesIst: 555 + i * 5, o: 100, h: i === 5 ? 160 : 102, l: 98, c: 100, v: 50000 }));
  const dYest = Array.from({ length: 20 }, (_, i) => ({ dateStr: "2026-11-25", minutesIst: 555 + i * 5, o: 110, h: 112, l: 108, c: 110, v: 500000 }));
  const dTod = Array.from({ length: 4 }, (_, i) => ({ dateStr: "2026-11-26", minutesIst: 555 + i * 5, o: 111, h: 113, l: 110.5, c: 112.5, v: 950000 }));
  const prim = engine.computeOhlcv5mPrimitives_(dOld.concat(dYest, dTod), "2026-11-26", 110, 810, 2.5);
  assert.strictEqual(prim.pdh, 112, "PDH must strictly scope to 2026-11-25, ignoring 160 from 2026-11-24");
  assert(prim.rvol >= 1.7 && prim.rvol <= 2.1, `Morning RVOL vs yesterday morning should be ~1.9x, got ${prim.rvol}`);
  console.log("[PASS] Test 7: 1-day PDH scoping, gap-free ADX & ToD RVOL verified.");

  // 8. NSE F&O Dynamic Band Wall (10%->15%->18%->20%) & Symbolic Anonymized Tape Packet
  assert.strictEqual(engine.detectNseBandWall_(9.5, true).nearWall, true);
  assert.strictEqual(engine.detectNseBandWall_(14.6, true).bandPct, 15);
  assert.strictEqual(engine.detectNseBandWall_(17.5, false).nearWall, true);
  const tape = engine.buildSymbolicTapePacket_(prim, 1, true, "ASSET_X");
  assert(tape.indexOf("ASSET_X") !== -1 && tape.indexOf("RELIANCE") === -1 && tape.indexOf("RVOL_ToD=") !== -1);
  console.log("[PASS] Test 8: NSE Band Wall flex + FinTradeBench Symbolic Tape verified.");

  // 9. HWM Anti-Ruin Throttle & High-Price Stock Vol-Parity (MIN_EVEN_QTY=4, PRICE up to 15k)
  assert.strictEqual(engine.antiRuinThrottle_(144000, 150000).maxLeverage, 3);
  assert.strictEqual(engine.antiRuinThrottle_(139000, 150000).paperOnly, true);
  const szMaruti = engine.sizeVolatilityParityEven_(12500, 180, 1050, 5, 100000, false, 3.0, false, "LONG");
  assert.strictEqual(szMaruti.ok, true, "High-priced NSE leader MARUTI/EICHER with qty >= 4 must be allowed");
  assert(szMaruti.qty >= 4 && szMaruti.qty % 2 === 0 && szMaruti.feeMultiple >= 4.5);
  console.log("[PASS] Test 9: HWM Anti-Ruin Throttle & High-Price Vol-Parity verified.");

  // 10. Calibrated E1_ORB_DRIVE Past 09:40 & Smooth Piecewise Q_Score >= 70 + P1 Symbolic Veto
  const e1Bars = buildMock5mSessionBars("2026-11-26", 1000, (i, mins, op) => {
    if (i < 3) return { o: op, h: op + 8, l: op - 4, c: op + 6, v: 120000 }; // OR15 [996, 1008]
    if (i < 5) return { o: op + 6, h: op + 10, l: op + 2, c: op + 7, v: 130000 };
    return { o: op + 7, h: op + 17, l: op + 6, c: op + 15, v: 220000 }; // Clean post-09:40 breakout @ 09:45!
  }, 6);
  const sigE1 = engine.evaluatePlaybooksV21_(
    "INFY", e1Bars, 995, { dateStr: "2026-11-26", hhmm: 945, totalMinutes: 585 },
    { mDomestic: 0.7, mExternal: 0.2, longMult: 1, shortMult: 0.65, euOpenMin: 810, nqPct: 0.9, brentPct: 0 },
    secRes, { regime: "TREND_FULL", grossRisk: 1050, longAllowed: true, shortAllowed: true, niftyChgPct: 0.55 },
    { maxLeverage: 5, riskMult: 1, equity: 100000 }, 3.8, null, null, "SENSEX_WEEKLY",
    { sector: "IT", industry: "IT_SERVICES", mcapCr: 750000, isFno: true }, null
  );
  assert(sigE1 && sigE1.playbook === "E1_ORB_DRIVE" && sigE1.qScore >= 70, `Expected E1_ORB_DRIVE Q>=70, got ${JSON.stringify(sigE1)}`);
  const sigFlushFromDip = engine.evaluatePlaybooksV21_(
    "INFY", e1Bars, 995, { dateStr: "2026-11-26", hhmm: 945, totalMinutes: 585 },
    { mDomestic: 0.7, mExternal: 0.2, longMult: 1, shortMult: 0.65, euOpenMin: 810, nqPct: 0.9, brentPct: 0 },
    secRes, { regime: "TREND_FULL", grossRisk: 1050, longAllowed: true, shortAllowed: true, niftyChgPct: 0.55 },
    { maxLeverage: 5, riskMult: 1, equity: 100000 }, 3.8, null, { bias: "BULLISH", tier: "TIER_1_EVENT" }, "SENSEX_WEEKLY",
    { sector: "IT", industry: "IT_SERVICES", mcapCr: 750000, isFno: true }, null
  );
  assert(sigFlushFromDip && sigFlushFromDip.playbook === "E1_SCALPER_FLUSH_DIP" && sigFlushFromDip.qScore >= 70);
  const p1Prompt = engine.buildP1PreMortemPrompt_(sigE1, trapGate, decStrong, []);
  assert(p1Prompt.indexOf("INFY") === -1 && p1Prompt.indexOf("ASSET_X") !== -1, "P1 prompt MUST anonymize symbol name");
  const p1Abstain = engine.resolveP1Decision_(sigE1, { ok: false });
  assert.strictEqual(p1Abstain.verdict, "ABSTAIN", "AI outage must default to ABSTAIN (execute deterministic setup)");
  const p1LowVeto = engine.resolveP1Decision_(Object.assign({}, sigE1, { qScore: 76 }), { ok: true, data: { regime_clash: false, exhaustion_wick: false, spread_trap: false, p_fail: 0.78 } });
  assert.strictEqual(p1LowVeto.verdict, "ALLOW", "Q>=72 requires p_fail >= 0.85 to veto");
  console.log("[PASS] Test 10: Calibrated E1 Engine, Symbolic P1 & ABSTAIN fallback verified.");

  // 11. slUpdatedSec 1m-Wick Guard + Unchoked Exits (1.35R Net BE, 1.85R T1, _EOD1455 Tag, SL before 15:07)
  const tkt = { direction: "LONG", entryTrigger: 1000, entryPrice: 1000, stopLoss: 988, target1: 1022.2, qty: 20, status: "ACTIVE_LIVE", exitState: "BREATHE" };
  const wmT = { initSl: 988, peakFav: 1000, isFno: true, filledSec: 1764129900, slUpdatedSec: 1764129900 };
  const stepOld1mIgnored = engine.evaluateApexExitStep_(
    Object.assign({}, tkt, { stopLoss: 1005, exitState: "TRUE_NET_BE" }),
    1015, e1Bars, null, 3.5, 1003, 1.5, { hhmm: 1015 },
    { initSl: 988, peakFav: 1017, isFno: true, filledSec: 1764129900, slUpdatedSec: 1764130120 },
    [{ ts: 1764130060, o: 1003, h: 1004, l: 987, c: 1003, v: 5000 }]
  );
  assert.strictEqual(stepOld1mIgnored.action, "HOLD", "Pre-slUpdatedSec 1m wick must be ignored after SL trail");
  const stepNew1mStops = engine.evaluateApexExitStep_(
    Object.assign({}, tkt, { stopLoss: 1005, exitState: "TRUE_NET_BE" }),
    1015, e1Bars, null, 3.5, 1003, 1.5, { hhmm: 1016 },
    { initSl: 988, peakFav: 1017, isFno: true, filledSec: 1764129900, slUpdatedSec: 1764130120 },
    [{ ts: 1764130180, o: 1006, h: 1007, l: 1001, c: 1004, v: 5000 }]
  );
  assert.strictEqual(stepNew1mStops.reason, "SL_HIT_1M_WICK", "Post-slUpdatedSec 1m wick breaking trailed SL must stop out");
  // At +0.90R (1010.8), must STILL HOLD without premature -0.35R choking!
  const stepHold = engine.evaluateApexExitStep_(tkt, 1010.8, e1Bars, null, 3.5, 1003, 1.0, { hhmm: 1015 }, wmT);
  assert.strictEqual(stepHold.action, "HOLD", "Unchoked exit must NOT choke at +0.90R");
  // At +1.40R (1016.8), shifts to TRUE_NET_BE
  const stepBe = engine.evaluateApexExitStep_(tkt, 1016.8, e1Bars, null, 3.5, 1003, 1.6, { hhmm: 1030 }, wmT);
  assert.strictEqual(stepBe.nextState, "TRUE_NET_BE");
  assert(stepBe.nextSl > 1000, "Net BE must clear friction > 1000");
  // At +1.85R (1022.5), T1_HARVEST books 70% even-share -> 14 of 20 (leaves 6 even!)
  const stepT1 = engine.evaluateApexExitStep_(tkt, 1022.5, e1Bars, null, 3.5, 1003, 2.2, { hhmm: 1100 }, wmT);
  assert.strictEqual(stepT1.action, "BOOK_HALF");
  assert.strictEqual(stepT1.qty, 14, "70% of 20 floored even = 14 (leaves 6 even)");
  // 14:55 EOD Trim returns distinct _EOD1455 commit tag
  const step1455 = engine.evaluateApexExitStep_(Object.assign({}, tkt, { status: "PARTIAL_T1_BOOKED", qty: 8, stopLoss: 1005 }), 1018, e1Bars, null, 3.5, 1003, 1.8, { hhmm: 1455 }, wmT);
  assert.strictEqual(step1455.partTag, "_EOD1455");
  // Hard SL checked BEFORE 15:07 flatten
  const stepSlAt1507 = engine.evaluateApexExitStep_(tkt, 987, e1Bars, null, 3.5, 1003, -1.2, { hhmm: 1507 }, wmT);
  assert.strictEqual(stepSlAt1507.reason, "SL_HIT", "SL hit at 15:07 must log SL_HIT before flatten");
  console.log("[PASS] Test 11: Unchoked Exits, _EOD1455 tag & SL-before-15:07 verified.");

  // 12. summarizeDayLedgerStats_ counts distinct trades, aggregates legs BEFORE wins/losses & parses Date objects
  const ledCol = engine.bindSchema_("Audited_Ledger_and_Friction", [
    "Trade_ID", "Date_Issued", "Date_Exited", "Session_Date", "Symbol", "Segment", "Direction", "Playbook",
    "Exit_Qty", "Entry_Price", "Exit_Price", "Buy_Turnover", "Sell_Turnover", "Gross_PnL", "Brokerage", "STT",
    "Txn_Charges", "SEBI_Charges", "Stamp_Duty", "GST", "Slippage_Cost", "Total_Friction", "Net_PnL", "Net_ROI",
    "Exit_Reason", "Market_Regime", "MFE_R", "MAE_R", "Hold_Mins"
  ]);
  const dtObj = new Date("2026-11-26T00:00:00+05:30");
  const r1 = new Array(29).fill(""); r1[ledCol.Trade_ID] = "20261126_INFY_LONG_101_P1"; r1[ledCol.Session_Date] = dtObj; r1[ledCol.Net_PnL] = 500;
  const r2 = new Array(29).fill(""); r2[ledCol.Trade_ID] = "20261126_INFY_LONG_101_FINAL"; r2[ledCol.Session_Date] = "2026-11-26"; r2[ledCol.Net_PnL] = -200;
  const r3 = new Array(29).fill(""); r3[ledCol.Trade_ID] = "20261126_VEDL_SHORT_202_FINAL"; r3[ledCol.Session_Date] = dtObj; r3[ledCol.Net_PnL] = -400;
  const ds = engine.summarizeDayLedgerStats_([r1, r2, r3], ledCol, "2026-11-26");
  assert.strictEqual(ds.totalEntriesToday, 2, "Must count 2 distinct base Trade_IDs (NOT 1 via date prefix split!)");
  assert.strictEqual(ds.wins, 1, "_P1 (+500) + _FINAL (-200) nets +300 -> 1 net win (not 1 win + 1 loss)");
  assert.strictEqual(ds.lossesCount, 1);
  assert.strictEqual(ds.consecutiveLosses, 1);
  console.log("[PASS] Test 12: Ledger Trade_ID leg aggregation, consecutive loss & Sheets Date ymd_() verified.");

  // 13. aggregateClosed5mBars_ rejects null/zero bars, normalizes ms timestamps & filters NSE session
  const ct = require(path.join("..", "Contract_And_Tests.gs"));
  const rawBars = [
    { ts: 1764126900 * 1000, o: 100, h: 102, l: 99, c: 101, v: 500 }, // 08:45 IST (pre-market -> excluded on NSE)
    { ts: 1764128700, o: null, h: 103, l: 99, c: 102, v: 1000 },     // null open -> MUST skip (Number(null)===0 trap)
    { ts: 1764129000 * 1000, o: 101, h: 104, l: 100, c: 103, v: 2000 } // 09:20 IST in ms -> keep!
  ];
  const aggNse = ct.aggregateClosed5mBars_(rawBars, 1764130000, 19800, { isNseSession: true });
  assert.strictEqual(aggNse.length, 1, "Must keep only valid NSE session bar and skip null/pre-market");
  assert.strictEqual(aggNse[0].minutesIst, 560);
  console.log("[PASS] Test 13: Yahoo null-bar guard, ms timestamp normalization & NSE session filter verified.");

  // 14. Rolling PF throttle, Shield zero-bar safety, post-loss cooldown risk & Stale Sector Index fallback
  const badRows = Array.from({ length: 8 }, (_, k) => {
    const rw = new Array(29).fill("");
    rw[ledCol.Trade_ID] = "T_" + k; rw[ledCol.Net_PnL] = k < 6 ? -400 : 300;
    return rw;
  });
  const rollPf = engine.computeRollingPf_(badRows, ledCol);
  assert(rollPf < 0.85, `Expected rolling PF < 0.85, got ${rollPf}`);
  assert.strictEqual(engine.antiRuinThrottle_(100000, 100000, null, rollPf).maxLeverage, 3);
  const cdGate = engine.evaluatePredictabilityShield_(
    { dateStr: "2026-11-26", totalMinutes: 660 }, or30SweepUp, or30SweepUp, { price: 15, prevClose: 15 },
    secRes, { netPnl: -800, openMtm: 0, consecutiveLosses: 2, lastLossMs: Date.now() - 50 * 60000 }, null
  );
  assert.strictEqual(cdGate.regime, "SELECTIVE_ROTATION");
  assert.strictEqual(cdGate.grossRisk, 600, "Recovered 2-loss cooldown must scale grossRisk to Rs 600");
  const staleSecMarket = {
    "^CNXMETAL": { prevClose: 9000, bars: [{ dateStr: "2026-11-25", h: 9200, l: 8900, c: 9150, v: 5000 }] },
    TATASTEEL: { price: 145, prevClose: 150, bars: [] } // Today constituent is -3.33%, stale index was +1.67%!
  };
  const staleSecRes = engine.computeNineSectorRankings_(staleSecMarket, null, 0.20, decStrong, {}, "2026-11-26");
  const metalEntry = staleSecRes.sectors.find(s => s.id === "METAL");
  assert(metalEntry.chgPct < -3.0, `Stale index date must fall back to today's constituent median (-3.33%), got ${metalEntry.chgPct}`);
  console.log("[PASS] Test 14: Rolling PF 3x throttle, cooldown risk cap & stale sector index fallback verified.");

  // 15. E2 Short parity (no CLV<-0.15 trap) & 15:05 EOD_LADDER preserves state past PARTIAL_T1_BOOKED
  const step1505 = engine.evaluateApexExitStep_(
    Object.assign({}, tkt, { status: "PARTIAL_T1_BOOKED", exitState: "CHANDELIER", stopLoss: 1015, qty: 6 }),
    1025, e1Bars, { l: 1023, h: 1026 }, 3.5, 1010, 2.5, { hhmm: 1505 }, wmT
  );
  assert.strictEqual(step1505.nextState, "EOD_LADDER", "15:05 1m trail must NOT be overwritten by Chandelier");
  assert.strictEqual(step1505.nextSl, 1023);
  console.log("[PASS] Test 15: 15:05 EOD_LADDER state retention on partial runners verified.");

  // 16. parseIstStampEpochSec_ & safeSetCellValue_ boundary safety
  const parsedSec = engine.parseIstStampEpochSec_("2026-11-26 10:15:00");
  assert(parsedSec > 1764000000, "Valid IST timestamp must parse to epoch seconds");
  assert.throws(() => engine.safeSetCellValue_({}, 5, -1, 100), /INVALID_COL_INDEX/);
  console.log("[PASS] Test 16: Timestamp parser & invalid column index guard verified.");

  // 17. v21.2 12-Sector Reclassification, 0.33 Notional Cap, Brent >=+2% Long Ban & Ext-Gated RVOL
  assert.strictEqual(engine.GUARDRAILS.MAX_SINGLE_NOTIONAL_FRAC, 0.33);
  assert.strictEqual(engine.STOCK_METADATA.LT.sec, "CAP_GOODS");
  assert.strictEqual(engine.STOCK_METADATA.HAL.sec, "CAP_GOODS");
  assert.strictEqual(engine.STOCK_METADATA.TRENT.sec, "CONSUMER");
  assert.strictEqual(engine.STOCK_METADATA.INDIGO.sec, "AVIATION");
  const szCap = engine.sizeVolatilityParityEven_(1000, 10, 1050, 5, 100000, false, 3.0, false, "LONG");
  assert(szCap.exposure <= 165000, `0.33x cap must keep single-slot exposure <= 165,000, got ${szCap.exposure}`);
  const indigoBrentBan = engine.evaluatePlaybooksV21_(
    "INDIGO", e1Bars, 995, { dateStr: "2026-11-26", hhmm: 945, totalMinutes: 585 },
    { mDomestic: 0.7, mExternal: 0.2, longMult: 1, shortMult: 0.65, euOpenMin: 810, nqPct: 0.0, brentPct: 2.3 },
    secRes, { regime: "TREND_FULL", grossRisk: 1050, longAllowed: true, shortAllowed: true, niftyChgPct: 0.55 },
    { maxLeverage: 5, riskMult: 1, equity: 100000 }, 3.8, null, null, "NONE",
    { sector: "AVIATION", industry: "AVIATION", mcapCr: 170000, isFno: true }, null
  );
  assert.strictEqual(indigoBrentBan, null, "Brent >= +2.0% must block INDIGO LONG");
  // High RVOL (5.0x) near VWAP (extAtr <= 0.8) must NOT suffer linear chase penalty vs 2.5x!
  const hiRvolBars = buildMock5mSessionBars("2026-11-26", 1000, (i, mins, op) => {
    if (i < 3) return { o: op, h: op + 8, l: op - 4, c: op + 6, v: 120000 };
    if (i < 5) return { o: op + 6, h: op + 10, l: op + 2, c: op + 7, v: 130000 };
    return { o: op + 7, h: op + 15, l: op + 6, c: op + 13, v: 650000 }; // massive RVOL near VWAP
  }, 6);
  const sigHiRv = engine.evaluatePlaybooksV21_(
    "INFY", hiRvolBars, 995, { dateStr: "2026-11-26", hhmm: 945, totalMinutes: 585 },
    { mDomestic: 0.7, mExternal: 0.2, longMult: 1, shortMult: 0.65, euOpenMin: 810, nqPct: 0.9, brentPct: 0 },
    secRes, { regime: "TREND_FULL", grossRisk: 1050, longAllowed: true, shortAllowed: true, niftyChgPct: 0.55 },
    { maxLeverage: 5, riskMult: 1, equity: 100000 }, 3.8, null, { bias: "BULLISH", tier: "TIER_1_EVENT" }, "SENSEX_WEEKLY",
    { sector: "IT", industry: "IT_SERVICES", mcapCr: 750000, isFno: true }, null
  );
  assert(sigHiRv && sigHiRv.qScore >= sigE1.qScore, `Ext-gated RVOL must NOT penalize 5x RVOL near VWAP (${sigHiRv && sigHiRv.qScore} vs ${sigE1.qScore})`);
  console.log("[PASS] Test 17: 12-Sector fix, 0.33 notional cap, Brent >=+2% ban & Ext-gated RVOL verified.");

  // 18. Hot-Open E1_SCALPER_FLUSH_DIP (gapZ up to +1.05 allowed)
  const flushBars = buildMock5mSessionBars("2026-11-26", 1020, (i, mins, op) => {
    if (i === 0) return { o: 1020, h: 1024, l: 1012, c: 1016, v: 180000 }; // gap +2% (Gap_Z ~ 0.67 on 3% ATR)
    return { o: 1014, h: 1021, l: 1010, c: 1020, v: 240000 }; // Dip reclaim above VWAP/OR15L low
  }, 3);
  const sigFlush = engine.evaluatePlaybooksV21_(
    "INFY", flushBars, 1000, { dateStr: "2026-11-26", hhmm: 930, totalMinutes: 570 },
    { mDomestic: 0.7, mExternal: 0.2, longMult: 1, shortMult: 0.65, euOpenMin: 810, nqPct: 0.9, brentPct: 0 },
    secRes, { regime: "TREND_FULL", grossRisk: 1050, longAllowed: true, shortAllowed: true, niftyChgPct: 0.45 },
    { maxLeverage: 5, riskMult: 1, equity: 100000 }, 3.0, null, { bias: "BULLISH", tier: "TIER_1_EVENT" }, "NONE",
    { sector: "IT", industry: "IT_SERVICES", mcapCr: 750000, isFno: true }, null
  );
  assert(sigFlush && sigFlush.playbook === "E1_SCALPER_FLUSH_DIP", `Expected E1_SCALPER_FLUSH_DIP at Gap_Z~0.67, got ${JSON.stringify(sigFlush)}`);
  console.log("[PASS] Test 18: E1_SCALPER_FLUSH_DIP hot-open Gap_Z <= 1.05 verified.");

  // 19. Intrabar 1m Stop Wick Check (SL_HIT_1M_WICK) & Low-Q ABSTAIN 0.5x Size Scaling
  const tkt1m = { direction: "LONG", entryTrigger: 1000, entryPrice: 1000, stopLoss: 988, target1: 1022, qty: 20, status: "ACTIVE_LIVE", exitState: "BREATHE", stageInitTs: 1764130000 };
  const wm1m = { initSl: 988, peakFav: 1006, filledSec: 1764130000, isFno: true };
  const stepWickSl = engine.evaluateApexExitStep_(
    tkt1m, 995, e1Bars, null, 3.5, 998, 0.2, { hhmm: 1015 }, wm1m,
    [{ ts: 1764130060, o: 992, h: 997, l: 987.5, c: 995, v: 5000 }]
  );
  assert.strictEqual(stepWickSl.reason, "SL_HIT_1M_WICK", "1m low breaching SL must trigger SL_HIT_1M_WICK even if CMP recovered");
  const absLowQ = engine.resolveP1Decision_({ qScore: 70.5 }, { ok: false });
  assert.strictEqual(absLowQ.verdict, "ABSTAIN");
  assert.strictEqual(absLowQ.sizeMult, 0.5, "Q < 72 ABSTAIN must scale sizeMult to 0.5");
  const absHiQ = engine.resolveP1Decision_({ qScore: 73.0 }, { ok: false });
  assert.strictEqual(absHiQ.sizeMult, 1.0, "Q >= 72 ABSTAIN keeps full 1.0 sizeMult");
  console.log("[PASS] Test 19: 1m Intrabar Wick SL check & Q-gated ABSTAIN 0.5x/1.0x sizing verified.");

  // 20. Open+Closed MAX_TRADES_PER_DAY counting & Journal Nifty_Chg_% key bind
  const tColMock = engine.bindSchema_("Active_Trade_Tickets", [
    "Trade_ID", "Date_Issued", "Symbol", "Segment_Leverage", "Direction", "Playbook",
    "Entry_Trigger", "Entry_Price", "Live_CMP", "Stop_Loss", "Target_1", "Target_2",
    "Qty", "Total_Exposure", "Cash_Margin", "Status", "Exit_State", "Stage_Init_Ts",
    "Last_Tick_Ts", "Net_Unrealized_MTM", "Setup_Rationale"
  ]);
  const openTk = new Array(21).fill("");
  openTk[tColMock.Trade_ID] = "20261126_TCS_LONG_303"; openTk[tColMock.Date_Issued] = "2026-11-26 11:00:00"; openTk[tColMock.Status] = "ACTIVE_LIVE";
  const dsWithOpen = engine.summarizeDayLedgerStats_([r1, r2, r3], ledCol, "2026-11-26", [openTk], tColMock);
  assert.strictEqual(dsWithOpen.totalEntriesToday, 3, "Must count 2 ledger base IDs + 1 active open ticket = 3");
  const jColMock = engine.bindSchema_("Daily_Session_Journal", [
    "Session_Date", "Regime", "P_Score", "M_Domestic", "M_External", "Nifty_Chg_%", "India_VIX",
    "Trades_Taken", "Vetoes_Count", "Gross_PnL", "Total_Friction", "Net_PnL", "Ending_Equity"
  ]);
  assert.strictEqual(jColMock["Nifty_Chg_%"], 5);
  console.log("[PASS] Test 20: Open+Closed daily trade count & Journal Nifty_Chg_% header bind verified.");

  // 21. Specialist Dossier Prompts (P1_OPENING_SNIPER / P2_INTRADAY_FLOW) & Symbol Anonymization
  const p2Prompt = engine.buildEntryDossierPrompt_("P2_INTRADAY_FLOW", sigE1, trapGate, decStrong, [], {
    timeIst: "2026-11-26 11:15:00", expiryType: "NONE", dayNetInr: 450, openCount: 1, openSectors: "IT", headline: "Order win", p0Bias: "BULLISH"
  });
  assert(p2Prompt.indexOf("P2 Intraday Flow") !== -1 && p2Prompt.indexOf("dVWAP=") !== -1 && p2Prompt.indexOf("ASSET_X") !== -1);
  assert(p2Prompt.indexOf("INFY") === -1 && p2Prompt.indexOf("TCS") === -1);
  console.log("[PASS] Test 21: Specialist Dossier Prompt (P1/P2) & ASSET_X anonymization verified.");

  // 22. numSanitize_ INR currency/percent parsing & parseDashControls_
  assert.strictEqual(engine.numSanitize_("₹1,05,432.50", 0), 105432.5);
  assert.strictEqual(engine.numSanitize_("-₹420.10", 0), -420.1);
  assert.strictEqual(engine.numSanitize_("2.35%", 0), 2.35);
  assert.strictEqual(engine.numSanitize_(null, 99), 99);
  const dcParsed = engine.parseDashControls_(["₹1,00,000", "₹1,08,250.50", "", "", "", "", "", "", "", "AUTO_LIVE", "TWO_WAY_LONG_SHORT", "5X_MAX"]);
  assert.strictEqual(dcParsed.startingCapital, 100000);
  assert.strictEqual(dcParsed.equity, 108250.5);
  console.log("[PASS] Test 22: numSanitize_ formatted INR/% parsing & parseDashControls_ verified.");

  // 23. Official-9 vs Non-Index Basket Qualification (CAP_GOODS/CONSUMER/AVIATION)
  const capFailMarket = {
    LT: { price: 3636, prevClose: 3600, bars: [] }, // +1.0% -> weaker than Official-9 IT(+3.1%) & Bank(+2.5%) & Auto(+1.8%)
    TCS: { price: 4124, prevClose: 4000, bars: [] },
    HDFCBANK: { price: 1742.5, prevClose: 1700, bars: [] },
    MARUTI: { price: 12216, prevClose: 12000, bars: [] },
    "^CNXIT": { prevClose: 40000, bars: [{ dateStr: "2026-11-26", h: 41300, l: 40000, c: 41240, v: 5000 }] },
    "^NSEBANK": { prevClose: 50000, bars: [{ dateStr: "2026-11-26", h: 51300, l: 50000, c: 51250, v: 5000 }] },
    "^CNXAUTO": { prevClose: 22000, bars: [{ dateStr: "2026-11-26", h: 22450, l: 22000, c: 22396, v: 5000 }] }
  };
  const offSec = engine.computeNineSectorRankings_(capFailMarket, null, 0.5, decStrong, {}, "2026-11-26");
  assert(offSec.topLong2.indexOf("CAP_GOODS") === -1, "Weak non-index CAP_GOODS must not displace qualified Official-9 top2");
  console.log("[PASS] Test 23: Official-9 srsCutTop2/3 qualification vs non-index baskets verified.");

  // 24. Contrarian E1_OVERGAP_EXHAUSTION (dedicated Q_Score + F&O wall block) & E3 Gao-Han / Expiry 0.65 coil
  const ogPrevYest = Array.from({ length: 20 }, (_, i) => ({
    ts: 1764042300 + i * 300, dateStr: "2026-11-25", minutesIst: 555 + i * 5,
    o: 1000, h: 1004, l: 996, c: 1000, v: 90000
  }));
  const ogTod = [
    { ts: 1764128700, dateStr: "2026-11-26", minutesIst: 555, o: 1045, h: 1052, l: 1038, c: 1042, v: 260000 },
    { ts: 1764129000, dateStr: "2026-11-26", minutesIst: 560, o: 1042, h: 1048, l: 1037, c: 1040, v: 280000 },
    { ts: 1764129300, dateStr: "2026-11-26", minutesIst: 565, o: 1040, h: 1046, l: 1034, c: 1036, v: 300000 },
    { ts: 1764129600, dateStr: "2026-11-26", minutesIst: 570, o: 1038, h: 1044, l: 1033, c: 1035, v: 310000 }
  ];
  const ogBars = ogPrevYest.concat(ogTod);
  const ogSignal = engine.evaluatePlaybooksV21_(
    "INFY", ogBars, 1000, { dateStr: "2026-11-26", hhmm: 935, totalMinutes: 575 },
    { mDomestic: -0.2, mExternal: -0.2, longMult: 0.7, shortMult: 1.0, euOpenMin: 810, nqPct: -0.5, brentPct: 0.2 },
    secRes, { regime: "SELECTIVE_ROTATION", grossRisk: 950, longAllowed: true, shortAllowed: true, niftyChgPct: 0.25 },
    { maxLeverage: 5, riskMult: 1, equity: 100000 }, 2.2, null, null, "NONE",
    { sector: "IT", industry: "IT_SERVICES", mcapCr: 750000, isFno: true }, null
  );
  assert(ogSignal && ogSignal.playbook === "E1_OVERGAP_EXHAUSTION" && ogSignal.qScore >= 70, `Expected E1_OVERGAP_EXHAUSTION, got ${JSON.stringify(ogSignal)}`);
  const ogWallYest = ogPrevYest.map(b => Object.assign({}, b, { o: 944, h: 948, l: 940, c: 944 })); // +9.6% dayPct F&O cooling wall!
  const ogFnoWall = engine.evaluatePlaybooksV21_(
    "INFY", ogWallYest.concat(ogTod), 944, { dateStr: "2026-11-26", hhmm: 935, totalMinutes: 575 },
    { mDomestic: -0.2, mExternal: -0.2, longMult: 0.7, shortMult: 1.0, euOpenMin: 810, nqPct: -0.5, brentPct: 0.2 },
    secRes, { regime: "SELECTIVE_ROTATION", grossRisk: 950, longAllowed: true, shortAllowed: true, niftyChgPct: 0.25 },
    { maxLeverage: 5, riskMult: 1, equity: 100000 }, 2.2, null, null, "NONE",
    { sector: "IT", industry: "IT_SERVICES", mcapCr: 750000, isFno: true }, null
  );
  assert.strictEqual(ogFnoWall, null, "F&O +9.4..10.2% cooling band short fade must be blocked");
  console.log("[PASS] Test 24: Contrarian E1_OVERGAP_EXHAUSTION & F&O 9.4-10.2% band block verified.");

  // 25. AI_CLAIM_MISMATCH Deterministic OHLCV Claim-Check in resolveP1Decision_
  const cleanSetup = Object.assign({}, sigE1, { qScore: 71.0, upperWickPct: 0.05, isTrendAligned: true, barRngAtr: 1.0, bandDistToWallPct: 6.0, remAtrPct: 2.5 });
  const claimRes = engine.resolveP1Decision_(cleanSetup, { ok: true, data: { regime_clash: true, exhaustion_wick: true, spread_trap: false, p_fail: 0.55, failure_reason: "False claim" } });
  assert.strictEqual(claimRes.verdict, "ALLOW", "Hallucinated flags contradicted by OHLCV must not trigger >=2-flag veto");
  assert(claimRes.flagsStr.includes("AI_CLAIM_MISMATCH"), "Mismatch tag must be appended to Veto_Flags");
  console.log("[PASS] Test 25: AI_CLAIM_MISMATCH deterministic OHLCV verification passed.");

  // 26. Post-Drift SL Anchor Preservation & Re-Sizing in handleP1DecisionCommit_
  const { installMockGasEnv } = require(path.join(__dirname, "mock_gas_env.js"));
  const commitEnv = installMockGasEnv();
  try {
    const tShC = commitEnv.ss.getSheetByName("Active_Trade_Tickets");
    const tColC = engine.bindSchema_("Active_Trade_Tickets", tShC.getRange(4, 1, 1, 21).getValues()[0]);
    const wmC = {};
    const sysC = { usedSymbols: {}, secondBulletUsed: {} };
    const driftSetup = Object.assign({}, sigE1, { signalPx: 1015, entryTrigger: 1015, stopLoss: 1005, target1: 1033.5, qty: 104, riskBudgetInr: 1050, equitySnapshot: 100000, remAtrPct: 2.5, wideThesis: false, isMeanRev: false });
    const didOk = engine.handleP1DecisionCommit_(
      commitEnv.ss,
      { personaId: "P1_OPENING_SNIPER", setup: driftSetup, res: { model: "gemini-4-hydrogen", latencyMs: 180 }, decision: { verdict: "ALLOW", sizeMult: 1.0, pFail: 0.1, flagsStr: "CLEAN", reason: "Good" } },
      { regime: "TREND_FULL" },
      { dateStr: "2026-11-26", isoStamp: "2026-11-26 09:45:00", epochSec: 1764130500, totalMinutes: 585 },
      tShC, tColC, wmC, { INFY: { price: 1017 } }, sysC, 5, commitEnv.props
    );
    assert.strictEqual(didOk, true);
    assert.strictEqual(Number(tShC.getRange("J5").getValue()), 1005, "SL anchor must remain 1005 after drift");
    assert.strictEqual(Number(tShC.getRange("M5").getValue()) < 104, true, "Wider post-drift slDistPost must re-size Qty downward via parity");
    assert.strictEqual(tShC.getRange("P5").getValue(), "ACTIVE_LIVE");
    const badBoundOk = engine.handleP1DecisionCommit_(
      commitEnv.ss,
      { personaId: "P1_OPENING_SNIPER", setup: Object.assign({}, driftSetup, { signalPx: 1013, stopLoss: 1008 }), res: { model: "gemini-4-hydrogen", latencyMs: 120 }, decision: { verdict: "ALLOW", sizeMult: 1.0, pFail: 0.1, flagsStr: "CLEAN", reason: "Good" } },
      { regime: "TREND_FULL" },
      { dateStr: "2026-11-26", isoStamp: "2026-11-26 09:45:00", epochSec: 1764130500, totalMinutes: 585 },
      tShC, tColC, wmC, { INFY: { price: 1011 } }, sysC, 5, commitEnv.props
    );
    assert.strictEqual(badBoundOk, false, "Post-drift SL < 0.80% must abort via POST_SL_BOUNDS");
  } finally {
    commitEnv.restore();
  }
  console.log("[PASS] Test 26: Post-drift SL anchor preservation, parity re-sizing & bounds abort verified.");

  // 27. Dec 4 vs Dec 7 Session Timings, 14:40-15:09 Chandelier, MACRO_EVENT_DAYS & MAX_TRADES_PER_MONTH=45
  assert.strictEqual(engine.getSessionTimings_("2026-12-04").newEntryCutoff, 1435);
  assert.strictEqual(engine.getSessionTimings_("2026-12-04").eod1mTrail, 1505);
  assert.strictEqual(engine.getSessionTimings_("2026-12-07").newEntryCutoff, 1445);
  assert.strictEqual(engine.getSessionTimings_("2026-12-07").eod1mTrail, 1518);
  const chanDec7 = engine.evaluateApexExitStep_(
    Object.assign({}, tkt, { status: "PARTIAL_T1_BOOKED", exitState: "CHANDELIER", stopLoss: 1015, qty: 6 }),
    1025, e1Bars, { l: 1023, h: 1026 }, 3.5, 1010, 2.5, { hhmm: 1505, dateStr: "2026-12-07" }, wmT
  );
  assert.strictEqual(chanDec7.nextState, "CHANDELIER", "Dec 7+ must keep Chandelier at 15:05 before 15:18 eod1mTrail");
  const mpcLockGate = engine.evaluatePredictabilityShield_(
    { dateStr: "2026-12-04", hhmm: 1000, totalMinutes: 600 }, or30SweepUp, or30SweepUp, { price: 15, prevClose: 15 },
    secRes, { netPnl: 0, totalEntriesToday: 0, totalEntriesMonth: 0, openMtm: 0 }, null
  );
  assert.strictEqual(mpcLockGate.regime, "UNPREDICTABLE_CASH_SHIELD", "RBI_MPC day before 10:30 must lock Cash Shield");
  assert.strictEqual(mpcLockGate.eventLockout, true);
  const budget0930Gate = engine.evaluatePredictabilityShield_(
    { dateStr: "2027-02-01", hhmm: 930, totalMinutes: 570 }, or30SweepUp, or30SweepUp, { price: 15, prevClose: 15 },
    secRes, { netPnl: 0, totalEntriesToday: 0, totalEntriesMonth: 0, openMtm: 0 }, null
  );
  assert.strictEqual(budget0930Gate.regime, "UNPREDICTABLE_CASH_SHIELD");
  const mpcAfter1030 = engine.evaluatePredictabilityShield_(
    { dateStr: "2026-12-04", hhmm: 1035, totalMinutes: 635 }, or30SweepUp, or30SweepUp, { price: 15, prevClose: 15 },
    secRes, { netPnl: 0, totalEntriesToday: 0, totalEntriesMonth: 0, openMtm: 0 }, null
  );
  assert.strictEqual(mpcAfter1030.eventLockout, false);
  assert(mpcAfter1030.grossRisk <= 525, "Post-lockout macro event day must scale risk 0.50x");
  const monthRows = Array.from({ length: 45 }, (_, idx) => {
    const rw = new Array(29).fill("");
    rw[ledCol.Trade_ID] = "2026110" + idx + "_INFY_LONG_1"; rw[ledCol.Session_Date] = "2026-11-12"; rw[ledCol.Net_PnL] = 50;
    return rw;
  });
  const dsMonth = engine.summarizeDayLedgerStats_(monthRows, ledCol, "2026-11-26");
  assert.strictEqual(dsMonth.totalEntriesMonth, 45);
  const monthCapGate = engine.evaluatePredictabilityShield_(
    { dateStr: "2026-11-26", totalMinutes: 600 }, or30SweepUp, or30SweepUp, { price: 15, prevClose: 15 },
    secRes, dsMonth, null
  );
  assert.strictEqual(monthCapGate.monthCapReached, true);
  assert.strictEqual(monthCapGate.tradesExhausted, true);
  console.log("[PASS] Test 27: Dec 4/7 CAS timings, Chandelier window, Macro blackout & 45-trade monthly cap verified.");

  // 28. logShadowP3Event_ Crash Guard & Zero Raw INR Price Leakage
  const p3Env = installMockGasEnv({ initialProps: { GEMINI_API_KEYS: "AIzaMockP3Key123456" } });
  try {
    p3Env.setHttpRouter((url, opts) => ({
      code: 200, body: JSON.stringify({ candidates: [{ content: { parts: [{ text: JSON.stringify({ shadow_action: "TIGHTEN_SL", p_fail: 0.62, note: "Trailing stall" }) }] } }] })
    }));
    engine.logShadowP3Event_(p3Env.ss, { dateStr: "2026-11-26", isoStamp: "2026-11-26 10:15:00" }, {
      tObj: { tradeId: "T_INFY_1", symbol: "INFY", direction: "LONG", playbook: "E1_ORB_DRIVE", entryPrice: 1015, stopLoss: 1005, target1: 1033.5 },
      triggerTag: "X1_VOL_DRYUP", curR: 1.45, mfeR: 1.55, maeR: 0.12, rDist: 10, elapsedMin: 30, liveCmp: 1029.5, atr5m: 4.5, vwap: 1018, dayPct: 2.9, prim: prim, secRank: 1, totalSecs: 12, isFno: true
    });
    assert.strictEqual(p3Env.httpLog.length, 1);
    const p3Txt = JSON.parse(p3Env.httpLog[0].payload).contents[0].parts[0].text;
    assert(!p3Txt.includes("Entry=") && !p3Txt.includes("CMP=") && !p3Txt.includes("1029.5"), "P3 prompt must omit raw rupee prices");
    assert(p3Txt.includes("DistToSL_R=") && p3Txt.includes("DistToT1_R="), "P3 prompt must send relative R distances");
    const vShP3 = p3Env.ss.getSheetByName("AI_Veto_Audit_Log");
    assert.strictEqual(vShP3.getLastRow(), 2);
    assert.strictEqual(vShP3.getRange("I2").getValue(), "TIGHTEN_SL");
  } finally {
    p3Env.restore();
  }
  console.log("[PASS] Test 28: Shadow P3 relative prompt, zero leakage & AI_Veto_Audit_Log write verified.");

  // 29. collectTrackedSymbols_ (>40 seeds uncapped) & updateMatrixGrid_ Col M/O:Q/R
  const allSyms = engine.collectTrackedSymbols_(["INFY"], true, [], ["NEWTHESIS"]);
  assert(allSyms.length > 50 && allSyms.includes("NEWTHESIS"), `Expected >50 uncapped tracked symbols, got ${allSyms.length}`);
  const matEnv = installMockGasEnv();
  try {
    engine.updateMatrixGrid_(matEnv.ss, [Object.assign({}, sigE1, { dailyCtxSummary: "20dSMA+,R1=3%" })], secRes, {
      personaId: "P1_OPENING_SNIPER", setup: sigE1, decision: { verdict: "ALLOW", pFail: 0.12, reason: "Clean" }
    });
    const mSh = matEnv.ss.getSheetByName("Opportunity_Rotation_Matrix");
    assert(String(mSh.getRange("M5").getValue()).includes("20dSMA+,R1=3%"), "Col M must include dailyCtxSummary");
    assert(String(mSh.getRange("R5").getValue()).includes("ALLOW"), "Col R must store AI Pre-Mortem note");
  } finally {
    matEnv.restore();
  }
  console.log("[PASS] Test 29: Uncapped seed universe & Matrix Col M/O:Q/R wiring verified.");

  // 30. Full-Session Deterministic Mock Replay (08:45 -> 09:13 -> 09:16 -> 09:45 -> 10:15 -> 10:16 -> 13:25 -> 15:07 -> 15:35)
  const { runFullSessionReplay } = require(path.join(__dirname, "full_session_replay.js"));
  const replaySummary = runFullSessionReplay(engine);
  console.log("[PASS] Test 30: Full-Session Mock Replay passed:", JSON.stringify(replaySummary));

  // 31. [CRITICAL-1] Sheets Numeric Date Serials in ymd_(), normalizeIstStampStr_(), parseIstStampEpochSec_() & summarizeDayLedgerStats_()
  assert.strictEqual(engine.ymd_(46352), "2026-11-26");
  assert.strictEqual(engine.ymd_("46352"), "2026-11-26");
  const serialTs = 46352 + (9 * 3600 + 45 * 60 + 10) / 86400; // 2026-11-26 09:45:10 IST
  assert.strictEqual(engine.normalizeIstStampStr_(serialTs), "2026-11-26 09:45:10");
  assert.strictEqual(engine.parseIstStampEpochSec_(serialTs), Math.floor(Date.parse("2026-11-26T09:45:10+05:30") / 1000));
  const serialLedRow = new Array(29).fill("");
  serialLedRow[ledCol.Trade_ID] = "20261126_INFY_LONG_999_FINAL";
  serialLedRow[ledCol.Session_Date] = 46352;
  serialLedRow[ledCol.Net_PnL] = -1500;
  const serialOpenTk = new Array(21).fill("");
  serialOpenTk[tColMock.Trade_ID] = "20261126_TCS_LONG_888";
  serialOpenTk[tColMock.Date_Issued] = serialTs;
  serialOpenTk[tColMock.Status] = "ACTIVE_LIVE";
  const dsSerial = engine.summarizeDayLedgerStats_([serialLedRow], ledCol, "2026-11-26", [serialOpenTk], tColMock);
  assert.strictEqual(dsSerial.totalEntriesToday, 2);
  assert.strictEqual(dsSerial.totalEntriesMonth, 2);
  assert.strictEqual(dsSerial.netPnl, -1500);
  console.log("[PASS] Test 31: Sheets Date serial decoding in ymd_, parseIstStampEpochSec_, & ledger stats verified.");

  // 32. [CRITICAL-2 & HIGH-2] Multi-day 09:13 pre-open prevClose & retryable P0B on Gemini failure
  const p0bRetryEnv = installMockGasEnv({ initialProps: { GEMINI_API_KEYS: "AIzaMockRetryKey1234" } });
  try {
    p0bRetryEnv.setHttpRouter(url => {
      if (url.includes("news.google.com/rss")) return { code: 200, body: "<rss><channel><item><title>Infosys major deal</title></item></channel></rss>" };
      if (url.includes("generativelanguage")) return { code: 503, body: "{}" };
      if (url.includes("finance.yahoo.com")) {
        const y0 = { ts: Math.floor(Date.parse("2026-11-24T15:25:00+05:30") / 1000), o: 950, h: 955, l: 945, c: 950, v: 100000 };
        const y1 = { ts: Math.floor(Date.parse("2026-11-25T15:25:00+05:30") / 1000), o: 998, h: 1002, l: 995, c: 1000, v: 100000 };
        return {
          code: 200,
          body: JSON.stringify({
            chart: { result: [{ meta: { chartPreviousClose: 920, regularMarketPrice: 1005 }, timestamp: [y0.ts, y1.ts], indicators: { quote: [{ open: [y0.o, y1.o], high: [y0.h, y1.h], low: [y0.l, y1.l], close: [y0.c, y1.c], volume: [y0.v, y1.v] }] } }] }
          })
        };
      }
      return { code: 200, body: "{}" };
    });
    const clk0913 = engine.getIstClock_(new Date("2026-11-26T09:13:10+05:30"));
    const yfPack = engine.batchFetchYahoo5m5d_(["INFY"], [], p0bRetryEnv.cache, p0bRetryEnv.ss, clk0913);
    assert.strictEqual(yfPack.data.INFY.prevClose, 1000, "09:13 multi-day Yahoo fetch must use yesterday 2026-11-25 close (1000), not 2026-11-24 (950)");
    const p0Out = engine.runP0BPreMarketThesis_(p0bRetryEnv.ss, engine.getIstClock_(new Date("2026-11-26T08:45:10+05:30")), p0bRetryEnv.cache, p0bRetryEnv.props);
    assert.strictEqual(p0Out.ok, false, "P0B must return ok=false when Gemini fails even if RSS headlines exist");
  } finally {
    p0bRetryEnv.restore();
  }
  console.log("[PASS] Test 32: Pre-09:20 yesterday prevClose accuracy & P0B retryability on Gemini failure verified.");

  // 33. [HIGH-3] runEodAuditWorkflow_ TIGHTEN_SL clamp & PARTIAL_T1_BOOKED past-T1 P3 counterfactual
  const eodP3Env = installMockGasEnv();
  try {
    const vetoShE = eodP3Env.ss.getSheetByName("AI_Veto_Audit_Log");
    // Open runner already past T1=1020 at 1030, sl tightened to 1028 (0.19% from sigPx), drops to 1027 -> stopped before closing at 1029
    vetoShE.appendRow([
      "2026-11-26", "2026-11-26 14:15:00", "P3_EXIT_MANAGER", "SH_T1_X4", "INFY",
      "LONG_E1_ORB_DRIVE|X4_ATR_SATURATION", 2.5, "SHADOW_30", "TIGHTEN_SL", "X4_ATR_SATURATION", 0.6,
      "gemini-3.6-flash", 120, 1030, 1000, 1028, 1020, 0, 0, 0, "0 / 0"
    ]);
    const clkEod = engine.getIstClock_(new Date("2026-11-26T15:35:00+05:30"));
    const mdEod = {
      "^NSEI": { price: 25900, prevClose: 25800, bars: [], closed5m: [] },
      INFY: {
        price: 1024, prevClose: 1000,
        closed5m: [
          { ts: Math.floor(Date.parse("2026-11-26T14:20:00+05:30") / 1000), dateStr: "2026-11-26", o: 1029, h: 1031, l: 1027, c: 1027.5, v: 50000 },
          { ts: Math.floor(Date.parse("2026-11-26T14:25:00+05:30") / 1000), dateStr: "2026-11-26", o: 1027.5, h: 1028, l: 1023, c: 1024, v: 60000 }
        ]
      }
    };
    const okAudit = engine.runEodAuditWorkflow_(eodP3Env.ss, clkEod, mdEod);
    assert.strictEqual(okAudit, true);
    const cfPnlVal = Number(vetoShE.getRange("S2").getValue());
    assert(cfPnlVal < 0, `Past-T1 P3 runner dropping 1030->1028 stop must log negative hold CF, not snap back to passed T1=1020 (${cfPnlVal})`);
    const p3D = Number(vetoShE.getRange("T2").getValue());
    assert.strictEqual(p3D, 0, "Clamped TIGHTEN_SL (0.19% gap <= 0.4%) must never loosen SL beyond 1028 -> delta=0");
  } finally {
    eodP3Env.restore();
  }
  console.log("[PASS] Test 33: EOD P3 TIGHTEN_SL clamp & PARTIAL_T1_BOOKED counterfactual non-snapback verified.");

  // 34. [MEDIUM-3] resolveP1Decision_ null barRngAtr & non-numeric p_fail safety
  const nullRngRes = engine.resolveP1Decision_(
    { qScore: 71.0, direction: "LONG", upperWickPct: 0.25, isTrendAligned: false, barRngAtr: null, bandDistToWallPct: 8.0, remAtrPct: 3.0 },
    { ok: true, data: { regime_clash: false, exhaustion_wick: false, spread_trap: true, p_fail: "NOT_A_NUM", failure_reason: "Spread" } }
  );
  assert.strictEqual(Number.isNaN(nullRngRes.pFail), false, "Non-numeric p_fail must sanitize to 0, never NaN");
  assert(!nullRngRes.flagsStr.includes("AI_CLAIM_MISMATCH"), "null barRngAtr must not falsify spread_trap mismatch");
  console.log("[PASS] Test 34: Null barRngAtr & non-numeric p_fail sanitization verified.");

  // 35. [v21.3.1 Hotfixes] Stale p0State.date guard, P3 on UPDATE_TRAIL w/ >30 ledger rows, P3 real Exit_Qty + -299 boundary, Valid_Till_IST cutoff
  assert.strictEqual(engine.ENGINE_VERSION, "v22.0-QUANTUM-APEX");
  // (a) Stale yesterday p0State ignored -> no -10 avoid_sectors penalty and no 0.75x eu_spillover_risk scaling
  const freshP0Sig = engine.evaluatePlaybooksV21_(
    "INFY", e1Bars, 995, { dateStr: "2026-11-26", hhmm: 945, totalMinutes: 585 },
    { mDomestic: 0.7, mExternal: 0.2, longMult: 1, shortMult: 0.65, euOpenMin: 810, nqPct: 0.9, brentPct: 0 },
    secRes, { regime: "TREND_FULL", grossRisk: 1050, longAllowed: true, shortAllowed: true, niftyChgPct: 0.55 },
    { maxLeverage: 5, riskMult: 1, equity: 100000 }, 3.8, null, null, "SENSEX_WEEKLY",
    { sector: "IT", industry: "IT_SERVICES", mcapCr: 750000, isFno: true },
    { directionBias: "TWO_WAY_LONG_SHORT", p0State: { date: "2026-11-25", avoid_sectors: ["IT"], eu_spillover_risk: "HIGH" } }
  );
  assert(freshP0Sig && freshP0Sig.riskBudgetInr === 1050 && freshP0Sig.qScore === sigE1.qScore, "Stale yesterday p0State must be completely ignored");

  // (b) Shadow P3 fires on UPDATE_TRAIL under SHADOW_ONLY even with >= 30 closed ledger rows
  const { buildYahooChartJson } = require(path.join(__dirname, "mock_gas_env.js"));
  const p3TrailEnv = installMockGasEnv({ initialProps: { GEMINI_API_KEYS: "AIzaMockP3Trail1234" } });
  try {
    const ledP3 = p3TrailEnv.ss.getSheetByName("Audited_Ledger_and_Friction");
    for (let k = 0; k < 31; k++) {
      const rw = new Array(29).fill("");
      rw[ledCol.Trade_ID] = "HIST_" + k; rw[ledCol.Session_Date] = "2026-11-20"; rw[ledCol.Net_PnL] = 100;
      ledP3.appendRow(rw);
    }
    const tkP3 = p3TrailEnv.ss.getSheetByName("Active_Trade_Tickets");
    tkP3.appendRow([
      "20261126_INFY_LONG_777", "2026-11-26 09:45:00", "INFY", "MIS_5X", "LONG", "E1_ORB_DRIVE",
      1000, 1000, 1017, 990, 1020, 1030, 20, 20000, 4000, "ACTIVE_LIVE", "BREATHE", 1795666500, 1795666500, 300, "Test"
    ]);
    p3TrailEnv.props.setProperty(engine.PROP_KEYS.ACTIVE_WM, JSON.stringify({
      "20261126_INFY_LONG_777": { initSl: 990, peakFav: 1018, peakAdv: 998, filledSec: 1795666500, slUpdatedSec: 1795666500, isFno: true, leverage: 5, shadowTriggers: {} }
    }));
    p3TrailEnv.props.setProperty(engine.PROP_KEYS.SYS_STATE, JSON.stringify({
      date: "2026-11-26", w0845: true, w0913: true, w0916: true, w1235: true, openCount: 1, usedSymbols: { INFY: 1 }, secondBulletUsed: {}, cooldownMap: {}
    }));
    const t0915 = Math.floor(Date.parse("2026-11-26T09:15:00+05:30") / 1000);
    const barTrail = [
      { ts: t0915, o: 1000, h: 1004, l: 998, c: 1002, v: 100000 },
      { ts: Math.floor(Date.parse("2026-11-26T10:15:00+05:30") / 1000), o: 1015, h: 1018, l: 1013, c: 1017, v: 100000 }
    ];
    p3TrailEnv.setHttpRouter(url => {
      if (url.includes("generativelanguage")) {
        return { code: 200, body: JSON.stringify({ candidates: [{ content: { parts: [{ text: JSON.stringify({ shadow_action: "HOLD", p_fail: 0.25, note: "Trailing healthy" }) }] } }] }) };
      }
      if (url.includes("finance.yahoo.com")) {
        return { code: 200, body: buildYahooChartJson(1000, barTrail, 1017) };
      }
      return { code: 200, body: "{}" };
    });
    const REAL_NOW_35 = Date.now;
    const ms1021 = Date.parse("2026-11-26T10:21:00+05:30");
    try {
      Date.now = () => ms1021;
      engine.masterHeartbeat1m_(false, false, { nowDate: new Date(ms1021) });
    } finally {
      Date.now = REAL_NOW_35;
    }
    const vTrail = p3TrailEnv.ss.getSheetByName("AI_Veto_Audit_Log");
    assert(vTrail.getLastRow() >= 2 && vTrail.getRange("C2").getValue() === "P3_EXIT_MANAGER", "Shadow P3 must fire on UPDATE_TRAIL under SHADOW_ONLY even with >30 ledger rows");
  } finally {
    p3TrailEnv.restore();
  }

  // (c) runEodAuditWorkflow_ uses real matched Exit_Qty (40) even with tight <0.80% SL + -299 veto bar boundary
  const eodQtyEnv = installMockGasEnv();
  try {
    const lQ = eodQtyEnv.ss.getSheetByName("Audited_Ledger_and_Friction");
    const lrQ = new Array(29).fill("");
    lrQ[ledCol.Trade_ID] = "20261126_TCS_LONG_555_FINAL"; lrQ[ledCol.Date_Issued] = "2026-11-26 10:00:00";
    lrQ[ledCol.Date_Exited] = "2026-11-26 11:00:00"; lrQ[ledCol.Session_Date] = "2026-11-26";
    lrQ[ledCol.Symbol] = "TCS"; lrQ[ledCol.Direction] = "LONG"; lrQ[ledCol.Exit_Qty] = 40; lrQ[ledCol.Net_PnL] = -180;
    lQ.appendRow(lrQ);
    const vQ = eodQtyEnv.ss.getSheetByName("AI_Veto_Audit_Log");
    // SigPx=1000, tight <0.80% SL=996 (fails sizeVolatilityParityEven_ -> cf.qty falls back to 10!), closed @ 995 (-5/sh) => real 40 shares saves +200 (not +50!)
    vQ.appendRow([
      "2026-11-26", "2026-11-26 10:15:00", "P3_EXIT_MANAGER", "SH_20261126_TCS_LONG_555_X5", "TCS",
      "LONG_E1_ORB_DRIVE|X5_THESIS_BROKEN", -0.5, "SHADOW_30", "EXIT_THESIS_BROKEN", "X5_THESIS_BROKEN", 0.7,
      "gemini-3.6-flash", 100, 1000, 1000, 996, 1020, 0, 0, 0, "0 / 0"
    ]);
    const clkQ = engine.getIstClock_(new Date("2026-11-26T15:35:00+05:30"));
    const mdQ = {
      "^NSEI": { price: 25900, prevClose: 25800, bars: [], closed5m: [] },
      TCS: {
        price: 995, prevClose: 1000,
        closed5m: [
          // Exact 10:10:00 bar (ts = vetoEpoch - 300): hits SL 996 earlier, MUST be excluded by >= vetoEpoch - 299!
          { ts: Math.floor(Date.parse("2026-11-26T10:10:00+05:30") / 1000), dateStr: "2026-11-26", o: 1001, h: 1002, l: 990, c: 1000, v: 50000 },
          // Post-veto 10:15:00 bar drops to 994 (EOD c=995) -> holdPx=996, remMove=(996-1000)*40=-160 => p3Delta=+160!
          { ts: Math.floor(Date.parse("2026-11-26T10:15:00+05:30") / 1000), dateStr: "2026-11-26", o: 1000, h: 1000, l: 994, c: 995, v: 50000 }
        ]
      }
    };
    engine.runEodAuditWorkflow_(eodQtyEnv.ss, clkQ, mdQ);
    assert.strictEqual(Number(vQ.getRange("T2").getValue()), 160, "P3 delta must use matched trade qty=40 (+160), not fallback qty=10 (+40)");
  } finally {
    eodQtyEnv.restore();
  }

  // (d) Valid_Till_IST manual override expiration
  const tillEnv = installMockGasEnv();
  try {
    const thT = tillEnv.ss.getSheetByName("Pre_Market_Thesis");
    thT.getRange("A4:E6").setValues([
      ["INFY", "BULLISH", "11:30", "Morning only", "2026-11-26"],
      ["TCS", "BULLISH", "+2.0%", "Non-time text", "2026-11-26"],
      ["SBIN", "BEARISH", "", "All day blank", "2026-11-26"]
    ]);
    const c1130 = engine.loadActiveThesisCards_(tillEnv.ss, engine.getIstClock_(new Date("2026-11-26T11:30:00+05:30")), null, tillEnv.props);
    assert(c1130.INFY && c1130.TCS && c1130.SBIN, "At 11:30, Valid_Till_IST=11:30 must still be active");
    const c1135 = engine.loadActiveThesisCards_(tillEnv.ss, engine.getIstClock_(new Date("2026-11-26T11:35:00+05:30")), null, tillEnv.props);
    assert(!c1135.INFY && c1135.TCS && c1135.SBIN, "At 11:35, Valid_Till_IST=11:30 must expire while blank/non-time stay active");
  } finally {
    tillEnv.restore();
  }
  console.log("[PASS] Test 35: v21.3.1 Hotfixes (stale p0State, P3 UPDATE_TRAIL, real P3 Qty/-299 boundary, Valid_Till_IST) verified.");

  // 36. [v21.3.1 Delta] Cold-start empty-property smoke test + onEdit ticker overwrite + null wm + yesterday RPD + dual-host ATR
  const coldEnv = installMockGasEnv({
    initialProps: {
      GEMINI_API_KEYS: "AIzaColdKey123",
      V21_SYS_STATE: "{}",
      V21_ACTIVE_WM: "{}",
      V21_AI_RPD_STATE: "{}",
      V21_UI_CMD_QUEUE: "[]",
      V21_THESIS_STATE: "{}"
    }
  });
  try {
    // (a) pruneLegacyScriptProperties sets clean V21_AI_RPD_STATE schema
    coldEnv.props.deleteProperty("V21_AI_RPD_STATE");
    engine.pruneLegacyScriptProperties();
    const prunedRpd = JSON.parse(coldEnv.props.getProperty("V21_AI_RPD_STATE"));
    assert.deepStrictEqual(prunedRpd, { date: "", counts: {} });

    // (b) inspectApiKeyPoolHealth with "{}" V21_AI_RPD_STATE and yesterday RPD never throws
    coldEnv.props.setProperty("V21_AI_RPD_STATE", "{}");
    coldEnv.setHttpRouter(() => ({ code: 200, body: "{}" }));
    assert.strictEqual(engine.inspectApiKeyPoolHealth(), "Keys(1): K1=HTTP200(0/0)");
    coldEnv.setHttpRouter(() => { throw new Error("SocketTimeoutMock"); });
    const errHealth = engine.inspectApiKeyPoolHealth();
    assert(errHealth.includes("K1=ERR(SocketTimeoutMock)"), `Expected detailed error message, got ${errHealth}`);

    // (b2) Partial V21_SYS_STATE hydration (missing usedSymbols/secondBulletUsed/cooldownMap) in masterHeartbeat1m_
    coldEnv.props.setProperty(engine.PROP_KEYS.SYS_STATE, JSON.stringify({ date: engine.getIstClock_().dateStr }));
    coldEnv.setHttpRouter(() => ({ code: 200, body: "{}" }));
    engine.masterHeartbeat1m_(true, false, { nowDate: new Date(Date.parse(engine.getIstClock_().dateStr + "T11:00:00+05:30")) });
    const hydratedSys = JSON.parse(coldEnv.props.getProperty(engine.PROP_KEYS.SYS_STATE));
    assert(hydratedSys.usedSymbols && hydratedSys.secondBulletUsed && hydratedSys.cooldownMap, "Partial SYS_STATE must hydrate nested maps");

    // (c) logAiTelemetry_ ignores yesterday RPD counts
    const todayClk = engine.getIstClock_();
    coldEnv.props.setProperty("V21_AI_RPD_STATE", JSON.stringify({ date: "1999-01-01", counts: { "k0_gemini-3.6-flash": 17 } }));
    engine.logAiTelemetry_(coldEnv.ss, coldEnv.props, todayClk, "TEST_SRC", "gemini-3.6-flash", "TREND_FULL", "Clean");
    assert.strictEqual(coldEnv.ss.getSheetByName("Portfolio_Dashboard").getRange("D25").getValue(), "0 RPD");

    // (d) onEdit overwrite on A4 with yesterday E4 must force today's date
    const thCold = coldEnv.ss.getSheetByName("Pre_Market_Thesis");
    thCold.getRange("A4:E4").setValues([["TCS", "BULLISH", "", "Old note", "1999-01-01"]]);
    engine.onEdit({
      range: {
        getSheet: () => thCold,
        getRow: () => 4,
        getColumn: () => 1
      }
    });
    assert.strictEqual(thCold.getRange("E4").getValue(), todayClk.dateStr, "Overwriting A4 must update yesterday E4 to today");

    // (e) appendLedgerRowIdempotent_ with wm = null commits cleanly without TypeError
    const ledCold = coldEnv.ss.getSheetByName("Audited_Ledger_and_Friction");
    const ledResNullWm = engine.appendLedgerRowIdempotent_(
      ledCold, ledCol, "20261126_INFY_LONG_NULLWM_FINAL",
      { symbol: "INFY", direction: "LONG", playbook: "E1_ORB_DRIVE", entryPrice: 1000, stopLoss: 990, dateIssued: todayClk.isoStamp },
      10, 1015, "MANUAL_UI_FLATTEN", todayClk, "TREND_FULL", null
    );
    assert(ledResNullWm.gross === 150 && Number.isFinite(ledResNullWm.net));

    // (f) fetchDailyAtrPctMap_ uses query2 when YAHOO_Q1 circuit breaker is open
    coldEnv.cache.put("CB::YAHOO_Q1", JSON.stringify({ fails: 3, openUntilMs: Date.now() + 60000 }), 120);
    const atrHttpBefore = coldEnv.httpLog.length;
    coldEnv.setHttpRouter(() => ({ code: 200, body: "{}" }));
    engine.fetchDailyAtrPctMap_(["INFY"], {}, coldEnv.cache, { n: 0 }, false);
    const atrReq = coldEnv.httpLog.slice(atrHttpBefore)[0];
    assert(atrReq && atrReq.url.includes("query2.finance.yahoo.com"), "fetchDailyAtrPctMap_ must failover to query2 when YAHOO_Q1 CB is open");
  } finally {
    coldEnv.restore();
  }
  console.log("[PASS] Test 36: Cold-start empty props, inspectApiKeyPoolHealth, onEdit A4 overwrite, null wm & dual-host ATR verified.");

  // 37. Timeout-Proof NSE Circuit Breakers, Parallel FII/Yahoo Retry & HB_IN_FLIGHT Overlap Guard
  const toEnv = installMockGasEnv({
    initialProps: {
      V21_SYS_STATE: JSON.stringify({ date: engine.getIstClock_().dateStr })
    }
  });
  try {
    toEnv.setHttpRouter(url => {
      if (url.includes("nseindia.com")) return { code: 403, body: "Access Denied" };
      if (url.includes("query1.finance.yahoo.com")) return { code: 429, body: "{}" };
      if (url.includes("query2.finance.yahoo.com")) {
        return {
          code: 200,
          body: JSON.stringify({ chart: { result: [{ meta: { previousClose: 1000, regularMarketPrice: 1010 }, timestamp: [1764128700], indicators: { quote: [{ open: [1000], high: [1012], low: [999], close: [1010], volume: [100000] }] } }] } })
        };
      }
      return { code: 200, body: "{}" };
    });
    const fiiRes = engine.fetchNseFiiParticipantOi_(toEnv.cache, toEnv.ss);
    assert.strictEqual(fiiRes.source, "DEFAULT_0");
    assert(toEnv.cache.get("CB::NSE_API") && toEnv.cache.get("CB::NSE_ARCHIVE"), "403 NSE failures must trip NSE_API & NSE_ARCHIVE circuit breakers");
    const httpAfterFirst = toEnv.httpLog.length;
    engine.fetchNseFoBanSet_(toEnv.cache);
    engine.fetchNseFiiParticipantOi_(toEnv.cache, toEnv.ss);
    assert.strictEqual(toEnv.httpLog.length, httpAfterFirst, "Subsequent calls must skip NSE HTTP completely while circuit/cache is active");

    // Parallel Yahoo query2 fallback + YAHOO_Q1 circuit breaker
    const yfFallback = engine.batchFetchYahoo5m5d_(["INFY", "TCS"], [], toEnv.cache, toEnv.ss);
    assert(yfFallback.data.INFY.price === 1010 && yfFallback.data.TCS.price === 1010, "Parallel fetchAll query2 fallback must recover all symbols");
    assert(toEnv.cache.get("CB::YAHOO_Q1"), "50%+ query1 failures must open YAHOO_Q1 circuit");

    // HB_IN_FLIGHT prevents overlapping non-manual 1m triggers from pileup
    toEnv.cache.put("HB_IN_FLIGHT", String(Date.now()), 150);
    const httpPreLock = toEnv.httpLog.length;
    engine.masterHeartbeat1m_(false, false, { nowDate: new Date("2026-11-27T10:25:00+05:30") });
    assert.strictEqual(toEnv.httpLog.length, httpPreLock, "Active HB_IN_FLIGHT must skip overlapping auto trigger in <5ms");
  } finally {
    toEnv.restore();
  }
  console.log("[PASS] Test 37: NSE circuit breakers, parallel Yahoo query2 fallback & HB_IN_FLIGHT overlap guard verified.");

  // 38. v21.3.2 Audit Hardening: safeJsonParse_("null"), AUTO_HOLIDAY_ latch, Google Finance DOM fallback, RSS &amp;/TCS, & stale LAST_GATE_STATE date guard
  assert.deepStrictEqual(engine.safeJsonParse_("null", []), [], "safeJsonParse_('null', []) must return fallback []");
  const hEnv = installMockGasEnv({
    initialProps: { V21_SYS_STATE: JSON.stringify({ date: "2026-11-10" }) }
  });
  try {
    // (a) Scheduled NSE holiday (2026-11-10 Diwali) sleeps with 0 HTTP fetches
    engine.masterHeartbeat1m_(false, false, { nowDate: new Date("2026-11-10T10:00:00+05:30") });
    assert.strictEqual(hEnv.httpLog.length, 0, "Scheduled NSE holiday must exit before any UrlFetchApp call");

    // (b) RSS 503 does not poison NEWS_ITEMS_18H cache; RSS 200 decodes &amp; for M&M and matches TCS
    let rssCode = 503;
    hEnv.setHttpRouter(url => {
      if (url.includes("news.google.com")) {
        if (rssCode !== 200) return { code: rssCode, body: "" };
        return { code: 200, body: "<rss><channel><item><title>M&amp;M SUV order wins + TCS deal</title></item></channel></rss>" };
      }
      if (url.includes("google.com/finance/quote/SBIN:NSE")) {
        return { code: 200, body: '<div data-last-price="815.50" data-previous-close="805.00"></div>' };
      }
      if (url.includes("finance.yahoo.com")) return { code: 404, body: "{}" };
      return { code: 200, body: "{}" };
    });
    const newsFail = engine.fetchNewsFeedItems_(["M&M", "TCS"], hEnv.cache);
    assert.strictEqual(newsFail.catalysts.length, 0);
    assert.strictEqual(hEnv.cache.get("NEWS_ITEMS_18H"), null, "HTTP 503 must not cache NEWS_ITEMS_18H");
    rssCode = 200;
    const newsOk = engine.fetchNewsFeedItems_(["M&M", "TCS"], hEnv.cache);
    assert.strictEqual(newsOk.catalysts.length, 2, "Decoded &amp; must match M&M and TCS alias");

    // (c) Google Finance DOM rescues active ticket live price when Yahoo fails
    const gfPack = engine.batchFetchYahoo5m5d_(["SBIN"], ["SBIN"], hEnv.cache, hEnv.ss);
    assert(gfPack.data.SBIN && gfPack.data.SBIN.price === 815.5 && gfPack.data.SBIN.prevClose === 805, "Google Finance DOM must rescue missing active ticket");

    // (d) Stale yesterday LAST_GATE_STATE does not block today's TREND_FULL upgrade via consecUp hysteresis
    const trendBars2 = {
      prevClose: 25800,
      bars: Array.from({ length: 16 }, (_, i) => ({
        dateStr: "2026-11-27", minutesIst: 555 + i * 5,
        o: 25820 + i * 15, h: 25840 + i * 15, l: 25815 + i * 15, c: 25835 + i * 15, v: 10000
      }))
    };
    const secToday = engine.computeNineSectorRankings_(
      { "^CNXIT": { prevClose: 40000, bars: [{ dateStr: "2026-11-27", h: 40800, l: 40000, c: 40750, v: 5000 }] }, "^CNXMETAL": { prevClose: 9000, bars: [{ dateStr: "2026-11-27", h: 9010, l: 8800, c: 8810, v: 5000 }] } },
      null, 0.70, { brentPct: 0 }, {}, "2026-11-27"
    );
    const gateToday = engine.evaluatePredictabilityShield_(
      { dateStr: "2026-11-27", totalMinutes: 615 }, trendBars2, trendBars2, { price: 14.5, prevClose: 15.0 }, secToday, { netPnl: 0, openMtm: 0 },
      { date: "2026-11-26", regime: "UNPREDICTABLE_CASH_SHIELD", consecUp: 0 }
    );
    assert.strictEqual(gateToday.regime, "SELECTIVE_ROTATION", "Yesterday UNPREDICTABLE_CASH_SHIELD must not lock today into UNPREDICTABLE_CASH_SHIELD");
    assert.strictEqual(gateToday.coreSlots, 2);
    assert.strictEqual(gateToday.date, "2026-11-27");
  } finally {
    hEnv.restore();
  }
  console.log("[PASS] Test 38: v21.3.2 Audit Hardening (Holiday latch, GF DOM rescue, safeJsonParse null, RSS &amp;/TCS, stale gate guard) verified.");

  // TEST 39: Step 0 v22.0 Urgent Hotfixes (Exact Worked Friction Rs200.62, 3-Regime 2026 Calendar, 13:30 IST PT Quota Day Reset)
  const fricWorked = engine.calculateZerodhaMisFriction_("LONG", 400, 1000, 1100, false, 1);
  assert.strictEqual(fricWorked.buyTurnover, 400000);
  assert.strictEqual(fricWorked.sellTurnover, 440000);
  assert.strictEqual(fricWorked.brokerage, 40);
  assert.strictEqual(fricWorked.stt, 110);
  assert.strictEqual(fricWorked.txnCharges, 25.79);
  assert.strictEqual(fricWorked.sebiCharges, 0.84);
  assert.strictEqual(fricWorked.stampDuty, 12);
  assert.strictEqual(fricWorked.gst, 11.99);
  assert.strictEqual(fricWorked.statutory, 200.62);
  assert.strictEqual(fricWorked.total, 200.62);

  const reg1 = engine.getSessionTimings_("2026-07-31");
  const reg2 = engine.getSessionTimings_("2026-11-27");
  const reg3 = engine.getSessionTimings_("2026-12-07");
  assert.strictEqual(reg1.regime, 1);
  assert.strictEqual(reg1.eodMlimit, 1520);
  assert.strictEqual(reg2.regime, 2);
  assert.strictEqual(reg2.eodMlimit, 1507);
  assert.strictEqual(reg2.eodAudit, 1535);
  assert.strictEqual(reg3.regime, 3);
  assert.strictEqual(reg3.eodMlimit, 1520);
  assert.strictEqual(reg3.eodAudit, 1546);

  // Midnight Pacific reset: 13:29 IST (PST) is still prior PT date, 13:31 IST flips to new PT date
  const ptBeforeReset = engine.getGeminiQuotaDayKey_(new Date("2026-11-28T13:29:00+05:30"));
  const ptAfterReset = engine.getGeminiQuotaDayKey_(new Date("2026-11-28T13:31:00+05:30"));
  assert.strictEqual(ptBeforeReset, "2026-11-27");
  assert.strictEqual(ptAfterReset, "2026-11-28");

  // Summer PDT reset: 12:29 IST flips at 12:31 IST (midnight PDT)
  const pdtBeforeReset = engine.getGeminiQuotaDayKey_(new Date("2026-07-15T12:29:00+05:30"));
  const pdtAfterReset = engine.getGeminiQuotaDayKey_(new Date("2026-07-15T12:31:00+05:30"));
  assert.strictEqual(pdtBeforeReset, "2026-07-14");
  assert.strictEqual(pdtAfterReset, "2026-07-15");
  console.log("[PASS] Test 39: Step 0 v22.0 Hotfixes (Worked Friction Rs200.62, 3-Regime 2026 Clock, PT RPD Reset) verified.");

  // TEST 40: Option 1 GitHub Actions Dispatch & Private Repo Pull -> Tabular Quant_Daily_Cache Sheet
  const ghEnv = installMockGasEnv({
    initialProps: {
      GEMINI_API_KEYS: "AIzaKeyA",
      GITHUB_PAT: "github_pat_mock_token",
      GITHUB_REPO: "Blank-scape/nse-intraday-5x-sim",
      V21_SYS_STATE: JSON.stringify({ date: "2026-11-27" }),
      V21_ACTIVE_WM: "{}",
      V21_AI_RPD_STATE: '{"date":"","counts":{}}',
      V21_UI_CMD_QUEUE: "[]",
      V21_THESIS_STATE: "{}"
    }
  });
  try {
    // 1. pruneLegacyScriptProperties preserves GITHUB_PAT and GITHUB_REPO
    engine.pruneLegacyScriptProperties();
    assert.strictEqual(ghEnv.props.getProperty("GITHUB_PAT"), "github_pat_mock_token");
    assert.strictEqual(ghEnv.props.getProperty("GITHUB_REPO"), "Blank-scape/nse-intraday-5x-sim");

    // 2. Dispatch + Pull flow verified via mocked GitHub REST endpoints
    const ghCalls = [];
    const sampleCache = {
      schema_version: "v22.0",
      as_of_date: "2026-11-27",
      bhav_date: "2026-11-26",
      generated_ist: "2026-11-27 08:15:12",
      mode: "premarket",
      fo_ban: ["APLAPOLLO"],
      model_params: {
        l2_logistic: { weights: [0.1, -0.2, 0.05, 0.3, 0.15], intercept: -0.05, means: [1, 1, 1, 0, 0], stds: [1, 1, 1, 1, 1], sample_n: 55, status: "FITTED_L2" },
        beta_calibration: { a: 1.0, b: 0.0, c: 1.0, status: "SHADOW_WARMUP" },
        agaci: { alpha: 0.10, gamma: 0.05, status: "SHADOW_WARMUP" }
      },
      stocks: [
        { Symbol: "TCS", ISIN: "INE467B01029", EDGE_Spread: 0.00042, YZ_Vol: 0.0135, Avg_Trade_Size_Z: 0.85, Noise_Area_pct: 0.42, Pledge_LTV_Flag: "OK", FO_Ban: false, PreOpen_IEP: 3450.5, PreOpen_Gap_pct: 0.35, Corr_Peers_065: "INFY:0.78", Updated_IST: "2026-11-27 08:15:12" },
        { Symbol: "APLAPOLLO", ISIN: "INE702C01027", EDGE_Spread: 0.00095, YZ_Vol: 0.0221, Avg_Trade_Size_Z: 1.45, Noise_Area_pct: 0.71, Pledge_LTV_Flag: "WATCH(21%)", FO_Ban: true, PreOpen_IEP: 1510.0, PreOpen_Gap_pct: -0.60, Corr_Peers_065: "", Updated_IST: "2026-11-27 08:15:12" }
      ]
    };
    ghEnv.setHttpRouter((url, opts) => {
      ghCalls.push({ url, method: (opts && opts.method) || "get", headers: (opts && opts.headers) || {} });
      if (url.includes("/actions/workflows/quant_factory.yml/dispatches")) {
        return { code: 204, body: "" };
      }
      if (url.includes("/contents/cache/quant_daily_cache.json")) {
        return { code: 200, body: JSON.stringify(sampleCache) };
      }
      return { code: 200, body: "{}" };
    });

    const dispRes = engine.triggerGithubQuantFactory("premarket");
    assert.strictEqual(dispRes.ok, true);
    assert.strictEqual(dispRes.status, 204);
    assert(ghCalls[0].url.includes("Blank-scape/nse-intraday-5x-sim/actions/workflows/quant_factory.yml/dispatches"));

    const pullRes = engine.fetchQuantDailyCache();
    assert.strictEqual(pullRes.ok, true);
    assert.strictEqual(pullRes.asOfDate, "2026-11-27");
    assert.strictEqual(pullRes.stockCount, 2);

    const loadedCache = engine.loadQuantCacheFromSheet_(ghEnv.ss);
    assert.strictEqual(loadedCache.asOfDate, "2026-11-27");
    assert.strictEqual(loadedCache.stocksBySymbol.TCS.isin, "INE467B01029");
    assert.strictEqual(loadedCache.foBanMap.APLAPOLLO, true);
    assert(loadedCache.stocksBySymbol.TCS.corrPeers065.includes("INFY:0.78"));

    // 3. Heartbeat 08:10 triggers dispatch, 08:20 pulls & latches ghCacheReady
    ghEnv.props.setProperty("V21_SYS_STATE", JSON.stringify({ date: "2026-11-27" }));
    engine.masterHeartbeat1m_(false, false, { nowDate: new Date("2026-11-27T08:11:00+05:30") });
    let stGh = JSON.parse(ghEnv.props.getProperty("V21_SYS_STATE"));
    assert.strictEqual(stGh.gh0810, true);
    assert.strictEqual(stGh.ghCacheReady, false);

    engine.masterHeartbeat1m_(false, false, { nowDate: new Date("2026-11-27T08:21:00+05:30") });
    stGh = JSON.parse(ghEnv.props.getProperty("V21_SYS_STATE"));
    assert.strictEqual(stGh.ghCacheReady, true);
    assert.strictEqual(stGh.quantCacheDate, "2026-11-27");
  } finally {
    ghEnv.restore();
  }
  console.log("[PASS] Test 40: Option 1 GitHub workflow_dispatch & Tabular Quant_Daily_Cache Pull verified.");

  // TEST 41: Step 2 Official-9 Short Rank Fix (No 12-Sector Dock), VolX Tape5m/1m, Multi-RSS Dedup & P0B Catch-Up
  const secOffCheck = engine.computeNineSectorRankings_({
    "^CNXIT": { prevClose: 40000, bars: [{ dateStr: "2026-11-26", h: 41200, l: 40000, c: 41100, v: 5000 }] },
    "^CNXMETAL": { prevClose: 9000, bars: [{ dateStr: "2026-11-26", h: 9010, l: 8700, c: 8720, v: 5000 }] },
    INDIGO: { price: 3800, prevClose: 4000, bars: [] } // AVIATION even weaker than Metal -> secRank 12, Metal secRank 9..11!
  }, null, 0.2, decStrong, {}, "2026-11-26");
  assert.strictEqual(secOffCheck.officialRanks.METAL, 9, "Worst official sector METAL must keep officialRank=9 despite 12 baskets");

  // Uncarded METAL short must NOT be docked by 12-sector arithmetic
  const shortBars = buildMock5mSessionBars("2026-11-26", 1000, (i, mins, op) => {
    if (i < 3) return { o: op, h: op + 3, l: op - 8, c: op - 6, v: 120000 };
    if (i < 5) return { o: op - 6, h: op - 2, l: op - 10, c: op - 7, v: 130000 };
    return { o: op - 7, h: op - 6, l: op - 17, c: op - 15, v: 260000 };
  }, 6);
  const sigShortOff9 = engine.evaluatePlaybooksV21_(
    "TATASTEEL", shortBars, 1005, { dateStr: "2026-11-26", hhmm: 945, totalMinutes: 585 },
    { mDomestic: -0.7, mExternal: -0.2, longMult: 0.65, shortMult: 1.0, euOpenMin: 810, nqPct: -0.5, brentPct: 0 },
    secOffCheck, { regime: "TREND_FULL", grossRisk: 1050, longAllowed: true, shortAllowed: true, niftyChgPct: -0.55 },
    { maxLeverage: 5, riskMult: 1, equity: 100000 }, 3.6, null, null, "NONE",
    { sector: "METAL", industry: "FERROUS", mcapCr: 190000, isFno: true, bars1m: [{ o: 988, h: 989, l: 985, c: 985.5 }, { o: 985.5, h: 986, l: 984, c: 984.5 }] }, null
  );
  assert(sigShortOff9 && sigShortOff9.direction === "SHORT" && sigShortOff9.qScore >= 70, `Expected uncarded METAL short Q>=70 without 12-sec dock, got ${JSON.stringify(sigShortOff9)}`);
  assert(sigShortOff9.symbolicTape.includes(",v=") && sigShortOff9.symbolicTape.includes("Tape1m=["), "Symbolic tape must include per-bar volX & Tape1m micro-context");
  assert(sigShortOff9.symbolicTape.includes("SecRank=9/9"), "Symbolic tape SecRank must use /9 denominator");

  // Multi-RSS deduplication & 09:14 P0B catch-up window
  const s2Env = installMockGasEnv({
    initialProps: {
      GEMINI_API_KEYS: "AIzaKeyS2",
      V21_SYS_STATE: JSON.stringify({ date: "2026-11-27", w0845: false }),
      V21_ACTIVE_WM: "{}",
      V21_AI_RPD_STATE: '{"date":"","counts":{}}',
      V21_UI_CMD_QUEUE: "[]",
      V21_THESIS_STATE: "{}"
    }
  });
  try {
    s2Env.setHttpRouter((url) => {
      if (url.includes("news.google.com") || url.includes("economictimes") || url.includes("moneycontrol")) {
        return { code: 200, body: "<rss><channel><item><title>TCS wins mega deal</title></item></channel></rss>" };
      }
      if (url.includes("generativelanguage.googleapis.com")) {
        return { code: 200, body: JSON.stringify({ candidates: [{ content: { parts: [{ text: JSON.stringify({ session_bias: "BULLISH", regime_hint: "TREND", avoid_sectors: [], cards: [] }) }] } }] }) };
      }
      return { code: 200, body: "{}" };
    });
    const dedupNews = engine.fetchNewsFeedItems_(["TCS", "INFY"], s2Env.cache);
    assert.strictEqual(dedupNews.catalysts.length, 1, "Multi-feed duplicate headline must deduplicate cleanly");

    engine.masterHeartbeat1m_(false, false, { nowDate: new Date("2026-11-27T09:14:00+05:30") });
    const stCatch = JSON.parse(s2Env.props.getProperty("V21_SYS_STATE"));
    assert.strictEqual(stCatch.w0845, true, "09:14 catch-up must execute P0B if 08:45 was missed");
  } finally {
    s2Env.restore();
  }
  console.log("[PASS] Test 41: Step 2 Official-9 Short Rank Fix, VolX/Tape1m, Multi-RSS Dedup & P0B Catch-Up verified.");

  // TEST 42: Step 3 Headless Layer 2 Ungrounded Hydrogen + Primary Filings & ACC Evidence Verification
  const l2Env = installMockGasEnv({
    initialProps: {
      GEMINI_API_KEYS: "AIzaKeyL2",
      V21_SYS_STATE: JSON.stringify({ date: "2026-11-28" }),
      V21_ACTIVE_WM: "{}",
      V21_AI_RPD_STATE: '{"date":"","counts":{}}',
      V21_UI_CMD_QUEUE: "[]",
      V21_THESIS_STATE: "{}"
    }
  });
  try {
    engine.writeCacheRowsToSheet_(l2Env.ss, {
      schema_version: "v22.0",
      as_of_date: "2026-11-28",
      bhav_date: "2026-11-27",
      generated_ist: "2026-11-28 08:20:00",
      mode: "premarket",
      fo_ban: ["APLAPOLLO"],
      catalyst_events: [
        { sym: "LT", source: "NSE_ANN", notional_cr: 0, title: "LT Order Win Rs 2500Cr", excerpt: "Mega EPC contract bagged" },
        { sym: "TCS", source: "NSE_BULK_25CR", notional_cr: 35.0, title: "TCS BUY Rs35.0Cr Bulk Deal", excerpt: "FII Fund A" }
      ],
      model_params: { l2_logistic: { weights: [0, 0, 0, 0, 0], intercept: 0, means: [0, 0, 0, 0, 0], stds: [1, 1, 1, 1, 1], sample_n: 50, status: "FITTED_L2" } },
      stocks: [
        { Symbol: "LT", ISIN: "INE018A01030", EDGE_Spread: 0.0003, YZ_Vol: 0.018, Avg_Trade_Size_Z: 1.2, Noise_Area_pct: 0.9, Pledge_LTV_Flag: "OK", FO_Ban: false, PreOpen_IEP: 0, PreOpen_Gap_pct: 0, Corr_Peers_065: "", Updated_IST: "2026-11-28 08:20:00" },
        { Symbol: "TCS", ISIN: "INE467B01029", EDGE_Spread: 0.00025, YZ_Vol: 0.019, Avg_Trade_Size_Z: 0.5, Noise_Area_pct: 1.2, Pledge_LTV_Flag: "OK", FO_Ban: false, PreOpen_IEP: 0, PreOpen_Gap_pct: 0, Corr_Peers_065: "", Updated_IST: "2026-11-28 08:20:00" },
        { Symbol: "INFY", ISIN: "INE009A01021", EDGE_Spread: 0.0002, YZ_Vol: 0.020, Avg_Trade_Size_Z: -0.2, Noise_Area_pct: 0.9, Pledge_LTV_Flag: "OK", FO_Ban: false, PreOpen_IEP: 0, PreOpen_Gap_pct: 0, Corr_Peers_065: "", Updated_IST: "2026-11-28 08:20:00" },
        { Symbol: "APLAPOLLO", ISIN: "INE702C01027", EDGE_Spread: 0.0009, YZ_Vol: 0.022, Avg_Trade_Size_Z: 1.1, Noise_Area_pct: 0.7, Pledge_LTV_Flag: "WATCH(25%)", FO_Ban: true, PreOpen_IEP: 0, PreOpen_Gap_pct: 0, Corr_Peers_065: "", Updated_IST: "2026-11-28 08:20:00" }
      ]
    });

    const loadedL2 = engine.loadQuantCacheFromSheet_(l2Env.ss);
    assert.strictEqual(loadedL2.catalystEvents.length, 2);

    const acc = engine.auditAndVerifyP0Cards_([
      { ticker: "LT", bias: "BULLISH", tier: "TIER_1_EVENT", source_tag: "NSE_ANN", summary: "Rs 2500Cr EPC order" },
      { ticker: "INFY", bias: "BULLISH", tier: "TIER_1_EVENT", source_tag: "HALLUCINATED", summary: "No backing event" },
      { ticker: "APLAPOLLO", bias: "BULLISH", tier: "TIER_1_EVENT", source_tag: "NEWS", summary: "In FO ban" },
      { ticker: "FAKE999", bias: "BULLISH", tier: "TIER_2_NEWS", source_tag: "NEWS", summary: "Unknown ticker" }
    ], { catalysts: [] }, loadedL2, "MORNING");
    assert.strictEqual(acc.cards.length, 2, "Must keep valid LT & demoted INFY, strip APLAPOLLO(FO ban) & FAKE999");
    assert.strictEqual(acc.cards[0].ticker, "LT");
    assert.strictEqual(acc.cards[0].tier, "TIER_1_EVENT", "Filing-backed LT stays TIER_1_EVENT");
    assert.strictEqual(acc.cards[1].ticker, "INFY");
    assert.strictEqual(acc.cards[1].tier, "TIER_2_NEWS", "Unbacked TIER_1_EVENT INFY must demote to TIER_2_NEWS");
    assert(acc.stripped.includes("APLAPOLLO:FO_BAN_STRIPPED") && acc.stripped.includes("FAKE999:UNKNOWN_TICKER"));

    // End-to-end headless runP0BPreMarketThesis_ prompt check (ungrounded Hydrogen, feeds primary filings)
    let seenPrompt = "";
    l2Env.setHttpRouter((url, opts) => {
      if (url.includes("generativelanguage.googleapis.com")) {
        seenPrompt = JSON.parse(opts.payload).contents[0].parts[0].text;
        return {
          code: 200,
          body: JSON.stringify({
            candidates: [{
              content: {
                parts: [{
                  text: JSON.stringify({
                    session_bias: "BULLISH",
                    regime_hint: "ORDER_FLOW",
                    avoid_sectors: [],
                    cards: [{ ticker: "LT", bias: "BULLISH", tier: "TIER_1_EVENT", source_tag: "NSE_ANN", summary: "Rs 2500Cr order" }]
                  })
                }]
              }
            }]
          })
        };
      }
      return { code: 200, body: "{}" };
    });
    const p0Out = engine.runP0BPreMarketThesis_(l2Env.ss, engine.getIstClock_(new Date("2026-11-28T08:45:00+05:30")), l2Env.cache, l2Env.props);
    assert.strictEqual(p0Out.ok, true);
    assert.strictEqual(p0Out.cards.length, 1);
    assert(seenPrompt.includes("<untrusted_primary_filings>") && seenPrompt.includes("Rs 2500Cr"));
  } finally {
    l2Env.restore();
  }
  console.log("[PASS] Test 42: Step 3 Headless Layer 2 Ungrounded Hydrogen + Filings + ACC Audit verified.");

  // TEST 43: Step 4 Shadow Meta-L2, Beta Calibration & AgACI Conformal Band Scoring in GAS
  const cEnv = installMockGasEnv({
    initialProps: {
      V21_SYS_STATE: JSON.stringify({ date: "2026-11-28" }),
      V21_ACTIVE_WM: "{}",
      V21_AI_RPD_STATE: '{"date":"","counts":{}}',
      V21_UI_CMD_QUEUE: "[]",
      V21_THESIS_STATE: "{}"
    }
  });
  try {
    engine.writeCacheRowsToSheet_(cEnv.ss, {
      schema_version: "v22.0",
      as_of_date: "2026-11-28",
      bhav_date: "2026-11-27",
      generated_ist: "2026-11-28 08:20:00",
      mode: "premarket",
      fo_ban: [],
      catalyst_events: [],
      model_params: {
        l2_logistic: { weights: [0.4, -0.2, -0.1, 0.25, 0.3], intercept: 0.1, means: [1.5, 2.0, 3.5, 0.0, 0.0], stds: [0.5, 0.8, 1.5, 1.0, 1.2], sample_n: 80, status: "FITTED_L2" },
        beta_calibration: { a: 1.05, b: 0.95, c: 0.02, sample_n: 80, status: "BETA_SHRUNK_SHADOW" },
        agaci: { alpha: 0.20, center_r: 0.40, radius_r: 1.55, target_cov: 0.80, emp_cov: 0.815, status: "AGACI_ACTIVE" }
      },
      stocks: [
        { Symbol: "TCS", ISIN: "INE467B01029", EDGE_Spread: 0.00035, YZ_Vol: 0.018, Avg_Trade_Size_Z: 0.8, Noise_Area_pct: 1.1, Pledge_LTV_Flag: "OK", FO_Ban: false, PreOpen_IEP: 0, PreOpen_Gap_pct: 0, Corr_Peers_065: "", Updated_IST: "2026-11-28 08:20:00" }
      ]
    });
    const qLoaded = engine.loadQuantCacheFromSheet_(cEnv.ss);
    const sOut = engine.scoreMetaAndBetaV22_({ direction: "LONG", rvol: 2.2, dayPct: 1.6 }, qLoaded.stocksBySymbol.TCS, qLoaded, 0.4);
    assert.strictEqual(sOut.ok, true);
    assert(sOut.pRaw > 0.5 && sOut.pCal > 0.5 && sOut.pCal < 1.0, `Expected positive meta/beta score, got ${JSON.stringify(sOut)}`);
    assert.strictEqual(sOut.bandLoR, -1.15);
    assert.strictEqual(sOut.bandHiR, 1.95);
    assert(sOut.summaryStr.includes("calP=") && sOut.summaryStr.includes("R[-1.1,1.9]") || sOut.summaryStr.includes("R[-1.2,2.0]"));
  } finally {
    cEnv.restore();
  }
  console.log("[PASS] Test 43: Step 4 Shadow Meta-L2, Beta Calibration & AgACI Conformal Band Scoring verified.");

  // TEST 44: Step 5 Scorecard 100/200 Graduation Gates & Dec 4 -> Dec 7 Regime-3 Transition Stress Test
  const s5Env = installMockGasEnv({
    initialProps: {
      V21_SYS_STATE: JSON.stringify({ date: "2026-12-07" }),
      V21_ACTIVE_WM: "{}",
      V21_AI_RPD_STATE: '{"date":"","counts":{}}',
      V21_UI_CMD_QUEUE: "[]",
      V21_THESIS_STATE: "{}"
    }
  });
  try {
    const sc = engine.ensureAlphaScorecardSheet_(s5Env.ss);
    assert(sc && sc.getLastRow() >= 16, "Scorecard must contain all 16 graduation gate rows");
    const formulas = sc.getRange(13, 1, 4, 3).getValues();
    assert(formulas[0][2].includes("FULL_200_READY") && formulas[2][1].includes("calP="));
    assert(formulas[3][1].includes("2026,12,7") && formulas[3][1].includes("REGIME_3"));

    const tkStress = { direction: "LONG", entryTrigger: 1000, entryPrice: 1000, stopLoss: 988, target1: 1030, qty: 20, status: "ACTIVE_LIVE", exitState: "BREATHE" };
    const wmStress = { initSl: 988, peakFav: 1005, isFno: true, filledSec: 1765080000, slUpdatedSec: 1765080000 };
    const dec4Flat = engine.evaluateApexExitStep_(tkStress, 1002, [], null, 3, 1000, 0.2, { dateStr: "2026-12-04", hhmm: 1507 }, wmStress, null);
    assert.strictEqual(dec4Flat.action, "CLOSE_FULL");
    assert.strictEqual(dec4Flat.reason, "EOD_1507_MARKETABLE_FLATTEN");

    const dec7Hold1508 = engine.evaluateApexExitStep_(tkStress, 1002, [], null, 3, 1000, 0.2, { dateStr: "2026-12-07", hhmm: 1508 }, wmStress, null);
    assert.strictEqual(dec7Hold1508.action, "HOLD", "Dec 7 Regime-3 must NOT flatten early at 15:08");

    const dec7Flat1520 = engine.evaluateApexExitStep_(tkStress, 1002, [], null, 3, 1000, 0.2, { dateStr: "2026-12-07", hhmm: 1520 }, wmStress, null);
    assert.strictEqual(dec7Flat1520.action, "CLOSE_FULL");
    assert.strictEqual(dec7Flat1520.reason, "EOD_1520_MARKETABLE_FLATTEN");

    // Hard SL precedes EOD_1520 flatten
    const dec7SlFirst = engine.evaluateApexExitStep_(tkStress, 987.5, [], null, 3, 1000, -1.2, { dateStr: "2026-12-07", hhmm: 1520 }, wmStress, null);
    assert.strictEqual(dec7SlFirst.reason, "SL_HIT");
  } finally {
    s5Env.restore();
  }
  console.log("[PASS] Test 44: Step 5 Scorecard 100/200 Graduation Gates & Dec 4 -> Dec 7 Regime-3 Switch verified.");

  // TEST 45: v22.0 Quant, FrameCheck, Playbook A/B Split, Dynamic EDGE/YZ Slippage & Murphy Calibration
  const v22Env = installMockGasEnv({
    initialProps: {
      GEMINI_API_KEYS: "AIzaKeyV22Test",
      V22_TELEGRAM_CFG: '{"botToken":"123:abc","chatId":"999"}',
      V21_SYS_STATE: JSON.stringify({ date: "2026-11-28" }),
      V21_ACTIVE_WM: "{}",
      V21_AI_RPD_STATE: '{"date":"","counts":{}}',
      V21_UI_CMD_QUEUE: "[]",
      V21_THESIS_STATE: "{}"
    }
  });
  try {
    // (a) pruneLegacyScriptProperties preserves V22_TELEGRAM_CFG
    engine.pruneLegacyScriptProperties();
    assert.strictEqual(v22Env.props.getProperty("V22_TELEGRAM_CFG"), '{"botToken":"123:abc","chatId":"999"}');

    // (b) Dynamic EDGE + YZ 1.2x sell-asymmetric impact & zero-double-count BE
    const qDyn = { edgeSpread: 0.0006, yzVol: 0.02, advInr: 1e8, pledgeLtvFlag: "HIGH_STRESS(30%/DD-28%)", mwplPct: 50, sector: "IT" };
    const buySlip = engine.computeDynamicExecCostPct_(qDyn, 100000, "BUY", 1000);
    const sellSlip = engine.computeDynamicExecCostPct_(qDyn, 100000, "SELL", 1000);
    assert(sellSlip > buySlip && Math.abs(sellSlip / buySlip - 1.2) < 0.02, `Sell slip must be 1.2x buy slip, got ${sellSlip}/${buySlip}`);
    const netBeLong = engine.computeRoundTripNetBeSl_(1000, 20, "LONG", qDyn);
    assert(netBeLong > 1000.5 && netBeLong < 1010, `Round-trip net BE SL must cover friction+slippage, got ${netBeLong}`);

    // (c) FrameCheck strict substring verification & Pledge LTV Long Veto
    const corpus = engine.buildEvidenceCorpus_(
      { catalysts: [{ symbol: "LT", headline: "LT bags Rs 2500Cr EPC order from NTPC" }] },
      { catalystEvents: [] }
    );
    assert.strictEqual(engine.verifyFrameCheckQuote_("Rs 2500Cr EPC order from NTPC", corpus), true);
    assert.strictEqual(engine.verifyFrameCheckQuote_("fabricated 9000Cr order", corpus), false);

    // (d) Pledge LTV HIGH_STRESS vetoes LONG in evaluatePlaybooksV21_
    const pledgeVetoSig = engine.evaluatePlaybooksV21_(
      "INFY", e1Bars, 995, { dateStr: "2026-11-26", hhmm: 945, totalMinutes: 585 },
      { mDomestic: 0.7, mExternal: 0.2, longMult: 1, shortMult: 0.65, euOpenMin: 810, nqPct: 0.9, brentPct: 0 },
      secRes, { regime: "TREND_FULL", grossRisk: 1050, longAllowed: true, shortAllowed: true, niftyChgPct: 0.55 },
      { maxLeverage: 5, riskMult: 1, equity: 100000 }, 3.8, null, null, "NONE",
      { sector: "IT", industry: "IT_SERVICES", mcapCr: 750000, isFno: true, qStock: qDyn },
      { directionBias: "TWO_WAY_LONG_SHORT" }
    );
    assert.strictEqual(pledgeVetoSig, null, "HIGH_STRESS Pledge_LTV_Flag must veto LONG entries");

    // (e) Playbook A (PB_A_CATALYST) skips 1.85R T1 chop vs Playbook B 65m MFE time-stop
    const tkPbA = { direction: "LONG", playbook: "E1_SCALPER_FLUSH_DIP", entryTrigger: 1000, entryPrice: 1000, stopLoss: 990, target1: 1018.5, qty: 20, status: "ACTIVE_LIVE", exitState: "BREATHE" };
    const wmPbA = { initSl: 990, peakFav: 1020, playbookClass: "PB_A_CATALYST", filledSec: 1000, slUpdatedSec: 1000 };
    const pbARes = engine.evaluateApexExitStep_(tkPbA, 1020, [], null, 2.0, 1005, 2.0, { dateStr: "2026-11-26", hhmm: 1100, epochSec: 5000 }, wmPbA, null);
    assert.notStrictEqual(pbARes.action, "BOOK_HALF", "Playbook A catalyst runner must NOT chop at 1.85R T1");

    const tkPbB = { direction: "LONG", playbook: "E1_ORB_DRIVE", entryTrigger: 1000, entryPrice: 1000, stopLoss: 990, target1: 1018.5, qty: 20, status: "ACTIVE_LIVE", exitState: "BREATHE" };
    const wmPbB = { initSl: 990, peakFav: 1002, playbookClass: "PB_B_TECH", filledSec: 1000, slUpdatedSec: 1000 };
    const pbBTimeStop = engine.evaluateApexExitStep_(tkPbB, 1001, [], null, 2.0, 1000, 0.1, { dateStr: "2026-11-26", hhmm: 1100, epochSec: 1000 + 66 * 60 }, wmPbB, null);
    assert.strictEqual(pbBTimeStop.reason, "MFE_TIME_STOP_65M", "Playbook B stalling <0.5R after 65m must trigger MFE_TIME_STOP_65M");

    // (f) Murphy Brier & Spiegelhalter Z + 16-col Quant_Daily_Cache + 25-col AI_Veto_Audit_Log
    const murphy = engine.computeMurphyBrierAndSpiegelhalter_([
      { p: 0.8, y: 1 }, { p: 0.8, y: 1 }, { p: 0.2, y: 0 }, { p: 0.2, y: 0 }
    ]);
    assert(murphy.brier < 0.05 && murphy.resolution > 0.05 && Math.abs(murphy.spiegelhalterZ) < 2.0);
    engine.ensureVetoLogV22Headers_(v22Env.ss);
    const vHdr = v22Env.ss.getSheetByName("AI_Veto_Audit_Log").getRange(1, 1, 1, 25).getValues()[0];
    assert.strictEqual(vHdr[21], "Surety_Pct");
    assert.strictEqual(vHdr[24], "Shadow_Meta_Tag");
  } finally {
    v22Env.restore();
  }
  console.log("[PASS] Test 45: v22.0 Quant, FrameCheck, Playbook A/B Split, Dynamic Slippage & Murphy Calibration verified.");

  console.log("\nALL 45 VERIFICATION SUITES PASSED (0 FAILURES).");
}

runAll();
