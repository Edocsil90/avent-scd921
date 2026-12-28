"""Base entity of the integration."""

from __future__ import annotations

from typing import Any

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    CONF_DEVICE_NAME,
    CONF_PRODUCT_ID,
    DEFAULT_MODEL,
    DOMAIN,
    MANUFACTURER,
    PRODUCT_MODELS,
)
from .coordinator import AventCoordinator


class AventEntity(CoordinatorEntity[AventCoordinator]):
    """An entity of the monitor."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: AventCoordinator, key: str) -> None:
        """Initialise the entity."""
        super().__init__(coordinator)
        data = coordinator.config_entry.data
        self._attr_unique_id = f"{coordinator.device_id}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.device_id)},
            manufacturer=MANUFACTURER,
            model=PRODUCT_MODELS.get(data[CONF_PRODUCT_ID], DEFAULT_MODEL),
            model_id=data[CONF_PRODUCT_ID] or None,
            name=data[CONF_DEVICE_NAME],
            sw_version=coordinator.device_record.get("verSw"),
        )

    @property
    def available(self) -> bool:
        """Return whether the monitor answers locally or in the cloud."""
        return self.coordinator.available

    def _dp(self, key: str) -> Any:
        """Return the value of a data point, None while it is unknown."""
        return self.coordinator.data.get(key)
