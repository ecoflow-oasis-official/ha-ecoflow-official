"""Diagnostics download for physical devices and STREAM systems."""

from __future__ import annotations

import re
from time import monotonic

from homeassistant.components.diagnostics import async_redact_data

from .const import CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL, DOMAIN, SYSTEM_ENTRY

REDACTED = "**REDACTED**"
# Config entry fields that identify the user's network or hardware.
TO_REDACT = {"host", "serial", "system_id", "device_group_id", "system_entity_key"}
# Register values that identify hardware: device/battery SNs and the group ID.
_IDENTIFYING_NAME = re.compile(r"\bSN\b|serial|group ID", re.IGNORECASE)


def _entry_info(entry):
    return {
        "title": REDACTED,
        "source": entry.source,
        "version": entry.version,
        "data": async_redact_data(dict(entry.data), TO_REDACT),
        "options": async_redact_data(dict(entry.options), TO_REDACT),
    }


def _registers(registers, values):
    """Cached values keyed by hex offset, with identifying values redacted."""
    names = {reg["offset"]: reg["name"] for reg in registers}
    result = {}
    for offset in sorted(values or {}):
        name = names.get(offset, "")
        value = values[offset]
        if _IDENTIFYING_NAME.search(name) and value not in (None, "", 0):
            value = REDACTED
        result[f"0x{offset:04X}"] = {"name": name, "value": value}
    return result


def _single_read_blocks(link):
    """Blocks the device rejected and that are now read point by point."""
    blocks = getattr(link, "_single_read_blocks", None)
    if blocks is None:
        blocks = getattr(getattr(link, "_client", None), "_single_read_blocks", None)
    return [f"0x{offset:04X}+{count}" for offset, count in sorted(blocks or ())]


def _device_diagnostics(coordinator):
    link = coordinator.link
    last_response = getattr(link, "last_response", None)
    return {
        "device": {
            "product": coordinator.product,
            "firmware": coordinator._firmware_version(coordinator._data_cache),
            "serial_known": coordinator.serial_number() is not None,
            "stream_role": coordinator._stream_role,
            "stream_group_known": coordinator._stream_group_id is not None,
            "link": type(link).__name__,
            "last_update_success": coordinator.last_update_success,
            "reconnecting": coordinator._reconnecting,
            "seconds_since_response": (
                round(monotonic() - last_response, 1)
                if isinstance(last_response, (int, float)) else None
            ),
            "scan_interval": coordinator.conf.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
            "readable_points": len(coordinator._poll_registers),
            "partitions": len(coordinator._partitions),
            "single_read_blocks": _single_read_blocks(link),
        },
        "registers": _registers(coordinator.registers, coordinator._data_cache),
    }


def _system_diagnostics(system):
    return {
        "system": {
            "number": system.number,
            "members": len(system.members),
            "has_active_master": system.active_master is not None,
            "last_update_success": system.last_update_success,
            "platforms_loaded": system._entry_platforms_loaded,
        },
        "registers": _registers(system.registers, system.data),
    }


async def async_get_config_entry_diagnostics(hass, entry):
    """Return redacted runtime state for one config entry."""
    # entry.runtime_data where available, else the per-entry hass.data slot.
    coordinator = getattr(entry, "runtime_data", None)
    if coordinator is None:
        coordinator = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    result = {"entry": _entry_info(entry)}
    if coordinator is None:
        result["state"] = "not_loaded"
    elif entry.data.get(SYSTEM_ENTRY):
        result.update(_system_diagnostics(coordinator))
    else:
        result.update(_device_diagnostics(coordinator))
    return result
