"""Temperature and Wi-Fi signal."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    EntityCategory,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DPS_TEMPERATURE
from .coordinator import AventConfigEntry, AventCoordinator
from .entity import AventEntity

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class AventSensorDescription(SensorEntityDescription):
    """Describes a sensor."""

    value_fn: Callable[[AventCoordinator], float | int | None]


def _temperature(coordinator: AventCoordinator) -> float | None:
    try:
        return int(coordinator.data[DPS_TEMPERATURE]) / 100
    except (KeyError, TypeError, ValueError):
        return None


SENSORS = (
    AventSensorDescription(
        key="temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=_temperature,
    ),
    AventSensorDescription(
        key="wifi_signal",
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda coordinator: coordinator.rssi,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AventConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the sensors."""
    coordinator = entry.runtime_data.coordinator
    async_add_entities(AventSensor(coordinator, item) for item in SENSORS)


class AventSensor(AventEntity, SensorEntity):
    """A sensor of the monitor."""

    entity_description: AventSensorDescription

    def __init__(
        self, coordinator: AventCoordinator, description: AventSensorDescription
    ) -> None:
        """Initialise the sensor."""
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> float | int | None:
        """Return the reading."""
        return self.entity_description.value_fn(self.coordinator)
