"""The camera and its still pictures."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import av
from homeassistant.components.camera import async_get_image, async_get_stream_source
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.avent_scd921.camera import AventCamera, grab_keyframe

from .conftest import DEVICE_ID

CAMERA = "camera.quarto_do_bebe_camera"
GRAB = "custom_components.avent_scd921.camera.grab_keyframe"


@pytest.fixture
def camera(hass: HomeAssistant, loaded: MockConfigEntry) -> AventCamera:
    entity = hass.data["camera"].get_entity(CAMERA)
    assert isinstance(entity, AventCamera)
    return entity


def test_keyframe_to_jpeg(tmp_path: Path) -> None:
    path = tmp_path / "video.mp4"
    with av.open(str(path), "w") as container:
        stream = container.add_stream("mpeg4", rate=5)
        stream.width, stream.height, stream.pix_fmt = 64, 48, "yuv420p"
        for _ in range(5):
            container.mux(stream.encode(av.VideoFrame(64, 48, "yuv420p")))
        container.mux(stream.encode())
    image = grab_keyframe(str(path))
    assert image
    assert image.startswith(b"\xff\xd8")


def test_stream_without_video(tmp_path: Path) -> None:
    path = tmp_path / "sound.wav"
    with av.open(str(path), "w") as container:
        stream = container.add_stream("pcm_s16le", rate=8000, layout="mono")
        frame = av.AudioFrame("s16", "mono", 160)
        frame.sample_rate = 8000
        container.mux(stream.encode(frame))
        container.mux(stream.encode())
    assert grab_keyframe(str(path)) is None


async def test_stream_source_and_privacy(
    hass: HomeAssistant, loaded: MockConfigEntry, camera: AventCamera
) -> None:
    assert await async_get_stream_source(hass, CAMERA) == (
        f"rtsp://homeassistant:rtsp%2Fsecret@127.0.0.1:38554/{DEVICE_ID}"
    )
    assert "secret" not in str(hass.states.get(CAMERA).attributes)
    loaded.runtime_data.coordinator._on_lan_dps({"237": "1"})
    assert await camera.stream_source() is None
    with pytest.raises(HomeAssistantError):
        await async_get_image(hass, CAMERA)


async def test_picture_is_reused(hass: HomeAssistant, camera: AventCamera) -> None:
    with patch(GRAB, return_value=b"jpeg") as grab:
        for _ in range(3):
            assert (await async_get_image(hass, CAMERA)).content == b"jpeg"
        assert grab.call_count == 1
        camera._snapshot_interval = 0
        await async_get_image(hass, CAMERA)
        assert grab.call_count == 2


async def test_requests_share_a_grab(hass: HomeAssistant, camera: AventCamera) -> None:
    with patch(GRAB, return_value=b"jpeg") as grab:
        images = await asyncio.gather(*(camera.async_camera_image() for _ in range(4)))
    assert images == [b"jpeg"] * 4
    assert grab.call_count == 1


async def test_failed_grab(
    hass: HomeAssistant, camera: AventCamera, caplog: pytest.LogCaptureFixture
) -> None:
    error = OSError("rtsp://homeassistant:rtsp%2Fsecret@127.0.0.1")
    with patch(GRAB, side_effect=error):
        assert await camera.async_camera_image() is None
    assert "No picture from the bridge: OSError" in caplog.text
    assert "secret" not in caplog.text


async def test_ffmpeg_without_pyav(hass: HomeAssistant, camera: AventCamera) -> None:
    with (
        patch(GRAB, side_effect=ImportError),
        patch(
            "custom_components.avent_scd921.camera.async_get_image",
            AsyncMock(return_value=b"ffmpeg"),
        ) as ffmpeg,
    ):
        assert await camera.async_camera_image() == b"ffmpeg"
    assert ffmpeg.await_args.args[1].startswith("-rtsp_transport tcp -i rtsp://")


@pytest.mark.parametrize("idle", [True, False])
async def test_running_stream_gives_the_picture(
    hass: HomeAssistant, camera: AventCamera, idle: bool
) -> None:
    camera.stream = MagicMock()
    camera.stream.outputs.return_value = {"hls": MagicMock(idle=idle)}
    camera.stream.async_get_image = AsyncMock(return_value=b"stream")
    with patch(GRAB, return_value=b"grab"):
        assert await camera.async_camera_image() == (b"grab" if idle else b"stream")
    camera.stream = None
