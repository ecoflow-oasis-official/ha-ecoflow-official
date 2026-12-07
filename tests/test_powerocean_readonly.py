"""PowerOcean read-only points, unsupported points and big-endian writes."""

from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

import test_device_identity as identity


class _CoordinatorEntity:
    def __init__(self, coordinator):
        self.coordinator = coordinator


class _Attributes:
    def __getattr__(self, name):
        return name.lower()


class ReadOnlyPointTests(identity.ProductTests):
    def test_battery_control_mode_is_read_only_on_both_families(self):
        for serial, product in (("JT3000000000001", "PowerOcean"),
                                ("J32000000000001", "PowerOcean Single Phase")):
            with self.subTest(product=product):
                coordinator = self.coordinator(serial=serial, product=product)
                point = next(
                    r for r in coordinator.registers if r["offset"] == 0x0263)
                self.assertEqual(point["permission"], "R")

    def test_powerocean_drops_unsupported_points(self):
        coordinator = self.coordinator(serial="JT3000000000001",
                                       product="PowerOcean")
        offsets = {r["offset"] for r in coordinator.registers}
        for offset in (0x022D, 0x1200, 0x1202):
            self.assertNotIn(offset, offsets)

    async def test_read_only_mode_creates_no_select_entity(self):
        namespace = identity.load_methods("const.py", {})
        namespace.update(
            SelectEntity=object,
            CoordinatorEntity=_CoordinatorEntity,
        )
        identity.load_methods("select.py", namespace)
        coordinator = SimpleNamespace(
            key="device",
            data={},
            device_info={},
            registers=[
                {"offset": 0x0263, "dtype": "UINT16", "permission": "R"},
                {"offset": 0x0218, "dtype": "UINT16", "permission": "RW"},
            ],
        )
        hass = SimpleNamespace(
            data={namespace["DOMAIN"]: {"entry": coordinator}})
        entities = []
        await namespace["async_setup_entry"](
            hass, SimpleNamespace(entry_id="entry"), entities.extend)
        self.assertEqual([e._reg["offset"] for e in entities], [0x0218])

    def test_battery_control_mode_sensor_is_enum_with_labels(self):
        namespace = identity.load_methods("const.py", {})
        namespace.update(
            logging=__import__("logging"), math=__import__("math"),
            CoordinatorEntity=_CoordinatorEntity,
            SensorEntity=object,
            SensorDeviceClass=_Attributes(), SensorStateClass=_Attributes(),
            PERCENTAGE="%",
            **{name: _Attributes() for name in (
                "UnitOfElectricCurrent", "UnitOfElectricPotential", "UnitOfEnergy",
                "UnitOfFrequency", "UnitOfPower", "UnitOfTemperature")},
        )
        identity.load_methods("sensor.py", namespace)
        coordinator = SimpleNamespace(key="device", data={0x0263: 0},
                                      device_info={})
        point = {"offset": 0x0263, "name": "Battery control mode",
                 "dtype": "UINT16", "unit": "/", "permission": "R",
                 "products": ["PowerOcean"], "length": 0}
        sensor = namespace["EcoFlowSensor"](coordinator, point)
        self.assertEqual(sensor._attr_device_class, "enum")
        self.assertEqual(sensor._attr_options, ["0", "1"])
        self.assertEqual(sensor.native_value, "0")
        coordinator.data[0x0263] = 1
        self.assertEqual(sensor.native_value, "1")

    async def test_writes_are_big_endian_for_powerocean(self):
        coordinator = self.coordinator(serial="JT3000000000001",
                                       product="PowerOcean")
        coordinator.link.write_value = AsyncMock()
        coordinator.link.read_one = AsyncMock(return_value=1000)
        coordinator.async_update_listeners = lambda: None
        await coordinator.async_write(0x021F, "INT32", 1000)
        coordinator.link.write_value.assert_awaited_once_with(
            0x021F, "INT32", 1000, 8)


if __name__ == "__main__":
    unittest.main()