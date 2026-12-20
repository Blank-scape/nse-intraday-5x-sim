"""
Phase 7 Step 1: Crash-Proof SQLite WAL State & Head-to-Head Python-vs-GAS Diff.

Persists:
  - shadow_positions (open intraday positions surviving restarts)
  - idempotency_keys ((trade_id, bar_epoch_ms) double-fill protection)
  - heartbeats       (tick timestamp, regime, P_Score, Nifty, VIX, latency)
  - shadow_trades    (completed trades w/ friction, net PnL, Fill_Latency_Sec)

Also provides `compare_python_vs_gas()` writing `cache/python_vs_gas_diff.csv`.
"""

from __future__ import annotations

import argparse
import csv
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

ROOT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT_DIR / "scripts"))

IST = ZoneInfo("Asia/Kolkata")
DB_PATH = ROOT_DIR / "data" / "live_runner.db"
DIFF_CSV = ROOT_DIR / "cache" / "python_vs_gas_diff.csv"


class LiveStateDB:
    def __init__(self, db_path: Path = DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        cur = self._conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL;")
        cur.execute("PRAGMA synchronous=NORMAL;")
        cur.execute("""
            CREATE TABLE IF NOT EXISTS shadow_positions (
                trade_id TEXT PRIMARY KEY,
                symbol TEXT NOT NULL,
                direction TEXT NOT NULL,
                playbook TEXT,
                entry_ts TEXT,
                entry_px REAL,
                sl_px REAL,
                t1_px REAL,
                qty INTEGER,
                mfe_r REAL DEFAULT 0,
                mae_r REAL DEFAULT 0,
                status TEXT DEFAULT 'OPEN'
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS idempotency_keys (
                trade_id TEXT NOT NULL,
                bar_epoch_ms INTEGER NOT NULL,
                created_ist TEXT,
                PRIMARY KEY (trade_id, bar_epoch_ms)
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS heartbeats (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts_ist TEXT NOT NULL,
                mode TEXT,
                p_score REAL,
                regime TEXT,
                nifty_px REAL,
                vix_px REAL,
                fetch_ms REAL,
                symbols_ok INTEGER
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS shadow_trades (
                trade_id TEXT PRIMARY KEY,
                date_str TEXT,
                symbol TEXT,
                direction TEXT,
                playbook TEXT,
                entry_ts TEXT,
                entry_px REAL,
                exit_ts TEXT,
                exit_px REAL,
                qty INTEGER,
                exit_reason TEXT,
                friction REAL,
                net_pnl REAL,
                fill_latency_sec REAL
            )
        """)
        self._conn.commit()

    def claim_idempotency(self, trade_id: str, bar_epoch_ms: int) -> bool:
        try:
            self._conn.execute(
                "INSERT INTO idempotency_keys (trade_id, bar_epoch_ms, created_ist) VALUES (?, ?, ?)",
                (trade_id, int(bar_epoch_ms), datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S")),
            )
            self._conn.commit()
            return True
        except sqlite3.IntegrityError:
            return False

    def record_heartbeat(self, mode: str, p_score: float = 0.0, regime: str = "WARMUP", nifty_px: float = 0.0, vix_px: float = 0.0, fetch_ms: float = 0.0, symbols_ok: int = 0) -> None:
        self._conn.execute(
            "INSERT INTO heartbeats (ts_ist, mode, p_score, regime, nifty_px, vix_px, fetch_ms, symbols_ok) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"), mode, float(p_score), regime, float(nifty_px), float(vix_px), float(fetch_ms), int(symbols_ok)),
        )
        self._conn.commit()

    def upsert_shadow_trade(self, tr: Dict[str, Any]) -> None:
        tid = str(tr.get("Trade_ID") or f"{tr.get('Date')}_{tr.get('Symbol')}_{tr.get('Direction')}_{tr.get('Entry_Ts')}")
        self._conn.execute(
            """INSERT OR REPLACE INTO shadow_trades
               (trade_id, date_str, symbol, direction, playbook, entry_ts, entry_px, exit_ts, exit_px, qty, exit_reason, friction, net_pnl, fill_latency_sec)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                tid, str(tr.get("Date", "")), str(tr.get("Symbol", "")), str(tr.get("Direction", "")),
                str(tr.get("Playbook", "")), str(tr.get("Entry_Ts", "")), float(tr.get("Entry_Px", 0.0)),
                str(tr.get("Exit_Ts", "")), float(tr.get("Exit_Px", 0.0)), int(tr.get("Qty", 0)),
                str(tr.get("Exit_Reason", "")), float(tr.get("Friction", 0.0)), float(tr.get("Net_PnL", 0.0)),
                float(tr.get("Fill_Latency_Sec", 1.5)),
            ),
        )
        self._conn.commit()

    def get_snapshot(self) -> Dict[str, Any]:
        hb = self._conn.execute("SELECT * FROM heartbeats ORDER BY id DESC LIMIT 1").fetchone()
        pos = [dict(r) for r in self._conn.execute("SELECT * FROM shadow_positions WHERE status='OPEN'").fetchall()]
        trades = [dict(r) for r in self._conn.execute("SELECT * FROM shadow_trades ORDER BY date_str DESC, entry_ts DESC LIMIT 25").fetchall()]
        return {"last_heartbeat": dict(hb) if hb else None, "open_positions": pos, "recent_trades": trades}

    def close(self) -> None:
        self._conn.close()


def compare_python_vs_gas(db_path: Path = DB_PATH, gas_rows: Optional[List[Dict[str, Any]]] = None, out_csv: Path = DIFF_CSV) -> Dict[str, Any]:
    """Compare shadow trades in SQLite against live GAS trades (from SheetBridge or passed rows)."""
    db = LiveStateDB(db_path)
    py_trades = db.get_snapshot()["recent_trades"]
    db.close()

    if gas_rows is None:
        from archive_5m_and_drift import fetch_bridge_state
        br = fetch_bridge_state()
        gas_rows = br.get("ledger_rows", []) if br.get("ok") else []

    gas_by_key = {(str(r.get("Session_Date", ""))[:10], str(r.get("Symbol", "")).upper(), str(r.get("Direction", "")).upper()): r for r in (gas_rows or [])}
    diffs = []
    for pt in py_trades:
        key = (str(pt["date_str"])[:10], str(pt["symbol"]).upper(), str(pt["direction"]).upper())
        gr = gas_by_key.get(key)
        if not gr:
            continue
        gas_lat = float(gr.get("Fill_Latency_Sec") or 0.0)
        py_lat = float(pt.get("fill_latency_sec") or 1.5)
        try:
            gas_epx = float(str(gr.get("Entry_Price") or 0).replace("₹", "").replace(",", ""))
        except Exception:
            gas_epx = 0.0
        py_epx = float(pt.get("entry_px") or 0.0)
        qty = int(pt.get("qty") or 0)
        slip_saved = ((gas_epx - py_epx) if pt["direction"] == "LONG" else (py_epx - gas_epx)) * qty if gas_epx > 0 else 0.0
        diffs.append({
            "date": key[0], "symbol": key[1], "direction": key[2],
            "py_fill_lat_s": round(py_lat, 2), "gas_fill_lat_s": round(gas_lat, 2),
            "lat_delta_s": round(gas_lat - py_lat, 2),
            "py_entry_px": py_epx, "gas_entry_px": gas_epx,
            "slippage_saved_inr": round(slip_saved, 2),
        })

    out_csv.parent.mkdir(parents=True, exist_ok=True)
    hdr = ["date", "symbol", "direction", "py_fill_lat_s", "gas_fill_lat_s", "lat_delta_s", "py_entry_px", "gas_entry_px", "slippage_saved_inr"]
    with open(out_csv, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=hdr)
        w.writeheader()
        for d in diffs:
            w.writerow(d)
    return {"matched_trades": len(diffs), "out_csv": str(out_csv), "avg_lat_saved_s": round(sum(x["lat_delta_s"] for x in diffs) / len(diffs), 2) if diffs else 0.0}


def main() -> None:
    parser = argparse.ArgumentParser(description="LiveState SQLite WAL & Python-vs-GAS Comparator")
    parser.add_argument("--compare-gas", action="store_true")
    args = parser.parse_args()
    if args.compare_gas:
        print(json.dumps(compare_python_vs_gas(), indent=2))
    else:
        db = LiveStateDB()
        print(json.dumps(db.get_snapshot(), indent=2))
        db.close()


if __name__ == "__main__":
    main()
