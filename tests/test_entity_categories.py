"""Entity categories keep the device page focused on live values and controls."""

import unittest

import test_number_controls as numbers
import test_system_soc as soc
from test_device_identity import load_methods


class CategoryTableTests(unittest.TestCase):
    def setUp(self):
        self.ns = load_methods("const.py", {})
        load_methods("registers_schema.py", self.ns)
        self.points = {reg["offset"]: reg for reg in self.ns["REGISTERS"]}

    def test_every_listed_offset_is_a_real_register(self):
        for name in ("DIAGNOSTIC_OFFSETS", "DISABLED_BY_DEFAULT_OFFSETS", "CONFIG_OFFSETS"):
            with self.subTest(table=name):
                self.assertFalse(self.ns[name] - set(self.points))

    def test_diagnostic_points_are_read_only_sensors(self):
        for offset in self.ns["DIAGNOSTIC_OFFSETS"]:
            self.assertEqual(self.points[offset]["permission"], "R", hex(offset))

    def test_only_diagnostic_points_start_disabled(self):
        self.assertLessEqual(self.ns["DISABLED_BY_DEFAULT_OFFSETS"], self.ns["DIAGNOSTIC_OFFSETS"])

    def test_config_points_are_writable_settings_not_switches(self):
        for offset in self.ns["CONFIG_OFFSETS"]:
            self.assertEqual(self.points[offset]["permission"], "RW", hex(offset))
            self.assertNotIn(offset, self.ns["SWITCHES"])

    def test_live_values_and_controls_stay_primary(self):
        primary = {
            0x020E, 0x0206, 0x0208, 0x020A, 0x020C,  # System SOC and energy flow.
            0x0870, 0x0880, 0x08B0, 0x08C0, 0x08D0, 0x1200,  # Lifetime energy.
            0x1610, 0x1611, 0x1612, 0x1613, 0x1614,  # Control point and targets.
            0x2403, 0x2406, 0x2409,  # Bypass switches.
        }
        for name in ("DIAGNOSTIC_OFFSETS", "CONFIG_OFFSETS"):
            with self.subTest(table=name):
                self.assertFalse(self.ns[name] & primary)

    def test_fault_and_error_summaries_stay_enabled(self):
        disabled = self.ns["DISABLED_BY_DEFAULT_OFFSETS"]
        for offset in (0x0800, 0x0801, 0x2010, 0x2011):
            self.assertIn(offset, self.ns["DIAGNOSTIC_OFFSETS"])
            self.assertNotIn(offset, disabled)


class SensorCategoryTests(unittest.TestCase):
    setUp = soc.SystemSocTests.setUp
    sensor = soc.SystemSocTests.sensor

    def point(self, offset):
        return next(r for r in self.ns["REGISTERS"] if r["offset"] == offset)

    def test_serial_is_diagnostic_and_enabled(self):
        sensor = self.sensor(self.point(0x0003))
        self.assertEqual(sensor._attr_entity_category, "diagnostic")
        self.assertFalse(hasattr(sensor, "_attr_entity_registry_enabled_default"))

    def test_pack_serial_starts_disabled(self):
        sensor = self.sensor(self.point(0x2310))
        self.assertEqual(sensor._attr_entity_category, "diagnostic")
        self.assertFalse(sensor._attr_entity_registry_enabled_default)

    def test_system_soc_keeps_default_category(self):
        sensor = self.sensor(self.point(0x020E))
        self.assertFalse(hasattr(sensor, "_attr_entity_category"))


class NumberCategoryTests(unittest.TestCase):
    setUp = numbers.NumberControlTests.setUp
    number = numbers.NumberControlTests.number

    def test_power_limit_is_config_and_target_is_not(self):
        self.assertEqual(self.number(0x1600)._attr_entity_category, "config")
        self.assertFalse(hasattr(self.number(0x1611), "_attr_entity_category"))


if __name__ == "__main__":
    unittest.main()
