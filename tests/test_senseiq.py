"""SenseIQ: the format, and what counts as current."""

from __future__ import annotations

import base64
import json
import time
from typing import Any
from unittest.mock import MagicMock

from homeassistant.core import HomeAssistant
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.avent_scd921.senseiq import (
    SenseIqTracker,
    SleepStage,
    Status,
    parse_session,
    parse_status,
)

from .conftest import DPS, ENTRY_DATA, LOCAL_KEY

PREMIUM = "7d9t0rygsm7ztnww"
START = 1_789_409_794
PRESENT = '{"r":"b","br":28}'
EMPTY = '{"r":"o","br":0}'


def session(**changes: Any) -> str:
    """Return a session in the form of the monitor, statistics included."""
    body = {
        "st": START, "sd": 1000, "css": "l", "cssd": 60,
        "ssd": [{"a": 240}, {"d": 700, "abr": 27, "brsd": "5.2"}], **changes,
    }  # fmt: skip
    return base64.b64encode(json.dumps(body).encode().hex().encode()).decode()


@pytest.mark.parametrize(
    ("raw", "status"),
    [
        (PRESENT, Status(True, 28)),
        ('{"r":"m","br":0}', Status(True, None)),
        (EMPTY, Status(False, None)),
        (base64.b64encode(PRESENT.encode()).decode(), Status(True, 28)),
        ("{}", None),
        ("", None),
        (None, None),
        ("bm90IGhleA==", None),
        ("[]", None),
        ('{"br": true}', None),
    ],
)
def test_status(raw: Any, status: Status | None) -> None:
    assert parse_status(raw) == status


def test_session() -> None:
    parsed = parse_session(session())
    assert parsed
    assert (parsed.start, parsed.seconds, parsed.stage) == (
        START,
        1000,
        SleepStage.LIGHT,
    )
    assert parsed.totals[SleepStage.DEEP] == 700
    assert parsed.totals[SleepStage.LIGHT] == 60
    assert sum(parsed.totals.values()) == parsed.seconds
    milliseconds = parse_session(session(st=START * 1000))
    assert milliseconds
    assert milliseconds.start == START


@pytest.mark.parametrize("changes", [{"st": 0}, {"sd": -1}, {"st": "x"}])
def test_unreadable_session(changes: dict[str, Any]) -> None:
    assert parse_session(session(**changes)) is None


def test_odd_segments_are_skipped() -> None:
    parsed = parse_session(session(ssd=["x", {"z": 5}, {"a": None}], css="z"))
    assert parsed
    assert parsed.stage is None
    assert sum(parsed.totals.values()) == 0
    assert parse_session(session(ssd=None))


def test_silence_means_an_empty_crib() -> None:
    tracker = SenseIqTracker()
    tracker.update(PRESENT, None, 1000, pushed=True)
    assert tracker.status(1050, local=True) == Status(True, 28)
    assert tracker.status(1100, local=True) == Status(False, None)

    # Without local pushes the cloud is believed for as long as it says so.
    tracker = SenseIqTracker()
    tracker.update(PRESENT, None, 1000, pushed=False)
    assert tracker.status(5000, local=True) == Status(True, 28)


def test_stage_of_a_running_session() -> None:
    end = START + 1000
    tracker = SenseIqTracker()
    assert tracker.stage(end, local=False) is None
    tracker.update(EMPTY, session(), end, pushed=False)
    assert tracker.stage(end + 200, local=False) is SleepStage.LIGHT
    assert tracker.stage(end + 400, local=False) is None
    assert tracker.stage(end - 500, local=False) is None

    # In view since before the last update: a long stage, not the end.
    tracker.update(PRESENT, session(), end, pushed=False)
    assert tracker.stage(end + 4000, local=False) is SleepStage.LIGHT
    # Back in the crib later: another session, which the monitor will announce.
    tracker.update(EMPTY, session(), end + 4100, pushed=False)
    tracker.update(PRESENT, session(), end + 5000, pushed=False)
    assert tracker.stage(end + 5100, local=False) is None


@pytest.fixture
async def premium(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    cloud: MagicMock,
    no_lan: None,
    state_dir: Any,
) -> MockConfigEntry:
    """An SCD971 with a baby asleep in view."""
    hass.config_entries.async_update_entry(
        entry, data={**ENTRY_DATA, "product_id": PREMIUM}
    )
    now = int(time.time())
    dps = {
        **{k: v for k, v in DPS.items() if k != "248"},
        "1": True,
        "3": PRESENT,
        "4": session(st=now - 1000),
        "12": False,
    }
    cloud.async_get_device.side_effect = lambda _: {
        "localKey": LOCAL_KEY,
        "isOnline": True,
        "dps": dict(dps),
    }
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_entities(
    hass: HomeAssistant, premium: MockConfigEntry, cloud: MagicMock
) -> None:
    def state(entity_id: str) -> str:
        found = hass.states.get(entity_id)
        assert found
        return found.state

    assert state("binary_sensor.nursery_baby_in_crib") == "on"
    assert state("sensor.nursery_breathing_rate") == "28"
    assert state("sensor.nursery_sleep_stage") == "light"
    length = hass.states.get("sensor.nursery_sleep_session")
    assert length
    assert float(length.state) == pytest.approx(1000 / 3600)
    assert length.attributes["deep_seconds"] == 700

    await hass.services.async_call(
        "switch",
        "turn_on",
        {"entity_id": "switch.nursery_cry_detection"},
        blocking=True,
    )
    assert cloud.async_publish_dps.await_args.args[1] == {"12": True}

    premium.runtime_data.coordinator._on_lan_dps({"3": EMPTY})
    assert state("binary_sensor.nursery_baby_in_crib") == "off"
    assert state("sensor.nursery_breathing_rate") == "unknown"

    # Off, SenseIQ knows nothing, which is not the same as an empty crib.
    premium.runtime_data.coordinator._on_lan_dps({"1": False, "3": PRESENT})
    for entity_id in (
        "binary_sensor.nursery_baby_in_crib",
        "sensor.nursery_sleep_stage",
    ):
        assert state(entity_id) == "unknown"


async def test_lullaby_ids_run_backwards(
    premium: MockConfigEntry, cloud: MagicMock
) -> None:
    await premium.runtime_data.coordinator.async_play_track(2)
    sent = json.loads(cloud.async_publish_dps.await_args.args[1]["202"])
    assert sent["id"] == 18768535


async def test_session_without_data(
    premium: MockConfigEntry, hass: HomeAssistant
) -> None:
    premium.runtime_data.coordinator._on_lan_dps({"4": ""})
    assert hass.states.get("sensor.nursery_sleep_session").state == "unknown"
