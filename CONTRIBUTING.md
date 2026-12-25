# Contributing to ha EcoFlow official

Thank you for your interest in contributing! This guide will help you get started.

## Prerequisites

- [Home Assistant](https://www.home-assistant.io/) development environment
- Python 3.12+
- Home Assistant 2025.2+ for deployment (pymodbus 3.8.3 through 3.16.x)
- Basic understanding of [Modbus TCP](https://en.wikipedia.org/wiki/Modbus)

## Development Setup

1. Fork and clone the repository
2. Copy `custom_components/ha_ecoflow_official` into your HA dev config
3. Start the [Modbus Simulator](https://github.com/EcoFlow/modbus-API) for testing:
   ```bash
   python server.py --modbus-port 502 --web-port 8089 --product "STREAM 5000"
   ```
4. Restart Home Assistant and add the integration

## Project Structure

```
custom_components/ha_ecoflow_official/
├── __init__.py           # Integration setup, YAML import
├── config_flow.py        # UI config flow, mDNS discovery
├── coordinator.py        # Data update coordinator
├── modbus_client.py      # Modbus TCP client wrapper
├── link.py               # Connection probing
├── const.py              # Constants, select/switch definitions
├── registers_schema.py   # Auto-generated register point table
├── sensor.py             # Read-only register entities
├── number.py             # Writable numeric entities
├── select.py             # Enumerated control entities
├── switch.py             # Boolean toggle entities
├── button.py             # One-shot write entities
├── strings.json          # English translation source
├── translations/         # Multi-language translations
└── manifest.json         # HA-managed requirements, including pymodbus
```

## Making Changes

### Code Changes

- Follow existing code patterns and naming conventions
- Keep entity implementations simple — one class per platform
- Declare third-party dependencies in `manifest.json`; do not bundle packages or modify `sys.path`.

### Register Schema

`registers_schema.py` is auto-generated from the EcoFlow Modbus point table. Do not edit it by hand. If registers need updating, update the source table and regenerate.

### Translations

Translation files are in `translations/`. When adding new entities or changing entity names:

1. Update `strings.json` (English source of truth)
2. Update all translation files in `translations/` (en, de, fr, it, nl, pl)
3. Keep the JSON key structure identical across all files

## Pull Request Process

1. Create a feature branch from `main`
2. Make your changes
3. Test with the Modbus Simulator and at least one real device if possible
4. Ensure the HACS validation workflow passes
5. Submit a pull request with a clear description of the change

## Automated validation

`Validate` runs the official HACS Action and Hassfest on pushes, pull requests,
published releases and a daily schedule. HACS checks are not ignored. `Tests`
runs the Python regression suite on Python 3.12, 3.13 and 3.14 with pymodbus 3.16.2,
plus compatibility jobs for pymodbus 3.8.3, 3.9.2, 3.10.0, 3.11.2 and 3.13.1 on
Python 3.13. Frontend checks use Node.js 22.

Use a separate virtual environment for local tests. Install the dependency
declared in the manifest, then run the checks from the repository root:

```sh
python -m pip install "pymodbus>=3.8.3,<3.17.0" packaging
python scripts/check_repository.py
python -m unittest discover -s tests -v
node tests/frontend-layout.mjs
```

The Python tests use framework substitutes, packaging and the installed pymodbus dependency;
frontend checks need no npm packages. These checks do not replace real-device tests.
To exercise a compatibility version, install that exact pymodbus release and run
the full suite again in a separate virtual environment. The upper dependency
bound excludes the next untested minor API, not just a future major release.
Version 3.17 is excluded because upstream plans to change synchronous client
execution; widen the bound only after testing the released implementation.
Unpatched pymodbus 3.7.4 is excluded: the TCP recovery tests reproduce incomplete
response handling with that release. Do not lower the bound without fixing and
revalidating the upstream transport behavior.
Before publishing a release, also run `python scripts/check_repository.py --tag v1.3.3`,
replacing the example tag with the version from the manifest. Tag pushes and published releases
automatically run the same version consistency check.

See the [HACS submission checklist](.github/HACS_SUBMISSION.md) for repository
settings, release requirements and the default-list PR process. The workflows
validate changes without automatically publishing or submitting anything.

## Reporting Issues

Use [GitHub Issues](https://github.com/EcoFlow-oasis-official/ha-EcoFlow-official/issues) to report bugs or request features. Include:

- Your Home Assistant version
- Integration version (from `manifest.json`)
- Device model (PowerOcean / STREAM 5000)
- Relevant log entries

## License

By contributing, you agree that your contributions will be licensed under the [MIT License](LICENSE).
