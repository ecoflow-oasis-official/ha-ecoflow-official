"""Shared RE001/RE004 protocol and HA write behavior."""

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import test_device_identity as identity
from test_device_identity import load_methods

PRODUCTS = (("RE100000001", "OCEAN 2"), ("RE400000001", "Ocean2 Plus Single-Phase"))
WRITE_ONLY = {int(x, 16) for x in "0215 022D 025F 0275 0276 0277 0278".split()}
READ_WRITE = {int(x, 16) for x in """
000D 0217 0218 0219 021B 021C 021D 021F 023A 023C 0263 0274 1600 1602
1604 1606 1608 160A 160C 160E 1610 1611 1612 1613 1614 1615 1616 2200
2201
""".split()}
READ_ONLY = {int(x, 16) for x in """
0000 0001 0002 0003 000B 0016 0017 0200 0201 0205 0206 0208 020A 020C
020E 020F 0211 0213 0221 0223 0225 0227 0229 022B 022E 0230 0232 0234
0236 0238 023D 023F 0241 0243 0245 0247 0249 024B 024D 024F 0251 0253
0255 0257 0259 025B 025D 0260 0262 0264 0266 0267 0268 0269 0270 0271
0272 0273 0284 02A2 02A4 02A6 02A8 02AA 02AC 02AE 02B0 0800 0801 0802
0803 0804 0805 0806 0807 0808 0809 080A 080B 080C 080D 080E 080F 0810
0811 0812 0813 0814 081F 0820 0821 0822 0823 0824 0825 0826 0827 0828
0829 082A 082B 082C 0840 0842 0844 0846 0848 084A 084C 0850 0852 0854
0856 0858 085A 085C 0860 0862 0864 0866 0868 086A 086C 0870 0872 0874
0876 0878 087A 087C 087E 0880 0882 0884 0886 0888 088A 088C 088E 0890
0892 0894 0896 0898 089A 089C 089E 08A0 08A2 08A4 08A6 08A8 08AA 08AC
08AE 08B0 08B2 08B4 08B6 08B8 08BA 08BC 08BE 08C0 08C2 08C4 08C6 08C8
08CA 08CC 08CE 08D0 08D2 08D4 08D6 08D8 08DA 08DC 08DE 1204 1206 1400
1401 201B 201D 2025 2027 202F 2031 2039 203B 2043 2045 204D 204F 2057
2059 205B 205D 205F 2061 2063 2065 2067 2069 206B 206D 2202 2204 2206
2207 2310 2318 2320 2328 2330 2338 2340 2348 2350 2358 2360 2368
""".split()}


class Ocean2Tests(unittest.IsolatedAsyncioTestCase):
    def test_both_models_use_exact_shared_point_table_and_high_word_first(self):
        harness = identity.ProductTests()
        harness.setUp()
        for serial, product in PRODUCTS:
            with self.subTest(product=product):
                coordinator = harness.coordinator(serial=serial)
                self.assertEqual(coordinator.product, product)
                self.assertEqual(len(coordinator.registers), 259)
                regs = {r["offset"]: r for r in coordinator.registers}
                self.assertEqual(set(regs), WRITE_ONLY | READ_WRITE | READ_ONLY)
                self.assertEqual({r["offset"] for r in coordinator._poll_registers},
                                 READ_WRITE | READ_ONLY)
                self.assertEqual(regs[0x0274]["dtype"], "INT16")
                self.assertEqual(regs[0x0274]["unit"], "%")
                self.assertEqual(regs[0x021B]["bounds"], (5, 400))
                self.assertEqual(regs[0x1600]["bounds"], (0, 0x7FFFFFFF))
                self.assertEqual(regs[0x1611]["dtype"], "INT16")
                self.assertEqual(regs[0x1615]["permission"], "R")
                self.assertEqual(regs[0x1616]["permission"], "R")
                self.assertEqual(regs[0x025F]["permission"], "W")
                self.assertEqual(harness.ns["create_link"].call_args.args[3],
                                 harness.ns["HIGH_WORD_FIRST"])
        jt321 = harness.coordinator(serial="J32000001", firmware=(6, 52, 0, 0))
        regs = {r["offset"]: r for r in jt321.registers}
        self.assertEqual(regs[0x0274]["dtype"], "UINT16")
        self.assertEqual(regs[0x1615]["permission"], "RW")

    async def test_discovery_identifies_both_models_from_serial(self):
        harness = identity.IdentityTests()
        harness.setUp()
        for serial, model in PRODUCTS:
            with self.subTest(product=model):
                for advertised in (serial, None):
                    flow = harness.flow()
                    harness.ns["probe_device"] = AsyncMock(return_value=(True, serial))
                    await flow.async_step_zeroconf(SimpleNamespace(
                        host="192.0.2.42", port=502,
                        properties={"serial": advertised, "model": "unrecognized"},
                    ))
                    self.assertEqual(flow._zc_data["product"], model)
                    self.assertEqual(flow._zc_data["serial"], serial)
                    if advertised:
                        harness.ns["probe_device"].assert_not_awaited()
                    else:
                        harness.ns["probe_device"].assert_awaited_once()

    async def test_reactive_option_is_rejected_even_when_register_is_readable(self):
        harness = identity.ProductTests()
        harness.setUp()
        ns = harness.ns
        ns.update(SelectEntity=object, CoordinatorEntity=type(
            "CoordinatorEntity", (), {"__init__": lambda self, c:
                                        setattr(self, "coordinator", c)}))
        load_methods("select.py", ns)
        for serial, _ in PRODUCTS:
            coordinator = harness.coordinator(serial=serial)
            coordinator.async_write = AsyncMock()
            reg = next(r for r in coordinator.registers if r["offset"] == 0x1610)
            entity = ns["EcoFlowSelect"](coordinator, reg, ns["SELECTS"][0x1610])
            self.assertEqual(entity._attr_options, [
                "legacy_control", "battery_point", "meter_point", "inverter_point", "grid_port_point",
            ])
            with self.assertRaises(ValueError):
                await entity.async_select_option("grid_port_reactive_power_point")
            coordinator.async_write.assert_not_awaited()
            await entity.async_select_option("grid_port_point")
            coordinator.async_write.assert_awaited_once_with(0x1610, "UINT16", 4)
            await entity.async_select_option("legacy_control")
            coordinator.async_write.assert_awaited_with(0x1610, "UINT16", 0)

    async def test_number_controls_use_confirmed_limits_and_hide_unverified_writes(self):
        harness = identity.ProductTests()
        harness.setUp()
        ns = harness.ns
        ns.update(
            CoordinatorEntity=type("CoordinatorEntity", (), {
                "__init__": lambda self, c: setattr(self, "coordinator", c),
            }),
            NumberEntity=object, NumberMode=SimpleNamespace(BOX="box", AUTO="auto"),
            unit_device_class=lambda unit, name: (None, unit),
        )
        load_methods("number.py", ns)
        for serial, _ in PRODUCTS:
            coordinator = harness.coordinator(serial=serial)
            coordinator.async_write = AsyncMock()
            controls = {r["offset"]: r for r in ns["_writable_numbers"](coordinator.registers)}
            self.assertFalse(controls.keys() & {0x0215, 0x022D, 0x0275, 0x0276,
                                                0x0277, 0x0278, 0x1615, 0x1616})
            limit = ns["EcoFlowNumber"](coordinator, controls[0x1600])
            await limit.async_set_native_value(0x7FFFFFFF)
            self.assertEqual(coordinator.async_write.await_args.args[:3],
                             (0x1600, "UINT32", 0x7FFFFFFF))
            with self.assertRaises(ValueError):
                await limit.async_set_native_value(0x80000000)
            target = ns["EcoFlowNumber"](coordinator, controls[0x1611])
            await target.async_set_native_value(-1500)
            self.assertEqual(coordinator.async_write.await_args.args[:3],
                             (0x1611, "INT16", -1500))
            percent = ns["EcoFlowNumber"](coordinator, controls[0x0274])
            await percent.async_set_native_value(-50)
            self.assertEqual(coordinator.async_write.await_args.args[:3],
                             (0x0274, "INT16", -50))
            with self.assertRaises(ValueError):
                await percent.async_set_native_value(-101)
