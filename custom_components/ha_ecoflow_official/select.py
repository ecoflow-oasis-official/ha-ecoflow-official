"""Select platform: enumerated control registers."""

from homeassistant.components.select import SelectEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    DOMAIN, SELECTS, SELECT_OPTION_KEYS, SELECT_OPTION_REQUIRES,
)


def _available_options(coordinator, offset, options):
    """Drop options whose required point is absent from this device."""
    required = SELECT_OPTION_REQUIRES.get(offset, {})
    present = {reg["offset"] for reg in coordinator.registers}
    return {
        value: label for value, label in options.items()
        if value not in required or required[value] in present
    }


class EcoFlowSelect(CoordinatorEntity, SelectEntity):
    """An enumerated register exposed as a dropdown."""

    _attr_has_entity_name = True

    def __init__(self, coordinator, reg, options):
        super().__init__(coordinator)
        self._reg = reg
        self._options = _available_options(coordinator, reg["offset"], options)
        if "select_values" in reg:
            self._options = {value: label for value, label in self._options.items()
                             if value in reg["select_values"]}
        self._attr_translation_key = f"reg_{reg['offset']:04x}"
        self._attr_unique_id = f"{coordinator.key}-{reg['offset']:04X}"
        self._attr_device_info = coordinator.device_info
        keys = {**SELECT_OPTION_KEYS.get(reg["offset"], {}),
                **reg.get("select_option_keys", {})}
        self._value_to_option = {
            value: keys.get(value, str(value)) for value in self._options
        }
        self._option_to_value = {key: value for value, key in self._value_to_option.items()}
        self._attr_options = list(self._option_to_value)

    @property
    def current_option(self):
        if self.coordinator.data is None:
            return None
        value = self.coordinator.data.get(self._reg["offset"])
        return self._value_to_option.get(value)

    async def async_select_option(self, option):
        if option not in self._option_to_value:
            raise ValueError(f"Invalid option for {self._reg['name']}: {option}")
        await self.coordinator.async_write(
            self._reg["offset"], self._reg["dtype"], self._option_to_value[option]
        )


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = hass.data[DOMAIN][entry.entry_id]
    entities = [
        EcoFlowSelect(coordinator, reg, SELECTS[reg["offset"]])
        for reg in coordinator.registers
        if (reg["offset"] in SELECTS and reg["permission"] in ("RW", "W")
            and not reg.get("hidden"))
    ]
    async_add_entities(entities)
