"""EcoFlow Modbus TCP integration for Home Assistant.

Setup paths:
- mDNS  auto-discovery: the simulator advertises _ecoflow._tcp.local.
- UI   manual: Settings -> Devices & Services -> Add Integration.
- YAML import: ha_ecoflow_official: - host: ... entries become config entries.
"""

import logging

import voluptuous as vol

from homeassistant.config_entries import SOURCE_IMPORT
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er

from .const import (
    CONF_ADDRESS_OFFSET,
    CONF_PRODUCT,
    CONF_SCAN_INTERVAL,
    CONF_SYSTEM_ID,
    CONF_UNIT_ID,
    DEFAULT_ADDRESS_OFFSET,
    DEFAULT_PORT,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_SYSTEM_ID,
    DEFAULT_UNIT_ID,
    DOMAIN,
    PLATFORMS,
    STREAM_PRODUCTS,
    SYSTEM_ENTRY,
)
from .coordinator import EcoFlowModbusCoordinator
from .visibility import async_prepare_system_registers
from .system import (
    async_setup_system_entry, async_bind_system,
    async_cleanup_system_after_removal,
)

LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = vol.Schema(
    {
        DOMAIN: vol.All(
            cv.ensure_list,
            [
                vol.Schema(
                    {
                        vol.Required(CONF_HOST): cv.string,
                        vol.Optional(CONF_PORT, default=DEFAULT_PORT): cv.port,
                        vol.Optional(CONF_UNIT_ID, default=DEFAULT_UNIT_ID): cv.positive_int,
                        vol.Optional(CONF_PRODUCT): cv.string,
                        vol.Optional(CONF_SYSTEM_ID, default=DEFAULT_SYSTEM_ID): cv.string,
                        vol.Optional(
                            CONF_SCAN_INTERVAL, default=DEFAULT_SCAN_INTERVAL
                        ): cv.positive_int,
                        vol.Optional(
                            CONF_ADDRESS_OFFSET,
                            default=DEFAULT_ADDRESS_OFFSET,
                        ): cv.positive_int,
                    }
                )
            ],
        )
    },
    extra=vol.ALLOW_EXTRA,
)


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Load optional frontend styling and migrate YAML config entries."""
    from .frontend import async_setup_frontend

    try:
        await async_setup_frontend(hass)
    except Exception:  # Styling must not prevent device communication.
        LOGGER.warning("Could not load EcoFlow control layout", exc_info=True)
    for conf in config.get(DOMAIN) or []:
        hass.async_create_task(
            hass.config_entries.flow.async_init(
                DOMAIN, context={"source": SOURCE_IMPORT}, data=dict(conf)
            )
        )
    return True


def _migrate_error_code_entity(hass, entry) -> None:
    """Keep the entity ID when error code 10 moves from 0x2020 to 0x201A."""
    registry = er.async_get(hass)
    old_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{entry.entry_id}-2020"
    )
    new_unique_id = f"{entry.entry_id}-201A"
    if old_id and not registry.async_get_entity_id("sensor", DOMAIN, new_unique_id):
        registry.async_update_entity(
            old_id, new_unique_id=new_unique_id, translation_key="reg_201a"
        )


def _migrate_read_only_selects(hass, coordinator, entry_id) -> None:
    """Drop selects for points a product now exposes read-only."""
    registry = er.async_get(hass)
    for reg in coordinator.registers:
        if reg["permission"] in ("RW", "W"):
            continue
        entity_id = registry.async_get_entity_id(
            "select", DOMAIN, f"{entry_id}-{reg['offset']:04X}"
        )
        if entity_id:
            registry.async_remove(entity_id)


async def async_setup_entry(hass: HomeAssistant, entry) -> bool:
    if entry.data.get(SYSTEM_ENTRY):
        return await async_setup_system_entry(hass, entry)
    # Normalize the entry title for entries created by older versions.
    expected_title = "ha EcoFlow official (" + str(entry.data[CONF_HOST]) + ")"
    if entry.title != expected_title:
        hass.config_entries.async_update_entry(entry, title=expected_title)
    coordinator = EcoFlowModbusCoordinator(
        hass, dict(entry.data), entry.entry_id, entry
    )
    try:
        await coordinator.async_config_entry_first_refresh()
        await async_prepare_system_registers(hass, coordinator)
    except Exception as exc:  # noqa: BLE001
        await coordinator.async_close()
        raise ConfigEntryNotReady(
            "Cannot reach " + str(entry.data[CONF_HOST]) + ": " + str(exc)
        ) from exc

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    _migrate_error_code_entity(hass, entry)
    _migrate_read_only_selects(hass, coordinator, entry.entry_id)
    system = None
    if coordinator.product in STREAM_PRODUCTS:
        system = async_bind_system(hass, coordinator)
        # Re-evaluate actual group membership as well as master election.
        entry.async_on_unload(coordinator.async_add_listener(
            lambda: async_bind_system(hass, coordinator)))
    # Built-in keep-alive: write the heartbeat register every 20s.
    await coordinator.async_start_connection_monitor()
    await coordinator.async_start_heartbeat()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    coordinator.platforms_loaded = True
    # Devices are created when their first entity lands, so the display
    # refresh (product-SN naming) must run after forwarding.
    await coordinator.async_refresh_device_display()
    # Unsupported points are not shown at all: prune entities this entry
    # created in the past but that no longer match the product filter.
    expected = {
        f"{entry.entry_id}-{reg['offset']:04X}"
        for reg in coordinator.registers
    }
    if system is not None:
        # Leave legacy S entries for migration if the virtual entry is still
        # being set up. Removing them now would discard entity IDs/history.
        expected.update(f"{entry.entry_id}-{reg['offset']:04X}"
                        for reg in system.registers)
    ent_reg = er.async_get(hass)
    for entity in list(ent_reg.entities.values()):
        if (
            entity.config_entry_id == entry.entry_id
            and entity.unique_id not in expected
        ):
            ent_reg.async_remove(entity.entity_id)
    return True


async def async_unload_entry(hass: HomeAssistant, entry) -> bool:
    if entry.data.get(SYSTEM_ENTRY):
        coordinator = hass.data[DOMAIN][entry.entry_id]
        if coordinator._entry_platforms_loaded and not await hass.config_entries.async_unload_platforms(
            entry, PLATFORMS
        ):
            return False
        hass.data[DOMAIN].pop(entry.entry_id)
        coordinator.entry = None
        coordinator._entry_platforms_loaded = False
        return True
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    coordinator = hass.data[DOMAIN].pop(entry.entry_id)
    if system := getattr(coordinator, "_stream_system", None):
        system.async_detach(coordinator.key)
    await coordinator.async_close()
    return True


async def async_remove_entry(hass: HomeAssistant, entry) -> None:
    """Clean up unused system state after HA removes a configuration entry."""
    await async_cleanup_system_after_removal(hass, entry)
