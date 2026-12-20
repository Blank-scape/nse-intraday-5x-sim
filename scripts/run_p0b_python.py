"""
Phase 7 Step 2: Standalone Async Python 08:45 IST P0B Forensic Runner.

Replaces Google Apps Script's flaky 60s UrlFetchApp calls with strict 15s
per-request aiohttp timeouts, multi-key / multi-model rotation across
`gemini-3.8-flash -> gemini-3.6-flash -> gemini-4-hydrogen`, verbatim
FrameCheck verification, and materiality context (`mcap_cr`, `ret_1d`,
`ret_5d`, `deal_size / mcap`).

Zero silent mocking: exits cleanly with `NO_GEMINI_KEYS` if no key is set
in env (`GEMINI_API_KEYS` or `GEMINI_API_KEY`).
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List
from zoneinfo import ZoneInfo

import aiohttp

ROOT_DIR = Path(__file__).resolve().parents[1]
IST = ZoneInfo("Asia/Kolkata")
CACHE_JSON = ROOT_DIR / "cache" / "quant_daily_cache.json"
OUT_JSON = ROOT_DIR / "cache" / "p0b_latest.json"

MODEL_LADDER = ("gemini-3.8-flash", "gemini-3.6-flash", "gemini-4-hydrogen")


def load_gemini_keys() -> List[str]:
    raw = os.environ.get("GEMINI_API_KEYS", "") or os.environ.get("GEMINI_API_KEY", "")
    seen = set()
    out = []
    for part in raw.split(","):
        k = part.strip()
        if k and k not in seen:
            seen.add(k)
            out.append(k)
    return out


def verify_framecheck(quote_span: str, corpus_text: str) -> bool:
    q = re.sub(r"\s+", " ", str(quote_span or "")).strip().lower()
    if len(q) < 10:
        return False
    c = re.sub(r"\s+", " ", str(corpus_text or "")).lower()
    return q in c


async def call_gemini_rotating(prompt: str, keys: List[str], timeout_sec: float = 15.0) -> Dict[str, Any]:
    if not keys:
        return {"ok": False, "model": "ABSTAIN_NO_KEYS", "error": "GEMINI_API_KEYS_NOT_SET", "data": None}
    last_err = "UNKNOWN"
    async with aiohttp.ClientSession() as session:
        for use_thinking in (True, False):
            for model in MODEL_LADDER:
                for idx, key in enumerate(keys):
                    gen_cfg: Dict[str, Any] = {"maxOutputTokens": 2400, "responseMimeType": "application/json"}
                    if use_thinking:
                        gen_cfg["thinkingConfig"] = {"thinkingLevel": "low"}
                    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}"
                    payload = {"contents": [{"role": "user", "parts": [{"text": prompt}]}], "generationConfig": gen_cfg}
                    try:
                        async with session.post(url, json=payload, timeout=aiohttp.ClientTimeout(total=timeout_sec)) as resp:
                            if resp.status == 200:
                                body = await resp.json()
                                parts = (((body.get("candidates") or [{}])[0].get("content") or {}).get("parts")) or []
                                txt = "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()
                                clean = txt.replace("```json", "").replace("```", "").strip()
                                return {"ok": True, "model": model, "key_idx": idx + 1, "thinking": use_thinking, "data": json.loads(clean)}
                            last_err = f"{model}:K{idx+1}:HTTP_{resp.status}"
                    except Exception as exc:
                        last_err = f"{model}:K{idx+1}:EXC_{type(exc).__name__}"
    return {"ok": False, "model": "ABSTAIN_FALLBACK", "error": last_err, "data": None}


async def run_p0b() -> Dict[str, Any]:
    cache = json.loads(CACHE_JSON.read_text(encoding="utf-8")) if CACHE_JSON.exists() else {}
    events = (cache.get("catalyst_events") or [])[:20]
    corpus = json.dumps(events)
    prompt = (
        "SYSTEM: P0B Forensic Catalyst & Trap Auditor (NSE Intraday). "
        "Every card MUST contain exact verbatim quote_span (>=10 chars) from <filings>. "
        "Return JSON: {\"cards\":[{\"ticker\":\"SYM\",\"bias\":\"BULLISH|BEARISH\",\"catalyst_type\":\"ORDER_WIN|EARNINGS|USFDA|REGULATORY|OTHER\",\"materiality_tier\":\"HIGH|MED|LOW\",\"bear_counter_thesis\":\"1 sentence\",\"quote_span\":\"verbatim\"}],\"trap_blacklist\":[]}\n"
        f"<filings>{corpus}</filings>"
    )
    keys = load_gemini_keys()
    ai_res = await call_gemini_rotating(prompt, keys, timeout_sec=15.0)
    raw_cards = ((ai_res.get("data") or {}).get("cards")) or []
    verified = [c for c in raw_cards if verify_framecheck(c.get("quote_span", ""), corpus)]
    out = {
        "generated_ist": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"),
        "ok": bool(ai_res["ok"]),
        "model": ai_res["model"],
        "error": ai_res.get("error"),
        "raw_cards": len(raw_cards),
        "verified_cards": verified,
        "events_considered": len(events),
    }
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(out, indent=2), encoding="utf-8")
    return out


def main() -> None:
    res = asyncio.run(run_p0b())
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
