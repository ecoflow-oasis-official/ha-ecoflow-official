"""Per-product firmware gates: PowerOcean 5.1 and JT321 6.52."""

import unittest

import test_device_identity as identity


class FirmwareGateTests(identity.ProductTests):
    def setUp(self):
        self.ns = identity.load_methods("const.py", {})
        identity.load_methods("product_profiles.py", self.ns)
        identity.load_methods("registers_schema.py", self.ns)
        self.ns.update(identity.load_codec())
        identity.load_methods("capabilities.py", self.ns)

    def filtered(self, serial, product, version):
        coordinator = self.coordinator(serial=serial, product=product)
        coordinator.firmware_version = version
        coordinator._configure_registers()
        return coordinator

    def powerocean(self, version):
        return self.filtered("JT3000000000001", "PowerOcean", version)

    def single_phase(self, version):
        return self.filtered("J32000000000001", "PowerOcean Single Phase", version)

    def test_powerocean_51_hides_new_partition_points(self):
        offsets = {reg["offset"] for reg in self.powerocean((5, 1, 40, 19)).registers}
        self.assertEqual(len(offsets), 123)
        for offset in (0x0274, 0x0275, 0x0276, 0x0277, 0x0278):
            self.assertNotIn(offset, offsets)
        for offset in (0x021C, 0x0229, 0x0227):
            self.assertIn(offset, offsets)

    def test_powerocean_52_and_unknown_keep_the_full_set(self):
        for version in ((5, 2, 0, 1), None):
            with self.subTest(version=version):
                offsets = {
                    reg["offset"] for reg in self.powerocean(version).registers
                }
                self.assertEqual(len(offsets), 128)
                for offset in (0x0274, 0x0275, 0x0276, 0x0277, 0x0278):
                    self.assertIn(offset, offsets)

    def test_powerocean_drops_unsupported_points(self):
        for version in ((5, 1, 40, 19), (5, 2, 0, 1)):
            with self.subTest(version=version):
                offsets = {
                    reg["offset"] for reg in self.powerocean(version).registers
                }
                for offset in (0x022D, 0x1200, 0x1202):
                    self.assertNotIn(offset, offsets)

    def test_single_phase_652_adds_v2_points(self):
        v2 = self.ns["V2_ONLY_OFFSETS"]
        old = self.single_phase((6, 49, 91, 23))
        new = self.single_phase((6, 52, 102, 19))
        self.assertEqual(len(old.registers), 200 - len(v2))
        self.assertEqual(len(new.registers), 200)
        old_offsets = {reg["offset"] for reg in old.registers}
        new_offsets = {reg["offset"] for reg in new.registers}
        self.assertFalse(v2 & old_offsets)
        self.assertTrue(v2 <= new_offsets)

    def test_other_products_ignore_both_gates(self):
        for product, serial in (("STREAM 5000", "ES210000000001"),
                                ("STREAM AC 5000", "ES220000000001"),
                                ("Delta4", "D6310000000001")):
            with self.subTest(product=product):
                old = {
                    reg["offset"]
                    for reg in self.filtered(serial, product, (5, 1, 0, 0)).registers
                }
                new = {
                    reg["offset"]
                    for reg in self.filtered(serial, product, (5, 2, 0, 0)).registers
                }
                self.assertEqual(old, new)
                self.assertTrue(old)


if __name__ == "__main__":
    unittest.main()