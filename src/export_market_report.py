#!/usr/bin/env python3
"""
CheapVRAM Market Report Exporter (Zero Dependencies)
Reads data/listings.json and prints ready-to-paste Markdown tables for:
  - r/LocalLLaMA  (GPU $/GB VRAM vs Memory Bandwidth across US/AU/UK)
  - r/DataHoarder (Enterprise SAS vs SATA vs U.2 NVMe $/TB)
  - Whirlpool AU  (Local ebay.com.au GPU, ECC RAM & Storage picks)

Usage:
  python3 export_market_report.py [localllama|datahoarder|whirlpool|all]
"""
import argparse
import datetime as dt
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_FILE = ROOT / "data" / "listings.json"
SITE_URL = "https://cheapvram.pages.dev"


def load_clean_items(path: Path) -> list[dict]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    out = []
    for x in raw:
        if x.get("is_trap"):
            continue
        total = float(x["price"]) + float(x.get("shipping", 0.0))
        amt = max(float(x.get("unit_amount", 1.0)), 0.01)
        item = dict(x)
        item["shipped_total"] = round(total, 2)
        item["unit_shipped"] = round(total / amt, 2)
        out.append(item)
    return out


def fmt_price(sym: str, val: float | None, suffix: str = "") -> str:
    if val is None:
        return "—"
    return f"{sym}{val:,.2f}{suffix}"


def report_localllama(items: list[dict]) -> str:
    gpus = [x for x in items if x["tab"] == "gpus" and x.get("subcat") != "server_sxm"]
    by_slug: dict[str, list[dict]] = {}
    for g in gpus:
        by_slug.setdefault(g["slug"], []).append(g)

    rows = []
    for slug, grp in by_slug.items():
        model = grp[0]["model"]
        vram = int(grp[0]["unit_amount"])
        bw = int(grp[0].get("bandwidth_gbs") or 0)

        def best_for(reg: str) -> tuple[float | None, float | None]:
            r_list = [x for x in grp if x["region"] == reg]
            if not r_list:
                return None, None
            b = min(r_list, key=lambda x: x["shipped_total"])
            return b["shipped_total"], b["unit_shipped"]

        us_tot, us_u = best_for("US")
        au_tot, _ = best_for("AU")
        uk_tot, _ = best_for("UK")
        bw_cost = (us_tot / (bw / 100.0)) if (us_tot and bw > 0) else 9999.0
        rows.append((us_u if us_u is not None else 9999.0, model, vram, bw, us_tot, us_u, bw_cost, au_tot, uk_tot, slug))

    rows.sort(key=lambda r: r[0])
    ts = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    lines = [
        f"### Live Shipped eBay GPU Prices vs Memory Bandwidth ({ts})",
        "",
        "| GPU | VRAM | Bandwidth | US Low (Shipped) | US $/GB | $/100 GB/s | AU Low | UK Low |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for _, model, vram, bw, us_tot, us_u, bw_cost, au_tot, uk_tot, slug in rows:
        bw_s = f"{bw:,} GB/s" if bw else "—"
        bw_c = f"${bw_cost:,.2f}" if bw_cost < 9000 else "—"
        lines.append(
            f"| [{model}]({SITE_URL}/guides/{slug}/) | {vram} GB | {bw_s} | "
            f"{fmt_price('$', us_tot)} | {fmt_price('$', us_u, '/GB')} | {bw_c} | "
            f"{fmt_price('A$', au_tot)} | {fmt_price('£', uk_tot)} |"
        )
    lines += [
        "",
        f"*Live hourly table (filtering out 'for parts', SXM2 adapters & fan-only traps): {SITE_URL} — Disclosure: outbound eBay links use eBay Partner Network (no extra cost).*",
    ]
    return "\n".join(lines)


def report_datahoarder(items: list[dict]) -> str:
    drives = [x for x in items if x["tab"] == "storage"]
    by_sub: dict[str, list[dict]] = {}
    for d in drives:
        by_sub.setdefault(d["subcat"], []).append(d)

    labels = {
        "sas_35": '3.5" SAS Enterprise HDD',
        "sata_35": '3.5" SATA Enterprise HDD',
        "sas_25_ssd": '2.5" SAS 12Gb/s SSD',
        "sas_25_hdd": '2.5" SAS 10K HDD',
        "u2_nvme": "U.2 Enterprise NVMe SSD",
        "m2_nvme": "M.2 22110 Enterprise NVMe",
        "sata_25": '2.5" SATA Enterprise SSD',
    }
    ts = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    lines = [
        f"### Used Enterprise Storage Shipped $/TB Snapshot ({ts})",
        "",
        "| Category | US Best $/TB | AU Best $/TB | UK Best $/TB | Deep Link |",
        "|---|---:|---:|---:|---|",
    ]
    for sub, lbl in labels.items():
        grp = by_sub.get(sub, [])
        if not grp:
            continue

        def best_u(reg: str) -> float | None:
            r_list = [x for x in grp if x["region"] == reg]
            return min(x["unit_shipped"] for x in r_list) if r_list else None

        lines.append(
            f"| {lbl} | {fmt_price('$', best_u('US'), '/TB')} | "
            f"{fmt_price('A$', best_u('AU'), '/TB')} | {fmt_price('£', best_u('UK'), '/TB')} | "
            f"[Filter →]({SITE_URL}/?tab=storage&sub={sub}) |"
        )
    lines += [
        "",
        f"*Tracked hourly across US/AU/UK with `<70%` SMART health & drive-tray traps filtered: {SITE_URL}/?tab=storage — Disclosure: eBay Partner Network links.*",
    ]
    return "\n".join(lines)


def report_whirlpool_au(items: list[dict]) -> str:
    au = [x for x in items if x["region"] == "AU"]
    ts = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    lines = [
        f"### Australia (eBay.com.au Local) Hardware Snapshot — {ts}",
        "",
        "**Cheapest Local GPUs (PCIe, Shipped AUD):**",
        "| Model | VRAM | Bandwidth | Shipped AUD | A$/GB |",
        "|---|---:|---:|---:|---:|",
    ]
    au_gpus = [x for x in au if x["tab"] == "gpus" and x.get("subcat") != "server_sxm"]
    seen: set[str] = set()
    for g in sorted(au_gpus, key=lambda x: x["unit_shipped"]):
        if g["slug"] in seen:
            continue
        seen.add(g["slug"])
        bw = f"{g['bandwidth_gbs']:,} GB/s" if g.get("bandwidth_gbs") else "—"
        lines.append(f"| {g['model']} | {int(g['unit_amount'])} GB | {bw} | A${g['shipped_total']:,.2f} | A${g['unit_shipped']:,.2f}/GB |")
        if len(seen) >= 10:
            break

    lines += [
        "",
        f"Live AU-filtered tracker (locks `itemLocationCountry:AU` so UK/US shipping traps stay out): {SITE_URL}/?region=AU",
        "*(Personal homelab project; outbound eBay links use eBay Partner Network at no extra cost.)*",
    ]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("target", nargs="?", default="all", choices=["localllama", "datahoarder", "whirlpool", "all"])
    parser.add_argument("--data", default=str(DATA_FILE), help="Path to listings.json")
    args = parser.parse_args()

    items = load_clean_items(Path(args.data))
    if args.target in ("localllama", "all"):
        print(report_localllama(items))
        print()
    if args.target in ("datahoarder", "all"):
        print(report_datahoarder(items))
        print()
    if args.target in ("whirlpool", "all"):
        print(report_whirlpool_au(items))


if __name__ == "__main__":
    main()
