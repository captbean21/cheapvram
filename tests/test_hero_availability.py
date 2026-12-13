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

import ebay_ingest
import run_pipeline
from ebay_ingest import classify_item_availability, compute_30d_medians, init_db, reserve_hero_call
from run_pipeline import export_listings_json, verify_hero_listings


class TestHeroAvailability(unittest.TestCase):
    def test_classify_404_11001_vs_generic_404(self):
        now = dt.datetime(2026, 12, 13, 0, 0, tzinfo=dt.timezone.utc)
        r_11001 = classify_item_availability(404, {"errors": [{"errorId": 11001, "message": "Not found"}]}, now)
        self.assertEqual(r_11001["state"], "ended")
        self.assertEqual(r_11001["reason"], "not_found_11001")

        r_gen = classify_item_availability(404, None, now)
        self.assertEqual(r_gen["state"], "unknown")

    def test_classify_item_end_date_and_availabilities(self):
        now = dt.datetime(2026, 12, 13, 0, 0, tzinfo=dt.timezone.utc)
        r_past = classify_item_availability(
            200,
            {"itemEndDate": "2026-12-12T23:59:00Z", "estimatedAvailabilities": [{"estimatedAvailabilityStatus": "IN_STOCK"}]},
            now,
        )
        self.assertEqual(r_past["state"], "ended")
        self.assertEqual(r_past["reason"], "item_end_date")

        r_oos = classify_item_availability(
            200,
            {"estimatedAvailabilities": [{"estimatedAvailabilityStatus": "OUT_OF_STOCK"}, {"estimatedAvailabilityStatus": "OUT_OF_STOCK"}]},
            now,
        )
        self.assertEqual(r_oos["state"], "ended")
        self.assertEqual(r_oos["reason"], "out_of_stock")

        # Mixed [OUT_OF_STOCK, unknown] must be inconclusive, NOT ended
        r_mixed = classify_item_availability(
            200,
            {"estimatedAvailabilities": [{"estimatedAvailabilityStatus": "OUT_OF_STOCK"}, {"estimatedAvailabilityStatus": None}]},
            now,
        )
        self.assertEqual(r_mixed["state"], "unknown")

        # Live with missing shipping must preserve shipping=None (never 0.0) and ignore non-USD price
        r_live = classify_item_availability(
            200,
            {
                "estimatedAvailabilities": [{"estimatedAvailabilityStatus": "IN_STOCK"}],
                "price": {"currency": "USD", "value": "199.50"},
            },
            now,
        )
        self.assertEqual(r_live["state"], "live")
        self.assertEqual(r_live["price"], 199.5)
        self.assertIsNone(r_live["shipping"])

        r_eur = classify_item_availability(
            200,
            {
                "estimatedAvailabilities": [{"estimatedAvailabilityStatus": "LIMITED_STOCK"}],
                "price": {"currency": "EUR", "value": "100.00"},
                "shippingOptions": [{"shippingCost": {"currency": "USD", "value": "15.00"}}],
            },
            now,
        )
        self.assertEqual(r_eur["state"], "live")
        self.assertIsNone(r_eur["price"])
        self.assertEqual(r_eur["shipping"], 15.0)

    def test_reserve_hero_call_atomic_rollback(self):
        conn = sqlite3.connect(":memory:")
        init_db(conn)
        day_utc = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
        conn.execute("INSERT INTO hero_quota (day_utc, calls) VALUES (?, 359)", (day_utc,))
        conn.execute("INSERT INTO api_quota (day_utc, calls) VALUES (?, 4800)", (day_utc,))
        conn.commit()
        # api_quota is full -> must fail and NOT increment hero_quota
        self.assertFalse(reserve_hero_call(conn, daily_hero_limit=360, daily_total_limit=4800))
        h_calls = conn.execute("SELECT calls FROM hero_quota WHERE day_utc=?", (day_utc,)).fetchone()[0]
        a_calls = conn.execute("SELECT calls FROM api_quota WHERE day_utc=?", (day_utc,)).fetchone()[0]
        self.assertEqual(h_calls, 359)
        self.assertEqual(a_calls, 4800)

        # Raise api_quota limit -> both increment by 1
        self.assertTrue(reserve_hero_call(conn, daily_hero_limit=360, daily_total_limit=4805))
        h_calls = conn.execute("SELECT calls FROM hero_quota WHERE day_utc=?", (day_utc,)).fetchone()[0]
        a_calls = conn.execute("SELECT calls FROM api_quota WHERE day_utc=?", (day_utc,)).fetchone()[0]
        self.assertEqual(h_calls, 360)
        self.assertEqual(a_calls, 4801)
        conn.close()

    def test_verify_hero_cooldown_promotion_and_unknown_invariant(self):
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
                init_db(conn)
                now = dt.datetime.now(dt.timezone.utc)
                now_iso = now.isoformat()
                old_chk = (now - dt.timedelta(minutes=60)).isoformat()

                # Hero #1: fresh last_seen (1 min ago) but old availability_checked_at -> MUST still be checked!
                # Hero #2: runner-up, gets promoted when Hero #1 ends
                # Hero #3: already ended, stays ended on unknown
                rows = [
                    ("v1|gpu1|0", "gpus", "server", "US", "USD", "Tesla P40", "nvidia-tesla-p40", "P40 #1", 150.0, 10.0, 160.0, 24.0, "GB", "Used", "https://example.com/1", "Tesla P40", now_iso, now_iso, 1, 0, "[]", "", 0, 0, 0.0, 1, 100, 0, 0, 0, None, None, old_chk, None),
                    ("v1|gpu2|0", "gpus", "server", "US", "USD", "Tesla P40", "nvidia-tesla-p40", "P40 #2", 180.0, 10.0, 190.0, 24.0, "GB", "Used", "https://example.com/2", "Tesla P40", now_iso, now_iso, 1, 0, "[]", "", 0, 0, 0.0, 1, 100, 0, 0, 0, None, None, old_chk, None),
                    ("v1|gpu3|0", "gpus", "server", "US", "USD", "Tesla P40", "nvidia-tesla-p40", "P40 #3", 200.0, 10.0, 210.0, 24.0, "GB", "Used", "https://example.com/3", "Tesla P40", now_iso, now_iso, 1, 0, "[]", "", 0, 0, 0.0, 1, 100, 0, 0, 0, None, None, old_chk, None),
                    # Dealer clone spam in >=512GB RAM + legacy Non-ECC trap
                    ("v1|clone1|0", "ram", "ddr4_rdimm", "US", "USD", "DDR4 ECC RDIMM", "ddr4-ecc-rdimm-server-memory", "512GB 8x64GB Clone 1", 3799.99, 0.0, 3799.99, 512.0, "GB", "New", "https://example.com/c1", "DDR4 ECC RDIMM", now_iso, now_iso, 1, 0, '["RDIMM (Server Only!)"]', "", 0, 1, 64.0, 1, 100, 0, 0, 0, None, None, now_iso, now_iso),
                    ("v1|clone2|0", "ram", "ddr4_rdimm", "US", "USD", "DDR4 ECC RDIMM", "ddr4-ecc-rdimm-server-memory", "512GB 8x64GB Clone 2", 3799.99, 0.0, 3799.99, 512.0, "GB", "New", "https://example.com/c2", "DDR4 ECC RDIMM", now_iso, now_iso, 1, 0, '["RDIMM (Server Only!)"]', "", 0, 1, 64.0, 1, 100, 0, 0, 0, None, None, now_iso, now_iso),
                    ("v1|clone3|0", "ram", "ddr4_rdimm", "US", "USD", "DDR4 ECC RDIMM", "ddr4-ecc-rdimm-server-memory", "512GB 8x64GB Clone 3", 3799.99, 0.0, 3799.99, 512.0, "GB", "New", "https://example.com/c3", "DDR4 ECC RDIMM", now_iso, now_iso, 1, 0, '["RDIMM (Server Only!)"]', "", 0, 1, 64.0, 1, 100, 0, 0, 0, None, None, now_iso, now_iso),
                    ("v1|nonecc|0", "ram", "ddr4_ecc_udimm", "US", "USD", "DDR4 ECC UDIMM", "ddr4-ecc-udimm-server-memory", "Non-ECC 16GB", 40.0, 0.0, 40.0, 16.0, "GB", "Used", "https://example.com/ne", "DDR4 ECC UDIMM 16GB", now_iso, now_iso, 1, 1, '["TRAP: Non-ECC", "ECC UDIMM"]', "", 0, 0, 16.0, 1, 100, 0, 0, 0, None, None, now_iso, None),
                ]
                conn.executemany(
                    """INSERT INTO listings (
                        item_id, tab, subcat, region, currency, model, slug, title,
                        price, shipping, shipped_total, unit_amount, unit_label, condition,
                        affiliate_url, query, first_seen, last_seen, audited, is_trap,
                        badges_json, ai_note, has_psu, has_ecc, stick_gb, shipping_known,
                        seller_score, ingest_trap, is_variation, is_ended, ended_at,
                        ended_reason, availability_checked_at, last_confirmed_live_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    rows,
                )
                conn.commit()
                conn.close()

                calls = []

                def fake_fetcher(item_id, _conn):
                    calls.append(item_id)
                    if item_id == "v1|gpu1|0":
                        return {"state": "ended", "reason": "out_of_stock"}
                    if item_id == "v1|gpu2|0":
                        # Price bump from 180 to 250 -> promotes gpu3!
                        return {"state": "live", "price": 250.0, "shipping": None}
                    return {"state": "live", "price": None, "shipping": None}

                stats = verify_hero_listings("", "", max_checks=15, cooldown_minutes=45, fetcher=fake_fetcher)
                self.assertIn("v1|gpu1|0", calls)
                self.assertIn("v1|gpu2|0", calls)
                self.assertIn("v1|gpu3|0", calls)
                self.assertEqual(stats["ended"], 1)
                self.assertEqual(stats["updated"], 1)

                conn = sqlite3.connect(db_file)
                meds = compute_30d_medians(conn)
                # gpu1 ended (total 160), gpu2=260, gpu3=210 -> median must still include gpu1 (210 / 24 = 8.75)
                self.assertAlmostEqual(meds[("nvidia-tesla-p40", "US")][0], 210.0 / 24.0, places=3)
                conn.close()

                export_listings_json(meds)
                exported = json.loads(out_json.read_text(encoding="utf-8"))
                ids = [x["id"] for x in exported]
                self.assertNotIn("v1|gpu1|0", ids)
                self.assertIn("v1|gpu3|0", ids)
                # Dealer clone cap: at most 2 of the 3 clones
                clone_exported = [i for i in ids if i.startswith("v1|clone")]
                self.assertEqual(len(clone_exported), 2)
                # Legacy Non-ECC badge stripped
                ne_row = [x for x in exported if x["id"] == "v1|nonecc|0"][0]
                self.assertNotIn("ECC UDIMM", ne_row["badges"])
                self.assertIsInstance(ne_row["seen_ts"], int)
            finally:
                ebay_ingest.DB_PATH = orig_ingest_db
                run_pipeline.DB_PATH = orig_pipe_db

    def test_rdimm_leader_and_discount_fill_capped_at_12(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            db_file = tmp_dir / "test.db"
            orig_ingest_db = ebay_ingest.DB_PATH
            orig_pipe_db = run_pipeline.DB_PATH
            try:
                ebay_ingest.DB_PATH = db_file
                run_pipeline.DB_PATH = db_file
                conn = sqlite3.connect(db_file)
                init_db(conn)
                now = dt.datetime.now(dt.timezone.utc)
                now_iso = now.isoformat()
                stale_iso = (now - dt.timedelta(minutes=90)).isoformat()
                cutoff_6h = (now - dt.timedelta(hours=6)).isoformat()

                rows = [
                    # Cheap SO-DIMMs hold overall US RAM #1/#2
                    ("v1|so1|0", "ram", "sodimm", "US", "USD", "32GB DDR4 SODIMM", "ddr4-sodimm-16gb-32gb", "32GB SODIMM", 55.0, 0.0, 55.0, 32.0, "GB", "Used", "https://example.com/so1", "DDR4 SODIMM 32GB", now_iso, now_iso, 1, 0, "[]", "", 0, 0, 16.0, 1, 100, 0, 0, 0, None, None, None, None),
                    ("v1|so2|0", "ram", "sodimm", "US", "USD", "16GB DDR4 SODIMM", "ddr4-sodimm-16gb-32gb", "16GB SODIMM", 30.0, 0.0, 30.0, 16.0, "GB", "Used", "https://example.com/so2", "DDR4 SODIMM 16GB", now_iso, now_iso, 1, 0, "[]", "", 0, 0, 8.0, 1, 100, 0, 0, 0, None, None, None, None),
                    # #1 US ddr4_rdimm (128GB at $2.17/GB) -> NOT top-2 overall RAM and NOT >=256GB, must still be picked!
                    ("v1|rd128|0", "ram", "ddr4_rdimm", "US", "USD", "128GB DDR4 ECC RDIMM", "ddr4-ecc-rdimm-server-memory", "128GB 2x64GB RDIMM", 278.0, 0.0, 278.0, 128.0, "GB", "Used", "https://example.com/rd128", "DDR4 ECC RDIMM 128GB", now_iso, stale_iso, 1, 0, "[]", "", 0, 1, 64.0, 1, 100, 0, 0, 0, None, None, None, None),
                    # Extreme bargain GPU (>=25% below median with sample_n >= 10)
                    ("v1|gpu_b1|0", "gpus", "server", "US", "USD", "Tesla P40", "nvidia-tesla-p40", "P40 Bargain", 120.0, 0.0, 120.0, 24.0, "GB", "Used", "https://example.com/gb1", "Tesla P40", now_iso, stale_iso, 1, 0, "[]", "", 0, 0, 0.0, 1, 100, 0, 0, 0, None, None, None, None),
                    # Noisy median bargain (sample_n = 3 < 10) -> must be ignored!
                    ("v1|noisy|0", "gpus", "consumer", "US", "USD", "RTX 3090", "nvidia-rtx-3090", "3090 Noisy", 240.0, 0.0, 240.0, 24.0, "GB", "Used", "https://example.com/n1", "RTX 3090", now_iso, stale_iso, 1, 0, "[]", "", 0, 0, 0.0, 1, 100, 0, 0, 0, None, None, None, None),
                ]
                # Add extra >=25% bargains so we verify max_initial=12 cap
                for i in range(15):
                    rows.append((
                        f"v1|extra{i}|0", "gpus", "server", "US", "USD", "Tesla P40", "nvidia-tesla-p40",
                        f"P40 Extra {i}", 130.0 + i, 0.0, 130.0 + i, 24.0, "GB", "Used",
                        f"https://example.com/e{i}", "Tesla P40", now_iso, stale_iso, 1, 0, "[]", "",
                        0, 0, 0.0, 1, 100, 0, 0, 0, None, None, None, None,
                    ))
                conn.executemany(
                    """INSERT INTO listings (
                        item_id, tab, subcat, region, currency, model, slug, title,
                        price, shipping, shipped_total, unit_amount, unit_label, condition,
                        affiliate_url, query, first_seen, last_seen, audited, is_trap,
                        badges_json, ai_note, has_psu, has_ecc, stick_gb, shipping_known,
                        seller_score, ingest_trap, is_variation, is_ended, ended_at,
                        ended_reason, availability_checked_at, last_confirmed_live_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    rows,
                )
                conn.commit()

                medians = {
                    ("nvidia-tesla-p40", "US"): (10.0, 50),  # $240 med; $120-$145 is 40-50% below median
                    ("nvidia-rtx-3090", "US"): (30.0, 3),    # sample_n < 10 -> ignored
                }
                cands = run_pipeline._select_hero_candidates(conn, cutoff_6h, medians=medians, max_initial=12)
                cand_ids = [c[0] for c in cands]
                self.assertLessEqual(len(cand_ids), 12)
                self.assertIn("v1|rd128|0", cand_ids)
                self.assertIn("v1|gpu_b1|0", cand_ids)
                self.assertNotIn("v1|noisy|0", cand_ids)
                conn.close()
            finally:
                ebay_ingest.DB_PATH = orig_ingest_db
                run_pipeline.DB_PATH = orig_pipe_db

    def test_mixed_ram_256gb_hero_bucket_and_replacement(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            db_file = tmp_dir / "test.db"
            orig_ingest_db = ebay_ingest.DB_PATH
            orig_pipe_db = run_pipeline.DB_PATH
            try:
                ebay_ingest.DB_PATH = db_file
                run_pipeline.DB_PATH = db_file
                conn = sqlite3.connect(db_file)
                init_db(conn)
                now = dt.datetime.now(dt.timezone.utc)
                now_iso = now.isoformat()
                old_chk = (now - dt.timedelta(minutes=60)).isoformat()
                rows = [
                    # Top 2 overall US RAM (<256GB)
                    ("v1|ram1|0", "ram", "sodimm", "US", "USD", "32GB DDR4 SODIMM", "ddr4-sodimm-16gb-32gb", "32GB SODIMM", 55.0, 0.0, 55.0, 32.0, "GB", "Used", "https://example.com/r1", "DDR4 SODIMM 32GB", now_iso, now_iso, 1, 0, "[]", "", 0, 0, 16.0, 1, 100, 0, 0, 0, None, None, old_chk, None),
                    ("v1|ram2|0", "ram", "sodimm", "US", "USD", "16GB DDR4 SODIMM", "ddr4-sodimm-16gb-32gb", "16GB SODIMM", 30.0, 0.0, 30.0, 16.0, "GB", "Used", "https://example.com/r2", "DDR4 SODIMM 16GB", now_iso, now_iso, 1, 0, "[]", "", 0, 0, 8.0, 1, 100, 0, 0, 0, None, None, old_chk, None),
                    # >=256GB mixed subcategories: sodimm 352GB ($2.71/GB) beats rdimm 256GB ($3.19/GB) and rdimm 512GB ($3.50/GB)
                    ("v1|sod352|0", "ram", "sodimm", "US", "USD", "DDR4 SODIMM", "ddr4-sodimm-16gb-32gb", "352GB SODIMM Lot", 955.61, 0.0, 955.61, 352.0, "GB", "Used", "https://example.com/s352", "DDR4 SODIMM 16GB", now_iso, now_iso, 1, 0, "[]", "", 0, 0, 16.0, 1, 100, 0, 0, 0, None, None, old_chk, None),
                    ("v1|rd256|0", "ram", "ddr4_rdimm", "US", "USD", "DDR4 ECC RDIMM", "ddr4-ecc-rdimm-server-memory", "256GB RDIMM", 816.27, 0.0, 816.27, 256.0, "GB", "Used", "https://example.com/rd256", "DDR4 ECC RDIMM", now_iso, now_iso, 1, 0, "[]", "", 0, 1, 32.0, 1, 100, 0, 0, 0, None, None, old_chk, None),
                    ("v1|rd512|0", "ram", "ddr4_rdimm", "US", "USD", "DDR4 ECC RDIMM", "ddr4-ecc-rdimm-server-memory", "512GB RDIMM", 1792.0, 0.0, 1792.0, 512.0, "GB", "Used", "https://example.com/rd512", "DDR4 ECC RDIMM", now_iso, now_iso, 1, 0, "[]", "", 0, 1, 64.0, 1, 100, 0, 0, 0, None, None, old_chk, None),
                ]
                conn.executemany(
                    """INSERT INTO listings (
                        item_id, tab, subcat, region, currency, model, slug, title,
                        price, shipping, shipped_total, unit_amount, unit_label, condition,
                        affiliate_url, query, first_seen, last_seen, audited, is_trap,
                        badges_json, ai_note, has_psu, has_ecc, stick_gb, shipping_known,
                        seller_score, ingest_trap, is_variation, is_ended, ended_at,
                        ended_reason, availability_checked_at, last_confirmed_live_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    rows,
                )
                conn.commit()
                conn.close()

                calls = []
                def fake_fetcher(item_id, _conn):
                    calls.append(item_id)
                    if item_id == "v1|sod352|0":
                        return {"state": "ended", "reason": "item_end_date"}
                    return {"state": "live", "price": None, "shipping": None}

                stats = verify_hero_listings("", "", max_checks=15, cooldown_minutes=45, fetcher=fake_fetcher)
                self.assertIn("v1|sod352|0", calls)
                self.assertIn("v1|rd256|0", calls)
                self.assertIn("v1|rd512|0", calls)
                self.assertEqual(stats["ended"], 1)
                self.assertLessEqual(stats["checked"], 15)
            finally:
                ebay_ingest.DB_PATH = orig_ingest_db
                run_pipeline.DB_PATH = orig_pipe_db

    def test_rdimm_leader_and_discount_fill_capped_at_12(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            db_file = tmp_dir / "test.db"
            orig_ingest_db = ebay_ingest.DB_PATH
            orig_pipe_db = run_pipeline.DB_PATH
            try:
                ebay_ingest.DB_PATH = db_file
                run_pipeline.DB_PATH = db_file
                conn = sqlite3.connect(db_file)
                init_db(conn)
                now = dt.datetime.now(dt.timezone.utc)
                now_iso = now.isoformat()
                stale_iso = (now - dt.timedelta(minutes=90)).isoformat()
                cutoff_6h = (now - dt.timedelta(hours=6)).isoformat()

                rows = [
                    # Cheap SO-DIMMs hold overall US RAM #1/#2
                    ("v1|so1|0", "ram", "sodimm", "US", "USD", "32GB DDR4 SODIMM", "ddr4-sodimm-16gb-32gb", "32GB SODIMM", 55.0, 0.0, 55.0, 32.0, "GB", "Used", "https://example.com/so1", "DDR4 SODIMM 32GB", now_iso, now_iso, 1, 0, "[]", "", 0, 0, 16.0, 1, 100, 0, 0, 0, None, None, None, None),
                    ("v1|so2|0", "ram", "sodimm", "US", "USD", "16GB DDR4 SODIMM", "ddr4-sodimm-16gb-32gb", "16GB SODIMM", 30.0, 0.0, 30.0, 16.0, "GB", "Used", "https://example.com/so2", "DDR4 SODIMM 16GB", now_iso, now_iso, 1, 0, "[]", "", 0, 0, 8.0, 1, 100, 0, 0, 0, None, None, None, None),
                    # #1 US ddr4_rdimm (128GB at $2.17/GB) -> NOT top-2 overall RAM and NOT >=256GB, must still be picked!
                    ("v1|rd128|0", "ram", "ddr4_rdimm", "US", "USD", "128GB DDR4 ECC RDIMM", "ddr4-ecc-rdimm-server-memory", "128GB 2x64GB RDIMM", 278.0, 0.0, 278.0, 128.0, "GB", "Used", "https://example.com/rd128", "DDR4 ECC RDIMM 128GB", now_iso, stale_iso, 1, 0, "[]", "", 0, 1, 64.0, 1, 100, 0, 0, 0, None, None, None, None),
                    # Extreme bargain GPU (>=25% below median with sample_n >= 10)
                    ("v1|gpu_b1|0", "gpus", "server", "US", "USD", "Tesla P40", "nvidia-tesla-p40", "P40 Bargain", 120.0, 0.0, 120.0, 24.0, "GB", "Used", "https://example.com/gb1", "Tesla P40", now_iso, stale_iso, 1, 0, "[]", "", 0, 0, 0.0, 1, 100, 0, 0, 0, None, None, None, None),
                    # Noisy median bargain (sample_n = 3 < 10) -> must be ignored!
                    ("v1|noisy|0", "gpus", "consumer", "US", "USD", "RTX 3090", "nvidia-rtx-3090", "3090 Noisy", 240.0, 0.0, 240.0, 24.0, "GB", "Used", "https://example.com/n1", "RTX 3090", now_iso, stale_iso, 1, 0, "[]", "", 0, 0, 0.0, 1, 100, 0, 0, 0, None, None, None, None),
                ]
                # Add extra >=25% bargains so we verify max_initial=12 cap
                for i in range(15):
                    rows.append((
                        f"v1|extra{i}|0", "gpus", "server", "US", "USD", "Tesla P40", "nvidia-tesla-p40",
                        f"P40 Extra {i}", 130.0 + i, 0.0, 130.0 + i, 24.0, "GB", "Used",
                        f"https://example.com/e{i}", "Tesla P40", now_iso, stale_iso, 1, 0, "[]", "",
                        0, 0, 0.0, 1, 100, 0, 0, 0, None, None, None, None,
                    ))
                conn.executemany(
                    """INSERT INTO listings (
                        item_id, tab, subcat, region, currency, model, slug, title,
                        price, shipping, shipped_total, unit_amount, unit_label, condition,
                        affiliate_url, query, first_seen, last_seen, audited, is_trap,
                        badges_json, ai_note, has_psu, has_ecc, stick_gb, shipping_known,
                        seller_score, ingest_trap, is_variation, is_ended, ended_at,
                        ended_reason, availability_checked_at, last_confirmed_live_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    rows,
                )
                conn.commit()

                medians = {
                    ("nvidia-tesla-p40", "US"): (10.0, 50),  # $240 med; $120-$145 is 40-50% below median
                    ("nvidia-rtx-3090", "US"): (30.0, 3),    # sample_n < 10 -> ignored
                }
                cands = run_pipeline._select_hero_candidates(conn, cutoff_6h, medians=medians, max_initial=12)
                cand_ids = [c[0] for c in cands]
                self.assertLessEqual(len(cand_ids), 12)
                self.assertIn("v1|rd128|0", cand_ids)
                self.assertIn("v1|gpu_b1|0", cand_ids)
                self.assertNotIn("v1|noisy|0", cand_ids)
                conn.close()
            finally:
                ebay_ingest.DB_PATH = orig_ingest_db
                run_pipeline.DB_PATH = orig_pipe_db


if __name__ == "__main__":
    unittest.main()
