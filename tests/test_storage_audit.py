#!/usr/bin/env python3
import sys
import unittest
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parent.parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from run_pipeline import is_storage_accessory_trap, parse_storage_capacity_tb


class TestStorageAudit(unittest.TestCase):
    def _eval(self, title: str):
        parsed_tb = parse_storage_capacity_tb(title)
        trapped = is_storage_accessory_trap(title, parsed_tb is not None)
        return parsed_tb, trapped

    def test_supermicro_12gbs_backplane_trapped(self):
        cap, trapped = self._eval(
            'Supermicro BPN-SAS3-118GQE 12Gb/s Backplane supports 2x2.5" SAS/SATA HDD/SSD'
        )
        self.assertIsNone(cap)
        self.assertTrue(trapped)

    def test_chenbro_w_backplane_no_bypass_trapped(self):
        cap, trapped = self._eval(
            'CHENBRO SK51201T3 2-bay 2.5" HDD / SSD Enclosure w/ 12Gb/s SAS & SATA Backplane'
        )
        self.assertIsNone(cap)
        self.assertTrue(trapped)

    def test_uk_hpe_hdd_cage_trapped(self):
        cap, trapped = self._eval(
            "HPE 774026-001. Compatible chassis type: Rack, Type: HDD Cage, Storage drive ..."
        )
        self.assertIsNone(cap)
        self.assertTrue(trapped)

    def test_hyphenated_1_8_tb_clean(self):
        cap, trapped = self._eval("787175-005 HP M6710 1.8-TB 12G 10K 2.5 3PAR SAS HDD")
        self.assertEqual(cap, 1.8)
        self.assertFalse(trapped)

    def test_glued_1_8tb10k_clean(self):
        cap, trapped = self._eval(
            "New for Dell 1.8TB10K 2.5in SAS-12Gb s Hot-Plug Hard Drive AL15SEB18EQY 0WRRF"
        )
        self.assertEqual(cap, 1.8)
        self.assertFalse(trapped)

    def test_comma_decimal_1_8tb_clean(self):
        cap, trapped = self._eval('1,8TB 2.5" SAS HDD')
        self.assertEqual(cap, 1.8)
        self.assertFalse(trapped)

    def test_glued_4x4tb_clean(self):
        cap, trapped = self._eval("4x4TB Enterprise SAS HDD")
        self.assertEqual(cap, 4.0)
        self.assertFalse(trapped)

    def test_oem_pn_only_with_128mb_cache_clean_and_no_cap(self):
        cap, trapped = self._eval(
            'Festplatte Dell 0KRH17 ST4000NM0035 128Mb Cache 7200Rpm Sata III 3,5"'
        )
        self.assertIsNone(cap)
        self.assertFalse(trapped)

    def test_rejects_oversized_gb_and_throughput_rates(self):
        for title in ("10000GB", "100Gb/s", "100TB /s", "100TBps"):
            with self.subTest(title=title):
                self.assertIsNone(parse_storage_capacity_tb(title))

    def test_legit_drive_w_caddy_clean(self):
        cap, trapped = self._eval(
            'Intel D3-S4510 1.92TB 2.5" SATA 6Gb/s Enterprise SSD SSDSC2KB019T8 w/ Caddy'
        )
        self.assertEqual(cap, 1.92)
        self.assertFalse(trapped)

    def test_legit_drive_with_sled_clean(self):
        cap, trapped = self._eval(
            'IBM 49Y6211 49Y6210 4TB 7.2K RPM 6Gb/s 3.5" SAS SERVER HDD Hard Drive With Sled'
        )
        self.assertEqual(cap, 4.0)
        self.assertFalse(trapped)

    def test_legit_drive_with_sled_parens_clean(self):
        cap, trapped = self._eval(
            "9-05044-12 Quantum QXS 1.8TB,2.5,SAS,NON-SED,10K,HV2 SLED(3.5') ST1800MM0129"
        )
        self.assertEqual(cap, 1.8)
        self.assertFalse(trapped)

    def test_ignores_embedded_model_number_tb(self):
        cap1, trapped1 = self._eval("CISCO UCS-HD18TB10K4KN 1.8TB SAS 12GB 2.5 M5 HDD T7-B2")
        self.assertEqual(cap1, 1.8)
        self.assertFalse(trapped1)

        cap2, trapped2 = self._eval(
            "MZ-ILT15TB Samsung PM1643a 15.36TB SAS 12Gb/s 2.5in SSD MZILT15THALA-00AG3"
        )
        self.assertEqual(cap2, 15.36)
        self.assertFalse(trapped2)


if __name__ == "__main__":
    unittest.main()
