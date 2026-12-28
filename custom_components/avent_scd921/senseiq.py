"""Reads the SenseIQ data of the Premium monitors.

The format was documented by the aventproxy project from an SCD971 and an SCD973:

* data point 3 is the live status, JSON such as ``{"r": "b", "br": 28}``: a flag,
  which is ``o`` for an empty crib, and the breaths per minute;
* data point 4 is the current or the last sleep session, JSON in hexadecimal in
  base64: its start, its length, and the stages.
"""

from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass, field
from enum import StrEnum
import json
from typing import Any

# On the local network the status comes every few seconds while the baby is in
# view, and just stops when the baby leaves.
STATUS_TIMEOUT = 60.0
# The session is only written when the stage changes, so an old one may be over.
SESSION_TIMEOUT = 300.0
CLOCK_TOLERANCE = 120.0

_EMPTY_CRIB = "o"


class SleepStage(StrEnum):
    """The stages of a session."""

    AWAKE = "awake"
    LIGHT = "light"
    DEEP = "deep"
    OUT = "out"
    SETTLING = "settling"


_STAGES = {
    "a": SleepStage.AWAKE,
    "l": SleepStage.LIGHT,
    "d": SleepStage.DEEP,
    "o": SleepStage.OUT,
    "i": SleepStage.SETTLING,
}


@dataclass(frozen=True, slots=True)
class Status:
    """What SenseIQ sees now."""

    present: bool
    breaths_per_minute: int | None


@dataclass(frozen=True, slots=True)
class Session:
    """A sleep session."""

    start: int
    seconds: int
    stage: SleepStage | None
    totals: dict[SleepStage, int] = field(default_factory=dict)

    @property
    def end(self) -> int:
        """When the monitor last wrote the session."""
        return self.start + self.seconds


def _count(value: Any) -> int | None:
    """Return a whole number from zero up, None for anything else."""
    if isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if number >= 0 else None


def _load(raw: Any) -> dict[str, Any] | None:
    """Read JSON that may be wrapped in base64, and in hexadecimal inside it."""
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        text = raw.strip()
        if not text.startswith("{"):
            text = base64.b64decode(text, validate=True).decode().strip()
        if not text.startswith("{"):
            text = bytes.fromhex(text).decode()
        data = json.loads(text)
    except (binascii.Error, ValueError):
        return None
    return data if isinstance(data, dict) else None


def parse_status(raw: Any) -> Status | None:
    """Read data point 3."""
    data = _load(raw)
    if data is None:
        return None
    breaths = _count(data.get("br")) or None
    flag = data.get("r")
    if breaths is None and not (isinstance(flag, str) and flag):
        return None
    return Status(breaths is not None or flag != _EMPTY_CRIB, breaths)


def parse_session(raw: Any) -> Session | None:
    """Read data point 4."""
    data = _load(raw)
    if data is None:
        return None
    start, seconds = _count(data.get("st")), _count(data.get("sd"))
    if not start or seconds is None:
        return None
    if start > 1_000_000_000_000:
        start //= 1000
    stage = _STAGES.get(str(data.get("css")))
    totals = dict.fromkeys(SleepStage, 0)
    segments = data.get("ssd")
    for segment in segments if isinstance(segments, list) else []:
        # Breathing statistics can stand next to the stage.
        for code, value in segment.items() if isinstance(segment, dict) else ():
            if code in _STAGES:
                totals[_STAGES[code]] += _count(value) or 0
    if stage:
        totals[stage] += _count(data.get("cssd")) or 0
    return Session(start, seconds, stage, totals)


class SenseIqTracker:
    """Tells what is current from what the monitor left behind."""

    def __init__(self) -> None:
        """Initialise the tracker."""
        self._status: Status | None = None
        self._pushed_at: float | None = None
        self._present_since: float | None = None
        self.session: Session | None = None

    def update(
        self, raw_status: Any, raw_session: Any, now: float, *, pushed: bool
    ) -> None:
        """Take over new values. ``pushed`` means that the status came locally."""
        self._status = parse_status(raw_status)
        self.session = parse_session(raw_session)
        if pushed:
            self._pushed_at = now
        if self._status is None or not self._status.present:
            self._present_since = None
        elif self._present_since is None:
            self._present_since = now

    def status(self, now: float, *, local: bool) -> Status | None:
        """Return the live status.

        A monitor that pushed its status locally and went silent has lost sight
        of the baby. Without pushes the cloud is all there is, and it is believed.
        """
        if (
            local
            and self._status
            and self._status.present
            and self._pushed_at is not None
            and now - self._pushed_at > STATUS_TIMEOUT
        ):
            self._present_since = None
            return Status(False, None)
        return self._status

    def stage(self, now: float, *, local: bool) -> SleepStage | None:
        """Return the stage of a session that still runs."""
        if self.session is None:
            return None
        age = now - self.session.end
        if age < -CLOCK_TOLERANCE:
            return None
        # A long stage goes without an update. The session still runs if the baby
        # has been in view ever since the last one.
        status = self.status(now, local=local)
        unbroken = (
            status is not None
            and status.present
            and self._present_since is not None
            and self._present_since <= self.session.end + CLOCK_TOLERANCE
        )
        return self.session.stage if age <= SESSION_TIMEOUT or unbroken else None
