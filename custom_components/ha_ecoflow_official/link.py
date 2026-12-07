"""Modbus link selection.

Follows the pattern of HA's built-in shared Modbus connection introduced in
Home Assistant 2026.9 (one connection per device endpoint, shared by every
integration that asks for the same endpoint):

- ``SharedModbusLink``   uses a unit on the shared connection when available.
- ``OwnClientLink``      uses the manifest-managed pymodbus client otherwise.

Whether the shared connection exists is decided once, when this module is
imported (same as the reference implementation): there is no runtime switch
and no fallback from one link to the other. A device that serves one Modbus
client at a time would treat a second socket as a second client, so sharing
the connection matters when several integrations talk to one inverter.
"""

from __future__ import annotations

import asyncio
import logging
from time import monotonic
from typing import Any, Protocol

from .const import (
    CONF_ADDRESS_OFFSET,
    CONF_UNIT_ID,
    DEFAULT_ADDRESS_OFFSET,
    DEFAULT_UNIT_ID,
    LOCAL_MODBUS_TIMEOUT_S,
    RECONNECT_INTERVAL_S,
    RECONNECT_PROBE_OFFSET,
)
from .modbus_client import (
    HIGH_WORD_FIRST,
    ModbusClient, block_range, build_read_blocks, decode_block,
    decode_value, encode_value, word_count,
)

LOGGER = logging.getLogger(__name__)

try:
    from homeassistant.components.modbus import (  # noqa: F401
        async_get_temporary_unit,
        async_get_unit,
    )
    from modbus_connection import (  # noqa: F401
        ModbusExceptionError,
        ModbusTcpParams,
    )

    HAS_SHARED_CONNECTION = True
except ImportError:
    HAS_SHARED_CONNECTION = False

# One budget for a whole poll: a few single timeouts, well short of the sum of
# one per request (same idea as the reference implementation).
_POLL_BUDGET_S = LOCAL_MODBUS_TIMEOUT_S * 4


class ModbusLink(Protocol):
    """What the coordinator needs from a Modbus link."""

    word_order: str
    product: str | None

    async def read_all(self, regs: list[dict]) -> dict[int, Any]: ...

    async def read_one(self, reg: dict, word_order: str | None = None) -> Any: ...

    async def write_value(
        self, offset: int, dtype: str, value: Any, length: int = 8
    ) -> None: ...

    @property
    def last_response(self) -> float: ...

    async def reconnect(self) -> None: ...

    async def close(self) -> None: ...


class OwnClientLink:
    """Manifest-managed synchronous pymodbus client, run via the executor."""

    def __init__(self, hass, conf: dict) -> None:
        self._hass = hass
        self._client = ModbusClient(conf)

    @property
    def last_response(self) -> float:
        return self._client.last_response

    @property
    def word_order(self) -> str:
        return self._client.word_order

    @word_order.setter
    def word_order(self, value: str) -> None:
        self._client.word_order = value

    @property
    def product(self) -> str | None:
        return self._client.product

    @product.setter
    def product(self, value: str | None) -> None:
        self._client.product = value

    async def reconnect(self) -> None:
        # Cancellation cannot stop a running executor thread. Drain it before
        # unload closes the client, so it cannot reopen a socket afterwards.
        job = asyncio.ensure_future(
            self._hass.async_add_executor_job(self._client.reconnect)
        )
        try:
            await asyncio.shield(job)
        except asyncio.CancelledError:
            try:
                await job
            except Exception:
                pass
            raise

    async def read_all(self, regs: list[dict]) -> dict[int, Any]:
        return await self._hass.async_add_executor_job(self._client.read_all, regs)

    async def read_one(self, reg: dict, word_order: str | None = None) -> Any:
        return await self._hass.async_add_executor_job(
            self._client.read_one, reg, word_order
        )

    async def write_value(
        self, offset: int, dtype: str, value: Any, length: int = 8
    ) -> None:
        await self._hass.async_add_executor_job(
            self._client.write_value, offset, dtype, value, length
        )

    async def close(self) -> None:
        await self._hass.async_add_executor_job(self._client.close)


class SharedModbusLink:
    """A unit on Home Assistant's shared Modbus connection.

    The connection belongs to the ``modbus`` integration: this link never
    opens or closes a socket of its own.
    """

    def __init__(self, hass, entry, conf: dict,
                 word_order: str = HIGH_WORD_FIRST) -> None:
        self._unit = async_get_unit(
            hass,
            entry,
            ModbusTcpParams(
                host=conf["host"], port=conf.get("port", 502)
            ),
            conf.get(CONF_UNIT_ID, DEFAULT_UNIT_ID),
        )
        self._address_offset = conf.get(
            CONF_ADDRESS_OFFSET, DEFAULT_ADDRESS_OFFSET
        )
        # One call sequence at a time so a poll, a heartbeat and a write
        # never interleave their requests on the shared connection.
        self._lock = asyncio.Lock()
        self._single_read_blocks = set()
        self.last_response = monotonic()
        self.word_order = word_order
        self.product = conf.get("product")

    async def reconnect(self) -> None:
        # Let in-flight I/O finish before recycling the shared transport.
        async with self._lock:
            async with asyncio.timeout(LOCAL_MODBUS_TIMEOUT_S):
                await self._unit.disconnect()
                try:
                    await self._read_words(
                        {"offset": RECONNECT_PROBE_OFFSET, "dtype": "UINT32"}
                    )
                except ModbusExceptionError as err:
                    # A device refusal still proves that the link is answering.
                    LOGGER.debug("Reconnect probe received a device exception: %s", err)

    def _address(self, offset: int) -> int:
        return offset + self._address_offset

    async def _read_words(self, reg: dict) -> list[int]:
        count = word_count(reg["dtype"], reg.get("length", 8))
        return await self._read_range(reg["offset"], count)

    async def _read_range(self, offset: int, count: int) -> list[int]:
        try:
            words = await self._unit.read_holding_registers(
                self._address(offset), count
            )
        except ModbusExceptionError:
            self.last_response = monotonic()
            raise
        if len(words) != count:
            raise RuntimeError(
                f"{len(words)} registers answered for {count} "
                f"at offset {offset:#06x}"
            )
        self.last_response = monotonic()
        return words

    async def read_one(self, reg: dict, word_order: str | None = None) -> Any:
        async with self._lock:
            async with asyncio.timeout(LOCAL_MODBUS_TIMEOUT_S):
                words = await self._read_words(reg)
        return decode_value(
            reg["dtype"], words, reg.get("length", 8),
            word_order or self.word_order,
        )

    async def read_all(self, regs: list[dict]) -> dict[int, Any]:
        data: dict[int, Any] = {}
        pending = list(reversed(build_read_blocks(regs)))
        async with self._lock:
            try:
                async with asyncio.timeout(_POLL_BUDGET_S):
                    while pending:
                        block = pending.pop()
                        offset, count = block_range(block)
                        if len(block) > 1 and (offset, count) in self._single_read_blocks:
                            pending.extend([reg] for reg in reversed(block))
                            continue
                        try:
                            async with asyncio.timeout(RECONNECT_INTERVAL_S):
                                words = await self._read_range(offset, count)
                            data.update(decode_block(
                                block, words, self.word_order))
                        except TimeoutError:
                            data.update((reg["offset"], None) for reg in block)
                            break
                        except ModbusExceptionError:
                            if len(block) > 1:
                                self._single_read_blocks.add((offset, count))
                                pending.extend([reg] for reg in reversed(block))
                            else:
                                data[offset] = None
                        except Exception:  # noqa: BLE001
                            data.update((reg["offset"], None) for reg in block)
            except TimeoutError:
                LOGGER.warning(
                    "Modbus poll exceeded its %.1fs budget", _POLL_BUDGET_S
                )
        return data

    async def write_value(
        self, offset: int, dtype: str, value: Any, length: int = 8
    ) -> None:
        # JT321 reads multi-word values low-word-first, but its write handler
        # parses the standard Modbus high-word-first order.
        words = encode_value(dtype, value, length, HIGH_WORD_FIRST)
        address = self._address(offset)
        async with self._lock:
            async with asyncio.timeout(LOCAL_MODBUS_TIMEOUT_S):
                try:
                    if len(words) == 1:
                        await self._unit.write_register(address, words[0])
                    else:
                        await self._unit.write_registers(address, words)
                except ModbusExceptionError:
                    self.last_response = monotonic()
                    raise
                self.last_response = monotonic()

    async def close(self) -> None:
        # The shared connection is owned by the modbus integration.
        pass


def create_link(hass, entry, conf: dict,
                word_order: str = HIGH_WORD_FIRST) -> ModbusLink:
    """Return the link this process uses for one config entry.

    A device already held on the shared connection with different link
    settings raises from ``async_get_unit`` and setup fails with it, exactly
    like the reference implementation.
    """
    if HAS_SHARED_CONNECTION:
        return SharedModbusLink(hass, entry, conf, word_order)
    link = OwnClientLink(hass, conf)
    link.word_order = word_order
    return link


async def probe_device(hass, conf: dict) -> tuple[bool, str | None]:
    """Check reachability and read identity during config flow.

    Uses a temporary unit on the shared connection when possible (so a device
    already held by another integration is shared rather than refused), else
    the manifest-managed client.
    """
    sn_probe = {"offset": 0x0003, "dtype": "STRING", "length": 8}
    # Protocol version (0x0000) is PowerOcean-only. Both SN and UTC are
    # supported by STREAM as well, and SN first also identifies the model.
    utc_probe = {"offset": RECONNECT_PROBE_OFFSET, "dtype": "UINT32"}
    probes = ((sn_probe, 8), (utc_probe, 2))
    if HAS_SHARED_CONNECTION:
        try:
            # Bound acquisition plus two separately bounded attempts. A timed
            # out SN request must leave time for the UTC fallback.
            async with asyncio.timeout(LOCAL_MODBUS_TIMEOUT_S * 3):
                async with async_get_temporary_unit(
                    hass,
                    ModbusTcpParams(
                        host=conf["host"], port=conf.get("port", 502)
                    ),
                    conf.get(CONF_UNIT_ID, DEFAULT_UNIT_ID),
                ) as unit:
                    for probe, count in probes:
                        try:
                            async with asyncio.timeout(LOCAL_MODBUS_TIMEOUT_S):
                                words = await unit.read_holding_registers(
                                    conf.get(CONF_ADDRESS_OFFSET, DEFAULT_ADDRESS_OFFSET)
                                    + probe["offset"], count)
                            if len(words) != count:
                                continue
                            serial = (decode_value("STRING", words, 8)
                                      if probe is sn_probe else None)
                            return True, (serial.strip() or None) if serial else None
                        except Exception:
                            LOGGER.debug("Discovery read failed at offset %#06x",
                                         probe["offset"], exc_info=True)
        except Exception:  # noqa: BLE001
            LOGGER.debug("Shared discovery connection failed", exc_info=True)
        return False, None
    client = ModbusClient(conf)
    try:
        for probe, _count in probes:
            try:
                value = await hass.async_add_executor_job(client.read_one, probe)
                if value is not None:
                    serial = value if probe is sn_probe else None
                    return True, (serial.strip() or None) if serial else None
            except Exception:
                LOGGER.debug("Discovery read failed at offset %#06x",
                             probe["offset"], exc_info=True)
        return False, None
    finally:
        await hass.async_add_executor_job(client.close)
