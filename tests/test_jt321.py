"""PowerOcean Single Phase (JT321) protocol coverage without changing others."""

import json
import logging
import math
from collections import Counter
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

import test_device_identity as identity
from test_device_identity import COMPONENT, load_codec, load_methods


PRODUCT = "PowerOcean Single Phase"
PRODUCTS = ("PowerOcean", "STREAM 5000", "STREAM AC 5000", "DELTA 3000 Gen4",
            "DELTA 3800 Gen4")
# The 200 offsets in the user-confirmed JT321 protocol table.
OFFSETS = frozenset(int(value, 16) for value in """
0000 0001 0002 0003 000B 000D 000E 0016 0017 0200 0201 0205 0206 0208
020A 020C 020E 020F 0211 0213 0215 0217 0218 0219 021B 021C 021D 021F
0221 0223 0225 0227 0229 022B 022D 022E 0230 0232 0234 0236 0238 023A
023C 023D 023F 0241 0243 0245 0247 0249 024B 024D 024F 0251 0253 0255
0257 0259 025B 025D 025F 0260 0262 0263 0264 0266 0267 0268 0269 0270
0271 0272 0273 0274 0275 0276 0277 0278 0284 02A2 02A4 02A6 02A8 02AA
02AC 02AE 02B0 0800 0801 0802 0803 0804 0805 0806 0807 0808 0809 080A
080B 080C 080D 080E 080F 0810 0811 0812 0813 0814 081F 0820 0821 0822
0823 0824 0825 0826 0827 0828 0829 082A 082B 082C 0840 0850 0860 0870
0872 0880 0882 0890 0892 08A0 08A2 08B0 08B2 08C0 08C2 08D0 08D2 1204
1206 1400 1401 1600 1602 1604 1606 1608 160A 160C 160E 1610 1611 1612
1613 1614 1615 1616 201B 201D 2025 2027 202F 2031 2039 203B 2043 2045
204D 204F 2057 2059 205B 205D 205F 2061 2063 2065 2067 2069 206B 206D
2200 2201 2202 2204 2206 2207 2310 2318 2320 2328 2330 2338 2340 2348
2350 2358 2360 2368
""".split())

SENSOR_KEYS = (
    "0284", "02a2", "02a4", "02a6", "02a8", "02aa", "02ac", "02ae", "02b0",
    "1204", "1206", "201b", "201d", "2025", "2027", "202f", "2031", "2039",
    "203b", "2043", "2045", "204d", "204f", "2057", "2059", "205b", "205d",
    "205f", "2061", "2063", "2065", "2067", "2069", "206b", "206d",
)
NUMBER_KEYS = ("1615", "1616")
SELECT_KEYS = ("none", "battery_point", "meter_point", "inverter_point",
               "grid_port_point", "grid_port_reactive_power_point")


class _CoordinatorEntity:
    def __init__(self, coordinator):
        self.coordinator = coordinator


class _Attributes:
    def __getattr__(self, name):
        return name.lower()


class Jt321Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ns = load_methods("const.py", {})
        load_methods("product_profiles.py", self.ns)
        load_methods("registers_schema.py", self.ns)
        self.ns.update(load_codec())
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
            key="jt321", product=PRODUCT, data={},
            device_info={"identifiers": {("ha_ecoflow_official", "jt321")}},
            async_write=AsyncMock(),
        )

    def points(self, product=PRODUCT):
        result = []
        for reg in self.registers:
            if product not in reg["products"]:
                continue
            override = reg.get("overrides", {}).get(product)
            result.append({**reg, **override} if override else reg)
        return result

    def register(self, offset):
        return next(r for r in self.points() if r["offset"] == offset)

    def test_product_matches_exactly_the_confirmed_protocol(self):
        self.assertEqual(len(OFFSETS), 200)
        self.assertEqual(len(self.registers), 317)
        for product, count in (("PowerOcean", 131), ("STREAM 5000", 92),
                               ("STREAM AC 5000", 92), ("DELTA 3000 Gen4", 75),
                               ("DELTA 3800 Gen4", 75)):
            with self.subTest(product=product):
                self.assertEqual(len(self.points(product)), count)
        points = self.points()
        self.assertEqual(len(points), 200)
        self.assertEqual({r["offset"] for r in points}, OFFSETS)
        self.assertEqual(Counter(r["permission"] for r in points),
                         {"R": 165, "RW": 28, "W": 7})
        self.assertEqual(Counter(r["region"].startswith("S") for r in points),
                         {True: 111, False: 89})
        strings = [r for r in points if r["dtype"] == "STRING"]
        self.assertEqual(len(strings), 20)
        self.assertTrue(all(r["length"] == 8 for r in strings))
        self.assertNotIn(0x1200, OFFSETS)
        self.assertNotIn(0x1202, OFFSETS)
        self.assertNotIn(0x02A0, OFFSETS)
        self.assertNotIn(0x0842, OFFSETS)

    def test_product_key_is_not_added_to_other_products_by_accident(self):
        for offset in OFFSETS:
            reg = next(r for r in self.registers if r["offset"] == offset)
            self.assertIn(PRODUCT, reg["products"])
        for reg in self.registers:
            if PRODUCT in reg["products"]:
                self.assertIn(reg["offset"], OFFSETS)

    def test_sn_prefix_maps_to_single_phase(self):
        for serial in ("J32000000000001", " j32000000000001 ", "J32"):
            with self.subTest(serial=serial):
                self.assertEqual(self.ns["product_from_serial"](serial), PRODUCT)
        self.assertEqual(self.ns["product_from_serial"]("J33000000000001"),
                         "PowerOcean")

    def test_firmware_gate_excludes_v2_points_before_652(self):
        harness = identity.ProductTests()
        harness.setUp()
        harness.coordinator(serial="J32000000000001")
        filters = harness.ns["filter_registers"]
        old = filters(PRODUCT, (6, 49, 91, 23))
        new = filters(PRODUCT, (6, 52, 102, 19))
        self.assertEqual(len(harness.ns["V2_ONLY_OFFSETS"]), 71)
        self.assertEqual(len(old), 129)
        self.assertEqual(len(new), 200)
        self.assertTrue(all(
            reg["offset"] not in harness.ns["V2_ONLY_OFFSETS"]
            for reg in old))
        self.assertEqual(len(filters(PRODUCT, None)), 129)
        self.assertEqual(len(filters(PRODUCT, (6, 52, 0, 0))), 200)
        self.assertEqual(len(filters(PRODUCT, (7, 0, 0, 0))), 200)
        self.assertEqual(len(filters("PowerOcean", (6, 49, 0, 0))), 128)

    def test_firmware_version_change_reschedules_capabilities(self):
        harness = identity.ProductTests()
        harness.setUp()
        coordinator = harness.coordinator(serial="J32000000000001")
        self.assertEqual(len(coordinator.registers), 129)
        coordinator.platforms_loaded = True
        coordinator._apply_firmware_version(0x06346613)  # 6.52.102.19
        self.assertEqual(coordinator.firmware_version, (6, 52, 102, 19))
        self.assertEqual(len(coordinator.registers), 200)
        coordinator.hass.config_entries.async_schedule_reload.assert_called_once_with(
            "keep-this-entry")

    async def test_manual_add_and_mdns_use_the_new_product_name(self):
        serial = "J32000000000001"
        harness = identity.IdentityTests()
        harness.setUp()
        harness.ns["probe_device"].return_value = (True, serial)
        result = await harness.flow(source="user").async_step_user(
            {"host": "192.0.2.1", "port": 502})
        self.assertEqual(result["data"]["product"], PRODUCT)
        self.assertEqual(result["unique_id"], serial)
        for model in (PRODUCT,):
            with self.subTest(model=model):
                flow = harness.flow()
                await flow.async_step_zeroconf(SimpleNamespace(
                    host="192.0.2.1", port=502,
                    properties={"model": model, "serial": serial}))
                result = await flow.async_step_zeroconf_confirm({})
                self.assertEqual(result["data"]["product"], PRODUCT)
                self.assertEqual(result["data"]["serial"], serial)

    async def test_all_points_stay_on_the_physical_device(self):
        load_methods("visibility.py", self.ns)
        self.coordinator.registers = self.points()
        self.coordinator.link = SimpleNamespace(read_one=AsyncMock())
        await self.ns["async_prepare_system_registers"](None, self.coordinator)
        self.coordinator.link.read_one.assert_not_awaited()
        self.assertEqual(len(self.coordinator.registers), 200)
        self.assertNotIn(PRODUCT, self.ns["STREAM_PRODUCTS"])
        hass = SimpleNamespace(data={self.ns["DOMAIN"]: {"jt321": self.coordinator}})
        counts = {}
        unique_ids = set()
        for platform in ("sensor", "number", "select", "switch"):
            load_methods(platform + ".py", self.ns)
            entities = []
            await self.ns["async_setup_entry"](
                hass, SimpleNamespace(entry_id="jt321"), entities.extend)
            counts[platform] = len(entities)
            for entity in entities:
                self.assertIs(entity._attr_device_info,
                              self.coordinator.device_info)
                self.assertNotIn(entity._attr_unique_id, unique_ids)
                unique_ids.add(entity._attr_unique_id)
        self.assertEqual(counts, {"sensor": 165, "number": 27,
                                  "select": 5, "switch": 2})
        self.assertEqual(len(unique_ids), 199)
        self.assertNotIn("jt321-025F", unique_ids)

    async def test_readings_and_writes_use_the_local_link(self):
        harness = identity.ProductTests()
        harness.setUp()
        coordinator = harness.coordinator(
            serial="J32000000000001", firmware=(6, 52, 102, 19))

        async def read_partition(registers):
            return {r["offset"]: 67 if r["offset"] == 0x020E else 0
                    for r in registers}

        coordinator.link.read_all.side_effect = read_partition
        for _ in coordinator._partitions:
            data = await coordinator._async_update_data()
        self.assertEqual(data[0x020E], 67)
        self.assertIsNone(coordinator._stream_role)
        self.assertFalse(hasattr(coordinator, "_stream_system"))
        coordinator.link.write_value = AsyncMock()
        coordinator.link.read_one.return_value = -500
        coordinator.async_update_listeners = lambda: None
        await coordinator.async_write(0x1615, "INT16", -500)
        coordinator.link.write_value.assert_awaited_once_with(
            0x1615, "INT16", -500, 8)
        self.assertEqual(coordinator.data[0x1615], -500)
        self.assertFalse(hasattr(coordinator, "_stream_system"))

    def test_multi_word_registers_use_cdab_on_jt321(self):
        low_first = self.ns["LOW_WORD_FIRST"]
        high_first = self.ns["HIGH_WORD_FIRST"]
        # FLOAT 12.5 = 0x41480000.
        self.assertEqual(
            self.ns["encode_value"]("FLOAT", 12.5, word_order=low_first),
            [0x0000, 0x4148])
        self.assertEqual(
            self.ns["decode_value"]("FLOAT", [0x0000, 0x4148],
                                    word_order=low_first),
            12.5)
        reg = {"offset": 0x0206, "dtype": "FLOAT", "length": 0}
        self.assertEqual(
            self.ns["decode_block"]([reg], [0x0000, 0x4148],
                                    low_first)[0x0206],
            12.5)
        # Battery 1 version 4.1.17.6 = 0x04011106; raw words [0x1106, 0x0401].
        self.assertEqual(
            self.ns["decode_value"]("UINT32", [0x1106, 0x0401],
                                    word_order=low_first),
            0x04011106)
        self.assertEqual(
            self.ns["encode_value"]("UINT32", 0x04011106,
                                    word_order=low_first),
            [0x1106, 0x0401])
        # Battery 2 version 1.1.5.13 = 0x0101050D.
        self.assertEqual(
            self.ns["decode_value"]("UINT32", [0x050D, 0x0101],
                                    word_order=low_first),
            0x0101050D)
        for value in (-100000, 0, 100000):
            with self.subTest(value=value):
                words = self.ns["encode_value"]("INT32", value,
                                                word_order=low_first)
                self.assertEqual(
                    self.ns["decode_value"]("INT32", words,
                                            word_order=low_first),
                    value)
        # Other products keep the existing high-word-first order.
        self.assertEqual(self.ns["encode_value"]("FLOAT", 12.5),
                         [0x4148, 0x0000])
        self.assertEqual(self.ns["decode_value"]("FLOAT", [0x4148, 0x0000]),
                         12.5)
        self.assertEqual(self.ns["encode_value"]("UINT32", 0x12345678),
                         [0x1234, 0x5678])
        self.assertEqual(
            self.ns["encode_value"]("UINT32", 800, word_order=high_first),
            [0x0000, 0x0320])
        self.assertEqual(self.ns["decode_value"]("UINT32", [0x1234, 0x5678]),
                         0x12345678)
        self.assertEqual(high_first, "high_word_first")
        self.assertEqual(low_first, "low_word_first")

    def test_version_sensor_formats_cdab_values(self):
        for offset, value, expected in (
            (0x2057, 0x04011106, "4.1.17.6"),
            (0x2059, 0x0101050D, "1.1.5.13"),
        ):
            with self.subTest(offset=hex(offset)):
                sensor = self.ns["EcoFlowSensor"](
                    self.coordinator, self.register(offset))
                self.coordinator.data[offset] = value
                self.assertEqual(sensor.native_value, expected)

    def test_link_word_order_follows_the_product(self):
        harness = identity.ProductTests()
        harness.setUp()
        harness.coordinator(serial="J32000000000001")
        self.assertEqual(harness.ns["create_link"].call_args.args[3],
                         harness.ns["LOW_WORD_FIRST"])
        harness.coordinator(serial="ES210000000001")
        self.assertEqual(harness.ns["create_link"].call_args.args[3],
                         harness.ns["HIGH_WORD_FIRST"])

    async def test_multi_word_write_reads_back_with_write_order(self):
        harness = identity.ProductTests()
        harness.setUp()
        coordinator = harness.coordinator(
            serial="J32000000000001", firmware=(6, 52, 102, 19))
        coordinator.link.write_value = AsyncMock()
        coordinator.link.read_one = AsyncMock(return_value=800)
        coordinator.async_update_listeners = lambda: None
        await coordinator.async_write(0x1602, "UINT32", 800)
        coordinator.link.write_value.assert_awaited_once_with(
            0x1602, "UINT32", 800, 8)
        coordinator.link.read_one.assert_awaited_once()
        self.assertEqual(
            coordinator.link.read_one.await_args.kwargs["word_order"],
            harness.ns["HIGH_WORD_FIRST"])
        self.assertEqual(coordinator.data[0x1602], 800)

    def test_battery_control_mode_is_read_only_on_jt321(self):
        reg = self.register(0x0263)
        self.assertEqual(reg["permission"], "R")
        # PowerOcean keeps the writable select for the same offset.
        self.assertIn(0x0263, self.ns["SELECTS"])
        sensor = self.ns["EcoFlowSensor"](self.coordinator, reg)
        self.assertEqual(sensor._attr_device_class, "enum")
        self.assertEqual(sensor._attr_options, ["0", "1"])
        self.assertIsNone(sensor._attr_native_unit_of_measurement)
        self.assertIsNone(sensor._attr_state_class)
        self.coordinator.data[0x0263] = 1
        self.assertEqual(sensor.native_value, "1")

    def test_version_energy_and_measurement_semantics(self):
        sensor = self.ns["EcoFlowSensor"](self.coordinator,
                                           self.register(0x0284))
        self.assertEqual(sensor._attr_device_class, "power")
        self.assertEqual(sensor._attr_state_class, "measurement")
        for offset in (0x1204, 0x1206):
            with self.subTest(offset=hex(offset)):
                reg = self.register(offset)
                self.assertEqual(reg["unit"], "WH")
                sensor = self.ns["EcoFlowSensor"](self.coordinator, reg)
                self.assertEqual(sensor._attr_device_class, "energy")
                self.assertEqual(sensor._attr_native_unit_of_measurement,
                                 "watt_hour")
                self.assertEqual(sensor._attr_state_class, "total_increasing")
                self.coordinator.data[offset] = 549616.0
                self.assertEqual(sensor.native_value, 549616.0)
        for offset in (0x02A2, 0x02A4, 0x02A6, 0x02A8,
                       0x02AA, 0x02AC, 0x02AE, 0x02B0):
            with self.subTest(offset=hex(offset)):
                sensor = self.ns["EcoFlowSensor"](self.coordinator,
                                                   self.register(offset))
                self.assertIsNone(sensor._attr_state_class)
        sensor = self.ns["EcoFlowSensor"](self.coordinator,
                                           self.register(0x201B))
        self.coordinator.data[0x201B] = 0x0627490C
        self.assertEqual(sensor.native_value, "6.39.73.12")

    def test_new_numbers_use_dtype_bounds(self):
        for offset, low, high in ((0x1615, -32768, 32767),
                                  (0x1616, 0, 65535)):
            with self.subTest(offset=hex(offset)):
                number = self.ns["EcoFlowNumber"](self.coordinator,
                                                   self.register(offset))
                self.assertEqual(number._attr_native_min_value, low)
                self.assertEqual(number._attr_native_max_value, high)
                self.assertEqual(number._attr_native_step, 1)
                self.assertEqual(number._attr_mode, "box")

    async def test_new_numbers_write_signed_and_reject_overflow(self):
        signed = self.ns["EcoFlowNumber"](self.coordinator,
                                           self.register(0x1615))
        await signed.async_set_native_value(-100)
        self.coordinator.async_write.assert_awaited_with(
            0x1615, "INT16", -100, 0)
        unsigned = self.ns["EcoFlowNumber"](self.coordinator,
                                             self.register(0x1616))
        for value in (65536, -1, 0.5, float("nan"), float("inf")):
            with self.subTest(value=value), self.assertRaises(ValueError):
                await unsigned.async_set_native_value(value)
        await unsigned.async_set_native_value(65535)
        self.coordinator.async_write.assert_awaited_with(
            0x1616, "UINT16", 65535, 0)

    async def test_control_point_has_six_options(self):
        self.coordinator.registers = self.points()
        entity = self.ns["EcoFlowSelect"](
            self.coordinator, self.register(0x1610),
            self.ns["SELECTS"][0x1610])
        self.assertEqual(entity._attr_options, list(SELECT_KEYS))
        self.coordinator.data = {0x1610: 5}
        self.assertEqual(entity.current_option,
                         "grid_port_reactive_power_point")
        await entity.async_select_option("grid_port_reactive_power_point")
        self.coordinator.async_write.assert_awaited_with(
            0x1610, "UINT16", 5)

    async def test_control_point_hides_reactive_option_without_1615(self):
        for product in ("STREAM 5000", "STREAM AC 5000", "DELTA 3000 Gen4",
                        "DELTA 3800 Gen4"):
            with self.subTest(product=product):
                self.coordinator.registers = self.points(product)
                entity = self.ns["EcoFlowSelect"](
                    self.coordinator, self.register(0x1610),
                    self.ns["SELECTS"][0x1610])
                self.assertEqual(entity._attr_options, list(SELECT_KEYS[:-1]))
                self.coordinator.data = {0x1610: 5}
                self.assertIsNone(entity.current_option)
                with self.assertRaises(ValueError):
                    await entity.async_select_option(
                        "grid_port_reactive_power_point")

    def test_all_languages_cover_the_new_names_and_state(self):
        source = json.loads((COMPONENT / "strings.json").read_text(
            encoding="utf-8"))
        for path in [COMPONENT / "strings.json",
                     *sorted((COMPONENT / "translations").glob("*.json"))]:
            doc = json.loads(path.read_text(encoding="utf-8"))
            with self.subTest(language=path.stem):
                self.assertEqual(set(doc["entity"]), set(source["entity"]))
                for platform in source["entity"]:
                    self.assertEqual(set(doc["entity"][platform]),
                                     set(source["entity"][platform]))
                for hex_key in SENSOR_KEYS:
                    self.assertTrue(
                        doc["entity"]["sensor"][f"reg_{hex_key}"]["name"].strip())
                for hex_key in NUMBER_KEYS:
                    self.assertTrue(
                        doc["entity"]["number"][f"reg_{hex_key}"]["name"].strip())
                state = doc["entity"]["select"]["reg_1610"]["state"]
                self.assertLessEqual(set(SELECT_KEYS), set(state))
                self.assertTrue(all(state.values()))
        self.assertEqual(
            source["entity"]["sensor"]["reg_0284"]["name"],
            "S2. Third-party inverter PV active power")
        self.assertEqual(
            source["entity"]["number"]["reg_1615"]["name"],
            "S3. Grid port target reactive power")
        self.assertEqual(
            source["entity"]["select"]["reg_1610"]["state"]
            ["grid_port_reactive_power_point"],
            "Grid port reactive power control")
        self.assertEqual(
            source["entity"]["sensor"]["reg_0263"]["state"],
            {"0": "Remote", "1": "Local"})


if __name__ == "__main__":
    unittest.main()