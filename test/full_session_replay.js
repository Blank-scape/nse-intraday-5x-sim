const assert = require("assert");
const path = require("path");
const { installMockGasEnv, buildYahooChartJson } = require(path.join(__dirname, "mock_gas_env.js"));

function istEpoch(dateStr, hh, mm, ss = 10) {
  const p = n => (n < 10 ? "0" + n : String(n));
  return Math.floor(Date.parse(`${dateStr}T${p(hh)}:${p(mm)}:${p(ss)}+05:30`) / 1000);
}

function buildDaily1yJson(basePx) {
  const ts = [], o = [], h = [], l = [], c = [], v = [];
  const startSec = Math.floor(Date.parse("2026-02-01T09:15:00+05:30") / 1000);
  for (let i = 0; i < 210; i++) {
    const px = basePx * (0.85 + 0.15 * (i / 210));
    ts.push(startSec + i * 86400);
    o.push(Number((px * 0.992).toFixed(2)));
    h.push(Number((px * 1.012).toFixed(2)));
    l.push(Number((px * 0.988).toFixed(2)));
    c.push(Number(px.toFixed(2)));
    v.push(1500000);
  }
  return buildYahooChartJson(basePx, [], basePx) && JSON.stringify({
    chart: {
      result: [{
        meta: { chartPreviousClose: basePx * 0.85, previousClose: basePx * 0.99, regularMarketPrice: basePx },
        timestamp: ts,
        indicators: { quote: [{ open: o, high: h, low: l, close: c, volume: v }] }
      }]
    }
  });
}

function buildStock5mSeries(prevClose, dayBarsSpec) {
  // Include 4 prior sessions (matching Yahoo range=5d) to exercise prevClose boundary before 09:20 IST
  const priorDates = ["2026-11-20", "2026-11-23", "2026-11-24", "2026-11-25"];
  const bars = [];
  priorDates.forEach((d, dIdx) => {
    const pxDay = dIdx < 3 ? Number((prevClose * 0.96).toFixed(2)) : prevClose; // Older days intentionally distinct (-4%) from yesterday!
    for (let i = 0; i < 75; i++) {
      const hh = Math.floor((555 + i * 5) / 60), mm = (555 + i * 5) % 60;
      bars.push({
        ts: istEpoch(d, hh, mm, 0),
        o: Number((pxDay * 0.998).toFixed(2)),
        h: Number((pxDay * 1.003).toFixed(2)),
        l: Number((pxDay * 0.995).toFixed(2)),
        c: pxDay,
        v: 90000
      });
    }
  });
  dayBarsSpec.forEach(b => bars.push(b));
  return bars;
}

function runFullSessionReplay(engine) {
  const DATE = "2026-11-26";
  const REAL_NOW = Date.now;
  let simMs = istEpoch(DATE, 8, 45, 5) * 1000;
  let simPhase = "0845";
  const env = installMockGasEnv({
    initialProps: {
      GEMINI_API_KEYS: "AIzaMockReplayKey1234567890"
    }
  });

  try {
    Date.now = () => simMs;

    // Install engine triggers & AI_Alpha_Scorecard via setupOrUpgradeV21Engine()
    engine.setupOrUpgradeV21Engine();
    assert(env.ss.getSheetByName("AI_Alpha_Scorecard") !== null, "setupOrUpgradeV21Engine must create AI_Alpha_Scorecard");

    // Stage Manual Override Row 4 with BLANK Valid_Date E4 to verify auto-stamp at 09:16
    const thSh = env.ss.getSheetByName("Pre_Market_Thesis");
    thSh.getRange("A4:E4").setValues([["HDFCBANK", "BULLISH", "+2.0%", "Desk desk note", ""]]);

    const prevTsStart = istEpoch(DATE, 9, 15, 0);
    function genDayBars(openPx, endPx, endHH, endMM, baseVol, isInfi) {
      const out = [];
      const endMins = endHH * 60 + endMM;
      let idx = 0;
      for (let m = 555; m <= endMins; m += 5, idx++) {
        const hh = Math.floor(m / 60), mm = m % 60;
        const t = istEpoch(DATE, hh, mm, 0);
        if (isInfi) {
          // OR15 [997, 1006], closes 09:40 @ 1015 breakout above OR15H & VWAP, surges by 10:15, holds/trails to 15:07
          let o, h, l, c, v;
          if (idx < 3) {
            o = 1004; h = 1006; l = 997; c = 1005; v = 130000;
          } else if (idx < 5) {
            o = 1005; h = 1010; l = 1005; c = 1009; v = 140000;
          } else if (idx === 5) { // 09:40 closed bar (active at 09:45)
            o = 1009; h = 1017; l = 1008; c = 1015; v = 240000;
          } else if (m <= 610) {
            const frac = (m - 585) / 25;
            const p = 1016 + 15 * Math.min(1, Math.max(0.2, frac));
            o = p - 2; h = p + 1; l = p - 2.5; c = p;
            v = (m === 610) ? 45000 : 190000; // 10:10 closed bar shows X1 volume dryup + big R!
            if (m === 610) { h = 1033; l = 1028; o = 1032; c = 1029; }
          } else {
            o = endPx - 1; h = endPx + 2; l = endPx - 2; c = endPx; v = 120000;
          }
          out.push({ ts: t, o, h, l, c, v });
        } else {
          const frac = Math.min(1, idx / Math.max(1, (endMins - 555) / 5));
          const px = openPx + (endPx - openPx) * frac;
          out.push({
            ts: t,
            o: Number((px - (endPx - openPx) * 0.02).toFixed(2)),
            h: Number((px + Math.abs(endPx - openPx) * 0.04 + 1).toFixed(2)),
            l: Number((px - Math.abs(endPx - openPx) * 0.03 - 1).toFixed(2)),
            c: Number(px.toFixed(2)),
            v: baseVol
          });
        }
      }
      return out;
    }

    env.setHttpRouter((url, opts) => {
      if (url.includes("sec_list.csv")) {
        return { code: 200, body: "SYMBOL,NAME OF COMPANY, SERIES, DATE OF LISTING, PAID UP VALUE, MARKET LOT, ISIN NUMBER, FACE VALUE,PRICE BAND\nINFY,Infosys,EQ,01-JAN-1995,5,1,INE009A01021,5,NO BAND\nTCS,TCS,EQ,01-JAN-2004,1,1,INE467B01029,1,NO BAND\nICICIBANK,ICICI,EQ,01-JAN-2000,2,1,INE090A01021,2,NO BAND\nHDFCBANK,HDFC,EQ,01-JAN-2000,1,1,INE040A01034,1,NO BAND\n" };
      }
      if (url.includes("fo_secban.csv")) {
        return { code: 200, body: "Securities in Ban For Trade Date 26-Nov-2026:\n" };
      }
      if (url.includes("fiidiiTradeReact")) {
        return { code: 200, body: JSON.stringify([{ category: "FII/FPI", netValue: "1450.5" }]) };
      }
      if (url.includes("news.google.com/rss")) {
        return {
          code: 200,
          body: `<rss><channel><item><title>Infosys wins large USD 1.5B cloud transformation deal</title><pubDate>Thu, 26 Nov 2026 02:30:00 GMT</pubDate></item><item><title>TCS expands European banking AI partnership</title><pubDate>Thu, 26 Nov 2026 02:45:00 GMT</pubDate></item><item><title>ICICI Bank reports strong afternoon credit growth update</title><pubDate>Thu, 26 Nov 2026 07:30:00 GMT</pubDate></item></channel></rss>`
        };
      }
      if (url.includes("scanner.tradingview.com")) {
        let payloadObj = {};
        try { payloadObj = JSON.parse(opts.payload || "{}"); } catch (e) {}
        if (payloadObj.symbols && payloadObj.symbols.query) {
          return {
            code: 200,
            body: JSON.stringify({
              data: [
                { s: "NSE:CNXIT", d: ["CNXIT", 1.85, 42000] },
                { s: "NSE:CNXBANK", d: ["CNXBANK", 0.75, 52400] },
                { s: "NSE:CNXMETAL", d: ["CNXMETAL", 0.10, 9100] }
              ]
            })
          };
        }
        return {
          code: 200,
          body: JSON.stringify({
            data: [
              { s: "NSE:INFY", d: ["INFY", 1016, 1.6, 2200000, 750000, 1.8, 22, 1000, 2200000] },
              { s: "NSE:TCS", d: ["TCS", 4040, 1.0, 900000, 1450000, 1.4, 70, 4000, 900000] },
              { s: "NSE:ICICIBANK", d: ["ICICIBANK", 1210, 0.8, 1200000, 820000, 1.6, 20, 1200, 1200000] },
              { s: "NSE:HDFCBANK", d: ["HDFCBANK", 1715, 0.9, 1500000, 1250000, 1.5, 25, 1700, 1500000] }
            ]
          })
        };
      }
      if (url.includes("finance.yahoo.com/v8/finance/chart/")) {
        const m = url.match(/chart\/([^?]+)/);
        const encSym = m ? decodeURIComponent(m[1]) : "";
        const sym = encSym.replace(/\.NS$/, "");
        if (url.includes("interval=1d&range=1y")) {
          return { code: 200, body: buildDaily1yJson(sym === "INFY" ? 1000 : (sym === "TCS" ? 4000 : 1200)) };
        }
        if (url.includes("interval=1d&range=5d")) {
          const prevMap = { "ES=F": [6000, 6036], "NQ=F": [21000, 21189], "BZ=F": [72, 71.85], "DX-Y.NYB": [105, 104.9], "^TNX": [4.2, 4.18], "^GDAXI": [19500, 19600], "^FTSE": [8200, 8235] };
          const pair = prevMap[sym] || [100, 100];
          const bars1d = [{ ts: istEpoch("2026-11-25", 9, 15), o: pair[0], h: pair[0] + 1, l: pair[0] - 1, c: pair[0], v: 1000 }, { ts: istEpoch(DATE, 8, 30), o: pair[1], h: pair[1] + 1, l: pair[1] - 1, c: pair[1], v: 1000 }];
          return { code: 200, body: buildYahooChartJson(pair[0], bars1d, pair[1]) };
        }
        const phaseMap = {
          "0845": { hh: 8, mm: 45, nifty: 25800, infy: 1000 },
          "0913": { hh: 9, mm: 13, nifty: 25850, infy: 1005 },
          "0916": { hh: 9, mm: 16, nifty: 25860, infy: 1005 },
          "0945": { hh: 9, mm: 45, nifty: 25895, infy: 1016.2 },
          "1015": { hh: 10, mm: 15, nifty: 25940, infy: 1031.5 },
          "1016": { hh: 10, mm: 16, nifty: 25942, infy: 1031.2 },
          "1325": { hh: 13, mm: 25, nifty: 25985, infy: 1032.5 },
          "1507": { hh: 15, mm: 7, nifty: 26010, infy: 1034.0 },
          "1535": { hh: 15, mm: 35, nifty: 26020, infy: 1035.0 }
        };
        const stP = phaseMap[simPhase];
        if (url.includes("interval=1m&range=1d")) {
          if (sym === "INFY") {
            // 10:01 1m low (1014) holds initSl (~1006), then sits BELOW post-10:15 BE SL (~1018) to verify slUpdatedSec guard at 10:16!
            const bars1m = [
              { ts: istEpoch(DATE, 9, 15, 0), o: 1004, h: 1006, l: 1002, c: 1005, v: 25000 },
              { ts: istEpoch(DATE, 10, 1, 0), o: 1017, h: 1018, l: 1014, c: 1017.5, v: 20000 }
            ];
            if (stP.hh > 10 || (stP.hh === 10 && stP.mm >= 15)) {
              bars1m.push({ ts: istEpoch(DATE, 10, 15, 0), o: 1030, h: 1032, l: 1028.5, c: stP.infy, v: 18000 });
            }
            return { code: 200, body: buildYahooChartJson(1000, bars1m, stP.infy) };
          }
          return { code: 200, body: buildYahooChartJson(1200, [{ ts: istEpoch(DATE, 9, 15, 0), o: 1202, h: 1205, l: 1200, c: 1204, v: 5000 }], 1205) };
        }
        if (sym === "^NSEI") {
          const nb = genDayBars(25820, stP.nifty, stP.hh, stP.mm, 50000, false);
          return { code: 200, body: buildYahooChartJson(25800, buildStock5mSeries(25800, nb), stP.nifty) };
        }
        if (sym === "^NSEBANK") {
          return { code: 200, body: buildYahooChartJson(52000, buildStock5mSeries(52000, genDayBars(52100, 52400, stP.hh, stP.mm, 30000, false)), 52400) };
        }
        if (sym === "^NSEMDCP50") {
          return { code: 200, body: buildYahooChartJson(15000, buildStock5mSeries(15000, genDayBars(15030, 15105, stP.hh, stP.mm, 20000, false)), 15105) };
        }
        if (sym === "^INDIAVIX") {
          return { code: 200, body: buildYahooChartJson(14.8, [{ ts: istEpoch(DATE, 9, 15), o: 14.7, h: 14.8, l: 14.4, c: 14.5, v: 0 }], 14.5) };
        }
        if (sym === "^CNXIT") {
          return { code: 200, body: buildYahooChartJson(41200, buildStock5mSeries(41200, genDayBars(41300, 41950, stP.hh, stP.mm, 15000, false)), 41950) };
        }
        if (sym.startsWith("^")) {
          return { code: 200, body: buildYahooChartJson(10000, buildStock5mSeries(10000, genDayBars(10005, 10025, stP.hh, stP.mm, 5000, false)), 10025) };
        }
        if (sym === "INFY") {
          return { code: 200, body: buildYahooChartJson(1000, buildStock5mSeries(1000, genDayBars(1004, stP.infy, stP.hh, stP.mm, 120000, true)), stP.infy) };
        }
        return { code: 200, body: buildYahooChartJson(1200, buildStock5mSeries(1200, genDayBars(1201, 1202, stP.hh, stP.mm, 60000, false)), 1202) };
      }
      if (url.includes("generativelanguage.googleapis.com")) {
        const body = JSON.parse(opts.payload || "{}");
        const prompt = (body.contents && body.contents[0] && body.contents[0].parts && body.contents[0].parts[0].text) || "";
        let respJson = {};
        if (prompt.includes("P0_STRATEGIST")) {
          respJson = {
            session_bias: "BULLISH", regime_hint: "IT_LED_EXPANSION", avoid_sectors: ["MEDIA"],
            cards: [
              { ticker: "INFY", bias: "BULLISH", tier: "TIER_1_EVENT", summary: "USD 1.5B cloud transformation win" },
              { ticker: "TCS", bias: "BULLISH", tier: "TIER_2_NEWS", summary: "EU banking AI partnership" }
            ]
          };
        } else if (prompt.includes("P0B_MIDDAY")) {
          respJson = {
            session_bias: "BULLISH", eu_spillover_risk: "LOW", avoid_sectors: [],
            cards: [{ ticker: "ICICIBANK", bias: "BULLISH", tier: "TIER_2_NEWS", summary: "Afternoon credit growth update" }]
          };
        } else if (prompt.includes("P3 Exit Manager") || prompt.includes("Shadow P3")) {
          respJson = { shadow_action: "EXIT_THESIS_BROKEN", p_fail: 0.78, note: "Volume dryup near ATR extension" };
        } else {
          respJson = { regime_clash: false, exhaustion_wick: false, spread_trap: false, p_fail: 0.14, failure_reason: "Clean aligned breakout" };
        }
        return { code: 200, body: JSON.stringify({ candidates: [{ content: { parts: [{ text: JSON.stringify(respJson) }] } }] }) };
      }
      return { code: 200, body: "{}" };
    });

    function runStep(phase, hh, mm, ssSec = 10) {
      simPhase = phase;
      simMs = istEpoch(DATE, hh, mm, ssSec) * 1000;
      engine.masterHeartbeat1m_(false, false, { nowDate: new Date(simMs) });
      return JSON.parse(env.props.getProperty(engine.PROP_KEYS.SYS_STATE));
    }

    // 1. 08:45 P0B Pre-Market Thesis + 1y ATR warm-all
    const s0845 = runStep("0845", 8, 45);
    assert.strictEqual(s0845.w0845, true, "08:45 P0B must mark w0845=true");
    const p0bHttp = env.httpLog.find(h => h.url.includes("generativelanguage") && h.payload.includes("P0_STRATEGIST"));
    assert(p0bHttp && p0bHttp.payload.includes("PreMarket_Macro:") && p0bHttp.payload.includes("FII_NetCr="), "P0B prompt must include PreMarket_Macro & FII");
    assert(p0bHttp.url.includes("gemini-4-hydrogen") && !p0bHttp.payload.includes('"temperature"') && p0bHttp.payload.includes("thinkingLevel"), "Heavy P0B gemini-4 must send thinkingLevel and omit temperature");

    // 2. 09:13 Prelim Gap_Z (with 4 prior days whose older close was -4% below yesterday -> must pick yesterday!)
    const s0913 = runStep("0913", 9, 13);
    assert.strictEqual(s0913.w0913, true, "09:13 prelim must mark w0913=true");
    const gap0913 = Number(thSh.getRange("G11").getValue());
    assert(Number.isFinite(gap0913) && Math.abs(gap0913) < 0.8, `09:13 Gap_Z must use yesterday close (~0.2), not 2-day-old -4% (+1.8), got ${gap0913}`);

    // 3. 09:16 1m Open Gap_Z + Blank Manual Override Date Auto-Stamp
    const s0916 = runStep("0916", 9, 16);
    assert.strictEqual(s0916.w0916, true, "09:16 final must mark w0916=true");

    // 4. 09:45 E1/P1 Entry + Post-Drift SL Re-Sizing + Blank E4 Auto-Stamp
    const s0945 = runStep("0945", 9, 45);
    assert.strictEqual(s0945.openCount, 1, "09:45 must enter 1 ACTIVE_LIVE position on INFY");
    assert.strictEqual(thSh.getRange("E4").getValue(), DATE, "Blank E4 manual override date must auto-stamp during scan");
    const tickSh = env.ss.getSheetByName("Active_Trade_Tickets");
    const tStatus0945 = tickSh.getRange("P5").getValue();
    assert.strictEqual(tStatus0945, "ACTIVE_LIVE", "No STAGED_RETEST — entry must be immediate ACTIVE_LIVE");
    const entryPx = Number(tickSh.getRange("H5").getValue());
    assert(entryPx > 1016, `Post-AI adverse slippage fillPx must exceed 1016, got ${entryPx}`);
    const p1Req = env.httpLog.find(h => h.url.includes("generativelanguage") && h.payload.includes("P1 Opening Sniper"));
    assert(p1Req && !p1Req.payload.includes("INFY") && p1Req.payload.includes("ASSET_X"), "P1 prompt must anonymize INFY -> ASSET_X");
    assert(p1Req.url.includes("gemini-3.6-flash") && p1Req.payload.includes("thinkingLevel"), "Fast intraday P1 must route to Flash with thinkingLevel");
    const matSh = env.ss.getSheetByName("Opportunity_Rotation_Matrix");
    assert(String(matSh.getRange("R5").getValue()).includes("ALLOW"), "Matrix Col R must show AI Pre-Mortem note");

    // 5. 10:15 BE Trail + X1/X4 Shadow P3 Interrupt + Old 1m Wick Ignore check at 10:16
    const s1015 = runStep("1015", 10, 15);
    assert.strictEqual(s1015.openCount, 1, "At 10:15, BE trail moves SL up cleanly without false stop");
    const p3Reqs = env.httpLog.filter(h => h.url.includes("generativelanguage") && h.payload.includes("Shadow P3"));
    assert(p3Reqs.length >= 1, "Shadow P3 Exit Manager must trigger X1/X4 interrupt");
    const p3Prompt = JSON.parse(p3Reqs[0].payload).contents[0].parts[0].text;
    assert(!p3Prompt.includes("Entry=") && !p3Prompt.includes("CMP=") && !p3Prompt.includes("VWAP="), "Shadow P3 prompt must NOT leak raw rupee prices");
    assert(p3Prompt.includes("CurR=") && p3Prompt.includes("DistToSL_R=") && p3Prompt.includes("DistToVWAP_ATR="), "Shadow P3 prompt must use R/ATR relative distances");

    // 10:16 lightweight 1m tick: stale 10:01 1m bar had low=1014 (< BE SL), MUST be ignored by slUpdatedSec guard!
    const dashBefore1016Vix = env.ss.getSheetByName("Portfolio_Dashboard").getRange("J6").getValue();
    const dashBefore1016Reg = env.ss.getSheetByName("Portfolio_Dashboard").getRange("M5").getValue();
    const fetchBefore1016 = env.httpLog.length;
    const s1016 = runStep("1016", 10, 16);
    assert.strictEqual(s1016.openCount, 1, "slUpdatedSec guard MUST prevent pre-trail 10:01 1m wick from stopping BE-trailed trade");
    const fetches1016 = env.httpLog.slice(fetchBefore1016);
    assert(!fetches1016.some(h => h.url.includes("ES%3DF")), "1m lightweight tick must skip global macro fetches");
    assert.strictEqual(env.ss.getSheetByName("Portfolio_Dashboard").getRange("J6").getValue(), dashBefore1016Vix, "1m tick must not clobber Dashboard VIX");
    assert.strictEqual(env.ss.getSheetByName("Portfolio_Dashboard").getRange("M5").getValue(), dashBefore1016Reg, "1m tick must not flicker Dashboard Regime");

    // 6. 13:25 EU Winter Midday Wave (euOpenMin=810 -> euOpenMin-5 = 805 = 13:25 IST)
    const s1325 = runStep("1325", 13, 25);
    assert.strictEqual(s1325.w1235, true, "13:25 EU Winter wave must mark w1235=true");
    const cardsAfterMidday = JSON.parse(env.props.getProperty(engine.PROP_KEYS.THESIS_STATE)).cards || [];
    assert(cardsAfterMidday.some(c => c.ticker === "INFY") && cardsAfterMidday.some(c => c.ticker === "ICICIBANK"), "Midday wave must preserve morning INFY and merge afternoon ICICIBANK");

    // 7. 15:07 EOD Hard Flatten
    const s1507 = runStep("1507", 15, 7);
    assert.strictEqual(s1507.openCount, 0, "15:07 hard flatten must close open position");
    assert.strictEqual(tickSh.getRange("P5").getValue(), "CLOSED", "Ticket status must become CLOSED at 15:07");
    const ledSh = env.ss.getSheetByName("Audited_Ledger_and_Friction");
    assert.strictEqual(ledSh.getLastRow(), 5, "Ledger must record 1 closed trade row");
    const holdMins = Number(ledSh.getRange("AC5").getValue());
    assert(holdMins >= 300, `Deterministic Hold_Mins must equal ~322m (got ${holdMins})`);

    // 8. 15:35 EOD Audit
    const s1535 = runStep("1535", 15, 35);
    assert.strictEqual(s1535.audit, true, "15:35 EOD Audit must return true and mark sys.audit=true");
    const vetoSh = env.ss.getSheetByName("AI_Veto_Audit_Log");
    const p3AuditRows = vetoSh.getRange(2, 1, vetoSh.getLastRow() - 1, 21).getValues().filter(r => r[2] === "P3_EXIT_MANAGER");
    assert(p3AuditRows.length >= 1, "AI_Veto_Audit_Log must record Shadow P3 row");
    const jSh = env.ss.getSheetByName("Daily_Session_Journal");
    assert.strictEqual(Number(jSh.getRange("H2").getValue()), 1, "Daily_Session_Journal Trades_Taken must be 1");

    return {
      date: DATE,
      phasesCompleted: ["08:45 P0B", "09:13 Prelim", "09:16 Gap_Z", "09:45 E1/P1", "10:15 BE+P3", "10:16 1mGuard", "13:25 Midday", "15:07 Flatten", "15:35 Audit"],
      entryPx,
      holdMins,
      netPnlInr: Number(ledSh.getRange("W5").getValue()),
      vetoRowsLogged: vetoSh.getLastRow() - 1,
      p3ShadowDeltaInr: Number(p3AuditRows[0][19])
    };
  } finally {
    Date.now = REAL_NOW;
    env.restore();
  }
}

module.exports = { runFullSessionReplay };

if (require.main === module) {
  const engine = require(path.join("..", "Code.gs"));
  const summary = runFullSessionReplay(engine);
  console.log("[PASS] Standalone Full-Session Replay Summary:", JSON.stringify(summary));
}
