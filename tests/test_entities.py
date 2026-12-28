"""The entities."""

from __future__ import annotations

from datetime import timedelta
import json
from typing import Any
from unittest.mock import MagicMock

from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.avent_scd921.const import DOMAIN

from .conftest import DEVICE_ID

PREFIX = "quarto_do_bebe"
LIGHT = f"light.{PREFIX}_night_light"
PLAYER = f"media_player.{PREFIX}_lullabies"
SOUND = f"binary_sensor.{PREFIX}_sound_or_crying"
MOTION = f"binary_sensor.{PREFIX}_motion"


async def call(
    hass: HomeAssistant, domain: str, service: str, entity_id: str, **data: Any
) -> None:
    await hass.services.async_call(
        domain, service, {"entity_id": entity_id, **data}, blocking=True
    )


def sent(cloud: MagicMock) -> dict[str, Any]:
    return cloud.async_publish_dps.await_args.args[1]


async def test_registry(hass: HomeAssistant, loaded: MockConfigEntry) -> None:
    entries = er.async_entries_for_config_entry(er.async_get(hass), loaded.entry_id)
    assert sorted(entry.entity_id for entry in entries) == sorted(
        [
            LIGHT,
            PLAYER,
            SOUND,
            MOTION,
            f"camera.{PREFIX}_camera",
            f"sensor.{PREFIX}_room_temperature",
            f"sensor.{PREFIX}_wi_fi_signal",
            f"switch.{PREFIX}_privacy_mode",
            f"switch.{PREFIX}_motion_detection",
            f"switch.{PREFIX}_sound_detection",
        ]
    )
    assert all(entry.unique_id.startswith(DEVICE_ID) for entry in entries)
    (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), loaded.entry_id)
    assert device.identifiers == {(DOMAIN, DEVICE_ID)}
    assert (device.model, device.sw_version) == ("SCD921", "1.4.0")


async def test_sensors(hass: HomeAssistant, loaded: MockConfigEntry) -> None:
    state = hass.states.get(f"sensor.{PREFIX}_room_temperature")
    assert state
    assert (state.state, state.attributes["unit_of_measurement"]) == ("21.5", "°C")
    assert hass.states.get(f"sensor.{PREFIX}_wi_fi_signal").state == "-61"


async def test_light(
    hass: HomeAssistant, loaded: MockConfigEntry, cloud: MagicMock
) -> None:
    assert hass.states.get(LIGHT).state == "off"
    await call(hass, "light", "turn_on", LIGHT, brightness=255)
    assert sent(cloud) == {"158": 100, "138": True}
    assert hass.states.get(LIGHT).attributes["brightness"] == 255
    await call(hass, "light", "turn_on", LIGHT, brightness=1)
    assert sent(cloud) == {"158": 1, "138": True}
    await call(hass, "light", "turn_on", LIGHT)
    assert sent(cloud) == {"138": True}
    await call(hass, "light", "turn_off", LIGHT)
    assert sent(cloud) == {"138": False}
    assert hass.states.get(LIGHT).state == "off"


@pytest.mark.parametrize(
    ("name", "initial", "on", "off"),
    [
        ("privacy_mode", "off", {"237": "1"}, {"237": "0"}),
        ("motion_detection", "on", {"134": True}, {"134": False}),
        ("sound_detection", "on", {"139": True}, {"139": False}),
    ],
)
async def test_switches(
    hass: HomeAssistant,
    loaded: MockConfigEntry,
    cloud: MagicMock,
    name: str,
    initial: str,
    on: dict[str, Any],
    off: dict[str, Any],
) -> None:
    entity_id = f"switch.{PREFIX}_{name}"
    assert hass.states.get(entity_id).state == initial
    await call(hass, "switch", "turn_on", entity_id)
    assert sent(cloud) == on
    assert hass.states.get(entity_id).state == "on"
    await call(hass, "switch", "turn_off", entity_id)
    assert sent(cloud) == off
    assert hass.states.get(entity_id).state == "off"


async def test_lullabies(
    hass: HomeAssistant, loaded: MockConfigEntry, cloud: MagicMock
) -> None:
    state = hass.states.get(PLAYER)
    assert state.state == "idle"
    assert state.attributes["source"] == "Rock-a-Bye Baby"
    assert state.attributes["volume_level"] == 0.4
    assert len(state.attributes["source_list"]) == 15

    await call(hass, "media_player", "media_play", PLAYER)
    assert sent(cloud) == {"201": "play"}
    assert hass.states.get(PLAYER).state == "playing"
    await call(hass, "media_player", "media_pause", PLAYER)
    assert sent(cloud) == {"201": "pause"}
    assert hass.states.get(PLAYER).state == "paused"
    await call(hass, "media_player", "media_stop", PLAYER)
    assert sent(cloud) == {"201": "stop"}
    assert hass.states.get(PLAYER).state == "idle"
    await call(hass, "media_player", "volume_set", PLAYER, volume_level=0)
    assert sent(cloud) == {"209": 1}

    def track() -> int:
        return json.loads(sent(cloud)["202"])["id"] - 3219038 + 1

    await call(hass, "media_player", "media_next_track", PLAYER)
    assert track() == 4
    assert hass.states.get(PLAYER).attributes["media_title"] == "Golden Slumbers"
    await call(hass, "media_player", "media_previous_track", PLAYER)
    assert track() == 3
    await call(hass, "media_player", "select_source", PLAYER, source="Rain Shower")
    assert track() == 15
    await call(hass, "media_player", "media_next_track", PLAYER)
    assert track() == 1
    for media_id, number in (("7", 7), ("White Noise", 10)):
        await call(
            hass, "media_player", "play_media", PLAYER,
            media_content_type="music", media_content_id=media_id,
        )  # fmt: skip
        assert track() == number
    for media_id in ("0", "16", "x"):
        with pytest.raises(ServiceValidationError):
            await call(
                hass, "media_player", "play_media", PLAYER,
                media_content_type="music", media_content_id=media_id,
            )  # fmt: skip


async def test_unknown_values(hass: HomeAssistant, loaded: MockConfigEntry) -> None:
    coordinator = loaded.runtime_data.coordinator
    coordinator.data = {}
    coordinator.rssi = None
    coordinator.async_update_listeners()
    for entity_id in (
        LIGHT, PLAYER, f"switch.{PREFIX}_privacy_mode",
        f"sensor.{PREFIX}_room_temperature", f"sensor.{PREFIX}_wi_fi_signal",
    ):  # fmt: skip
        assert hass.states.get(entity_id).state == "unknown"


async def test_alert_cooldown(
    hass: HomeAssistant, loaded: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    """An alert within the cooldown extends it, and the sensor turns off once."""
    push = loaded.runtime_data.coordinator._on_lan_dps
    changes: list[str] = []
    hass.bus.async_listen(
        "state_changed",
        lambda event: (
            changes.append(event.data["new_state"].state)
            if event.data["entity_id"] == SOUND
            else None
        ),
    )

    async def after(seconds: int) -> None:
        freezer.tick(timedelta(seconds=seconds))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=False)

    assert hass.states.get(SOUND).state == "off"
    push({"141": "decibel_upload"})
    state = hass.states.get(SOUND)
    assert (state.state, state.attributes["alert_type"]) == ("on", "sound")
    assert hass.states.get(MOTION).state == "off"
    await after(20)
    push({"141": "decibel_upload"})
    await after(20)
    assert hass.states.get(SOUND).state == "on"
    await after(11)
    assert hass.states.get(SOUND).state == "off"
    assert "off" not in changes[:-1]

    push({"250": "motion_detection"})
    assert hass.states.get(MOTION).state == "on"


async def test_full_state_is_no_alert(
    hass: HomeAssistant, loaded: MockConfigEntry
) -> None:
    """The answer to the query on 3.4 may still hold the last alert."""
    coordinator = loaded.runtime_data.coordinator
    coordinator._on_lan_dps({**coordinator.data, "141": "decibel_upload"})
    assert hass.states.get(SOUND).state == "off"
