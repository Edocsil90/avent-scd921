"""Fixtures: a config entry, a mocked cloud and a simulated monitor."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Generator
import contextlib
import hashlib
import hmac
import json
import os
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from homeassistant.core import HomeAssistant
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.avent_scd921.api_cloud import CloudSession
from custom_components.avent_scd921.const import DOMAIN
from custom_components.avent_scd921.tuya_lan import pack_frame, read_frame

DEVICE_ID = "bf0000000000000000ab"
LOCAL_KEY = "0123456789abcdef"
SIGNING_KEY = "com.example.app_AA:BB_embedded_secret"

ENTRY_DATA: dict[str, Any] = {
    "app_key": "appkey",
    "signing_key": SIGNING_KEY,
    "ch_key": "chkey",
    "region": "eu",
    "country_code": "351",
    "email": "parent@example.com",
    "phone_id": "phone-1",
    "sid": "sid-1",
    "ecode": "ecode-1",
    "partner_identity": "partner",
    "uid": "uid-1",
    "api_host": "a1.tuyaeu.com",
    "mqtt_host": "m1.tuyaeu.com",
    "device_name": "Quarto do bebé",
    "local_key": LOCAL_KEY,
    "product_id": "kzm54lhabeeucq5a",
    "rtsp_password": "rtsp/secret",
}

# The data points an SCD921 reports, with neutral values.
DPS: dict[str, Any] = {
    "134": True,
    "138": False,
    "139": True,
    "141": "",
    "158": 50,
    "201": "stop",
    "207": 2150,
    "209": 40,
    "237": "0",
    "246": "stopping",
    "248": '{\\"bizcode\\":\\"phi-no-bm\\",\\"id\\":3219040,\\"errcode\\":0}',
    "250": "",
}

SESSION = CloudSession(
    uid="uid-1",
    sid="sid-2",
    ecode="ecode-2",
    partner_identity="partner",
    api_host="a1.tuyaeu.com",
    mqtt_host="m1.tuyaeu.com",
)


@pytest.fixture(autouse=True)
def _custom_integrations(enable_custom_integrations: None) -> None:
    """Load the integration from this repository."""


@pytest.fixture
def entry(hass: HomeAssistant) -> MockConfigEntry:
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        title="Quarto do bebé",
        unique_id=DEVICE_ID,
        data=dict(ENTRY_DATA),
        options={"alert_cooldown": 30},
    )
    config_entry.add_to_hass(hass)
    return config_entry


@pytest.fixture
def cloud() -> Generator[MagicMock]:
    """Replace the cloud client everywhere it is created."""
    api = MagicMock(api_host="a1.tuyaeu.com")
    api.async_get_device = AsyncMock(
        side_effect=lambda _: {
            "devId": DEVICE_ID,
            "name": "Quarto do bebé",
            "productId": "kzm54lhabeeucq5a",
            "localKey": LOCAL_KEY,
            "isOnline": True,
            "verSw": "1.4.0",
            "dps": dict(DPS),
            "lat": "38.7",
        }
    )
    api.async_get_rssi = AsyncMock(return_value=-61)
    api.async_get_lullabies = AsyncMock(return_value=[])
    api.async_publish_dps = AsyncMock()
    api.async_login = AsyncMock(return_value=SESSION)
    api.async_send_mfa_code = AsyncMock()
    api.async_list_devices = AsyncMock(
        return_value=[{"devId": DEVICE_ID, "productId": "kzm54lhabeeucq5a"}]
    )
    with (
        patch("custom_components.avent_scd921.AventCloudApi", return_value=api),
        patch(
            "custom_components.avent_scd921.config_flow.AventCloudApi", return_value=api
        ),
    ):
        yield api


@pytest.fixture
def state_dir(hass: HomeAssistant, tmp_path: Any) -> Any:
    """Keep the file for the bridge out of the shared test configuration."""
    hass.config.config_dir = str(tmp_path)
    return tmp_path


@pytest.fixture
def no_lan() -> Generator[AsyncMock]:
    """A network on which the monitor never answers."""

    async def forever(*_: Any) -> None:
        await asyncio.Event().wait()

    with (
        patch(
            "custom_components.avent_scd921.coordinator.TuyaLanClient.async_run",
            forever,
        ),
        patch("custom_components.avent_scd921.coordinator.LAN_START_TIMEOUT", 0.01),
    ):
        yield


@pytest.fixture
async def loaded(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    cloud: MagicMock,
    no_lan: None,
    state_dir: Any,
) -> MockConfigEntry:
    """A loaded entry that only has the cloud."""
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _ecb(key: bytes) -> Cipher[modes.ECB]:
    return Cipher(algorithms.AES(key), modes.ECB())


def encrypt(key: bytes, data: bytes, *, pad: bool = True) -> bytes:
    if pad:
        count = 16 - len(data) % 16
        data += bytes([count]) * count
    aes = _ecb(key).encryptor()
    return aes.update(data) + aes.finalize()


def decrypt(key: bytes, data: bytes) -> bytes:
    aes = _ecb(key).decryptor()
    plain = aes.update(data) + aes.finalize()
    return plain[: -plain[-1]]


class FakeMonitor:
    """The device side of the local protocol, over a real socket."""

    def __init__(self, version: str, key: str = LOCAL_KEY) -> None:
        self.version = version
        self.key = key.encode()
        self.port = 0
        self.dps: dict[str, Any] = dict(DPS)
        self.commands: list[dict[str, Any]] = []
        self.received: list[int] = []
        self.acknowledge = True
        self.return_code = 0
        self.connections = 0
        self._session_key = self.key
        self._writer: asyncio.StreamWriter | None = None
        self._server: asyncio.Server | None = None

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        self.drop()
        if self._server:
            self._server.close()

    def drop(self) -> None:
        if self._writer:
            self._writer.close()

    @property
    def _hmac(self) -> bytes | None:
        return self._session_key if self.version == "3.4" else None

    async def push(self, dps: dict[str, Any], key: bytes | None = None) -> None:
        body = {"dps": dps}
        if self.version == "3.4":
            body = {"protocol": 4, "t": 1, "data": {"dps": dps}}
        await self._send(8, json.dumps(body).encode(), key=key)

    async def _send(
        self, command: int, body: bytes, *, sequence: int = 0, key: bytes | None = None
    ) -> None:
        assert self._writer
        key = key or self._session_key
        header = self.version.encode() + bytes(12) if command == 8 else b""
        if not body and self.version == "3.3":
            payload = b""
        elif self.version == "3.4":
            payload = encrypt(key, header + body)
        else:
            payload = header + encrypt(key, body)
        code = bytes([0, 0, 0, self.return_code if command in (7, 13) else 0])
        self._writer.write(pack_frame(sequence, command, code + payload, self._hmac))
        await self._writer.drain()

    async def _serve(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        self._writer = writer
        self._session_key = self.key
        self.connections += 1
        with contextlib.suppress(Exception):
            while True:
                await self._answer(await read_frame(reader, self._hmac))
        writer.close()

    async def _answer(self, frame: Any) -> None:
        self.received.append(frame.command)
        if frame.command == 3:
            self._client_nonce = decrypt(self.key, frame.payload)
            self._nonce = os.urandom(16)
            proof = hmac.new(self.key, self._client_nonce, hashlib.sha256).digest()
            await self._send(4, self._nonce + proof)
        elif frame.command == 5:
            expected = hmac.new(self.key, self._nonce, hashlib.sha256).digest()
            assert decrypt(self.key, frame.payload) == expected
            mixed = bytes(
                a ^ b for a, b in zip(self._client_nonce, self._nonce, strict=True)
            )
            self._session_key = encrypt(self.key, mixed, pad=False)
        elif frame.command == 9:
            await self._send(9, b"", sequence=frame.sequence)
        elif frame.command == 16:
            await self._send(16, json.dumps({"dps": self.dps}).encode())
        elif frame.command in (7, 13):
            payload = frame.payload
            if self.version == "3.3":
                assert payload[:3] == b"3.3"
                body = json.loads(decrypt(self.key, payload[15:]))
                dps = body["dps"]
            else:
                plain = decrypt(self._session_key, payload)
                assert plain[:3] == b"3.4"
                dps = json.loads(plain[15:])["data"]["dps"]
            self.commands.append(dps)
            if self.acknowledge:
                await self._send(frame.command, b"", sequence=frame.sequence)


@pytest.fixture(params=["3.3", "3.4"])
async def monitor(
    request: pytest.FixtureRequest, socket_enabled: None
) -> AsyncGenerator[FakeMonitor]:
    """A simulated monitor, once for each protocol."""
    device = FakeMonitor(request.param)
    await device.start()
    yield device
    await device.stop()
