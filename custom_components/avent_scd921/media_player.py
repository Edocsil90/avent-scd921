"""The lullaby player of the baby unit."""

from __future__ import annotations

from typing import Any

from homeassistant.components.media_player import (
    MediaPlayerDeviceClass,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
    MediaType,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import (
    DOMAIN,
    DPS_LULLABY_CONTROL,
    DPS_LULLABY_STATE,
    DPS_LULLABY_VOLUME,
    LULLABIES,
)
from .coordinator import AventConfigEntry
from .entity import AventEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AventConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the lullaby player."""
    async_add_entities([AventLullabyPlayer(entry.runtime_data.coordinator, "lullaby")])


class AventLullabyPlayer(AventEntity, MediaPlayerEntity):
    """Plays the 15 built-in lullabies."""

    _attr_device_class = MediaPlayerDeviceClass.SPEAKER
    _attr_media_content_type = MediaType.MUSIC
    _attr_source_list = list(LULLABIES)
    _attr_volume_step = 0.05
    _attr_supported_features = (
        MediaPlayerEntityFeature.PLAY
        | MediaPlayerEntityFeature.PAUSE
        | MediaPlayerEntityFeature.STOP
        | MediaPlayerEntityFeature.NEXT_TRACK
        | MediaPlayerEntityFeature.PREVIOUS_TRACK
        | MediaPlayerEntityFeature.SELECT_SOURCE
        | MediaPlayerEntityFeature.PLAY_MEDIA
        | MediaPlayerEntityFeature.VOLUME_SET
        | MediaPlayerEntityFeature.VOLUME_STEP
    )

    @property
    def state(self) -> MediaPlayerState | None:
        """Return the state. The monitor reports a pause like a stop."""
        reported = self._dp(DPS_LULLABY_STATE)
        if reported is None:
            return None
        if reported == "playing":
            return MediaPlayerState.PLAYING
        if self._dp(DPS_LULLABY_CONTROL) == "pause":
            return MediaPlayerState.PAUSED
        return MediaPlayerState.IDLE

    @property
    def volume_level(self) -> float | None:
        """Return the volume, 0 to 1."""
        try:
            return int(self._dp(DPS_LULLABY_VOLUME)) / 100
        except (TypeError, ValueError):
            return None

    @property
    def source(self) -> str | None:
        """Return the current lullaby."""
        track = self.coordinator.current_track
        return LULLABIES[track - 1] if track else None

    @property
    def media_title(self) -> str | None:
        """Return the current lullaby."""
        return self.source

    @property
    def media_track(self) -> int | None:
        """Return the number of the current lullaby."""
        return self.coordinator.current_track

    async def async_media_play(self) -> None:
        """Play, or resume after a pause."""
        await self.coordinator.async_control_lullaby("play")

    async def async_media_pause(self) -> None:
        """Pause."""
        await self.coordinator.async_control_lullaby("pause")

    async def async_media_stop(self) -> None:
        """Stop."""
        await self.coordinator.async_control_lullaby("stop")

    async def async_media_next_track(self) -> None:
        """Play the next lullaby."""
        await self._skip(1)

    async def async_media_previous_track(self) -> None:
        """Play the previous lullaby."""
        await self._skip(-1)

    async def _skip(self, step: int) -> None:
        # Selects the track by its id. The relative commands of the monitor skip
        # twice when a command has to be repeated.
        current = self.coordinator.current_track
        index = 0 if current is None else (current - 1 + step) % len(LULLABIES)
        await self.coordinator.async_play_track(index + 1)

    async def async_select_source(self, source: str) -> None:
        """Play a lullaby by its name."""
        await self.coordinator.async_play_track(LULLABIES.index(source) + 1)

    async def async_play_media(
        self, media_type: MediaType | str, media_id: str, **kwargs: Any
    ) -> None:
        """Play a lullaby by its number, 1 to 15, or by its name."""
        if media_id in LULLABIES:
            number = LULLABIES.index(media_id) + 1
        elif media_id.isdecimal() and 1 <= int(media_id) <= len(LULLABIES):
            number = int(media_id)
        else:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="unknown_track",
                translation_placeholders={"track": media_id},
            )
        await self.coordinator.async_play_track(number)

    async def async_set_volume_level(self, volume: float) -> None:
        """Set the volume. The monitor has no zero."""
        await self.coordinator.async_set_dps(
            {DPS_LULLABY_VOLUME: max(1, round(volume * 100))}
        )
