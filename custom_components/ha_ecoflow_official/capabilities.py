"""Firmware capability gates for JT321 / PowerOcean families."""

from .registers_schema import REGISTERS

# PowerOcean Single Phase: firmware 6.49 and older has no V2 points.
V2_MIN_FIRMWARE = (6, 52, 0, 0)
V2_ONLY_OFFSETS = frozenset(
    reg["offset"]
    for reg in REGISTERS
    if "PowerOcean Single Phase" in reg.get("products", [])
    and "PowerOcean" not in reg.get("products", [])
)

# PowerOcean: the old 5.1 partition lacks these points.
POWEROCEAN_HIDDEN_5_1 = frozenset({
    0x0274,  # Inverter active output percentage
    0x0275,  # VPP control mode (AU)
    0x0276,  # Soft start switch (AU)
    0x0277,  # Battery power switch (AU)
    0x0278,  # Force off-grid (AU)
})

# PowerOcean: listed by the shared table but absent from the device.
POWEROCEAN_UNSUPPORTED_OFFSETS = frozenset({
    0x022D,  # System operation mode
    0x1200,  # Home consumption (total)
    0x1202,  # Home consumption (today)
})


def firmware_supports_v2(version):
    """Return True when the main firmware version includes the V2 points."""
    if version is None:
        return False
    try:
        return tuple(version) >= V2_MIN_FIRMWARE
    except TypeError:
        return False


def powerocean_hidden_offsets(version):
    """Return the PowerOcean points hidden on the 5.1 firmware branch."""
    if version and tuple(version[:2]) == (5, 1):
        return POWEROCEAN_HIDDEN_5_1
    return frozenset()