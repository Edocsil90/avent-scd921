"""Turns data points into sound and motion alerts.

These monitors have two ways of reporting an alert:

* data points 141 and 250 take a fixed text. An SCD921/26 on firmware 1.4.0 does
  this. The text carries no time and stays in the cloud after the alert, so only
  a push from the monitor, or a change between two polls, is news;
* data point 212 takes a record, base64 JSON, with a command and a time. The
  Premium monitors and other firmware do this. The time tells old from new.
"""

from __future__ import annotations

import base64
import binascii
from enum import StrEnum
import json
from typing import Any

from .const import DPS_ALARM_RECORD, DPS_MOTION_EVENT, DPS_SOUND_EVENT

# An older record is history, for instance after a restart.
MAX_RECORD_AGE = 180.0


class Alert(StrEnum):
    """The kinds of alert."""

    CRY = "cry"
    SOUND = "sound"
    MOTION = "motion"


_EVENT_VALUES = {
    (DPS_SOUND_EVENT, "decibel_upload"): Alert.SOUND,
    (DPS_MOTION_EVENT, "motion_detection"): Alert.MOTION,
}

_RECORD_COMMANDS = {
    "ipc_motion": Alert.MOTION,
    "ipc_move": Alert.MOTION,
    "ipc_human": Alert.MOTION,
    "ipc_bang": Alert.SOUND,
    "ipc_sound": Alert.SOUND,
    "ipc_decibel": Alert.SOUND,
    "ipc_cry": Alert.CRY,
    "ipc_baby_cry": Alert.CRY,
}


def parse_record(raw: Any) -> tuple[Alert, float] | None:
    """Return the kind and the time of an alarm record."""
    if not isinstance(raw, str) or not raw:
        return None
    try:
        text = (
            raw
            if raw.lstrip().startswith("{")
            else base64.b64decode(raw, validate=True)
        )
        record = json.loads(text)
        kind = _RECORD_COMMANDS.get(str(record["cmd"]).lower())
        stamp = float(record["time"])
    except (binascii.Error, ValueError, KeyError, TypeError):
        return None
    if kind is None or record.get("alarm") is False:
        return None
    return kind, stamp / 1000 if stamp > 1e11 else stamp


class AlertDetector:
    """Finds the alerts in pushes and polls, each one once."""

    def __init__(self) -> None:
        """Initialise the detector."""
        self._last_record: float | None = None

    def from_push(self, dps: dict[str, Any], now: float) -> set[Alert]:
        """Return the alerts in data points the monitor just pushed."""
        alerts = {
            alert
            for (key, value), alert in _EVENT_VALUES.items()
            if dps.get(key) == value
        }
        return alerts | self._from_record(dps, now)

    def from_poll(
        self, old: dict[str, Any] | None, new: dict[str, Any], now: float
    ) -> set[Alert]:
        """Return the alerts that appeared since the previous poll."""
        if old is None:
            # The first state is history.
            if record := parse_record(new.get(DPS_ALARM_RECORD)):
                self._last_record = record[1]
            return set()
        alerts = {
            alert
            for (key, value), alert in _EVENT_VALUES.items()
            if new.get(key) == value and old.get(key) != value
        }
        return alerts | self._from_record(new, now)

    def _from_record(self, dps: dict[str, Any], now: float) -> set[Alert]:
        record = parse_record(dps.get(DPS_ALARM_RECORD))
        if record is None:
            return set()
        kind, stamp = record
        if self._last_record is not None and stamp <= self._last_record:
            return set()
        self._last_record = stamp
        return {kind} if now - stamp <= MAX_RECORD_AGE else set()
