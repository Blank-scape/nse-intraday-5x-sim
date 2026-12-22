/**
 * Zero-GCP Authenticated Apps Script Web App Bridge (Phase 3, v24.2).
 *
 * Setup (one-time in Apps Script IDE):
 *   1. Project Settings -> Script Properties -> add key `INTRADAY_BRIDGE_SECRET`
 *      with a strong random string (never hardcode secrets in code!).
 *   2. Deploy -> New deployment -> Web app -> Execute as: Me -> Access: Anyone.
 *   3. Add `INTRADAY_BRIDGE_URL` and `INTRADAY_BRIDGE_SECRET` to GitHub Repo Secrets
 *      (and local env if running `scripts/live_runner.py --mode live-bridge`).
 */

function _bridgeJson_(obj) {
  return ContentService
    .createTextOutput(JSON.stringify(obj))
    .setMimeType(ContentService.MimeType.JSON);
}

function _bridgeConstantTimeEq_(a, b) {
  const sa = String(a || ""), sb = String(b || "");
  if (!sa || !sb || sa.length !== sb.length) return false;
  let diff = 0;
  for (let i = 0; i < sa.length; i++) diff |= sa.charCodeAt(i) ^ sb.charCodeAt(i);
  return diff === 0;
}

function _bridgeAuthorize_(tokenCandidate) {
  const props = PropertiesService.getScriptProperties();
  const expected = String(props.getProperty("INTRADAY_BRIDGE_SECRET") || "").trim();
  if (!expected) return { ok: false, reason: "SECRET_NOT_CONFIGURED" };
  if (!_bridgeConstantTimeEq_(String(tokenCandidate || "").trim(), expected)) {
    return { ok: false, reason: "UNAUTHORIZED" };
  }
  return { ok: true };
}

function _readTabObjects_(ss, sheetName, headerRow, maxCols) {
  const sh = ss.getSheetByName(sheetName);
  if (!sh) return [];
  const lastRow = sh.getLastRow();
  if (lastRow <= headerRow) return [];
  const cols = Math.max(maxCols || 1, sh.getLastColumn());
  const headers = sh.getRange(headerRow, 1, 1, cols).getValues()[0].map(function (h) { return String(h || "").trim(); });
  const rows = sh.getRange(headerRow + 1, 1, lastRow - headerRow, cols).getValues();
  const out = [];
  for (let r = 0; r < rows.length; r++) {
    let hasAny = false;
    const obj = {};
    for (let c = 0; c < headers.length; c++) {
      const k = headers[c];
      if (!k) continue;
      const v = rows[r][c];
      if (v !== "" && v != null) hasAny = true;
      obj[k] = (v instanceof Date) ? Utilities.formatDate(v, "Asia/Kolkata", "yyyy-MM-dd HH:mm:ss") : v;
    }
    if (hasAny) out.push(obj);
  }
  return out;
}

function doGet(e) {
  try {
    const params = (e && e.parameter) || {};
    const auth = _bridgeAuthorize_(params.token || "");
    if (!auth.ok) return _bridgeJson_({ ok: false, error: auth.reason });

    const action = String(params.action || "export_state").trim();
    if (action !== "export_state") {
      return _bridgeJson_({ ok: false, error: "UNKNOWN_ACTION:" + action });
    }

    const ss = SpreadsheetApp.getActiveSpreadsheet();
    const dash = ss.getSheetByName("Portfolio_Dashboard");
    const dashState = dash ? {
      equity: Number(dash.getRange("B5").getValue() || 0),
      realized_net_pnl: Number(dash.getRange("C5").getValue() || 0),
      friction_total: Number(dash.getRange("E5").getValue() || 0),
      audited_trades: Number(dash.getRange("G5").getValue() || 0),
      win_rate: Number(dash.getRange("H5").getValue() || 0),
      engine_mode: String(dash.getRange("J5").getValue() || ""),
      regime: String(dash.getRange("M5").getValue() || "")
    } : {};

    return _bridgeJson_({
      ok: true,
      date: Utilities.formatDate(new Date(), "Asia/Kolkata", "yyyy-MM-dd"),
      engine_version: (typeof ENGINE_VERSION !== "undefined") ? ENGINE_VERSION : "v24.2-APEX-PRIME",
      dashboard_state: dashState,
      ledger_rows: _readTabObjects_(ss, "Audited_Ledger_and_Friction", 4, 35),
      veto_rows: _readTabObjects_(ss, "AI_Veto_Audit_Log", 1, 21),
      journal_rows: _readTabObjects_(ss, "Daily_Session_Journal", 1, 13),
      active_tickets: _readTabObjects_(ss, "Active_Trade_Tickets", 4, 21)
    });
  } catch (err) {
    return _bridgeJson_({ ok: false, error: String((err && err.message) || err) });
  }
}

function doPost(e) {
  try {
    const raw = (e && e.postData && e.postData.contents) ? e.postData.contents : "{}";
    const body = JSON.parse(raw);
    const auth = _bridgeAuthorize_(body.token || ((e && e.parameter && e.parameter.token) || ""));
    if (!auth.ok) return _bridgeJson_({ ok: false, error: auth.reason });

    const action = String(body.action || "").trim();
    const lock = LockService.getScriptLock();
    if (!lock.tryLock(5000)) {
      return _bridgeJson_({ ok: false, error: "LOCK_BUSY_RETRY" });
    }
    try {
      const ss = SpreadsheetApp.getActiveSpreadsheet();

      if (action === "sync_shadow") {
        const rows = Array.isArray(body.rows) ? body.rows : [];
        let sh = ss.getSheetByName("Shadow_Python_Log");
        if (!sh) {
          sh = ss.insertSheet("Shadow_Python_Log");
          sh.getRange(1, 1, 1, 12).setValues([["Date", "Symbol", "Direction", "Playbook", "Entry_Ts", "Entry_Px", "Exit_Ts", "Exit_Px", "Qty", "Exit_Reason", "Friction", "Net_PnL"]]);
        }
        if (rows.length > 0) {
          const startRow = sh.getLastRow() + 1;
          sh.getRange(startRow, 1, rows.length, rows[0].length).setValues(rows);
        }
        return _bridgeJson_({ ok: true, action: "sync_shadow", written: rows.length });
      }

      if (action === "sync_live") {
        const ALLOWLIST = ["Shadow_Python_Log"];
        const sheetName = String(body.sheet || "").trim();
        const rangeA1 = String(body.range || "").trim();
        const values = Array.isArray(body.values) ? body.values : [];
        if (!sheetName || !rangeA1 || values.length === 0) {
          return _bridgeJson_({ ok: false, error: "MISSING_LIVE_FIELDS" });
        }
        if (ALLOWLIST.indexOf(sheetName) === -1) {
          return _bridgeJson_({ ok: false, error: "SHEET_NOT_ALLOWLISTED:" + sheetName });
        }
        const sh = ss.getSheetByName(sheetName);
        if (!sh) return _bridgeJson_({ ok: false, error: "SHEET_NOT_FOUND:" + sheetName });
        sh.getRange(rangeA1).setValues(values);
        return _bridgeJson_({ ok: true, action: "sync_live", written_rows: values.length });
      }

      return _bridgeJson_({ ok: false, error: "UNKNOWN_ACTION:" + action });
    } finally {
      lock.releaseLock();
    }
  } catch (err) {
    return _bridgeJson_({ ok: false, error: String((err && err.message) || err) });
  }
}
