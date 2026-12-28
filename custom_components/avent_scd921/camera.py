"""The camera, streamed by the bridge over RTSP."""

from __future__ import annotations

import asyncio
import io
import logging
import shlex
import time
from typing import Any

from homeassistant.components.camera import Camera, CameraEntityFeature
from homeassistant.components.ffmpeg import async_get_image
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .bridge_state import stream_url
from .const import (
    CONF_SNAPSHOT_INTERVAL,
    DEFAULT_SNAPSHOT_INTERVAL,
    DOMAIN,
    DPS_PRIVACY,
)
from .coordinator import AventConfigEntry, AventCoordinator
from .entity import AventEntity

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 1
# A stream that was not running has to be negotiated with the monitor first.
OPEN_TIMEOUT = 15.0
READ_TIMEOUT = 10.0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AventConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the camera."""
    async_add_entities(
        [
            AventCamera(
                entry.runtime_data.coordinator,
                stream_url(entry),
                entry.options.get(CONF_SNAPSHOT_INTERVAL, DEFAULT_SNAPSHOT_INTERVAL),
            )
        ]
    )


def grab_keyframe(url: str) -> bytes | None:
    """Decode the first keyframe of a stream to a JPEG. Runs in the executor."""
    import av

    with av.open(
        url,
        options={"rtsp_transport": "tcp"},
        timeout=(OPEN_TIMEOUT, READ_TIMEOUT),
    ) as container:
        if not container.streams.video:
            return None
        stream = container.streams.video[0]
        stream.codec_context.skip_frame = "NONKEY"
        for frame in container.decode(stream):
            buffer = io.BytesIO()
            frame.to_image().save(buffer, format="JPEG", quality=90)
            return buffer.getvalue()
    return None


class AventCamera(AventEntity, Camera):
    """The camera of the baby unit."""

    _attr_supported_features = CameraEntityFeature.STREAM

    def __init__(
        self, coordinator: AventCoordinator, url: str, snapshot_interval: float
    ) -> None:
        """Initialise the camera."""
        AventEntity.__init__(self, coordinator, "camera")
        Camera.__init__(self)
        self._url = url
        self._snapshot_interval = snapshot_interval
        self._image: bytes | None = None
        self._image_time: float | None = None
        self._grab: asyncio.Task[bytes | None] | None = None
        self.stream_options["rtsp_transport"] = "tcp"

    @property
    def is_on(self) -> bool:
        """Return whether the camera sends video, which privacy mode stops."""
        return str(self._dp(DPS_PRIVACY)) != "1"

    async def stream_source(self) -> str | None:
        """Return the address of the stream."""
        return self._url if self.is_on else None

    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        """Return a still picture.

        It comes from the stream of Home Assistant while that runs. Otherwise a
        keyframe is taken from the bridge, which wakes the monitor, so within the
        snapshot interval the last picture serves again.
        """
        streaming = self.stream is not None and any(
            not output.idle for output in self.stream.outputs().values()
        )
        if streaming and self.stream:
            image = await self.stream.async_get_image(width, height)
            if image:
                self._keep(image)
                return image
        if self._image_time is not None and (
            time.monotonic() - self._image_time < self._snapshot_interval
        ):
            return self._image
        if self._grab is None or self._grab.done():
            self._grab = self.coordinator.config_entry.async_create_background_task(
                self.hass, self._async_grab(), f"{DOMAIN} snapshot"
            )
        # Home Assistant gives up after 10 seconds. The grab continues, and its
        # picture is there for the next request.
        return await asyncio.shield(self._grab)

    async def _async_grab(self) -> bytes | None:
        try:
            image = await self.hass.async_add_executor_job(grab_keyframe, self._url)
        except ImportError:
            image = await async_get_image(
                self.hass, f"-rtsp_transport tcp -i {shlex.quote(self._url)}"
            )
        except Exception as err:
            # The text of the error may hold the address, and with it the password.
            _LOGGER.debug("No picture from the bridge: %s", type(err).__name__)
            image = None
        if image:
            self._keep(image)
        return image

    def _keep(self, image: bytes) -> None:
        self._image = image
        self._image_time = time.monotonic()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the path on the bridge, without the password."""
        return {"rtsp_path": f"/{self.coordinator.device_id}"}
