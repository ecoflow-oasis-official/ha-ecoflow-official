"""Constants for the EcoFlow Modbus integration."""

DOMAIN = "ha_ecoflow_official"
CONF_SYSTEM_ID = "system_id"
DEFAULT_SYSTEM_ID = "default"
SYSTEM_ENTRY = "stream_system"
SYSTEM_NAME = "EcoFLow STREAM System"
SYSTEM_GROUP_OFFSET = 0x1004
SYSTEM_ENTITY_KEY = "system_entity_key"
DEVICE_GROUP_ID = "device_group_id"
SYSTEM_NUMBER = "system_number"
PLATFORMS = ["sensor", "number", "select", "switch", "button"]

CONF_UNIT_ID = "unit_id"
CONF_PRODUCT = "product"
CONF_SCAN_INTERVAL = "scan_interval"
CONF_ADDRESS_OFFSET = "address_offset"

DEFAULT_PORT = 502
DEFAULT_UNIT_ID = 1
DEFAULT_SCAN_INTERVAL = 5
DEFAULT_ADDRESS_OFFSET = 40001


# Per-request timeout for Modbus calls (seconds)
LOCAL_MODBUS_TIMEOUT_S = 5
RECONNECT_INTERVAL_S = 3
RESPONSE_TIMEOUT_MULTIPLIER = 3

# UTC is a UINT32 register supported by every product, unlike protocol version.
RECONNECT_PROBE_OFFSET = 0x0201

# Heartbeat: the integration writes the keep-alive register itself, every
# HEARTBEAT_INTERVAL_S seconds (the protocol requires one within 60s).
HEARTBEAT_OFFSET = 0x025F
HEARTBEAT_INTERVAL_S = 20

# Registers that must NOT be exposed as entities.
EXCLUDED_OFFSETS = {0x025F}  # heartbeat (integration-managed keep-alive)

# Registers rendered as one-shot buttons: offset -> value written on press
BUTTON_WRITES = {}

# Registers rendered as toggles: offset -> (value when ON, value when OFF)
SWITCHES = {
    0x2403: (1, 0),  # Bypass AC1 switch
    0x2406: (1, 0),  # Bypass AC2 switch
    0x2409: (1, 0),  # Bypass AC3 switch
    0x0278: (1, 0),  # Force off-grid (AU)
    0x0276: (1, 2),  # Soft start switch (AU): 1=on, 2=off
}

# Registers rendered as dropdowns: offset -> {value: label}
SELECTS = {
    0x0218: {0: "Limited mode", 1: "Unlimited mode", 2: "Percentage limit"},
    0x0263: {0: "Remote", 1: "Local"},
    0x0277: {0: "Allow charge & discharge", 1: "Charge disabled",
             2: "Discharge disabled", 3: "Both disabled"},
    0x022D: {1: "Self-use", 2: "AI mode"},
    0x0275: {0: "Self-use", 1: "System power", 2: "Inverter power",
             3: "Battery power"},
    0x1610: {0: "None", 1: "Battery point", 2: "Meter point",
             3: "Inverter point", 4: "Grid port point"},
}

# Stable HA option keys are separate from the numeric Modbus protocol values.
SELECT_OPTION_KEYS = {
    0x1610: {
        0: "none", 1: "battery_point", 2: "meter_point",
        3: "inverter_point", 4: "grid_port_point",
    },
}

# Entity categories by register offset. A category only moves an entity to the
# device page's Diagnostic/Configuration section; nothing is hidden or removed.
# Identity, rated values, capabilities, fault/error codes and pack details.
DIAGNOSTIC_OFFSETS = frozenset({
    0x0000, 0x0001, 0x0002, 0x0003, 0x000B, 0x000E,  # Protocol, phase type, IDs, firmware.
    0x0200, 0x0201, 0x0205,  # Grid code, device clock and time zone.
    0x020F, 0x0211, 0x0213,  # Rated power and raw status words.
    0x0221, 0x0223, 0x0227, 0x0260,  # Max active power, full capacity, feed-in cap.
    *range(0x0266, 0x026A), 0x0270, 0x0271,  # Rated and reactive power limits, PF limits.
    0x0272, 0x0273, 0x1400, 0x1401,  # Charge/discharge capability.
    *range(0x0800, 0x0815),  # System fault count and codes.
    0x0820, 0x1000, 0x1001, 0x1002, 0x1004,  # Pack/device counts, master flag, group.
    *range(0x2010, 0x201B),  # Device error count and codes.
    0x2202, 0x2204, 0x2206, 0x2207,  # Cell temperature/voltage extremes.
    *range(0x2300, 0x230C),  # Pack SOH.
    *range(0x2310, 0x2369, 8),  # Pack SNs.
})
# Diagnostic points rarely needed day to day: created disabled on new installs
# (existing entities keep their state; users can enable any of them).
DISABLED_BY_DEFAULT_OFFSETS = frozenset({
    0x0000, 0x0002, 0x000E,  # Protocol version, product number, manufacturer.
    0x0201, 0x0205,  # Device clock and time zone.
    0x0267, 0x0268, 0x0269, 0x0270, 0x0271,  # Apparent/reactive limits, PF limits.
    *range(0x0802, 0x0815),  # System fault codes 2-20 (count and code 1 stay).
    *range(0x2012, 0x201B),  # Device error codes 2-10 (count and code 1 stay).
    *range(0x2310, 0x2369, 8),  # Pack SNs.
})
# Settings rather than controls: limits, grid setup and device housekeeping.
# Setpoints, the control point and bypass switches stay primary controls.
CONFIG_OFFSETS = frozenset({
    0x000D, 0x1003,  # Communication address, host election priority.
    0x0217, 0x2200, 0x2201,  # Backup reserve, SOC lower/upper limit.
    0x0218, 0x0219, 0x023C,  # Grid feed-in mode, max feed-in power, feed-in %.
    0x021B, 0x021C,  # Breaker capacity, LED brightness.
    0x0263,  # Battery control mode.
    *range(0x1600, 0x1610, 2),  # Eight power limits.
})
