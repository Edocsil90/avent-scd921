"""Temperature, Wi-Fi signal and SenseIQ."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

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
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import DPS_TEMPERATURE
from .coordinator import AventConfigEntry, AventCoordinator
from .entity import AventEntity
from .senseiq import SleepStage

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class AventSensorDescription(SensorEntityDescription):
    """Describes a sensor."""

    value_fn: Callable[[AventCoordinator], float | int | str | None]
    attributes_fn: Callable[[AventCoordinator], dict[str, Any]] | None = None
    needs_senseiq: bool = False


def _temperature(coordinator: AventCoordinator) -> float | None:
    try:
        return int(coordinator.data[DPS_TEMPERATURE]) / 100
    except (KeyError, TypeError, ValueError):
        return None


def _breaths(coordinator: AventCoordinator) -> int | None:
    status = coordinator.senseiq_status
    return status.breaths_per_minute if status else None


def _session_length(coordinator: AventCoordinator) -> int | None:
    session = coordinator.senseiq.session
    return session.seconds if session else None


def _session_details(coordinator: AventCoordinator) -> dict[str, Any]:
    session = coordinator.senseiq.session
    if session is None:
        return {}
    return {
        "session_start": dt_util.utc_from_timestamp(session.start),
        **{f"{stage}_seconds": total for stage, total in session.totals.items()},
    }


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
    AventSensorDescription(
        key="breathing_rate",
        native_unit_of_measurement="breaths/min",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_breaths,
        needs_senseiq=True,
    ),
    AventSensorDescription(
        key="sleep_stage",
        device_class=SensorDeviceClass.ENUM,
        options=list(SleepStage),
        value_fn=lambda coordinator: coordinator.sleep_stage,
        needs_senseiq=True,
    ),
    # The length of the current session, or of the last one once it ended.
    AventSensorDescription(
        key="sleep_session",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        suggested_unit_of_measurement=UnitOfTime.HOURS,
        suggested_display_precision=1,
        value_fn=_session_length,
        attributes_fn=_session_details,
        needs_senseiq=True,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AventConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the sensors."""
    coordinator = entry.runtime_data.coordinator
    async_add_entities(
        AventSensor(coordinator, item)
        for item in SENSORS
        if coordinator.has_senseiq or not item.needs_senseiq
    )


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
    def native_value(self) -> float | int | str | None:
        """Return the reading."""
        return self.entity_description.value_fn(self.coordinator)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return the details of the reading, if it has any."""
        details = self.entity_description.attributes_fn
        return details(self.coordinator) if details else None
