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

import build_site
import deploy_cf_pages
import ebay_ingest
import run_pipeline
from run_pipeline import deterministic_audit, export_listings_json, parse_ram_spec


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

    def test_none_ecc_and_unicode_hyphen_traps(self):
        r_none = parse_ram_spec(
            "A-Tech 16GB DDR4 2133 MHz None ECC UDIMM PC4-17000 (PC4-2133P) 2Rx8",
            "ddr4_ecc_udimm",
            16.0,
        )
        self.assertTrue(r_none["is_trap"])
        self.assertIn("TRAP: Non-ECC", r_none["trap_reasons"])
        self.assertEqual(r_none["mem_type_badge"], "")

        r_uni = parse_ram_spec("A-Tech 16GB DDR4 non\u2011ECC UDIMM", "ddr4_ecc_udimm", 16.0)
        self.assertTrue(r_uni["is_trap"])
        self.assertIn("TRAP: Non-ECC", r_uni["trap_reasons"])

        r_sodimm = parse_ram_spec("32GB (2x16GB) DDR4 None ECC SODIMM", "sodimm", 32.0)
        self.assertFalse(r_sodimm["is_trap"])

    def test_registered_and_lrdimm_in_udimm_traps(self):
        traps = [
            ("ddr4_ecc_udimm", "Generic 32GB 2Rx4 PC4-19200R DDR4 PC4-2400T ECC UDIMM"),
            ("ddr4_ecc_udimm", "Kingston 16GB DDR4 PC4-2400T-R ECC UDIMM"),
            ("ddr4_ecc_udimm", "Samsung 32GB DDR4 ECC Registered Memory"),
            ("desktop_udimm", "Micron 64GB DDR4-3200 LRDIMM Server Memory"),
            ("desktop_udimm", "Samsung 32GB DDR4 RDIMM PC4-2133P"),
        ]
        for subcat, title in traps:
            res = parse_ram_spec(title, subcat, 32.0)
            self.assertTrue(res["is_trap"], f"Expected trap for {subcat}: {title}")
            self.assertIn("TRAP: Registered (RDIMM/LRDIMM)", res["trap_reasons"])
            self.assertEqual(res["mem_type_badge"], "")

        clean = [
            ("ddr4_ecc_udimm", "16GB DDR4-2400T ECC UDIMM Not RDIMM non\u2011registered"),
            ("desktop_udimm", "32GB (2x16GB) DDR4-3200 Desktop UDIMM non\u2011rdimm not PC4-19200R"),
        ]
        for subcat, title in clean:
            res = parse_ram_spec(title, subcat, 16.0)
            self.assertFalse(res["is_trap"], f"Expected clean for {subcat}: {title}")

    def test_engineering_sample_warn_badge_and_parity(self):
        r_es = parse_ram_spec(
            "Micron 64GB DDR5 6400 RDIMM ENG SAMPLE MTC40F2046S1RC64BDY 2Rx4 ECC",
            "ddr5_rdimm",
            64.0,
        )
        self.assertFalse(r_es["is_trap"])
        self.assertTrue(r_es["is_eng_sample"])

        r_es2 = parse_ram_spec("64GB DDR5 Engineering-Sample RDIMM", "ddr5_rdimm", 64.0)
        self.assertTrue(r_es2["is_eng_sample"])

        r_not_es = parse_ram_spec("64GB DDR5 RDIMM not engineering sample", "ddr5_rdimm", 64.0)
        self.assertFalse(r_not_es["is_eng_sample"])

        self.assertEqual(build_site._badge_class_py("Engineering Sample"), "warn")
        self.assertEqual(build_site._badge_class_py("3DS"), "warn")
        bs_src = (SRC_DIR / "build_site.py").read_text(encoding="utf-8")
        self.assertIn('s.includes("engineering sample")', bs_src)

    def test_reaudit_preserves_independent_traps_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            db_file = tmp_dir / "test.db"
            orig_ingest_db = ebay_ingest.DB_PATH
            orig_pipe_db = run_pipeline.DB_PATH
            try:
                ebay_ingest.DB_PATH = db_file
                run_pipeline.DB_PATH = db_file
                conn = sqlite3.connect(db_file)
                ebay_ingest.init_db(conn)
                now = dt.datetime.now(dt.timezone.utc).isoformat()
                rows = [
                    # ingest_trap=1
                    ("v1|itrap|0", "ram", "ddr4_rdimm", "US", "USD", "DDR4 ECC RDIMM",
                     "ddr4-ecc-rdimm-server-memory", "32GB DDR4 ECC RDIMM", 60.0, 0.0, 60.0,
                     32.0, "GB", "Used", "https://example.com/1", "DDR4 ECC RDIMM", now, now,
                     0, 0, "[]", "", 0, 1, 32.0, 1, 100, 1, 0),
                    # is_variation=1
                    ("v1|mvar|0", "ram", "ddr4_rdimm", "US", "USD", "DDR4 ECC RDIMM",
                     "ddr4-ecc-rdimm-server-memory", "32GB DDR4 ECC RDIMM", 60.0, 0.0, 60.0,
                     32.0, "GB", "Used", "https://example.com/2", "DDR4 ECC RDIMM", now, now,
                     0, 0, "[]", "", 0, 1, 32.0, 1, 100, 0, 1),
                    # seller_score=3 (<5)
                    ("v1|lowfb|0", "ram", "ddr4_rdimm", "US", "USD", "DDR4 ECC RDIMM",
                     "ddr4-ecc-rdimm-server-memory", "32GB DDR4 ECC RDIMM", 60.0, 0.0, 60.0,
                     32.0, "GB", "Used", "https://example.com/3", "DDR4 ECC RDIMM", now, now,
                     0, 0, "[]", "", 0, 1, 32.0, 1, 3, 0, 0),
                    # For Parts condition
                    ("v1|parts|0", "ram", "ddr4_rdimm", "US", "USD", "DDR4 ECC RDIMM",
                     "ddr4-ecc-rdimm-server-memory", "32GB DDR4 ECC RDIMM", 60.0, 0.0, 60.0,
                     32.0, "GB", "For parts or not working", "https://example.com/4", "DDR4 ECC RDIMM",
                     now, now, 0, 0, "[]", "", 0, 1, 32.0, 1, 100, 0, 0),
                    # ENG SAMPLE clean row
                    ("v1|es1|0", "ram", "ddr5_rdimm", "US", "USD", "64GB DDR5 ECC RDIMM",
                     "ddr5-ecc-rdimm-server-memory", "Micron 64GB DDR5 6400 RDIMM ENG SAMPLE",
                     1299.99, 0.0, 1299.99, 64.0, "GB", "Used", "https://example.com/5",
                     "DDR5 ECC RDIMM 64GB", now, now, 0, 0, "[]", "", 0, 1, 64.0, 1, 100, 0, 0),
                ]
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

                deterministic_audit({})
                c2 = sqlite3.connect(db_file)
                snap1 = c2.execute(
                    "SELECT item_id, is_trap, badges_json FROM listings ORDER BY item_id"
                ).fetchall()
                c2.execute("UPDATE listings SET audited = 0")
                c2.commit()
                c2.close()

                deterministic_audit({})
                c3 = sqlite3.connect(db_file)
                snap2 = c3.execute(
                    "SELECT item_id, is_trap, badges_json FROM listings ORDER BY item_id"
                ).fetchall()
                c3.close()

                self.assertEqual(snap1, snap2)
                by_id = {r[0]: (r[1], json.loads(r[2])) for r in snap2}
                self.assertEqual(by_id["v1|itrap|0"][0], 1)
                self.assertEqual(by_id["v1|mvar|0"][0], 1)
                self.assertIn("TRAP: Multi-Variant", by_id["v1|mvar|0"][1])
                self.assertEqual(by_id["v1|lowfb|0"][0], 1)
                self.assertIn("TRAP: Low Feedback (3)", by_id["v1|lowfb|0"][1])
                self.assertEqual(by_id["v1|parts|0"][0], 1)
                self.assertIn("TRAP: For Parts", by_id["v1|parts|0"][1])
                self.assertEqual(by_id["v1|es1|0"][0], 0)
                self.assertIn("Engineering Sample", by_id["v1|es1|0"][1])
            finally:
                ebay_ingest.DB_PATH = orig_ingest_db
                run_pipeline.DB_PATH = orig_pipe_db

    def test_optane_pmem_traps_and_clean_negations(self):
        traps = [
            "Intel Optane 128GB DDR4 PC4-25600AA-R 3200MHz ECC REG Memory RAM NMB1XXD128GPS",
            "256GB Intel Optane PMem Barlow Pass NMB1XXD256G2S Persistent Memory",
            "512GB Intel DCPMM Persistent Memory Module NMA1XXD512GQS",
            "256GB Apache Pass Optane DDR4 Memory",
        ]
        for title in traps:
            res = parse_ram_spec(title, "ddr4_rdimm", 256.0)
            self.assertTrue(res["is_trap"], f"Expected Optane PMem trap for: {title}")
            self.assertIn("TRAP: Optane PMem (Not DRAM)", res["trap_reasons"])

        clean = [
            "64GB DDR4 ECC RDIMM PC4-2400T Server Memory",
            "64GB 2Rx4 DDR4-2666 ECC RDIMM compatible with Optane Xeon Scalable",
            "32GB DDR4 non-Optane ECC RDIMM Micron",
        ]
        for title in clean:
            res = parse_ram_spec(title, "ddr4_rdimm", 64.0)
            self.assertFalse(res["is_trap"], f"Expected clean DRAM for: {title}")

    def test_clone_starvation_regression_512gb_and_fallback_isolation(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            db_file = tmp_dir / "test.db"
            out_json = tmp_dir / "listings.json"
            orig_ingest_db = ebay_ingest.DB_PATH
            orig_pipe_db = run_pipeline.DB_PATH
            orig_out_json = run_pipeline.LISTINGS_JSON
            try:
                ebay_ingest.DB_PATH = db_file
                run_pipeline.DB_PATH = db_file
                run_pipeline.LISTINGS_JSON = out_json
                conn = sqlite3.connect(db_file)
                ebay_ingest.init_db(conn)
                now_dt = dt.datetime.now(dt.timezone.utc)
                now = now_dt.isoformat()
                t_14h = (now_dt - dt.timedelta(hours=14)).isoformat()

                rows = []
                # 20 identical $3,948 768GB clones ($5.14/GB) in DDR4 ECC 768GB
                for i in range(20):
                    rows.append((
                        f"v1|clone768_{i:02d}|0", "ram", "ddr4_rdimm", "US", "USD",
                        "768GB DDR4 ECC RDIMM", "ddr4-ecc-rdimm-server-memory",
                        f"768GB (12x64GB) PC4-17000P-L DDR4 LRDIMM Clone {i}",
                        3948.0, 0.0, 3948.0, 768.0, "GB", "Used", f"https://example.com/c{i}",
                        "DDR4 ECC 768GB", now, now, 1, 0, '["LRDIMM (Server Only!)"]',
                        "", 0, 1, 64.0, 1, 10220 + (i % 3), 0, 0,
                    ))
                # 3 distinct 512GB kits ($7.03/GB - $7.42/GB) in DDR4 ECC RDIMM
                for idx, price in enumerate((3600.0, 3750.0, 3799.99), start=1):
                    rows.append((
                        f"v1|kit512_{idx}|0", "ram", "ddr4_rdimm", "US", "USD",
                        "DDR4 ECC RDIMM", "ddr4-ecc-rdimm-server-memory",
                        f"512GB 8x64GB DDR4 ECC RDIMM Kit {idx}",
                        price, 0.0, price, 512.0, "GB", "Used", f"https://example.com/k512_{idx}",
                        "DDR4 ECC RDIMM", now, now, 1, 0, '["RDIMM (Server Only!)"]',
                        "", 0, 1, 64.0, 1, 900 + idx, 0, 0,
                    ))
                # 1 distinct 960GB kit ($5.75/GB)
                rows.append((
                    "v1|kit960|0", "ram", "ddr4_rdimm", "US", "USD",
                    "DDR4 ECC RDIMM", "ddr4-ecc-rdimm-server-memory",
                    "960GB 30x32GB DDR4 ECC RDIMM",
                    5519.99, 0.0, 5519.99, 960.0, "GB", "Used", "https://example.com/k960",
                    "DDR4 ECC RDIMM", now, now, 1, 0, '["RDIMM (Server Only!)"]',
                    "", 0, 1, 32.0, 1, 8630, 0, 0,
                ))
                # Fallback isolation: 1 fresh 6h clone + 2 older 14h clones of same key in a bucket needing 24h fallback
                rows.append((
                    "v1|fb6h|0", "ram", "ddr4_rdimm", "US", "USD",
                    "256GB DDR4 ECC RDIMM", "ddr4-ecc-rdimm-server-memory",
                    "256GB 8x32GB DDR4 ECC RDIMM Fresh",
                    1200.0, 0.0, 1200.0, 256.0, "GB", "Used", "https://example.com/fb1",
                    "DDR4 ECC 256GB", now, now, 1, 0, '["RDIMM (Server Only!)"]',
                    "", 0, 1, 32.0, 1, 500, 0, 0,
                ))
                rows.append((
                    "v1|fb14h|0", "ram", "ddr4_rdimm", "US", "USD",
                    "256GB DDR4 ECC RDIMM", "ddr4-ecc-rdimm-server-memory",
                    "256GB 8x32GB DDR4 ECC RDIMM Older",
                    1200.0, 0.0, 1200.0, 256.0, "GB", "Used", "https://example.com/fb2",
                    "DDR4 ECC 256GB", t_14h, t_14h, 1, 0, '["RDIMM (Server Only!)"]',
                    "", 0, 1, 32.0, 1, 500, 0, 0,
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

                export_listings_json({})
                exported = json.loads(out_json.read_text(encoding="utf-8"))
                ids = {r["id"] for r in exported}
                clone_ids = [r["id"] for r in exported if r["id"].startswith("v1|clone768_")]
                self.assertEqual(len(clone_ids), 2)
                self.assertIn("v1|kit512_1|0", ids)
                self.assertIn("v1|kit512_2|0", ids)
                self.assertIn("v1|kit512_3|0", ids)
                self.assertIn("v1|kit960|0", ids)
                # Both 256GB clones exported (failed 6h attempt did not double-count against 24h fallback)
                self.assertIn("v1|fb6h|0", ids)
                self.assertIn("v1|fb14h|0", ids)
            finally:
                ebay_ingest.DB_PATH = orig_ingest_db
                run_pipeline.DB_PATH = orig_pipe_db
                run_pipeline.LISTINGS_JSON = orig_out_json


if __name__ == "__main__":
    unittest.main()
