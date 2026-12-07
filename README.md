# CheapVRAM

![CheapVRAM](assets/og-card.png)

**Live tracker:** [https://cheapvram.pages.dev](https://cheapvram.pages.dev)

Zero-bloat, `diskprices.com`-style static eBay hardware price tracker for **Local LLMs & Homelabs** across **US (`ebay.com`)**, **AU (`ebay.com.au`)**, and **UK (`ebay.co.uk`)** — built with pure stdlib Python and zero Node/JS build dependencies.

## What It Tracks
- **GPUs (`$/GB VRAM` + `GB/s` Memory Bandwidth):** PCIe & SXM2 datacenter cards (`Tesla P40`, `P100`, `V100 16/32GB`, `Instinct MI50 16/32GB`, `RTX A2000/A4000/2000 Ada`) and consumer cards (`RTX 3060 12GB`, `3090`, `4060 Ti 16GB`, `4090`, `RX 6800 XT`, `7900 XT/XTX`, `Arc A770 16GB`).
- **RAM & Server Memory (`$/GB` + Per-Stick Density):** `DDR4 ECC UDIMM`, `DDR4/DDR5 ECC RDIMM`, `DDR4 SODIMM`, and desktop `UDIMM`, with kit/lot multipliers (`14x8GB`) and contradictory-spec detection.
- **Enterprise Storage (`$/TB`):** `2.5"` / `3.5"` `SAS 12Gb/s`, `SATA`, `U.2 NVMe`, and `M.2 22110` PLP drives, flagging `<70%` SMART health, drive trays, and 520-byte NetApp/EMC formatting.
- **Systems & Servers (`$/Node`):** 1L TinyMiniMicro nodes (`M720q/M920q`, `OptiPlex 5070`, `EliteDesk 800 G5`), Xeon workstations (`Z4 G4`, `Precision 5820`, `T340`), rack servers (`R740`, `DL380 Gen10`), and Unified Memory AI boxes (`Mac Studio`, `Strix Halo`, `DGX Spark`).

## Quick Local Demo (Zero API Keys Required)
```bash
python3 src/build_site.py
python3 -m http.server -d dist 8080
```
This builds the static site into `dist/` using `data/seed_listings.json`.

## Architecture
- `src/config_targets.py` — eBay Browse API search targets, currency-scaled `min_price` floors, and static hardware reference specs (`SLUG_SPECS`).
- `src/ebay_ingest.py` — Official eBay OAuth2 + Browse API ingester (`itemLocationCountry` locked per region, alternating `sort=price` and `sort=newlyListed` at `limit=100`, 30-day per-unit medians in SQLite).
- `src/run_pipeline.py` — Deterministic spec/trap auditor, 6-hour sold-listing freshness window, JSON exporter, and pipeline runner.
- `src/build_site.py` — Static HTML, URL-synced client filters, comparison guides, RSS (`/feed.xml`), and `sitemap.xml` generator.
- `src/deploy_cf_pages.py` — Pure-Python Cloudflare Pages Direct Upload deployer.
- `src/export_market_report.py` — Prints Markdown summary tables from `data/listings.json`.

## Disclosure
CheapVRAM is a personal homelab project. Outbound eBay links on the hosted site use the eBay Partner Network (`EPN`) affiliate program at no extra cost to users.
