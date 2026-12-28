"""Sound and motion alerts, and the presence of the baby."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util

from .alerts import Alert
from .const import CONF_ALERT_COOLDOWN, DEFAULT_ALERT_COOLDOWN
from .coordinator import AventConfigEntry, AventCoordinator
from .entity import AventEntity

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class AventAlertDescription(BinarySensorEntityDescription):
    """Describes an alert sensor."""

    alerts: frozenset[Alert]


ALERT_SENSORS = (
    AventAlertDescription(
        key="sound_alert",
        device_class=BinarySensorDeviceClass.SOUND,
        alerts=frozenset({Alert.SOUND, Alert.CRY}),
    ),
    AventAlertDescription(
        key="motion_alert",
        device_class=BinarySensorDeviceClass.MOTION,
        alerts=frozenset({Alert.MOTION}),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AventConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the alert sensors."""
    coordinator = entry.runtime_data.coordinator
    cooldown = entry.options.get(CONF_ALERT_COOLDOWN, DEFAULT_ALERT_COOLDOWN)
    async_add_entities(
        AventAlertSensor(coordinator, item, cooldown) for item in ALERT_SENSORS
    )
    if coordinator.has_senseiq:
        async_add_entities([AventPresenceSensor(coordinator, "baby_present")])


class AventAlertSensor(AventEntity, BinarySensorEntity):
    """Turns on with an alert and off once the cooldown passed without another.

    Alerts that repeat within the cooldown keep the sensor on, so an automation
    on its state runs once per episode.
    """

    entity_description: AventAlertDescription

    def __init__(
        self,
        coordinator: AventCoordinator,
        description: AventAlertDescription,
        cooldown: int,
    ) -> None:
        """Initialise the sensor."""
        super().__init__(coordinator, description.key)
        self.entity_description = description
        self._cooldown = cooldown
        self._attr_is_on = False
        self._last_kind: Alert | None = None
        self._last_time: datetime | None = None
        self._cancel_timer: CALLBACK_TYPE | None = None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return when the last alert came and of which kind it was."""
        return {"last_alert": self._last_time, "alert_type": self._last_kind}

    async def async_added_to_hass(self) -> None:
        """Listen for alerts."""
        await super().async_added_to_hass()
        self.async_on_remove(self.coordinator.async_add_alert_listener(self._on_alert))
        self.async_on_remove(self._stop_timer)

    @callback
    def _stop_timer(self) -> None:
        if self._cancel_timer:
            self._cancel_timer()
            self._cancel_timer = None

    @callback
    def _on_alert(self, alert: Alert) -> None:
        if alert not in self.entity_description.alerts:
            return
        self._last_kind = alert
        self._last_time = dt_util.utcnow()
        self._attr_is_on = True
        self._stop_timer()
        self._cancel_timer = async_call_later(self.hass, self._cooldown, self._clear)
        self.async_write_ha_state()

    @callback
    def _clear(self, _now: datetime) -> None:
        self._cancel_timer = None
        self._attr_is_on = False
        self.async_write_ha_state()


class AventPresenceSensor(AventEntity, BinarySensorEntity):
    """On while SenseIQ sees the baby in the crib."""

    _attr_device_class = BinarySensorDeviceClass.OCCUPANCY

    @property
    def is_on(self) -> bool | None:
        """Return whether the baby is in view."""
        status = self.coordinator.senseiq_status
        return status.present if status else None
