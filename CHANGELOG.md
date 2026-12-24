# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/),
and this project adheres to [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
- Add STREAM 3000 (`ES61`) with the same 92 Modbus points and virtual STREAM
  system support as STREAM 5000 and STREAM AC 5000.
- Add OCEAN 2 (RE1) and Ocean2 Plus Single-Phase (RE4) using the same
  259-point table. Identify both from their serial prefix and keep their
  entities on the corresponding physical device.
- For these two models, offer active power control points 0 through 4,
  signed targets and eight power limits. Selecting legacy control (0)
  returns control to the legacy path. A limit of 0 means 0 W; 2147483647
  clears that Modbus limit. Reactive power and PV limit settings are read-only.
- Support DELTA 3000 Gen4 (`D631`) and DELTA 3800 Gen4 (`D641`) through manual
  setup and mDNS discovery, with 75 protocol points per model. Keep all system and unit
  entities on the corresponding physical device.
- Add 12 D4 point definitions for meter power, battery operating status,
  grid controls, remaining times, USB and 4+8 port power, and device switches.
  Expose both grid controls as switches, translate the five battery states,
  and display remaining times in minutes (`min`).
- Read the firmware System group ID at Modbus 44101 (`0xAC45`) as UINT32.
  Group STREAM members by this ID while keeping it out of display names.
- Reuse the existing virtual system and route data/control to the current
  master's connection, updating the stored host/port/unit without recreating
  upper-level entities. Migrate linked temporary systems in place, retaining
  their entity/device identity; consolidate linked duplicate virtual entries
  into the established system, retaining its sensors and moving missing points.
- Prefix entity display names with protocol regions (`D1.`, `S1.`, etc.)
  in English, German, French, Italian, Dutch and Polish.
- Editable product profile table with multiple SN prefixes per model and
  longest-prefix matching for future model extensions.

### Changed
- Rename Delta4 (`D631`) to DELTA 3000 Gen4 and Delta4 Plus (`D641`) to
  DELTA 3800 Gen4 for SN-based identification and register product tags.
  Use the advertised mDNS model unchanged, matching register tags exactly.
- Require a confirmed enabled energy backup switch before editing the backup
  reserve ratio when the product supports both points. Show the ratio as
  unavailable while the switch is off or unknown, recheck the switch before
  writes, and preserve the stored ratio when energy backup is turned off.
- Remove inverter output and input power limit support from STREAM 5000 and
  STREAM AC 5000. Offsets `0x1608` and `0x160A` remain supported on Delta4 and
  Delta4 Plus. After updating, fully restart Home Assistant and manually delete
  the two old STREAM entities.
- Replace the bundled pymodbus and its global import-path override with the
  HA-managed `pymodbus>=3.8.3,<3.17.0` dependency, supporting Home Assistant
  2025.2 and newer. Use keyword `count` and detect the installed client's `slave`
  or `device_id` parameter before sending requests, so old and new HA library
  versions can coexist with this integration without retries or import overrides.
- Exclude unpatched pymodbus 3.7.4, which fails TCP recovery tests due to
  incomplete response handling; validate six supported library versions in CI,
  including 3.16.2. Keep 3.17 and 4.x excluded pending compatibility validation.
- Name virtual systems `EcoFLow STREAM System`, `EcoFLow STREAM System (2)`,
  and so on, using a saved display number independent of the firmware group ID.
  Migrate default entity ID prefixes to `ecoflow_stream_system_` and
  `ecoflow_stream_system_2_`; preserve custom IDs and internal unique IDs.
  References to migrated entity IDs in automations and dashboards need review.
- Batch adjacent readable registers into FC03 requests of at most 125 words,
  without crossing address gaps or reading write-only points. Keep each block
  together when spreading polling across the configured scan interval.
- Batch a complete STREAM 5000 / STREAM AC 5000 scan of 91 readable points
  into 29 block requests with the current register schema. Both the
  shared HA connection and standalone client remember rejected blocks and use
  individual reads for those blocks until the integration is reloaded.

### Fixed
- Recreate the STREAM virtual system when its physical and virtual entries
  are both deleted and the device is added again without restarting Home Assistant.
  Release the cached group only after all group configurations and runtime members
  are gone; retain it during reloads and while other group members remain.
- Load entities for an existing firmware-group virtual system even when no
  physical master is online during startup. Persist master confirmation when
  discovering the system, avoiding an empty device if the role changes before
  entity setup; keep entities unavailable until the master returns.
- Set the six supported STREAM power-limit controls (`0x1600`–`0x1606`, step 2,
  plus `0x160C` and `0x160E`) to the confirmed range 0–100000 W instead of the
  UINT32 storage maximum.
  Reject out-of-range, non-finite and fractional integer writes before Modbus I/O.
- Expose Control Point options as semantic keys with translated labels, while
  continuing to write Modbus values 0–4. Its stored HA states are now `none`,
  `battery_point`, `meter_point`, `inverter_point` and `grid_port_point`;
  automations referring to the old numeric states/options must use these keys.
- Correct device error code 10 from offset `0x2020` to `0x201A` (Modbus
  address 48219) and migrate its existing sensor without changing the entity ID.
- Give writable numbers valid numeric bounds, including negative INT16/INT32
  values, and use input boxes for wide ranges so power setpoints can be entered.
- Use the `model` TXT field for mDNS product identification instead of `product`.
- Identify manually configured products by SN prefix (ES21: STREAM 5000,
  ES22: STREAM AC 5000, D631: DELTA 3000 Gen4, D641: DELTA 3800 Gen4;
  otherwise PowerOcean)
  before loading supported registers.
- Correct existing manual entries on reload, and reload entities if the serial
  becomes available only after the initial setup.
- Match manual setup, YAML import and mDNS discovery against both stored serial
  numbers and connection endpoints, including legacy entries with older IDs.
- Persist serial numbers read from Modbus so rediscovery can recognize existing
  entries after a restart or IP address change without replacing entity IDs.
- Recheck discovery confirmation to avoid duplicates added while the form is open.

## [1.2.0] - 2025-10-15

### Added
- Multi-language support: English, German, French, Italian, Dutch, Polish
- Automatic language detection from Home Assistant settings
- STREAM 5000 product support with dedicated registers
- Battery pack registers (SOC, SOH, SN) for up to 12 packs

### Changed
- Entity names now use Home Assistant's native translation system
- Select and enum entities use translated state labels

## [1.1.0] - 2025-09-01

### Added
- mDNS auto-discovery (`_ecoflow._tcp.local.`)
- YAML configuration import
- Product-based register filtering
- Heartbeat keep-alive (every 20s)

## [1.0.0] - 2025-08-01

### Added
- Initial release
- Modbus TCP connection to EcoFlow inverters
- Sensor, Number, Select, Switch, Button entity platforms
- PowerOcean product support
- Vendored pymodbus 3.7.4 (zero external dependencies)
