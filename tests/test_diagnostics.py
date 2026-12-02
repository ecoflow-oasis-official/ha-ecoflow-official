"""Diagnostics redact identity and report device and system runtime state."""

import re
from types import SimpleNamespace
import unittest

from test_device_identity import load_methods


def redact(data, keys):
    return {key: ("**REDACTED**" if key in keys else value) for key, value in data.items()}


REGISTERS = [
    {"offset": 0x0003, "name": "Device serial number (SN)"},
    {"offset": 0x1004, "name": "System group ID"},
    {"offset": 0x1787, "name": "Battery 1 SN"},
    {"offset": 0x020E, "name": "System SOC"},
]


class DiagnosticsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ns = load_methods("const.py", {})
        self.ns.update(async_redact_data=redact, re=re)
        load_methods("diagnostics.py", self.ns)
        self.diagnostics = self.ns["async_get_config_entry_diagnostics"]
        self.hass = SimpleNamespace(data={self.ns["DOMAIN"]: {}})

    def entry(self, entry_id="device", **data):
        return SimpleNamespace(
            entry_id=entry_id, source="zeroconf", version=1, options={},
            title="ha EcoFlow official (192.0.2.10)",
            data={"host": "192.0.2.10", "port": 502, "serial": "ES21ABC", **data},
        )

    def device(self):
        cache = {0x0003: "ES21ABC", 0x1004: 70000, 0x1787: "BATT1", 0x020E: 55, 0x000B: 0x01010715}
        return SimpleNamespace(
            product="STREAM 5000", conf={"scan_interval": 5}, registers=REGISTERS,
            _data_cache=cache, _poll_registers=REGISTERS, _partitions=[[1], [2]],
            _stream_role=1, _stream_group_id=70000, _reconnecting=False,
            last_update_success=True,
            link=SimpleNamespace(last_response=self.ns["monotonic"](),
                                 _single_read_blocks={(0x0800, 13)}),
            serial_number=lambda: "ES21ABC",
            _firmware_version=lambda data: "1.1.7.21",
        )

    async def test_device_entry_redacts_identity(self):
        entry = self.entry()
        self.hass.data[self.ns["DOMAIN"]][entry.entry_id] = self.device()
        result = await self.diagnostics(self.hass, entry)
        text = repr(result)
        for secret in ("192.0.2.10", "ES21ABC", "70000", "BATT1"):
            self.assertNotIn(secret, text)
        self.assertEqual(result["entry"]["data"]["port"], 502)
        self.assertEqual(result["registers"]["0x020E"], {"name": "System SOC", "value": 55})
        self.assertEqual(result["registers"]["0x0003"]["value"], "**REDACTED**")

    async def test_device_entry_reports_runtime_state(self):
        entry = self.entry()
        self.hass.data[self.ns["DOMAIN"]][entry.entry_id] = self.device()
        device = (await self.diagnostics(self.hass, entry))["device"]
        self.assertEqual(device["product"], "STREAM 5000")
        self.assertEqual(device["firmware"], "1.1.7.21")
        self.assertEqual(device["stream_role"], 1)
        self.assertTrue(device["serial_known"])
        self.assertTrue(device["stream_group_known"])
        self.assertEqual(device["partitions"], 2)
        self.assertEqual(device["single_read_blocks"], ["0x0800+13"])
        self.assertLess(device["seconds_since_response"], 5)

    async def test_bundled_client_rejected_blocks_are_reported(self):
        entry = self.entry()
        coordinator = self.device()
        coordinator.link = SimpleNamespace(
            last_response=None, _client=SimpleNamespace(_single_read_blocks={(0x2300, 12)}))
        self.hass.data[self.ns["DOMAIN"]][entry.entry_id] = coordinator
        device = (await self.diagnostics(self.hass, entry))["device"]
        self.assertEqual(device["single_read_blocks"], ["0x2300+12"])
        self.assertIsNone(device["seconds_since_response"])

    async def test_system_entry_reports_members_without_group_id(self):
        entry = self.entry("virtual", stream_system=True, system_id="70000",
                           device_group_id=70000)
        self.hass.data[self.ns["DOMAIN"]][entry.entry_id] = SimpleNamespace(
            number=1, members={"a": 1, "b": 2}, active_master=object(),
            last_update_success=True, _entry_platforms_loaded=True,
            registers=REGISTERS, data={0x020E: 61},
        )
        result = await self.diagnostics(self.hass, entry)
        self.assertNotIn("70000", repr(result))
        self.assertEqual(result["system"]["members"], 2)
        self.assertTrue(result["system"]["has_active_master"])
        self.assertEqual(result["registers"]["0x020E"]["value"], 61)

    async def test_coordinator_in_runtime_data_is_found(self):
        entry = self.entry()
        entry.runtime_data = self.device()
        result = await self.diagnostics(self.hass, entry)
        self.assertEqual(result["device"]["product"], "STREAM 5000")

    async def test_unloaded_entry_still_downloads(self):
        result = await self.diagnostics(self.hass, self.entry())
        self.assertEqual(result["state"], "not_loaded")
        self.assertEqual(result["entry"]["title"], "**REDACTED**")


if __name__ == "__main__":
    unittest.main()
