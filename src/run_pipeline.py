#!/usr/bin/env python3
"""
CheapVRAM End-to-End Pipeline (v1.1):
  ebay_ingest (dual-sort price/newlyListed, limit=100)
  -> deterministic_audit (default, EPN-safe) OR llm_auditor (--use-llm)
  -> export data/listings.json (6h freshness window w/ 24h fallback)
  -> build_site -> deploy_cf_pages
"""
import argparse
import datetime as dt
import json
import os
import re
import sqlite3
import statistics
import sys
import urllib.request
from pathlib import Path

from build_site import main as build_site_main
from config_targets import SLUG_SPECS, TARGETS
from deploy_cf_pages import load_env, main as deploy_main
from ebay_ingest import DB_PATH, NODE_TRAP_REGEX, TRAP_REGEX, compute_30d_medians, ingest_once, init_db
from llm_auditor import audit_pending

ROOT = Path(__file__).resolve().parent.parent
LISTINGS_JSON = ROOT / "data" / "listings.json"
DEFAULT_ENV = Path(os.environ.get("CHEAPVRAM_ENV", "/etc/cheapvram/cheapvram.env"))
BASE_UNIT_BY_QUERY = {t["query"]: float(t["unit_amount"] or 1.0) for t in TARGETS}

STORAGE_UNCONDITIONAL_TRAP = re.compile(
    r"\b(ohne\s+festplatte|ohne\s+hdd|ohne\s+ssd|without\s+(?:drive|hdd|ssd)|caddy\s+only|tray\s+only)\b",
    re.I,
)
STORAGE_ACCESSORY_PHRASE = re.compile(
    r"\b(adapter\s+rahmen|rahmen\s+caddy|caddy\s+tray|hdd\s+einschub|festplattenrahmen|wechselrahmen)\b",
    re.I,
)
STORAGE_CAP = re.compile(r"\b\d+(?:\.\d+)?\s*(?:TB|GB|MB)\b", re.I)
STORAGE_CADDY = re.compile(r"\b(caddy|tray|rahmen|einschub)\b", re.I)
STORAGE_INCLUDED_PREFIX = re.compile(r"\b(?:with|w/|incl\.?|inkl\.?|mit)\s+(?:hdd\s+|ssd\s+|drive\s+)?$", re.I)

RAM_SLASH_VARIANT = re.compile(
    r"(?<![xX×\d])\b(?:4|8|16|32|64|128)\s*/\s*(?:8|16|32|64|128|256)(?:\s*/\s*(?:16|32|64|128|256))*\s*GB\b",
    re.I,
)
RAM_SPACE_VARIANT = re.compile(
    r"(?<![xX×\d])\b(?:4|8|16|32|64)\s+(?:8|16|32|64|128)\s+(?:16|32|64|128|256)\s*GB\b",
    re.I,
)
RAM_LIST_VARIANT = re.compile(
    r"\b(?:4|8|16|32|64)\s*GB[\s,/]+(?:8|16|32|64|128)\s*GB[\s,/]+(?:16|32|64|128|256)\s*GB\b",
    re.I,
)
RAM_EXPLICIT_TOTAL = re.compile(
    r"\b(?:insg\.?|insgesamt|gesamt|total)\s*[:=]?\s*(4|8|16|32|64|128|256|512)\s*GB\b",
    re.I,
)


def _has_mult_prefix(title: str, start: int) -> bool:
    return bool(re.search(r"\d\s*[xX×]\s*$", title[:start]))


def deterministic_audit(medians: dict[tuple[str, str], tuple[float, int]] | None = None) -> int:
    """Pure-Python spec & trap parser (zero GenAI calls, EPN-compliant)."""
    if not DB_PATH.exists():
        return 0
    conn = sqlite3.connect(DB_PATH, timeout=30.0)
    init_db(conn)
    rows = conn.execute(
        "SELECT item_id, tab, subcat, region, slug, query, title, shipped_total, unit_amount, condition, is_trap, seller_score "
        "FROM listings WHERE audited = 0"
    ).fetchall()

    updated = 0
    for item_id, tab, subcat, region, slug, query, title, total, unit_amt, condition, pre_trap, seller_score in rows:
        is_trap = 1 if (
            pre_trap
            or TRAP_REGEX.search(title)
            or (tab == "nodes" and NODE_TRAP_REGEX.search(title))
        ) else 0
        amt = BASE_UNIT_BY_QUERY.get(query, float(unit_amt or 1.0))
        stick_gb = 0.0
        badges: list[str] = []
        has_psu = 0
        has_ecc = 0

        if seller_score is not None and seller_score < 5:
            is_trap = 1
            badges.insert(0, f"TRAP: Low Feedback ({seller_score})")

        cond_norm = (condition or "").strip().lower()
        if re.search(r"for\s+parts|not\s+working", cond_norm, re.I):
            is_trap = 1
            badges.insert(0, "TRAP: For Parts")
        elif cond_norm in ("new", "brand new"):
            badges.append("Brand New")

        if tab == "gpus":
            if re.search(
                r"\b(sxm2?\s+to\s+pcie|adapter\s+board|pcie\s+adapter|water\s+cooling\s+head|set\s+of\s+\d+\s+cables?|aom-sxmv|nvlink\s+bridge)\b",
                title,
                re.I,
            ):
                is_trap = 1
                badges.insert(0, "TRAP: Adapter/Accessory")
            if subcat == "server_sxm":
                badges.append("SXM2 (Needs Adapter/HGX)")
            elif re.search(r"\b(?:SXM|SMX)[23]?\b|\b2H403\b|\b2G503\b", title, re.I):
                is_trap = 1
                badges.append("TRAP: SXM Mezzanine")
            if slug.startswith(("nvidia-tesla-p40", "nvidia-tesla-p100", "nvidia-tesla-v100", "amd-instinct-mi50")):
                badges.append("Passive (Needs Fan)")
            if slug.startswith(("nvidia-tesla-p40", "nvidia-tesla-p100")):
                badges.append("Pascal (No FP16 / llama.cpp)")
            elif slug.startswith("amd-instinct-mi50"):
                badges.append("ROCm / Vulkan")
        elif tab == "ram":
            if "ecc" in subcat and re.search(r"\bnon[- ]?ecc\b", title, re.I):
                is_trap = 1
                badges.append("TRAP: Non-ECC")
            m_sl = RAM_SLASH_VARIANT.search(title)
            m_sp = RAM_SPACE_VARIANT.search(title)
            m_ls = RAM_LIST_VARIANT.search(title)
            if (
                (m_sl and not _has_mult_prefix(title, m_sl.start()))
                or (m_sp and not _has_mult_prefix(title, m_sp.start()))
                or m_ls
            ):
                is_trap = 1
                badges.insert(0, "TRAP: Multi-Variant")

            m_exp = RAM_EXPLICIT_TOTAL.search(title)
            m_kit = re.search(
                r"\b(\d{1,2})\s*[xX×]\s*(?:[A-Za-z0-9+-]+\s+){0,2}?(4|8|16|32|64|128|256)\s*GB\b",
                title,
                re.I,
            )
            m_tot = re.search(r"\b(2|4|8|16|32|64|128|256|512)\s*GB\b", title, re.I)
            if m_exp:
                amt = float(m_exp.group(1))
                stick_gb = float(m_kit.group(2)) if m_kit else amt
                if not is_trap:
                    badges.append(f"{int(amt)}GB Total")
            elif m_kit:
                stick_gb = float(m_kit.group(2))
                amt = float(int(m_kit.group(1)) * int(m_kit.group(2)))
                if m_tot and int(m_tot.group(1)) != int(amt) and int(m_tot.group(1)) != int(m_kit.group(2)):
                    is_trap = 1
                    badges.append("TRAP: Contradictory Spec")
                else:
                    badges.append(f"{int(amt)}GB Total ({m_kit.group(1)}x{m_kit.group(2)}GB)")
            elif m_tot:
                stick_gb = float(m_tot.group(1))
                amt = stick_gb
                already_total = bool(
                    re.search(rf"\b{m_tot.group(1)}\s*GB\s*(?:kit|total|lot|pack|set)\b", title, re.I)
                )
                m_lot = re.search(
                    r"\b(?:lot\s+of|qty\.?|quantity|pack\s+of|set\s+of)\s*(\d{1,2})\b|\b(\d{1,2})\s*(?:x\b|pcs|pieces|sticks|modules|dimms)\b",
                    title,
                    re.I,
                )
                if m_lot and not already_total:
                    qty = int(m_lot.group(1) or m_lot.group(2))
                    if 2 <= qty <= 64:
                        amt = float(qty * int(m_tot.group(1)))
                        badges.append(f"{int(amt)}GB Lot ({qty}x{m_tot.group(1)}GB)")
            else:
                is_trap = 1
                badges.append("TRAP: Unclear Capacity")
                stick_gb = amt

            if "rdimm" in subcat or re.search(r"\bRDIMM\b", title, re.I):
                badges.append("RDIMM (Server Only!)")
                has_ecc = 1
            elif "ecc_udimm" in subcat or (re.search(r"\bECC\b", title, re.I) and not re.search(r"\bnon[- ]?ecc\b", title, re.I)):
                badges.append("ECC UDIMM")
                has_ecc = 1
        elif tab == "storage":
            m_acc = STORAGE_ACCESSORY_PHRASE.search(title)
            m_cad = STORAGE_CADDY.search(title)
            if (
                STORAGE_UNCONDITIONAL_TRAP.search(title)
                or (m_acc and not STORAGE_INCLUDED_PREFIX.search(title[:m_acc.start()]))
                or (not STORAGE_CAP.search(title) and m_cad and not STORAGE_INCLUDED_PREFIX.search(title[:m_cad.start()]))
            ):
                is_trap = 1
                badges.insert(0, "TRAP: Drive Caddy/Accessory")
            m_tb = re.search(r"\b(\d+(?:\.\d+)?)\s*TB\b", title, re.I)
            m_gb = re.search(r"\b(\d{3,4})\s*GB\b", title, re.I)
            if m_tb:
                amt = float(m_tb.group(1))
            elif m_gb:
                amt = round(float(m_gb.group(1)) / 1000.0, 2)
            m_lot = re.search(
                r"\b(?:lot\s+of|qty\.?|quantity|pack\s+of|set\s+of)\s*(\d{1,2})\b|\b(\d{1,2})\s*(?:x\b|pcs|pieces|drives)\b",
                title,
                re.I,
            )
            if m_lot:
                qty = int(m_lot.group(1) or m_lot.group(2))
                if 2 <= qty <= 32:
                    amt = round(amt * qty, 2)
                    badges.append(f"Lot of {qty}")
            m_health = re.search(r"(?:\b(\d{1,2})\s*%\s*(?:health|life|smart)|(?:health|life)\s*[:=]?\s*(\d{1,2})\s*%)", title, re.I)
            if m_health:
                hp = int(m_health.group(1) or m_health.group(2))
                if hp < 70:
                    is_trap = 1
                    badges.append(f"TRAP: {hp}% Health")
            if "sas" in subcat or re.search(r"\bSAS\b", title, re.I):
                badges.append("Needs SAS HBA!")
            elif "u2" in subcat:
                badges.append("U.2 NVMe (Needs Adapter)")
            if re.search(r"\b(520b|520 byte|netapp|emc)\b", title, re.I):
                badges.append("520b (Needs sg_format)")
        elif tab == "nodes":
            if re.search(r"\b(psu|power adapter|charger|ac adapter)\b", title, re.I):
                has_psu = 1
                badges.append("PSU Included")
            if re.search(r"\bECC\b", title, re.I):
                has_ecc = 1
                badges.append("ECC Support")

        note = SLUG_SPECS.get(slug, {}).get("short_note", f"Spec-checked ({subcat}).")
        unit_med, _ = (medians or {}).get((slug, region), (0.0, 0))
        unit_price = float(total) / max(amt, 0.01)
        if unit_med > 0 and unit_price < 0.30 * unit_med:
            is_trap = 1
            badges.insert(0, "TRAP: Price Anomaly")
            note = "Flagged: $/unit <30% of 30d median (likely box/parts/accessory)."

        conn.execute(
            "UPDATE listings SET audited=1, is_trap=?, unit_amount=?, stick_gb=?, badges_json=?, ai_note=?, has_psu=?, has_ecc=? WHERE item_id=?",
            (is_trap, amt, stick_gb, json.dumps(badges[:4]), note, has_psu, has_ecc, item_id),
        )
        updated += 1

    conn.commit()
    conn.close()
    return updated


def export_listings_json(medians: dict[tuple[str, str], tuple[float, int]]) -> int:
    conn = sqlite3.connect(DB_PATH, timeout=30.0)
    init_db(conn)
    now_dt = dt.datetime.now(dt.timezone.utc)
    cutoff_6h = (now_dt - dt.timedelta(hours=6)).isoformat()
    cutoff_12h = (now_dt - dt.timedelta(hours=12)).isoformat()
    cutoff_24h = (now_dt - dt.timedelta(hours=24)).isoformat()
    cutoff_7d = (now_dt - dt.timedelta(days=7)).isoformat()

    cols = (
        "SELECT item_id, tab, region, currency, model, slug, title, price, shipping, "
        "unit_amount, unit_label, subcat, condition, badges_json, is_trap, ai_note, "
        "affiliate_url, query, has_psu, has_ecc, stick_gb, shipping_known "
    )

    rows = []
    buckets = conn.execute("SELECT DISTINCT query, region FROM listings WHERE audited = 1").fetchall()
    for query, region in buckets:
        primary_cutoff = cutoff_12h if region in ("UK", "DE") else cutoff_6h
        b_rows = conn.execute(
            cols
            + "FROM listings WHERE audited = 1 AND is_trap = 0 AND query = ? AND region = ? AND last_seen >= ? "
            + "ORDER BY (shipped_total / MAX(unit_amount, 0.01)) ASC LIMIT 8",
            (query, region, primary_cutoff),
        ).fetchall()
        if len(b_rows) < 2:
            b_rows = conn.execute(
                cols
                + "FROM listings WHERE audited = 1 AND is_trap = 0 AND query = ? AND region = ? AND last_seen >= ? "
                + "ORDER BY (shipped_total / MAX(unit_amount, 0.01)) ASC LIMIT 8",
                (query, region, cutoff_24h),
            ).fetchall()
        if not b_rows:
            b_rows = conn.execute(
                cols
                + "FROM listings WHERE audited = 1 AND is_trap = 0 AND query = ? AND region = ? AND last_seen >= ? "
                + "ORDER BY (shipped_total / MAX(unit_amount, 0.01)) ASC LIMIT 8",
                (query, region, cutoff_7d),
            ).fetchall()
        rows.extend(b_rows)

    rows.extend(conn.execute(
        cols + "FROM listings WHERE audited = 1 AND is_trap = 1 ORDER BY last_seen DESC LIMIT 15"
    ).fetchall())
    conn.close()

    out = []
    for r in rows:
        (
            item_id, tab, region, cur, model, slug, title, price, ship,
            u_amt, u_lbl, subcat, cond, b_json, is_trap, note, aff_url, query, psu, ecc, stick_gb, ship_known
        ) = r
        amt_safe = max(float(u_amt or 1.0), 0.01)
        unit_med, sample_n = medians.get((slug, region), ((float(price) + float(ship)) / amt_safe, 0))
        spec_info = SLUG_SPECS.get(slug, {})
        out.append({
            "id": item_id,
            "tab": tab,
            "region": region,
            "currency": cur,
            "model": model,
            "slug": slug,
            "title": title,
            "price": price,
            "shipping": ship,
            "shipping_known": int(ship_known or 0),
            "median_30d": round(unit_med * amt_safe, 2),
            "median_n": int(sample_n),
            "unit_amount": u_amt,
            "unit_label": u_lbl,
            "stick_gb": float(stick_gb or 0),
            "bandwidth_gbs": int(spec_info.get("bandwidth_gbs", 0)),
            "subcat": subcat,
            "condition": cond,
            "badges": json.loads(b_json or "[]"),
            "is_trap": bool(is_trap),
            "ai_note": note,
            "affiliate_url": aff_url,
            "query": query,
            "has_psu": bool(psu),
            "has_ecc": bool(ecc),
        })
    LISTINGS_JSON.write_text(json.dumps(out, indent=2), encoding="utf-8")
    return len(out)


def record_daily_snapshot() -> int:
    """Persist daily min/median price history per (slug, region) for trend charts."""
    if not DB_PATH.exists():
        return 0
    conn = sqlite3.connect(DB_PATH, timeout=30.0)
    init_db(conn)
    now_dt = dt.datetime.now(dt.timezone.utc)
    day_utc = now_dt.strftime("%Y-%m-%d")
    cutoff_24h = (now_dt - dt.timedelta(hours=24)).isoformat()

    rows = conn.execute(
        "SELECT slug, region, currency, shipped_total, unit_amount "
        "FROM listings WHERE audited = 1 AND is_trap = 0 AND last_seen >= ?",
        (cutoff_24h,),
    ).fetchall()

    buckets: dict[tuple[str, str, str], list[tuple[float, float]]] = {}
    for slug, region, cur, total, u_amt in rows:
        tot = float(total)
        amt = max(float(u_amt or 1.0), 0.01)
        buckets.setdefault((slug, region, cur), []).append((tot, tot / amt))

    saved = 0
    for (slug, region, cur), vals in buckets.items():
        totals = [v[0] for v in vals]
        units = [v[1] for v in vals]
        conn.execute(
            """INSERT OR REPLACE INTO daily_snapshots (
                day_utc, slug, region, currency,
                min_shipped, median_shipped, min_unit, median_unit, listing_count
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                day_utc,
                slug,
                region,
                cur,
                round(min(totals), 2),
                round(statistics.median(totals), 2),
                round(min(units), 2),
                round(statistics.median(units), 2),
                len(vals),
            ),
        )
        saved += 1
    conn.commit()
    conn.close()
    return saved


def ping_indexnow_daily() -> None:
    """Ping IndexNow (Bing/DuckDuckGo/Ecosia) at most once per 24h, non-fatal."""
    key = os.environ.get("INDEXNOW_KEY", "").strip()
    if not key:
        return
    stamp = ROOT / "data" / ".last_indexnow"
    now_dt = dt.datetime.now(dt.timezone.utc)
    if stamp.exists():
        try:
            last_ts = dt.datetime.fromisoformat(stamp.read_text(encoding="utf-8").strip())
            if (now_dt - last_ts) < dt.timedelta(hours=24):
                return
        except Exception:
            pass

    sm_path = ROOT / "dist" / "sitemap.xml"
    if not sm_path.exists():
        return
    urls = re.findall(r"<loc>(.*?)</loc>", sm_path.read_text(encoding="utf-8"))
    if not urls:
        return
    payload = json.dumps({
        "host": "cheapvram.pages.dev",
        "key": key,
        "keyLocation": f"https://cheapvram.pages.dev/{key}.txt",
        "urlList": urls,
    }).encode("utf-8")
    req = urllib.request.Request(
        "https://api.indexnow.org/indexnow",
        data=payload,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            if r.status in (200, 202):
                stamp.write_text(now_dt.isoformat(), encoding="utf-8")
                print(f"IndexNow ping OK ({len(urls)} URLs, HTTP {r.status})")
            else:
                print(f"[WARN] IndexNow unexpected HTTP {r.status}")
    except Exception as e:
        print(f"[WARN] IndexNow ping failed (non-fatal): {e}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-check", action="store_true", help="Verify config and exit cleanly without API calls")
    parser.add_argument("--use-llm", action="store_true", help="Enable LLM auditor (only after EPN AI Tools approval)")
    parser.add_argument("--sort", choices=["auto", "price", "newlyListed"], default="auto", help="eBay sort mode")
    parser.add_argument("--regions", default="", help="Comma-separated region filter (e.g. DE or US,AU)")
    parser.add_argument("--skip-ingest", action="store_true", help="Skip eBay API ingest and re-audit/build/deploy existing DB")
    args = parser.parse_args()

    env_path = DEFAULT_ENV if DEFAULT_ENV.exists() else Path(os.path.expanduser("~/.config/cheapvram/cf.env"))
    cfg = load_env(env_path) if env_path.exists() else {}
    for k, v in cfg.items():
        if v and k not in os.environ:
            os.environ[k] = v

    ebay_id = os.environ.get("EBAY_CLIENT_ID", "").strip()
    ebay_sec = os.environ.get("EBAY_CLIENT_SECRET", "").strip()
    campid = os.environ.get("EPN_CAMPID", "").strip()
    primary_llm = os.environ.get("LLM_PRIMARY_URL", "http://localhost:8080/v1/chat/completions")
    fallback_llm = os.environ.get("LLM_FALLBACK_URL", "http://localhost:5001/v1/chat/completions")
    sniper_hook = os.environ.get("DISCORD_SNIPER_WEBHOOK", "").strip()

    if args.dry_check:
        mode = "llm" if args.use_llm else "deterministic"
        print(f"Dry-check OK | mode={mode} | env={env_path} | eBay keys={'SET' if (ebay_id and ebay_sec) else 'PENDING'} | CF Pages={'SET' if os.environ.get('CF_API_TOKEN') else 'MISSING'}")
        return

    new_items = 0
    if not args.skip_ingest:
        if not ebay_id or not ebay_sec:
            print("EBAY_CLIENT_ID / EBAY_CLIENT_SECRET not set yet — skipping live ingest (waiting for eBay Dev approval).")
            sys.exit(0)
        reg_filter = {r.strip().upper() for r in args.regions.split(",") if r.strip()} if args.regions else None
        new_items = ingest_once(ebay_id, ebay_sec, campid, sort_mode=args.sort, regions_filter=reg_filter)

    conn = sqlite3.connect(DB_PATH, timeout=30.0)
    init_db(conn)
    medians = compute_30d_medians(conn)
    conn.close()

    if args.use_llm:
        audited = audit_pending(primary_llm, fallback_llm, sniper_hook, medians)
    else:
        audited = deterministic_audit(medians)

    snaps = record_daily_snapshot()
    exported = export_listings_json(medians)
    print(f"Pipeline ({'llm' if args.use_llm else 'deterministic'}): {new_items} new | {audited} audited | {snaps} snapshots | {exported} exported")

    build_site_main()
    deploy_main()
    ping_indexnow_daily()


if __name__ == "__main__":
    main()
