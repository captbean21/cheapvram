#!/usr/bin/env python3
"""
Rate-paced Gemini 3.8 Live Auditor (:18850) with T340 (:5001) fallback + AU Sniper.
Paced to stay well below 64K TPM (<=15K TPM).
"""
import json
import os
import sqlite3
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "data" / "cheapvram.db"

SYSTEM_PROMPT = (
    "You audit eBay hardware listings for a price tracker. Return ONLY valid JSON with keys:\n"
    '{"is_trap": bool, "unit_amount": float, "badges": [str], "ai_note": str, "has_psu": bool, "has_ecc": bool}\n'
    "Rules:\n"
    "- is_trap=true if listing is cooler/heatsink/box/cable only, broken, for-parts, BIOS-locked, or missing core silicon.\n"
    "- unit_amount: total GB for RAM kits (e.g. 4x32GB -> 128), total TB for storage (e.g. 3.84TB -> 3.84), VRAM GB for GPUs, 1 for nodes.\n"
    "- badges: 1-3 short tags (e.g. 'Needs SAS HBA!', 'RDIMM (Server Only!)', 'PSU Included', '98% Health').\n"
    "- ai_note: 1 crisp sentence explaining compatibility or catch."
)


def call_llm(url: str, title: str, tab: str, subcat: str, cur_amount: float) -> dict | None:
    payload = {
        "model": "gemini-live",
        "temperature": 0.1,
        "max_tokens": 220,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": f"tab={tab} subcat={subcat} default_unit={cur_amount}\ntitle: {title}"},
        ],
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=45) as r:
            data = json.loads(r.read().decode("utf-8"))
            txt = data["choices"][0]["message"]["content"].strip()
            if txt.startswith("```"):
                txt = txt.split("```")[1]
                if txt.startswith("json"):
                    txt = txt[4:]
            return json.loads(txt.strip())
    except Exception:
        return None


def send_sniper_alert(webhook: str, row: tuple, pct_below: float, median: float) -> None:
    if not webhook:
        return
    item_id, model, region, cur, total, url, title, note = row
    msg = (
        f"🎯 **AU CheapVRAM Snipe (-{pct_below:.0f}% vs median)**\n"
        f"**{model}** — **{cur} {total:.2f}** (30d med: {cur} {median:.2f})\n"
        f"{title}\n"
        f"AI Audit: {note}\n"
        f"<{url}>"
    )
    req = urllib.request.Request(
        webhook,
        data=json.dumps({"content": msg}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        urllib.request.urlopen(req, timeout=10).close()
    except Exception:
        pass


def audit_pending(primary_url: str, fallback_url: str, sniper_webhook: str = "", medians: dict | None = None, batch_limit: int = 40) -> int:
    if not DB_PATH.exists():
        return 0
    conn = sqlite3.connect(DB_PATH)
    rows = conn.execute(
        "SELECT item_id, tab, subcat, region, currency, model, slug, title, shipped_total, unit_amount, affiliate_url "
        "FROM listings WHERE audited = 0 LIMIT ?",
        (batch_limit,),
    ).fetchall()

    audited = 0
    for item_id, tab, subcat, region, cur, model, slug, title, total, unit_amt, url in rows:
        res = call_llm(primary_url, title, tab, subcat, unit_amt)
        if res is None and fallback_url:
            res = call_llm(fallback_url, title, tab, subcat, unit_amt)

        if res is not None:
            is_trap = 1 if res.get("is_trap") else 0
            new_amt = float(res.get("unit_amount") or unit_amt or 1.0)
            badges = json.dumps(res.get("badges") or [])
            note = str(res.get("ai_note") or "")[:240]
            has_psu = 1 if res.get("has_psu") else 0
            has_ecc = 1 if res.get("has_ecc") else 0
            conn.execute(
                "UPDATE listings SET audited=1, is_trap=?, unit_amount=?, badges_json=?, ai_note=?, has_psu=?, has_ecc=? WHERE item_id=?",
                (is_trap, new_amt, badges, note, has_psu, has_ecc, item_id),
            )
            audited += 1

            if region == "AU" and not is_trap and medians:
                med = medians.get((slug, "AU"), 0.0)
                if med > 0:
                    pct = ((med - total) / med) * 100.0
                    if pct >= 30.0:
                        send_sniper_alert(sniper_webhook, (item_id, model, region, cur, total, url, title, note), pct, med)

        # Pace at ~1 req / 2.2s to stay well under 64K TPM
        time.sleep(2.2)

    conn.commit()
    conn.close()
    return audited
