"""
Phase 7 Step 3: Zero-Bloat Local Quant Terminal (`http://127.0.0.1:8765`).

Stdlib `http.server` auto-refreshing every 5s from `data/live_runner.db`
and `cache/quant_daily_cache.json`, with direct links to Phase 2 HTML replay
workbench and Phase 6 `v25_promotion_verdict.md`.
"""

from __future__ import annotations

import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Dict

ROOT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT_DIR / "scripts"))

from live_state import DB_PATH, LiveStateDB

CACHE_JSON = ROOT_DIR / "cache" / "quant_daily_cache.json"
WORKBENCH_HTML = ROOT_DIR / "reports" / "trade_autopsy_workbench.html"
VERDICT_MD = ROOT_DIR / "reports" / "v25_promotion_verdict.md"


def build_terminal_state() -> Dict[str, Any]:
    db = LiveStateDB(DB_PATH)
    snap = db.get_snapshot()
    db.close()
    qc = json.loads(CACHE_JSON.read_text(encoding="utf-8")) if CACHE_JSON.exists() else {}
    return {
        "engine_version": "v24.2-APEX-PRIME",
        "cache_as_of": qc.get("as_of_date", ""),
        "cache_bhav": qc.get("bhav_date", ""),
        "cache_stocks": len(qc.get("stocks") or []),
        "fii_data": (qc.get("model_params") or {}).get("fii_data", {}),
        **snap,
    }


INDEX_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>NSE Intraday v24.2 — Local Quant Terminal</title>
<style>
  body { font-family: system-ui, sans-serif; background:#0b1120; color:#e2e8f0; margin:0; padding:20px; }
  h1 { margin:0 0 8px; font-size:20px; color:#38bdf8; }
  .row { display:grid; grid-template-columns:repeat(4,1fr); gap:12px; margin-bottom:16px; }
  .card { background:#1e293b; border:1px solid #334155; border-radius:8px; padding:12px; margin-bottom:12px; }
  .k { font-size:11px; color:#94a3b8; text-transform:uppercase; }
  .v { font-size:18px; font-weight:600; margin-top:4px; }
  table { width:100%; border-collapse:collapse; font-size:12px; }
  th,td { border-bottom:1px solid #334155; padding:6px 8px; text-align:left; }
  a { color:#38bdf8; margin-right:16px; font-size:13px; }
</style>
</head>
<body>
<h1>NSE Intraday v24.2 — Local Quant Terminal (:01.5s Shadow Daemon)</h1>
<div style="margin-bottom:14px;">
  <a href="/reports/trade_autopsy_workbench.html" target="_blank">Trade-Replay Workbench</a>
  <a href="/reports/v25_promotion_verdict.md" target="_blank">v25 Promotion Verdict</a>
</div>
<div class="row" id="kpis"></div>
<div class="card"><h3>Recent Shadow Trades (SQLite WAL)</h3><table id="trades"></table></div>
<script>
async function refresh() {
  const r = await fetch('/api/state'); const d = await r.json();
  const hb = d.last_heartbeat || {};
  document.getElementById('kpis').innerHTML = [
    ['Engine', d.engine_version],
    ['Regime / P_Score', `${hb.regime || 'IDLE'} / ${hb.p_score ?? '-'}`],
    ['Nifty / VIX', `${hb.nifty_px ?? '-'} / ${hb.vix_px ?? '-'}`],
    ['Last Heartbeat', `${hb.ts_ist || 'NONE'} (${hb.fetch_ms ?? 0}ms)`]
  ].map(([k,v]) => `<div class="card"><div class="k">${k}</div><div class="v">${v}</div></div>`).join('');
  const rows = d.recent_trades || [];
  document.getElementById('trades').innerHTML =
    '<tr><th>Date</th><th>Symbol</th><th>Dir</th><th>Playbook</th><th>Entry</th><th>Exit</th><th>Reason</th><th>Lat(s)</th><th>Net(INR)</th></tr>' +
    (rows.length ? rows.map(t => `<tr><td>${t.date_str}</td><td>${t.symbol}</td><td>${t.direction}</td><td>${t.playbook}</td><td>${t.entry_px}</td><td>${t.exit_px}</td><td>${t.exit_reason}</td><td>${t.fill_latency_sec}</td><td>${Number(t.net_pnl).toFixed(2)}</td></tr>`).join('')
                 : '<tr><td colspan="9">No shadow trades recorded yet.</td></tr>');
}
refresh(); setInterval(refresh, 5000);
</script>
</body>
</html>
"""


class TerminalHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return

    def do_GET(self) -> None:
        if self.path == "/api/state":
            body = json.dumps(build_terminal_state()).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/reports/trade_autopsy_workbench.html" and WORKBENCH_HTML.exists():
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(WORKBENCH_HTML.read_bytes())
        elif self.path == "/reports/v25_promotion_verdict.md" and VERDICT_MD.exists():
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(VERDICT_MD.read_bytes())
        else:
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(INDEX_HTML.encode("utf-8"))


def main() -> None:
    port = 8765
    srv = HTTPServer(("127.0.0.1", port), TerminalHandler)
    print(f"Local Quant Terminal listening on http://127.0.0.1:{port} (Ctrl+C to stop)")
    srv.serve_forever()


if __name__ == "__main__":
    main()
