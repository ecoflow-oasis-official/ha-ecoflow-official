"""Reconfigure changes a device's connection; options change polling."""

import ast
import logging
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock

import test_device_identity as identity
from test_device_identity import COMPONENT, load_methods


class ReconfigureTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.harness = identity.IdentityTests()
        self.harness.setUp()
        self.ns = self.harness.ns
        self.probe = self.ns["probe_device"]

    def flow(self, entry, others=()):
        flow = self.harness.flow([entry, *others], source="reconfigure")
        flow._get_reconfigure_entry = lambda: entry
        flow.async_abort = lambda reason: {"type": "abort", "reason": reason}
        flow.async_update_reload_and_abort = lambda target, **kw: {
            "type": "abort", "reason": "reconfigure_successful", "entry": target, **kw}
        return flow

    async def test_form_is_prefilled_from_entry(self):
        entry = identity.entry(unique_id="SN1234", serial="SN1234")
        result = await self.flow(entry).async_step_reconfigure()
        self.assertEqual(result["type"], "form")
        self.assertEqual(result["step_id"], "reconfigure")
        self.probe.assert_not_awaited()

    async def test_same_device_at_new_address_updates_and_reloads(self):
        entry = identity.entry(unique_id="SN1234", serial="SN1234")
        result = await self.flow(entry).async_step_reconfigure(
            {"host": "192.0.2.9", "port": 502, "unit_id": 1})
        self.assertEqual(result["reason"], "reconfigure_successful")
        self.assertEqual(result["unique_id"], "SN1234")
        self.assertEqual(result["data_updates"],
                         {"host": "192.0.2.9", "port": 502, "unit_id": 1, "serial": "SN1234"})
        self.assertEqual(self.probe.await_args.args[1]["host"], "192.0.2.9")

    async def test_different_device_at_new_address_is_refused(self):
        entry = identity.entry(unique_id="OTHER", serial="OTHER")
        result = await self.flow(entry).async_step_reconfigure(
            {"host": "192.0.2.9", "port": 502})
        self.assertEqual(result, {"type": "abort", "reason": "wrong_device"})

    async def test_serial_owned_by_another_entry_is_refused(self):
        entry = identity.entry(unique_id="legacy")
        other = identity.entry(unique_id="SN1234", serial="SN1234")
        other.entry_id = "other-entry"
        result = await self.flow(entry, [other]).async_step_reconfigure(
            {"host": "192.0.2.9", "port": 502})
        self.assertEqual(result["reason"], "already_configured")

    async def test_unreachable_address_keeps_form_with_error(self):
        self.probe.return_value = (False, None)
        entry = identity.entry(unique_id="SN1234", serial="SN1234")
        result = await self.flow(entry).async_step_reconfigure(
            {"host": "192.0.2.9", "port": 502})
        self.assertEqual(result["type"], "form")
        self.assertEqual(result["errors"], {"base": "cannot_connect"})

    async def test_endpoint_id_without_serial_follows_new_endpoint(self):
        self.probe.return_value = (True, None)
        entry = identity.entry(unique_id="192.0.2.1:502")
        result = await self.flow(entry).async_step_reconfigure(
            {"host": "192.0.2.9", "port": 1502})
        self.assertEqual(result["unique_id"], "192.0.2.9:1502")
        self.assertNotIn("serial", result["data_updates"])

    async def test_stream_system_is_not_reconfigurable(self):
        entry = SimpleNamespace(data={"stream_system": True, "system_id": "default"})
        result = await self.flow(entry).async_step_reconfigure()
        self.assertEqual(result["reason"], "system_group_read_only")


class OptionsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        harness = identity.IdentityTests()
        harness.setUp()
        self.ns = harness.ns
        self.ns["vol"] = SimpleNamespace(
            Schema=lambda value: value, Required=lambda key, **kw: key,
            Optional=lambda key, **kw: key, All=lambda *validators: validators,
            Coerce=lambda kind: kind, Range=lambda **bounds: bounds)
        handler = self.ns["EcoFlowModbusFlowHandler"]
        self.supports = handler.async_supports_options_flow
        self.options_flow = handler.async_get_options_flow

    def flow(self, data=None, options=None):
        flow = self.options_flow(None)
        flow.config_entry = SimpleNamespace(data=data or {}, options=options or {})
        flow.async_show_form = lambda **kw: {"type": "form", **kw}
        flow.async_create_entry = lambda **kw: {"type": "create_entry", **kw}
        return flow

    def test_only_devices_have_options(self):
        self.assertTrue(self.supports(SimpleNamespace(data={"host": "192.0.2.1"})))
        self.assertFalse(self.supports(SimpleNamespace(data={"stream_system": True})))

    async def test_saved_option_wins_over_setup_value(self):
        flow = self.flow({"scan_interval": 5}, {"scan_interval": 30})
        result = await flow.async_step_init()
        self.assertEqual(result["step_id"], "init")
        self.assertEqual(flow.config_entry.options["scan_interval"], 30)

    async def test_submit_stores_options(self):
        result = await self.flow({"scan_interval": 5}).async_step_init({"scan_interval": 10})
        self.assertEqual(result, {"type": "create_entry", "data": {"scan_interval": 10}})


class OptionsReloadTests(unittest.IsolatedAsyncioTestCase):
    """The entry reloads on an options change, not on its own data updates."""

    async def asyncSetUp(self):
        ns = load_methods("const.py", {"logging": logging})
        load_methods("visibility.py", ns)
        self.coordinator = SimpleNamespace(
            product="PowerOcean", registers=[], async_close=AsyncMock(),
            async_add_listener=Mock(), platforms_loaded=False)
        for method in ("async_config_entry_first_refresh", "async_start_connection_monitor",
                       "async_start_heartbeat", "async_refresh_device_display"):
            setattr(self.coordinator, method, AsyncMock())
        self.created_with = None

        def coordinator(hass, conf, key, entry):
            self.created_with = conf
            return self.coordinator

        ns.update(
            logging=logging, HomeAssistant=object, CONF_HOST="host", EcoFlowModbusCoordinator=coordinator,
            _migrate_error_code_entity=Mock(),
            er=SimpleNamespace(async_get=lambda hass: SimpleNamespace(entities={})),
        )
        tree = ast.parse((COMPONENT / "__init__.py").read_text(encoding="utf-8"))
        tree.body = [n for n in tree.body if isinstance(n, ast.AsyncFunctionDef)
                     and n.name == "async_setup_entry"]
        exec(compile(tree, "__init__.py", "exec"), ns)
        self.listeners = []
        self.entry = SimpleNamespace(
            entry_id="device", title="ha EcoFlow official (192.0.2.1)",
            data={"host": "192.0.2.1", "scan_interval": 5}, options={"scan_interval": 20},
            async_on_unload=Mock(),
            add_update_listener=lambda listener: self.listeners.append(listener) or listener,
        )
        self.hass = SimpleNamespace(data={}, config_entries=SimpleNamespace(
            async_update_entry=Mock(), async_forward_entry_setups=AsyncMock(),
            async_reload=AsyncMock()))
        self.assertTrue(await ns["async_setup_entry"](self.hass, self.entry))

    async def test_options_override_setup_data(self):
        self.assertEqual(self.created_with["scan_interval"], 20)
        self.assertEqual(self.created_with["host"], "192.0.2.1")

    async def test_data_update_does_not_reload(self):
        self.entry.data = {**self.entry.data, "serial": "SN1234"}
        await self.listeners[0](self.hass, self.entry)
        self.hass.config_entries.async_reload.assert_not_awaited()

    async def test_options_change_reloads(self):
        self.entry.options = {"scan_interval": 60}
        await self.listeners[0](self.hass, self.entry)
        self.hass.config_entries.async_reload.assert_awaited_once_with("device")


if __name__ == "__main__":
    unittest.main()
