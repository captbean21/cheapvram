#!/usr/bin/env python3
import html
import json
import re
import sys
import unittest
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parent.parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import build_site
import config_targets as ct


def _make_item(slug: str, model: str, tab: str = "ram", price: float = 100.0, unit_amount: float = 64.0):
    return {
        "id": f"v1|{abs(hash((slug, model, price))) % 10**12}|0",
        "tab": tab,
        "region": "US",
        "currency": "USD",
        "currency_symbol": "$",
        "model": model,
        "slug": slug,
        "title": f"{model} Listing",
        "price": price,
        "shipping": 0.0,
        "shipped_total": price,
        "unit_amount": unit_amount,
        "unit_label": "GB" if tab in ("ram", "gpus") else "TB",
        "unit_shipped": round(price / unit_amount, 2),
        "unit_base": round(price / unit_amount, 2),
        "subcat": "ddr4_rdimm",
        "badges": [],
        "is_trap": False,
        "url": "https://www.ebay.com/itm/1234567890?campid=5339272085",
        "seen_ts": 1797156000,
    }


def _extract_json_ld(page_html: str) -> list[dict]:
    blocks = re.findall(
        r'<script type="application/ld\+json">(.*?)</script>',
        page_html,
        flags=re.S,
    )
    return [json.loads(b) for b in blocks]


class TestGuideTitlesAndSchema(unittest.TestCase):
    def test_all_multimodel_slugs_have_guide_title(self):
        by_slug: dict[str, set[str]] = {}
        for t in ct.TARGETS:
            by_slug.setdefault(t["slug"], set()).add(t["model"])
        multi_slugs = sorted(s for s, models in by_slug.items() if len(models) > 1)
        self.assertEqual(len(multi_slugs), 14)
        for slug in multi_slugs:
            spec = ct.SLUG_SPECS.get(slug, {})
            self.assertTrue(
                bool((spec.get("guide_title") or "").strip()),
                f"Multi-model slug {slug} missing guide_title in SLUG_SPECS",
            )

    def test_all_collection_page_slugs_have_explicit_summary_and_no_offers(self):
        coll_slugs = [
            slug for slug, spec in ct.SLUG_SPECS.items()
            if spec.get("schema_type") == "CollectionPage"
        ]
        self.assertEqual(len(coll_slugs), 11)
        for slug in coll_slugs:
            spec = ct.SLUG_SPECS[slug]
            self.assertTrue(bool((spec.get("summary") or "").strip()), f"{slug} missing summary")
            target = next(t for t in ct.TARGETS if t["slug"] == slug)
            item = _make_item(slug, target["model"], tab=target["tab"], price=120.0, unit_amount=64.0)
            page_html = build_site.build_guide_page(slug, [item], "2026-12-13 12:00 UTC", [])
            schemas = _extract_json_ld(page_html)
            main_schema = schemas[0]
            self.assertEqual(main_schema["@type"], "CollectionPage")
            self.assertEqual(main_schema["description"], spec["summary"])
            self.assertNotIn("offers", main_schema)
            self.assertNotIn("lowPrice", page_html)
            self.assertNotIn("highPrice", page_html)

    def test_single_model_fallback_unchanged_and_product_schema(self):
        item = _make_item("nvidia-tesla-v100-32gb", "NVIDIA Tesla V100 32GB PCIe", tab="gpus", price=499.0, unit_amount=32.0)
        self.assertEqual(
            build_site.resolve_guide_title("nvidia-tesla-v100-32gb", item["model"]),
            "NVIDIA Tesla V100 32GB PCIe",
        )
        page_html = build_site.build_guide_page("nvidia-tesla-v100-32gb", [item], "2026-12-13 12:00 UTC", [])
        schemas = _extract_json_ld(page_html)
        self.assertEqual(schemas[0]["@type"], "Product")
        self.assertEqual(schemas[0]["name"], "NVIDIA Tesla V100 32GB PCIe")
        self.assertEqual(schemas[0]["offers"]["@type"], "AggregateOffer")

    def test_multimodel_machine_keeps_product_schema_regardless_of_order(self):
        a = _make_item("dell-poweredge-r740-server", "Dell PowerEdge R740 (6/8-Ch DDR4)", tab="nodes", price=350.0, unit_amount=1.0)
        b = _make_item("dell-poweredge-r740-server", "Dell PowerEdge R740 (128GB+ RAM)", tab="nodes", price=550.0, unit_amount=1.0)
        for grp in ([a, b], [b, a]):
            page_html = build_site.build_guide_page("dell-poweredge-r740-server", grp, "2026-12-13 12:00 UTC", [])
            schemas = _extract_json_ld(page_html)
            self.assertEqual(schemas[0]["@type"], "Product")
            self.assertEqual(schemas[0]["name"], "Dell PowerEdge R740 2U Server")
            self.assertEqual(schemas[0]["offers"]["@type"], "AggregateOffer")

    def test_quotes_and_ampersand_escaping_across_html_and_jsonld(self):
        sas_a = _make_item("2-5-sas-enterprise-drives", '800GB 2.5" SAS 12Gb/s SSD (NetApp/Enterprise)', tab="storage", price=80.0, unit_amount=0.8)
        sas_b = _make_item("2-5-sas-enterprise-drives", '1.8TB 2.5" SAS 10K Enterprise HDD', tab="storage", price=55.0, unit_amount=1.8)
        for grp in ([sas_a, sas_b], [sas_b, sas_a]):
            page_html = build_site.build_guide_page("2-5-sas-enterprise-drives", grp, "2026-12-13 12:00 UTC", [])
            expected = '2.5" SAS Enterprise Drives (SSD & 10K HDD)'
            escaped = html.escape(expected)
            self.assertIn(f"<title>{escaped} Used Price Tracker", page_html)
            self.assertIn(f'<meta property="og:title" content="{escaped} — From', page_html)
            self.assertIn(f'<h2 style="margin:20px 0 6px;">{escaped} — Used Price', page_html)
            schemas = _extract_json_ld(page_html)
            self.assertEqual(schemas[0]["@type"], "CollectionPage")
            self.assertEqual(schemas[0]["name"], expected)
            self.assertEqual(schemas[1]["@type"], "BreadcrumbList")
            self.assertEqual(schemas[1]["itemListElement"][2]["name"], expected)

    def test_homepage_and_related_cards_consistent_under_reversed_order(self):
        a = _make_item("ddr4-ecc-rdimm-server-memory", "128GB DDR4 ECC RDIMM", tab="ram", price=200.0, unit_amount=128.0)
        b = _make_item("ddr4-ecc-rdimm-server-memory", "DDR4 ECC RDIMM", tab="ram", price=90.0, unit_amount=64.0)
        c = _make_item("ddr4-sodimm-16gb-32gb", "32GB DDR4 SODIMM", tab="ram", price=45.0, unit_amount=32.0)

        for grp_rdimm in ([a, b], [b, a]):
            title_rdimm = build_site.resolve_guide_title("ddr4-ecc-rdimm-server-memory", grp_rdimm[0]["model"])
            self.assertEqual(title_rdimm, "DDR4 ECC RDIMM Server Memory")
            guides_meta = [
                {
                    "slug": "ddr4-ecc-rdimm-server-memory",
                    "title": title_rdimm,
                    "tab": "ram",
                    "count": 2,
                    "best_unit": "$1.41/GB",
                },
                {
                    "slug": "ddr4-sodimm-16gb-32gb",
                    "title": build_site.resolve_guide_title("ddr4-sodimm-16gb-32gb", c["model"]),
                    "tab": "ram",
                    "count": 1,
                    "best_unit": "$1.41/GB",
                },
            ]
            index_html = build_site.build_index_html(grp_rdimm + [c], guides_meta, "2026-12-13 12:00 UTC", "deadbeef")
            self.assertIn("<h3>DDR4 ECC RDIMM Server Memory</h3>", index_html)
            self.assertIn("<h3>DDR4 Laptop &amp; Mini-PC SODIMM</h3>", index_html)
            self.assertNotIn("<h3>128GB DDR4 ECC RDIMM</h3>", index_html)

            related_html = build_site.build_guide_page(
                "ddr4-sodimm-16gb-32gb",
                [c],
                "2026-12-13 12:00 UTC",
                [("ddr4-ecc-rdimm-server-memory", title_rdimm, "2 listings · From $1.41/GB")],
            )
            self.assertIn("<h3>DDR4 ECC RDIMM Server Memory</h3>", related_html)


if __name__ == "__main__":
    unittest.main()
