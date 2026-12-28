"""The local protocol, against independent vectors and a simulated monitor."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable
import json
from pathlib import Path
import socket
from typing import Any
from unittest.mock import patch

import pytest

from custom_components.avent_scd921 import tuya_lan
from custom_components.avent_scd921.tuya_lan import (
    Command,
    DiscoveredDevice,
    LanAuthError,
    LanError,
    TuyaLanClient,
    TuyaLanConnection,
    async_discover,
    parse_broadcast,
    unpack_frame,
)

from .conftest import DEVICE_ID, LOCAL_KEY, FakeMonitor

# Written by tinytuya 1.20, an independent implementation of the protocol.
VECTORS = json.loads(
    (Path(__file__).parent / "fixtures/tinytuya_frames.json").read_text()
)


async def until(condition: Callable[[], Any], timeout: float = 3) -> None:
    async with asyncio.timeout(timeout):
        while not condition():  # noqa: ASYNC110
            await asyncio.sleep(0.005)


class _Writer:
    def __init__(self) -> None:
        self.data = b""

    def write(self, data: bytes) -> None:
        self.data += data

    async def drain(self) -> None: ...


@pytest.mark.parametrize("version", ["3.3", "3.4"])
async def test_frames_match_tinytuya(version: str) -> None:
    """The frames are identical, byte for byte."""
    suffix = version.replace(".", "")
    connection = TuyaLanConnection(DEVICE_ID, LOCAL_KEY, "host", version, print)
    writer = _Writer()
    connection._writer = writer  # type: ignore[assignment]
    await connection._send(Command.HEARTBEAT, connection._heartbeat_payload())
    assert writer.data.hex() == VECTORS[f"heartbeat_{suffix}"]

    writer.data = b""
    with (
        patch.object(tuya_lan.time, "time", return_value=VECTORS["time"]),
        patch.object(tuya_lan, "COMMAND_TIMEOUT", 0.01),
        pytest.raises(LanError),
    ):
        await connection.async_set_dps({"138": True})
    assert writer.data.hex() == VECTORS[f"control_{suffix}"]

    if version == "3.4":
        writer.data = b""
        connection._sequence = 1
        await connection._send(Command.DP_QUERY_NEW, b"{}")
        assert writer.data.hex() == VECTORS["query_34"]


@pytest.mark.parametrize("version", ["3.3", "3.4"])
def test_reads_pushes_of_tinytuya(version: str) -> None:
    received: list[dict[str, Any]] = []
    connection = TuyaLanConnection(DEVICE_ID, LOCAL_KEY, "h", version, received.append)
    data = bytes.fromhex(VECTORS[f"push_{version.replace('.', '')}"])
    connection._handle(unpack_frame(data, connection._hmac_key))
    assert received == [{"207": 2150}]


def test_broadcasts() -> None:
    assert parse_broadcast(bytes.fromhex(VECTORS["broadcast_33"])) == DiscoveredDevice(
        DEVICE_ID, "192.0.2.10", "3.3"
    )
    device = parse_broadcast(bytes.fromhex(VECTORS["broadcast_35"]))
    assert device
    assert device.version == "3.5"
    for junk in (
        b"",
        b"junk",
        bytes.fromhex("000055aa") + bytes(20),
        bytes.fromhex("00006699") + bytes(60),
    ):
        assert parse_broadcast(junk) is None


def test_damaged_frames() -> None:
    data = bytearray.fromhex(VECTORS["push_33"])
    data[30] ^= 1
    with pytest.raises(LanError, match="checksum"):
        unpack_frame(bytes(data))
    with pytest.raises(LanAuthError):
        unpack_frame(bytes.fromhex(VECTORS["push_34"]), b"another key 1234")
    with pytest.raises(LanError, match="short"):
        unpack_frame(bytes.fromhex("000055aa") + bytes(14))


async def test_stream_resynchronises() -> None:
    reader = asyncio.StreamReader()
    reader.feed_data(b"noise!" + bytes.fromhex(VECTORS["push_33"]))
    assert (await tuya_lan.read_frame(reader)).command == Command.STATUS
    reader.feed_data(bytes.fromhex("000055aa0000000000000008ffffffff"))
    with pytest.raises(LanError, match="length"):
        await tuya_lan.read_frame(reader)


def test_rejects_bad_parameters() -> None:
    with pytest.raises(LanError, match=r"3\.5"):
        TuyaLanConnection(DEVICE_ID, LOCAL_KEY, "h", "3.5", print)
    with pytest.raises(LanAuthError):
        TuyaLanConnection(DEVICE_ID, "", "h", "3.3", print)


class Session:
    """A running client together with what it reported."""

    def __init__(self, monitor: FakeMonitor, **kwargs: Any) -> None:
        self.dps: dict[str, Any] = {}
        self.states: list[bool] = []
        options = {"last_host": "127.0.0.1", "last_version": monitor.version, **kwargs}
        self.client = TuyaLanClient(
            DEVICE_ID,
            options.pop("local_key", LOCAL_KEY),
            self.dps.update,
            self.states.append,
            port=monitor.port,
            **options,
        )
        self.task = asyncio.create_task(self.client.async_run())

    async def stop(self) -> None:
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)


@pytest.fixture(autouse=True)
def _fast() -> Any:
    with patch.object(tuya_lan, "RECONNECT_DELAYS", (0.01,)):
        yield


@pytest.fixture
async def session(monitor: FakeMonitor) -> AsyncGenerator[Session]:
    running = Session(monitor)
    assert await running.client.async_wait_first_attempt(3)
    yield running
    await running.stop()


async def test_state_and_push(monitor: FakeMonitor, session: Session) -> None:
    """3.4 is asked for its state; 3.3 would not answer, so it is not asked."""
    if monitor.version == "3.4":
        await until(lambda: session.dps.get("207") == 2150)
    await monitor.push({"207": 1990})
    await until(lambda: session.dps.get("207") == 1990)
    assert (16 in monitor.received) is (monitor.version == "3.4")
    assert 0x12 not in monitor.received


async def test_commands_go_one_by_one(monitor: FakeMonitor, session: Session) -> None:
    await session.client.async_set_dps({"202": "x", "201": "play"})
    assert monitor.commands == [{"202": "x"}, {"201": "play"}]


async def test_push_confirms_command(monitor: FakeMonitor, session: Session) -> None:
    monitor.acknowledge = False
    command = asyncio.create_task(session.client.async_set_dps({"138": True}))
    await until(lambda: monitor.commands)
    await monitor.push({"138": True})
    await command


async def test_unconfirmed_and_refused(monitor: FakeMonitor, session: Session) -> None:
    monitor.return_code = 1
    with pytest.raises(LanError, match="refused"):
        await session.client.async_set_dps({"138": True})
    monitor.acknowledge = False
    with (
        patch.object(tuya_lan, "COMMAND_TIMEOUT", 0.05),
        pytest.raises(LanError, match="confirm"),
    ):
        await session.client.async_set_dps({"138": True})


async def test_reconnects(monitor: FakeMonitor, session: Session) -> None:
    monitor.drop()
    await until(lambda: monitor.connections == 2 and session.client.connected)
    assert session.states == [True, False, True]
    await session.client.async_set_dps({"138": True})


async def test_command_fails_when_connection_drops(
    monitor: FakeMonitor, session: Session
) -> None:
    monitor.acknowledge = False
    command = asyncio.create_task(session.client.async_set_dps({"138": True}))
    await until(lambda: monitor.commands)
    monitor.drop()
    with pytest.raises(LanError):
        await command


async def test_silent_monitor_is_dropped(monitor: FakeMonitor) -> None:
    with (
        patch.object(tuya_lan, "HEARTBEAT_INTERVAL", 0.02),
        patch.object(tuya_lan, "SILENCE_TIMEOUT", -1),
    ):
        running = Session(monitor)
        await until(lambda: monitor.connections >= 2)
        await running.stop()


async def test_new_local_key(monitor: FakeMonitor, session: Session) -> None:
    await session.client.async_set_local_key(LOCAL_KEY)
    assert monitor.connections == 1
    monitor.key = b"fedcba9876543210"
    await session.client.async_set_local_key("fedcba9876543210")
    await until(lambda: monitor.connections == 2 and session.client.connected)
    await session.client.async_set_dps({"138": True})


async def test_wrong_key(
    monitor: FakeMonitor, caplog: pytest.LogCaptureFixture
) -> None:
    """3.4 fails the handshake, 3.3 fails on the first push."""
    with patch.object(tuya_lan, "async_discover", return_value=None):
        running = Session(monitor, local_key="wrong-key-123456")
        await running.client.async_wait_first_attempt(3)
        if monitor.version == "3.3":
            await monitor.push({"207": 1990})
            await until(
                lambda: "does not decrypt" in caplog.text or "whole AES" in caplog.text
            )
        assert not running.dps
        await until(lambda: not running.client.connected)
        await running.stop()


async def test_finds_version_of_a_fixed_host(monitor: FakeMonitor) -> None:
    with patch.object(tuya_lan, "CONNECT_TIMEOUT", 0.3):
        running = Session(monitor, fixed_host="127.0.0.1", last_version=None)
        assert await running.client.async_wait_first_attempt(3)
    assert running.client.version == monitor.version
    await running.stop()


async def test_discovery_after_a_move(
    monitor: FakeMonitor, caplog: pytest.LogCaptureFixture
) -> None:
    found = DiscoveredDevice(DEVICE_ID, "127.0.0.1", monitor.version)
    with patch.object(tuya_lan, "async_discover", side_effect=[None, found]):
        running = Session(monitor, last_host=None)
        assert not await running.client.async_wait_first_attempt(3)
        with pytest.raises(LanError):
            await running.client.async_set_dps({"138": True})
        await until(lambda: running.client.connected)
        assert "not found on the local network" in caplog.text
        await running.stop()


async def test_protocol_35_is_named(
    monitor: FakeMonitor, caplog: pytest.LogCaptureFixture
) -> None:
    found = DiscoveredDevice(DEVICE_ID, "127.0.0.1", "3.5")
    with patch.object(tuya_lan, "async_discover", return_value=found):
        running = Session(monitor, last_host=None)
        await until(lambda: "speaks protocol 3.5" in caplog.text)
        await asyncio.sleep(0.05)
        await running.stop()
    warnings = [
        r for r in caplog.records if r.levelname == "WARNING" and "3.5" in r.message
    ]
    assert len(warnings) == 1


async def test_discover_listens(socket_enabled: None) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.bind(("", 0))
        port = probe.getsockname()[1]
    with patch.object(tuya_lan, "_UDP_PORTS", (port,)):
        search = asyncio.create_task(async_discover(DEVICE_ID, 3))
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
            await asyncio.sleep(0.05)
            sender.sendto(b"junk", ("127.0.0.1", port))
            sender.sendto(bytes.fromhex(VECTORS["broadcast_33"]), ("127.0.0.1", port))
            device = await search
        assert device
        assert device.host == "192.0.2.10"
        assert await async_discover("another", 0.01) is None


async def test_discover_without_ports() -> None:
    with patch.object(tuya_lan, "_broadcast_socket", side_effect=OSError):
        assert await async_discover(DEVICE_ID, 0.01) is None
