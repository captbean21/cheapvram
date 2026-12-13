#!/usr/bin/env python3
import datetime as dt
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parent.parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import deploy_cf_pages
import ebay_ingest
import run_pipeline
from run_pipeline import export_listings_json, parse_ram_spec


class TestRamSpecParser(unittest.TestCase):
    def test_lot_of_8_with_8gbx8_total_64gb(self):
        res = parse_ram_spec(
            "[LOT of 8] Micron 8GBx8 64GB DDR4-2666 PC4-2666V RDIMM ECC Registered RAM",
            "ddr4_rdimm",
            16.0,
        )
        self.assertFalse(res["is_trap"])
        self.assertEqual(res["unit_amount"], 64.0)
        self.assertEqual(res["stick_gb"], 8.0)
        self.assertEqual(res["mem_type_badge"], "RDIMM (Server Only!)")

    def test_parenthesized_unitless_breakdown_4x16(self):
        res = parse_ram_spec(
            "Hynix 64GB (4 x 16) DDR4 RAM RDIMM 2400MHz Server Memory ECC Reg",
            "ddr4_rdimm",
            16.0,
        )
        self.assertFalse(res["is_trap"])
        self.assertEqual(res["unit_amount"], 64.0)
        self.assertEqual(res["stick_gb"], 16.0)
        self.assertEqual(res["mem_type_badge"], "RDIMM (Server Only!)")

    def test_768gb_12x64gb_rdimm(self):
        res = parse_ram_spec(
            "Micron 12x64GB DDR4 RDIMM PC4-2400T ECC Registered 288-Pin MTA72ASS8G72LZ",
            "ddr4_rdimm",
            16.0,
        )
        self.assertFalse(res["is_trap"])
        self.assertEqual(res["unit_amount"], 768.0)
        self.assertEqual(res["stick_gb"], 64.0)
        self.assertEqual(res["mem_type_badge"], "RDIMM (Server Only!)")
        self.assertFalse(res["is_3ds"])

    def test_384gb_and_768gb_without_nxm(self):
        r384 = parse_ram_spec("384GB DDR4-2400T ECC RDIMM Server Memory Kit", "ddr4_rdimm", 384.0)
        self.assertFalse(r384["is_trap"])
        self.assertEqual(r384["unit_amount"], 384.0)

        r768 = parse_ram_spec("768GB DDR4 ECC RDIMM Server Memory Kit", "ddr4_rdimm", 768.0)
        self.assertFalse(r768["is_trap"])
        self.assertEqual(r768["unit_amount"], 768.0)

    def test_2x192gb_equals_384gb(self):
        res = parse_ram_spec("2x 192GB DDR4 ECC RDIMM 384GB", "ddr4_rdimm", 384.0)
        self.assertFalse(res["is_trap"])
        self.assertEqual(res["unit_amount"], 384.0)
        self.assertEqual(res["stick_gb"], 192.0)

    def test_1tb_corroborates_16x64gb_and_1024gb(self):
        res = parse_ram_spec("1TB (16x64GB) DDR4 ECC RDIMM 1024GB", "ddr4_rdimm", 16.0)
        self.assertFalse(res["is_trap"])
        self.assertEqual(res["unit_amount"], 1024.0)
        self.assertEqual(res["stick_gb"], 64.0)

    def test_lrdimm_replaces_rdimm_badge(self):
        res = parse_ram_spec(
            "8x SK Hynix 64GB DDR4 2400MHz ECC LRDIMM Server RAM 512GB 4Rx4",
            "ddr4_rdimm",
            16.0,
        )
        self.assertFalse(res["is_trap"])
        self.assertEqual(res["unit_amount"], 512.0)
        self.assertEqual(res["stick_gb"], 64.0)
        self.assertEqual(res["mem_type_badge"], "LRDIMM (Server Only!)")
        self.assertFalse(res["is_3ds"])

    def test_3ds_additive_with_lrdimm_and_rdimm(self):
        r_lr = parse_ram_spec(
            "2x Samsung 128GB 2S4Rx4 PC4-2666V DDR4 ECC LRDIMM",
            "ddr4_rdimm",
            128.0,
        )
        self.assertFalse(r_lr["is_trap"])
        self.assertEqual(r_lr["unit_amount"], 256.0)
        self.assertEqual(r_lr["stick_gb"], 128.0)
        self.assertEqual(r_lr["mem_type_badge"], "LRDIMM (Server Only!)")
        self.assertTrue(r_lr["is_3ds"])

        r_rd = parse_ram_spec(
            "Samsung 4 x 64GB (256GB) 2S2Rx4 PC4-2666V DDR4 ECC REG RDIMM",
            "ddr4_rdimm",
            16.0,
        )
        self.assertFalse(r_rd["is_trap"])
        self.assertEqual(r_rd["unit_amount"], 256.0)
        self.assertEqual(r_rd["stick_gb"], 64.0)
        self.assertEqual(r_rd["mem_type_badge"], "RDIMM (Server Only!)")
        self.assertTrue(r_rd["is_3ds"])

    def test_contradictory_totals_trap(self):
        r1 = parse_ram_spec("64GB (4 x 32GB) DDR4 ECC RDIMM", "ddr4_rdimm", 16.0)
        self.assertTrue(r1["is_trap"])
        self.assertIn("TRAP: Contradictory Spec", r1["trap_reasons"])

        r2 = parse_ram_spec("128GB 8GBx8 DDR4 ECC RDIMM", "ddr4_rdimm", 16.0)
        self.assertTrue(r2["is_trap"])
        self.assertIn("TRAP: Contradictory Spec", r2["trap_reasons"])

    def test_non_ecc_trap_suppresses_ecc_udimm_badge(self):
        r_ecc = parse_ram_spec("A-Tech 16GB DDR4 Non-ECC UDIMM", "ddr4_ecc_udimm", 16.0)
        self.assertTrue(r_ecc["is_trap"])
        self.assertIn("TRAP: Non-ECC", r_ecc["trap_reasons"])
        self.assertEqual(r_ecc["mem_type_badge"], "")

        r_rdimm = parse_ram_spec("A-Tech 16GB DDR4 Non-ECC Memory", "ddr4_rdimm", 16.0)
        self.assertTrue(r_rdimm["is_trap"])
        self.assertIn("TRAP: Non-ECC", r_rdimm["trap_reasons"])

        r_sodimm = parse_ram_spec("A-Tech 32GB (2x16GB) DDR4 2400 MHz SODIMM Non-ECC", "sodimm", 32.0)
        self.assertFalse(r_sodimm["is_trap"])
        self.assertEqual(r_sodimm["unit_amount"], 32.0)
        self.assertEqual(r_sodimm["stick_gb"], 16.0)

    def test_lot_of_n_stick_and_total_corroborate(self):
        r1 = parse_ram_spec(
            "LOT OF 2 Nemix 16GB PC4 2400MHz ECC UDIMM Server RAM DDR4 Memory 32GB ME19200",
            "ddr4_ecc_udimm",
            16.0,
        )
        self.assertFalse(r1["is_trap"])
        self.assertEqual(r1["unit_amount"], 32.0)
        self.assertEqual(r1["stick_gb"], 16.0)

        r2 = parse_ram_spec(
            "LOT OF 2 PC4 32GB 2400MHz (64GB TOTAL) DDR4 ECC REG RDIMM Server RAM Memory",
            "ddr4_rdimm",
            16.0,
        )
        self.assertFalse(r2["is_trap"])
        self.assertEqual(r2["unit_amount"], 64.0)
        self.assertEqual(r2["stick_gb"], 32.0)

    def test_multi_variant_and_unclear_capacity(self):
        r_var = parse_ram_spec("64GB / 128GB / 256GB DDR4 ECC RDIMM", "ddr4_rdimm", 16.0)
        self.assertTrue(r_var["is_trap"])
        self.assertIn("TRAP: Multi-Variant", r_var["trap_reasons"])

        r_unc = parse_ram_spec("Server Memory DDR4 ECC RDIMM", "ddr4_rdimm", 768.0)
        self.assertTrue(r_unc["is_trap"])
        self.assertIn("TRAP: Unclear Capacity", r_unc["trap_reasons"])

    def test_deploy_cf_pages_cli_guard(self):
        # Importing deploy_cf_pages must not fail when sys.argv has foreign flags like --skip-ingest
        orig_argv = sys.argv
        try:
            sys.argv = ["run_pipeline.py", "--skip-ingest"]
            self.assertTrue(callable(deploy_cf_pages.deploy))
            self.assertTrue(callable(deploy_cf_pages.main))
        finally:
            sys.argv = orig_argv

    def test_stratified_ram_export_and_dedup(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            db_file = tmp_dir / "test.db"
            out_json = tmp_dir / "listings.json"
            orig_ingest_db = ebay_ingest.DB_PATH
            orig_pipe_db = run_pipeline.DB_PATH
            orig_pipe_json = run_pipeline.LISTINGS_JSON
            try:
                ebay_ingest.DB_PATH = db_file
                run_pipeline.DB_PATH = db_file
                run_pipeline.LISTINGS_JSON = out_json

                conn = sqlite3.connect(db_file)
                ebay_ingest.init_db(conn)
                now = dt.datetime.now(dt.timezone.utc).isoformat()
                rows = []
                # 10 cheap 16GB (2x8GB) rows that would starve LIMIT 8
                for i in range(10):
                    rows.append((
                        f"v1|cheap{i}|0", "ram", "ddr4_rdimm", "US", "USD",
                        "DDR4 ECC RDIMM", "ddr4-ecc-rdimm-server-memory",
                        f"2x 8GB DDR4 RDIMM #{i}", 30.0 + i, 0.0, 30.0 + i,
                        16.0, "GB", "Used", f"https://example.com/{i}",
                        "DDR4 ECC RDIMM", now, now, 1, 0, "[]", "", 0, 1, 8.0, 1, 100, 0, 0,
                    ))
                # High-density / bulk kits under the same query, slightly higher $/GB
                rows.append((
                    "v1|kit256_32|0", "ram", "ddr4_rdimm", "US", "USD",
                    "DDR4 ECC RDIMM", "ddr4-ecc-rdimm-server-memory",
                    "8x 32GB 256GB DDR4 RDIMM", 800.0, 0.0, 800.0,
                    256.0, "GB", "Used", "https://example.com/256",
                    "DDR4 ECC RDIMM", now, now, 1, 0, "[]", "", 0, 1, 32.0, 1, 100, 0, 0,
                ))
                rows.append((
                    "v1|kit512_64|0", "ram", "ddr4_rdimm", "US", "USD",
                    "DDR4 ECC RDIMM", "ddr4-ecc-rdimm-server-memory",
                    "8x 64GB 512GB DDR4 LRDIMM", 1500.0, 0.0, 1500.0,
                    512.0, "GB", "Used", "https://example.com/512",
                    "DDR4 ECC RDIMM", now, now, 1, 0, "[]", "", 0, 1, 64.0, 1, 100, 0, 0,
                ))
                rows.append((
                    "v1|kit768_64|0", "ram", "ddr4_rdimm", "US", "USD",
                    "DDR4 ECC RDIMM", "ddr4-ecc-rdimm-server-memory",
                    "12x 64GB 768GB DDR4 RDIMM", 2100.0, 0.0, 2100.0,
                    768.0, "GB", "Used", "https://example.com/768",
                    "DDR4 ECC RDIMM", now, now, 1, 0, "[]", "", 0, 1, 64.0, 1, 100, 0, 0,
                ))
                conn.executemany(
                    """INSERT INTO listings (
                        item_id, tab, subcat, region, currency, model, slug, title,
                        price, shipping, shipped_total, unit_amount, unit_label, condition,
                        affiliate_url, query, first_seen, last_seen, audited, is_trap,
                        badges_json, ai_note, has_psu, has_ecc, stick_gb, shipping_known,
                        seller_score, ingest_trap, is_variation
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    rows,
                )
                conn.commit()
                conn.close()

                count = export_listings_json({})
                exported = json.loads(out_json.read_text(encoding="utf-8"))
                ids = [x["id"] for x in exported]
                self.assertEqual(len(ids), len(set(ids)))
                self.assertEqual(count, len(exported))
                self.assertIn("v1|kit256_32|0", ids)
                self.assertIn("v1|kit512_64|0", ids)
                self.assertIn("v1|kit768_64|0", ids)
            finally:
                ebay_ingest.DB_PATH = orig_ingest_db
                run_pipeline.DB_PATH = orig_pipe_db
                run_pipeline.LISTINGS_JSON = orig_pipe_json

    def test_wrong_gen_ram_traps(self):
        # DDR3/PC3L in ddr4-* slugs -> TRAP: Wrong Gen (DDR3)
        for title in [
            "SK Hynix 16GB (2x8GB) - 2Rx8 PC3L-12800S -11-13-F3 Laptop RAM",
            "Samsung 16GB 2Rx4 PC 3L-10600R-09-11-E2-D3 M393B2G70BH0-YH9Q8",
            "***LOT of 6 Mixed Brands 48GB (6x8GB) DDR4 /DDR3 SODIMM Ram.",
        ]:
            res = parse_ram_spec(title, "sodimm", 16.0, slug="ddr4-sodimm-16gb-32gb")
            self.assertTrue(res["is_trap"], title)
            self.assertIn("TRAP: Wrong Gen (DDR3)", res["trap_reasons"])

        # DDR3, DDR4+DDR5, PC4-only in ddr5-* -> TRAP: Wrong Gen (DDR3/4)
        for title in [
            "Kingston 8GB DDR3L Laptop RAM 2x4GB",
            "Mixed DDR4 and DDR5 32GB (2x16GB) Kit",
            "Samsung 32GB (2x16GB) PC4-25600 SODIMM",
        ]:
            res = parse_ram_spec(title, "sodimm", 32.0, slug="ddr5-sodimm-32gb-64gb")
            self.assertTrue(res["is_trap"], title)
            self.assertIn("TRAP: Wrong Gen (DDR3/4)", res["trap_reasons"])

        # Mushkin real DDR5-4800 with seller typo "(PC4 38400)" -> MUST stay clean
        mushkin = parse_ram_spec(
            "Mushkin Redline 64GB (2x32GB) 262-Pin DDR5 4800 (PC4 38400) MRA5S480FFFD32GX2",
            "sodimm",
            64.0,
            slug="ddr5-sodimm-32gb-64gb",
        )
        self.assertFalse(mushkin["is_trap"])
        self.assertEqual(mushkin["unit_amount"], 64.0)
        self.assertEqual(mushkin["stick_gb"], 32.0)

        # 3-arg legacy caller compatibility
        legacy = parse_ram_spec("Micron 16GB DDR4-2666 RDIMM", "ddr4_rdimm", 16.0)
        self.assertFalse(legacy["is_trap"])


if __name__ == "__main__":
    unittest.main()
