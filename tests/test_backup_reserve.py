"""Point-based backup reserve availability and guarded writes."""

import asyncio
import json
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock

import test_device_identity as identity
import test_stream_system as systems


RESERVE = 0x0217
ENABLE = 0x2500


class ValidationError(ValueError):
    def __init__(self, *, translation_domain, translation_key):
        super().__init__(translation_key)
        self.translation_domain = translation_domain
        self.translation_key = translation_key


class CoordinatorEntity:
    def __init__(self, coordinator):
        self.coordinator = coordinator

    @property
    def available(self):
        return self.coordinator.last_update_success


class BackupReserveTests(unittest.IsolatedAsyncioTestCase):
    def coordinator(self, product="DELTA 3000 Gen4", *, future_stream=False):
        harness = identity.ProductTests()
        harness.setUp()
        if product == "Future product":
            # A new product acquires the behavior through point tags alone.
            for reg in harness.ns["REGISTERS"]:
                if "DELTA 3000 Gen4" in reg["products"]:
                    reg["products"].append(product)
        if future_stream:
            next(r for r in harness.ns["REGISTERS"]
                 if r["offset"] == ENABLE)["products"].append(product)
        coord = harness.coordinator(serial="TEST0019", source="zeroconf", product=product)
        harness.ns["ServiceValidationError"] = ValidationError
        # Firmware discovery has separate coverage; isolate dependency reads here.
        coord._firmware_loaded = True
        coord.last_update_success = True
        coord.data = {}
        coord.link.last_response = coord._last_response
        coord.link.write_value = AsyncMock()
        coord.link.read_one = AsyncMock(return_value=0)
        coord.async_update_listeners = Mock()
        coord.async_request_refresh = AsyncMock()
        coord.async_set_update_error = Mock(
            side_effect=lambda error: setattr(coord, "last_update_success", False))
        return coord, harness

    def number(self, coord):
        ns = identity.load_methods("const.py", {})
        ns.update(CoordinatorEntity=CoordinatorEntity, NumberEntity=object,
                  NumberMode=SimpleNamespace(BOX="box", AUTO="auto"),
                  unit_device_class=lambda unit, name: (None, unit))
        identity.load_methods("number.py", ns)
        reg = next(r for r in coord.registers if r["offset"] == RESERVE)
        return ns["EcoFlowNumber"](coord, reg)

    async def poll(self, coord, result, offsets=(ENABLE,)):
        coord._partitions = [[r for r in coord._poll_registers if r["offset"] in offsets]]
        coord._cursor = 0
        coord.link.read_all = AsyncMock()
        if isinstance(result, Exception):
            coord.link.read_all.side_effect = result
        else:
            coord.link.read_all.return_value = result
        coord.data = await coord._async_update_data()

    async def test_point_tags_enable_both_current_models_and_a_new_product(self):
        for product in ("DELTA 3000 Gen4", "DELTA 3800 Gen4", "Future product"):
            with self.subTest(product=product):
                coord, _ = self.coordinator(product)
                number = self.number(coord)
                self.assertFalse(number.available)
                await self.poll(coord, {ENABLE: 1, RESERVE: 42}, (ENABLE, RESERVE))
                self.assertTrue(number.available)
                self.assertEqual(number.native_value, 42)
                await self.poll(coord, {ENABLE: 0})
                self.assertFalse(number.available)
                self.assertEqual(number.native_value, 42)

    async def test_capabilities_survive_system_unit_visibility_filtering(self):
        coord, _ = self.coordinator("Future product")
        coord.registers = [r for r in coord.registers if r["region"].startswith("S")]
        self.assertNotIn(ENABLE, {r["offset"] for r in coord.registers})
        number = self.number(coord)
        self.assertFalse(number.available)
        await self.poll(coord, {ENABLE: 1})
        self.assertTrue(number.available)

    async def test_products_without_enable_point_keep_independent_reserve(self):
        for product in ("STREAM 5000", "STREAM AC 5000", "PowerOcean"):
            with self.subTest(product=product):
                coord, _ = self.coordinator(product)
                number = self.number(coord)
                self.assertTrue(number.available)
                coord.link.read_one.return_value = 42
                await number.async_set_native_value(42)
                coord.link.read_one.assert_awaited_once()
                self.assertEqual(coord.link.read_one.await_args.args[0]["offset"], RESERVE)
                coord.link.write_value.assert_awaited_once_with(RESERVE, "UINT16", 42, 0)

    async def test_failed_enable_reads_do_not_reuse_old_on_value(self):
        for result in ({ENABLE: None}, {}, OSError("read failed")):
            with self.subTest(result=result):
                coord, _ = self.coordinator()
                number = self.number(coord)
                await self.poll(coord, {ENABLE: 1})
                self.assertTrue(number.available)
                await self.poll(coord, result)
                self.assertEqual(coord._data_cache[ENABLE], 1)
                self.assertFalse(number.available)

    async def test_another_partition_does_not_invalidate_confirmed_enable(self):
        coord, _ = self.coordinator()
        number = self.number(coord)
        await self.poll(coord, {ENABLE: 1})
        await self.poll(coord, {RESERVE: 55}, (RESERVE,))
        self.assertTrue(number.available)
        self.assertEqual(number.native_value, 55)

    async def test_only_integer_on_value_unlocks_reserve(self):
        coord, _ = self.coordinator()
        number = self.number(coord)
        for value in (None, 0, 2, -1, True, 1.0, "1"):
            with self.subTest(value=value):
                await self.poll(coord, {ENABLE: value})
                self.assertFalse(number.available)
        await self.poll(coord, {ENABLE: 1})
        self.assertTrue(number.available)
        coord.last_update_success = False
        self.assertFalse(number.available)

    async def test_reconnect_requires_a_new_enable_reply(self):
        coord, harness = self.coordinator()
        number = self.number(coord)
        await self.poll(coord, {ENABLE: 1})
        harness.ns["monotonic"] = lambda: 100
        coord._last_response = coord.link.last_response = 0
        coord.link.reconnect = AsyncMock(side_effect=OSError("offline"))
        await coord._check_connection()
        self.assertFalse(number.available)
        coord._reconnecting = False
        coord.last_update_success = True
        coord.link.last_response = 100
        await self.poll(coord, {0x0201: 0}, (0x0201,))
        self.assertFalse(number.available)
        await self.poll(coord, {ENABLE: 1})
        self.assertTrue(number.available)

    async def test_enable_acknowledgement_waits_for_readback(self):
        coord, _ = self.coordinator()
        number = self.number(coord)
        started, release = asyncio.Event(), asyncio.Event()

        async def read(reg, word_order=None):
            started.set()
            await release.wait()
            return 1

        coord.link.read_one.side_effect = read
        task = asyncio.create_task(coord.async_write(ENABLE, "UINT16", 1))
        try:
            await started.wait()
            self.assertFalse(number.available)
        finally:
            release.set()
            await task
        self.assertTrue(number.available)

    async def test_enable_failure_or_unconfirmed_readback_keeps_reserve_unavailable(self):
        for failure in ("write", "read", "empty", "off"):
            with self.subTest(failure=failure):
                coord, _ = self.coordinator()
                number = self.number(coord)
                await self.poll(coord, {ENABLE: 1})
                if failure == "write":
                    coord.link.write_value.side_effect = OSError("refused")
                elif failure == "read":
                    coord.link.read_one.side_effect = OSError("no readback")
                else:
                    coord.link.read_one.return_value = None if failure == "empty" else 0
                if failure in ("write", "read"):
                    expected = identity.HomeAssistantError if failure == "write" else OSError
                    with self.assertRaises(expected) as error:
                        await coord.async_write(ENABLE, "UINT16", 1)
                    if failure == "write":
                        self.assertIsInstance(error.exception.__cause__, OSError)
                        coord.link.write_value.assert_awaited_once_with(ENABLE, "UINT16", 1, 8)
                        coord.link.read_one.assert_not_awaited()
                else:
                    await coord.async_write(ENABLE, "UINT16", 1)
                self.assertFalse(number.available)

    async def test_turning_off_preserves_ratio_and_entity_identity(self):
        coord, _ = self.coordinator()
        number = self.number(coord)
        await self.poll(coord, {ENABLE: 1, RESERVE: 42}, (ENABLE, RESERVE))
        unique_id = number._attr_unique_id
        coord.link.read_one.return_value = 0
        await coord.async_write(ENABLE, "UINT16", 0)
        self.assertFalse(number.available)
        self.assertEqual(number.native_value, 42)
        coord.link.read_one.return_value = 1
        await coord.async_write(ENABLE, "UINT16", 1)
        self.assertTrue(number.available)
        self.assertEqual(number.native_value, 42)
        self.assertEqual(number._attr_unique_id, unique_id)

    async def test_write_rechecks_device_even_if_cached_switch_is_on(self):
        coord, _ = self.coordinator()
        number = self.number(coord)
        await self.poll(coord, {ENABLE: 1})
        coord.link.read_one.return_value = 0
        with self.assertRaises(ValidationError) as raised:
            await number.async_set_native_value(50)
        self.assertEqual(raised.exception.translation_key, "backup_reserve_disabled")
        coord.link.write_value.assert_not_awaited()
        self.assertFalse(number.available)

    async def test_unknown_enable_state_blocks_backend_writes(self):
        for value in (None, True, 2, OSError("unreadable")):
            with self.subTest(value=value):
                coord, _ = self.coordinator()
                await self.poll(coord, {ENABLE: 1})
                if isinstance(value, Exception):
                    coord.link.read_one.side_effect = value
                else:
                    coord.link.read_one.return_value = value
                with self.assertRaises(ValidationError) as raised:
                    await coord.async_write(RESERVE, "UINT16", 50)
                self.assertEqual(raised.exception.translation_key, "backup_reserve_state_unknown")
                coord.link.write_value.assert_not_awaited()
                self.assertFalse(self.number(coord).available)

    async def test_enabled_ratio_keeps_percentage_bounds_and_readback(self):
        coord, _ = self.coordinator()
        number = self.number(coord)
        for value in (0, 42, 100):
            with self.subTest(value=value):
                coord.link.read_one.side_effect = [1, value]
                coord.link.write_value.reset_mock()
                await number.async_set_native_value(value)
                coord.link.write_value.assert_awaited_once_with(RESERVE, "UINT16", value, 0)
                self.assertEqual(number.native_value, value)
        coord.link.read_one.reset_mock()
        coord.link.write_value.reset_mock()
        for value in (-1, 101, 0.5, float("nan"), float("inf")):
            with self.subTest(value=value), self.assertRaises(ValueError):
                await number.async_set_native_value(value)
        coord.link.read_one.assert_not_awaited()
        coord.link.write_value.assert_not_awaited()

    async def test_other_controls_are_not_blocked_by_backup_being_off(self):
        coord, _ = self.coordinator()
        await self.poll(coord, {ENABLE: 0})
        coord.link.read_one.return_value = 1
        await coord.async_write(0x1618, "UINT16", 1)
        coord.link.read_one.assert_awaited_once()
        self.assertEqual(coord.link.read_one.await_args.args[0]["offset"], 0x1618)
        coord.link.write_value.assert_awaited_once_with(0x1618, "UINT16", 1, 8)

    async def test_related_writes_are_serialized(self):
        coord, _ = self.coordinator()
        started, release = asyncio.Event(), asyncio.Event()
        enabled = [1]

        async def read(reg, word_order=None):
            if reg["offset"] == ENABLE:
                if not started.is_set():
                    started.set()
                    await release.wait()
                return enabled[0]
            return 42

        async def write(offset, dtype, value, length):
            if offset == ENABLE:
                enabled[0] = value

        coord.link.read_one.side_effect = read
        coord.link.write_value.side_effect = write
        ratio = asyncio.create_task(coord.async_write(RESERVE, "UINT16", 42))
        await started.wait()
        off = asyncio.create_task(coord.async_write(ENABLE, "UINT16", 0))
        try:
            await asyncio.sleep(0)
            coord.link.write_value.assert_not_awaited()
        finally:
            release.set()
            await asyncio.gather(ratio, off)
        self.assertEqual([call.args[0] for call in coord.link.write_value.await_args_list],
                         [RESERVE, ENABLE])
        self.assertFalse(self.number(coord).available)

    async def test_old_poll_reply_cannot_override_switch_write_readback(self):
        coord, _ = self.coordinator()
        started, release = asyncio.Event(), asyncio.Event()
        coord._partitions = [[r for r in coord._poll_registers if r["offset"] == ENABLE]]
        coord._cursor = 0

        async def read_partition(regs):
            started.set()
            await release.wait()
            return {ENABLE: 1}

        coord.link.read_all.side_effect = read_partition
        coord.link.read_one.return_value = 0
        poll = asyncio.create_task(coord._async_update_data())
        await started.wait()
        off = asyncio.create_task(coord.async_write(ENABLE, "UINT16", 0))
        try:
            await asyncio.sleep(0)
            coord.link.write_value.assert_not_awaited()
        finally:
            release.set()
            await asyncio.gather(poll, off)
        self.assertFalse(self.number(coord).available)
        self.assertEqual(coord.data[ENABLE], 0)

    async def test_reconnect_during_precheck_prevents_the_ratio_write(self):
        coord, _ = self.coordinator()

        async def read(reg, word_order=None):
            coord._reconnecting = True
            return 1

        coord.link.read_one.side_effect = read
        with self.assertRaisesRegex(RuntimeError, "Reconnecting"):
            await coord.async_write(RESERVE, "UINT16", 50)
        coord.link.write_value.assert_not_awaited()

    async def test_virtual_system_uses_current_master_capabilities_and_state(self):
        harness = systems.StreamSystemTests()
        harness.setUp()
        system = harness.system
        system._schedule_entry_sync = Mock()
        first, _ = self.coordinator("STREAM 5000", future_stream=True)
        second, _ = self.coordinator("STREAM 5000", future_stream=True)
        for key, coord, role, enabled in (("first", first, 1, 1), ("second", second, 0, 0)):
            coord.key = key
            coord._stream_role = role
            coord._stream_system_values = {RESERVE: 42}
            await self.poll(coord, {ENABLE: enabled})
            coord.registers = [r for r in coord.registers if r["region"].startswith("D")]
        system.members = {first.key: first, second.key: second}
        system.async_update_source()
        number = self.number(system)
        self.assertTrue(number.available)
        self.assertNotIn(ENABLE, {r["offset"] for r in system.registers})
        first._stream_role, second._stream_role = 0, 1
        system.async_update_source()
        self.assertFalse(number.available)
        with self.assertRaises(ValidationError):
            await system.async_write(RESERVE, "UINT16", 50)
        first.link.write_value.assert_not_awaited()
        second.link.write_value.assert_not_awaited()
        second.last_update_success = False
        self.assertFalse(number.available)
        await harness.asyncTearDown()

    def test_all_languages_have_actionable_dependency_errors(self):
        keys = {"backup_reserve_disabled", "backup_reserve_state_unknown"}
        for path in [identity.COMPONENT / "strings.json",
                     *sorted((identity.COMPONENT / "translations").glob("*.json"))]:
            with self.subTest(language=path.stem):
                errors = json.loads(path.read_text(encoding="utf-8"))["exceptions"]
                self.assertTrue(keys <= errors.keys())
                self.assertTrue(all(errors[key]["message"] for key in keys))


if __name__ == "__main__":
    unittest.main()
