"""Delta4 protocol coverage without changing existing STREAM behavior."""

import json
import logging
import math
from collections import Counter
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

import test_device_identity as identity
from test_device_identity import COMPONENT, load_methods


PRODUCTS = ("DELTA 3000 Gen4", "DELTA 3800 Gen4")
# The 75 offsets in the user-confirmed D4/D4 Plus protocol table.
OFFSETS = frozenset(int(value, 16) for value in """
0003 000B 000E 0201 0205 0206 0208 020A 020C 020E 0217 0227
0251 025F 0286 0800 0801 081F 0820 0821 0822 0823 0870 0880
08B0 08C0 08D0 1200 1400 1401 1600 1602 1604 1606 1608 160A
160C 160E 1610 1611 1612 1613 1614 1617 1618 2010 2011 2012
2013 2014 2015 2016 2104 2106 2200 2201 2202 2204 2300 2301
2302 2310 2318 2320 2370 2372 2401 2403 2404 240A 240C 240E
2500 2501 2502
""".split())
SWITCH_OFFSETS = {0x1617, 0x1618, 0x2403, 0x2500, 0x2501, 0x2502}


class _CoordinatorEntity:
    def __init__(self, coordinator):
        self.coordinator = coordinator


class _Attributes:
    def __getattr__(self, name):
        return name.lower()


class Delta4Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ns = load_methods("const.py", {})
        load_methods("product_profiles.py", self.ns)
        load_methods("registers_schema.py", self.ns)
        self.registers = self.ns["REGISTERS"]
        self.ns.update(
            logging=logging, math=math,
            CoordinatorEntity=_CoordinatorEntity,
            SensorEntity=object, NumberEntity=object,
            SelectEntity=object, SwitchEntity=object,
            SensorDeviceClass=_Attributes(), SensorStateClass=_Attributes(),
            NumberMode=SimpleNamespace(BOX="box", AUTO="auto"),
            PERCENTAGE="%",
            **{name: _Attributes() for name in (
                "UnitOfElectricCurrent", "UnitOfElectricPotential", "UnitOfEnergy",
                "UnitOfFrequency", "UnitOfPower", "UnitOfTemperature")},
        )
        for platform in ("sensor", "number", "select", "switch"):
            load_methods(platform + ".py", self.ns)
        self.coordinator = SimpleNamespace(
            key="delta", product=PRODUCTS[0], data={},
            device_info={"identifiers": {("ha_ecoflow_official", "delta")}},
            async_write=AsyncMock(),
        )

    def points(self, product=PRODUCTS[0]):
        return [r for r in self.registers if product in r["products"]]

    def register(self, offset):
        return next(r for r in self.points() if r["offset"] == offset)

    def test_both_products_match_exactly_the_confirmed_protocol(self):
        self.assertEqual(len(OFFSETS), 75)
        self.assertEqual(len(self.registers), 317)
        for product, count in (("PowerOcean", 131), ("STREAM 5000", 92),
                               ("STREAM AC 5000", 92)):
            self.assertEqual(len(self.points(product)), count)
        for product in PRODUCTS:
            with self.subTest(product=product):
                points = self.points(product)
                self.assertEqual(len(points), 75)
                self.assertEqual({r["offset"] for r in points}, OFFSETS)
                self.assertEqual(Counter(r["permission"] for r in points),
                                 {"R": 52, "RW": 22, "W": 1})
                self.assertEqual(Counter(r["region"].startswith("S") for r in points),
                                 {True: 35, False: 40})
                strings = [r for r in points if r["dtype"] == "STRING"]
                self.assertEqual(len(strings), 5)
                self.assertTrue(all(r["length"] == 8 for r in strings))
                self.assertNotIn(0x1001, OFFSETS)
                self.assertNotIn(0x2108, OFFSETS)
                self.assertNotIn(0x210A, OFFSETS)

    async def test_manual_add_and_mdns_use_both_product_names(self):
        for prefix, product in zip(("D631", "D641"), PRODUCTS):
            serial = prefix + "000000000001"
            with self.subTest(product=product):
                self.assertEqual(self.ns["product_from_serial"](" " + serial.lower() + " "),
                                 product)
                harness = identity.IdentityTests()
                harness.setUp()
                harness.ns["probe_device"].return_value = (True, serial)
                result = await harness.flow(source="user").async_step_user(
                    {"host": "192.0.2.1", "port": 502})
                self.assertEqual(result["data"]["product"], product)
                self.assertEqual(result["unique_id"], serial)
                flow = harness.flow()
                discovered = await flow.async_step_zeroconf(SimpleNamespace(
                    host="192.0.2.1", port=502,
                    properties={"model": product, "serial": serial}))
                self.assertEqual(discovered["description_placeholders"]["name"],
                                 f"{product}-0001")
                self.assertEqual(flow.context["title_placeholders"]["name"],
                                 f"{product}-0001")
                result = await flow.async_step_zeroconf_confirm({})
                self.assertEqual(result["data"]["product"], product)

    def test_register_filter_matches_product_names_exactly(self):
        harness = identity.ProductTests()
        harness.setUp()
        harness.coordinator(serial="D6310001")
        for product in PRODUCTS:
            with self.subTest(product=product):
                self.assertEqual(harness.ns["filter_registers"](product), self.points(product))
        for model in ("Delta4", "Delta4 Plus", "DELTA 3000 gen4", "Other model"):
            with self.subTest(model=model):
                self.assertEqual(harness.ns["filter_registers"](model), [])

    async def test_both_scope_types_stay_on_the_physical_device(self):
        load_methods("visibility.py", self.ns)
        for product in PRODUCTS:
            with self.subTest(product=product):
                self.coordinator.product = product
                self.coordinator.registers = self.points(product)
                self.coordinator.link = SimpleNamespace(read_one=AsyncMock())
                await self.ns["async_prepare_system_registers"](None, self.coordinator)
                self.coordinator.link.read_one.assert_not_awaited()
                self.assertEqual(len(self.coordinator.registers), 75)
                self.assertNotIn(product, self.ns["STREAM_PRODUCTS"])
                hass = SimpleNamespace(data={self.ns["DOMAIN"]: {"delta": self.coordinator}})
                counts = {}
                unique_ids = set()
                for platform in ("sensor", "number", "select", "switch"):
                    load_methods(platform + ".py", self.ns)
                    entities = []
                    await self.ns["async_setup_entry"](
                        hass, SimpleNamespace(entry_id="delta"), entities.extend)
                    counts[platform] = len(entities)
                    for entity in entities:
                        self.assertIs(entity._attr_device_info, self.coordinator.device_info)
                        self.assertNotIn(entity._attr_unique_id, unique_ids)
                        unique_ids.add(entity._attr_unique_id)
                self.assertEqual(counts, {"sensor": 52, "number": 15,
                                          "select": 1, "switch": 6})
                self.assertEqual(len(unique_ids), 74)
                self.assertNotIn("delta-025F", unique_ids)
                self.assertEqual(unique_ids,
                                 {f"delta-{offset:04X}" for offset in OFFSETS - {0x025F}})

    async def test_system_readings_do_not_require_a_stream_master_role(self):
        harness = identity.ProductTests()
        harness.setUp()
        for prefix in ("D631", "D641"):
            coordinator = harness.coordinator(serial=prefix + "000000000001")

            async def read_partition(registers):
                return {r["offset"]: 67 if r["offset"] == 0x020E else 0
                        for r in registers}

            coordinator.link.read_all.side_effect = read_partition
            for _ in coordinator._partitions:
                data = await coordinator._async_update_data()
            self.assertEqual(data[0x020E], 67)
            self.assertIsNone(coordinator._stream_role)
            self.assertFalse(hasattr(coordinator, "_stream_system"))

    async def test_system_controls_write_to_the_local_device_link(self):
        harness = identity.ProductTests()
        harness.setUp()
        for prefix in ("D631", "D641"):
            coordinator = harness.coordinator(serial=prefix + "000000000001")
            coordinator.link.write_value = AsyncMock()
            coordinator.link.read_one.return_value = 1
            coordinator.async_update_listeners = lambda: None
            await coordinator.async_write(0x1618, "UINT16", 1)
            coordinator.link.write_value.assert_awaited_once_with(0x1618, "UINT16", 1, 8)
            self.assertEqual(coordinator.data[0x1618], 1)
            self.assertFalse(hasattr(coordinator, "_stream_system"))

    def test_battery_state_uses_the_confirmed_enum_and_not_statistics(self):
        sensor = self.ns["EcoFlowSensor"](self.coordinator, self.register(0x081F))
        self.assertEqual(sensor._attr_device_class, "enum")
        self.assertIsNone(sensor._attr_state_class)
        self.assertIsNone(sensor._attr_native_unit_of_measurement)
        self.assertEqual(sensor._attr_options, ["0", "1", "2", "3", "4"])
        for value in range(5):
            self.coordinator.data[0x081F] = value
            self.assertEqual(sensor.native_value, str(value))
        self.coordinator.data[0x081F] = 5
        self.assertIsNone(sensor.native_value)

    async def test_all_six_switches_write_one_for_on_and_zero_for_off(self):
        for offset in SWITCH_OFFSETS:
            with self.subTest(offset=hex(offset)):
                switch = self.ns["EcoFlowSwitch"](
                    self.coordinator, self.register(offset), self.ns["SWITCHES"][offset])
                self.coordinator.data[offset] = 1
                self.assertTrue(switch.is_on)
                await switch.async_turn_off()
                self.coordinator.async_write.assert_awaited_with(offset, "UINT16", 0)
                self.coordinator.data[offset] = 0
                self.assertFalse(switch.is_on)
                await switch.async_turn_on()
                self.coordinator.async_write.assert_awaited_with(offset, "UINT16", 1)

    def test_grid_scene_is_a_switch_without_a_duplicate_control(self):
        self.assertNotIn(0x1617, self.ns["SELECTS"])
        self.assertEqual(self.ns["SWITCHES"][0x1617], (1, 0))
        numbers = {r["offset"] for r in self.ns["_writable_numbers"](self.points())}
        self.assertNotIn(0x1617, numbers)
        switch = self.ns["EcoFlowSwitch"](
            self.coordinator, self.register(0x1617), self.ns["SWITCHES"][0x1617])
        self.coordinator.data[0x1617] = 0
        self.assertFalse(switch.is_on)
        self.coordinator.data[0x1617] = 1
        self.assertTrue(switch.is_on)

    def test_remaining_times_are_raw_minute_values(self):
        for offset in (0x2370, 0x2372):
            self.assertEqual(self.register(offset)["unit"], "min")
            sensor = self.ns["EcoFlowSensor"](self.coordinator, self.register(offset))
            self.assertEqual(sensor._attr_native_unit_of_measurement, "min")
            self.assertIsNone(sensor._attr_device_class)
            self.assertIsNone(sensor._attr_state_class)
            self.coordinator.data[offset] = 120
            self.assertEqual(sensor.native_value, 120)

    def test_new_power_sensors_have_measurement_attributes(self):
        for offset in (0x0286, 0x240A, 0x240C, 0x240E):
            reg = self.register(offset)
            self.assertEqual(reg["unit"], "W")
            sensor = self.ns["EcoFlowSensor"](self.coordinator, reg)
            self.assertEqual(sensor._attr_device_class, "power")
            self.assertEqual(sensor._attr_state_class, "measurement")
            self.coordinator.data[offset] = -12.5
            self.assertEqual(sensor.native_value, -12.5)

    def test_all_existing_languages_cover_the_new_names_and_states(self):
        source = json.loads((COMPONENT / "strings.json").read_text(encoding="utf-8"))
        for path in [COMPONENT / "strings.json"] + sorted((COMPONENT / "translations").glob("*.json")):
            doc = json.loads(path.read_text(encoding="utf-8"))
            with self.subTest(language=path.stem):
                self.assertEqual(set(doc["entity"]), set(source["entity"]))
                for platform in source["entity"]:
                    self.assertEqual(set(doc["entity"][platform]), set(source["entity"][platform]))
                states = doc["entity"]["sensor"]["reg_081f"]["state"]
                self.assertEqual(set(states), {"0", "1", "2", "3", "4"})
                self.assertTrue(all(states.values()))
                self.assertNotIn("reg_1617", doc["entity"]["select"])
                self.assertTrue(doc["entity"]["switch"]["reg_1617"]["name"])
                self.assertNotIn("state", doc["entity"]["switch"]["reg_1617"])
        self.assertEqual(source["entity"]["sensor"]["reg_081f"]["state"], {
            "0": "Standby", "1": "Charging", "2": "Discharging",
            "3": "Forced battery charging", "4": "Battery calibration in progress",
        })


if __name__ == "__main__":
    unittest.main()
