"""Setup, the coordinator, and the file for the bridge."""

from __future__ import annotations

import asyncio
from datetime import timedelta
import json
from pathlib import Path
import stat
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)
from pytest_homeassistant_custom_component.components.diagnostics import (
    get_diagnostics_for_config_entry,
)
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.avent_scd921.api_cloud import (
    CloudApiError,
    CloudAuthError,
    CloudConnectionError,
    CloudMfaRequiredError,
)
from custom_components.avent_scd921.bridge_state import STATE_FILE, stream_url
from custom_components.avent_scd921.const import DOMAIN, LULLABIES
from custom_components.avent_scd921.coordinator import _reported_track_id
from custom_components.avent_scd921.tuya_lan import LanError

from .conftest import DEVICE_ID, DPS, ENTRY_DATA, LOCAL_KEY, SESSION, FakeMonitor

EXPIRED = CloudAuthError("USER_SESSION_LOSS", "")
TEMPERATURE = "sensor.quarto_do_bebe_room_temperature"


async def tick(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    freezer.tick(timedelta(seconds=31))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=False)


def reauth_flows(hass: HomeAssistant) -> list[Any]:
    return [
        flow
        for flow in hass.config_entries.flow.async_progress()
        if flow["context"]["source"] == SOURCE_REAUTH
    ]


async def test_load_unload_remove(
    hass: HomeAssistant, loaded: MockConfigEntry, state_dir: Path
) -> None:
    assert loaded.state is ConfigEntryState.LOADED
    path = state_dir / STATE_FILE
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    state = json.loads(path.read_text())
    assert state["version"] == 1
    (device,) = state["devices"]
    assert device["device_id"] == DEVICE_ID
    assert device["rtsp"] == {"username": "homeassistant", "password": "rtsp/secret"}
    assert device["cloud"]["sid"] == "sid-1"
    # The bridge has no use for the local key.
    assert LOCAL_KEY not in path.read_text()

    before = path.stat().st_mtime_ns
    assert await hass.config_entries.async_reload(loaded.entry_id)
    await hass.async_block_till_done()
    assert path.stat().st_mtime_ns == before

    assert await hass.config_entries.async_unload(loaded.entry_id)
    assert path.exists()
    await hass.config_entries.async_remove(loaded.entry_id)
    await hass.async_block_till_done()
    assert not path.exists()
    assert list(state_dir.glob(".avent*")) == []


async def test_state_file_keeps_other_monitors(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    cloud: MagicMock,
    no_lan: None,
    state_dir: Path,
) -> None:
    """A second monitor stays, one whose entry is gone goes."""
    MockConfigEntry(domain=DOMAIN, unique_id="other", data=ENTRY_DATA).add_to_hass(hass)
    path = state_dir / STATE_FILE
    path.write_text(
        json.dumps(
            {"version": 1, "devices": [{"device_id": "other"}, {"device_id": "gone"}]}
        )
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    ids = [d["device_id"] for d in json.loads(path.read_text())["devices"]]
    assert ids == [DEVICE_ID, "other"]


async def test_state_file_cannot_be_written(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    cloud: MagicMock,
    no_lan: None,
    state_dir: Path,
) -> None:
    with patch(
        "custom_components.avent_scd921.bridge_state.os.replace", side_effect=OSError
    ):
        await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert list(state_dir.glob(".avent*")) == []


def test_stream_url(entry: MockConfigEntry, hass: HomeAssistant) -> None:
    assert stream_url(entry) == (
        f"rtsp://homeassistant:rtsp%2Fsecret@127.0.0.1:38554/{DEVICE_ID}"
    )
    hass.config_entries.async_update_entry(
        entry, options={"rtsp_auth": False, "rtsp_host": "nas", "rtsp_port": 1}
    )
    assert stream_url(entry) == f"rtsp://nas:1/{DEVICE_ID}"


@pytest.mark.parametrize(
    ("error", "state"),
    [
        (CloudConnectionError("x"), ConfigEntryState.SETUP_RETRY),
        (CloudApiError("ODD", ""), ConfigEntryState.SETUP_RETRY),
        (EXPIRED, ConfigEntryState.SETUP_ERROR),
    ],
)
async def test_setup_errors(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    cloud: MagicMock,
    no_lan: None,
    state_dir: Path,
    error: Exception,
    state: ConfigEntryState,
) -> None:
    cloud.async_get_device.side_effect = error
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is state
    assert bool(reauth_flows(hass)) is (error is EXPIRED)


async def test_session_is_renewed_with_the_saved_password(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    cloud: MagicMock,
    no_lan: None,
    state_dir: Path,
) -> None:
    hass.config_entries.async_update_entry(entry, data={**ENTRY_DATA, "password": "p"})
    record = cloud.async_get_device.side_effect(DEVICE_ID)
    cloud.async_get_device.side_effect = [EXPIRED, record]
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    cloud.async_login.assert_awaited_once_with("parent@example.com", "p")
    assert entry.data["sid"] == SESSION.sid
    state = json.loads((state_dir / STATE_FILE).read_text())
    assert state["devices"][0]["cloud"]["sid"] == SESSION.sid
    assert not reauth_flows(hass)


async def test_renewal_that_needs_a_code_asks_the_user(
    hass: HomeAssistant,
    loaded: MockConfigEntry,
    cloud: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    hass.config_entries.async_update_entry(
        loaded, data={**loaded.data, "password": "p"}
    )
    cloud.async_get_device.side_effect = EXPIRED
    cloud.async_login.side_effect = CloudMfaRequiredError("MFA_NEED_SEND_CODE", "")
    await tick(hass, freezer)
    assert len(reauth_flows(hass)) == 1
    assert hass.states.get(TEMPERATURE).state == "unavailable"


async def test_cloud_failure_and_recovery(
    hass: HomeAssistant,
    loaded: MockConfigEntry,
    cloud: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    working = cloud.async_get_device.side_effect
    assert hass.states.get(TEMPERATURE).state == "21.5"
    cloud.async_get_device.side_effect = CloudConnectionError("x")
    await tick(hass, freezer)
    assert hass.states.get(TEMPERATURE).state == "unavailable"
    cloud.async_get_device.side_effect = working
    await tick(hass, freezer)
    assert hass.states.get(TEMPERATURE).state == "21.5"
    cloud.async_get_device.side_effect = lambda _: {**working(_), "isOnline": False}
    await tick(hass, freezer)
    assert hass.states.get(TEMPERATURE).state == "unavailable"


@pytest.mark.parametrize("failing", ["async_get_rssi", "async_get_lullabies"])
async def test_secondary_calls(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    cloud: MagicMock,
    no_lan: None,
    state_dir: Path,
    failing: str,
) -> None:
    """They may fail without taking the monitor down, unless the session is gone."""
    getattr(cloud, failing).side_effect = CloudApiError("ODD", "")
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    getattr(cloud, failing).side_effect = EXPIRED
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR


async def test_track_ids_are_saved(
    hass: HomeAssistant, loaded: MockConfigEntry, cloud: MagicMock
) -> None:
    coordinator = loaded.runtime_data.coordinator
    assert coordinator.current_track == 3
    names = [name.replace("'", "\u2019") for name in LULLABIES]
    cloud.async_get_lullabies.return_value = [
        *({"id": 900 - i, "name": n, "isPreset": True} for i, n in enumerate(names)),
        {"id": 5, "name": "My recording", "isPreset": False},
    ]
    coordinator._tracks_read = False
    await coordinator.async_refresh()
    assert loaded.data["track_ids"] == list(range(900, 885, -1))
    await coordinator.async_play_track(2)
    sent = cloud.async_publish_dps.await_args.args[1]
    assert json.loads(sent["202"]) == {"bizcode": "phi-no-bm", "id": 899}
    assert sent["201"] == "play"
    assert coordinator.current_track == 2


async def test_id_block_follows_the_monitor(loaded: MockConfigEntry) -> None:
    coordinator = loaded.runtime_data.coordinator
    coordinator.data["248"] = json.dumps({"id": 18768535})
    assert coordinator.current_track == 2
    coordinator.data["248"] = json.dumps({"id": 1})
    assert coordinator.current_track is None


@pytest.mark.parametrize(
    ("raw", "track_id"),
    [
        ('{"id": 7}', 7),
        ('{\\"id\\":7}', 7),
        (json.dumps('{"id": 7}'), 7),
        ("", None),
        (None, None),
        ('{"id": true}', None),
        ("[]", None),
    ],
)
def test_reported_track_id(raw: Any, track_id: int | None) -> None:
    assert _reported_track_id(raw) == track_id


async def test_local_values_outrank_a_late_cloud(
    hass: HomeAssistant, loaded: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    coordinator = loaded.runtime_data.coordinator
    coordinator._on_lan_dps({"207": 1900})
    await coordinator.async_refresh()
    assert coordinator.data["207"] == 1900
    coordinator._local_until.clear()
    await coordinator.async_refresh()
    assert coordinator.data["207"] == DPS["207"]


async def test_command_errors(
    hass: HomeAssistant, loaded: MockConfigEntry, cloud: MagicMock
) -> None:
    cloud.async_publish_dps.side_effect = CloudConnectionError("x")
    with pytest.raises(HomeAssistantError) as info:
        await loaded.runtime_data.coordinator.async_set_dps({"138": True})
    assert info.value.translation_key == "command_failed"
    assert loaded.runtime_data.coordinator.data["138"] is False


# --- With the simulated monitor on the network ---------------------------------


@pytest.fixture
async def local(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    cloud: MagicMock,
    monitor: FakeMonitor,
    state_dir: Path,
) -> MockConfigEntry:
    """An entry that finds the monitor at its last address, with no cloud at all."""
    cloud.async_get_device.side_effect = CloudConnectionError("no internet")
    hass.config_entries.async_update_entry(
        entry,
        data={
            **ENTRY_DATA,
            "last_lan_host": "127.0.0.1",
            "lan_version": monitor.version,
        },
    )
    with patch(
        "custom_components.avent_scd921.coordinator.TuyaLanClient.__init__.__kwdefaults__",
        {
            "fixed_host": None,
            "last_host": None,
            "last_version": None,
            "port": monitor.port,
        },
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=False)
    yield entry
    await hass.config_entries.async_unload(entry.entry_id)


async def test_works_without_the_cloud(
    hass: HomeAssistant,
    local: MockConfigEntry,
    cloud: MagicMock,
    monitor: FakeMonitor,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Home Assistant starts offline and still reads and controls the monitor."""
    coordinator = local.runtime_data.coordinator
    assert local.state is ConfigEntryState.LOADED
    await coordinator.async_set_dps({"138": True})
    assert {"138": True} in monitor.commands
    cloud.async_publish_dps.assert_not_awaited()

    await monitor.push({"207": 1950})
    async with asyncio.timeout(3):
        while coordinator.data.get("207") != 1950:  # noqa: ASYNC110
            await asyncio.sleep(0.01)
    assert hass.states.get(TEMPERATURE).state == "19.5"
    await coordinator.async_refresh()
    assert hass.states.get(TEMPERATURE).state == "19.5"
    setup = " ".join(record.message for record in caplog.get_records("setup"))
    # Logged once, when it began.
    assert setup.count("continuing locally") == 1
    assert "continuing locally" not in caplog.text

    # A refused session asks for a new login without hiding the entities.
    cloud.async_get_device.side_effect = EXPIRED
    await coordinator.async_refresh()
    assert hass.states.get(TEMPERATURE).state == "19.5"
    assert len(reauth_flows(hass)) == 1

    # The cloud comes back, with a key that changed.
    cloud.async_get_device.side_effect = lambda _: {
        "localKey": "fedcba9876543210",
        "dps": {},
    }
    await coordinator.async_refresh()
    assert "answers again" in caplog.text
    assert local.data["local_key"] == "fedcba9876543210"


async def test_falls_back_to_the_cloud(
    hass: HomeAssistant, local: MockConfigEntry, cloud: MagicMock
) -> None:
    coordinator = local.runtime_data.coordinator
    with patch.object(
        coordinator.lan, "async_set_dps", AsyncMock(side_effect=LanError)
    ):
        await coordinator.async_set_dps({"138": True})
    cloud.async_publish_dps.assert_awaited_once_with(DEVICE_ID, {"138": True})


async def test_diagnostics_hold_no_secrets(
    hass: HomeAssistant, hass_client: ClientSessionGenerator, loaded: MockConfigEntry
) -> None:
    hass.config_entries.async_update_entry(
        loaded, data={**loaded.data, "password": "hunter2"}
    )
    result = await get_diagnostics_for_config_entry(hass, hass_client, loaded)
    text = json.dumps(result)
    for key in (
        "app_key", "signing_key", "ch_key", "email", "phone_id", "sid", "ecode",
        "uid", "local_key", "rtsp_password", "password", "partner_identity",
    ):  # fmt: skip
        assert result["entry"][key] == "**REDACTED**"
        assert f'"{loaded.data[key]}"' not in text
    assert "38.7" not in text
    assert result["device"]["productId"] == "kzm54lhabeeucq5a"
    assert result["dps"]["207"] == 2150
