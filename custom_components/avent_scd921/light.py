"""The night light."""

from __future__ import annotations

from typing import Any

from homeassistant.components.light import ATTR_BRIGHTNESS, ColorMode, LightEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util.color import brightness_to_value, value_to_brightness

from .const import BRIGHTNESS_SCALE, DPS_BRIGHTNESS, DPS_NIGHT_LIGHT
from .coordinator import AventConfigEntry
from .entity import AventEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AventConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the night light."""
    async_add_entities([AventNightLight(entry.runtime_data.coordinator, "night_light")])


class AventNightLight(AventEntity, LightEntity):
    """The dimmable night light of the baby unit."""

    _attr_color_mode = ColorMode.BRIGHTNESS
    _attr_supported_color_modes = {ColorMode.BRIGHTNESS}

    @property
    def is_on(self) -> bool | None:
        """Return whether the light is on."""
        value = self._dp(DPS_NIGHT_LIGHT)
        return value if isinstance(value, bool) else None

    @property
    def brightness(self) -> int | None:
        """Return the brightness, 1 to 255."""
        try:
            return value_to_brightness(BRIGHTNESS_SCALE, int(self._dp(DPS_BRIGHTNESS)))
        except (TypeError, ValueError):
            return None

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the light on, at a brightness if one is given."""
        dps: dict[str, Any] = {}
        if ATTR_BRIGHTNESS in kwargs:
            value = round(
                brightness_to_value(BRIGHTNESS_SCALE, kwargs[ATTR_BRIGHTNESS])
            )
            dps[DPS_BRIGHTNESS] = max(1, value)
        dps[DPS_NIGHT_LIGHT] = True
        await self.coordinator.async_set_dps(dps)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the light off."""
        await self.coordinator.async_set_dps({DPS_NIGHT_LIGHT: False})
