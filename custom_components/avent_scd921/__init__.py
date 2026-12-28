"""The Philips Avent SCD971/SCD921 integration."""

from __future__ import annotations

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api_cloud import AppCredentials, AventCloudApi
from .bridge_state import async_publish_bridge_state, async_remove_bridge_state
from .const import (
    CONF_API_HOST,
    CONF_APP_KEY,
    CONF_CH_KEY,
    CONF_COUNTRY_CODE,
    CONF_PHONE_ID,
    CONF_SID,
    CONF_SIGNING_KEY,
    DOMAIN,
)
from .coordinator import AventConfigEntry, AventCoordinator, AventRuntimeData

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.CAMERA,
    Platform.LIGHT,
    Platform.MEDIA_PLAYER,
    Platform.SENSOR,
    Platform.SWITCH,
]


async def async_setup_entry(hass: HomeAssistant, entry: AventConfigEntry) -> bool:
    """Set up a monitor."""
    data = entry.data
    api = AventCloudApi(
        async_get_clientsession(hass),
        AppCredentials(data[CONF_APP_KEY], data[CONF_SIGNING_KEY], data[CONF_CH_KEY]),
        api_host=data[CONF_API_HOST],
        country_code=data[CONF_COUNTRY_CODE],
        phone_id=data[CONF_PHONE_ID],
        sid=data[CONF_SID],
    )
    assert entry.unique_id
    coordinator = AventCoordinator(hass, entry, api, entry.unique_id)
    # Before the first refresh, so that a monitor on the network keeps working
    # when Home Assistant starts without internet.
    coordinator.async_start_lan()
    await coordinator.async_config_entry_first_refresh()

    try:
        await async_publish_bridge_state(hass, entry)
    except OSError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="bridge_state_failed",
            translation_placeholders={"error": str(err)},
        ) from err

    entry.runtime_data = AventRuntimeData(api, coordinator)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: AventConfigEntry) -> bool:
    """Unload a monitor. The bridge keeps streaming to its other clients."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: AventConfigEntry) -> None:
    """Remove the session of the monitor from the disk."""
    await async_remove_bridge_state(hass, entry)
