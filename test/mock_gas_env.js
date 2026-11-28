const path = require("path");
const { TAB_SCHEMAS } = require(path.join("..", "Contract_And_Tests.gs"));

function parseA1Range(a1) {
  const m = String(a1).trim().toUpperCase().match(/^([A-Z]+)(\d*)(?::([A-Z]+)(\d*))?$/);
  if (!m) throw new Error("MockRange invalid A1: " + a1);
  function colNum(letters) {
    let n = 0;
    for (let i = 0; i < letters.length; i++) n = n * 26 + (letters.charCodeAt(i) - 64);
    return n;
  }
  const c1 = colNum(m[1]);
  const r1 = m[2] ? parseInt(m[2], 10) : 1;
  const c2 = m[3] ? colNum(m[3]) : c1;
  const r2 = m[4] ? parseInt(m[4], 10) : (m[3] ? null : r1);
  return { r1, c1, r2, c2 };
}

class MockRange {
  constructor(sheet, r1, c1, numRows, numCols) {
    this.sheet = sheet;
    this.r1 = r1;
    this.c1 = c1;
    this.numRows = numRows;
    this.numCols = numCols;
  }
  _ensureCell(rIdx, cIdx) {
    while (this.sheet._grid.length <= rIdx) this.sheet._grid.push([]);
    while (this.sheet._grid[rIdx].length <= cIdx) this.sheet._grid[rIdx].push("");
    if (cIdx + 1 > this.sheet._maxCols) this.sheet._maxCols = cIdx + 1;
  }
  getValues() {
    const out = [];
    for (let r = 0; r < this.numRows; r++) {
      const row = [];
      for (let c = 0; c < this.numCols; c++) {
        const rr = this.sheet._grid[this.r1 - 1 + r];
        row.push(rr && rr[this.c1 - 1 + c] !== undefined ? rr[this.c1 - 1 + c] : "");
      }
      out.push(row);
    }
    return out;
  }
  getValue() {
    return this.getValues()[0][0];
  }
  setValues(vals) {
    if (!Array.isArray(vals) || vals.length !== this.numRows) {
      throw new Error(`setValues row mismatch: expected ${this.numRows}, got ${vals && vals.length}`);
    }
    for (let r = 0; r < this.numRows; r++) {
      if (!Array.isArray(vals[r]) || vals[r].length !== this.numCols) {
        throw new Error(`setValues col mismatch at row ${r}: expected ${this.numCols}, got ${vals[r] && vals[r].length}`);
      }
      for (let c = 0; c < this.numCols; c++) {
        this._ensureCell(this.r1 - 1 + r, this.c1 - 1 + c);
        this.sheet._grid[this.r1 - 1 + r][this.c1 - 1 + c] = vals[r][c] === undefined ? "" : vals[r][c];
      }
    }
    return this;
  }
  setValue(v) {
    return this.setValues(Array.from({ length: this.numRows }, () => Array(this.numCols).fill(v)));
  }
  setFormula(f) {
    for (let r = 0; r < this.numRows; r++) {
      for (let c = 0; c < this.numCols; c++) {
        this.sheet._formulas[`${this.r1 + r},${this.c1 + c}`] = f;
        this._ensureCell(this.r1 - 1 + r, this.c1 - 1 + c);
        this.sheet._grid[this.r1 - 1 + r][this.c1 - 1 + c] = f;
      }
    }
    return this;
  }
  getFormula() {
    return this.sheet._formulas[`${this.r1},${this.c1}`] || "";
  }
  clearContent() {
    for (let r = 0; r < this.numRows; r++) {
      for (let c = 0; c < this.numCols; c++) {
        if (this.sheet._grid[this.r1 - 1 + r]) this.sheet._grid[this.r1 - 1 + r][this.c1 - 1 + c] = "";
        delete this.sheet._formulas[`${this.r1 + r},${this.c1 + c}`];
      }
    }
    return this;
  }
  clear() { return this.clearContent(); }
  setNumberFormat() { return this; }
  setFontWeight() { return this; }
  setFontColor() { return this; }
  setBackground() { return this; }
  setHorizontalAlignment() { return this; }
  setWrap() { return this; }
  setDataValidation() { return this; }
}

class MockSheet {
  constructor(name, maxCols = 26) {
    this.name = name;
    this._grid = [];
    this._formulas = {};
    this._maxCols = maxCols;
    this._frozenRows = 0;
    this._hidden = false;
  }
  getName() { return this.name; }
  isSheetHidden() { return this._hidden; }
  hideSheet() { this._hidden = true; return this; }
  showSheet() { this._hidden = false; return this; }
  setTabColor() { return this; }
  autoResizeColumns() { return this; }
  setColumnWidth() { return this; }
  getLastRow() {
    for (let r = this._grid.length - 1; r >= 0; r--) {
      const row = this._grid[r];
      if (row && row.some(v => v !== "" && v !== null && v !== undefined)) return r + 1;
    }
    return 0;
  }
  getLastColumn() {
    let maxC = 0;
    for (let r = 0; r < this._grid.length; r++) {
      const row = this._grid[r];
      if (!row) continue;
      for (let c = row.length - 1; c >= 0; c--) {
        if (row[c] !== "" && row[c] !== null && row[c] !== undefined) {
          if (c + 1 > maxC) maxC = c + 1;
          break;
        }
      }
    }
    return maxC;
  }
  getMaxColumns() { return this._maxCols; }
  insertColumnsAfter(afterPos, count) {
    this._maxCols = Math.max(this._maxCols, afterPos) + count;
    return this;
  }
  setFrozenRows(n) { this._frozenRows = n; return this; }
  appendRow(arr) {
    const nextR = this.getLastRow() + 1;
    this.getRange(nextR, 1, 1, arr.length).setValues([arr]);
    return this;
  }
  getRange(rowOrA1, col, numRows, numCols) {
    if (typeof rowOrA1 === "string") {
      const p = parseA1Range(rowOrA1);
      const r2 = p.r2 !== null ? p.r2 : Math.max(p.r1, this.getLastRow());
      return new MockRange(this, p.r1, p.c1, r2 - p.r1 + 1, p.c2 - p.c1 + 1);
    }
    return new MockRange(this, rowOrA1, col, numRows || 1, numCols || 1);
  }
}

class MockSpreadsheet {
  constructor(id = "MOCK_SS_V21_3") {
    this._id = id;
    this._sheets = {};
    this._toasts = [];
  }
  getId() { return this._id; }
  getSheetByName(name) { return this._sheets[name] || null; }
  insertSheet(name) {
    const sh = new MockSheet(name, 30);
    this._sheets[name] = sh;
    return sh;
  }
  toast(msg, title) {
    this._toasts.push({ msg, title });
  }
}

function createSeededSpreadsheet(opts = {}) {
  const ss = new MockSpreadsheet(opts.id || "MOCK_SS_V21_3");
  const dash = ss.insertSheet("Portfolio_Dashboard");
  dash.getRange("A4:M4").setValues([[
    "Starting_Capital", "Current_Equity", "Day_Net_PnL", "Day_Friction", "Nifty_Spot",
    "India_VIX", "Win_Rate", "Trades_Today", "Cash_Reserve", "Engine_Mode",
    "Direction_Bias", "Leverage_Cap", "Regime_Status"
  ]]);
  dash.getRange("A5:M5").setValues([[
    opts.startingCapital || 100000,
    opts.equity || 100000,
    0, 0, 25000, 14.5, 0, 0, 100000,
    opts.engineMode || "AUTO_LIVE",
    opts.directionBias || "TWO_WAY_LONG_SHORT",
    opts.leverageCap || "5X_MAX",
    "INITIALIZING"
  ]]);

  Object.keys(TAB_SCHEMAS).forEach(tabName => {
    const spec = TAB_SCHEMAS[tabName];
    const sh = ss.insertSheet(tabName);
    sh.getRange(spec.headerRow, 1, 1, spec.required.length).setValues([spec.required]);
  });
  return ss;
}

function installMockGasEnv(options = {}) {
  const saved = {
    SpreadsheetApp: global.SpreadsheetApp,
    PropertiesService: global.PropertiesService,
    CacheService: global.CacheService,
    LockService: global.LockService,
    UrlFetchApp: global.UrlFetchApp,
    HtmlService: global.HtmlService,
    ScriptApp: global.ScriptApp,
    Logger: global.Logger
  };

  const ss = options.ss || createSeededSpreadsheet(options);
  const propMap = Object.assign({}, options.initialProps || {});
  const cacheMap = new Map();
  const httpLog = [];
  const logs = [];
  const triggers = [];

  const propsApi = {
    getProperty: k => (Object.prototype.hasOwnProperty.call(propMap, k) ? propMap[k] : null),
    setProperty: (k, v) => { propMap[k] = String(v); },
    deleteProperty: k => { delete propMap[k]; },
    getProperties: () => Object.assign({}, propMap),
    deleteAllProperties: () => { Object.keys(propMap).forEach(k => delete propMap[k]); }
  };

  const cacheApi = {
    get: k => {
      if (!cacheMap.has(k)) return null;
      const entry = cacheMap.get(k);
      if (entry.expMs && Date.now() > entry.expMs) { cacheMap.delete(k); return null; }
      return entry.val;
    },
    put: (k, v, ttlSec) => {
      cacheMap.set(k, { val: String(v), expMs: ttlSec ? (Date.now() + Number(ttlSec) * 1000) : 0 });
    },
    remove: k => { cacheMap.delete(k); },
    removeAll: keys => { (keys || []).forEach(k => cacheMap.delete(k)); }
  };

  const lockApi = {
    waitLock: () => {},
    tryLock: () => true,
    releaseLock: () => {}
  };

  let routeFn = options.httpRouter || (() => ({ code: 200, body: "{}" }));
  function doFetch(reqOrUrl, maybeOpts) {
    const url = typeof reqOrUrl === "string" ? reqOrUrl : reqOrUrl.url;
    const opts = typeof reqOrUrl === "string" ? (maybeOpts || {}) : reqOrUrl;
    const entry = { url, method: opts.method || "get", payload: opts.payload || "" };
    httpLog.push(entry);
    const res = routeFn(url, opts, entry) || { code: 404, body: "{}" };
    return {
      getResponseCode: () => res.code || 200,
      getContentText: () => (typeof res.body === "string" ? res.body : JSON.stringify(res.body)),
      getHeaders: () => res.headers || {}
    };
  }

  global.SpreadsheetApp = {
    getActiveSpreadsheet: () => ss,
    getUi: () => ({
      createMenu: () => {
        const m = { addItem: () => m, addSeparator: () => m, addToUi: () => m };
        return m;
      },
      showSidebar: () => {},
      alert: () => {},
      prompt: () => ({ getSelectedButton: () => "CANCEL", getResponseText: () => "" }),
      ButtonSet: { OK_CANCEL: "OK_CANCEL" },
      Button: { OK: "OK" }
    }),
    flush: () => {}
  };
  global.PropertiesService = { getScriptProperties: () => propsApi };
  global.CacheService = { getScriptCache: () => cacheApi };
  global.LockService = { getScriptLock: () => lockApi };
  global.UrlFetchApp = {
    fetch: (u, o) => doFetch(u, o),
    fetchAll: arr => arr.map(r => doFetch(r))
  };
  global.HtmlService = {
    createHtmlOutput: h => {
      const o = { html: h, setTitle: () => o, setWidth: () => o };
      return o;
    }
  };
  global.ScriptApp = {
    getProjectTriggers: () => triggers.slice(),
    deleteTrigger: t => {
      const i = triggers.indexOf(t);
      if (i !== -1) triggers.splice(i, 1);
    },
    newTrigger: name => {
      const b = {
        timeBased: () => b,
        everyMinutes: () => b,
        everyDays: () => b,
        atHour: () => b,
        nearMinute: () => b,
        inTimezone: () => b,
        create: () => { triggers.push({ name }); return { name }; }
      };
      return b;
    }
  };
  global.Logger = { log: msg => logs.push(String(msg)) };

  return {
    ss, props: propsApi, propMap, cache: cacheApi, httpLog, logs, triggers,
    setHttpRouter: fn => { routeFn = fn; },
    restore: () => {
      Object.keys(saved).forEach(k => {
        if (saved[k] === undefined) delete global[k];
        else global[k] = saved[k];
      });
    }
  };
}

function buildYahooChartJson(prevClose, bars, regularMarketPrice) {
  const ts = bars.map(b => b.ts);
  const o = bars.map(b => b.o);
  const h = bars.map(b => b.h);
  const l = bars.map(b => b.l);
  const c = bars.map(b => b.c);
  const v = bars.map(b => b.v);
  const lastC = regularMarketPrice || (c.length ? c[c.length - 1] : prevClose);
  return JSON.stringify({
    chart: {
      result: [{
        meta: { chartPreviousClose: prevClose, previousClose: prevClose, regularMarketPrice: lastC },
        timestamp: ts,
        indicators: { quote: [{ open: o, high: h, low: l, close: c, volume: v }] }
      }]
    }
  });
}

module.exports = {
  installMockGasEnv,
  createSeededSpreadsheet,
  buildYahooChartJson
};
