"""The file that hands the video bridge what it needs to open a stream.

The bridge watches ``<config>/.avent_bridge_state.json``. The file holds the live
cloud session, so only its owner can read it, and it changes only when its
content does because every change restarts the streams.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
from pathlib import Path
import tempfile
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from homeassistant.core import HomeAssistant
from homeassistant.util.hass_dict import HassKey

from .const import (
    CONF_API_HOST,
    CONF_APP_KEY,
    CONF_CH_KEY,
    CONF_DEVICE_NAME,
    CONF_ECODE,
    CONF_MQTT_HOST,
    CONF_PARTNER,
    CONF_PHONE_ID,
    CONF_RTSP_AUTH,
    CONF_RTSP_HOST,
    CONF_RTSP_PASSWORD,
    CONF_RTSP_PORT,
    CONF_SID,
    CONF_SIGNING_KEY,
    CONF_UID,
    DEFAULT_RTSP_HOST,
    DEFAULT_RTSP_PORT,
    DOMAIN,
    RTSP_USERNAME,
)

if TYPE_CHECKING:
    from .coordinator import AventConfigEntry

STATE_FILE = ".avent_bridge_state.json"
STATE_VERSION = 1

_LOCK: HassKey[asyncio.Lock] = HassKey(f"{DOMAIN}_bridge_lock")


def _rtsp_password(entry: AventConfigEntry) -> str:
    """Return the password of the stream, empty when the user turned it off."""
    if not entry.options.get(CONF_RTSP_AUTH, True):
        return ""
    return str(entry.data[CONF_RTSP_PASSWORD])


def stream_url(entry: AventConfigEntry) -> str:
    """Return the RTSP address of the monitor on the bridge. It is a secret."""
    host = entry.options.get(CONF_RTSP_HOST, DEFAULT_RTSP_HOST)
    port = entry.options.get(CONF_RTSP_PORT, DEFAULT_RTSP_PORT)
    login = ""
    if password := _rtsp_password(entry):
        login = f"{RTSP_USERNAME}:{quote(password, safe='')}@"
    return f"rtsp://{login}{host}:{port}/{entry.unique_id}"


def _device_state(entry: AventConfigEntry) -> dict[str, Any]:
    data = entry.data
    return {
        "device_id": entry.unique_id,
        "name": data[CONF_DEVICE_NAME],
        "rtsp": {"username": RTSP_USERNAME, "password": _rtsp_password(entry)},
        "cloud": {
            "api_host": data[CONF_API_HOST],
            "mqtt_host": data[CONF_MQTT_HOST],
            "app_key": data[CONF_APP_KEY],
            "ch_key": data[CONF_CH_KEY],
            "signing_key": data[CONF_SIGNING_KEY],
            "phone_id": data[CONF_PHONE_ID],
            "uid": data[CONF_UID],
            "sid": data[CONF_SID],
            "ecode": data[CONF_ECODE],
            "partner_identity": data[CONF_PARTNER],
        },
    }


def _read(path: Path) -> list[dict[str, Any]]:
    """Return the devices in the file, none when it is missing or damaged."""
    try:
        devices = json.loads(path.read_text(encoding="utf-8"))["devices"]
        return [device for device in devices if device["device_id"]]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def _update(
    path: Path,
    known: set[str | None],
    device_id: str | None,
    state: dict[str, Any] | None,
) -> None:
    """Replace or remove one device, atomically and only on a change."""
    before = _read(path)
    # Devices whose config entry is gone would keep a session on disk.
    devices = [
        d for d in before if d["device_id"] in known and d["device_id"] != device_id
    ]
    if state:
        devices.append(state)
    devices.sort(key=lambda device: str(device["device_id"]))
    if not devices:
        path.unlink(missing_ok=True)
        return
    if devices == before:
        return

    handle, temporary = tempfile.mkstemp(prefix=".avent_bridge_", dir=path.parent)
    try:
        # mkstemp creates the file readable by its owner only.
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            json.dump({"version": STATE_VERSION, "devices": devices}, file, indent=2)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise


async def _async_update(
    hass: HomeAssistant, entry: AventConfigEntry, state: dict[str, Any] | None
) -> None:
    lock = hass.data.setdefault(_LOCK, asyncio.Lock())
    async with lock:
        known = {e.unique_id for e in hass.config_entries.async_entries(DOMAIN)}
        await hass.async_add_executor_job(
            _update, Path(hass.config.path(STATE_FILE)), known, entry.unique_id, state
        )


async def async_publish_bridge_state(
    hass: HomeAssistant, entry: AventConfigEntry
) -> None:
    """Hand the current session of a monitor to the bridge."""
    await _async_update(hass, entry, _device_state(entry))


async def async_remove_bridge_state(
    hass: HomeAssistant, entry: AventConfigEntry
) -> None:
    """Take a monitor away from the bridge."""
    await _async_update(hass, entry, None)
