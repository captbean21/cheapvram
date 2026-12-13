#!/usr/bin/env python3
"""
eBay Browse API Ingester + SQLite Deduplication + 30-Day Per-Unit Median Engine.
Uses official eBay OAuth2 client_credentials + item_summary/search.
Alternates sort=price (even UTC hours) and sort=newlyListed (odd UTC hours) at limit=100.
"""
import base64
import datetime as dt
import json
import math
import os
import re
import sqlite3
import statistics
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from config_targets import MARKETPLACES, TARGETS

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = Path(os.environ.get("CHEAPVRAM_DB_PATH", str(ROOT / "data" / "cheapvram.db")))

DAILY_API_QUOTA_LIMIT = 4800
REGION_INTERVAL_HOURS = {"US": 1, "AU": 2, "UK": 3, "DE": 3}
ZIP_MAP = {"US": "10001", "AU": "2000", "UK": "SW1A1AA", "DE": "10115"}

TRAP_REGEX = re.compile(
    r"\b(for parts|not working|broken|defective|faulty|spares|repair|as-is|as is|untested|"
    r"no post|no display|artifact|code 43|no gpu|no core|no vram|heatsink only|cooler only|"
    r"shroud only|fan only|bracket only|cable only|caddy only|tray only|empty box|box only|"
    r"fan shell|radiator|heat dissipation|modification fan|cooling fan|blower fan|replacement fan|"
    r"cooling shroud|gpu fan|water ?block|backplate|thermal pad|power cable|adapter cable|"
    r"bios locked|mdm locked|computrace|password locked|"
    r"defekt|bastler|bastlerware|ersatzteil|ersatzteile|nur ovp|ovp only|leerkarton|"
    r"ungetestet|ohne funktion|nicht funktionsfähig|gpu-kabel|adapterkabel)\b",
    re.IGNORECASE,
)

NODE_TRAP_REGEX = re.compile(
    r"\b(caddy|tray|bezel|rail|riser|vesa|mount|motherboard only|chassis only|power supply only|ac adapter only|"
    r"dac cable|cable|license|licence|stand|memory for|ram for|ssd for|for dell|for hp)\b",
    re.IGNORECASE,
)


def init_db(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS listings (
            item_id TEXT PRIMARY KEY,
            tab TEXT NOT NULL,
            subcat TEXT NOT NULL,
            region TEXT NOT NULL,
            currency TEXT NOT NULL,
            model TEXT NOT NULL,
            slug TEXT NOT NULL,
            title TEXT NOT NULL,
            price REAL NOT NULL,
            shipping REAL NOT NULL,
            shipped_total REAL NOT NULL,
            unit_amount REAL NOT NULL,
            unit_label TEXT NOT NULL,
            condition TEXT,
            affiliate_url TEXT,
            query TEXT,
            first_seen TEXT NOT NULL,
            last_seen TEXT NOT NULL,
            audited INTEGER DEFAULT 0,
            is_trap INTEGER DEFAULT 0,
            badges_json TEXT DEFAULT '[]',
            ai_note TEXT DEFAULT '',
            has_psu INTEGER DEFAULT 0,
            has_ecc INTEGER DEFAULT 0,
            stick_gb REAL DEFAULT 0,
            shipping_known INTEGER DEFAULT 0,
            seller_score INTEGER DEFAULT NULL,
            ingest_trap INTEGER DEFAULT 0,
            is_variation INTEGER DEFAULT 0,
            is_ended INTEGER DEFAULT 0,
            ended_at TEXT DEFAULT NULL,
            ended_reason TEXT DEFAULT NULL,
            availability_checked_at TEXT DEFAULT NULL,
            last_confirmed_live_at TEXT DEFAULT NULL
        )
    """)
    existing_cols = {r[1] for r in conn.execute("PRAGMA table_info(listings)").fetchall()}
    col_defs = (
        ("stick_gb", "REAL DEFAULT 0"),
        ("shipping_known", "INTEGER DEFAULT 0"),
        ("seller_score", "INTEGER DEFAULT NULL"),
        ("ingest_trap", "INTEGER DEFAULT 0"),
        ("is_variation", "INTEGER DEFAULT 0"),
        ("is_ended", "INTEGER DEFAULT 0"),
        ("ended_at", "TEXT DEFAULT NULL"),
        ("ended_reason", "TEXT DEFAULT NULL"),
        ("availability_checked_at", "TEXT DEFAULT NULL"),
        ("last_confirmed_live_at", "TEXT DEFAULT NULL"),
    )
    for col_name, col_type in col_defs:
        if col_name not in existing_cols:
            conn.execute(f"ALTER TABLE listings ADD COLUMN {col_name} {col_type}")
            if col_name == "shipping_known":
                conn.execute("UPDATE listings SET shipping_known = 1 WHERE shipping > 0 AND shipping_known = 0")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS api_quota (
            day_utc TEXT PRIMARY KEY,
            calls INTEGER NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS hero_quota (
            day_utc TEXT PRIMARY KEY,
            calls INTEGER NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS daily_snapshots (
            day_utc TEXT NOT NULL,
            slug TEXT NOT NULL,
            region TEXT NOT NULL,
            currency TEXT NOT NULL,
            min_shipped REAL NOT NULL,
            median_shipped REAL NOT NULL,
            min_unit REAL NOT NULL,
            median_unit REAL NOT NULL,
            listing_count INTEGER NOT NULL,
            PRIMARY KEY (day_utc, slug, region)
        )
    """)
    conn.commit()


def parse_seller_metrics(seller: dict | None) -> tuple[float, int | None]:
    """Safely parse finite feedbackPercentage (default 100.0) and integer feedbackScore."""
    s = seller or {}
    raw_pct = s.get("feedbackPercentage")
    pct = 100.0
    if raw_pct not in (None, ""):
        try:
            val = float(raw_pct)
            if math.isfinite(val):
                pct = val
        except (ValueError, TypeError):
            pass
    raw_score = s.get("feedbackScore")
    score: int | None = None
    if raw_score not in (None, ""):
        try:
            score = int(raw_score)
        except (ValueError, TypeError):
            pass
    return pct, score


def reserve_api_call(conn: sqlite3.Connection, daily_limit: int = DAILY_API_QUOTA_LIMIT) -> bool:
    """Atomically reserve 1 eBay API call for today (UTC). Fails closed on DB/quota errors."""
    day_utc = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("INSERT OR IGNORE INTO api_quota (day_utc, calls) VALUES (?, 0)", (day_utc,))
        cur = conn.execute(
            "UPDATE api_quota SET calls = calls + 1 WHERE day_utc = ? AND calls < ?",
            (day_utc, daily_limit),
        )
        ok = cur.rowcount == 1
        conn.commit()
        return ok
    except sqlite3.Error as e:
        print(f"[ERROR] Quota guard failed closed: {e}")
        try:
            conn.rollback()
        except sqlite3.Error:
            pass
        return False


def reserve_hero_call(
    conn: sqlite3.Connection,
    daily_hero_limit: int = 360,
    daily_total_limit: int = DAILY_API_QUOTA_LIMIT,
) -> bool:
    """Atomically reserve 1 call from BOTH hero_quota and api_quota. Fails closed on denial."""
    day_utc = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    try:
        if conn.in_transaction:
            conn.commit()
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("INSERT OR IGNORE INTO hero_quota (day_utc, calls) VALUES (?, 0)", (day_utc,))
        conn.execute("INSERT OR IGNORE INTO api_quota (day_utc, calls) VALUES (?, 0)", (day_utc,))
        cur_hero = conn.execute(
            "UPDATE hero_quota SET calls = calls + 1 WHERE day_utc = ? AND calls < ?",
            (day_utc, daily_hero_limit),
        )
        cur_api = conn.execute(
            "UPDATE api_quota SET calls = calls + 1 WHERE day_utc = ? AND calls < ?",
            (day_utc, daily_total_limit),
        )
        if cur_hero.rowcount == 1 and cur_api.rowcount == 1:
            conn.commit()
            return True
        conn.rollback()
        return False
    except sqlite3.Error as e:
        print(f"[ERROR] Hero quota guard failed closed: {e}")
        try:
            conn.rollback()
        except sqlite3.Error:
            pass
        return False


def _parse_iso_utc(ts: str | None) -> dt.datetime | None:
    if not ts or not isinstance(ts, str):
        return None
    try:
        norm = ts.strip()
        if norm.endswith("Z"):
            norm = norm[:-1] + "+00:00"
        parsed = dt.datetime.fromisoformat(norm)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(dt.timezone.utc)
    except ValueError:
        return None


def classify_item_availability(
    http_status: int,
    payload: dict | None,
    now_dt: dt.datetime | None = None,
) -> dict:
    """Classify eBay Browse getItem response into live / ended / unknown / rate_limited / auth_error."""
    now_utc = now_dt or dt.datetime.now(dt.timezone.utc)
    if http_status == 429:
        return {"state": "rate_limited"}
    if http_status in (401, 403):
        return {"state": "auth_error"}
    if http_status == 404:
        errors = payload.get("errors", []) if isinstance(payload, dict) else []
        if isinstance(errors, list) and any(
            isinstance(e, dict) and str(e.get("errorId")) == "11001" for e in errors
        ):
            return {"state": "ended", "reason": "not_found_11001"}
        return {"state": "unknown", "reason": "http_404_generic"}
    if http_status != 200 or not isinstance(payload, dict):
        return {"state": "unknown"}

    end_dt = _parse_iso_utc(payload.get("itemEndDate"))
    if end_dt is not None and end_dt <= now_utc:
        return {"state": "ended", "reason": "item_end_date"}

    avails = payload.get("estimatedAvailabilities")
    if isinstance(avails, list) and len(avails) > 0:
        statuses = [a.get("estimatedAvailabilityStatus") for a in avails if isinstance(a, dict)]
        if len(statuses) == len(avails) and all(s == "OUT_OF_STOCK" for s in statuses):
            return {"state": "ended", "reason": "out_of_stock"}
        if any(s in ("IN_STOCK", "LIMITED_STOCK") for s in statuses):
            new_price: float | None = None
            p_obj = payload.get("price")
            if isinstance(p_obj, dict) and p_obj.get("currency") == "USD" and p_obj.get("value") is not None:
                try:
                    val = float(p_obj["value"])
                    if math.isfinite(val) and val > 0:
                        new_price = round(val, 2)
                except (ValueError, TypeError):
                    pass

            new_ship: float | None = None
            ship_opts = payload.get("shippingOptions")
            if isinstance(ship_opts, list):
                for opt in ship_opts:
                    if not isinstance(opt, dict):
                        continue
                    sc = opt.get("shippingCost")
                    if isinstance(sc, dict) and sc.get("currency") == "USD" and sc.get("value") is not None:
                        try:
                            sval = float(sc["value"])
                            if math.isfinite(sval) and sval >= 0:
                                new_ship = round(sval, 2)
                                break
                        except (ValueError, TypeError):
                            pass

            return {"state": "live", "price": new_price, "shipping": new_ship}

    return {"state": "unknown"}


def fetch_item_availability(
    token: str,
    item_id: str,
    conn: sqlite3.Connection,
    marketplace_id: str = "EBAY_US",
    zip_code: str = "10001",
    daily_hero_limit: int = 360,
    daily_total_limit: int = DAILY_API_QUOTA_LIMIT,
) -> dict:
    """Reserve quota and call full Browse getItem for a single listing."""
    if not reserve_hero_call(conn, daily_hero_limit=daily_hero_limit, daily_total_limit=daily_total_limit):
        return {"state": "quota_denied"}

    encoded_id = urllib.parse.quote(item_id, safe="")
    url = f"https://api.ebay.com/buy/browse/v1/item/{encoded_id}"
    loc = f"country=US,zip={zip_code}" if zip_code else "country=US"
    headers = {
        "Authorization": f"Bearer {token}",
        "X-EBAY-C-MARKETPLACE-ID": marketplace_id,
        "X-EBAY-C-ENDUSERCTX": f"contextualLocation={urllib.parse.quote(loc, safe='')}",
    }
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            body = json.loads(r.read().decode("utf-8"))
            return classify_item_availability(r.status, body)
    except urllib.error.HTTPError as e:
        payload = None
        try:
            raw = e.read().decode("utf-8", errors="ignore")
            if raw:
                payload = json.loads(raw)
        except Exception:
            payload = None
        return classify_item_availability(e.code, payload)
    except Exception:
        return {"state": "unknown"}


def get_ebay_oauth_token(client_id: str, client_secret: str) -> str:
    creds = base64.b64encode(f"{client_id}:{client_secret}".encode("utf-8")).decode("ascii")
    body = urllib.parse.urlencode({
        "grant_type": "client_credentials",
        "scope": "https://api.ebay.com/oauth/api_scope",
    }).encode("utf-8")
    req = urllib.request.Request(
        "https://api.ebay.com/identity/v1/oauth2/token",
        data=body,
        headers={
            "Authorization": f"Basic {creds}",
            "Content-Type": "application/x-www-form-urlencoded",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode("utf-8"))["access_token"]


def search_browse_api(
    token: str,
    marketplace_id: str,
    country_code: str,
    query: str,
    campid: str,
    limit: int = 100,
    min_price: float = 0,
    category_ids: str = "",
    sort: str = "newlyListed",
    conn: sqlite3.Connection | None = None,
    ref_id: str = "cheapvram",
    zip_code: str = "",
    daily_limit: int = DAILY_API_QUOTA_LIMIT,
) -> list[dict] | None:
    if conn is not None and not reserve_api_call(conn, daily_limit):
        print(f"[WARN] Daily API quota limit reached ({daily_limit}), stopping ingest.")
        return None
    flt = f"buyingOptions:{{FIXED_PRICE}},itemLocationCountry:{country_code}"
    if min_price > 0:
        flt += f",price:[{max(1, int(round(min_price)))}..]"
    q_params = {
        "q": query,
        "filter": flt,
        "sort": sort,
        "limit": str(limit),
    }
    if category_ids:
        q_params["category_ids"] = category_ids
    params = urllib.parse.urlencode(q_params)
    url = f"https://api.ebay.com/buy/browse/v1/item_summary/search?{params}"
    headers = {
        "Authorization": f"Bearer {token}",
        "X-EBAY-C-MARKETPLACE-ID": marketplace_id,
    }
    loc = f"country={country_code},zip={zip_code}" if zip_code else f"country={country_code}"
    ctx_parts = [f"contextualLocation={urllib.parse.quote(loc, safe='')}"]
    if campid:
        safe_ref = urllib.parse.quote((ref_id or "cheapvram")[:250], safe="-_")
        ctx_parts.insert(0, f"affiliateReferenceId={safe_ref}")
        ctx_parts.insert(0, f"affiliateCampaignId={campid}")
    headers["X-EBAY-C-ENDUSERCTX"] = ",".join(ctx_parts)
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read().decode("utf-8")).get("itemSummaries", [])
    except urllib.error.HTTPError as e:
        print(f"[WARN] Browse API {marketplace_id} ({sort}) '{query[:30]}' -> HTTP {e.code}")
        return []


def compute_30d_medians(conn: sqlite3.Connection) -> dict[tuple[str, str], tuple[float, int]]:
    """Returns 30-day (median_unit_shipped, sample_n) keyed by (slug, region)."""
    cutoff = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=30)).isoformat()
    rows = conn.execute(
        "SELECT slug, region, shipped_total, unit_amount, shipping_known "
        "FROM listings WHERE is_trap = 0 AND last_seen >= ?",
        (cutoff,),
    ).fetchall()
    known_buckets: dict[tuple[str, str], list[float]] = {}
    all_buckets: dict[tuple[str, str], list[float]] = {}
    for slug, region, total, u_amt, ship_known in rows:
        amt = max(float(u_amt or 1.0), 0.01)
        val = float(total) / amt
        key = (slug, region)
        all_buckets.setdefault(key, []).append(val)
        if ship_known:
            known_buckets.setdefault(key, []).append(val)
    out: dict[tuple[str, str], tuple[float, int]] = {}
    for key, all_vals in all_buckets.items():
        vals = known_buckets.get(key) or all_vals
        out[key] = (round(statistics.median(vals), 4), len(vals))
    return out


def ingest_once(
    client_id: str,
    client_secret: str,
    campid: str,
    sort_mode: str = "auto",
    regions_filter: set[str] | None = None,
) -> int:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30.0)
    init_db(conn)

    token = get_ebay_oauth_token(client_id, client_secret)
    now_dt = dt.datetime.now(dt.timezone.utc)
    now = now_dt.isoformat()
    new_count = 0

    domain_map = {"US": "ebay.com/", "AU": "ebay.com.au/", "UK": "ebay.co.uk/", "DE": "ebay.de/"}
    country_map = {"US": "US", "AU": "AU", "UK": "GB", "DE": "DE"}
    fx_floor_scale = {"USD": 1.0, "GBP": 0.75, "AUD": 1.35, "EUR": 0.90}

    quota_hit = False
    ran_sorts: list[str] = []
    for region, mkt_id, expected_cur in MARKETPLACES:
        interval = REGION_INTERVAL_HOURS.get(region, 1)
        if regions_filter is not None:
            if region not in regions_filter:
                continue
        elif now_dt.hour % interval != 0:
            continue

        if sort_mode == "auto":
            reg_sort = "price" if ((now_dt.hour // interval) % 2 == 0) else "newlyListed"
        else:
            reg_sort = sort_mode
        ran_sorts.append(f"{region}:{reg_sort}")

        cc = country_map[region]
        req_dom = domain_map[region]
        cur_scale = fx_floor_scale.get(expected_cur, 1.0)
        zip_code = ZIP_MAP.get(region, "")
        for tgt in TARGETS:
            if tgt.get("regions") and region not in tgt["regions"]:
                continue
            base_min = float(tgt.get("min_price", 0))
            scaled_min = base_min * cur_scale if base_min > 0 else 0.0
            ref_id = f"cv-{region.lower()}-{tgt['tab']}-{tgt['slug']}"[:250]
            items = search_browse_api(
                token,
                mkt_id,
                cc,
                tgt["query"],
                campid,
                limit=100,
                min_price=scaled_min,
                category_ids=str(tgt.get("category_ids", "")),
                sort=reg_sort,
                conn=conn,
                ref_id=ref_id,
                zip_code=zip_code,
            )
            if items is None:
                quota_hit = True
                break
            fetch_ts = dt.datetime.now(dt.timezone.utc).isoformat()
            for it in items:
                item_id = it.get("itemId")
                title = (it.get("title") or "").strip()
                price_obj = it.get("price") or {}
                aff_url = it.get("itemAffiliateWebUrl") or it.get("itemWebUrl") or ""
                if not item_id or not title or not price_obj.get("value") or req_dom not in aff_url:
                    continue
                price = float(price_obj["value"])
                cur = price_obj.get("currency", expected_cur)
                if cur != expected_cur:
                    continue

                ship = 0.0
                ship_known = 0
                ship_opts = it.get("shippingOptions") or []
                if ship_opts and ship_opts[0].get("shippingCost", {}).get("value") is not None:
                    ship = float(ship_opts[0]["shippingCost"]["value"])
                    ship_known = 1

                total = round(price + ship, 2)
                cond = it.get("condition") or "Used"
                cond_id = str(it.get("conditionId") or "")
                seller_fb, seller_score = parse_seller_metrics(it.get("seller"))
                low_fb = seller_score is not None and seller_score < 5
                is_var = 1 if (it.get("itemGroupType") == "SELLER_DEFINED_VARIATIONS") else 0
                ingest_trap = 1 if (
                    TRAP_REGEX.search(title)
                    or (tgt["tab"] == "nodes" and NODE_TRAP_REGEX.search(title))
                    or cond_id == "7000"
                    or seller_fb < 95.0
                    or low_fb
                    or is_var
                ) else 0
                unit_amt = float(tgt["unit_amount"]) if tgt["unit_amount"] > 0 else 1.0

                existing = conn.execute(
                    "SELECT seller_score, is_trap, ingest_trap, is_variation, is_ended, ended_at FROM listings WHERE item_id = ?",
                    (item_id,),
                ).fetchone()
                if existing is not None:
                    eff_score = seller_score if seller_score is not None else existing[0]
                    old_low = existing[0] is not None and existing[0] < 5
                    new_low = eff_score is not None and eff_score < 5
                    old_ingest_trap = int(existing[2] or 0)
                    old_is_var = int(existing[3] or 0)
                    old_ended_at = existing[5]
                    clear_ended = (old_ended_at is None) or (fetch_ts > old_ended_at)
                    new_ended = 0 if clear_ended else int(existing[4] or 0)
                    new_ended_at = None if clear_ended else old_ended_at
                    needs_reaudit = (
                        (old_low != new_low)
                        or (old_ingest_trap != ingest_trap)
                        or (old_is_var != is_var)
                        or (ingest_trap == 1 and existing[1] == 0)
                    )
                    if needs_reaudit:
                        conn.execute(
                            "UPDATE listings SET price=?, shipping=?, shipping_known=?, shipped_total=?, condition=?, last_seen=?, affiliate_url=?, seller_score=?, ingest_trap=?, is_variation=?, is_ended=?, ended_at=?, ended_reason=CASE WHEN ? = 1 THEN NULL ELSE ended_reason END, audited=0 WHERE item_id=?",
                            (price, ship, ship_known, total, cond, now, aff_url, eff_score, ingest_trap, is_var, new_ended, new_ended_at, 1 if clear_ended else 0, item_id),
                        )
                    else:
                        conn.execute(
                            "UPDATE listings SET price=?, shipping=?, shipping_known=?, shipped_total=?, condition=?, last_seen=?, affiliate_url=?, seller_score=?, ingest_trap=?, is_variation=?, is_ended=?, ended_at=?, ended_reason=CASE WHEN ? = 1 THEN NULL ELSE ended_reason END WHERE item_id=?",
                            (price, ship, ship_known, total, cond, now, aff_url, eff_score, ingest_trap, is_var, new_ended, new_ended_at, 1 if clear_ended else 0, item_id),
                        )
                else:
                    conn.execute(
                        """INSERT INTO listings (
                            item_id, tab, subcat, region, currency, model, slug, title,
                            price, shipping, shipping_known, shipped_total, unit_amount, unit_label,
                            condition, affiliate_url, query, first_seen, last_seen,
                            audited, is_trap, seller_score, ingest_trap, is_variation
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            item_id, tgt["tab"], tgt["subcat"], region, cur,
                            tgt["model"], tgt["slug"], title,
                            price, ship, ship_known, total, unit_amt, tgt["unit_label"],
                            cond, aff_url, tgt["query"], now, now,
                            0, ingest_trap, seller_score, ingest_trap, is_var,
                        ),
                    )
                    new_count += 1
            conn.commit()
            time.sleep(0.25)
        if quota_hit:
            break
    conn.commit()
    conn.close()
    print(f"Ingest ({', '.join(ran_sorts) or 'none'}, limit=100): {new_count} new listings")
    return new_count
