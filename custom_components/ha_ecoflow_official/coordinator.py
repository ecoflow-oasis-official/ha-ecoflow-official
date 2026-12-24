"""Polling coordinator for one EcoFlow Modbus device.

Polling is partitioned round-robin: contiguous read blocks are split into N groups
(N = scan interval in seconds, so one group is read each second) and the full
set refreshes once per scan interval. This spreads the burst of Modbus
requests evenly instead of one big burst every poll tick — friendly to
devices that serve one client at a time.
"""

import asyncio
import logging
from datetime import timedelta
from time import monotonic

from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    CONF_PRODUCT,
    CONF_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    HEARTBEAT_INTERVAL_S,
    HEARTBEAT_OFFSET,
    NUMBER_ENABLE_DEPENDENCIES,
    RECONNECT_INTERVAL_S,
    RESPONSE_TIMEOUT_MULTIPLIER,
    SYSTEM_GROUP_OFFSET,
)
from .link import create_link
from .modbus_client import (
    HIGH_WORD_FIRST, LOW_WORD_FIRST, build_read_blocks,
)
from .capabilities import (
    POWEROCEAN_UNSUPPORTED_OFFSETS,
    V2_ONLY_OFFSETS,
    firmware_supports_v2,
    powerocean_hidden_offsets,
)
from .product_profiles import (
    LOW_WORD_FIRST_PRODUCTS, OCEAN2_PRODUCTS, product_from_serial,
)
from .registers_schema import REGISTERS

LOGGER = logging.getLogger(__name__)



def filter_registers(product, firmware_version=None):
    """Filter register definitions by product and firmware capability.

    Product comes from mDNS or the serial prefix for manual configuration.
    Unknown products default to the PowerOcean register set. Each product
    follows its own firmware gates:
      - PowerOcean: 5.1 partition hides the new-partition points.
      - PowerOcean Single Phase: firmware 6.52+ adds the V2 points.
    Per-product overrides from the point table can change fields such as
    permission without duplicating the whole register definition.
    """
    product = product or "PowerOcean"
    hidden = frozenset()
    if product == "PowerOcean":
        hidden = POWEROCEAN_UNSUPPORTED_OFFSETS | powerocean_hidden_offsets(
            firmware_version
        )
    result = []
    for reg in REGISTERS:
        if product not in reg.get("products", []):
            continue
        if reg["offset"] in hidden:
            continue
        if (product == "PowerOcean Single Phase"
                and reg["offset"] in V2_ONLY_OFFSETS
                and not firmware_supports_v2(firmware_version)):
            continue
        override = dict(reg.get("overrides", {}).get(product) or {})
        if product in OCEAN2_PRODUCTS:
            override.update(reg.get("ocean2", {}))
        if (product in ("PowerOcean", "PowerOcean Single Phase")
                and reg["offset"] == 0x0263):
            # Battery control mode is read-only on both PowerOcean families.
            override["permission"] = "R"
        result.append({**reg, **override} if override else reg)
    return result


def word_order_for_product(product):
    """Return the multi-word register layout for a product (CDAB on JT321)."""
    if product in LOW_WORD_FIRST_PRODUCTS:
        return LOW_WORD_FIRST
    return HIGH_WORD_FIRST


class EcoFlowModbusCoordinator(DataUpdateCoordinator):
    """Fetches register values in rotating partitions and exposes writes."""

    def __init__(self, hass, conf, key, entry):
        self.key = key
        self.conf = conf
        self.entry = entry
        self.host = conf["host"]
        self.serial = conf.get("serial") or None
        self._serial_loaded = bool(self.serial)
        inferred = product_from_serial(self.serial)
        self._infer_product = (
            entry.source in {"user", "import"}
            or not conf.get(CONF_PRODUCT)
            or inferred in OCEAN2_PRODUCTS
        )
        self.product = inferred if self._infer_product else conf[CONF_PRODUCT]
        self.link = create_link(
            hass, entry, {**conf, CONF_PRODUCT: self.product},
            word_order_for_product(self.product)
        )
        self.platforms_loaded = False
        self._product_reload_scheduled = False
        self.firmware_version: tuple[int, ...] | None = None
        self._firmware_loaded = False
        self._capability_reload_scheduled = False

        self._data_cache: dict[int, object] = {}
        self._control_lock = asyncio.Lock()
        self._stream_role = None
        self._stream_group_id = None
        self._stream_system_values = {}
        self._cursor = 0
        self._heartbeat_task: asyncio.Task | None = None
        self._connection_task: asyncio.Task | None = None
        self._reconnecting = False
        self._last_response = monotonic()
        self._display_version: str | None = None
        self._applied_serial: str | None = None
        scan_seconds = conf.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        self._response_timeout = scan_seconds * RESPONSE_TIMEOUT_MULTIPLIER
        self._partition_count = max(1, min(scan_seconds, 60))
        self._configure_registers()

        self.device_info = DeviceInfo(
            identifiers={(DOMAIN, key)},
            name=f"{self.product} Modbus {self.host}",
            manufacturer="EcoFlow",
            model=self.product,
        )
        if self.serial:
            self.device_info["serial_number"] = self.serial

        super().__init__(
            hass,
            LOGGER,
            name=f"EcoFlow Modbus {key}",
            update_interval=timedelta(
                seconds=scan_seconds / len(self._partitions)
            ),
        )

    def _configure_registers(self) -> None:
        """Rebuild the polling groups for the identified product."""
        self.registers = filter_registers(self.product, self.firmware_version)
        # Build capabilities before visibility separates SYSTEM and UNIT entities.
        supported = {reg["offset"]: reg for reg in self.registers}
        self._write_dependencies = {
            offset: (supported[enable_offset], enabled_value)
            for offset, (enable_offset, enabled_value) in NUMBER_ENABLE_DEPENDENCIES.items()
            if offset in supported and enable_offset in supported
        }
        self._enable_offsets = {reg["offset"] for reg, _ in self._write_dependencies.values()}
        self._confirmed_enable_values = {}
        self._poll_registers = [r for r in self.registers if r.get("permission") != "W"]
        self._system_offsets = {r["offset"] for r in self.registers
                                if r.get("region", "").startswith("S")}
        blocks = build_read_blocks(self._poll_registers)
        partitions = [[] for _ in range(self._partition_count)]
        for index, block in enumerate(blocks):
            partitions[index % self._partition_count].extend(block)
        self._partitions = [group for group in partitions if group]
        self._cursor = 0
        # Identification can change the number of blocks after setup too.
        self.update_interval = timedelta(
            seconds=self.conf.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
            / len(self._partitions)
        )
        LOGGER.debug("Polling %s: %d readable points in %d blocks across %d partitions",
                     self.product, len(self._poll_registers), len(blocks), len(self._partitions))

    def control_enabled(self, offset):
        """Check a supported control dependency using confirmed device state."""
        dependency = self._write_dependencies.get(offset)
        if dependency is None:
            return True
        reg, enabled_value = dependency
        value = self._confirmed_enable_values.get(reg["offset"])
        return not self._reconnecting and type(value) is int and value == enabled_value

    def _record_enable_values(self, regs, result):
        """A requested enable point with no valid reply becomes unknown."""
        for reg in regs:
            offset = reg["offset"]
            if offset in self._enable_offsets:
                value = result.get(offset)
                self._confirmed_enable_values[offset] = (
                    value if not self._reconnecting
                    and type(value) is int and value in (0, 1) else None
                )

    async def _async_read_partition(self, partition):
        try:
            result = await self.link.read_all(partition)
        except Exception:
            LOGGER.debug("Modbus poll failed", exc_info=True)
            result = {}
        self._record_enable_values(partition, result)
        return result

    def serial_number(self, data=None) -> str | None:
        """Serial from mDNS config, else from the SN register value."""
        if self.serial:
            return self.serial
        if data is None:
            data = self._data_cache
        if data:
            value = data.get(0x0003)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return None

    async def _read_serial_from_device(self) -> str or None:
        """Read the SN register directly, independent of the product filter."""
        probe = {"offset": 0x0003, "dtype": "STRING", "length": 8}
        try:
            value = await self.link.read_one(probe)
        except Exception:
            value = None
        if isinstance(value, str) and value.strip():
            return value.strip()
        return None

    def _firmware_version(self, data) -> str | None:
        """Format the UINT32 firmware register as a.b.c.d, if loaded."""
        if not data:
            return None
        value = data.get(0x000B)
        if isinstance(value, int) and not isinstance(value, bool):
            return ".".join(
                str((value >> shift) & 0xFF) for shift in (24, 16, 8, 0)
            )
        return None

    async def _load_firmware_version(self) -> None:
        """Read 0x000B before the first poll so capabilities are correct."""
        probe = {"offset": 0x000B, "dtype": "UINT32"}
        try:
            value = await self.link.read_one(probe)
        except Exception:
            return
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            self._last_response = monotonic()
            self._data_cache[0x000B] = value
            self._apply_firmware_version(value)

    def _apply_firmware_version(self, value) -> None:
        """Recompute capabilities when the main firmware version changes."""
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            return
        version = tuple((value >> shift) & 0xFF for shift in (24, 16, 8, 0))
        if version == self.firmware_version:
            return
        self.firmware_version = version
        self._firmware_loaded = True
        before = {reg["offset"] for reg in self.registers}
        self._configure_registers()
        after = {reg["offset"] for reg in self.registers}
        LOGGER.info("Firmware %s capabilities: %d points",
                    ".".join(str(part) for part in version), len(after))
        if (self.platforms_loaded and before != after
                and not self._capability_reload_scheduled):
            self._capability_reload_scheduled = True
            self.hass.config_entries.async_schedule_reload(
                self.entry.entry_id
            )

    async def async_refresh_device_display(self) -> None:
        """Fill device info: product name-SNlast four digits name, model and firmware.

        Devices exist only after their first entity has been created, so this
        runs after the platforms have been forwarded.
        """
        dev_reg = dr.async_get(self.hass)
        devices = dr.async_entries_for_config_entry(dev_reg, self.entry.entry_id)
        if not devices:
            return
        device = devices[0]
        serial = self.serial_number(self._data_cache)
        updates = {"model": self.product}
        firmware = self._firmware_version(self._data_cache)
        if firmware:
            updates["sw_version"] = firmware
        if serial:
            display_name = f"{self.product}-{serial[-4:]}"
            updates["name"] = display_name
            updates["serial_number"] = serial
            # Entry title shows product + SN tail as well, with the host
            # appended so entry and device names stay distinct.
            entry_title = f"{self.product}-{serial[-4:]} ({self.host})"
            if self.entry is not None and self.entry.title != entry_title:
                self.hass.config_entries.async_update_entry(
                    self.entry, title=entry_title
                )
        dev_reg.async_update_device(device.id, **updates)

    async def async_start_connection_monitor(self) -> None:
        """Watch actual replies independently of HA polling/backoff."""
        if self._connection_task is None:
            self._connection_task = asyncio.create_task(self._connection_loop())

    async def _check_connection(self) -> float:
        """Check the deadline and perform at most one recovery attempt."""
        last_response = max(self._last_response, self.link.last_response)
        remaining = self._response_timeout - (monotonic() - last_response)
        if not self._reconnecting and remaining > 0:
            return min(1, remaining)
        if not self._reconnecting:
            self._reconnecting = True
            self._confirmed_enable_values.clear()
            self._stream_system_values.clear()
            self._stream_role = None
            self._stream_group_id = None
            LOGGER.warning("No Modbus response from %s for %ss; reconnecting",
                           self.host, self._response_timeout)
            self.async_set_update_error(UpdateFailed("Device response timeout"))
        try:
            await self.link.reconnect()
        except Exception:
            LOGGER.debug("Modbus reconnect failed for %s", self.host, exc_info=True)
            return RECONNECT_INTERVAL_S
        self._last_response = monotonic()
        self._reconnecting = False
        LOGGER.info("Modbus connection restored for %s", self.host)
        await self.async_request_refresh()
        return 1

    async def _connection_loop(self) -> None:
        while True:
            await asyncio.sleep(await self._check_connection())

    async def async_start_heartbeat(self) -> None:
        """Write the keep-alive register every HEARTBEAT_INTERVAL_S seconds."""
        if self._heartbeat_task is not None:
            return

        async def _loop() -> None:
            while True:
                await asyncio.sleep(HEARTBEAT_INTERVAL_S)
                if self._reconnecting:
                    continue
                try:
                    await self.link.write_value(HEARTBEAT_OFFSET, "UINT16", 1)
                except Exception:  # noqa: BLE001 - a missed beat must not kill the loop
                    LOGGER.debug("heartbeat write failed", exc_info=True)

        self._heartbeat_task = asyncio.create_task(_loop())

    async def _async_update_data(self):
        if self._reconnecting:
            raise UpdateFailed("Reconnecting to device")
        # Resolve identity before reading product-specific registers or
        # creating entities, including legacy manual entries without an SN.
        if not self._serial_loaded:
            fetched = await self._read_serial_from_device()
            if fetched:
                self._last_response = monotonic()
                self.serial = fetched
                self._serial_loaded = True
        serial = self.serial_number(self._data_cache)
        product_changed = False
        product = product_from_serial(serial)
        if self._infer_product or product in OCEAN2_PRODUCTS:
            self._infer_product = True
            if product != self.product:
                self.product = product
                self.link.word_order = word_order_for_product(product)
                self.link.product = product
                self._configure_registers()
                self._data_cache.clear()
                self.device_info["model"] = product
                self.device_info["name"] = f"{product} Modbus {self.host}"
                product_changed = True
        identity = {}
        if serial and self.entry.data.get("serial") != serial:
            identity["serial"] = serial
        if self._infer_product and self.entry.data.get(CONF_PRODUCT) != self.product:
            identity[CONF_PRODUCT] = self.product
        if identity:
            self.hass.config_entries.async_update_entry(
                self.entry, data={**self.entry.data, **identity}
            )
        if (product_changed and self.platforms_loaded
                and not self._product_reload_scheduled):
            # If SN becomes readable only after setup, reload the platforms
            # once so the new register set is created and old points pruned.
            self._product_reload_scheduled = True
            self.hass.config_entries.async_schedule_reload(self.entry.entry_id)
        if not self._firmware_loaded:
            await self._load_firmware_version()
        partition = self._partitions[self._cursor]
        self._cursor = (self._cursor + 1) % len(self._partitions)
        if self._enable_offsets.intersection(reg["offset"] for reg in partition):
            # Do not publish a pre-write switch reading after a related write.
            async with self._control_lock:
                result = await self._async_read_partition(partition)
        else:
            result = await self._async_read_partition(partition)
        if any(value is not None for value in result.values()):
            self._last_response = self.link.last_response
        elif (monotonic() - max(self._last_response, self.link.last_response)
              >= self._response_timeout):
            raise UpdateFailed("Device response timeout")
        if self._reconnecting:
            raise UpdateFailed("Reconnecting to device")
        self._update_stream_system_values(result)
        for offset, value in result.items():
            if value is not None:
                self._data_cache[offset] = value
        firmware_value = self._data_cache.get(0x000B)
        if isinstance(firmware_value, int) and not isinstance(firmware_value, bool):
            self._apply_firmware_version(firmware_value)
        firmware = self._firmware_version(self._data_cache)
        serial = self.serial_number(self._data_cache)
        if (firmware and firmware != self._display_version) or (
            serial and serial != self._applied_serial
        ):
            self._display_version = firmware or self._display_version
            self._applied_serial = serial or self._applied_serial
            try:
                await self.async_refresh_device_display()
            except Exception:  # noqa: BLE001 - registry hiccups must not fail a poll
                LOGGER.debug("device display refresh failed", exc_info=True)
        return dict(self._data_cache)

    def _update_stream_system_values(self, result):
        """Only publish readings collected during the current master tenure."""
        group_changed = False
        if SYSTEM_GROUP_OFFSET in result:
            value = result[SYSTEM_GROUP_OFFSET]
            group = value if type(value) is int and 0 < value <= 0xFFFFFFFF else None
            if group != self._stream_group_id:
                group_changed = True
                self._stream_group_id = group
                self._stream_system_values.clear()
        role = result.get(0x1001)
        if type(role) is int and role in (0, 1) and role != self._stream_role:
            self._stream_role = role
            self._stream_system_values.clear()
        if self._stream_role == 1 and not group_changed:
            for offset, value in result.items():
                if offset in self._system_offsets and value is not None:
                    self._stream_system_values[offset] = value

    async def async_write(self, offset, dtype, value, length=8):
        if self._reconnecting:
            raise UpdateFailed("Reconnecting to device")
        if offset in self._write_dependencies or offset in self._enable_offsets:
            async with self._control_lock:
                if self._reconnecting:
                    raise UpdateFailed("Reconnecting to device")
                await self._async_write_register(offset, dtype, value, length)
        else:
            await self._async_write_register(offset, dtype, value, length)

    def _apply_readback(self, reg, value):
        offset = reg["offset"]
        self._record_enable_values([reg], {offset: value})
        if value is not None:
            self._last_response = monotonic()
            self._data_cache[offset] = value
            self._update_stream_system_values({offset: value})
        self.data = dict(self._data_cache)
        self.async_update_listeners()

    async def _async_write_register(self, offset, dtype, value, length):
        dependency = self._write_dependencies.get(offset)
        if dependency is not None:
            enable_reg, enabled_value = dependency
            try:
                enabled = await self.link.read_one(enable_reg)
            except Exception as error:
                self._apply_readback(enable_reg, None)
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="backup_reserve_state_unknown",
                ) from error
            self._apply_readback(enable_reg, enabled)
            if self._reconnecting:
                raise UpdateFailed("Reconnecting to device")
            if type(enabled) is not int or enabled != enabled_value:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key=(
                        "backup_reserve_disabled" if type(enabled) is int and enabled == 0
                        else "backup_reserve_state_unknown"
                    ),
                )
        reg = next((r for r in self._poll_registers if r["offset"] == offset), None)
        if offset in self._enable_offsets:
            # A write acknowledgement alone must not unlock the dependent control.
            self._apply_readback(reg, None)
        try:
            await self.link.write_value(offset, dtype, value, length)
        except Exception as err:  # noqa: BLE001
            raise HomeAssistantError(f"写入 {hex(offset)} 失败：{err}") from err
        # Reflect the new value using the full poll table, even for virtual entities.
        if reg is not None:
            # 写入按高字在前发送，设备回的镜像也是这个顺序；
            # 立刻按轮询字序解码会得到 65536 倍的假值，所以这里显式用写入字序。
            try:
                new_value = await self.link.read_one(
                    reg, word_order=HIGH_WORD_FIRST
                )
            except BaseException:
                if offset in self._enable_offsets:
                    self._apply_readback(reg, None)
                raise
            if new_value is not None or offset in self._enable_offsets:
                self._apply_readback(reg, new_value)

    async def async_close(self):
        tasks = [task for task in (self._heartbeat_task, self._connection_task)
                 if task is not None]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._heartbeat_task = None
        self._connection_task = None
        if self.link is not None:
            await self.link.close()
