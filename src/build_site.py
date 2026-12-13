#!/usr/bin/env python3
"""
CheapVRAM Static Site Generator (v1.1)
Generates zero-dependency, diskprices-style HTML tables + hardware-spec SEO guide pages,
deep-linkable URL query state, RSS feed, and sitemap for Cloudflare Pages deployment.
"""
import datetime as dt
import hashlib
import html
import json
import os
import shutil
import urllib.parse
from pathlib import Path

from config_targets import SLUG_SPECS

ROOT = Path(__file__).resolve().parent.parent
DATA_FILE = Path(os.environ.get("CHEAPVRAM_LISTINGS_JSON", str(ROOT / "data" / "listings.json")))
SEED_FILE = ROOT / "data" / "seed_listings.json"
DIST = Path(os.environ.get("CHEAPVRAM_DIST_DIR", str(ROOT / "dist")))
SITE_URL = os.environ.get("SITE_URL", "https://cheapvram.pages.dev").rstrip("/")
EPN_MKRIDS = {
    "US": "711-53200-19255-0",
    "AU": "705-53470-19255-0",
    "UK": "710-53481-19255-0",
    "DE": "707-53477-19255-0",
}


def get_epn_campid() -> str:
    return os.environ.get("EPN_CAMPID", "").strip()

EBAY_DOMAINS = {
    "US": ("https://www.ebay.com/sch/i.html", "5338-US", "$"),
    "AU": ("https://www.ebay.com.au/sch/i.html", "5338-AU", "A$"),
    "DE": ("https://www.ebay.de/sch/i.html", "5338-DE", "€"),
    "UK": ("https://www.ebay.co.uk/sch/i.html", "5338-UK", "£"),
}

REGION_LABELS = {
    "US": "🇺🇸 United States (ebay.com · USD)",
    "AU": "🇦🇺 Australia (ebay.com.au · AUD)",
    "DE": "🇩🇪 Germany (ebay.de · EUR)",
    "UK": "🇬🇧 United Kingdom (ebay.co.uk · GBP)",
}

FAVICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
  <rect width="64" height="64" rx="12" fill="#0d1117"/>
  <rect x="2" y="2" width="60" height="60" rx="10" fill="none" stroke="#30363d" stroke-width="2"/>
  <text x="32" y="42" text-anchor="middle" font-family="ui-monospace,Menlo,Consolas,monospace" font-size="28" font-weight="800" fill="#3fb950">CV</text>
</svg>
"""

COMPARISON_GUIDES = [
    {
        "slug": "best-cheap-24gb-gpu",
        "title": "Best Cheap 24GB GPU for Local LLMs (2026)",
        "tab": "gpus",
        "deep_url": "/?tab=gpus&min=24",
        "models": [
            ("NVIDIA Tesla P40 24GB", "nvidia-tesla-p40-24gb"),
            ("NVIDIA RTX 3090 24GB", "nvidia-rtx-3090-24gb"),
            ("AMD Radeon RX 7900 XTX 24GB", "amd-rx-7900-xtx-24gb"),
            ("NVIDIA RTX 4090 24GB", "nvidia-rtx-4090-24gb"),
        ],
        "verdict": "For pure budget VRAM, the Tesla P40 24GB is hard to beat on $/GB as long as you add a blower shroud and 8-pin EPS adapter and stick to llama.cpp. For fast token generation, FlashAttention-2, and plug-and-play desktop use, the RTX 3090 24GB (936 GB/s) and RX 7900 XTX 24GB (960 GB/s) are the sweet spots.",
        "faqs": [
            ("Can a Tesla P40 run in a standard desktop PC?", "Yes, if your motherboard supports Above 4G Decoding in BIOS and you add a 3D-printed blower shroud plus a dual-8-pin PCIe to 8-pin EPS CPU power adapter."),
            ("Why is the RTX 3090 faster than the Tesla P40 for Local LLMs?", "The RTX 3090 delivers 936 GB/s GDDR6X bandwidth and Ampere FP16 Tensor Cores, compared to 346 GB/s GDDR5 without FP16 Tensor Cores on the Pascal P40."),
            ("Does the RX 7900 XTX 24GB work with llama.cpp on Linux?", "Yes, RDNA 3 (gfx1100) has first-class Linux ROCm and Vulkan support in llama.cpp and Ollama at 960 GB/s memory bandwidth."),
        ],
    },
    {
        "slug": "tesla-p40-vs-tesla-v100",
        "title": "Tesla P40 24GB vs Tesla V100 16GB / 32GB",
        "tab": "gpus",
        "deep_url": "/?tab=gpus&sub=server",
        "models": [
            ("NVIDIA Tesla P40 24GB", "nvidia-tesla-p40-24gb"),
            ("NVIDIA Tesla V100 16GB PCIe", "nvidia-tesla-v100-16gb"),
            ("NVIDIA Tesla V100 32GB PCIe", "nvidia-tesla-v100-32gb"),
            ("NVIDIA Tesla V100 16GB SXM2", "nvidia-tesla-v100-16gb-sxm2"),
            ("NVIDIA Tesla V100 32GB SXM2", "nvidia-tesla-v100-32gb-sxm2"),
        ],
        "verdict": "The V100 has nearly 2.6x the memory bandwidth of the P40 (900 GB/s HBM2 vs 346 GB/s GDDR5) plus Volta Tensor Cores for FP16 prompt eval. Choose P40 if you need 24GB on a tight budget for Q4 32B models; choose V100 16GB/32GB PCIe for much faster generation or V100 SXM2 only if you run an HGX/SXM2-to-PCIe carrier.",
        "faqs": [
            ("What is the difference between V100 PCIe and V100 SXM2?", "V100 PCIe plugs into a standard PCIe x16 slot, while V100 SXM2 is a mezzanine module that requires an HGX server board or an aftermarket SXM2-to-PCIe adapter board."),
            ("Do both Tesla P40 and Tesla V100 need an 8-pin EPS power cable?", "Yes, both datacenter PCIe cards use an 8-pin EPS (CPU) power header rather than a standard 8-pin PCIe GPU plug."),
            ("Which fits larger models: P40 24GB or V100 16GB?", "The P40 24GB fits larger 24B-32B Q4 models in VRAM, while the V100 16GB generates tokens much faster on 8B-14B models at 900 GB/s HBM2."),
        ],
    },
    {
        "slug": "rtx-3090-vs-rx-7900-xtx",
        "title": "RTX 3090 24GB vs Radeon RX 7900 XTX 24GB",
        "tab": "gpus",
        "deep_url": "/?tab=gpus&min=20",
        "models": [
            ("NVIDIA RTX 3090 24GB", "nvidia-rtx-3090-24gb"),
            ("AMD Radeon RX 7900 XTX 24GB", "amd-rx-7900-xtx-24gb"),
            ("AMD Radeon RX 7900 XT 20GB", "amd-rx-7900-xt-20gb"),
        ],
        "verdict": "Both deliver ~950 GB/s memory bandwidth and 24GB VRAM. The RTX 3090 wins on zero-friction CUDA tooling (ExLlamaV2, vLLM, TensorRT, NVLink), while the RX 7900 XTX gives you newer silicon, standard 8-pin power, and strong Linux ROCm 6.x / Vulkan llama.cpp performance—often for less in AU/UK.",
        "faqs": [
            ("Which has higher memory bandwidth: RTX 3090 or RX 7900 XTX?", "The RX 7900 XTX edges ahead at 960 GB/s vs 936 GB/s on the RTX 3090, so raw GGUF token generation speeds are very close."),
            ("Can you NVLink two RTX 3090 cards for 48GB VRAM?", "Yes, the RTX 3090 is the last consumer GeForce card with an NVLink bridge connector, whereas the RTX 4090 and 5090 removed NVLink."),
            ("Can the RX 7900 XT 20GB still run 24B-32B models?", "Yes, 20GB VRAM comfortably holds 24B-27B Q4_K_M models at 800 GB/s bandwidth."),
        ],
    },
    {
        "slug": "ecc-udimm-vs-rdimm",
        "title": "DDR4 ECC UDIMM vs Registered RDIMM for Homelabs",
        "tab": "ram",
        "deep_url": "/?tab=ram",
        "models": [
            ("DDR4 ECC UDIMM", "ddr4-ecc-udimm-server-memory"),
            ("DDR4 ECC RDIMM", "ddr4-ecc-rdimm-server-memory"),
            ("DDR5 ECC RDIMM", "ddr5-ecc-rdimm-server-memory"),
        ],
        "verdict": "Registered RDIMMs are dramatically cheaper per GB because datacenter pulls flood eBay, but they will NOT boot in consumer Ryzen, Core, or entry Xeon-E servers (Dell T340/T140, HP MicroServer Gen10+). Always match your motherboard's memory controller before chasing cheap RDIMMs.",
        "faqs": [
            ("Can a Dell PowerEdge T340 use cheap DDR4 RDIMM?", "No. The Dell PowerEdge T340 and Xeon E-2100/2200 boards require Unbuffered DDR4 ECC UDIMM and will not POST with Registered RDIMM."),
            ("Can you mix ECC UDIMM and Non-ECC RAM?", "Mixing Unbuffered ECC with Non-ECC desktop sticks disables ECC error correction or fails to POST depending on the motherboard."),
            ("Why are DDR4 RDIMMs so much cheaper per GB?", "Hyperscale datacenter upgrades flood the used market with 64GB and 128GB DDR4 RDIMMs, while Unbuffered ECC UDIMMs were produced in much smaller volumes."),
        ],
    },
    {
        "slug": "sas-vs-sata-used-enterprise-drives",
        "title": "Used Enterprise SAS vs SATA vs U.2 NVMe Drives",
        "tab": "storage",
        "deep_url": "/?tab=storage",
        "models": [
            ('3.5" SAS Enterprise HDD', "3-5-sas-enterprise-hdd"),
            ('3.5" SATA Enterprise HDD', "3-5-sata-enterprise-hdd"),
            ('2.5" SAS 12Gb/s SSD', "2-5-sas-enterprise-drives"),
            ("U.2 Enterprise NVMe SSD", "u2-enterprise-nvme-ssd"),
            ('2.5" SATA Enterprise SSD', "2-5-sata-enterprise-ssd"),
        ],
        "verdict": "Used 3.5\" and 2.5\" SAS drives routinely undercut SATA by 20-40% per TB because consumer desktops lack a SAS controller. Adding a $25 LSI IT-mode SAS HBA unlocks cheap datacenter HDDs and high-endurance PLP SSDs—while U.2 NVMe gives multi-GB/s Proxmox/ZFS speed with a simple PCIe/M.2 adapter.",
        "faqs": [
            ("Can a 12Gb/s SAS drive plug into a standard motherboard SATA port?", "No. SAS controllers can read SATA drives, but standard motherboard SATA ports cannot communicate with SAS drives—you need a SAS HBA or SAS backplane."),
            ("What does 520b / NetApp mean on used SAS SSDs?", "NetApp and EMC drives are often formatted with 520-byte sectors and must be reformatted to 512 bytes using sg_format on Linux before ZFS or Proxmox can use them."),
            ("How do I connect a U.2 NVMe SSD to a desktop motherboard?", "Use a passive PCIe x4-to-U.2 (SFF-8639) riser card or an M.2-to-SFF-8643 adapter cable with SATA power."),
        ],
    },
]


def breadcrumb_schema(title: str, page_url: str) -> dict:
    return {
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": "CheapVRAM", "item": f"{SITE_URL}/"},
            {"@type": "ListItem", "position": 2, "name": "Hardware Guides", "item": f"{SITE_URL}/#guides"},
            {"@type": "ListItem", "position": 3, "name": title, "item": page_url},
        ],
    }


def og_tags(title: str, desc: str, url: str) -> str:
    img = f"{SITE_URL}/og-card.png"
    return "\n".join([
        '<link rel="icon" type="image/svg+xml" href="/favicon.svg">',
        f'<meta property="og:type" content="website">',
        f'<meta property="og:site_name" content="CheapVRAM">',
        f'<meta property="og:title" content="{html.escape(title)}">',
        f'<meta property="og:description" content="{html.escape(desc)}">',
        f'<meta property="og:url" content="{html.escape(url)}">',
        f'<meta property="og:image" content="{html.escape(img)}">',
        '<meta property="og:image:width" content="1200">',
        '<meta property="og:image:height" content="630">',
        '<meta name="twitter:card" content="summary_large_image">',
        f'<meta name="twitter:title" content="{html.escape(title)}">',
        f'<meta name="twitter:description" content="{html.escape(desc)}">',
        f'<meta name="twitter:image" content="{html.escape(img)}">',
    ])

SHARED_CSS = """
:root {
  --bg: #f4f5f7;
  --panel: #ffffff;
  --panel-alt: #eef1f5;
  --border: #d0d7de;
  --text: #111827;
  --muted: #4b5563;
  --accent: #15803d;
  --accent-dim: #dcfce7;
  --link: #0969da;
  --warn: #b45309;
  --warn-dim: #fef3c7;
  --danger: #b91c1c;
  --danger-dim: #fee2e2;
  --mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  --sans: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
}
[data-theme="dark"] {
  --bg: #0d1117;
  --panel: #161b22;
  --panel-alt: #1c222b;
  --border: #30363d;
  --text: #e6edf3;
  --muted: #8b949e;
  --accent: #3fb950;
  --accent-dim: rgba(63, 185, 80, 0.14);
  --link: #58a6ff;
  --warn: #d29922;
  --warn-dim: rgba(210, 153, 34, 0.15);
  --danger: #f85149;
  --danger-dim: rgba(248, 81, 73, 0.15);
}
* { box-sizing: border-box; }
body {
  margin: 0;
  background: var(--bg);
  color: var(--text);
  font-family: var(--sans);
  font-size: 14px;
  line-height: 1.45;
}
a { color: var(--link); text-decoration: none; }
a:hover { text-decoration: underline; }
.wrap { max-width: 1360px; margin: 0 auto; padding: 14px 16px 40px; }
header {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding-bottom: 12px;
  border-bottom: 1px solid var(--border);
}
.brand { display: flex; align-items: baseline; gap: 10px; flex-wrap: wrap; }
.brand h1 {
  margin: 0;
  font-size: 20px;
  font-family: var(--mono);
  letter-spacing: -0.5px;
  color: var(--text);
}
.brand h1 span { color: var(--accent); }
.brand .tagline { color: var(--muted); font-size: 13px; }
.top-controls { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.region-group {
  display: inline-flex;
  background: var(--panel);
  border: 1px solid var(--border);
  border-radius: 6px;
  overflow: hidden;
}
.region-btn {
  background: transparent;
  color: var(--muted);
  border: 0;
  padding: 6px 10px;
  font-size: 12.5px;
  font-weight: 600;
  cursor: pointer;
  border-right: 1px solid var(--border);
}
.region-btn:last-child { border-right: 0; }
.region-btn.active { background: var(--accent-dim); color: var(--accent); }
.nav-links { display: flex; gap: 12px; font-size: 13px; margin-left: 6px; }
.disclosure-bar {
  margin-top: 10px;
  padding: 7px 12px;
  background: var(--panel);
  border: 1px solid var(--border);
  border-radius: 6px;
  color: var(--muted);
  font-size: 12px;
  display: flex;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
}
.tabs {
  display: flex;
  gap: 6px;
  margin-top: 12px;
  border-bottom: 1px solid var(--border);
  overflow-x: auto;
}
.tab-btn {
  background: var(--panel-alt);
  color: var(--muted);
  border: 1px solid var(--border);
  border-bottom: 0;
  border-radius: 6px 6px 0 0;
  padding: 9px 14px;
  font-size: 13.5px;
  font-weight: 600;
  cursor: pointer;
  white-space: nowrap;
}
.tab-btn.active {
  background: var(--panel);
  color: var(--text);
  border-color: var(--border);
  box-shadow: inset 0 2px 0 var(--accent);
}
.tab-btn .metric-pill {
  font-family: var(--mono);
  font-size: 11px;
  color: var(--accent);
  margin-left: 5px;
}
.filter-panel {
  background: var(--panel);
  border: 1px solid var(--border);
  border-top: 0;
  border-radius: 0 0 6px 6px;
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.filter-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}
.filter-label {
  color: var(--muted);
  font-size: 12px;
  font-weight: 600;
  min-width: 72px;
}
.pill {
  background: var(--bg);
  color: var(--muted);
  border: 1px solid var(--border);
  border-radius: 4px;
  padding: 4px 9px;
  font-size: 12px;
  cursor: pointer;
}
.pill:hover { color: var(--text); border-color: var(--muted); }
.pill.active {
  background: var(--accent-dim);
  color: var(--accent);
  border-color: var(--accent);
  font-weight: 600;
}
select.pill {
  color: var(--text);
  max-width: 220px;
}
.search-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding-top: 6px;
  border-top: 1px dashed var(--border);
}
.search-input {
  background: var(--bg);
  color: var(--text);
  border: 1px solid var(--border);
  border-radius: 5px;
  padding: 6px 10px;
  font-size: 13px;
  width: 260px;
  max-width: 100%;
}
.toggles { display: flex; flex-wrap: wrap; gap: 8px 12px; font-size: 12.5px; color: var(--muted); align-items: center; }
.toggles label { display: inline-flex; align-items: center; gap: 5px; cursor: pointer; }
.table-wrap {
  margin-top: 12px;
  border: 1px solid var(--border);
  border-radius: 6px;
  overflow-x: auto;
  background: var(--panel);
}
table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}
th {
  background: var(--panel-alt);
  color: var(--muted);
  text-align: left;
  padding: 9px 10px;
  font-size: 12px;
  font-weight: 600;
  border-bottom: 1px solid var(--border);
  white-space: nowrap;
  cursor: pointer;
  user-select: none;
}
th:hover { color: var(--text); }
td {
  padding: 9px 10px;
  border-bottom: 1px solid var(--border);
  vertical-align: top;
}
tr:last-child td { border-bottom: 0; }
tr:hover td { background: rgba(15, 23, 42, 0.03); }
[data-theme="dark"] tr:hover td { background: rgba(255, 255, 255, 0.025); }
tr.trap-row td { background: var(--danger-dim); opacity: 0.82; }
.mono { font-family: var(--mono); white-space: nowrap; }
.unit-price { font-family: var(--mono); font-weight: 700; color: var(--accent); font-size: 13.5px; }
.deal-good {
  display: inline-block;
  font-family: var(--mono);
  font-size: 11px;
  padding: 1px 6px;
  border-radius: 4px;
  background: var(--accent-dim);
  color: var(--accent);
}
.badge {
  display: inline-block;
  font-size: 11px;
  padding: 1px 6px;
  border-radius: 4px;
  border: 1px solid var(--border);
  background: var(--bg);
  color: var(--muted);
  margin: 2px 4px 0 0;
}
.badge.warn {
  border-color: rgba(180, 83, 9, 0.45);
  background: var(--warn-dim);
  color: var(--warn);
}
.badge.good {
  border-color: rgba(63, 185, 80, 0.45);
  background: var(--accent-dim);
  color: var(--accent);
}
.badge.trap {
  border-color: var(--danger);
  background: var(--danger-dim);
  color: var(--danger);
  font-weight: 700;
}
.ai-note {
  color: var(--muted);
  font-size: 12px;
  margin-top: 4px;
}
.buy-btn {
  display: inline-block;
  padding: 5px 10px;
  background: var(--accent-dim);
  color: var(--accent);
  border: 1px solid rgba(63, 185, 80, 0.45);
  border-radius: 4px;
  font-weight: 600;
  font-size: 12px;
  white-space: nowrap;
}
.buy-btn:hover { background: var(--accent); color: #ffffff; text-decoration: none; }
.theme-btn {
  background: var(--panel);
  color: var(--text);
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 5px 10px;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
}
.theme-btn:hover { border-color: var(--accent); }
.spec-card {
  margin: 14px 0 18px;
  background: var(--panel);
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 14px 16px;
}
.spec-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
  gap: 8px 14px;
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px dashed var(--border);
}
.spec-kv { font-size: 12.5px; }
.spec-kv span { display: block; color: var(--muted); font-size: 11px; text-transform: uppercase; letter-spacing: 0.3px; }
.spec-kv strong { font-family: var(--mono); font-size: 12.5px; }
.guides-grid {
  margin-top: 16px;
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(250px, 1fr));
  gap: 10px;
}
.guide-card {
  background: var(--panel);
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 11px 13px;
}
.guide-card h3 { margin: 0 0 4px; font-size: 13.5px; }
.guide-card p { margin: 0; color: var(--muted); font-size: 12px; }
.build-toggle { background: var(--panel); border: 1px solid var(--border); border-radius: 8px; }
.build-toggle summary {
  display: flex; align-items: center; justify-content: space-between; gap: 8px;
  min-height: 44px; padding: 10px 14px; cursor: pointer;
  font-weight: 600; font-size: 13.5px; color: var(--text); list-style: none;
}
.build-toggle summary::-webkit-details-marker { display: none; }
.build-toggle summary::after { content: "▸"; color: var(--accent); font-size: 14px; flex-shrink: 0; }
.build-toggle[open] summary::after { content: "▾"; }
.build-toggle summary:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; border-radius: 6px; }
.build-toggle-body { padding: 0 14px 14px; border-top: 1px solid var(--border); }
footer {
  margin-top: 32px;
  padding-top: 16px;
  border-top: 1px solid var(--border);
  color: var(--muted);
  font-size: 12px;
  display: flex;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
}
.prose { max-width: 820px; line-height: 1.65; }
.prose h2 { margin-top: 24px; font-size: 18px; }
@media (max-width: 720px) {
  .region-group { flex-wrap: wrap; }
  .region-btn { padding: 6px 8px; font-size: 12px; }
  .tabs { display: grid; grid-template-columns: 1fr 1fr; gap: 6px; border-bottom: 0; overflow-x: visible; }
  .tab-btn { border-bottom: 1px solid var(--border); border-radius: 6px; padding: 8px 10px; font-size: 12.5px; text-align: left; white-space: normal; }
  .tab-btn .metric-pill { display: block; margin-left: 0; margin-top: 2px; }
  .filter-panel { border-top: 1px solid var(--border); border-radius: 6px; margin-top: 6px; }
  select.pill { max-width: 100%; flex: 1 1 auto; }
  .table-wrap { border: 0; background: transparent; overflow-x: visible; }
  table, tbody { display: block; width: 100%; }
  thead { display: none; }
  tr {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 6px 10px;
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 10px 12px;
    margin-bottom: 10px;
  }
  td { border: 0; padding: 0; }
  td:nth-child(1) { order: 1; font-size: 15px; }
  td:nth-child(2) { order: 2; }
  td:nth-child(3) { order: 3; }
  td:nth-child(4) { order: 4; color: var(--muted); font-size: 12px; }
  td:nth-child(5) { order: 5; color: var(--muted); font-size: 12px; margin-left: auto; }
  td:nth-child(6) { order: 6; flex-basis: 100%; margin-top: 2px; }
  td:nth-child(7) { order: 7; flex-basis: 100%; margin-top: 4px; }
  td:nth-child(7) .buy-btn { display: block; text-align: center; padding: 7px 10px; }
}
"""


def make_ebay_url(item: dict) -> str:
    if item.get("affiliate_url"):
        return item["affiliate_url"]
    region = item.get("region", "US")
    base, _, _ = EBAY_DOMAINS.get(region, EBAY_DOMAINS["US"])
    params = {
        "_nkw": item.get("query") or item["model"],
        "LH_BIN": "1",
        "_sop": "15",
    }
    campid = get_epn_campid()
    if campid:
        params["mkevt"] = "1"
        params["mkcid"] = "1"
        params["mkrid"] = EPN_MKRIDS.get(region, EPN_MKRIDS["US"])
        params["campid"] = campid
        params["customid"] = f"cv-{region.lower()}-{item.get('tab', 'x')}-{item.get('slug', 'x')}"[:250]
        params["toolid"] = "10001"
    return f"{base}?{urllib.parse.urlencode(params)}"


def make_build_ebay_url(query: str, region: str, customid: str) -> str:
    base, _, _ = EBAY_DOMAINS.get(region, EBAY_DOMAINS["US"])
    params = {
        "_nkw": query,
        "LH_BIN": "1",
        "_sop": "15",
    }
    campid = get_epn_campid()
    if campid:
        params["mkevt"] = "1"
        params["mkcid"] = "1"
        params["mkrid"] = EPN_MKRIDS.get(region, EPN_MKRIDS["US"])
        params["campid"] = campid
        params["customid"] = customid[:250]
        params["toolid"] = "10001"
    return f"{base}?{urllib.parse.urlencode(params)}"


BUILD_COMPANIONS: dict[str, dict] = {
    "nvidia-tesla-v100-32gb": {
        "heading": "Complete the Build — Native PCIe V100 32GB Essentials",
        "disclosure": (
            "Applies to native PCIe V100 32GB cards only (not SXM2/converted boards). "
            "Links below open live eBay search results (unvetted listings — verify seller specs, pinout, and fit); "
            "CheapVRAM may earn an affiliate commission."
        ),
        "cards": [
            {
                "title": "Active Cooling Shroud & Blower (Tower Installs)",
                "copy": (
                    "The 250W passive heatsink expects forced airflow through the heatsink. "
                    "In a tower workstation, pair a V100-compatible shroud with a high-static-pressure blower "
                    "and verify temperatures under sustained load (advertised free-air CFM alone isn't enough)."
                ),
                "query": "Tesla V100 fan shroud",
                "tag": "v100-shroud",
            },
            {
                "title": "Dual 8-pin PCIe → 8-pin CPU/EPS Power Adapter (If PSU Lacks Spare EPS)",
                "copy": (
                    "Native PCIe V100 32GB uses an 8-pin CPU/EPS-12V header, not standard GPU PCIe 8-pin. "
                    "Only use a dual-8-pin-PCIe → 8-pin-EPS adapter if your PSU lacks a spare PSU-compatible CPU/EPS cable "
                    "(never mix generic modular cables); connect both PCIe inputs and verify pinout and PSU wattage before powering on."
                ),
                "query": "Tesla V100 power cable 8 pin",
                "tag": "v100-eps",
            },
        ],
    }
}


def render_build_companions(slug: str) -> str:
    cfg = BUILD_COMPANIONS.get(slug)
    if not cfg:
        return ""
    cards_html: list[str] = []
    for card in cfg["cards"]:
        pill_parts: list[str] = []
        for reg in ("US", "AU", "DE", "UK"):
            cid = f"cv-build-{reg.lower()}-{card['tag']}"
            href = html.escape(make_build_ebay_url(card["query"], reg, cid), quote=True)
            pill_parts.append(
                f'<a class="pill" style="text-decoration:none;" '
                f'href="{href}" target="_blank" rel="nofollow sponsored noopener">{html.escape(reg)} ↗</a>'
            )
        pills = " ".join(pill_parts)
        cards_html.append(
            f'<div class="guide-card">'
            f'<h3>{html.escape(card["title"])}</h3>'
            f'<p style="margin-bottom:10px;line-height:1.45;">{html.escape(card["copy"])}</p>'
            f'<div style="display:flex;flex-wrap:wrap;gap:6px;align-items:center;">'
            f'<span style="font-size:11.5px;color:var(--muted);">Search eBay:</span>{pills}'
            f'</div>'
            f'</div>'
        )
    return (
        f'<section id="complete-the-build" style="margin:14px 0 6px;">'
        f'<p style="margin:0 0 6px;color:var(--muted);font-size:12px;line-height:1.45;">'
        f'Native PCIe V100 32GB only (not SXM2/converted). Expanded links open live eBay search results '
        f'(unvetted listings — verify pinout/fit); CheapVRAM may earn an affiliate commission.</p>'
        f'<details class="build-toggle">'
        f'<summary>Complete the build: cooling shroud &amp; EPS power adapter (US / AU / DE / UK)</summary>'
        f'<div class="build-toggle-body"><div class="guides-grid" style="margin-top:12px;">{"".join(cards_html)}</div></div>'
        f'</details>'
        f'<p style="margin:8px 0 0;color:var(--muted);font-size:12px;line-height:1.45;">'
        f'Need bulk server RAM for a multi-GPU or hybrid CPU/GPU host? '
        f'<a href="/?tab=ram&amp;sub=ddr4_rdimm&amp;min=256">Browse 256GB–768GB DDR4 ECC RDIMM / LRDIMM kits →</a> '
        f'(verify RDIMM vs LRDIMM platform support before buying).</p>'
        f'</section>'
    )


def enrich_items(raw_items: list[dict]) -> list[dict]:
    enriched = []
    for it in raw_items:
        item = dict(it)
        slug = item.get("slug", "")
        spec_info = SLUG_SPECS.get(slug, {})
        _, _, sym = EBAY_DOMAINS.get(item.get("region", "US"), EBAY_DOMAINS["US"])
        item["currency_symbol"] = sym
        item["url"] = make_ebay_url(item)
        total = float(item["price"]) + float(item.get("shipping", 0.0))
        amt = max(float(item.get("unit_amount", 1)), 0.01)
        item["shipped_total"] = round(total, 2)
        item["unit_shipped"] = round(total / amt, 2)
        item["unit_base"] = round(float(item["price"]) / amt, 2)
        med = float(item.get("median_30d", 0) or 0)
        item["pct_below_median"] = round(((med - total) / med) * 100, 1) if med > 0 else 0.0
        item["bandwidth_gbs"] = int(item.get("bandwidth_gbs") or spec_info.get("bandwidth_gbs", 0) or 0)
        item["stick_gb"] = float(item.get("stick_gb") or 0)
        raw_seen = item.get("seen_ts")
        item["seen_ts"] = int(raw_seen) if isinstance(raw_seen, (int, float)) and raw_seen > 0 else None
        if not item.get("ai_note") or str(item.get("ai_note", "")).startswith("Deterministic spec check"):
            item["ai_note"] = spec_info.get("short_note", "")
        enriched.append(item)
    return enriched


FRONTEND_KEYS = (
    "tab", "region", "slug", "model", "title", "url",
    "price", "shipping", "shipping_known", "currency", "currency_symbol",
    "unit_amount", "unit_label", "unit_shipped", "unit_base", "shipped_total",
    "median_30d", "median_n", "pct_below_median",
    "subcat", "badges", "ai_note", "bandwidth_gbs", "stick_gb", "is_trap",
    "seen_ts",
)


def slim_for_frontend(items: list[dict]) -> list[dict]:
    slimmed: list[dict] = []
    for it in items:
        row = {k: it.get(k) for k in FRONTEND_KEYS}
        if not isinstance(row["badges"], list):
            row["badges"] = []
        if row["ai_note"] is None:
            row["ai_note"] = ""
        row["is_trap"] = bool(row["is_trap"])
        slimmed.append(row)
    return slimmed


def _badge_class_py(b: str) -> str:
    s = b.lower()
    if "trap" in s:
        return "trap"
    if any(k in s for k in ("needs", "server only", "3ds", "engineering sample", "22110", "shroud", "520b", "no fp16")):
        return "warn"
    if any(k in s for k in ("brand new", "psu included", "ecc udimm", "plp", "98%", "97%")):
        return "good"
    return ""


def render_static_fallback_rows(items: list[dict], limit: int = 15) -> str:
    candidates = [
        it for it in items
        if it.get("tab") == "gpus"
        and it.get("region") == "US"
        and not it.get("is_trap")
        and it.get("subcat") != "server_sxm"
        and str(it.get("url", "")).startswith("https://")
    ]
    candidates.sort(key=lambda x: float(x.get("unit_shipped", 999999)))
    rows_html: list[str] = []
    for it in candidates[:limit]:
        sym = html.escape(str(it.get("currency_symbol", "$")), quote=True)
        u = f"{float(it['unit_shipped']):.2f}"
        p = f"{float(it['shipped_total']):.2f}"
        unit_label = html.escape(str(it.get("unit_label", "GB")), quote=True)
        ship_val = float(it.get("shipping", 0.0) or 0.0)
        ship_known = it.get("shipping_known", 1) != 0
        if not ship_known:
            ship_note = "(+ ship TBD)"
        elif ship_val > 0:
            ship_note = f"(incl. {it.get('currency_symbol', '$')}{ship_val:.0f} ship)"
        else:
            ship_note = "(free ship)"
        med_n = int(it.get("median_n", 0) or 0)
        n_tag = f" (n={med_n})" if med_n > 0 else ""
        pct = float(it.get("pct_below_median", 0.0) or 0.0)
        med = float(it.get("median_30d", 0.0) or 0.0)
        if pct >= 5:
            med_badge = f'<span class="deal-good">-{pct:.0f}% vs ask{html.escape(n_tag, quote=True)}</span>'
        else:
            med_badge = f'<span class="mono" style="color:var(--muted);">{sym}{med:.0f} ask med{html.escape(n_tag, quote=True)}</span>'
        badges_html = "".join(
            f'<span class="badge {_badge_class_py(str(b))}">{html.escape(str(b), quote=True)}</span>'
            for b in (it.get("badges") or [])
        )
        spec_cell = html.escape(f"{it.get('unit_amount')} {it.get('unit_label')}", quote=True)
        bw = int(it.get("bandwidth_gbs", 0) or 0)
        if bw > 0:
            spec_cell += f'<div style="color:var(--muted);font-size:11px;">{bw} GB/s</div>'
        ai_note = str(it.get("ai_note") or "")
        note_html = f'<div class="ai-note">{html.escape(ai_note, quote=True)}</div>' if ai_note else ""
        url = html.escape(str(it["url"]), quote=True)
        title = html.escape(str(it["title"]), quote=True)
        slug = html.escape(str(it["slug"]), quote=True)
        model = html.escape(str(it["model"]), quote=True)
        region = html.escape(str(it["region"]), quote=True)
        rows_html.append(
            f'<tr>'
            f'<td class="unit-price">{sym}{u}<span style="color:var(--muted);font-weight:400;font-size:11px;">/{unit_label}</span></td>'
            f'<td class="mono"><strong>{sym}{p}</strong><div style="color:var(--muted);font-size:11px;">{html.escape(ship_note, quote=True)}</div></td>'
            f'<td>{med_badge}</td>'
            f'<td class="mono">{spec_cell}</td>'
            f'<td class="mono">{region}</td>'
            f'<td><div><a href="{url}" target="_blank" rel="nofollow sponsored noopener"><strong>{title}</strong></a></div>'
            f'<div>{badges_html} <a href="/guides/{slug}/" style="font-size:11.5px;margin-left:4px;">[{model} specs &amp; guide]</a></div>'
            f'{note_html}</td>'
            f'<td><a class="buy-btn" href="{url}" target="_blank" rel="nofollow sponsored noopener">View on eBay ↗</a></td>'
            f'</tr>'
        )
    return "\n".join(rows_html)


def build_index_html(items: list[dict], guides: list[dict], built_ts: str, data_ver: str) -> str:
    fallback_rows_html = render_static_fallback_rows(items, 15)
    comp_cards = "\n".join(
        f'<a class="guide-card" href="/guides/{html.escape(c["slug"])}/">'
        f'<h3>{html.escape(c["title"])}</h3>'
        f'<p>Side-by-side US/AU/UK live benchmark →</p>'
        f"</a>"
        for c in COMPARISON_GUIDES
    )
    guide_cards = "\n".join(
        f'<a class="guide-card" href="/guides/{html.escape(g["slug"])}/">'
        f'<h3>{html.escape(g["title"])}</h3>'
        f'<p>{g["count"]} tracked listings · From {html.escape(g["best_unit"])}</p>'
        f"</a>"
        for g in guides
    )
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="google-site-verification" content="eNt9MkPOKIvEkC3lQcmchNgR3ia6TU1jCwWGiT8JZHs" />
  <title>CheapVRAM — $/GB VRAM, Server RAM, SAS/NVMe Storage &amp; Homelab Price Tracker</title>
  <meta name="description" content="Live $/GB VRAM &amp; memory-bandwidth GPU tracker, DDR4/DDR5 ECC server memory, 2.5&quot; &amp; 3.5&quot; SAS/NVMe enterprise drives, and 1L Mini-PC homelab deals across US, AU &amp; UK — spec-checked to filter out 'for parts' traps.">
  <link rel="canonical" href="{SITE_URL}/">
  <link rel="alternate" type="application/rss+xml" title="CheapVRAM Under-Median Deals RSS" href="{SITE_URL}/feed.xml">
  {og_tags("CheapVRAM — $/GB VRAM, Server RAM & Enterprise Drive Tracker", "Live shipped eBay $/GB VRAM, memory bandwidth (GB/s), ECC RAM & SAS/NVMe storage across US, AU & UK.", f"{SITE_URL}/")}
  <style>{SHARED_CSS}</style>
  <script type="application/ld+json">{json.dumps({"@context": "https://schema.org", "@type": "WebSite", "name": "CheapVRAM", "url": f"{SITE_URL}/", "potentialAction": {"@type": "SearchAction", "target": f"{SITE_URL}/?q={{search_term_string}}", "query-input": "required name=search_term_string"}})}</script>
</head>
<body>
  <div class="wrap">
    <header>
      <div class="brand">
        <h1><a href="/" style="color:inherit;text-decoration:none;">Cheap<span>VRAM</span></a></h1>
        <span class="tagline">Spec-checked $/GB &amp; $/TB eBay hardware tracker for Local LLMs &amp; Homelabs</span>
      </div>
      <div class="top-controls">
        <div class="region-group" role="group" aria-label="Marketplace Region">
          <button class="region-btn active" data-region="ALL">🌍 All</button>
          <button class="region-btn" data-region="US">🇺🇸 US</button>
          <button class="region-btn" data-region="AU">🇦🇺 AU</button>
          <button class="region-btn" data-region="DE">🇩🇪 DE</button>
          <button class="region-btn" data-region="UK">🇬🇧 UK</button>
        </div>
        <button id="theme-toggle" class="theme-btn" title="Switch Day / Dark mode">🌙 Dark</button>
        <nav class="nav-links">
          <a href="#guides">Price Guides</a>
          <a href="/about/">How It Works</a>
          <a href="/feed.xml">RSS</a>
        </nav>
      </div>
    </header>

    <div class="disclosure-bar">
      <span><strong>Affiliate Disclosure:</strong> As an eBay Partner, CheapVRAM may earn a commission from qualifying purchases at no extra cost to you.</span>
      <span class="mono">Updated: {html.escape(built_ts)}</span>
    </div>

    <div class="tabs" role="tablist">
      <button class="tab-btn active" data-tab="gpus">GPUs <span class="metric-pill">$/GB VRAM</span></button>
      <button class="tab-btn" data-tab="ram">RAM &amp; Server Memory <span class="metric-pill">$/GB</span></button>
      <button class="tab-btn" data-tab="storage">Enterprise Storage <span class="metric-pill">$/TB</span></button>
      <button class="tab-btn" data-tab="nodes">Systems &amp; Servers <span class="metric-pill">$/Node</span></button>
    </div>

    <div class="filter-panel">
      <div id="dynamic-filters"></div>
      <div class="search-row">
        <input id="search-box" class="search-input" type="search" placeholder="Search chip, capacity, SAS/ECC, model (e.g. V100, ECC UDIMM, M720q)...">
        <div class="toggles">
          <select id="model-select" class="pill" aria-label="Filter by specific model">
            <option value="all">Model: All</option>
          </select>
          <select id="max-price-select" class="pill" aria-label="Maximum total budget">
            <option value="0">Max Price: Any</option>
          </select>
          <select id="sort-select" class="pill" aria-label="Sort listings">
            <option value="unit:1">Sort: $/Unit (Low→High)</option>
            <option value="price:1">Sort: Total Price (Low→High)</option>
            <option value="pct:1">Sort: Best Deal (vs Median)</option>
            <option value="amount:0">Sort: Largest Spec</option>
          </select>
          <label><input type="checkbox" id="inc-ship" checked> Incl. ship</label>
          <label><input type="checkbox" id="hide-traps" checked> Hide traps <span id="trap-count" class="badge trap"></span></label>
          <span id="row-count" class="mono"></span>
          <button id="copy-link-btn" type="button" class="pill" title="Copy direct shareable URL for this exact filtered view">🔗 Copy Link</button>
        </div>
      </div>
    </div>

    <noscript>
      <div class="disclosure-bar" style="margin-top:12px;">JavaScript is required for interactive table filtering — browse the static HTML <a href="#guides">hardware price guides</a> below.</div>
    </noscript>

    <div id="data-status" class="disclosure-bar" style="margin-top:10px;">Loading live filters across US / AU / DE / UK… (showing top US GPU deals preview)</div>
    <div style="margin:6px 0 4px;font-size:11.5px;color:var(--muted);">Hourly eBay snapshots — hot deals move fast (top US deals checked live each hour).</div>

    <div class="table-wrap">
      <table>
        <thead>
          <tr>
            <th data-sort="unit">$/Unit ▲</th>
            <th data-sort="price">Total</th>
            <th data-sort="pct">vs 30d Median</th>
            <th data-sort="amount">Spec</th>
            <th>Region</th>
            <th>Hardware &amp; Spec Notes</th>
            <th>Link</th>
          </tr>
        </thead>
        <tbody id="rows">{fallback_rows_html}</tbody>
      </table>
    </div>

    <section id="guides">
      <h2 style="margin:28px 0 6px;font-size:16px;">Featured Hardware Comparisons</h2>
      <div class="guides-grid" style="margin-top:8px;margin-bottom:22px;">
        {comp_cards}
      </div>
      <h2 style="margin:20px 0 6px;font-size:16px;">Hardware Spec Cards &amp; 30-Day Fair-Price Guides</h2>
      <p style="margin:0;color:var(--muted);font-size:13px;">Reference pages with memory bandwidth (GB/s), power cable caveats, RDIMM vs ECC UDIMM rules, and SAS/U.2 controller notes.</p>
      <div class="guides-grid">
        {guide_cards}
      </div>
    </section>

    <footer>
      <div>CheapVRAM · Fast static HTML hardware index · 30d medians reflect observed eBay asking prices across <em>n</em> unique listings; domestic shipping uses representative metro postal codes.</div>
      <div>
        <a href="/about/">Methodology &amp; Compatibility Notes</a> ·
        <a href="/privacy/">Privacy &amp; Affiliate Disclosure</a> ·
        <a href="/sitemap.xml">Sitemap</a>
      </div>
    </footer>
  </div>

  <script>
  const DATA_URL = "/data/listings.json?v={data_ver}";
  const VALID_REGIONS = ["ALL", "US", "AU", "DE", "UK"];
  let ITEMS = [];
  let dataLoaded = false;
  let loadSeq = 0;
  const FALLBACK_ROWS_HTML = document.getElementById("rows").innerHTML;

  function safeGetStorage(key) {{
    try {{ return window.localStorage.getItem(key); }} catch (_) {{ return null; }}
  }}
  function safeSetStorage(key, val) {{
    try {{ window.localStorage.setItem(key, val); }} catch (_) {{}}
  }}

  const TAB_CONFIG = {{
    gpus: {{
      unitHeader: "$/GB VRAM",
      rows: [
        {{ key: "minAmount", label: "VRAM:", options: [["0","All"],["8","8GB+"],["12","12GB+"],["16","16GB+"],["24","24GB+"],["32","32GB+"]] }},
        {{ key: "subcat", label: "Form:", options: [["all","All"],["slot75w","Slot-Powered ≤75W"],["server","Server / Blower"],["consumer","Consumer"]] }},
        {{ key: "vendor", label: "Vendor:", options: [["all","All"],["nvidia","NVIDIA"],["amd","AMD"],["intel","Intel"]] }},
        {{ key: "bus", label: "Bus:", options: [["pcie","PCIe"],["sxm","SXM2 (Mezzanine)"],["all","All"]] }}
      ]
    }},
    ram: {{
      unitHeader: "$/GB RAM",
      rows: [
        {{ key: "minAmount", label: "Total Kit:", options: [["0","All"],["8","8GB+"],["16","16GB+"],["32","32GB+"],["64","64GB+"],["128","128GB+"],["256","256GB+"],["384","384GB+"],["512","512GB+"],["768","768GB+"]] }},
        {{ key: "stickMin", label: "Per Stick:", options: [["0","All"],["16","16GB/stick+"],["32","32GB/stick+"],["64","64GB/stick+"]] }},
        {{ key: "subcat", label: "Memory Type:", options: [["all","All"],["ddr4_rdimm","DDR4 RDIMM / LRDIMM"],["ddr4_ecc_udimm","DDR4 ECC UDIMM"],["ddr5_rdimm","DDR5 RDIMM"],["desktop_udimm","Desktop UDIMM"],["sodimm","Laptop / Mini-PC SODIMM"]] }}
      ]
    }},
    storage: {{
      unitHeader: "$/TB",
      rows: [
        {{ key: "subcat", label: "Section:", options: [["all","All"],["sas_25_ssd","2.5\\" SAS SSD"],["sas_25_hdd","2.5\\" SAS HDD"],["sas_35","3.5\\" SAS"],["u2_nvme","U.2 / U.3 NVMe"],["m2_nvme","M.2 NVMe"],["sata_25","2.5\\" SATA SSD"],["sata_35","3.5\\" SATA HDD"]] }},
        {{ key: "minAmount", label: "Capacity:", options: [["0","All"],["0.8","800GB+"],["1.8","1.8TB+"],["3.8","3.8TB+"],["8","8TB+"],["12","12TB+"]] }}
      ]
    }},
    nodes: {{
      unitHeader: "$/Node",
      rows: [
        {{ key: "subcat", label: "Chassis:", options: [["all","All"],["minipc","1L TinyMiniMicro"],["workstation","MoE Workstations"],["rack","Rack Servers (6/8-Ch)"],["unified","Unified Memory AI"]] }},
        {{ key: "extra", label: "RAM:", options: [["all","All"],["16","16GB+"],["32","32GB+"],["64","64GB+"],["128","128GB+"]] }}
      ]
    }}
  }};

  function detectDefaultRegion() {{
    const saved = safeGetStorage("cv_region");
    if (saved && VALID_REGIONS.includes(saved)) return saved;
    const tz = (Intl.DateTimeFormat().resolvedOptions().timeZone || "").toLowerCase();
    if (tz.startsWith("australia/")) return "AU";
    if (tz === "europe/berlin" || tz === "europe/vienna" || tz === "europe/zurich") return "DE";
    if (tz === "europe/london") return "UK";
    return "US";
  }}

  let state = {{
    tab: "gpus",
    region: detectDefaultRegion(),
    minAmount: "0",
    stickMin: "0",
    subcat: "all",
    vendor: "all",
    bus: "pcie",
    extra: "all",
    modelSlug: "all",
    maxPrice: "0",
    search: "",
    incShip: true,
    hideTraps: true,
    sortBy: "unit",
    sortAsc: true,
    urlTouched: false
  }};

  function initStateFromUrl() {{
    const sp = new URLSearchParams(window.location.search);
    if (!sp || ![...sp.keys()].length) return;
    state.urlTouched = true;
    const r = (sp.get("region") || "").toUpperCase();
    if (["ALL","US","AU","DE","UK"].includes(r)) state.region = r;
    const t = (sp.get("tab") || "").toLowerCase();
    if (TAB_CONFIG[t]) state.tab = t;
    if (sp.has("min")) state.minAmount = sp.get("min");
    if (sp.has("stick")) state.stickMin = sp.get("stick");
    if (sp.has("sub")) state.subcat = sp.get("sub");
    if (sp.has("vendor")) state.vendor = sp.get("vendor").toLowerCase();
    if (sp.has("bus") && ["pcie","sxm","all"].includes(sp.get("bus"))) state.bus = sp.get("bus");
    if (sp.has("extra")) state.extra = sp.get("extra");
    if (sp.has("model")) state.modelSlug = sp.get("model");
    if (sp.has("max")) state.maxPrice = sp.get("max");
    if (sp.has("q")) {{
      state.search = sp.get("q");
      document.getElementById("search-box").value = state.search;
    }}
    if (sp.has("sort")) {{
      const [by, asc] = sp.get("sort").split(":");
      if (["unit","price","pct","amount","bw","bw_cost"].includes(by)) {{
        state.sortBy = by;
        state.sortAsc = asc !== "0";
      }}
    }}
  }}

  function buildQueryString(forceRegion) {{
    const sp = new URLSearchParams();
    if (forceRegion || state.urlTouched) sp.set("region", state.region);
    if (state.tab !== "gpus") sp.set("tab", state.tab);
    if (state.minAmount !== "0") sp.set("min", state.minAmount);
    if (state.tab === "ram" && state.stickMin !== "0") sp.set("stick", state.stickMin);
    if (state.subcat !== "all") sp.set("sub", state.subcat);
    if (state.tab === "gpus" && state.vendor !== "all") sp.set("vendor", state.vendor);
    if (state.tab === "gpus" && state.bus !== "pcie") sp.set("bus", state.bus);
    if (state.tab === "nodes" && state.extra !== "all") sp.set("extra", state.extra);
    if (state.modelSlug !== "all") sp.set("model", state.modelSlug);
    if (state.maxPrice !== "0") sp.set("max", state.maxPrice);
    if (state.search.trim()) sp.set("q", state.search.trim());
    const curSort = `${{state.sortBy}}:${{state.sortAsc ? "1" : "0"}}`;
    if (curSort !== "unit:1") sp.set("sort", curSort);
    return sp.toString();
  }}

  function syncUrl() {{
    const qs = buildQueryString(false);
    const next = qs ? `${{window.location.pathname}}?${{qs}}` : window.location.pathname;
    window.history.replaceState(null, "", next);
  }}

  function badgeClass(b) {{
    const s = b.toLowerCase();
    if (s.includes("trap")) return "trap";
    if (s.includes("needs") || s.includes("server only") || s.includes("3ds") || s.includes("engineering sample") || s.includes("22110") || s.includes("shroud") || s.includes("520b") || s.includes("no fp16")) return "warn";
    if (s.includes("brand new") || s.includes("psu included") || s.includes("ecc udimm") || s.includes("plp") || s.includes("98%") || s.includes("97%")) return "good";
    return "";
  }}

  function esc(s) {{
    return String(s).replace(/[&<>"']/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]));
  }}

  function renderSortAndBudgetOptions() {{
    const sortEl = document.getElementById("sort-select");
    if (state.tab !== "gpus" && (state.sortBy === "bw" || state.sortBy === "bw_cost")) {{
      state.sortBy = "unit";
      state.sortAsc = true;
    }}
    const opts = [
      ["unit:1", "Sort: $/Unit (Low→High)"],
      ["price:1", "Sort: Total Price (Low→High)"],
      ["pct:1", "Sort: Best Deal (vs Median)"],
      ["amount:0", "Sort: Largest Spec"]
    ];
    if (state.tab === "gpus") {{
      opts.push(["bw:0", "Sort: Bandwidth (High→Low)"]);
      opts.push(["bw_cost:1", "Sort: $/100 GB/s (Low→High)"]);
    }}
    const targetVal = `${{state.sortBy}}:${{state.sortAsc ? "1" : "0"}}`;
    sortEl.innerHTML = opts.map(([v, lbl]) => `<option value="${{v}}" ${{v === targetVal ? "selected" : ""}}>${{esc(lbl)}}</option>`).join("");

    const sym = state.region === "AU" ? "A$" : (state.region === "UK" ? "£" : (state.region === "DE" ? "€" : "$"));
    const maxEl = document.getElementById("max-price-select");
    const budgets = [
      ["0", "Max Price: Any"],
      ["100", `Max: ≤${{sym}}100`],
      ["200", `Max: ≤${{sym}}200`],
      ["350", `Max: ≤${{sym}}350`],
      ["600", `Max: ≤${{sym}}600`],
      ["1000", `Max: ≤${{sym}}1000`]
    ];
    maxEl.innerHTML = budgets.map(([v, lbl]) => `<option value="${{v}}" ${{String(state.maxPrice) === v ? "selected" : ""}}>${{esc(lbl)}}</option>`).join("");
  }}

  function renderModelSelect() {{
    const modelEl = document.getElementById("model-select");
    const counts = new Map();
    const labels = new Map();
    ITEMS.forEach(it => {{
      if (it.tab !== state.tab) return;
      if (it.is_trap && state.hideTraps) return;
      if (state.region !== "ALL" && it.region !== state.region) return;
      if (state.tab === "gpus") {{
        if (state.bus === "pcie" && it.subcat === "server_sxm") return;
        if (state.bus === "sxm" && it.subcat !== "server_sxm") return;
        if (state.vendor !== "all" && !(it.model || "").toLowerCase().includes(state.vendor)) return;
      }}
      const key = it.slug;
      counts.set(key, (counts.get(key) || 0) + 1);
      if (!labels.has(key)) labels.set(key, it.model);
    }});
    const entries = [...counts.entries()].sort((a, b) => (labels.get(a[0]) || "").localeCompare(labels.get(b[0]) || ""));
    if (state.modelSlug !== "all" && !counts.has(state.modelSlug)) {{
      // Keep selection if user explicitly navigated via URL, otherwise show it with (0)
      labels.set(state.modelSlug, state.modelSlug);
    }}
    let htmlOpts = `<option value="all" ${{state.modelSlug === "all" ? "selected" : ""}}>Model: All (${{entries.length}})</option>`;
    entries.forEach(([slug, cnt]) => {{
      const sel = state.modelSlug === slug ? "selected" : "";
      htmlOpts += `<option value="${{esc(slug)}}" ${{sel}}>${{esc(labels.get(slug))}} (${{cnt}})</option>`;
    }});
    modelEl.innerHTML = htmlOpts;
  }}

  function renderFilters() {{
    const cfg = TAB_CONFIG[state.tab];
    const container = document.getElementById("dynamic-filters");
    container.innerHTML = cfg.rows.map(r => {{
      const pills = r.options.map(([val, label]) => {{
        const active = String(state[r.key]) === String(val) ? "active" : "";
        return `<button class="pill ${{active}}" data-fkey="${{r.key}}" data-fval="${{esc(val)}}">${{esc(label)}}</button>`;
      }}).join("");
      return `<div class="filter-row" style="margin-bottom:4px;"><span class="filter-label">${{esc(r.label)}}</span>${{pills}}</div>`;
    }}).join("");

    container.querySelectorAll(".pill").forEach(btn => {{
      btn.addEventListener("click", () => {{
        state.urlTouched = true;
        state[btn.dataset.fkey] = btn.dataset.fval;
        renderFilters();
        if (dataLoaded) {{
          renderModelSelect();
          renderTable();
        }}
        syncUrl();
      }});
    }});

    renderSortAndBudgetOptions();
    if (dataLoaded) renderModelSelect();
  }}

  function renderTable() {{
    const q = state.search.trim().toLowerCase();
    const minAmt = parseFloat(state.minAmount || "0");
    const stickMin = parseFloat(state.stickMin || "0");
    const maxBudget = parseFloat(state.maxPrice || "0");
    const fx = {{ USD: 1.0, GBP: 1.27, AUD: 0.65, EUR: 1.08 }};
    const unitVal = it => state.incShip ? it.unit_shipped : it.unit_base;
    const priceVal = it => state.incShip ? it.shipped_total : it.price;
    const norm = (val, cur) => state.region === "ALL" ? val * (fx[cur] || 1.0) : val;

    let trapsBlocked = 0;

    let list = ITEMS.filter(it => {{
      if (it.tab !== state.tab) return false;
      if (state.region !== "ALL" && it.region !== state.region) return false;
      if (it.unit_amount < minAmt) return false;
      if (state.modelSlug !== "all" && it.slug !== state.modelSlug) return false;
      if (maxBudget > 0 && norm(priceVal(it), it.currency) > maxBudget) return false;
      if (state.subcat !== "all") {{
        if (state.tab === "gpus" && state.subcat === "server") {{
          if (it.subcat !== "server" && it.subcat !== "server_sxm") return false;
        }} else if (it.subcat !== state.subcat) {{
          return false;
        }}
      }}
      if (state.tab === "gpus") {{
        if (state.bus === "pcie" && it.subcat === "server_sxm") return false;
        if (state.bus === "sxm" && it.subcat !== "server_sxm") return false;
        if (state.vendor !== "all" && !(it.model || "").toLowerCase().includes(state.vendor)) return false;
      }}
      if (state.tab === "ram" && stickMin > 0) {{
        const sGb = it.stick_gb || it.unit_amount || 0;
        if (sGb < stickMin) return false;
      }}
      if (state.tab === "nodes" && state.extra !== "all") {{
        const m = it.title.match(/\\b(16|32|48|64|96|128|192|256|384|512)\\s*GB\\s*(?:DDR[345]|ECC|RDIMM|UDIMM|RAM|Memory|Unified)/i) || it.title.match(/\\b(16|32|48|64|96|128|192|256|384|512)\\s*GB\\b(?!\\s*(?:SSD|NVMe|HDD|SAS|SATA|M\\.2|Storage|Flash|Drive))/i);
        const ramGb = m ? parseInt(m[1], 10) : 0;
        if (ramGb < parseInt(state.extra, 10)) return false;
      }}
      if (q) {{
        const hay = (it.model + " " + it.title + " " + (it.badges || []).join(" ") + " " + (it.ai_note || "")).toLowerCase();
        if (!hay.includes(q)) return false;
      }}
      if (it.is_trap && state.hideTraps) {{
        trapsBlocked++;
        return false;
      }}
      return true;
    }});

    list.sort((a, b) => {{
      let va, vb;
      if (state.sortBy === "unit") {{ va = norm(unitVal(a), a.currency); vb = norm(unitVal(b), b.currency); }}
      else if (state.sortBy === "price") {{ va = norm(priceVal(a), a.currency); vb = norm(priceVal(b), b.currency); }}
      else if (state.sortBy === "pct") {{ va = -a.pct_below_median; vb = -b.pct_below_median; }}
      else if (state.sortBy === "bw") {{ va = a.bandwidth_gbs || 0; vb = b.bandwidth_gbs || 0; }}
      else if (state.sortBy === "bw_cost") {{
        va = (a.bandwidth_gbs > 0) ? norm(priceVal(a), a.currency) / (a.bandwidth_gbs / 100.0) : 999999;
        vb = (b.bandwidth_gbs > 0) ? norm(priceVal(b), b.currency) / (b.bandwidth_gbs / 100.0) : 999999;
      }}
      else {{ va = a.unit_amount; vb = b.unit_amount; }}
      return state.sortAsc ? (va - vb) : (vb - va);
    }});

    document.getElementById("trap-count").textContent = trapsBlocked > 0 ? `${{trapsBlocked}} blocked` : "active";
    document.getElementById("row-count").textContent = `${{list.length}} listings`;

    const tbody = document.getElementById("rows");
    if (!list.length) {{
      tbody.innerHTML = `<tr><td colspan="7" style="text-align:center;color:var(--muted);padding:24px;">No tracked deals match this filter combination right now — try widening <strong>Max Price</strong>, clearing <strong>Model</strong>, or switching Region to <strong>All</strong>.</td></tr>`;
      return;
    }}

    tbody.innerHTML = list.map(it => {{
      const u = unitVal(it).toFixed(2);
      const p = priceVal(it).toFixed(2);
      const shipKnown = it.shipping_known !== 0;
      const shipNote = !shipKnown
        ? (state.incShip ? `(+ ship TBD)` : `ship TBD`)
        : (state.incShip
          ? (it.shipping > 0 ? `(incl. ${{it.currency_symbol}}${{it.shipping.toFixed(0)}} ship)` : `(free ship)`)
          : (it.shipping > 0 ? `+${{it.currency_symbol}}${{it.shipping.toFixed(0)}} ship` : `free ship`));
      const nTag = it.median_n > 0 ? ` (n=${{it.median_n}})` : ``;
      const medBadge = it.pct_below_median >= 5 && !it.is_trap
        ? `<span class="deal-good">-${{it.pct_below_median.toFixed(0)}}% vs ask${{nTag}}</span>`
        : `<span class="mono" style="color:var(--muted);">${{it.currency_symbol}}${{it.median_30d.toFixed(0)}} ask med${{nTag}}</span>`;
      const badges = (it.badges || []).map(b => `<span class="badge ${{badgeClass(b)}}">${{esc(b)}}</span>`).join("");

      let specCell = it.tab === "nodes" ? "1 Node" : esc(`${{it.unit_amount}} ${{it.unit_label}}`);
      if (it.tab === "gpus" && it.bandwidth_gbs > 0) {{
        specCell += `<div style="color:var(--muted);font-size:11px;">${{it.bandwidth_gbs}} GB/s</div>`;
      }} else if (it.tab === "ram" && it.stick_gb > 0 && it.stick_gb < it.unit_amount) {{
        specCell += `<div style="color:var(--muted);font-size:11px;">${{it.stick_gb}}GB/stick</div>`;
      }}

      const noteHtml = it.ai_note ? `<div class="ai-note">${{esc(it.ai_note)}}</div>` : "";
      let seenNote = "";
      if (typeof it.seen_ts === "number" && Number.isFinite(it.seen_ts) && it.seen_ts > 0) {{
        const ageMin = Math.max(0, Math.floor((Date.now() - it.seen_ts * 1000) / 60000));
        const ageStr = ageMin < 1 ? "<1m" : (ageMin < 60 ? `${{ageMin}}m` : (ageMin < 2880 ? `${{Math.floor(ageMin / 60)}}h` : `${{Math.floor(ageMin / 1440)}}d`));
        seenNote = `<div style="color:var(--muted);font-size:10.5px;">Seen ${{ageStr}} ago</div>`;
      }}

      return `<tr class="${{it.is_trap ? 'trap-row' : ''}}">
        <td class="unit-price">${{esc(it.currency_symbol)}}${{u}}<span style="color:var(--muted);font-weight:400;font-size:11px;">/${{esc(it.unit_label)}}</span></td>
        <td class="mono"><strong>${{esc(it.currency_symbol)}}${{p}}</strong><div style="color:var(--muted);font-size:11px;">${{esc(shipNote)}}</div></td>
        <td>${{medBadge}}</td>
        <td class="mono">${{specCell}}</td>
        <td class="mono">${{esc(it.region)}}${{seenNote}}</td>
        <td>
          <div><a href="${{esc(it.url)}}" target="_blank" rel="nofollow sponsored noopener"><strong>${{esc(it.title)}}</strong></a></div>
          <div>${{badges}} <a href="/guides/${{esc(it.slug)}}/" style="font-size:11.5px;margin-left:4px;">[${{esc(it.model)}} specs &amp; guide]</a></div>
          ${{noteHtml}}
        </td>
        <td><a class="buy-btn" href="${{esc(it.url)}}" target="_blank" rel="nofollow sponsored noopener">View on eBay ↗</a></td>
      </tr>`;
    }}).join("");
  }}

  function isValidRow(it) {{
    if (!it || typeof it !== "object") return false;
    const reqStr = ["tab", "region", "slug", "model", "title", "url", "currency", "currency_symbol", "unit_label", "subcat"];
    for (let i = 0; i < reqStr.length; i++) {{
      if (typeof it[reqStr[i]] !== "string") return false;
    }}
    if (!it.url.startsWith("https://")) return false;
    const reqNum = ["price", "shipping", "unit_amount", "unit_shipped", "unit_base", "shipped_total", "median_30d", "pct_below_median"];
    for (let i = 0; i < reqNum.length; i++) {{
      if (typeof it[reqNum[i]] !== "number" || !Number.isFinite(it[reqNum[i]])) return false;
    }}
    if (it.badges != null && !Array.isArray(it.badges)) return false;
    if (it.seen_ts != null && (typeof it.seen_ts !== "number" || !Number.isFinite(it.seen_ts) || it.seen_ts <= 0)) return false;
    return true;
  }}

  async function loadListings(isRetry) {{
    const seq = ++loadSeq;
    const statusEl = document.getElementById("data-status");
    if (statusEl) {{
      statusEl.style.display = "";
      statusEl.textContent = "Loading live filters across US / AU / DE / UK… (showing top US GPU deals preview)";
    }}
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 12000);
    try {{
      const url = isRetry ? `${{DATA_URL}}&r=${{Date.now()}}` : DATA_URL;
      const resp = await fetch(url, {{ signal: ctrl.signal, cache: isRetry ? "no-store" : "default" }});
      if (!resp.ok) throw new Error(`HTTP ${{resp.status}}`);
      const ctype = (resp.headers.get("content-type") || "").toLowerCase();
      if (!ctype.includes("application/json")) throw new Error("Unexpected content-type");
      const data = await resp.json();
      if (!Array.isArray(data) || !data.every(isValidRow)) throw new Error("Invalid listings schema");
      if (seq !== loadSeq) return;
      ITEMS = data;
      renderFilters();
      renderModelSelect();
      renderTable();
      dataLoaded = true;
      if (statusEl) statusEl.style.display = "none";
    }} catch (_err) {{
      if (seq !== loadSeq) return;
      dataLoaded = false;
      ITEMS = [];
      document.getElementById("rows").innerHTML = FALLBACK_ROWS_HTML;
      if (statusEl) {{
        statusEl.style.display = "";
        statusEl.innerHTML = '<span>Live filter data unavailable — showing static top US GPU deals.</span> <button type="button" id="retry-load-btn" class="pill">Retry</button>';
        const retryBtn = document.getElementById("retry-load-btn");
        if (retryBtn) retryBtn.addEventListener("click", () => loadListings(true));
      }}
    }} finally {{
      clearTimeout(timer);
    }}
  }}

  initStateFromUrl();

  document.querySelectorAll(".region-btn").forEach(btn => {{
    btn.classList.toggle("active", btn.dataset.region === state.region);
    btn.addEventListener("click", () => {{
      state.urlTouched = true;
      state.region = btn.dataset.region;
      safeSetStorage("cv_region", state.region);
      document.querySelectorAll(".region-btn").forEach(b => b.classList.toggle("active", b.dataset.region === state.region));
      renderSortAndBudgetOptions();
      if (dataLoaded) {{
        renderModelSelect();
        renderTable();
      }}
      syncUrl();
    }});
  }});

  document.querySelectorAll(".tab-btn").forEach(btn => {{
    btn.classList.toggle("active", btn.dataset.tab === state.tab);
    btn.addEventListener("click", () => {{
      state.urlTouched = true;
      state.tab = btn.dataset.tab;
      state.minAmount = "0";
      state.stickMin = "0";
      state.subcat = "all";
      state.vendor = "all";
      state.bus = "pcie";
      state.extra = "all";
      state.modelSlug = "all";
      document.querySelectorAll(".tab-btn").forEach(b => b.classList.toggle("active", b.dataset.tab === state.tab));
      renderFilters();
      if (dataLoaded) renderTable();
      syncUrl();
    }});
  }});

  document.getElementById("model-select").addEventListener("change", e => {{
    state.urlTouched = true;
    state.modelSlug = e.target.value;
    if (dataLoaded) renderTable();
    syncUrl();
  }});

  document.getElementById("max-price-select").addEventListener("change", e => {{
    state.urlTouched = true;
    state.maxPrice = e.target.value;
    if (dataLoaded) renderTable();
    syncUrl();
  }});

  document.getElementById("search-box").addEventListener("input", e => {{
    state.urlTouched = true;
    state.search = e.target.value;
    if (dataLoaded) renderTable();
    syncUrl();
  }});

  document.getElementById("sort-select").addEventListener("change", e => {{
    state.urlTouched = true;
    const [by, asc] = e.target.value.split(":");
    state.sortBy = by;
    state.sortAsc = asc === "1";
    if (dataLoaded) renderTable();
    syncUrl();
  }});

  document.getElementById("inc-ship").addEventListener("change", e => {{
    state.incShip = e.target.checked;
    if (dataLoaded) renderTable();
  }});
  document.getElementById("hide-traps").addEventListener("change", e => {{
    state.hideTraps = e.target.checked;
    if (dataLoaded) {{
      renderModelSelect();
      renderTable();
    }}
  }});

  document.getElementById("copy-link-btn").addEventListener("click", () => {{
    const qs = buildQueryString(true);
    const shareUrl = `${{window.location.origin}}${{window.location.pathname}}${{qs ? "?" + qs : ""}}`;
    const btn = document.getElementById("copy-link-btn");
    if (navigator.clipboard && navigator.clipboard.writeText) {{
      navigator.clipboard.writeText(shareUrl).then(() => {{
        btn.textContent = "✓ Copied!";
        setTimeout(() => {{ btn.textContent = "🔗 Copy Link"; }}, 1600);
      }});
    }} else {{
      window.prompt("Copy shareable view link:", shareUrl);
    }}
  }});

  document.querySelectorAll("th[data-sort]").forEach(th => {{
    th.addEventListener("click", () => {{
      state.urlTouched = true;
      const key = th.dataset.sort;
      if (state.sortBy === key) state.sortAsc = !state.sortAsc;
      else {{ state.sortBy = key; state.sortAsc = true; }}
      renderSortAndBudgetOptions();
      if (dataLoaded) renderTable();
      syncUrl();
    }});
  }});

  renderFilters();
  loadListings(false);

  const themeBtn = document.getElementById("theme-toggle");
  function applyTheme(t) {{
    document.documentElement.setAttribute("data-theme", t);
    themeBtn.textContent = t === "dark" ? "☀️ Day" : "🌙 Dark";
    safeSetStorage("cv_theme", t);
  }}
  applyTheme(safeGetStorage("cv_theme") || "light");
  themeBtn.addEventListener("click", () => {{
    const cur = document.documentElement.getAttribute("data-theme") || "light";
    applyTheme(cur === "dark" ? "light" : "dark");
  }});
  </script>
</body>
</html>
"""


def resolve_guide_title(slug: str, fallback_model: str) -> str:
    """Return canonical guide title from SLUG_SPECS or fall back to the model name."""
    return SLUG_SPECS.get(slug, {}).get("guide_title") or fallback_model


def build_guide_page(slug: str, group: list[dict], built_ts: str, related_links: list[tuple[str, str, str]]) -> str:
    clean = [x for x in group if not x.get("is_trap")] or group
    title_model = resolve_guide_title(slug, clean[0]["model"])
    tab = clean[0]["tab"]
    spec_info = SLUG_SPECS.get(slug, {})
    summary_text = spec_info.get(
        "summary",
        f"Live shipped eBay price benchmarks and deterministic spec checks for {title_model} across US, AU, and UK.",
    )
    specs_list = spec_info.get("specs", [])
    page_url = f"{SITE_URL}/guides/{slug}/"

    # Single-currency AggregateOffer (prefer US -> DE -> UK -> AU so currencies never mix in Schema.org)
    by_reg: dict[str, list[dict]] = {}
    for x in clean:
        by_reg.setdefault(x.get("region", "US"), []).append(x)

    schema_group = by_reg.get("US") or by_reg.get("DE") or by_reg.get("UK") or by_reg.get("AU") or clean
    low_price = min(x["shipped_total"] for x in schema_group)
    high_price = max(x["shipped_total"] for x in schema_group)
    schema_currency = schema_group[0]["currency"]

    if spec_info.get("schema_type") == "CollectionPage":
        schema = {
            "@context": "https://schema.org",
            "@type": "CollectionPage",
            "name": title_model,
            "description": summary_text,
            "url": page_url,
        }
    else:
        schema = {
            "@context": "https://schema.org",
            "@type": "Product",
            "name": title_model,
            "description": summary_text,
            "offers": {
                "@type": "AggregateOffer",
                "lowPrice": f"{low_price:.2f}",
                "highPrice": f"{high_price:.2f}",
                "priceCurrency": schema_currency,
                "offerCount": len(schema_group),
            },
        }

    specs_html = ""
    if specs_list:
        kv_items = "\n".join(
            f'<div class="spec-kv"><span>{html.escape(k)}</span><strong>{html.escape(v)}</strong></div>'
            for k, v in specs_list
        )
        specs_html = f'<div class="spec-grid">{kv_items}</div>'

    region_sections = []
    for reg in ("US", "AU", "DE", "UK"):
        r_items = sorted(by_reg.get(reg, []), key=lambda x: x["unit_shipped"])
        if not r_items:
            continue
        rows_html = "\n".join(
            f"""<tr>
              <td class="unit-price">{html.escape(x['currency_symbol'])}{x['unit_shipped']:.2f}/{html.escape(x['unit_label'])}</td>
              <td class="mono"><strong>{html.escape(x['currency_symbol'])}{x['shipped_total']:.2f}</strong></td>
              <td>
                <a href="{html.escape(x['url'])}" target="_blank" rel="nofollow sponsored noopener"><strong>{html.escape(x['title'])}</strong></a>
                <div>{" ".join(f'<span class="badge {cls}">{html.escape(b)}</span>' if (cls := _badge_class_py(str(b))) else f'<span class="badge">{html.escape(b)}</span>' for b in (x.get('badges') or []))}</div>
              </td>
              <td><a class="buy-btn" href="{html.escape(x['url'])}" target="_blank" rel="nofollow sponsored noopener">View on eBay ↗</a></td>
            </tr>"""
            for x in r_items
        )
        deep_url = f"/?region={reg}&tab={urllib.parse.quote(tab)}&model={urllib.parse.quote(slug)}"
        if clean[0].get("subcat") == "server_sxm":
            deep_url += "&bus=sxm"
        region_sections.append(f"""
        <div style="display:flex;justify-content:space-between;align-items:baseline;flex-wrap:wrap;margin:20px 0 6px;gap:8px;">
          <h3 style="margin:0;font-size:15px;">{html.escape(REGION_LABELS.get(reg, reg))}</h3>
          <a href="{html.escape(deep_url)}" style="font-size:12.5px;">Open in live filterable tracker →</a>
        </div>
        <div class="table-wrap" style="margin-top:6px;">
          <table>
            <thead><tr><th>Shipped $/Unit</th><th>Shipped Total</th><th>Tracked Listing &amp; Badges</th><th>Link</th></tr></thead>
            <tbody>{rows_html}</tbody>
          </table>
        </div>""")

    meta_desc = summary_text[:155].rsplit(" ", 1)[0] + "..." if len(summary_text) > 158 else summary_text
    best_overall = min(schema_group, key=lambda x: x["unit_shipped"])
    og_title = f"{title_model} — From {best_overall['currency_symbol']}{best_overall['unit_shipped']:.2f}/{best_overall['unit_label']} ({best_overall['region']})"
    bw = spec_info.get("bandwidth_gbs")
    if bw:
        og_title += f" · {bw} GB/s"

    bc_schema = breadcrumb_schema(title_model, page_url)
    related_html = ""
    if related_links:
        cards = "\n".join(
            f'<a class="guide-card" href="/guides/{html.escape(r_slug)}/"><h3>{html.escape(r_title)}</h3><p>{html.escape(r_sub)}</p></a>'
            for r_slug, r_title, r_sub in related_links[:4]
        )
        related_html = f'<section style="margin-top:24px;"><h3 style="margin:0 0 8px;font-size:15px;">Related Guides &amp; Comparisons</h3><div class="guides-grid" style="margin-top:0;">{cards}</div></section>'

    companions_html = render_build_companions(slug)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{html.escape(title_model)} Used Price Tracker, Bandwidth &amp; Homelab Guide — CheapVRAM</title>
  <meta name="description" content="{html.escape(meta_desc)}">
  <link rel="canonical" href="{html.escape(page_url)}">
  {og_tags(og_title, meta_desc, page_url)}
  <style>{SHARED_CSS}</style>
  <script type="application/ld+json">{json.dumps(schema)}</script>
  <script type="application/ld+json">{json.dumps(bc_schema)}</script>
</head>
<body>
  <div class="wrap">
    <header>
      <div class="brand">
        <h1><a href="/" style="color:inherit;text-decoration:none;">Cheap<span>VRAM</span></a></h1>
        <span class="tagline"><a href="/?tab={html.escape(tab)}&amp;model={html.escape(slug)}">← Filter {html.escape(title_model)} in Interactive Tracker</a></span>
      </div>
    </header>
    <div class="disclosure-bar">
      <span><strong>Affiliate Disclosure:</strong> As an eBay Partner, CheapVRAM may earn a commission from qualifying purchases at no extra cost to you.</span>
      <span class="mono">Updated: {html.escape(built_ts)}</span>
    </div>
    <h2 style="margin:20px 0 6px;">{html.escape(title_model)} — Used Price &amp; Compatibility Guide</h2>
    <div class="spec-card">
      <p style="margin:0;line-height:1.55;">{html.escape(summary_text)}</p>
      {specs_html}
    </div>
    {companions_html}
    {"".join(region_sections)}
    {related_html}
    <footer>
      <div><a href="/">CheapVRAM Home</a> · <a href="/about/">How It Works</a> · <a href="/privacy/">Privacy &amp; Disclosure</a></div>
    </footer>
  </div>
</body>
</html>
"""


def build_comparison_page(comp: dict, by_slug: dict[str, list[dict]], built_ts: str) -> str:
    rows_html = []
    for label, slug in comp["models"]:
        grp = by_slug.get(slug, [])
        spec_info = SLUG_SPECS.get(slug, {})
        bw = spec_info.get("bandwidth_gbs", 0)
        bw_str = f"{bw:,} GB/s" if bw else "—"

        def low_str(reg: str) -> str:
            r_items = [x for x in grp if x.get("region") == reg]
            if not r_items:
                return "—"
            best = min(r_items, key=lambda x: x["shipped_total"])
            return f"{best['currency_symbol']}{best['shipped_total']:,.0f} ({best['currency_symbol']}{best['unit_shipped']:.2f}/{best['unit_label']})"

        rows_html.append(f"""<tr>
          <td>
            <a href="/guides/{html.escape(slug)}/"><strong>{html.escape(label)}</strong></a>
            <div class="ai-note">{html.escape(spec_info.get("short_note", ""))}</div>
          </td>
          <td class="mono">{html.escape(bw_str)}</td>
          <td class="mono">{html.escape(low_str("US"))}</td>
          <td class="mono">{html.escape(low_str("AU"))}</td>
          <td class="mono">{html.escape(low_str("DE"))}</td>
          <td class="mono">{html.escape(low_str("UK"))}</td>
          <td><a class="buy-btn" href="/guides/{html.escape(slug)}/">Guide →</a></td>
        </tr>""")

    verdict = comp["verdict"]
    meta_desc = verdict[:155].rsplit(" ", 1)[0] + "..." if len(verdict) > 158 else verdict
    page_url = f"{SITE_URL}/guides/{comp['slug']}/"
    bc_schema = breadcrumb_schema(comp["title"], page_url)
    faqs = comp.get("faqs", [])
    faq_schema = {
        "@context": "https://schema.org",
        "@type": "FAQPage",
        "mainEntity": [
            {"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": a}}
            for q, a in faqs
        ],
    }
    faq_html = ""
    if faqs:
        faq_items = "\n".join(
            f'<div style="margin-top:10px;"><strong>{html.escape(q)}</strong><p style="margin:3px 0 0;color:var(--muted);">{html.escape(a)}</p></div>'
            for q, a in faqs
        )
        faq_html = f'<div class="spec-card"><h3 style="margin:0 0 4px;font-size:15px;">Frequently Asked Questions</h3>{faq_items}</div>'

    other_comps = [c for c in COMPARISON_GUIDES if c["slug"] != comp["slug"]][:4]
    rel_cards = "\n".join(
        f'<a class="guide-card" href="/guides/{html.escape(c["slug"])}/"><h3>{html.escape(c["title"])}</h3><p>Side-by-side live benchmark →</p></a>'
        for c in other_comps
    )
    rel_html = f'<section style="margin-top:24px;"><h3 style="margin:0 0 8px;font-size:15px;">Related Hardware Comparisons</h3><div class="guides-grid" style="margin-top:0;">{rel_cards}</div></section>'

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{html.escape(comp["title"])} — Live eBay Price Comparison — CheapVRAM</title>
  <meta name="description" content="{html.escape(meta_desc)}">
  <link rel="canonical" href="{html.escape(page_url)}">
  {og_tags(comp["title"], meta_desc, page_url)}
  <style>{SHARED_CSS}</style>
  <script type="application/ld+json">{json.dumps(bc_schema)}</script>
  <script type="application/ld+json">{json.dumps(faq_schema)}</script>
</head>
<body>
  <div class="wrap">
    <header>
      <div class="brand">
        <h1><a href="/" style="color:inherit;text-decoration:none;">Cheap<span>VRAM</span></a></h1>
        <span class="tagline"><a href="{html.escape(comp["deep_url"])}">← Open in Live Interactive Tracker</a></span>
      </div>
    </header>
    <div class="disclosure-bar">
      <span><strong>Affiliate Disclosure:</strong> As an eBay Partner, CheapVRAM may earn a commission from qualifying purchases at no extra cost to you.</span>
      <span class="mono">Updated: {html.escape(built_ts)}</span>
    </div>
    <h2 style="margin:20px 0 6px;">{html.escape(comp["title"])}</h2>
    <div class="spec-card">
      <p style="margin:0;line-height:1.55;"><strong>Homelab Verdict:</strong> {html.escape(verdict)}</p>
    </div>
    <div class="table-wrap">
      <table>
        <thead><tr><th>Hardware &amp; Spec Notes</th><th>Bandwidth</th><th>US Low</th><th>AU Low</th><th>DE Low</th><th>UK Low</th><th>Details</th></tr></thead>
        <tbody>{"".join(rows_html)}</tbody>
      </table>
    </div>
    {faq_html}
    {rel_html}
    <footer>
      <div><a href="/">CheapVRAM Home</a> · <a href="/about/">How It Works</a> · <a href="/privacy/">Privacy &amp; Disclosure</a></div>
    </footer>
  </div>
</body>
</html>
"""


def build_static_info_pages() -> None:
    about_dir = DIST / "about"
    about_dir.mkdir(parents=True, exist_ok=True)
    (about_dir / "index.html").write_text(f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
  <title>How CheapVRAM Works — Spec-Checked Used Hardware Index</title>
  <link rel="canonical" href="{SITE_URL}/about/">
  <style>{SHARED_CSS}</style>
</head>
<body>
  <div class="wrap prose">
    <h1><a href="/" style="color:var(--text);text-decoration:none;">Cheap<span style="color:var(--accent);">VRAM</span></a> — How It Works</h1>
    <p>Buying used GPUs, ECC server RAM, enterprise SAS/NVMe storage, and 1L Mini-PCs on eBay is full of traps: heatsink-only GPU shells, SXM2 mezzanine cards mixed into PCIe searches, single-stick listings disguised as kits, Registered RDIMMs that refuse to boot in Xeon-E / Ryzen Unbuffered boards, and 12Gb/s SAS or 520-byte NetApp drives sold to buyers without an HBA.</p>
    <h2>What CheapVRAM v1.1 Does Differently</h2>
    <ul>
      <li><strong>True Shipped $/Unit &amp; GPU Bandwidth Math:</strong> Every GPU (`$/GB VRAM` + `GB/s` memory bandwidth), memory kit (`$/GB` + per-stick density), and drive (`$/TB`) includes shipping by default across US, AU, DE, and UK marketplaces.</li>
      <li><strong>Dual-Sort Floor + Freshness Window:</strong> Alternates lowest-price sweeps (`limit=100` with category &amp; price-floor guards) and newly-listed sweeps every hour, while automatically expiring stale/sold listings within hours.</li>
      <li><strong>Pre-Filtered Trap Removal:</strong> "For parts / not working" conditions, adapter/cable accessories, heatsink-only shells, drive trays, `<70%` SMART health drives, and `<30%` price anomalies are flagged automatically via deterministic rules.</li>
      <li><strong>Shareable Deep Links &amp; Zero Bloat:</strong> Pure static HTML, URL-synced filters (`🔗 Copy Link`), no popups, no ad networks.</li>
    </ul>
    <p><a href="/">← Return to Live Price Tracker</a></p>
  </div>
</body>
</html>
""", encoding="utf-8")

    priv_dir = DIST / "privacy"
    priv_dir.mkdir(parents=True, exist_ok=True)
    (priv_dir / "index.html").write_text(f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Privacy &amp; Affiliate Disclosure — CheapVRAM</title>
  <link rel="canonical" href="{SITE_URL}/privacy/">
  <style>{SHARED_CSS}</style>
</head>
<body>
  <div class="wrap prose">
    <h1>Privacy &amp; Affiliate Disclosure</h1>
    <p><strong>eBay Partner Network Disclosure:</strong> CheapVRAM participates in the eBay Partner Network, an affiliate program designed to provide a means for sites to earn fees by linking to eBay.com, eBay.com.au, eBay.de, eBay.co.uk, and affiliated sites. When you click on links to various merchants on this site and make a purchase, this can result in this site earning a commission at no additional cost to you.</p>
    <p><strong>Privacy &amp; Cookies:</strong> CheapVRAM itself stores only your selected marketplace region and theme preference in your browser's local storage and runs zero third-party ad trackers. When clicking outbound links to eBay, eBay may set standard affiliate attribution cookies in accordance with eBay's Privacy Notice.</p>
    <p><a href="/">← Return to CheapVRAM</a></p>
  </div>
</body>
</html>
""", encoding="utf-8")

    (DIST / "404.html").write_text(f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="robots" content="noindex">
  <title>Page Not Found — CheapVRAM</title>
  <link rel="icon" type="image/svg+xml" href="/favicon.svg">
  <style>{SHARED_CSS}</style>
</head>
<body>
  <div class="wrap prose">
    <h1><a href="/" style="color:var(--text);text-decoration:none;">Cheap<span style="color:var(--accent);">VRAM</span></a> — 404</h1>
    <p>That hardware guide or route does not exist.</p>
    <p><a class="buy-btn" href="/">← Back to Live Price Tracker</a> &nbsp; <a href="/guides/best-cheap-24gb-gpu/">Best Cheap 24GB GPU Guide →</a></p>
  </div>
</body>
</html>
""", encoding="utf-8")


def main() -> None:
    src_file = DATA_FILE if DATA_FILE.exists() else SEED_FILE
    raw_items = json.loads(src_file.read_text(encoding="utf-8"))
    items = enrich_items(raw_items)
    built_ts = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    DIST.mkdir(parents=True, exist_ok=True)

    # Group guides by slug
    by_slug: dict[str, list[dict]] = {}
    for it in items:
        if not it.get("is_trap"):
            by_slug.setdefault(it["slug"], []).append(it)

    guides_meta = []
    for slug, grp in sorted(by_slug.items()):
        us_grp = [x for x in grp if x.get("region") == "US"] or grp
        best = min(us_grp, key=lambda x: x["unit_shipped"])
        guides_meta.append({
            "slug": slug,
            "title": resolve_guide_title(slug, grp[0]["model"]),
            "tab": grp[0]["tab"],
            "count": len(grp),
            "best_unit": f"{best['currency_symbol']}{best['unit_shipped']:.2f}/{best['unit_label']}",
        })

    for slug, grp in sorted(by_slug.items()):
        tab = grp[0]["tab"]
        rel: list[tuple[str, str, str]] = []
        for comp in COMPARISON_GUIDES:
            if any(m_slug == slug for _, m_slug in comp["models"]):
                rel.append((comp["slug"], comp["title"], "Comparison benchmark →"))
                break
        for gm in guides_meta:
            if len(rel) >= 4:
                break
            if gm["slug"] != slug and gm["tab"] == tab:
                rel.append((gm["slug"], gm["title"], f"{gm['count']} listings · From {gm['best_unit']}"))
        gdir = DIST / "guides" / slug
        gdir.mkdir(parents=True, exist_ok=True)
        (gdir / "index.html").write_text(build_guide_page(slug, grp, built_ts, rel), encoding="utf-8")

    frontend_items = slim_for_frontend(items)
    json_bytes = json.dumps(frontend_items, separators=(",", ":")).encode("utf-8")
    data_ver = hashlib.sha256(json_bytes).hexdigest()[:8]
    data_dir = DIST / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    tmp_json = data_dir / ".listings.json.tmp"
    tmp_json.write_bytes(json_bytes)
    os.replace(tmp_json, data_dir / "listings.json")

    (DIST / "index.html").write_text(build_index_html(items, guides_meta, built_ts, data_ver), encoding="utf-8")
    for comp in COMPARISON_GUIDES:
        cdir = DIST / "guides" / comp["slug"]
        cdir.mkdir(parents=True, exist_ok=True)
        (cdir / "index.html").write_text(build_comparison_page(comp, by_slug, built_ts), encoding="utf-8")

    (DIST / "favicon.svg").write_text(FAVICON_SVG, encoding="utf-8")
    og_src = ROOT / "assets" / "og-card.png"
    if og_src.exists():
        shutil.copy2(og_src, DIST / "og-card.png")
    indexnow_key = os.environ.get("INDEXNOW_KEY", "").strip()
    if indexnow_key:
        (DIST / f"{indexnow_key}.txt").write_text(indexnow_key, encoding="utf-8")
    build_static_info_pages()

    # RSS Feed
    rss_items = "\n".join(
        f"""    <item>
      <title>{html.escape(f"[{x['region']}] {x['model']} — {x['currency_symbol']}{x['shipped_total']:.2f} ({x['currency_symbol']}{x['unit_shipped']:.2f}/{x['unit_label']})")}</title>
      <link>{html.escape(x['url'])}</link>
      <guid isPermaLink="false">{html.escape(x['id'])}</guid>
      <description>{html.escape(x.get('ai_note',''))}</description>
    </item>"""
        for x in items if not x.get("is_trap") and x.get("pct_below_median", 0) >= 10
    )
    (DIST / "feed.xml").write_text(f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>CheapVRAM — Under-Median LLM &amp; Homelab Hardware Deals</title>
    <link>{SITE_URL}/</link>
    <description>Spec-checked used GPU, ECC RAM, SAS/NVMe storage &amp; Mini-PC deals.</description>
{rss_items}
  </channel>
</rss>
""", encoding="utf-8")

    # Sitemap & robots.txt
    today_utc = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    guide_slugs = sorted(set(by_slug.keys()) | {c["slug"] for c in COMPARISON_GUIDES})
    urls = [f"{SITE_URL}/", f"{SITE_URL}/about/", f"{SITE_URL}/privacy/"] + [
        f"{SITE_URL}/guides/{slug}/" for slug in guide_slugs
    ]
    sitemap_entries = "\n".join(f"  <url><loc>{u}</loc><lastmod>{today_utc}</lastmod></url>" for u in urls)
    (DIST / "sitemap.xml").write_text(
        f'<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n{sitemap_entries}\n</urlset>\n',
        encoding="utf-8",
    )
    (DIST / "robots.txt").write_text(f"User-agent: *\nAllow: /\nSitemap: {SITE_URL}/sitemap.xml\n", encoding="utf-8")
    print(f"Built {len(items)} items and {len(guide_slugs)} SEO guide pages into {DIST}")


if __name__ == "__main__":
    main()
