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
import fcntl
import json
import os
import re
import sqlite3
import statistics
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from pathlib import Path

from build_site import main as build_site_main
from config_targets import MARKETPLACES, SLUG_SPECS, TARGETS
from deploy_cf_pages import deploy as deploy_cf_pages, load_env
from ebay_ingest import (
    DAILY_API_QUOTA_LIMIT,
    DB_PATH,
    NODE_TRAP_REGEX,
    TRAP_REGEX,
    _parse_iso_utc,
    compute_30d_medians,
    fetch_item_availability,
    get_ebay_oauth_token,
    ingest_once,
    init_db,
)
from llm_auditor import audit_pending

ROOT = Path(__file__).resolve().parent.parent
LISTINGS_JSON = Path(os.environ.get("CHEAPVRAM_LISTINGS_JSON", str(ROOT / "data" / "listings.json")))
DEFAULT_ENV = Path(os.environ.get("CHEAPVRAM_ENV", "/etc/cheapvram/cheapvram.env"))
LOCK_PATH = Path(os.environ.get("CHEAPVRAM_LOCK_PATH", "/run/lock/cheapvram.lock"))
HEALTH_QUOTA_WARN_THRESHOLD = 4600
HEALTH_COOLDOWN_HOURS = 6
BASE_UNIT_BY_QUERY = {t["query"]: float(t["unit_amount"] or 1.0) for t in TARGETS}

STORAGE_UNCONDITIONAL_TRAP = re.compile(
    r"\b(ohne\s+festplatte|ohne\s+hdd|ohne\s+ssd|without\s+(?:drive|hdd|ssd)|caddy\s+only|tray\s+only)\b",
    re.I,
)
STORAGE_ACCESSORY_PHRASE = re.compile(
    r"\b(adapter\s+rahmen|rahmen\s+caddy|caddy\s+tray|hdd\s+einschub|festplattenrahmen|wechselrahmen)\b",
    re.I,
)
STORAGE_TB_RE = re.compile(
    r"(?:\b|(?<=[xX×]))(\d+(?:[.,]\d+)?)\s*-?\s*TB(?!(?:\s*/\s*s\b|\s*ps\b|[A-Za-z]))",
    re.I,
)
STORAGE_GB_RE = re.compile(
    r"(?:\b|(?<=[xX×]))(\d{3,4})(?![0-9])\s*-?\s*GB(?!(?:\s*/\s*s\b|\s*ps\b|[A-Za-z]))",
    re.I,
)
STORAGE_NO_CAP_HARDWARE = re.compile(r"\b(backplane|bpn-|hdd\s+cage|drive\s+cage|expresscage)\b", re.I)
STORAGE_CADDY = re.compile(r"\b(caddy|tray|rahmen|einschub|sled)\b", re.I)
STORAGE_INCLUDED_PREFIX = re.compile(r"\b(?:with|w/|incl\.?|inkl\.?|mit)\s+(?:hdd\s+|ssd\s+|drive\s+)?$", re.I)


def parse_storage_capacity_tb(title: str) -> float | None:
    """Parse storage drive capacity in TB from a listing title, ignoring throughput rates."""
    m_tb = STORAGE_TB_RE.search(title)
    if m_tb:
        return float(m_tb.group(1).replace(",", "."))
    m_gb = STORAGE_GB_RE.search(title)
    if m_gb:
        return round(float(m_gb.group(1)) / 1000.0, 2)
    return None


def is_storage_accessory_trap(title: str, has_cap: bool) -> bool:
    """Return True if a storage listing is a non-drive accessory, backplane, cage, or empty caddy."""
    if STORAGE_UNCONDITIONAL_TRAP.search(title):
        return True
    m_acc = STORAGE_ACCESSORY_PHRASE.search(title)
    if m_acc and not STORAGE_INCLUDED_PREFIX.search(title[:m_acc.start()]):
        return True
    if not has_cap and STORAGE_NO_CAP_HARDWARE.search(title):
        return True
    m_cad = STORAGE_CADDY.search(title)
    if not has_cap and m_cad and not STORAGE_INCLUDED_PREFIX.search(title[:m_cad.start()]):
        return True
    return False

RAM_SLASH_VARIANT = re.compile(
    r"(?<![xX×\d])\b(?:4|8|16|32|64|128|256)\s*/\s*(?:8|16|32|64|128|256|384|512|768)(?:\s*/\s*(?:16|32|64|128|256|384|512|768))*\s*GB\b",
    re.I,
)
RAM_SPACE_VARIANT = re.compile(
    r"(?<![xX×\d])\b(?:4|8|16|32|64)\s+(?:8|16|32|64|128|256)\s+(?:16|32|64|128|256|384|512)\s*GB\b",
    re.I,
)
RAM_LIST_VARIANT = re.compile(
    r"\b(?:4|8|16|32|64)\s*GB[\s,/]+(?:8|16|32|64|128|256)\s*GB[\s,/]+(?:16|32|64|128|256|384|512)\s*GB\b",
    re.I,
)
RAM_EXPLICIT_TOTAL = re.compile(
    r"\b(?:insg\.?|insgesamt|gesamt|total)\s*[:=]?\s*(?:(4|8|16|32|64|128|192|256|384|512|768|1024)\s*GB|(1)\s*TB)\b",
    re.I,
)
RAM_KIT_NXM = re.compile(
    r"\b(\d{1,3})\s*[xX×]\s*-?\s*(?:[A-Za-z0-9+/.-]+\s+){0,3}?(2|4|8|16|32|64|128|192|256)\s*GB\b",
    re.I,
)
RAM_KIT_MXN = re.compile(
    r"\b(2|4|8|16|32|64|128|192|256)\s*GB\s*[xX×]\s*(\d{1,2})\b",
    re.I,
)
RAM_KIT_PAREN = re.compile(
    r"\(\s*(\d{1,2})\s*[xX×]\s*(2|4|8|16|32|64|128|192|256)\s*\)",
    re.I,
)
RAM_STANDALONE_CAP = re.compile(
    r"\b(?:(2|4|8|16|32|64|128|192|256|384|512|768|1024)\s*GB|(1)\s*TB)\b",
    re.I,
)
RAM_LOT_QTY = re.compile(
    r"\b(?:lot\s+of|qty\.?|quantity|pack\s+of|set\s+of)\s*(\d{1,2})\b|\b(\d{1,2})\s*(?:pcs|pieces|sticks|modules|dimms)\b",
    re.I,
)
RAM_DDR3_GEN = re.compile(r"\b(?:DDR3L?|PC\s*3L?)(?:\b|[-/])", re.I)
RAM_DDR4_EXPLICIT = re.compile(r"\bDDR4\b", re.I)
RAM_PC4_GEN = re.compile(r"\bPC\s*4(?:\b|[-/])", re.I)
RAM_DDR5_GEN = re.compile(r"\bDDR5\b", re.I)
RAM_OPTANE_NEGATION = re.compile(
    r"\b(?:non|not)[-\s\u2010-\u2015]+optane\b|\bcompatible\s+with\s+(?:intel\s+)?optane\b",
    re.I,
)
RAM_OPTANE_PMEM = re.compile(
    r"\b(?:optane|pmem|dcpmm|persistent\s+memory|nmb1xx\w*|nma1xx\w*|barlow\s+pass|apache\s+pass|crow\s+pass)\b",
    re.I,
)


def is_wrong_ram_gen(title: str, slug: str = "") -> str | None:
    """Return wrong-generation trap label if a DDR4/DDR5 listing title advertises an older generation."""
    if slug.startswith("ddr4-") and RAM_DDR3_GEN.search(title):
        return "TRAP: Wrong Gen (DDR3)"
    if slug.startswith("ddr5-") and (
        RAM_DDR3_GEN.search(title)
        or RAM_DDR4_EXPLICIT.search(title)
        or (RAM_PC4_GEN.search(title) and not RAM_DDR5_GEN.search(title))
    ):
        return "TRAP: Wrong Gen (DDR3/4)"
    return None


def _has_mult_prefix(title: str, start: int) -> bool:
    return bool(re.search(r"\d\s*[xX×]\s*$", title[:start]))


def parse_ram_spec(title: str, subcat: str, base_unit: float, slug: str = "") -> dict:
    """Reconcile RAM capacity, kit breakdown, memory type (RDIMM/LRDIMM/ECC/3DS), and traps."""
    trap_reasons: list[str] = []
    is_trap = False
    has_ecc = 0
    mem_type_badge = ""
    cap_badge = ""

    is_non_ecc = bool(re.search(r"\bnone?[-\s\u2010-\u2015]?ecc\b|\bno[-\s\u2010-\u2015]?ecc\b", title, re.I))
    if ("ecc" in subcat or "rdimm" in subcat) and is_non_ecc:
        is_trap = True
        trap_reasons.append("TRAP: Non-ECC")

    wrong_gen = is_wrong_ram_gen(title, slug)
    if wrong_gen:
        is_trap = True
        trap_reasons.append(wrong_gen)

    clean_for_optane = RAM_OPTANE_NEGATION.sub(" ", title)
    if RAM_OPTANE_PMEM.search(clean_for_optane):
        is_trap = True
        trap_reasons.append("TRAP: Optane PMem (Not DRAM)")

    clean_for_type = re.sub(
        r"\b(?:not|non)[-\s\u2010-\u2015]+(?:lrdimm|rdimm|registered|pc[345]l?-\d{4,5}[a-z]?(?:-[rl][a-z0-9]*)?)\b",
        " ",
        title,
        flags=re.I,
    )
    has_lrdimm = bool(re.search(r"\bLRDIMM\b", clean_for_type, re.I))
    has_rdimm = bool(re.search(r"\bRDIMM\b", clean_for_type, re.I))
    has_registered = bool(re.search(r"\bregistered\b", clean_for_type, re.I))
    has_pc_rl = bool(
        re.search(
            r"\bPC[345]L?-\d{5}[RL]\b|\bPC[345]L?-\d{4}[A-Z]?-[RL][A-Z0-9]*\b",
            clean_for_type,
            re.I,
        )
    )
    if has_lrdimm and has_rdimm:
        is_trap = True
        trap_reasons.append("TRAP: Contradictory Spec")

    if "udimm" in subcat and (has_lrdimm or has_rdimm or has_registered or has_pc_rl):
        is_trap = True
        trap_reasons.append("TRAP: Registered (RDIMM/LRDIMM)")
    elif has_lrdimm:
        mem_type_badge = "LRDIMM (Server Only!)"
        has_ecc = 1
    elif "rdimm" in subcat or has_rdimm:
        mem_type_badge = "RDIMM (Server Only!)"
        has_ecc = 1
    elif not is_non_ecc and ("ecc_udimm" in subcat or re.search(r"\bECC\b", title, re.I)):
        mem_type_badge = "ECC UDIMM"
        has_ecc = 1

    is_3ds = bool(re.search(r"\b3DS\b|\b[248]S[24]Rx\d+\b", title, re.I))
    clean_es = re.sub(
        r"\b(?:not|non)[-\s\u2010-\u2015]+(?:eng\.?|engineering)[-\s\u2010-\u2015]+samples?\b",
        " ",
        title,
        flags=re.I,
    )
    is_eng_sample = bool(
        re.search(r"\b(?:eng\.?|engineering)[-\s\u2010-\u2015]+samples?\b", clean_es, re.I)
    )

    # Collect kit spans (NxMGB, MGBxN, and unitless parenthesized N x M)
    kit_matches: list[tuple[int, int, int, int]] = []
    occupied_spans: list[tuple[int, int]] = []

    def _overlaps(s: int, e: int) -> bool:
        return any(not (e <= os_ or s >= oe_) for os_, oe_ in occupied_spans)

    for m in RAM_KIT_NXM.finditer(title):
        q, stick = int(m.group(1)), int(m.group(2))
        if 1 <= q <= 128 and not _overlaps(m.start(), m.end()):
            kit_matches.append((m.start(), m.end(), q, stick))
            occupied_spans.append((m.start(), m.end()))
    for m in RAM_KIT_MXN.finditer(title):
        stick, q = int(m.group(1)), int(m.group(2))
        if 1 <= q <= 64 and not _overlaps(m.start(), m.end()):
            kit_matches.append((m.start(), m.end(), q, stick))
            occupied_spans.append((m.start(), m.end()))
    for m in RAM_KIT_PAREN.finditer(title):
        q, stick = int(m.group(1)), int(m.group(2))
        if 1 <= q <= 64 and not _overlaps(m.start(), m.end()):
            kit_matches.append((m.start(), m.end(), q, stick))
            occupied_spans.append((m.start(), m.end()))

    m_exp = RAM_EXPLICIT_TOTAL.search(title)
    explicit_total = (int(m_exp.group(1)) if m_exp.group(1) else 1024) if m_exp else None

    standalone_caps: list[tuple[int, int, int]] = []
    for m in RAM_STANDALONE_CAP.finditer(title):
        if _overlaps(m.start(), m.end()):
            continue
        cap_val = int(m.group(1)) if m.group(1) else 1024
        standalone_caps.append((m.start(), m.end(), cap_val))

    m_lot = RAM_LOT_QTY.search(title)
    lot_qty = int(m_lot.group(1) or m_lot.group(2)) if m_lot else None
    if lot_qty is not None and not (2 <= lot_qty <= 64):
        lot_qty = None

    amt = float(base_unit)
    stick_gb = 0.0

    if len(kit_matches) > 1:
        unique_kits = list(dict.fromkeys((q, s) for _, _, q, s in kit_matches))
        distinct_caps = {c for _, _, c in standalone_caps}
        if len(unique_kits) == 1 and (
            (explicit_total is not None and explicit_total == unique_kits[0][0] * unique_kits[0][1])
            or (unique_kits[0][0] * unique_kits[0][1] in distinct_caps)
        ):
            kit_matches = [kit_matches[0]]

    if len(kit_matches) == 1:
        _, _, qty, stick = kit_matches[0]
        kit_total = qty * stick
        distinct_caps = {c for _, _, c in standalone_caps}
        if explicit_total is not None and explicit_total != kit_total:
            is_trap = True
            trap_reasons.append("TRAP: Contradictory Spec")
        elif any(c != kit_total and c != stick for c in distinct_caps):
            is_trap = True
            trap_reasons.append("TRAP: Contradictory Spec")
        elif lot_qty is not None and lot_qty != qty:
            is_trap = True
            trap_reasons.append("TRAP: Contradictory Spec")
        stick_gb = float(stick)
        amt = float(kit_total)
        cap_badge = f"{int(amt)}GB Total ({qty}x{stick}GB)"
    elif len(kit_matches) > 1:
        total_sum = sum(q * s for _, _, q, s in kit_matches)
        qty_sum = sum(q for _, _, q, _ in kit_matches)
        distinct_caps = {c for _, _, c in standalone_caps}
        if (explicit_total is not None and explicit_total != total_sum) or (
            distinct_caps and total_sum not in distinct_caps
        ) or (lot_qty is not None and lot_qty != qty_sum):
            is_trap = True
            trap_reasons.append("TRAP: Contradictory Spec")
        amt = float(total_sum)
        stick_gb = float(max(s for _, _, _, s in kit_matches))
        cap_badge = f"{int(amt)}GB Mixed Kit"
    else:
        m_sl = RAM_SLASH_VARIANT.search(title)
        m_sp = RAM_SPACE_VARIANT.search(title)
        m_ls = RAM_LIST_VARIANT.search(title)
        if (
            (m_sl and not _has_mult_prefix(title, m_sl.start()))
            or (m_sp and not _has_mult_prefix(title, m_sp.start()))
            or m_ls
        ):
            is_trap = True
            trap_reasons.append("TRAP: Multi-Variant")

        if explicit_total is not None and not standalone_caps:
            amt = float(explicit_total)
            stick_gb = amt
            if not is_trap:
                cap_badge = f"{int(amt)}GB Total"
        elif explicit_total is not None and standalone_caps:
            distinct_caps = sorted({c for _, _, c in standalone_caps} | {explicit_total})
            if len(distinct_caps) == 2 and lot_qty is not None and lot_qty * distinct_caps[0] == distinct_caps[1]:
                amt = float(distinct_caps[1])
                stick_gb = float(distinct_caps[0])
                cap_badge = f"{int(amt)}GB Lot ({lot_qty}x{distinct_caps[0]}GB)"
            elif len(distinct_caps) == 1:
                amt = float(explicit_total)
                stick_gb = amt
                cap_badge = f"{int(amt)}GB Total"
            else:
                is_trap = True
                trap_reasons.append("TRAP: Contradictory Spec")
                amt = float(explicit_total)
                stick_gb = amt
        elif standalone_caps:
            distinct_caps = sorted({c for _, _, c in standalone_caps})
            if len(distinct_caps) == 2 and lot_qty is not None and lot_qty * distinct_caps[0] == distinct_caps[1]:
                amt = float(distinct_caps[1])
                stick_gb = float(distinct_caps[0])
                cap_badge = f"{int(amt)}GB Lot ({lot_qty}x{distinct_caps[0]}GB)"
            elif len(distinct_caps) > 1:
                is_trap = True
                trap_reasons.append("TRAP: Contradictory Spec")
                amt = float(standalone_caps[0][2])
                stick_gb = amt
            else:
                cap_val = standalone_caps[0][2]
                stick_gb = float(cap_val)
                amt = float(cap_val)
                already_total = bool(
                    re.search(rf"\b(?:{cap_val}\s*GB|1\s*TB)\s*(?:kit|total|lot|pack|set)\b", title, re.I)
                )
                if lot_qty is not None and not already_total:
                    amt = float(lot_qty * cap_val)
                    cap_badge = f"{int(amt)}GB Lot ({lot_qty}x{cap_val}GB)"
                elif cap_val >= 192:
                    cap_badge = f"{cap_val}GB Kit"
        else:
            is_trap = True
            trap_reasons.append("TRAP: Unclear Capacity")
            stick_gb = float(base_unit)
            amt = float(base_unit)

    return {
        "unit_amount": amt,
        "stick_gb": stick_gb,
        "is_trap": is_trap,
        "trap_reasons": list(dict.fromkeys(trap_reasons)),
        "mem_type_badge": mem_type_badge,
        "is_3ds": is_3ds,
        "is_eng_sample": is_eng_sample,
        "cap_badge": cap_badge,
        "has_ecc": has_ecc,
    }


def deterministic_audit(medians: dict[tuple[str, str], tuple[float, int]] | None = None) -> int:
    """Pure-Python spec & trap parser (zero GenAI calls, EPN-compliant)."""
    if not DB_PATH.exists():
        return 0
    conn = sqlite3.connect(DB_PATH, timeout=30.0)
    init_db(conn)
    rows = conn.execute(
        "SELECT item_id, tab, subcat, region, slug, query, title, shipped_total, unit_amount, condition, is_trap, seller_score, ingest_trap, is_variation "
        "FROM listings WHERE audited = 0"
    ).fetchall()

    updated = 0
    for item_id, tab, subcat, region, slug, query, title, total, unit_amt, condition, pre_trap, seller_score, ingest_trap, is_variation in rows:
        is_trap = 1 if (
            pre_trap
            or ingest_trap
            or is_variation
            or TRAP_REGEX.search(title)
            or (tab == "nodes" and NODE_TRAP_REGEX.search(title))
        ) else 0
        amt = BASE_UNIT_BY_QUERY.get(query, float(unit_amt or 1.0))
        stick_gb = 0.0
        badges: list[str] = []
        has_psu = 0
        has_ecc = 0

        if is_variation:
            badges.insert(0, "TRAP: Multi-Variant")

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
            ram_res = parse_ram_spec(title, subcat, amt, slug=slug)
            amt = ram_res["unit_amount"]
            stick_gb = ram_res["stick_gb"]
            has_ecc = ram_res["has_ecc"]
            if ram_res["is_trap"]:
                is_trap = 1
            for tr in reversed(ram_res["trap_reasons"]):
                if tr not in badges:
                    badges.insert(0, tr)
            if ram_res["mem_type_badge"]:
                badges.append(ram_res["mem_type_badge"])
            if ram_res["is_3ds"]:
                badges.append("3DS")
            if ram_res.get("is_eng_sample"):
                badges.append("Engineering Sample")
            if ram_res["cap_badge"]:
                badges.append(ram_res["cap_badge"])
        elif tab == "storage":
            parsed_tb = parse_storage_capacity_tb(title)
            has_cap = parsed_tb is not None
            if is_storage_accessory_trap(title, has_cap):
                is_trap = 1
                badges.insert(0, "TRAP: Drive Caddy/Accessory")
            if parsed_tb is not None:
                amt = parsed_tb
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

        traps = [b for b in badges if b.upper().startswith("TRAP:")]
        non_traps = [b for b in badges if not b.upper().startswith("TRAP:") and b != "Brand New"]
        brand_new = ["Brand New"] if "Brand New" in badges else []
        ordered_badges = list(dict.fromkeys(traps + non_traps + brand_new))[:5]

        conn.execute(
            "UPDATE listings SET audited=1, is_trap=?, unit_amount=?, stick_gb=?, badges_json=?, ai_note=?, has_psu=?, has_ecc=? WHERE item_id=?",
            (is_trap, amt, stick_gb, json.dumps(ordered_badges), note, has_psu, has_ecc, item_id),
        )
        updated += 1

    conn.commit()
    conn.close()
    return updated


def _select_hero_candidates(
    conn: sqlite3.Connection,
    cutoff_6h: str,
    medians: dict[tuple[str, str], tuple[float, int]] | None = None,
    max_initial: int = 12,
) -> list[tuple[str, float, float, float, float, str | None]]:
    """Select top 2 US heroes per tab + US ddr4_rdimm + US RAM >=256GB, plus >=25% discount bargains up to max_initial."""
    candidates: list[tuple[str, float, float, float, float, str | None]] = []
    seen: set[str] = set()
    base_where = (
        "FROM listings WHERE audited = 1 AND is_trap = 0 AND is_ended = 0 "
        "AND region = 'US' AND last_seen >= ? "
        "AND shipped_total IS NOT NULL AND unit_amount IS NOT NULL AND unit_amount > 0 "
    )
    order_sql = "ORDER BY (shipped_total / MAX(unit_amount, 0.01)) ASC, shipped_total ASC, item_id ASC LIMIT 12"

    buckets: list[str] = [
        base_where + "AND tab = 'gpus' " + order_sql,
        base_where + "AND tab = 'ram' " + order_sql,
        base_where + "AND tab = 'storage' " + order_sql,
        base_where + "AND tab = 'nodes' " + order_sql,
        base_where + "AND tab = 'ram' AND subcat = 'ddr4_rdimm' " + order_sql,
        base_where + "AND tab = 'ram' AND unit_amount >= 256 " + order_sql,
    ]
    for sql_tail in buckets:
        if len(candidates) >= max_initial:
            break
        rows = conn.execute(
            "SELECT item_id, price, shipping, shipped_total, unit_amount, stick_gb, availability_checked_at " + sql_tail,
            (cutoff_6h,),
        ).fetchall()
        clone_counts: dict[tuple[float, float, float], int] = {}
        picked = 0
        for item_id, price, ship, shipped_total, unit_amount, stick_gb, avail_chk in rows:
            ck = (float(unit_amount or 0), float(stick_gb or 0), round(float(shipped_total or 0), 2))
            if clone_counts.get(ck, 0) >= 2:
                continue
            clone_counts[ck] = clone_counts.get(ck, 0) + 1
            if item_id not in seen:
                seen.add(item_id)
                candidates.append((item_id, float(price), float(ship), float(shipped_total), float(unit_amount), avail_chk))
                if len(candidates) >= max_initial:
                    break
            picked += 1
            if picked >= 2:
                break

    if len(candidates) < max_initial and medians:
        stale_cutoff = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=60)).isoformat()
        disc_rows = conn.execute(
            "SELECT item_id, slug, price, shipping, shipped_total, unit_amount, last_seen, availability_checked_at "
            + base_where,
            (cutoff_6h,),
        ).fetchall()
        bargains: list[tuple[float, int, float, str, float, float, float, float, str | None]] = []
        for item_id, slug, price, ship, shipped_total, unit_amount, last_seen_ts, avail_chk in disc_rows:
            if item_id in seen:
                continue
            unit_med, sample_n = medians.get((slug, "US"), (0.0, 0))
            if sample_n < 10 or unit_med <= 0:
                continue
            u_price = float(shipped_total) / max(float(unit_amount), 0.01)
            disc_pct = (unit_med - u_price) / unit_med
            if disc_pct >= 0.25:
                is_stale = 1 if (last_seen_ts and last_seen_ts < stale_cutoff) else 0
                bargains.append((disc_pct, is_stale, float(shipped_total), item_id, float(price), float(ship), float(shipped_total), float(unit_amount), avail_chk))
        bargains.sort(key=lambda x: (-x[0], -x[1], x[2], x[3]))
        for _dp, _st, _tot, item_id, price, ship, shipped_total, unit_amount, avail_chk in bargains:
            if len(candidates) >= max_initial:
                break
            seen.add(item_id)
            candidates.append((item_id, price, ship, shipped_total, unit_amount, avail_chk))

    return candidates


def verify_hero_listings(
    client_id: str,
    client_secret: str,
    max_checks: int = 15,
    cooldown_minutes: int = 45,
    fetcher=None,
    medians: dict[tuple[str, str], tuple[float, int]] | None = None,
) -> dict[str, int]:
    """Verify live availability of top US hero listings via Browse getItem within bounded budget."""
    stats = {"checked": 0, "ended": 0, "updated": 0, "unknown": 0}
    if not DB_PATH.exists() or max_checks <= 0:
        return stats
    conn = sqlite3.connect(DB_PATH, timeout=30.0)
    init_db(conn)
    if medians is None:
        medians = compute_30d_medians(conn)

    token: str | None = None
    if fetcher is None:
        if not client_id or not client_secret:
            conn.close()
            return stats
        try:
            token = get_ebay_oauth_token(client_id, client_secret)
        except Exception as e:
            print(f"[WARN] Hero OAuth failed (non-fatal): {e}")
            conn.close()
            return stats

    now_dt = dt.datetime.now(dt.timezone.utc)
    cutoff_6h = (now_dt - dt.timedelta(hours=6)).isoformat()
    cooldown_td = dt.timedelta(minutes=cooldown_minutes)
    checked_this_run: set[str] = set()
    auth_errors = 0

    while stats["checked"] < max_checks:
        candidates = _select_hero_candidates(conn, cutoff_6h, medians=medians)
        progressed = False
        for item_id, old_price, old_ship, old_total, _u_amt, avail_chk in candidates:
            if stats["checked"] >= max_checks:
                break
            if item_id in checked_this_run:
                continue
            chk_dt = _parse_iso_utc(avail_chk)
            if chk_dt is not None and (now_dt - chk_dt) < cooldown_td:
                continue

            checked_this_run.add(item_id)
            res = (
                fetcher(item_id, conn)
                if fetcher is not None
                else fetch_item_availability(token or "", item_id, conn)
            )
            state = res.get("state", "unknown")
            if state in ("quota_denied", "rate_limited"):
                conn.close()
                return stats
            if state == "auth_error":
                auth_errors += 1
                stats["checked"] += 1
                stats["unknown"] += 1
                if auth_errors >= 2:
                    conn.close()
                    return stats
                continue

            auth_errors = 0
            stats["checked"] += 1
            now_iso = dt.datetime.now(dt.timezone.utc).isoformat()

            if state == "ended":
                conn.execute(
                    "UPDATE listings SET is_ended=1, ended_at=?, ended_reason=?, availability_checked_at=? WHERE item_id=?",
                    (now_iso, res.get("reason", "unavailable"), now_iso, item_id),
                )
                conn.commit()
                stats["ended"] += 1
                progressed = True
                break
            elif state == "live":
                new_price = res.get("price") if res.get("price") is not None else old_price
                if res.get("shipping") is not None:
                    new_ship = float(res["shipping"])
                    ship_known_sql = ", shipping_known=1"
                else:
                    new_ship = old_ship
                    ship_known_sql = ""
                new_total = round(float(new_price) + float(new_ship), 2)
                conn.execute(
                    f"UPDATE listings SET price=?, shipping=?, shipped_total=?, is_ended=0, ended_at=NULL, ended_reason=NULL, availability_checked_at=?, last_confirmed_live_at=?{ship_known_sql} WHERE item_id=?",
                    (float(new_price), float(new_ship), new_total, now_iso, now_iso, item_id),
                )
                conn.commit()
                if abs(new_total - old_total) > 0.01:
                    stats["updated"] += 1
                    if new_total > old_total:
                        progressed = True
                        break
            else:
                conn.execute(
                    "UPDATE listings SET availability_checked_at=? WHERE item_id=?",
                    (now_iso, item_id),
                )
                conn.commit()
                stats["unknown"] += 1
        if not progressed:
            break

    conn.close()
    return stats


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
        "affiliate_url, query, has_psu, has_ecc, stick_gb, shipping_known, "
        "last_seen, last_confirmed_live_at "
    )

    def _rdimm_clone_key(row: tuple) -> tuple[float, float | None, float]:
        stick_val = None if row[20] is None else round(float(row[20]), 2)
        shipped_val = round(float(row[7] or 0) + float(row[8] or 0), 2)
        return (round(float(row[9] or 0), 2), stick_val, shipped_val)

    rows = []
    seen_ids: set[str] = set()
    rdimm_clones: dict[str, dict[tuple[float, float | None, float], int]] = {}
    buckets = conn.execute("SELECT DISTINCT query, region FROM listings WHERE audited = 1").fetchall()
    for query, region in buckets:
        primary_cutoff = cutoff_12h if region in ("UK", "DE") else cutoff_6h
        reg_clones = rdimm_clones.setdefault(region, {})

        def _fetch_bucket(cutoff_iso: str) -> tuple[list[tuple], dict[tuple[float, float | None, float], int]]:
            picked: list[tuple] = []
            local_clones: dict[tuple[float, float | None, float], int] = {}
            cur = conn.execute(
                cols
                + "FROM listings WHERE audited = 1 AND is_trap = 0 AND is_ended = 0 AND query = ? AND region = ? AND last_seen >= ? "
                + "ORDER BY (shipped_total / MAX(unit_amount, 0.01)) ASC, shipped_total ASC, item_id ASC",
                (query, region, cutoff_iso),
            )
            for br in cur:
                if br[0] in seen_ids:
                    continue
                if br[1] == "ram" and br[11] == "ddr4_rdimm":
                    ck = _rdimm_clone_key(br)
                    if reg_clones.get(ck, 0) + local_clones.get(ck, 0) >= 2:
                        continue
                    local_clones[ck] = local_clones.get(ck, 0) + 1
                picked.append(br)
                if len(picked) >= 8:
                    break
            return picked, local_clones

        b_rows, lc = _fetch_bucket(primary_cutoff)
        if len(b_rows) < 2:
            b_rows, lc = _fetch_bucket(cutoff_24h)
        if not b_rows:
            b_rows, lc = _fetch_bucket(cutoff_7d)
        for ck, cnt in lc.items():
            reg_clones[ck] = reg_clones.get(ck, 0) + cnt
        for br in b_rows:
            seen_ids.add(br[0])
            rows.append(br)

    ram_slices = (
        "stick_gb = 32",
        "stick_gb >= 64",
        "unit_amount >= 256",
        "unit_amount >= 512",
        "stick_gb >= 32 AND unit_amount >= 256",
        "stick_gb >= 64 AND unit_amount >= 256",
    )
    active_regions = [r[0] for r in conn.execute("SELECT DISTINCT region FROM listings WHERE audited = 1").fetchall()]
    for region in active_regions:
        primary_cutoff = cutoff_12h if region in ("UK", "DE") else cutoff_6h
        reg_clones = rdimm_clones.setdefault(region, {})
        for slice_cond in ram_slices:
            bonus_cur = conn.execute(
                cols
                + "FROM listings WHERE audited = 1 AND is_trap = 0 AND is_ended = 0 AND tab = 'ram' AND subcat = 'ddr4_rdimm' "
                + "AND shipped_total IS NOT NULL AND unit_amount IS NOT NULL AND unit_amount > 0 "
                + f"AND region = ? AND last_seen >= ? AND ({slice_cond}) "
                + "ORDER BY (shipped_total / MAX(unit_amount, 0.01)) ASC, shipped_total ASC, item_id ASC",
                (region, primary_cutoff),
            )
            added = 0
            for br in bonus_cur:
                if br[0] in seen_ids:
                    continue
                ck = _rdimm_clone_key(br)
                if reg_clones.get(ck, 0) >= 2:
                    continue
                reg_clones[ck] = reg_clones.get(ck, 0) + 1
                seen_ids.add(br[0])
                rows.append(br)
                added += 1
                if added >= 5:
                    break

    for tr in conn.execute(
        cols + "FROM listings WHERE audited = 1 AND is_trap = 1 ORDER BY last_seen DESC LIMIT 15"
    ).fetchall():
        if tr[0] not in seen_ids:
            seen_ids.add(tr[0])
            rows.append(tr)
    conn.close()

    out = []
    for r in rows:
        (
            item_id, tab, region, cur, model, slug, title, price, ship,
            u_amt, u_lbl, subcat, cond, b_json, is_trap, note, aff_url, query, psu, ecc, stick_gb, ship_known,
            last_seen, last_confirmed_live_at,
        ) = r
        amt_safe = max(float(u_amt or 1.0), 0.01)
        unit_med, sample_n = medians.get((slug, region), ((float(price) + float(ship)) / amt_safe, 0))
        spec_info = SLUG_SPECS.get(slug, {})
        badges = json.loads(b_json or "[]")
        if any("Non-ECC" in b for b in badges):
            badges = [b for b in badges if b != "ECC UDIMM"]
        dt_candidates = [d for d in (_parse_iso_utc(last_seen), _parse_iso_utc(last_confirmed_live_at)) if d is not None]
        seen_ts = int(max(dt_candidates).timestamp()) if dt_candidates else None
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
            "badges": badges,
            "is_trap": bool(is_trap),
            "ai_note": note,
            "affiliate_url": aff_url,
            "query": query,
            "has_psu": bool(psu),
            "has_ecc": bool(ecc),
            "seen_ts": seen_ts,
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
        "FROM listings WHERE audited = 1 AND is_trap = 0 AND is_ended = 0 AND last_seen >= ?",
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


def _safe_warn(msg: str) -> None:
    try:
        print(msg)
    except Exception:
        pass


def _sanitize_error_summary(exc: BaseException, context: str) -> str:
    """Return a concise, secret-safe error description (no URLs, tokens, or raw response bodies)."""
    exc_name = type(exc).__name__
    if isinstance(exc, urllib.error.HTTPError):
        reason = getattr(exc, "reason", "") or ""
        return f"{context}: HTTP {exc.code} {reason}".strip()[:300]
    if isinstance(exc, SystemExit):
        return f"{context}: SystemExit({exc.code!r})"[:300]
    raw = str(exc) or ""
    cleaned = re.sub(r"https?://\S+", "<redacted-url>", raw)
    cleaned = re.sub(r"(?i)\b(bearer|token|key|secret|password)\s*[:=]?\s*\S+", r"\1=<redacted>", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if len(cleaned) > 220:
        cleaned = cleaned[:220] + "..."
    return f"{context}: {exc_name}" + (f" ({cleaned})" if cleaned else "")


def _resolve_health_state_path(state_path: Path | None = None) -> Path:
    if state_path is not None:
        return state_path
    override = os.environ.get("CHEAPVRAM_HEALTH_STATE_PATH", "").strip()
    if override:
        return Path(override)
    return DB_PATH.parent / ".health_alert_state.json"


def _with_discord_wait(webhook_url: str) -> str:
    parts = urllib.parse.urlsplit(webhook_url)
    if "discord.com" not in parts.netloc.lower() and "discordapp.com" not in parts.netloc.lower():
        return webhook_url
    q = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    if not any(k == "wait" for k, _ in q):
        q.append(("wait", "true"))
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, urllib.parse.urlencode(q), parts.fragment))


def _default_health_sender(webhook_url: str, payload: dict, timeout: float = 5.0) -> bool:
    target = _with_discord_wait(webhook_url)
    req = urllib.request.Request(
        target,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "User-Agent": "CheapVRAM-Health/1.0",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return 200 <= resp.status < 300


def _load_health_state(state_path: Path) -> dict[str, str]:
    try:
        if state_path.exists():
            data = json.loads(state_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {str(k): str(v) for k, v in data.items()}
    except Exception:
        pass
    return {}


def _save_health_state(state_path: Path, state: dict[str, str]) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{state_path.name}.", suffix=".tmp", dir=str(state_path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(state, indent=2, sort_keys=True))
        os.replace(tmp_name, state_path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def send_health_alert(
    alert_key: str,
    summary: str,
    *,
    webhook_url: str | None = None,
    state_path: Path | None = None,
    cooldown_hours: float = HEALTH_COOLDOWN_HOURS,
    now_dt: dt.datetime | None = None,
    sender=None,
) -> bool:
    """Send a failure-only webhook alert with persisted per-key cooldown. Strictly non-fatal."""
    try:
        url = (webhook_url if webhook_url is not None else os.environ.get("HEALTH_WEBHOOK_URL", "")).strip()
        if not url:
            return False
        now = now_dt or dt.datetime.now(dt.timezone.utc)
        spath = _resolve_health_state_path(state_path)
        state = _load_health_state(spath)
        last_iso = state.get(alert_key)
        if last_iso:
            last_dt = _parse_iso_utc(last_iso)
            if last_dt is not None and (now - last_dt) < dt.timedelta(hours=cooldown_hours):
                return False

        msg = (
            f"🚨 **CheapVRAM Health Alert (`{alert_key}`)**\n"
            f"{summary.strip()[:1600]}\n"
            f"*(UTC: `{now.strftime('%Y-%m-%dT%H:%M:%SZ')}` · {int(cooldown_hours)}h cooldown)*"
        )[:1900]
        send_fn = sender if sender is not None else _default_health_sender
        ok = bool(send_fn(url, {"content": msg, "allowed_mentions": {"parse": []}}))
        if ok:
            state[alert_key] = now.isoformat()
            try:
                _save_health_state(spath, state)
            except Exception as e:
                _safe_warn(f"[WARN] Could not persist health alert state (non-fatal): {type(e).__name__}")
        return ok
    except Exception as e:
        _safe_warn(f"[WARN] Health alert failed (non-fatal, key={alert_key}): {type(e).__name__}")
        return False


def check_post_export_health(
    *,
    skip_ingest: bool,
    regions_filter: set[str] | None,
    db_path: Path | None = None,
    listings_json: Path | None = None,
    webhook_url: str | None = None,
    state_path: Path | None = None,
    quota_threshold: int = HEALTH_QUOTA_WARN_THRESHOLD,
    now_dt: dt.datetime | None = None,
    sender=None,
) -> list[str]:
    """Check daily API quota and zero-clean-listing regions after export. Strictly non-fatal."""
    fired: list[str] = []
    if skip_ingest:
        return fired

    now = now_dt or dt.datetime.now(dt.timezone.utc)
    dpath = db_path if db_path is not None else DB_PATH
    has_db_rows = False

    # 1) Daily API quota check (independent try/except)
    try:
        if dpath.exists():
            conn = sqlite3.connect(dpath, timeout=30.0)
            try:
                day_utc = now.strftime("%Y-%m-%d")
                row = conn.execute("SELECT calls FROM api_quota WHERE day_utc = ?", (day_utc,)).fetchone()
                calls = int(row[0]) if row else 0
                cnt_row = conn.execute("SELECT COUNT(*) FROM listings").fetchone()
                has_db_rows = bool(cnt_row and cnt_row[0] > 0)
            finally:
                conn.close()
            if calls >= quota_threshold:
                if send_health_alert(
                    "quota_high",
                    f"Daily eBay API quota at `{calls}/{DAILY_API_QUOTA_LIMIT}` (>= `{quota_threshold}` threshold).",
                    webhook_url=webhook_url,
                    state_path=state_path,
                    now_dt=now,
                    sender=sender,
                ):
                    fired.append("quota_high")
    except Exception as e:
        _safe_warn(f"[WARN] Health quota check failed (non-fatal): {type(e).__name__}")

    # 2) Unexpected 0 clean listings in active regions (independent try/except)
    try:
        lpath = listings_json if listings_json is not None else LISTINGS_JSON
        if lpath.exists():
            items = json.loads(lpath.read_text(encoding="utf-8"))
            clean_items = [it for it in items if not it.get("is_trap")]
            if not clean_items:
                if has_db_rows:
                    if send_health_alert(
                        "zero_export_all",
                        "Exported `0` clean listings across all regions despite populated database.",
                        webhook_url=webhook_url,
                        state_path=state_path,
                        now_dt=now,
                        sender=sender,
                    ):
                        fired.append("zero_export_all")
            else:
                counts: dict[str, int] = {}
                for it in clean_items:
                    reg = str(it.get("region") or "").upper()
                    counts[reg] = counts.get(reg, 0) + 1
                expected = [r for r, _, _ in MARKETPLACES]
                if regions_filter:
                    expected = [r for r in expected if r in regions_filter]
                for reg in expected:
                    if counts.get(reg, 0) == 0:
                        key = f"zero_region:{reg}"
                        if send_health_alert(
                            key,
                            f"Exported `0` clean listings for active region `{reg}` (total clean exported: `{len(clean_items)}`).",
                            webhook_url=webhook_url,
                            state_path=state_path,
                            now_dt=now,
                            sender=sender,
                        ):
                            fired.append(key)
    except Exception as e:
        _safe_warn(f"[WARN] Health export check failed (non-fatal): {type(e).__name__}")

    return fired


@contextmanager
def pipeline_lock():
    """Acquire an exclusive lock shared between systemd timer runs and manual migrations."""
    lock_file = LOCK_PATH
    try:
        lock_file.parent.mkdir(parents=True, exist_ok=True)
        fh = open(lock_file, "w")
    except OSError:
        lock_file = Path("/tmp/cheapvram.lock")
        fh = open(lock_file, "w")
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        yield lock_file
    finally:
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        fh.close()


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
        health_status = "SET" if os.environ.get("HEALTH_WEBHOOK_URL", "").strip() else "OFF"
        print(f"Dry-check OK | mode={mode} | env={env_path} | eBay keys={'SET' if (ebay_id and ebay_sec) else 'PENDING'} | CF Pages={'SET' if os.environ.get('CF_API_TOKEN') else 'MISSING'} | HealthAlert={health_status}")
        return

    with pipeline_lock():
        new_items = 0
        reg_filter = {r.strip().upper() for r in args.regions.split(",") if r.strip()} if args.regions else None
        if not args.skip_ingest:
            if not ebay_id or not ebay_sec:
                print("EBAY_CLIENT_ID / EBAY_CLIENT_SECRET not set yet — skipping live ingest (waiting for eBay Dev approval).")
                sys.exit(0)
            try:
                new_items = ingest_once(ebay_id, ebay_sec, campid, sort_mode=args.sort, regions_filter=reg_filter)
            except Exception as e:
                send_health_alert("ingest_fail", _sanitize_error_summary(e, "eBay ingest/OAuth failed"))
                raise

        conn = sqlite3.connect(DB_PATH, timeout=30.0)
        init_db(conn)
        medians = compute_30d_medians(conn)
        conn.close()

        if args.use_llm:
            audited = audit_pending(primary_llm, fallback_llm, sniper_hook, medians)
        else:
            audited = deterministic_audit(medians)

        hero_stats = {"checked": 0, "ended": 0, "updated": 0, "unknown": 0}
        if not args.skip_ingest and ebay_id and ebay_sec:
            hero_stats = verify_hero_listings(ebay_id, ebay_sec, medians=medians)

        snaps = record_daily_snapshot()
        exported = export_listings_json(medians)
        print(
            f"Pipeline ({'llm' if args.use_llm else 'deterministic'}): "
            f"{new_items} new | {audited} audited | hero={hero_stats['checked']}(ended={hero_stats['ended']},upd={hero_stats['updated']}) | "
            f"{snaps} snapshots | {exported} exported"
        )

        check_post_export_health(skip_ingest=args.skip_ingest, regions_filter=reg_filter)

        try:
            build_site_main()
            deploy_cf_pages(branch="main")
        except (Exception, SystemExit) as e:
            if isinstance(e, SystemExit) and e.code in (None, 0):
                raise
            send_health_alert("deploy_fail", _sanitize_error_summary(e, "Build/CF Pages deploy failed"))
            raise
        ping_indexnow_daily()


if __name__ == "__main__":
    main()
