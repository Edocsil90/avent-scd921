"""Alert detection."""

from __future__ import annotations

import base64
import json
from typing import Any

import pytest

from custom_components.avent_scd921.alerts import Alert, AlertDetector, parse_record

NOW = 1_767_225_600.0


def record(cmd: str, time: float = NOW, **extra: Any) -> str:
    body = {"v": "4.0", "cmd": cmd, "alarm": True, "time": time, **extra}
    return base64.b64encode(json.dumps(body).encode()).decode()


def test_push_fires_every_time() -> None:
    detector = AlertDetector()
    for _ in range(2):
        assert detector.from_push({"141": "decibel_upload"}, NOW) == {Alert.SOUND}
        assert detector.from_push({"250": "motion_detection"}, NOW) == {Alert.MOTION}
    assert detector.from_push({"207": 2100}, NOW) == set()


def test_poll_fires_on_a_change_only() -> None:
    """The cloud keeps the text, so repeating it is not another alert."""
    detector = AlertDetector()
    alert = {"250": "motion_detection"}
    assert detector.from_poll(None, alert, NOW) == set()
    assert detector.from_poll(alert, alert, NOW) == set()
    assert detector.from_poll({"250": ""}, alert, NOW) == {Alert.MOTION}


@pytest.mark.parametrize(
    ("cmd", "alert"),
    [
        ("ipc_motion", Alert.MOTION),
        ("ipc_bang", Alert.SOUND),
        ("ipc_baby_cry", Alert.CRY),
    ],
)
def test_records(cmd: str, alert: Alert) -> None:
    detector = AlertDetector()
    detector.from_poll(None, {"212": record("ipc_motion", NOW - 60)}, NOW)
    # Seen before, new, seen again, older, then too old to matter.
    assert detector.from_push({"212": record("ipc_motion", NOW - 60)}, NOW) == set()
    assert detector.from_push({"212": record(cmd)}, NOW) == {alert}
    assert detector.from_poll({}, {"212": record(cmd)}, NOW) == set()
    assert detector.from_push({"212": record(cmd, NOW - 10)}, NOW) == set()
    assert detector.from_push({"212": record(cmd, NOW + 1)}, NOW + 500) == set()


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "",
        5,
        "%%%",
        "bm90IGpzb24=",
        record("ipc_unknown"),
        record("ipc_motion", alarm=False),
        '{"cmd": "ipc_motion"}',
    ],
)
def test_unreadable_records(raw: Any) -> None:
    assert parse_record(raw) is None


def test_plain_json_and_milliseconds() -> None:
    raw = json.dumps({"cmd": "ipc_cry", "time": NOW * 1000})
    assert parse_record(raw) == (Alert.CRY, NOW)
