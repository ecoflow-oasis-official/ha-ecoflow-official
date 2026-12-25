"""Virtual system identity, master failover, controls and registry migration."""

from enum import Enum
import ast
import asyncio
import logging
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock

import test_device_identity as identity
from test_device_identity import load_methods
from test_device_identity import COMPONENT


class FakeCoordinator:
    def __init__(self, hass, *args, **kwargs):
        self.hass = hass
        self.data = {}
        self.last_update_success = True
        self.listeners = []

    def async_set_updated_data(self, data):
        self.data = data
        self.last_update_success = True
        for listener in list(self.listeners):
            listener()

    def async_set_update_error(self, error):
        self.last_update_success = False
        for listener in list(self.listeners):
            listener()

    def async_add_listener(self, listener):
        self.listeners.append(listener)
        return lambda: self.listeners.remove(listener)


class Hider(Enum):
    INTEGRATION = "integration"
    USER = "user"


class StreamSystemTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.entries = []
        self.entities = {}
        self.registry = SimpleNamespace(entities=self.entities,
                                        async_get_entity_id=self.find_entity,
                                        async_update_entity=self.update_entity,
                                        async_remove=lambda key: self.entities.pop(key))
        self.devices = SimpleNamespace(async_update_device=Mock(), async_get_or_create=Mock(
            return_value=SimpleNamespace(id="stable-system-device")))
        self.hass = SimpleNamespace(data={}, config_entries=SimpleNamespace(
            async_entries=lambda domain: self.entries,
            async_forward_entry_setups=AsyncMock(), flow=SimpleNamespace(async_init=AsyncMock())))
        self.tasks = []
        def create_task(coro):
            task = asyncio.create_task(coro)
            self.tasks.append(task)
            return task
        self.hass.async_create_task = create_task
        self.hass.config_entries.async_update_entry = lambda e, **kw: [
            setattr(e, key, value) for key, value in kw.items()]
        self.hass.config_entries.async_reload = AsyncMock()
        self.hass.config_entries.async_remove = AsyncMock()
        ns = load_methods("const.py", {})
        load_methods("system_naming.py", ns)
        load_methods("registers_schema.py", ns)
        ns.update(logging=logging, DataUpdateCoordinator=FakeCoordinator,
                  config_entries=SimpleNamespace(SOURCE_INTEGRATION_DISCOVERY="integration_discovery"),
                  dr=SimpleNamespace(DeviceInfo=dict, async_get=lambda hass: self.devices),
                  er=SimpleNamespace(async_get=lambda hass: self.registry, RegistryEntryHider=Hider))
        self.ns = load_methods("system.py", ns)
        self.system = self.ns["get_system"](self.hass, "default")

    async def asyncTearDown(self):
        if self.tasks:
            await asyncio.gather(*self.tasks)

    def find_entity(self, domain, platform, unique_id):
        return next((e.entity_id for e in self.entities.values()
                     if (e.domain, e.platform, e.unique_id) == (domain, platform, unique_id)), None)

    def update_entity(self, key, **changes):
        entity = self.entities[key]
        if "new_entity_id" in changes:
            new_id = changes.pop("new_entity_id")
            self.entities.pop(key)
            self.entities[new_id] = entity
            entity.entity_id = new_id
        for attr, value in changes.items():
            setattr(entity, "unique_id" if attr == "new_unique_id" else attr, value)

    def member(self, key, role, values=None):
        member = FakeCoordinator(self.hass)
        member.key = key
        member.entry = SimpleNamespace(entry_id=key, data={"product": "STREAM 5000", "system_id_assigned": True})
        self.entries.append(member.entry)
        member.data = {0x1001: role}
        member._stream_role = role
        member._stream_system_values = values or {}
        member._reconnecting = False
        member.async_write = AsyncMock()
        self.system.async_attach(member)
        return member

    def role(self, member, role, values=None):
        member.data = {0x1001: role}
        member._stream_role = role
        member._stream_system_values = values or {}
        for listener in list(member.listeners):
            listener()

    def old_entity(self, entry, offset, hidden=None, domain="sensor"):
        entity = SimpleNamespace(
            entity_id=f"{domain}.{entry}_{offset}", domain=domain,
            platform=self.ns["DOMAIN"], config_entry_id=entry,
            unique_id=f"{entry}-{offset:04X}", hidden_by=hidden,
            device_id=f"physical-{entry}", name="My custom name", options={"precision": 1})
        self.entities[entity.entity_id] = entity
        return entity

    def virtual_entry(self):
        entry = SimpleNamespace(entry_id="virtual", data={"stream_system": True, "system_id": "default"})
        self.entries.append(entry)
        self.system.entry = entry
        self.system._entry_platforms_loaded = True
        return entry

    async def test_switching_master_preserves_system_identity_and_drops_old_cache(self):
        first = self.member("a", 1, {0x020E: 90, 0x0208: 100})
        second = self.member("b", 0)
        key, info = self.system.key, self.system.device_info
        self.assertEqual(info["name"], "EcoFLow STREAM System")
        self.assertNotIn("serial_number", info)
        self.role(first, 0)
        self.assertFalse(self.system.last_update_success)
        self.role(second, 1, {0x020E: 40})
        self.assertIs(self.system.active_master, second)
        self.assertEqual(self.system.data, {0x020E: 40})
        self.assertEqual(self.system.key, key)
        self.assertIs(self.system.device_info, info)

    async def test_slave_only_does_not_discover_or_create_virtual_device(self):
        self.member("slave-a", 0)
        self.member("slave-b", 0)
        self.system.async_update_source()
        self.assertEqual(self.tasks, [])
        self.hass.config_entries.flow.async_init.assert_not_awaited()
        self.devices.async_get_or_create.assert_not_called()
        self.assertIsNone(self.system.entry)

    async def test_slave_becoming_master_creates_system_once(self):
        member = self.member("a", 0)
        self.role(member, 1, {0x020E: 50})
        self.system.async_update_source()
        await asyncio.gather(*self.tasks)
        self.system.async_update_source()
        self.hass.config_entries.flow.async_init.assert_awaited_once()
        self.assertEqual(self.system.data[0x020E], 50)

    async def test_master_demoted_before_discovery_task_does_not_create_system(self):
        member = self.member("a", 1)
        self.role(member, 0)
        await asyncio.gather(*self.tasks)
        self.hass.config_entries.flow.async_init.assert_not_awaited()

    async def test_upgrade_removes_legacy_slave_only_entry_and_its_entities(self):
        self.member("slave", 0)
        entry = self.virtual_entry()
        old = self.old_entity(entry.entry_id, 0x020E)
        async def remove(entry_id):
            self.entries.remove(entry)
            self.entities.pop(old.entity_id)
            self.hass.data[self.ns["DOMAIN"]].pop(entry_id, None)
            self.system.entry = None
        self.hass.config_entries.async_remove.side_effect = remove
        await self.ns["async_setup_system_entry"](self.hass, entry)
        await asyncio.gather(*self.tasks)
        self.hass.config_entries.async_remove.assert_awaited_once_with(entry.entry_id)
        self.hass.config_entries.async_forward_entry_setups.assert_not_awaited()
        self.devices.async_get_or_create.assert_not_called()
        self.assertNotIn(old.entity_id, self.entities)

    async def test_upgrade_waits_for_unknown_members_before_cleanup(self):
        self.member("slave", 0)
        unknown = self.member("unknown", None)
        entry = self.virtual_entry()
        await self.ns["async_setup_system_entry"](self.hass, entry)
        self.assertEqual(self.tasks, [])
        self.role(unknown, 1)
        await asyncio.gather(*self.tasks)
        self.hass.config_entries.async_remove.assert_not_awaited()
        self.hass.config_entries.async_reload.assert_awaited_once_with(entry.entry_id)
        self.assertTrue(entry.data["master_seen"])

    async def test_previously_confirmed_system_survives_election_gap(self):
        member = self.member("a", 1)
        entry = self.virtual_entry()
        await self.ns["async_setup_system_entry"](self.hass, entry)
        await asyncio.gather(*self.tasks)
        self.role(member, 0)
        await asyncio.gather(*self.tasks)
        self.assertTrue(entry.data["master_seen"])
        self.assertFalse(self.system.last_update_success)
        self.hass.config_entries.async_remove.assert_not_awaited()

    async def test_controls_route_to_current_master_and_reject_no_master(self):
        first = self.member("a", 1)
        second = self.member("b", 0)
        await self.system.async_write(0x2200, "UINT16", 20)
        first.async_write.assert_awaited_once_with(0x2200, "UINT16", 20, 8)
        self.role(first, 0)
        self.role(second, 1)
        await self.system.async_write(0x2200, "UINT16", 30)
        second.async_write.assert_awaited_once_with(0x2200, "UINT16", 30, 8)
        self.role(second, 0)
        with self.assertRaisesRegex(RuntimeError, "No online"):
            await self.system.async_write(0x2200, "UINT16", 40)
        self.assertEqual(second.async_write.await_count, 1)

    async def test_stream_numbers_exclude_unsupported_inverter_power_limits(self):
        removed = {0x1608, 0x160A}
        retained = set(range(0x1600, 0x1610, 2)) - removed
        for product in self.ns["STREAM_PRODUCTS"]:
            with self.subTest(product=product):
                offsets = {r["offset"] for r in self.ns["REGISTERS"]
                           if product in r.get("products", [])}
                self.assertTrue(removed.isdisjoint(offsets))
                self.assertTrue(retained <= offsets)
        offsets = {r["offset"] for r in self.system.registers}
        self.assertTrue(removed.isdisjoint(offsets))
        self.assertTrue(retained <= offsets)

        entry = self.virtual_entry()
        self.hass.data[self.ns["DOMAIN"]][entry.entry_id] = self.system
        tree = ast.parse((COMPONENT / "number.py").read_text(encoding="utf-8"))
        tree.body = [node for node in tree.body if
                     (isinstance(node, ast.AsyncFunctionDef) and node.name == "async_setup_entry")
                     or (isinstance(node, ast.FunctionDef)
                         and node.name in ("_is_special", "_writable_numbers"))]
        ns = dict(self.ns, EcoFlowNumber=lambda coordinator, point: point)
        exec(compile(tree, "number.py", "exec"), ns)
        added = Mock()
        await ns["async_setup_entry"](self.hass, entry, added)
        offsets = {r["offset"] for r in added.call_args.args[0]}
        self.assertTrue(removed.isdisjoint(offsets))
        self.assertTrue(retained <= offsets)

    async def test_system_rejects_unsupported_inverter_limits_before_forwarding(self):
        master = self.member("master", 1)
        for offset in (0x1608, 0x160A):
            with self.subTest(offset=hex(offset)):
                with self.assertRaisesRegex(RuntimeError, "Not a STREAM system register"):
                    await self.system.async_write(offset, "UINT32", 100)
                master.async_write.assert_not_awaited()
        await self.system.async_write(0x160C, "UINT32", 100)
        master.async_write.assert_awaited_once_with(0x160C, "UINT32", 100, 8)

    async def test_offline_and_reconnecting_masters_are_not_sources(self):
        first = self.member("a", 1, {0x020E: 90})
        second = self.member("b", 1, {0x020E: 40})
        first.last_update_success = False
        self.system.async_update_source()
        self.assertIs(self.system.active_master, second)
        second._reconnecting = True
        self.system.async_update_source()
        self.assertFalse(self.system.last_update_success)
        self.assertEqual(self.system.data, {})

    async def test_election_overlap_is_stable_and_detach_selects_other_master(self):
        first = self.member("b", 1)
        second = self.member("a", 1)
        self.assertIs(self.system.active_master, first)
        self.system.async_detach(first.key)
        self.assertIs(self.system.active_master, second)
        self.assertEqual(first.listeners, [])
        self.system.async_detach(second.key)
        self.assertFalse(self.system.last_update_success)
        self.assertEqual(self.system.members, {})

    async def test_repeated_data_refresh_and_multiple_groups(self):
        first = self.member("a", 1, {0x020E: 90})
        listener = Mock()
        self.system.async_add_listener(listener)
        first._stream_system_values = {0x020E: 91}
        for callback in first.listeners:
            callback()
        self.assertEqual(self.system.data[0x020E], 91)
        listener.assert_called_once()
        other = self.ns["get_system"](self.hass, "second-installation")
        self.assertNotEqual(other.key, self.system.key)
        self.assertFalse(other.last_update_success)
        self.assertEqual(other.members, {})

    async def test_registry_migration_preserves_entity_ids_history_and_user_settings(self):
        self.member("master", 1)
        self.member("slave", 0)
        chosen = self.old_entity("master", 0x020E, Hider.INTEGRATION)
        identity, options = chosen.entity_id, chosen.options
        duplicate = self.old_entity("slave", 0x020E)
        control = self.old_entity("master", 0x2200, Hider.USER, "number")
        device = self.old_entity("master", 0x2202)
        foreign_entry = SimpleNamespace(entry_id="foreign", data={"product": "STREAM 5000", "system_id": "other"})
        self.entries.append(foreign_entry)
        foreign = self.old_entity("foreign", 0x020E)
        self.virtual_entry()
        self.ns["async_migrate_system_entities"](self.hass, self.system)
        self.assertEqual(chosen.entity_id, identity)
        self.assertEqual(chosen.unique_id, f"{self.system.key}-020E")
        self.assertEqual(chosen.config_entry_id, "virtual")
        self.assertEqual(chosen.device_id, "stable-system-device")
        self.assertEqual(chosen.name, "My custom name")
        self.assertIs(chosen.options, options)
        self.assertIsNone(chosen.hidden_by)
        self.assertIs(control.hidden_by, Hider.USER)
        self.assertNotIn(duplicate.entity_id, self.entities)
        self.assertEqual(device.device_id, "physical-master")
        self.assertEqual(foreign.device_id, "physical-foreign")
        self.ns["async_migrate_system_entities"](self.hass, self.system)
        self.assertEqual(chosen.entity_id, identity)

    async def test_virtual_setup_without_any_online_device_does_not_open_tcp(self):
        entry = self.virtual_entry()
        entry.data["master_seen"] = True
        result = await self.ns["async_setup_system_entry"](self.hass, entry)
        self.assertTrue(result)
        self.assertFalse(self.system.last_update_success)
        self.assertIs(self.hass.data[self.ns["DOMAIN"]][entry.entry_id], self.system)
        self.hass.config_entries.async_forward_entry_setups.assert_awaited_once_with(entry, self.ns["PLATFORMS"])
        self.assertTrue(all(r["region"].startswith("S") for r in self.system.registers))

    async def test_system_entry_flow_deduplicates_independent_of_master_serial(self):
        harness = identity.IdentityTests()
        harness.setUp()
        flow = harness.flow()
        result = await flow.async_step_integration_discovery({"system_id": "default"})
        self.assertEqual(result["unique_id"], "stream-system:default")
        self.assertEqual(result["title"], "EcoFLow STREAM System")
        stored = SimpleNamespace(unique_id=result["unique_id"], data=result["data"], source="integration_discovery")
        flow = harness.flow([stored])
        with self.assertRaisesRegex(Exception, "already_configured"):
            await flow.async_step_integration_discovery({"system_id": "default"})

    async def test_group_is_allocated_internally_not_reconfigured(self):
        harness = identity.IdentityTests()
        harness.setUp()
        flow = harness.flow()
        flow.async_abort = Mock(return_value={"type": "abort"})
        flow._get_reconfigure_entry = lambda: SimpleNamespace(
            data={"stream_system": True, "system_id": "default"})
        result = await flow.async_step_reconfigure({"system_id": "second"})
        self.assertEqual(result["type"], "abort")
        flow.async_abort.assert_called_once_with(reason="system_group_read_only")

    async def test_restart_keeps_virtual_identity_with_a_different_master(self):
        self.member("old-master", 1, {0x020E: 80})
        old = self.old_entity("old-master", 0x020E)
        entry = self.virtual_entry()
        self.ns["async_migrate_system_entities"](self.hass, self.system)
        identity = (old.entity_id, old.unique_id, old.device_id)
        self.hass.data = {}  # Simulate HA runtime state being rebuilt.
        self.system = self.ns["get_system"](self.hass, "default")
        self.member("new-master", 1, {0x020E: 81})
        await self.ns["async_setup_system_entry"](self.hass, entry)
        self.assertEqual((old.entity_id, old.unique_id, old.device_id), identity)
        self.assertEqual(self.system.data[0x020E], 81)

    async def test_polling_cache_discards_values_from_previous_master_tenure(self):
        harness = identity.ProductTests()
        harness.setUp()
        coord = harness.coordinator(serial="ES210019")
        coord._update_stream_system_values({0x1001: 0, 0x020E: 90})
        self.assertEqual(coord._stream_system_values, {})
        coord._update_stream_system_values({0x1001: 1, 0x020E: 40})
        self.assertEqual(coord._stream_system_values, {0x020E: 40})
        coord._update_stream_system_values({0x1001: 0})
        coord._update_stream_system_values({0x1001: 1, 0x0208: 100})
        self.assertEqual(coord._stream_system_values, {0x0208: 100})

    async def test_disconnect_requires_fresh_master_confirmation(self):
        member = self.member("a", 1, {0x020E: 50})
        member._stream_role = None  # TCP recovered, election register not read yet.
        member._stream_system_values = {}
        self.system.async_update_source()
        self.assertFalse(self.system.last_update_success)
        with self.assertRaisesRegex(RuntimeError, "No online"):
            await self.system.async_write(0x2200, "UINT16", 20)
        self.role(member, 1, {0x020E: 51})
        self.assertTrue(self.system.last_update_success)
        self.assertEqual(self.system.data[0x020E], 51)

    async def test_system_control_readback_uses_full_poll_table(self):
        harness = identity.ProductTests()
        harness.setUp()
        coord = harness.coordinator(serial="ES210019")
        coord.registers = [r for r in coord.registers if r["region"].startswith("D")]
        coord._stream_role = 1
        coord.link.write_value = AsyncMock()
        coord.link.read_one.return_value = 25
        coord.async_update_listeners = Mock()
        await coord.async_write(0x2200, "UINT16", 25)
        coord.link.write_value.assert_awaited_once_with(0x2200, "UINT16", 25, 8)
        self.assertEqual(coord._stream_system_values[0x2200], 25)
        self.assertEqual(coord.data[0x2200], 25)

    async def test_physical_and_virtual_entry_lifecycles_remain_independent(self):
        entry = SimpleNamespace(entry_id="physical", title="Old title", data={
            "host": "192.0.2.1", "product": "STREAM 5000"}, options={},
            add_update_listener=lambda listener: listener)
        callbacks = []
        entry.async_on_unload = callbacks.append
        self.entries.append(entry)
        physical = FakeCoordinator(self.hass)
        physical.key, physical.entry, physical.product = entry.entry_id, entry, "STREAM 5000"
        physical._stream_group_id = 1
        physical._reconnecting, physical._data_cache = False, {}
        physical.registers = [r for r in self.ns["REGISTERS"] if physical.product in r["products"]]
        physical._poll_registers = list(physical.registers)
        physical.link = SimpleNamespace(read_one=AsyncMock(return_value=1))
        for method in ("async_config_entry_first_refresh", "async_start_connection_monitor",
                       "async_start_heartbeat", "async_refresh_device_display", "async_close"):
            setattr(physical, method, AsyncMock())
        old = self.old_entity(entry.entry_id, 0x020E)
        virtual = self.virtual_entry()
        virtual.data["system_id"] = "1"
        self.system.group = "1"
        self.hass.data[self.ns["DOMAIN"]]["_stream_systems"] = {"1": self.system}
        self.system.entry = None  # The discovery flow below creates the entry.
        self.system._entry_platforms_loaded = False
        seen = {}
        async def forward(config_entry, platforms):
            coord = self.hass.data[self.ns["DOMAIN"]][config_entry.entry_id]
            seen[config_entry.entry_id] = list(coord.registers)
        self.hass.config_entries.async_forward_entry_setups.side_effect = forward
        self.hass.config_entries.async_update_entry = lambda e, **kw: [
            setattr(e, key, value) for key, value in kw.items()]
        self.hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)
        # Simulate a system discovery completing while physical setup awaits it.
        async def discover(*args, **kwargs):
            return await self.ns["async_setup_system_entry"](self.hass, virtual)
        self.hass.config_entries.flow.async_init.side_effect = discover
        self.hass.config_entries.async_reload.side_effect = discover
        ns = dict(self.ns)
        load_methods("visibility.py", ns)
        ns.update(HomeAssistant=object, CONF_HOST="host",
                  EcoFlowModbusCoordinator=lambda *args: physical,
                  _migrate_error_code_entity=Mock())
        tree = ast.parse((COMPONENT / "__init__.py").read_text(encoding="utf-8"))
        tree.body = [n for n in tree.body if isinstance(n, ast.AsyncFunctionDef)
                     and n.name in ("async_setup_entry", "async_unload_entry")]
        exec(compile(tree, "__init__.py", "exec"), ns)
        self.assertTrue(await ns["async_setup_entry"](self.hass, entry))
        await asyncio.gather(*self.tasks)
        self.assertTrue(all(r["region"].startswith("D") for r in seen[entry.entry_id]))
        self.assertTrue(all(r["region"].startswith("S") for r in seen[virtual.entry_id]))
        self.assertEqual(old.config_entry_id, virtual.entry_id)
        self.assertTrue(await ns["async_unload_entry"](self.hass, entry))
        self.assertIn(virtual.entry_id, self.hass.data[self.ns["DOMAIN"]])
        self.assertFalse(self.system.last_update_success)
        self.assertEqual(old.config_entry_id, virtual.entry_id)
        physical.async_close.assert_awaited_once()
        self.assertTrue(await ns["async_unload_entry"](self.hass, virtual))

    def unassigned(self, key, role, created="2026-11-10T10:00:00"):
        member = FakeCoordinator(self.hass)
        member.key = key
        member.entry = SimpleNamespace(entry_id=key, created_at=created,
            data={"product": "STREAM 5000", "system_id": "default"})
        self.entries.append(member.entry)
        member._stream_role = role
        member._reconnecting = False
        member._stream_system_values = {0x020E: 50}
        return member

    async def test_each_new_master_gets_a_different_saved_system(self):
        first = self.unassigned("master-a", 1)
        second = self.unassigned("master-b", 1)
        first._stream_group_id, second._stream_group_id = 100, 200
        a = self.ns["async_bind_system"](self.hass, first)
        b = self.ns["async_bind_system"](self.hass, second)
        self.assertNotEqual(a.key, b.key)
        self.assertIs(a.active_master, first)
        self.assertIs(b.active_master, second)
        self.assertTrue(first.entry.data["system_id_assigned"])
        self.assertEqual(first.entry.data["system_id"], "100")
        self.assertIs(self.ns["async_bind_system"](self.hass, first), a)

    async def test_restart_reuses_assigned_group_without_allocating_another(self):
        member = self.unassigned("master", 1)
        member._stream_group_id = 100
        assigned = self.ns["async_bind_system"](self.hass, member)
        member._stream_role = None  # Role still requires a fresh response.
        self.assertIs(self.ns["async_bind_system"](self.hass, member), assigned)
        system = self.ns["async_bind_system"](self.hass, member)
        self.assertIsNone(system.active_master)

    async def test_confirmed_slave_binds_group_but_creates_entry_only_on_promotion(self):
        member = self.unassigned("slave", 0)
        member._stream_group_id = 100
        self.assertIsNotNone(self.ns["async_bind_system"](self.hass, member))
        self.hass.config_entries.flow.async_init.assert_not_awaited()
        self.assertEqual(member.entry.data["system_id"], "100")
        member._stream_role = 1
        self.assertIsNotNone(self.ns["async_bind_system"](self.hass, member))

    async def test_new_master_does_not_take_established_default_system(self):
        old = self.unassigned("old-master", 1, "2026-11-01T10:00:00")
        new = self.unassigned("new-master", 1, "2026-11-10T10:00:00")
        self.virtual_entry()
        old._stream_group_id, new._stream_group_id = 100, 200
        # Even if the new device finishes setup first, reserve old history
        # for the existing oldest physical entry.
        self.assertEqual(self.ns["async_bind_system"](self.hass, new).group, "200")
        self.assertEqual(self.ns["async_bind_system"](self.hass, old).group, "100")

    async def test_existing_explicit_group_requires_actual_device_confirmation(self):
        member = self.unassigned("known-slave", 0)
        member.entry.data["system_id"] = "existing-system"
        self.assertIsNone(self.ns["async_bind_system"](self.hass, member))

    async def test_new_master_never_claims_an_orphaned_older_virtual_system(self):
        legacy = self.virtual_entry()
        legacy.created_at = "2026-11-01T10:00:00"
        new = self.unassigned("new-master", 1, "2026-11-10T10:00:00")
        new._stream_group_id = 100
        self.assertEqual(self.ns["async_bind_system"](self.hass, new).group, "100")
        self.assertEqual(legacy.data["system_id"], "default")

    async def test_unknown_invalid_and_offline_roles_do_not_allocate(self):
        for role in (None, 0, True, "1", 2):
            member = self.unassigned(str(role), role)
            self.assertIsNone(self.ns["async_bind_system"](self.hass, member))
        member = self.unassigned("offline", 1)
        member.last_update_success = False
        self.assertIsNone(self.ns["async_bind_system"](self.hass, member))

    async def test_slave_setup_listener_allocates_system_on_actual_role_update(self):
        physical = self.unassigned("promoted", 0)
        entry = physical.entry
        entry.title = "Old title"
        entry.data["host"] = "192.0.2.1"
        entry.async_on_unload = Mock()
        entry.options = {}
        entry.add_update_listener = lambda listener: listener
        physical._data_cache = {}
        physical.product = "STREAM 5000"
        physical.registers = [r for r in self.ns["REGISTERS"] if physical.product in r["products"]]
        physical.link = SimpleNamespace(read_one=AsyncMock(return_value=0))
        for method in ("async_config_entry_first_refresh", "async_start_connection_monitor",
                       "async_start_heartbeat", "async_refresh_device_display", "async_close"):
            setattr(physical, method, AsyncMock())
        ns = dict(self.ns)
        load_methods("visibility.py", ns)
        ns.update(HomeAssistant=object, CONF_HOST="host", EcoFlowModbusCoordinator=lambda *args: physical,
                  _migrate_error_code_entity=Mock())
        tree = ast.parse((COMPONENT / "__init__.py").read_text(encoding="utf-8"))
        tree.body = [n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "async_setup_entry"]
        exec(compile(tree, "__init__.py", "exec"), ns)
        self.assertTrue(await ns["async_setup_entry"](self.hass, entry))
        self.assertFalse(hasattr(physical, "_stream_system"))
        self.assertTrue(all(r["region"].startswith("D") for r in physical.registers))
        physical._stream_role = 1
        physical._stream_group_id = 70000
        physical._stream_system_values = {0x020E: 61}
        physical.async_set_updated_data({0x1001: 1})
        await asyncio.gather(*self.tasks)
        self.assertEqual(entry.data["system_id"], "70000")
        self.assertEqual(physical._stream_system.data, {0x020E: 61})
        self.hass.config_entries.flow.async_init.assert_awaited_once()


class SystemRemovalTests(unittest.IsolatedAsyncioTestCase):
    """Exercise permanent removal separately from ordinary HA reloads."""

    GROUP = "70000"

    def setUp(self):
        self.h = StreamSystemTests()
        self.h.setUp()
        self.h.ns["asyncio"] = asyncio
        self.hass = self.h.hass
        self.entries = self.h.entries
        self.physicals = {}
        self.discovery_count = 0
        self.hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)
        self.hass.config_entries.flow.async_init.side_effect = self.discover
        self.hass.config_entries.async_reload.side_effect = self.reload
        self.ns = dict(self.h.ns)
        load_methods("visibility.py", self.ns)
        self.ns.update(
            HomeAssistant=object, CONF_HOST="host", ConfigEntryNotReady=RuntimeError,
            EcoFlowModbusCoordinator=lambda hass, conf, key, entry: self.physicals[key],
            _migrate_error_code_entity=Mock(),
        )
        tree = ast.parse((COMPONENT / "__init__.py").read_text(encoding="utf-8"))
        tree.body = [n for n in tree.body if isinstance(n, ast.AsyncFunctionDef)
                     and n.name in ("async_setup_entry", "async_unload_entry", "async_remove_entry")]
        exec(compile(tree, "__init__.py", "exec"), self.ns)

    async def asyncTearDown(self):
        pending = [task for task in self.h.tasks if not task.done()]
        for task in pending:
            task.cancel()
        await asyncio.gather(*self.h.tasks, return_exceptions=True)

    @property
    def systems(self):
        return self.hass.data[self.ns["DOMAIN"]][self.ns["RUNTIME_KEY"]]

    async def drain(self):
        while pending := [task for task in self.h.tasks if not task.done()]:
            await asyncio.gather(*pending)

    def physical(self, key="physical", *, group=70000, role=1, product="STREAM 5000", entry=None):
        if entry is None:
            entry = SimpleNamespace(
                entry_id=key, title="Existing physical", data={
                    "host": "192.0.2.1", "port": 502, "unit_id": 1, "product": product,
                })
            self.entries.append(entry)
        callbacks = []
        entry.async_on_unload = callbacks.append
        entry.unload_callbacks = callbacks
        physical = FakeCoordinator(self.hass)
        physical.key, physical.entry, physical.product = key, entry, entry.data["product"]
        physical._stream_group_id, physical._stream_role = group, role
        physical._reconnecting, physical._data_cache = False, {}
        physical._stream_system_values = {0x020E: 50}
        physical.registers = [
            reg for reg in self.ns["REGISTERS"] if physical.product in reg["products"]]
        physical._poll_registers = list(physical.registers)
        physical.link = SimpleNamespace(read_one=AsyncMock(
            side_effect=lambda reg: role if reg["offset"] == 0x1001 else group))
        for method in ("async_config_entry_first_refresh", "async_start_connection_monitor",
                       "async_start_heartbeat", "async_refresh_device_display", "async_close"):
            setattr(physical, method, AsyncMock())
        self.physicals[key] = physical
        return physical

    async def discover(self, domain, *, context, data):
        group = str(data["system_id"])
        existing = next((entry for entry in self.entries
                         if entry.data.get("stream_system")
                         and self.ns["system_id"](entry) == group), None)
        if existing is not None:
            return {"type": "abort", "reason": "already_configured"}
        self.discovery_count += 1
        entry = SimpleNamespace(
            entry_id=f"virtual-{self.discovery_count}", title="Existing system",
            unique_id=f"stream-system:{group}",
            data={"stream_system": True, "system_id": group, "master_seen": True,
                  "device_group_id": int(group),
                  "system_number": self.ns["async_system_number"](self.hass, group)})
        self.entries.append(entry)
        await self.ns["async_setup_system_entry"](self.hass, entry)
        return {"type": "create_entry", "result": entry}

    async def unload(self, entry):
        self.assertTrue(await self.ns["async_unload_entry"](self.hass, entry))
        for callback in list(getattr(entry, "unload_callbacks", [])):
            callback()
        if hasattr(entry, "unload_callbacks"):
            entry.unload_callbacks.clear()

    async def remove(self, entry):
        if entry.entry_id in self.hass.data[self.ns["DOMAIN"]]:
            await self.unload(entry)
        self.entries.remove(entry)  # HA removes the record before its remove hook.
        await self.ns["async_remove_entry"](self.hass, entry)

    async def reload(self, entry_id):
        entry = next(entry for entry in self.entries if entry.entry_id == entry_id)
        await self.unload(entry)
        if not entry.data.get("stream_system"):
            self.physical(entry_id, entry=entry)
        return await self.ns["async_setup_entry"](self.hass, entry)

    async def installed(self):
        physical = self.physical()
        self.assertTrue(await self.ns["async_setup_entry"](self.hass, physical.entry))
        await self.drain()
        system = physical._stream_system
        self.assertIs(system, self.systems[self.GROUP])
        self.assertTrue(system._discovery_requested)
        self.assertEqual(self.discovery_count, 1)
        self.assertIsNotNone(system.entry)
        return physical, system, system.entry

    async def deletion_order(self, virtual_first):
        physical, system, virtual = await self.installed()
        order = (virtual, physical.entry) if virtual_first else (physical.entry, virtual)
        await self.remove(order[0])
        self.assertIs(self.systems[self.GROUP], system)
        await self.remove(order[1])
        self.assertNotIn(self.GROUP, self.systems)
        self.assertFalse(system.members)
        self.assertFalse(any(self.ns["system_id"](entry) == self.GROUP for entry in self.entries))
        replacement = self.physical("replacement")
        self.assertTrue(await self.ns["async_setup_entry"](self.hass, replacement.entry))
        await self.drain()
        new_system = replacement._stream_system
        self.assertIsNot(new_system, system)
        self.assertIs(self.systems[self.GROUP], new_system)
        self.assertIsNotNone(new_system.entry)
        self.assertEqual(self.discovery_count, 2)
        self.assertIs(self.hass.data[self.ns["DOMAIN"]][new_system.entry.entry_id], new_system)

    async def test_virtual_then_physical_removal_allows_readd_without_restart(self):
        await self.deletion_order(True)

    async def test_physical_then_virtual_removal_allows_readd_without_restart(self):
        await self.deletion_order(False)

    async def test_virtual_reload_preserves_runtime_entry_and_identity(self):
        physical, system, virtual = await self.installed()
        identity = system.key, system.number, system.device_info["name"]
        await self.reload(virtual.entry_id)
        await self.drain()
        self.assertIs(self.systems[self.GROUP], system)
        self.assertIs(system.entry, virtual)
        self.assertIs(physical._stream_system, system)
        self.assertEqual((system.key, system.number, system.device_info["name"]), identity)
        self.assertEqual(self.discovery_count, 1)

    async def test_physical_reload_preserves_virtual_and_avoids_discovery(self):
        physical, system, virtual = await self.installed()
        identity = system.key, system.number, system.device_info["name"]
        await self.reload(physical.entry.entry_id)
        await self.drain()
        replacement = self.physicals[physical.entry.entry_id]
        self.assertIsNot(replacement, physical)
        self.assertIs(replacement._stream_system, system)
        self.assertIs(self.systems[self.GROUP], system)
        self.assertIs(system.entry, virtual)
        self.assertEqual((system.key, system.number, system.device_info["name"]), identity)
        self.assertEqual(self.discovery_count, 1)

    async def test_virtual_removal_alone_preserves_members_and_existing_flag(self):
        physical, system, virtual = await self.installed()
        await self.remove(virtual)
        self.assertIs(self.systems[self.GROUP], system)
        self.assertIn(physical.key, system.members)
        self.assertTrue(system._discovery_requested)
        self.assertEqual(self.discovery_count, 1)

    async def test_physical_removal_alone_preserves_virtual_config(self):
        physical, system, virtual = await self.installed()
        await self.remove(physical.entry)
        self.assertIs(self.systems[self.GROUP], system)
        self.assertIs(system.entry, virtual)
        self.assertFalse(system.members)
        self.assertFalse(system.last_update_success)

    async def test_deleting_one_member_preserves_other_member_and_system(self):
        physical, system, virtual = await self.installed()
        other = self.physical("other", role=0, product="STREAM 3000")
        self.assertTrue(await self.ns["async_setup_entry"](self.hass, other.entry))
        self.assertIs(other._stream_system, system)
        self.assertEqual(len(other.registers), 44)
        self.assertTrue(all(reg["region"].startswith("D") for reg in other.registers))
        self.assertEqual(len(system.registers), 48)
        self.assertTrue(all(reg["region"].startswith("S") for reg in system.registers))
        await self.remove(physical.entry)
        self.assertIs(self.systems[self.GROUP], system)
        self.assertIs(system.entry, virtual)
        self.assertIn(other.key, system.members)
        self.assertNotIn(physical.key, system.members)
        self.h.role(other, 1, {0x020E: 65})
        self.assertIs(system.active_master, other)
        self.assertEqual(system.data[0x020E], 65)
        other.async_write = AsyncMock()
        await system.async_write(0x2200, "UINT16", 20)
        other.async_write.assert_awaited_once_with(0x2200, "UINT16", 20, 8)

    async def test_unloaded_same_group_config_prevents_reclamation(self):
        physical, system, virtual = await self.installed()
        unloaded = SimpleNamespace(entry_id="unloaded", data={
            "product": "STREAM AC 5000", "system_id": self.GROUP, "system_id_assigned": True})
        self.entries.append(unloaded)
        await self.remove(virtual)
        await self.remove(physical.entry)
        self.assertFalse(system.members)
        self.assertIs(self.systems[self.GROUP], system)

    async def test_runtime_member_prevents_reclamation_without_config(self):
        physical, system, virtual = await self.installed()
        self.entries.remove(virtual)
        self.entries.remove(physical.entry)
        await self.ns["async_remove_entry"](self.hass, virtual)
        self.assertIs(self.systems[self.GROUP], system)
        self.assertIn(physical.key, system.members)

    async def test_other_groups_are_not_reclaimed(self):
        physical, system, virtual = await self.installed()
        other = self.ns["get_system"](self.hass, "90000")
        await self.remove(virtual)
        await self.remove(physical.entry)
        self.assertNotIn(self.GROUP, self.systems)
        self.assertIs(self.systems["90000"], other)

    async def test_default_group_preserves_unassigned_legacy_stream_config(self):
        system = self.systems["default"]
        removed = SimpleNamespace(entry_id="removed-default",
                                  data={"stream_system": True, "system_id": "default"})
        remaining = SimpleNamespace(entry_id="legacy",
                                    data={"product": "STREAM 5000", "system_id": "default"})
        self.entries.append(remaining)
        await self.ns["async_remove_entry"](self.hass, removed)
        self.assertIs(self.systems["default"], system)

    async def orphan_with_task(self, on_cancel=None):
        system = self.ns["get_system"](self.hass, self.GROUP)
        system._discovery_requested = True
        started = asyncio.Event()

        async def pending():
            try:
                started.set()
                await asyncio.Future()
            finally:
                if on_cancel is not None:
                    on_cancel(system)

        task = asyncio.create_task(pending())
        self.h.tasks.append(task)
        system._entry_task = task
        await started.wait()
        removed = SimpleNamespace(entry_id="removed",
                                  data={"stream_system": True, "system_id": self.GROUP})
        await self.ns["async_remove_entry"](self.hass, removed)
        self.assertTrue(task.cancelled())
        return system

    async def test_orphan_reclamation_cancels_and_awaits_creation_task(self):
        system = await self.orphan_with_task()
        self.assertNotIn(self.GROUP, self.systems)
        self.assertTrue(system._entry_task is None or system._entry_task.done())

    async def test_new_member_during_cancellation_preserves_runtime_and_can_discover(self):
        def join(system):
            physical = self.physical("joined")
            physical.entry.data.update(system_id=self.GROUP, system_id_assigned=True)
            self.ns["async_bind_system"](self.hass, physical)

        system = await self.orphan_with_task(join)
        self.assertIs(self.systems[self.GROUP], system)
        self.assertIn("joined", system.members)
        self.assertFalse(system._discovery_requested)
        system.async_update_source()
        await self.drain()
        self.assertIsNotNone(system.entry)
        self.assertEqual(self.discovery_count, 1)

    async def test_new_physical_config_during_cancellation_prevents_reclamation(self):
        def add_config(system):
            self.entries.append(SimpleNamespace(entry_id="not-loaded", data={
                "product": "STREAM 5000", "system_id": self.GROUP, "system_id_assigned": True}))

        system = await self.orphan_with_task(add_config)
        self.assertIs(self.systems[self.GROUP], system)
        self.assertFalse(system.members)

    async def test_new_virtual_config_during_cancellation_prevents_reclamation(self):
        def add_config(system):
            self.entries.append(SimpleNamespace(entry_id="new-virtual", data={
                "stream_system": True, "system_id": self.GROUP, "master_seen": True}))

        system = await self.orphan_with_task(add_config)
        self.assertIs(self.systems[self.GROUP], system)

    async def test_replacement_runtime_during_cancellation_is_not_removed(self):
        replacement = []

        def replace(system):
            new_system = self.ns["StreamSystemCoordinator"](self.hass, self.GROUP)
            self.systems[self.GROUP] = new_system
            replacement.append(new_system)

        old_system = await self.orphan_with_task(replace)
        self.assertIs(self.systems[self.GROUP], replacement[0])
        self.assertIsNot(self.systems[self.GROUP], old_system)

    async def test_cleanup_does_not_cancel_or_await_itself(self):
        system = self.ns["get_system"](self.hass, self.GROUP)
        current = asyncio.current_task()
        system._entry_task = current
        removed = SimpleNamespace(entry_id="self-removal",
                                  data={"stream_system": True, "system_id": self.GROUP})
        await self.ns["async_remove_entry"](self.hass, removed)
        self.assertNotIn(self.GROUP, self.systems)
        self.assertFalse(current.cancelled())
