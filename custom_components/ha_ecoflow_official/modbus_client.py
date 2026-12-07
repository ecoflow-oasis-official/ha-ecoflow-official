"""Pure-pymodbus Modbus TCP client with EcoFlow word-order encoding.

This module has no Home Assistant imports so it can be tested standalone
against the simulator. Multi-word reads use the product's word order;
writes use the standard Modbus high-word-first order. JT321 reads CDAB
(low word first) but its write handler expects high-word-first.
"""

import logging
from inspect import signature
import struct
import threading
from time import monotonic

from pymodbus.client import ModbusTcpClient
from pymodbus.exceptions import ConnectionException, ModbusIOException
from pymodbus.pdu import ExceptionResponse

from .const import (
    CONF_ADDRESS_OFFSET,
    CONF_UNIT_ID,
    DEFAULT_ADDRESS_OFFSET,
    DEFAULT_UNIT_ID,
    RECONNECT_INTERVAL_S,
    RECONNECT_PROBE_OFFSET,
)

LOGGER = logging.getLogger(__name__)

# Pymodbus 3.10 renamed slave to device_id. Inspect once, before any I/O:
# retrying a failed write with another signature could duplicate a command.
_DEVICE_ID_PARAMETER = (
    "device_id" if "device_id" in signature(ModbusTcpClient.read_holding_registers).parameters
    else "slave"
)

WORD_COUNT = {
    "UINT16": 1,
    "INT16": 1,
    "UINT32": 2,
    "INT32": 2,
    "FLOAT": 2,
}

# Multi-word word order. "low_word_first" is CDAB: the low word occupies the
# first register, while each register keeps the Modbus big-endian bytes. It
# applies to UINT32, INT32 and FLOAT.
HIGH_WORD_FIRST = "high_word_first"
LOW_WORD_FIRST = "low_word_first"


def word_count(dtype, length=8):
    if dtype == "STRING":
        return length or 8
    return WORD_COUNT.get(dtype, 1)


def build_read_blocks(regs):
    """Group adjacent readable points, without gaps or splitting a value.

    FC03 permits at most 125 words. Unsupported addresses and write-only
    points must never be included just to bridge two readable ranges.
    """
    blocks = []
    start = end = -1
    for reg in sorted((r for r in regs if r.get("permission") != "W"),
                      key=lambda r: r["offset"]):
        offset = reg["offset"]
        count = word_count(reg["dtype"], reg.get("length", 8))
        if not 1 <= count <= 125:
            raise ValueError(f"Invalid FC03 word count: {count}")
        if offset != end or offset + count - start > 125:
            blocks.append([])
            start = offset
        blocks[-1].append(reg)
        end = offset + count
    return blocks


def block_range(block):
    """Return the start and word count of a planned block."""
    first, last = block[0], block[-1]
    return first["offset"], (last["offset"] - first["offset"]
                             + word_count(last["dtype"], last.get("length", 8)))


def decode_block(block, words, word_order=HIGH_WORD_FIRST):
    """Decode each point from its own slice of a validated block response."""
    start, count = block_range(block)
    if len(words) != count:
        raise ValueError("Incomplete Modbus block response")
    return {
        reg["offset"]: decode_value(
            reg["dtype"],
            words[reg["offset"] - start:reg["offset"] - start
                  + word_count(reg["dtype"], reg.get("length", 8))],
            reg.get("length", 8),
            word_order,
        )
        for reg in block
    }


def encode_value(dtype, value, length=8, word_order=HIGH_WORD_FIRST):
    """Encode a python value into Modbus words (EcoFlow word order)."""
    if dtype == "UINT16":
        return [int(value) & 0xFFFF]
    if dtype == "INT16":
        return [struct.unpack(">H", struct.pack(">h", int(value)))[0]]
    if dtype == "UINT32":
        v = int(value) & 0xFFFFFFFF
        hi, lo = (v >> 16) & 0xFFFF, v & 0xFFFF
        return [lo, hi] if word_order == LOW_WORD_FIRST else [hi, lo]
    if dtype == "INT32":
        hi, lo = struct.unpack(">HH", struct.pack(">i", int(value)))
        return [lo, hi] if word_order == LOW_WORD_FIRST else [hi, lo]
    if dtype == "FLOAT":
        hi, lo = struct.unpack(">HH", struct.pack(">f", float(value)))
        return [lo, hi] if word_order == LOW_WORD_FIRST else [hi, lo]
    if dtype == "STRING":
        n = length or 8
        raw = str(value).encode("ascii", errors="replace")[: n * 2]
        raw = raw.ljust(n * 2, b"\x00")
        words = []
        for i in range(0, n * 2, 2):
            words.append((raw[i] << 8) | raw[i + 1])
        return words[:n]
    return [int(value) & 0xFFFF]


def decode_value(dtype, words, length=8, word_order=HIGH_WORD_FIRST):
    """Decode Modbus words into a python value (EcoFlow word order)."""
    if not words:
        return None
    if dtype == "UINT16":
        return words[0]
    if dtype == "INT16":
        return struct.unpack(">h", struct.pack(">H", words[0]))[0]
    if dtype == "UINT32":
        if len(words) < 2:
            return None
        if word_order == LOW_WORD_FIRST:
            return (words[1] << 16) | words[0]
        return (words[0] << 16) | words[1]
    if dtype == "INT32":
        if len(words) < 2:
            return None
        if word_order == LOW_WORD_FIRST:
            words = (words[1], words[0])
        return struct.unpack(">i", struct.pack(">HH", words[0], words[1]))[0]
    if dtype == "FLOAT":
        if len(words) < 2:
            return None
        if word_order == LOW_WORD_FIRST:
            words = (words[1], words[0])
        return round(struct.unpack(">f", struct.pack(">HH", words[0], words[1]))[0], 4)
    if dtype == "STRING":
        n = length or 8
        chars = []
        for w in words[:n]:
            chars.append(chr((w >> 8) & 0xFF))
            chars.append(chr(w & 0xFF))
        return "".join(chars).rstrip("\x00")
    return words[0]


class ModbusWriteError(RuntimeError):
    """写请求没有被设备接受。"""


class ModbusClient:
    """Synchronous Modbus TCP client guarded by a lock.

    Sync pymodbus calls run inside Home Assistant's executor, but the
    lock keeps concurrent reads/writes from interleaving on the socket.
    """

    # JT321 固件（fcr_modbus.c）在连接空闲 5 秒后会主动断开 TCP。
    # 半开连接上 _client.connected 仍为 True，发请求必然失败，所以要提前重建。
    # 其他产品不会主动断链，保持原来的连接复用行为。
    IDLE_RECONNECT_S = 4.0
    IDLE_RECONNECT_PRODUCTS = frozenset({"PowerOcean Single Phase"})
    product = None

    def __init__(self, conf):
        host = conf["host"]
        port = conf.get("port", 502)
        self.unit_id = conf.get(CONF_UNIT_ID, DEFAULT_UNIT_ID)
        self.address_offset = conf.get(CONF_ADDRESS_OFFSET, DEFAULT_ADDRESS_OFFSET)
        self.word_order = conf.get(
            "word_order", HIGH_WORD_FIRST
        )
        self.product = conf.get("product")
        self._lock = threading.Lock()
        self._interrupt_poll = threading.Event()
        self._single_read_blocks = set()
        self.last_response = monotonic()
        self._client = ModbusTcpClient(
            host=host, port=port, timeout=RECONNECT_INTERVAL_S, retries=0
        )

    @property
    def host(self):
        return self._client.comm_params.host

    @property
    def port(self):
        return self._client.comm_params.port

    def _ensure_connected(self):
        last = getattr(self, "last_response", None)
        if (
            self.product in self.IDLE_RECONNECT_PRODUCTS
            and self._client.connected
            and last is not None
            and monotonic() - last > self.IDLE_RECONNECT_S
        ):
            # 空闲超过设备断链阈值，先主动关闭，避免在半开连接上发请求
            self._client.close()
        if not self._client.connected:
            if not self._client.connect():
                raise ConnectionException(
                    f"Cannot connect to {self.host}:{self.port}"
                )

    def _pdu_address(self, offset):
        return offset + self.address_offset

    def _record_response(self, result):
        """Record a device reply, excluding locally generated I/O errors."""
        if result is None:
            return False
        if result.isError():
            if not isinstance(result, ExceptionResponse) or not result.exception_code:
                return False
        self.last_response = monotonic()
        return True

    def _read_response(self, offset, count):
        """Read a raw reply with the client lock already held."""
        self._ensure_connected()
        address = self._pdu_address(offset)
        try:
            result = self._client.read_holding_registers(
                address, count=count, **{_DEVICE_ID_PARAMETER: self.unit_id}
            )
        except (ConnectionException, ModbusIOException):
            self._client.close()
            return None
        if result is not None and not result.isError():
            if len(result.registers) != count:
                LOGGER.debug("Unexpected register count at %s: %s", hex(address), result)
                return None
        if not self._record_response(result):
            LOGGER.debug("No valid read response at %s: %s", hex(address), result)
            return None
        return result

    def read_one(self, reg, word_order=None):
        """Read a single register definition, return decoded value or None.

        word_order lets a caller decode with a different order than the polling
        order, e.g. right after a write whose payload used another order.
        """
        count = word_count(reg["dtype"], reg.get("length", 8))
        with self._lock:
            result = self._read_response(reg["offset"], count)
        if result is None:
            return None
        if result.isError():
            LOGGER.debug("Read error at offset %s: %s", hex(reg["offset"]), result)
            return None
        return decode_value(
            reg["dtype"], result.registers, reg.get("length", 8),
            word_order or self.word_order,
        )

    def read_all(self, regs):
        """Read adjacent points together; remember device refusals per link."""
        data = {}
        started = monotonic()
        pending = list(reversed(build_read_blocks(regs)))
        while pending:
            if self._interrupt_poll.is_set():
                break
            block = pending.pop()
            offset, count = block_range(block)
            if len(block) > 1 and (offset, count) in self._single_read_blocks:
                pending.extend([reg] for reg in reversed(block))
                continue
            try:
                with self._lock:
                    result = self._read_response(offset, count)
            except ConnectionException:
                break
            if result is not None and result.isError() and len(block) > 1:
                self._single_read_blocks.add((offset, count))
                pending.extend([reg] for reg in reversed(block))
                continue
            if result is not None and not result.isError():
                data.update(decode_block(block, result.registers,
                                         self.word_order))
            else:
                data.update((reg["offset"], None) for reg in block)
            if result is None and (not self._client.connected
                                   or monotonic() - started >= RECONNECT_INTERVAL_S):
                break
        return data

    def write_value(self, offset, dtype, value, length=8):
        """Write a value using the standard Modbus high-word-first order."""
        address = self._pdu_address(offset)
        # JT321 reads multi-word values low-word-first, but its write handler
        # parses the standard Modbus high-word-first order.
        words = encode_value(dtype, value, length, HIGH_WORD_FIRST)
        with self._lock:
            self._ensure_connected()
            try:
                if len(words) == 1:
                    result = self._client.write_register(
                        address, words[0], **{_DEVICE_ID_PARAMETER: self.unit_id}
                    )
                else:
                    result = self._client.write_registers(
                        address, words, **{_DEVICE_ID_PARAMETER: self.unit_id}
                    )
            except (ConnectionException, ModbusIOException):
                self._client.close()
                raise
            received = self._record_response(result)
        if not received:
            raise ModbusWriteError(
                f"Write failed at {hex(address)}: 无响应，连接可能已被设备断开"
                " （JT321 空闲 5 秒会主动断链）"
            )
        if result.isError():
            raise ModbusWriteError(f"Write failed at {hex(address)}: 被设备拒绝 {result}")

    def reconnect(self):
        """Discard a stale socket and require a real Modbus reply to recover."""
        self._interrupt_poll.set()
        try:
            with self._lock:
                self._client.close()
                result = self._read_response(RECONNECT_PROBE_OFFSET, word_count("UINT32"))
                if result is None:
                    raise ConnectionException("No response to reconnect probe")
                if result.isError():
                    # Refusing a register is distinct from not answering at all.
                    LOGGER.debug("Reconnect probe received a device exception: %s", result)
        finally:
            self._interrupt_poll.clear()

    def close(self):
        self._interrupt_poll.set()
        with self._lock:
            self._client.close()
