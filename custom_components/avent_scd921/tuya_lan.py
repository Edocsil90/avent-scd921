"""Async client for the local Tuya protocol, versions 3.3 and 3.4.

One persistent TCP connection to port 6668 carries the heartbeats, the changes
the monitor pushes and the commands. Two behaviours of these monitors, both
documented by the aventproxy project, shape this module:

* a command with several data points is ignored for some of them, so each value
  goes out in a frame of its own;
* on 3.3 a state query goes unanswered and UPDATEDPS (0x12) crashes the
  firmware, so the state is queried on 3.4 only and 0x12 is never sent.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import contextlib
from dataclasses import dataclass
from enum import IntEnum
import hashlib
import hmac
import json
import logging
import os
import socket
import struct
import time
from typing import Any
import zlib

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_LOGGER = logging.getLogger(__name__)

TCP_PORT = 6668
SUPPORTED_VERSIONS = ("3.3", "3.4")

CONNECT_TIMEOUT = 5.0
COMMAND_TIMEOUT = 3.0
DISCOVERY_TIMEOUT = 12.0
HEARTBEAT_INTERVAL = 10.0
# The monitor drops a silent connection after 30 to 45 seconds; three missed
# heartbeats mean it is gone.
SILENCE_TIMEOUT = 3 * HEARTBEAT_INTERVAL + 5.0
RECONNECT_DELAYS = (1.0, 5.0, 15.0, 30.0, 60.0)

_PREFIX = 0x000055AA
_SUFFIX = 0x0000AA55
_PREFIX_BYTES = struct.pack(">I", _PREFIX)
_PREFIX_35_BYTES = bytes.fromhex("00006699")
_HEADER = struct.Struct(">IIII")
_MAX_FRAME = 64 * 1024

# Key of the discovery broadcasts. It is the same for every Tuya device.
_UDP_KEY = hashlib.md5(b"yGAdlopoPVldABfn").digest()
_UDP_PORTS = (6666, 6667)


class Command(IntEnum):
    """The command words this client uses."""

    SESSION_START = 0x03
    SESSION_RESPONSE = 0x04
    SESSION_FINISH = 0x05
    CONTROL = 0x07
    STATUS = 0x08
    HEARTBEAT = 0x09
    CONTROL_NEW = 0x0D
    DP_QUERY_NEW = 0x10


# These go out without the protocol version in front of the payload.
_NO_VERSION_HEADER = frozenset(
    {
        Command.SESSION_START,
        Command.SESSION_RESPONSE,
        Command.SESSION_FINISH,
        Command.HEARTBEAT,
        Command.DP_QUERY_NEW,
    }
)


class LanError(Exception):
    """The local connection failed or a command was not confirmed."""


class LanAuthError(LanError):
    """The monitor and this client do not share the same local key."""


@dataclass(frozen=True, slots=True)
class Frame:
    """A received frame, its payload still encrypted."""

    sequence: int
    command: int
    return_code: int | None
    payload: bytes


@dataclass(frozen=True, slots=True)
class DiscoveredDevice:
    """What a monitor announces about itself."""

    device_id: str
    host: str
    version: str


# --- Encryption --------------------------------------------------------------


def _aes_encrypt(key: bytes, data: bytes, *, pad: bool = True) -> bytes:
    if pad:
        count = 16 - len(data) % 16
        data += bytes([count]) * count
    encryptor = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
    return encryptor.update(data) + encryptor.finalize()


def _aes_decrypt(key: bytes, data: bytes) -> bytes:
    if not data or len(data) % 16:
        raise LanAuthError("The payload is not made of whole AES blocks")
    decryptor = Cipher(algorithms.AES(key), modes.ECB()).decryptor()
    plain = decryptor.update(data) + decryptor.finalize()
    count = plain[-1]
    if not 1 <= count <= 16 or plain[-count:] != bytes([count]) * count:
        raise LanAuthError("The payload does not decrypt with this local key")
    return plain[:-count]


# --- Frames ------------------------------------------------------------------


def pack_frame(
    sequence: int, command: int, payload: bytes, hmac_key: bytes | None = None
) -> bytes:
    """Build a frame, closed by a CRC32 (3.3) or an HMAC-SHA256 (3.4)."""
    trailer = 32 if hmac_key else 4
    data = _HEADER.pack(_PREFIX, sequence, command, len(payload) + trailer + 4)
    data += payload
    if hmac_key:
        data += hmac.new(hmac_key, data, hashlib.sha256).digest()
    else:
        data += struct.pack(">I", zlib.crc32(data))
    return data + struct.pack(">I", _SUFFIX)


def unpack_frame(data: bytes, hmac_key: bytes | None = None) -> Frame:
    """Check a complete frame and split it."""
    _, sequence, command, _ = _HEADER.unpack_from(data)
    trailer = 32 if hmac_key else 4
    if len(data) < _HEADER.size + trailer + 4:
        raise LanError("The frame is too short")
    signed, check = data[: -trailer - 4], data[-trailer - 4 : -4]
    if hmac_key:
        if not hmac.compare_digest(
            check, hmac.new(hmac_key, signed, hashlib.sha256).digest()
        ):
            raise LanAuthError("The frame is not signed with this key")
    elif check != struct.pack(">I", zlib.crc32(signed)):
        raise LanError("The checksum of the frame is wrong")

    payload = signed[_HEADER.size :]
    return_code = None
    # Answers start with a small return code. Ciphertext and the "3.3" header
    # never look like one.
    if len(payload) >= 4 and payload[:3] == b"\0\0\0":
        return_code = payload[3]
        payload = payload[4:]
    return Frame(sequence, command, return_code, payload)


async def read_frame(
    reader: asyncio.StreamReader, hmac_key: bytes | None = None
) -> Frame:
    """Read one frame, skipping anything in front of its prefix."""
    head = await reader.readexactly(_HEADER.size)
    skipped = 0
    while head[:4] != _PREFIX_BYTES:
        if skipped >= _MAX_FRAME:
            raise LanError("The stream carries no Tuya frames")
        head = head[1:] + await reader.readexactly(1)
        skipped += 1
    length = _HEADER.unpack(head)[3]
    if not 8 <= length <= _MAX_FRAME:
        raise LanError(f"The frame claims an impossible length of {length}")
    return unpack_frame(head + await reader.readexactly(length), hmac_key)


# --- Discovery ---------------------------------------------------------------


def parse_broadcast(data: bytes) -> DiscoveredDevice | None:
    """Read a discovery broadcast, or return None when it is not one."""
    try:
        if data[:4] == _PREFIX_35_BYTES:
            # 18 bytes of header, 12 of IV, and a 4 byte suffix. Only read to
            # say which version the monitor speaks.
            plain = AESGCM(_UDP_KEY).decrypt(data[18:30], data[30:-4], data[4:18])
            plain = plain[plain.index(b"{") :]
        elif data[:4] == _PREFIX_BYTES:
            payload = unpack_frame(data).payload
            plain = payload if payload[:1] == b"{" else _aes_decrypt(_UDP_KEY, payload)
        else:
            return None
        info = json.loads(plain)
        return DiscoveredDevice(
            str(info["gwId"]), str(info["ip"]), str(info.get("version", "3.3"))
        )
    except (LanError, InvalidTag, ValueError, KeyError, TypeError, struct.error):
        return None


class _DiscoveryProtocol(asyncio.DatagramProtocol):
    def __init__(self, on_device: Callable[[DiscoveredDevice], None]) -> None:
        self._on_device = on_device

    def datagram_received(self, data: bytes, addr: tuple[Any, ...]) -> None:
        if device := parse_broadcast(data):
            self._on_device(device)


def _broadcast_socket(port: int) -> socket.socket:
    """Return a socket that shares the port with other Tuya integrations."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setblocking(False)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            with contextlib.suppress(OSError):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        sock.bind(("", port))
    except OSError:
        sock.close()
        raise
    return sock


async def async_discover(
    device_id: str, timeout: float = DISCOVERY_TIMEOUT
) -> DiscoveredDevice | None:
    """Wait for the monitor to announce itself on the network."""
    loop = asyncio.get_running_loop()
    found: asyncio.Future[DiscoveredDevice] = loop.create_future()

    def on_device(device: DiscoveredDevice) -> None:
        if device.device_id == device_id and not found.done():
            found.set_result(device)

    transports: list[asyncio.BaseTransport] = []
    try:
        for port in _UDP_PORTS:
            try:
                transport, _ = await loop.create_datagram_endpoint(
                    lambda: _DiscoveryProtocol(on_device), sock=_broadcast_socket(port)
                )
            except OSError as err:
                _LOGGER.debug("Cannot listen for broadcasts on %s: %s", port, err)
                continue
            transports.append(transport)
        if not transports:
            return None
        async with asyncio.timeout(timeout):
            return await found
    except TimeoutError:
        return None
    finally:
        for opened in transports:
            opened.close()


# --- Connection --------------------------------------------------------------


class TuyaLanConnection:
    """One connection to the monitor, from the handshake to the close."""

    def __init__(
        self,
        device_id: str,
        local_key: str,
        host: str,
        version: str,
        on_dps: Callable[[dict[str, Any]], None],
        *,
        port: int = TCP_PORT,
    ) -> None:
        """Initialise the connection."""
        if version not in SUPPORTED_VERSIONS:
            raise LanError(f"Protocol {version} is not supported")
        self._device_id = device_id
        self._local_key = local_key.encode()
        if len(self._local_key) != 16:
            raise LanAuthError("A local key has 16 characters")
        self.host = host
        self.version = version
        self._port = port
        self._on_dps = on_dps
        self._session_key = self._local_key
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._sequence = 0
        self._last_heard = 0.0
        self._command_lock = asyncio.Lock()
        self._pending: tuple[int, str, asyncio.Future[None]] | None = None

    @property
    def _hmac_key(self) -> bytes | None:
        return self._session_key if self.version == "3.4" else None

    async def async_open(self) -> None:
        """Connect, negotiate a key on 3.4 and prove that the monitor answers."""
        try:
            async with asyncio.timeout(CONNECT_TIMEOUT):
                self._reader, self._writer = await asyncio.open_connection(
                    self.host, self._port
                )
                if self.version == "3.4":
                    await self._negotiate()
                # On 3.3 a TCP connection proves nothing, so wait for an answer.
                await self._send(Command.HEARTBEAT, self._heartbeat_payload())
                while True:
                    frame = await read_frame(self._reader, self._hmac_key)
                    self._handle(frame)
                    if frame.command == Command.HEARTBEAT:
                        break
        except (OSError, TimeoutError, asyncio.IncompleteReadError) as err:
            await self.async_close()
            raise LanError(
                f"{self.host} does not answer at protocol {self.version}"
            ) from err
        except LanError:
            await self.async_close()
            raise
        self._last_heard = time.monotonic()

    async def async_close(self) -> None:
        """Close the socket and fail a command still waiting."""
        if self._pending and not self._pending[2].done():
            self._pending[2].set_exception(LanError("The connection closed"))
        if self._writer:
            self._writer.close()
            with contextlib.suppress(OSError, TimeoutError):
                async with asyncio.timeout(1):
                    await self._writer.wait_closed()
            self._writer = None

    async def async_run(self) -> None:
        """Serve the connection until it breaks, which raises LanError."""
        if self.version == "3.4":
            await self._send(Command.DP_QUERY_NEW, b"{}")
        reader = asyncio.create_task(self._read_loop())
        heart = asyncio.create_task(self._heartbeat_loop())
        try:
            done, _ = await asyncio.wait(
                (reader, heart), return_when=asyncio.FIRST_COMPLETED
            )
            for task in done:
                task.result()
        except (OSError, asyncio.IncompleteReadError) as err:
            raise LanError("The monitor closed the connection") from err
        finally:
            for task in (reader, heart):
                task.cancel()
            await asyncio.gather(reader, heart, return_exceptions=True)
            await self.async_close()

    async def async_set_dps(self, dps: dict[str, Any]) -> None:
        """Write data points one by one, each confirmed by the monitor."""
        async with self._command_lock:
            for key, value in dps.items():
                await self._set_dp(key, value)

    async def _set_dp(self, key: str, value: Any) -> None:
        now = int(time.time())
        if self.version == "3.4":
            command = Command.CONTROL_NEW
            body: dict[str, Any] = {
                "protocol": 5,
                "t": now,
                "data": {"dps": {key: value}},
            }
        else:
            command = Command.CONTROL
            body = {
                "devId": self._device_id,
                "uid": self._device_id,
                "t": str(now),
                "dps": {key: value},
            }
        confirmed: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._pending = (command, key, confirmed)
        try:
            await self._send(command, json.dumps(body, separators=(",", ":")).encode())
            async with asyncio.timeout(COMMAND_TIMEOUT):
                await confirmed
        except TimeoutError as err:
            raise LanError(f"The monitor did not confirm data point {key}") from err
        except OSError as err:
            raise LanError("The connection broke during a command") from err
        finally:
            self._pending = None
            confirmed.cancel()

    def _heartbeat_payload(self) -> bytes:
        return json.dumps(
            {"gwId": self._device_id, "devId": self._device_id}, separators=(",", ":")
        ).encode()

    async def _send(self, command: Command, payload: bytes) -> None:
        if not self._writer:
            raise LanError("The connection is closed")
        header = (
            b"" if command in _NO_VERSION_HEADER else self.version.encode() + bytes(12)
        )
        if self.version == "3.4":
            payload = _aes_encrypt(self._session_key, header + payload)
        else:
            payload = header + _aes_encrypt(self._session_key, payload)
        self._sequence += 1
        self._writer.write(pack_frame(self._sequence, command, payload, self._hmac_key))
        await self._writer.drain()

    async def _negotiate(self) -> None:
        """Agree on a session key, which proves that both sides know the local key."""
        assert self._reader
        local_nonce = os.urandom(16)
        await self._send(Command.SESSION_START, local_nonce)
        frame = await read_frame(self._reader, self._hmac_key)
        if frame.command != Command.SESSION_RESPONSE:
            raise LanError("The monitor does not negotiate a session key")
        answer = _aes_decrypt(self._local_key, frame.payload)
        remote_nonce, proof = answer[:16], answer[16:48]
        if not hmac.compare_digest(
            proof, hmac.new(self._local_key, local_nonce, hashlib.sha256).digest()
        ):
            raise LanAuthError("The monitor refused the local key")
        await self._send(
            Command.SESSION_FINISH,
            hmac.new(self._local_key, remote_nonce, hashlib.sha256).digest(),
        )
        mixed = bytes(a ^ b for a, b in zip(local_nonce, remote_nonce, strict=True))
        self._session_key = _aes_encrypt(self._local_key, mixed, pad=False)

    async def _read_loop(self) -> None:
        assert self._reader
        while True:
            self._handle(await read_frame(self._reader, self._hmac_key))

    async def _heartbeat_loop(self) -> None:
        while True:
            await asyncio.sleep(HEARTBEAT_INTERVAL)
            if time.monotonic() - self._last_heard > SILENCE_TIMEOUT:
                raise LanError("The monitor stopped answering")
            await self._send(Command.HEARTBEAT, self._heartbeat_payload())

    def _handle(self, frame: Frame) -> None:
        self._last_heard = time.monotonic()
        dps = self._decode(frame)
        if self._pending:
            command, key, confirmed = self._pending
            if not confirmed.done():
                # The answer to a state query holds every key, whatever was written.
                if frame.command == Command.STATUS and key in dps:
                    confirmed.set_result(None)
                elif frame.command == command:
                    if frame.return_code:
                        confirmed.set_exception(
                            LanError(f"The monitor refused data point {key}")
                        )
                    else:
                        confirmed.set_result(None)
        if dps:
            self._on_dps(dps)

    def _decode(self, frame: Frame) -> dict[str, Any]:
        """Return the data points of a frame, empty when it carries none."""
        if not frame.payload or frame.command == Command.HEARTBEAT:
            return {}
        version = self.version.encode()
        payload = frame.payload
        if payload.startswith(version):
            payload = payload[15:]
        plain = _aes_decrypt(self._session_key, payload)
        if plain.startswith(version):
            plain = plain[15:]
        try:
            body = json.loads(plain)
        except ValueError:
            # Complaints such as "json obj data unvalid" arrive as plain text.
            _LOGGER.debug("Ignoring an answer without JSON: %r", plain[:60])
            return {}
        if not isinstance(body, dict):
            return {}
        data = body.get("data")
        dps = body.get("dps") or (data.get("dps") if isinstance(data, dict) else None)
        return {str(k): v for k, v in dps.items()} if isinstance(dps, dict) else {}


class TuyaLanClient:
    """Keeps a connection to the monitor alive and finds it when it moves."""

    def __init__(
        self,
        device_id: str,
        local_key: str,
        on_dps: Callable[[dict[str, Any]], None],
        on_connection: Callable[[bool], None],
        *,
        fixed_host: str | None = None,
        last_host: str | None = None,
        last_version: str | None = None,
        port: int = TCP_PORT,
    ) -> None:
        """Initialise the client; async_run does the work."""
        self._device_id = device_id
        self._local_key = local_key
        self._on_dps = on_dps
        self._on_connection = on_connection
        self._fixed_host = fixed_host
        self._port = port
        self.host = fixed_host or last_host
        self.version = last_version if last_version in SUPPORTED_VERSIONS else None
        self._connection: TuyaLanConnection | None = None
        self._first_attempt = asyncio.Event()
        self._warned: str | None = None

    @property
    def connected(self) -> bool:
        """Whether the monitor answers on the local network."""
        return self._connection is not None

    async def async_wait_first_attempt(self, timeout: float) -> bool:
        """Wait until the first attempt ended; returns whether it connected."""
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(timeout):
                await self._first_attempt.wait()
        return self.connected

    async def async_set_local_key(self, local_key: str) -> None:
        """Use a key that changed because the monitor was paired again."""
        if local_key == self._local_key:
            return
        self._local_key = local_key
        self._warned = None
        if self._connection:
            await self._connection.async_close()

    async def async_set_dps(self, dps: dict[str, Any]) -> None:
        """Write data points, or raise LanError when they did not arrive."""
        if not self._connection:
            raise LanError("The monitor is not connected")
        await self._connection.async_set_dps(dps)

    async def async_run(self) -> None:
        """Connect and reconnect until cancelled."""
        failures = 0
        while True:
            try:
                connection = await self._connect()
            except LanError as err:
                self._first_attempt.set()
                self._warn(str(err))
                await asyncio.sleep(
                    RECONNECT_DELAYS[min(failures, len(RECONNECT_DELAYS) - 1)]
                )
                failures += 1
                continue
            started = time.monotonic()
            self._connection = connection
            self._on_connection(True)
            self._first_attempt.set()
            try:
                await connection.async_run()
            except LanAuthError as err:
                # Another Tuya device may have taken over the address.
                self._warn(str(err))
                self.host = self._fixed_host
            except LanError as err:
                _LOGGER.debug("Local connection to %s ended: %s", self.host, err)
            finally:
                self._connection = None
                self._on_connection(False)
            # A connection that held for a while makes the next one immediate.
            if time.monotonic() - started > SILENCE_TIMEOUT:
                failures = 0
                self._warned = None
            else:
                await asyncio.sleep(
                    RECONNECT_DELAYS[min(failures, len(RECONNECT_DELAYS) - 1)]
                )
                failures += 1

    async def _connect(self) -> TuyaLanConnection:
        """Try the known address first, then wait for a broadcast."""
        if self.host:
            versions = [self.version] if self.version else ["3.4", "3.3"]
            try:
                return await self._open(self.host, versions)
            except LanError:
                if self._fixed_host:
                    # A firmware update can change the version.
                    self.version = None
                    raise
        device = await async_discover(self._device_id)
        if device is None:
            raise LanError(
                "The monitor was not found on the local network; set its IP address "
                "in the options if broadcasts do not reach Home Assistant"
            )
        if device.version not in SUPPORTED_VERSIONS:
            raise LanError(
                f"The monitor speaks protocol {device.version}; only "
                f"{' and '.join(SUPPORTED_VERSIONS)} work locally"
            )
        return await self._open(device.host, [device.version])

    async def _open(self, host: str, versions: list[str]) -> TuyaLanConnection:
        error: LanError | None = None
        for version in versions:
            try:
                connection = TuyaLanConnection(
                    self._device_id,
                    self._local_key,
                    host,
                    version,
                    self._on_dps,
                    port=self._port,
                )
                await connection.async_open()
            except LanError as err:
                error = err
                continue
            self.host, self.version = host, version
            return connection
        assert error
        raise error

    def _warn(self, reason: str) -> None:
        """Log a reason once, not on every attempt."""
        level = logging.DEBUG if reason == self._warned else logging.WARNING
        self._warned = reason
        _LOGGER.log(level, "No local connection, using the cloud: %s", reason)
