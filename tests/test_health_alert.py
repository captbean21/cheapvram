#!/usr/bin/env python3
import datetime as dt
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

SRC_DIR = Path(__file__).resolve().parent.parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import ebay_ingest
import run_pipeline


class TestHealthAlert(unittest.TestCase):
    def test_noop_when_webhook_unset(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "state.json"
            called = []
            with mock.patch.dict(os.environ, {"HEALTH_WEBHOOK_URL": ""}, clear=False):
                ok = run_pipeline.send_health_alert(
                    "ingest_fail",
                    "should not send",
                    state_path=state_path,
                    sender=lambda u, p: called.append((u, p)) or True,
                )
            self.assertFalse(ok)
            self.assertEqual(called, [])
            self.assertFalse(state_path.exists())

    def test_with_discord_wait_and_payload_allowed_mentions(self):
        self.assertEqual(
            run_pipeline._with_discord_wait("https://discord.com/api/webhooks/123/abc"),
            "https://discord.com/api/webhooks/123/abc?wait=true",
        )
        self.assertEqual(
            run_pipeline._with_discord_wait("https://discord.com/api/webhooks/123/abc?wait=true"),
            "https://discord.com/api/webhooks/123/abc?wait=true",
        )
        self.assertEqual(
            run_pipeline._with_discord_wait("https://hooks.example.com/notify"),
            "https://hooks.example.com/notify",
        )

        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "state.json"
            sent = []
            ok = run_pipeline.send_health_alert(
                "deploy_fail",
                "CF deploy failed",
                webhook_url="https://discord.com/api/webhooks/123/abc",
                state_path=state_path,
                sender=lambda u, p: sent.append((u, p)) or True,
            )
            self.assertTrue(ok)
            self.assertEqual(len(sent), 1)
            self.assertEqual(sent[0][1]["allowed_mentions"], {"parse": []})
            self.assertIn("deploy_fail", sent[0][1]["content"])

    def test_per_key_6h_cooldown_and_failed_delivery_does_not_burn_cooldown(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "state.json"
            t0 = dt.datetime(2026, 12, 14, 10, 0, tzinfo=dt.timezone.utc)
            sent = []

            # Failed HTTP 429 must be non-fatal and must NOT persist cooldown
            def fail_429(url, payload):
                raise urllib.error.HTTPError(url, 429, "Too Many Requests", {}, io.BytesIO(b"rate limited"))

            self.assertFalse(
                run_pipeline.send_health_alert(
                    "quota_high", "quota", webhook_url="https://example.com/hook",
                    state_path=state_path, now_dt=t0, sender=fail_429,
                )
            )
            self.assertFalse(state_path.exists())

            # Successful send records cooldown for quota_high
            self.assertTrue(
                run_pipeline.send_health_alert(
                    "quota_high", "quota", webhook_url="https://example.com/hook",
                    state_path=state_path, now_dt=t0, sender=lambda u, p: sent.append(("quota", u)) or True,
                )
            )
            # Inside 6h window: quota_high suppressed, deploy_fail still fires independently
            t_2h = t0 + dt.timedelta(hours=2)
            self.assertFalse(
                run_pipeline.send_health_alert(
                    "quota_high", "quota again", webhook_url="https://example.com/hook",
                    state_path=state_path, now_dt=t_2h, sender=lambda u, p: sent.append(("quota2", u)) or True,
                )
            )
            self.assertTrue(
                run_pipeline.send_health_alert(
                    "deploy_fail", "deploy err", webhook_url="https://example.com/hook",
                    state_path=state_path, now_dt=t_2h, sender=lambda u, p: sent.append(("deploy", u)) or True,
                )
            )
            # After 6h window: quota_high fires again
            t_7h = t0 + dt.timedelta(hours=7)
            self.assertTrue(
                run_pipeline.send_health_alert(
                    "quota_high", "quota 7h", webhook_url="https://example.com/hook",
                    state_path=state_path, now_dt=t_7h, sender=lambda u, p: sent.append(("quota7", u)) or True,
                )
            )
            self.assertEqual([x[0] for x in sent], ["quota", "deploy", "quota7"])

    def test_corrupt_and_unwritable_state_file_never_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "corrupt.json"
            state_path.write_text("{not valid json", encoding="utf-8")
            sent = []
            with mock.patch("run_pipeline._save_health_state", side_effect=PermissionError("read-only")):
                ok = run_pipeline.send_health_alert(
                    "ingest_fail",
                    "boom",
                    webhook_url="https://example.com/hook",
                    state_path=state_path,
                    sender=lambda u, p: sent.append(p) or True,
                )
            self.assertTrue(ok)
            self.assertEqual(len(sent), 1)

    def test_sanitize_error_summary_redacts_urls_and_tokens(self):
        err = RuntimeError("POST https://discord.com/api/webhooks/123/secret_tok failed with Bearer abcdef123456")
        msg = run_pipeline._sanitize_error_summary(err, "Deploy failed")
        self.assertNotIn("secret_tok", msg)
        self.assertNotIn("abcdef123456", msg)
        self.assertIn("<redacted-url>", msg)
        self.assertIn("bearer=<redacted>", msg.lower())

        http_err = urllib.error.HTTPError("https://api.ebay.com/secret?token=xyz", 401, "Unauthorized", {}, io.BytesIO(b"secret body"))
        msg2 = run_pipeline._sanitize_error_summary(http_err, "eBay OAuth")
        self.assertEqual(msg2, "eBay OAuth: HTTP 401 Unauthorized")

    def test_check_post_export_health_quota_regions_and_skip_ingest(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            db_file = tmp_dir / "test.db"
            json_file = tmp_dir / "listings.json"
            state_file = tmp_dir / "health.json"
            now = dt.datetime(2026, 12, 14, 12, 0, tzinfo=dt.timezone.utc)
            day_utc = now.strftime("%Y-%m-%d")

            conn = sqlite3.connect(db_file)
            orig_db = ebay_ingest.DB_PATH
            try:
                ebay_ingest.DB_PATH = db_file
                ebay_ingest.init_db(conn)
                # Populate 1 DB row so non-empty DB check is active
                conn.execute(
                    "INSERT INTO listings (item_id, tab, subcat, region, currency, model, slug, title, price, shipping, shipped_total, unit_amount, unit_label, condition, affiliate_url, query, first_seen, last_seen, audited, is_trap) "
                    "VALUES ('v1|1|0','gpus','server','US','USD','Tesla V100','nvidia-tesla-v100-16gb','V100',200,0,200,16,'GB','Used','https://e','q',?,?,1,0)",
                    (now.isoformat(), now.isoformat()),
                )
                conn.execute("INSERT INTO api_quota (day_utc, calls) VALUES (?, ?)", (day_utc, 4599))
                conn.commit()
            finally:
                ebay_ingest.DB_PATH = orig_db
                conn.close()

            # All 4 regions have at least 1 clean row, quota=4599 -> 0 alerts
            json_file.write_text(json.dumps([
                {"id": "1", "region": "US", "is_trap": 0},
                {"id": "2", "region": "AU", "is_trap": 0},
                {"id": "3", "region": "UK", "is_trap": 0},
                {"id": "4", "region": "DE", "is_trap": 0},
            ]), encoding="utf-8")
            sent = []
            fired = run_pipeline.check_post_export_health(
                skip_ingest=False, regions_filter=None,
                db_path=db_file, listings_json=json_file,
                webhook_url="https://example.com/hook", state_path=state_file,
                now_dt=now, sender=lambda u, p: sent.append(p) or True,
            )
            self.assertEqual(fired, [])

            # Skip ingest suppresses everything even with quota=4700 and 0 AU
            conn = sqlite3.connect(db_file)
            conn.execute("UPDATE api_quota SET calls = 4700 WHERE day_utc = ?", (day_utc,))
            conn.commit()
            conn.close()
            json_file.write_text(json.dumps([{"id": "1", "region": "US", "is_trap": 0}]), encoding="utf-8")
            self.assertEqual(
                run_pipeline.check_post_export_health(
                    skip_ingest=True, regions_filter=None,
                    db_path=db_file, listings_json=json_file,
                    webhook_url="https://example.com/hook", state_path=state_file,
                    now_dt=now, sender=lambda u, p: sent.append(p) or True,
                ),
                [],
            )

            # With regions_filter={"US"} and AU clean=0 (only trapped AU), AU is NOT alerted; quota_high IS
            json_file.write_text(json.dumps([
                {"id": "1", "region": "US", "is_trap": 0},
                {"id": "2", "region": "AU", "is_trap": 1},
            ]), encoding="utf-8")
            fired = run_pipeline.check_post_export_health(
                skip_ingest=False, regions_filter={"US"},
                db_path=db_file, listings_json=json_file,
                webhook_url="https://example.com/hook", state_path=state_file,
                now_dt=now, sender=lambda u, p: sent.append(p) or True,
            )
            self.assertEqual(fired, ["quota_high"])

            # Without regions_filter, missing AU/UK/DE (since AU only had a trap) all fire
            fired2 = run_pipeline.check_post_export_health(
                skip_ingest=False, regions_filter=None,
                db_path=db_file, listings_json=json_file,
                webhook_url="https://example.com/hook", state_path=state_file,
                now_dt=now, sender=lambda u, p: sent.append(p) or True,
            )
            self.assertEqual(fired2, ["zero_region:AU", "zero_region:DE", "zero_region:UK"])

            # All-empty export on missing DB stays silent
            json_file.write_text("[]", encoding="utf-8")
            fired3 = run_pipeline.check_post_export_health(
                skip_ingest=False, regions_filter=None,
                db_path=tmp_dir / "missing.db", listings_json=json_file,
                webhook_url="https://example.com/hook", state_path=state_file,
                now_dt=now, sender=lambda u, p: sent.append(p) or True,
            )
            self.assertEqual(fired3, [])

            # All-empty export on populated DB fires zero_export_all
            fired3b = run_pipeline.check_post_export_health(
                skip_ingest=False, regions_filter=None,
                db_path=db_file, listings_json=json_file,
                webhook_url="https://example.com/hook", state_path=state_file,
                now_dt=now, sender=lambda u, p: sent.append(p) or True,
            )
            self.assertEqual(fired3b, ["zero_export_all"])

            # Now with populated DB + corrupt SQLite query mock -> export check still runs independently!
            with mock.patch("run_pipeline.sqlite3.connect", side_effect=sqlite3.OperationalError("db locked")):
                # Create empty state so zero_export_all isn't suppressed; has_db_rows=False when DB fails, so test non-empty export with missing AU
                json_file.write_text(json.dumps([{"id": "1", "region": "US", "is_trap": 0}]), encoding="utf-8")
                state_file.unlink()
                fired4 = run_pipeline.check_post_export_health(
                    skip_ingest=False, regions_filter={"US", "AU"},
                    db_path=db_file, listings_json=json_file,
                    webhook_url="https://example.com/hook", state_path=state_file,
                    now_dt=now, sender=lambda u, p: sent.append(p) or True,
                )
            self.assertEqual(fired4, ["zero_region:AU"])

    def test_main_wiring_propagates_errors_and_handles_system_exit(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            db_file = tmp_dir / "test.db"
            json_file = tmp_dir / "listings.json"
            state_file = tmp_dir / "health.json"
            lock_file = tmp_dir / "test.lock"
            env_file = tmp_dir / "missing.env"

            base_env = {
                "EBAY_CLIENT_ID": "id",
                "EBAY_CLIENT_SECRET": "sec",
                "HEALTH_WEBHOOK_URL": "https://example.com/hook",
                "CHEAPVRAM_HEALTH_STATE_PATH": str(state_file),
            }

            with mock.patch.object(run_pipeline, "DB_PATH", db_file), \
                 mock.patch.object(run_pipeline, "LISTINGS_JSON", json_file), \
                 mock.patch.object(run_pipeline, "LOCK_PATH", lock_file), \
                 mock.patch.object(run_pipeline, "DEFAULT_ENV", env_file), \
                 mock.patch.dict(os.environ, base_env, clear=False):

                # 1) --dry-check makes zero sender calls and writes no state
                with mock.patch.object(sys, "argv", ["run_pipeline.py", "--dry-check"]), \
                     mock.patch("run_pipeline._default_health_sender") as m_send:
                    run_pipeline.main()
                    m_send.assert_not_called()
                    self.assertFalse(state_file.exists())

                # 2) ingest_once exception triggers alert and propagates even if sender explodes
                with mock.patch.object(sys, "argv", ["run_pipeline.py"]), \
                     mock.patch("run_pipeline.ingest_once", side_effect=RuntimeError("oauth boom")), \
                     mock.patch("run_pipeline._default_health_sender", side_effect=RuntimeError("webhook down")) as m_send:
                    with self.assertRaises(RuntimeError) as ctx:
                        run_pipeline.main()
                    self.assertIn("oauth boom", str(ctx.exception))
                    m_send.assert_called_once()

                # 3) deploy_cf_pages SystemExit(1) triggers deploy_fail alert and propagates
                with mock.patch.object(sys, "argv", ["run_pipeline.py", "--skip-ingest"]), \
                     mock.patch("run_pipeline.compute_30d_medians", return_value={}), \
                     mock.patch("run_pipeline.deterministic_audit", return_value=0), \
                     mock.patch("run_pipeline.record_daily_snapshot", return_value=0), \
                     mock.patch("run_pipeline.export_listings_json", return_value=0), \
                     mock.patch("run_pipeline.build_site_main"), \
                     mock.patch("run_pipeline.deploy_cf_pages", side_effect=SystemExit(1)), \
                     mock.patch("run_pipeline._default_health_sender", return_value=True) as m_send:
                    with self.assertRaises(SystemExit) as ctx:
                        run_pipeline.main()
                    self.assertEqual(ctx.exception.code, 1)
                    self.assertEqual(m_send.call_count, 1)
                    self.assertIn("deploy_fail", m_send.call_args[0][1]["content"])

                # 4) deploy_cf_pages SystemExit(0) and SystemExit(None) do NOT alert
                for ok_code in (0, None):
                    with mock.patch.object(sys, "argv", ["run_pipeline.py", "--skip-ingest"]), \
                         mock.patch("run_pipeline.compute_30d_medians", return_value={}), \
                         mock.patch("run_pipeline.deterministic_audit", return_value=0), \
                         mock.patch("run_pipeline.record_daily_snapshot", return_value=0), \
                         mock.patch("run_pipeline.export_listings_json", return_value=0), \
                         mock.patch("run_pipeline.build_site_main"), \
                         mock.patch("run_pipeline.deploy_cf_pages", side_effect=SystemExit(ok_code)), \
                         mock.patch("run_pipeline._default_health_sender") as m_send:
                        with self.assertRaises(SystemExit):
                            run_pipeline.main()
                        m_send.assert_not_called()


if __name__ == "__main__":
    unittest.main()
