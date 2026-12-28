"""Privacy mode, the detectors and SenseIQ."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import (
    DPS_CRY_SWITCH,
    DPS_MOTION_SWITCH,
    DPS_PRIVACY,
    DPS_SENSEIQ_SWITCH,
    DPS_SOUND_SWITCH,
)
from .coordinator import AventConfigEntry, AventCoordinator
from .entity import AventEntity

PARALLEL_UPDATES = 1


@dataclass(frozen=True, kw_only=True)
class AventSwitchDescription(SwitchEntityDescription):
    """Describes a switch."""

    dp: str
    on_value: bool | str = True
    off_value: bool | str = False
    needs_senseiq: bool = False


SWITCHES = (
    # An enum on the monitor, unlike the other two.
    AventSwitchDescription(
        key="privacy_mode", dp=DPS_PRIVACY, on_value="1", off_value="0"
    ),
    AventSwitchDescription(
        key="motion_detection",
        dp=DPS_MOTION_SWITCH,
        entity_category=EntityCategory.CONFIG,
    ),
    AventSwitchDescription(
        key="sound_detection",
        dp=DPS_SOUND_SWITCH,
        entity_category=EntityCategory.CONFIG,
    ),
    AventSwitchDescription(
        key="cry_detection",
        dp=DPS_CRY_SWITCH,
        entity_category=EntityCategory.CONFIG,
        needs_senseiq=True,
    ),
    AventSwitchDescription(
        key="senseiq",
        dp=DPS_SENSEIQ_SWITCH,
        entity_category=EntityCategory.CONFIG,
        needs_senseiq=True,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AventConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the switches."""
    coordinator = entry.runtime_data.coordinator
    async_add_entities(
        AventSwitch(coordinator, item)
        for item in SWITCHES
        if coordinator.has_senseiq or not item.needs_senseiq
    )


class AventSwitch(AventEntity, SwitchEntity):
    """A switch of the monitor."""

    entity_description: AventSwitchDescription

    def __init__(
        self, coordinator: AventCoordinator, description: AventSwitchDescription
    ) -> None:
        """Initialise the switch."""
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def is_on(self) -> bool | None:
        """Return whether the switch is on."""
        value = self._dp(self.entity_description.dp)
        if value is None:
            return None
        return str(value) == str(self.entity_description.on_value)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the switch on."""
        item = self.entity_description
        await self.coordinator.async_set_dps({item.dp: item.on_value})

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the switch off."""
        item = self.entity_description
        await self.coordinator.async_set_dps({item.dp: item.off_value})
