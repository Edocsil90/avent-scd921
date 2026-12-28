"""Diagnostics, without the secrets."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import HomeAssistant

from .const import (
    CONF_APP_KEY,
    CONF_CH_KEY,
    CONF_ECODE,
    CONF_LAN_HOST,
    CONF_LAST_LAN_HOST,
    CONF_LOCAL_KEY,
    CONF_PARTNER,
    CONF_PHONE_ID,
    CONF_RTSP_PASSWORD,
    CONF_SID,
    CONF_SIGNING_KEY,
    CONF_UID,
    DPS_ALARM_RECORD,
    DPS_SENSEIQ_STATUS,
    DPS_SLEEP_SESSION,
)
from .coordinator import AventConfigEntry

TO_REDACT = {
    CONF_APP_KEY,
    CONF_CH_KEY,
    CONF_ECODE,
    CONF_EMAIL,
    CONF_LAN_HOST,
    CONF_LAST_LAN_HOST,
    CONF_LOCAL_KEY,
    CONF_PARTNER,
    CONF_PASSWORD,
    CONF_PHONE_ID,
    CONF_RTSP_PASSWORD,
    CONF_SID,
    CONF_SIGNING_KEY,
    CONF_UID,
}
# The record of the cloud carries keys, addresses and the position of the home,
# and new fields appear without notice. So this names what is safe instead.
RECORD_FIELDS = ("productId", "category", "isOnline", "verSw", "bv", "pv")


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: AventConfigEntry
) -> dict[str, Any]:
    """Return what helps to find a problem."""
    coordinator = entry.runtime_data.coordinator
    record = coordinator.device_record
    return {
        "entry": async_redact_data(dict(entry.data), TO_REDACT),
        "options": async_redact_data(dict(entry.options), TO_REDACT),
        "device": {key: record.get(key) for key in RECORD_FIELDS},
        "local": {
            "connected": coordinator.lan.connected,
            "protocol": coordinator.lan.version,
        },
        "cloud": {
            "last_update_success": coordinator.last_update_success,
            "rssi": coordinator.rssi,
        },
        # Whether the data could be read, not what it says about the baby.
        "senseiq": {
            "status": coordinator.senseiq_status is not None,
            "session": coordinator.senseiq.session is not None,
        },
        # Data point 212 points at a picture the monitor uploaded.
        "dps": async_redact_data(
            coordinator.data, {DPS_ALARM_RECORD, DPS_SENSEIQ_STATUS, DPS_SLEEP_SESSION}
        ),
    }
