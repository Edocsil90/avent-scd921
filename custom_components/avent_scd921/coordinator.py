"""Coordinator: cloud polling, local pushes and commands of one monitor."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import json
import logging
import time
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .alerts import Alert, AlertDetector
from .api_cloud import (
    AventCloudApi,
    CloudApiError,
    CloudAuthError,
    CloudError,
    CloudSession,
)
from .bridge_state import async_publish_bridge_state
from .const import (
    CONF_API_HOST,
    CONF_ECODE,
    CONF_LAN_HOST,
    CONF_LAN_VERSION,
    CONF_LAST_LAN_HOST,
    CONF_LOCAL_KEY,
    CONF_MQTT_HOST,
    CONF_PARTNER,
    CONF_PRODUCT_ID,
    CONF_SID,
    CONF_TRACK_IDS,
    DOMAIN,
    DPS_LULLABY_CONTROL,
    DPS_LULLABY_CURRENT,
    DPS_LULLABY_PLAY,
    DPS_LULLABY_STATE,
    DPS_SENSEIQ_STATUS,
    DPS_SENSEIQ_SWITCH,
    DPS_SLEEP_SESSION,
    LULLABIES,
    LULLABY_BIZ_CODE,
    LULLABY_FALLBACK_BLOCKS,
    LULLABY_ID_BLOCKS,
    RSSI_INTERVAL,
    SENSEIQ_PRODUCT_IDS,
    UPDATE_INTERVAL,
)
from .senseiq import SenseIqTracker, SleepStage, Status
from .tuya_lan import LanError, TuyaLanClient

_LOGGER = logging.getLogger(__name__)

# How long a value seen locally outranks the cloud, which hears of it later.
LOCAL_PRIORITY_SECONDS = 20.0
LAN_START_TIMEOUT = 15.0

_STATE_AFTER_COMMAND = {"play": "playing", "pause": "stopping", "stop": "stopping"}


@dataclass(slots=True)
class AventRuntimeData:
    """What a loaded entry holds."""

    api: AventCloudApi
    coordinator: AventCoordinator


type AventConfigEntry = ConfigEntry[AventRuntimeData]


def session_data(session: CloudSession) -> dict[str, str]:
    """Return the config entry fields a login renews."""
    return {
        CONF_SID: session.sid,
        CONF_ECODE: session.ecode,
        CONF_PARTNER: session.partner_identity,
        CONF_API_HOST: session.api_host,
        CONF_MQTT_HOST: session.mqtt_host,
    }


class AventCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Holds the data points of one monitor."""

    config_entry: AventConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: AventConfigEntry,
        api: AventCloudApi,
        device_id: str,
    ) -> None:
        """Initialise the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {device_id[:6]}",
            update_interval=UPDATE_INTERVAL,
        )
        self.api = api
        self.device_id = device_id
        self.device_record: dict[str, Any] = {}
        self.rssi: int | None = None
        self._rssi_read_at: float | None = None
        self._tracks_read = False
        self.senseiq = SenseIqTracker()
        self._alerts = AlertDetector()
        self._alert_listeners: list[Callable[[Alert], None]] = []
        self._local_until: dict[str, float] = {}
        self._cloud_seen: dict[str, Any] | None = None
        self._cloud_failing = False
        self.lan = TuyaLanClient(
            device_id,
            entry.data[CONF_LOCAL_KEY],
            self._on_lan_dps,
            self._on_lan_connection,
            fixed_host=entry.options.get(CONF_LAN_HOST) or None,
            last_host=entry.data.get(CONF_LAST_LAN_HOST),
            last_version=entry.data.get(CONF_LAN_VERSION),
        )

    # --- Availability and lifecycle ------------------------------------------

    @property
    def available(self) -> bool:
        """The monitor is available while either the network or the cloud has it."""
        return self.lan.connected or (
            self.last_update_success and self.device_record.get("isOnline") is not False
        )

    @callback
    def async_start_lan(self) -> None:
        """Keep the local connection running for as long as the entry is loaded."""
        self.config_entry.async_create_background_task(
            self.hass, self.lan.async_run(), f"{DOMAIN} local connection"
        )

    # --- Polling ---------------------------------------------------------------

    async def _async_update_data(self) -> dict[str, Any]:
        """Poll the cloud. A live local connection hides its failures."""
        try:
            data = await self._poll_with_renewal()
        except CloudAuthError as err:
            if not await self._lan_covers():
                raise ConfigEntryAuthFailed(
                    translation_domain=DOMAIN, translation_key="session_expired"
                ) from err
            self.config_entry.async_start_reauth(self.hass)
            self._note_cloud_failure(err)
            return self.data or {}
        except CloudError as err:
            if not await self._lan_covers():
                raise UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="cloud_unavailable",
                    translation_placeholders={"error": str(err)},
                ) from err
            self._note_cloud_failure(err)
            return self.data or {}
        if self._cloud_failing:
            self._cloud_failing = False
            _LOGGER.info("The cloud answers again")
        return data

    async def _lan_covers(self) -> bool:
        """Whether the local connection can stand in for the cloud."""
        if self.data is None:
            return await self.lan.async_wait_first_attempt(LAN_START_TIMEOUT)
        return self.lan.connected

    def _note_cloud_failure(self, err: Exception) -> None:
        if not self._cloud_failing:
            self._cloud_failing = True
            _LOGGER.warning("The cloud failed (%s); continuing locally", err)

    async def _poll_with_renewal(self) -> dict[str, Any]:
        """Poll, logging in again once when the session expired."""
        try:
            return await self._poll()
        except CloudAuthError:
            if not await self._renew_session():
                raise
        return await self._poll()

    async def _renew_session(self) -> bool:
        """Log in again with the saved password, if the user chose to save it.

        The account may still demand a verification code. Nothing can renew the
        session unattended then, and the reauthentication flow asks for it.
        """
        data = self.config_entry.data
        if not (password := data.get(CONF_PASSWORD)):
            return False
        try:
            session = await self.api.async_login(data[CONF_EMAIL], password)
        except CloudApiError as err:
            _LOGGER.debug("Automatic login refused: %s", err.code)
            return False
        _LOGGER.info("The cloud session was renewed")
        self._update_entry(session_data(session))
        await async_publish_bridge_state(self.hass, self.config_entry)
        return True

    async def _poll(self) -> dict[str, Any]:
        record = await self.api.async_get_device(self.device_id)
        self.device_record = record
        if (key := record.get("localKey")) and key != self.config_entry.data[
            CONF_LOCAL_KEY
        ]:
            self._update_entry({CONF_LOCAL_KEY: key})
            await self.lan.async_set_local_key(key)
        await self._refresh_rssi()
        await self._refresh_tracks()

        raw = record.get("dps")
        polled = {str(k): v for k, v in raw.items()} if isinstance(raw, dict) else {}
        self._fire(self._alerts.from_poll(self._cloud_seen, polled, time.time()))
        self._cloud_seen = polled
        now = time.monotonic()
        fresh = {k: v for k, v in polled.items() if self._local_until.get(k, 0) <= now}
        data = {**(self.data or {}), **fresh}
        self._read_senseiq(data, pushed=False)
        return data

    async def _refresh_rssi(self) -> None:
        now = time.monotonic()
        if (
            self._rssi_read_at is not None
            and now - self._rssi_read_at < RSSI_INTERVAL.total_seconds()
        ):
            return
        self._rssi_read_at = now
        try:
            self.rssi = await self.api.async_get_rssi(self.device_id)
        except CloudAuthError:
            raise
        except CloudError as err:
            _LOGGER.debug("No Wi-Fi signal: %s", err)

    async def _refresh_tracks(self) -> None:
        """Read the ids of the 15 lullabies once, and keep them for offline use."""
        if self._tracks_read:
            return
        try:
            entries = await self.api.async_get_lullabies(self.device_id)
        except CloudAuthError:
            raise
        except CloudError as err:
            _LOGGER.debug("No lullaby catalogue: %s", err)
            return
        self._tracks_read = True

        def normal(name: object) -> str:
            return str(name).replace("\u2019", "'").casefold().strip()

        known = {
            normal(entry.get("name")): entry["id"]
            for entry in entries
            if entry.get("isPreset") and isinstance(entry.get("id"), int)
        }
        ids = [known.get(normal(name)) for name in LULLABIES]
        if None in ids:
            _LOGGER.debug("The lullaby catalogue does not name all 15 tracks")
            return
        self._update_entry({CONF_TRACK_IDS: ids})

    @callback
    def _update_entry(self, changes: dict[str, Any]) -> None:
        data = {**self.config_entry.data, **changes}
        self.hass.config_entries.async_update_entry(self.config_entry, data=data)

    # --- Local connection ------------------------------------------------------

    @callback
    def _on_lan_connection(self, connected: bool) -> None:
        if connected:
            _LOGGER.debug(
                "Connected to %s at protocol %s", self.lan.host, self.lan.version
            )
            self._update_entry(
                {CONF_LAST_LAN_HOST: self.lan.host, CONF_LAN_VERSION: self.lan.version}
            )
        self.async_update_listeners()

    @callback
    def _on_lan_dps(self, dps: dict[str, Any]) -> None:
        # The answer to the query on 3.4 carries the whole state, not news.
        if len(dps) < 10:
            self._fire(self._alerts.from_push(dps, time.time()))
        self._merge_local(dps)

    @callback
    def _merge_local(self, dps: dict[str, Any]) -> None:
        until = time.monotonic() + LOCAL_PRIORITY_SECONDS
        self._local_until.update(dict.fromkeys(dps, until))
        # Not async_set_updated_data: it would push back the next poll, and with
        # it the alerts only the cloud reports.
        self.data = {**(self.data or {}), **dps}
        self._read_senseiq(self.data, pushed=DPS_SENSEIQ_STATUS in dps)
        self.async_update_listeners()

    # --- SenseIQ ---------------------------------------------------------------

    @property
    def has_senseiq(self) -> bool:
        """Whether the monitor tracks sleep and breathing."""
        return (
            self.config_entry.data[CONF_PRODUCT_ID] in SENSEIQ_PRODUCT_IDS
            or DPS_SENSEIQ_STATUS in self.data
        )

    @callback
    def _read_senseiq(self, data: dict[str, Any], *, pushed: bool) -> None:
        self.senseiq.update(
            data.get(DPS_SENSEIQ_STATUS),
            data.get(DPS_SLEEP_SESSION),
            time.time(),
            pushed=pushed,
        )

    @property
    def senseiq_status(self) -> Status | None:
        """What SenseIQ sees now, None while it is off or unknown."""
        if self.data.get(DPS_SENSEIQ_SWITCH) is False:
            return None
        return self.senseiq.status(time.time(), local=self.lan.connected)

    @property
    def sleep_stage(self) -> SleepStage | None:
        """The stage of the current session, None without one."""
        if self.data.get(DPS_SENSEIQ_SWITCH) is False:
            return None
        return self.senseiq.stage(time.time(), local=self.lan.connected)

    # --- Alerts ----------------------------------------------------------------

    @callback
    def async_add_alert_listener(
        self, listener: Callable[[Alert], None]
    ) -> CALLBACK_TYPE:
        """Call a listener for every alert; returns the way to stop it."""
        self._alert_listeners.append(listener)

        @callback
        def remove() -> None:
            self._alert_listeners.remove(listener)

        return remove

    @callback
    def _fire(self, alerts: set[Alert]) -> None:
        for alert in alerts:
            for listener in list(self._alert_listeners):
                listener(alert)

    # --- Commands --------------------------------------------------------------

    async def async_set_dps(self, dps: dict[str, Any]) -> None:
        """Write data points over the network, or through the cloud if that fails."""
        sent = False
        if self.lan.connected:
            try:
                await self.lan.async_set_dps(dps)
                sent = True
            except LanError as err:
                # Every value written is absolute, so sending it twice is harmless.
                _LOGGER.debug("Local command failed, using the cloud: %s", err)
        if not sent:
            try:
                await self.api.async_publish_dps(self.device_id, dps)
            except CloudError as err:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="command_failed",
                    translation_placeholders={"error": str(err)},
                ) from err
        self._merge_local(dps)

    # --- Lullabies ---------------------------------------------------------------

    @property
    def current_track(self) -> int | None:
        """The number of the current lullaby, 1 to 15."""
        track_id = _reported_track_id(self.data.get(DPS_LULLABY_CURRENT))
        if track_id is None:
            return None
        ids = self._track_ids(track_id)
        return ids.index(track_id) + 1 if track_id in ids else None

    def _track_ids(self, reported: int | None) -> list[int]:
        """Return the catalogue ids of tracks 1 to 15 on this unit."""
        if saved := self.config_entry.data.get(CONF_TRACK_IDS):
            return list(saved)
        blocks = [
            [first + step * index for index in range(len(LULLABIES))]
            for first, step in LULLABY_ID_BLOCKS
        ]
        fallback = LULLABY_FALLBACK_BLOCKS.get(
            self.config_entry.data[CONF_PRODUCT_ID], 0
        )
        return next((ids for ids in blocks if reported in ids), blocks[fallback])

    async def async_play_track(self, number: int) -> None:
        """Play a lullaby by its number, 1 to 15."""
        reported = _reported_track_id(self.data.get(DPS_LULLABY_CURRENT))
        track_id = self._track_ids(reported)[number - 1]
        track = {"bizcode": LULLABY_BIZ_CODE, "id": track_id}
        await self.async_set_dps(
            {
                DPS_LULLABY_PLAY: json.dumps(track, separators=(",", ":")),
                DPS_LULLABY_CONTROL: "play",
            }
        )
        # The monitor reports the track under another data point.
        self._merge_local(
            {DPS_LULLABY_CURRENT: json.dumps(track), DPS_LULLABY_STATE: "playing"}
        )

    async def async_control_lullaby(self, command: str) -> None:
        """Send play, pause or stop."""
        await self.async_set_dps({DPS_LULLABY_CONTROL: command})
        self._merge_local({DPS_LULLABY_STATE: _STATE_AFTER_COMMAND[command]})


def _reported_track_id(raw: Any) -> int | None:
    """Read the id in data point 248. The cloud may escape its quotes."""
    for _ in range(3):
        if not isinstance(raw, str):
            break
        try:
            raw = json.loads(raw)
        except ValueError:
            if '\\"' not in raw:
                return None
            raw = raw.replace('\\"', '"')
    track_id = raw.get("id") if isinstance(raw, dict) else None
    return track_id if type(track_id) is int else None
