"""Async client for the mobile cloud API used by the Baby Monitor+ app.

Requests are signed with HMAC-SHA256. The application credentials that go into
the signature are supplied by the user; none ship with this integration.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
import hashlib
import hmac
import json
import time
from typing import Any
import uuid

import aiohttp
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
from cryptography.hazmat.primitives.serialization import load_pem_public_key

from .const import LULLABY_BIZ_CODE

APP_VERSION = "1.8.0"
SDK_VERSION = "6.7.0"
REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=15)

# Only these parameters take part in the signature.
_SIGNED_PARAMS = frozenset(
    {
        "a", "v", "lat", "lon", "lang", "deviceId", "appVersion", "ttid", "isH5",
        "h5Token", "os", "clientId", "postData", "time", "requestId", "et", "n4h5",
        "sid", "chKey", "sp",
    }
)  # fmt: skip

_MFA_REQUIRED = "MFA_NEED_SEND_CODE"


class CloudError(Exception):
    """Base class of the errors of this client."""


class CloudConnectionError(CloudError):
    """The cloud could not be reached or gave no usable answer."""


class CloudApiError(CloudError):
    """The cloud answered with an error."""

    def __init__(self, code: str, message: str) -> None:
        """Keep the machine readable code next to the message."""
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


class CloudAuthError(CloudApiError):
    """The session or the credentials were refused."""


class CloudInvalidMfaError(CloudAuthError):
    """The verification code was refused."""


class CloudMfaRequiredError(CloudAuthError):
    """The account asks for a verification code."""


class CloudSignatureError(CloudApiError):
    """The application credentials were refused."""


class CloudWrongRegionError(CloudApiError):
    """The account does not exist in this data centre."""


@dataclass(frozen=True, slots=True)
class AppCredentials:
    """The credentials of the mobile application."""

    app_key: str
    signing_key: str = field(repr=False)
    ch_key: str

    @property
    def package_name(self) -> str:
        """Return the package name, which is the first part of the signing key."""
        return self.signing_key.split("_", 1)[0]


@dataclass(frozen=True, slots=True)
class CloudSession:
    """What a login returns."""

    uid: str
    sid: str = field(repr=False)
    ecode: str = field(repr=False)
    partner_identity: str
    api_host: str
    mqtt_host: str


def _swap_md5(digest: str) -> str:
    """Swap the 8 character blocks of an MD5 digest pairwise."""
    return digest[8:16] + digest[0:8] + digest[24:32] + digest[16:24]


def sign_request(params: dict[str, str], signing_key: str) -> str:
    """Return the HMAC-SHA256 signature of a request."""
    signed = {k: v for k, v in params.items() if k in _SIGNED_PARAMS and v}
    if post_data := signed.get("postData"):
        signed["postData"] = _swap_md5(hashlib.md5(post_data.encode()).hexdigest())
    message = "||".join(f"{key}={signed[key]}" for key in sorted(signed))
    return hmac.new(signing_key.encode(), message.encode(), hashlib.sha256).hexdigest()


def encrypt_password(password: str, public_key: str) -> str:
    """Encrypt the MD5 of the password with the RSA key of a login token."""
    pem = f"-----BEGIN PUBLIC KEY-----\n{public_key}\n-----END PUBLIC KEY-----"
    key = load_pem_public_key(pem.encode())
    if not isinstance(key, RSAPublicKey):
        raise CloudConnectionError("The login token does not carry an RSA key")
    digest = hashlib.md5(password.encode()).hexdigest()
    return key.encrypt(digest.encode(), padding.PKCS1v15()).hex()


def new_phone_id() -> str:
    """Return a phone id. The cloud expects a client to keep the same one."""
    return uuid.uuid4().hex


def _bare_host(value: object) -> str:
    """Reduce ``https://a1.tuyaeu.com/api.json`` or a bare host to the host."""
    if not isinstance(value, str):
        return ""
    return value.strip().split("://", 1)[-1].split("/", 1)[0].split(":", 1)[0]


def _error_from(code: str, message: str, *, login: bool) -> CloudApiError:
    """Map an error code of the cloud to an exception."""
    upper = code.upper()
    if upper == _MFA_REQUIRED:
        return CloudMfaRequiredError(code, message)
    if "PASSWD" in upper:
        return CloudAuthError(code, message)
    if "SIGN" in upper or "CLIENT_ID" in upper or "APPKEY" in upper:
        return CloudSignatureError(code, message)
    if "NOT_EXIST" in upper or "REGION" in upper:
        return CloudWrongRegionError(code, message)
    if "SESSION" in upper or "SID_INVALID" in upper:
        # A login carries no session, so there it means the other data centre.
        kind = CloudWrongRegionError if login else CloudAuthError
        return kind(code, message)
    if login and ("MFA" in upper or "CODE" in upper):
        return CloudInvalidMfaError(code, message)
    return CloudApiError(code, message)


class AventCloudApi:
    """Client bound to one account in one data centre."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        credentials: AppCredentials,
        *,
        api_host: str,
        country_code: str,
        phone_id: str,
        sid: str = "",
    ) -> None:
        """Initialise the client."""
        self._session = session
        self._credentials = credentials
        self.api_host = api_host
        self.country_code = country_code
        self.phone_id = phone_id
        self.sid = sid

    # --- Transport ----------------------------------------------------------

    def _build_params(
        self, action: str, version: str, post_data: dict[str, Any] | None, sid: str
    ) -> dict[str, str]:
        params = {
            "a": action,
            "v": version,
            "time": str(int(time.time())),
            "appVersion": APP_VERSION,
            "channel": "oem",
            "chKey": self._credentials.ch_key,
            "clientId": self._credentials.app_key,
            "deviceCoreVersion": SDK_VERSION,
            "deviceId": self.phone_id,
            "et": "0.0.1",
            "lang": "en_US",
            "nd": "1",
            "os": "Android",
            "osSystem": "14",
            "platform": "home_assistant",
            "requestId": str(uuid.uuid4()),
            "sdkVersion": SDK_VERSION,
            "sid": sid,
            "ttid": f"sdk_international@{self._credentials.app_key}",
        }
        if post_data is not None:
            params["postData"] = json.dumps(post_data)
        params["sign"] = sign_request(params, self._credentials.signing_key)
        return params

    async def _call(
        self,
        action: str,
        version: str = "1.0",
        post_data: dict[str, Any] | None = None,
        *,
        extra: dict[str, str] | None = None,
        anonymous: bool = False,
    ) -> Any:
        """Call an action and return its ``result``."""
        params = self._build_params(
            action, version, post_data, "" if anonymous else self.sid
        )
        params.update(extra or {})
        try:
            async with self._session.post(
                f"https://{self.api_host}/api.json",
                data=params,
                headers={
                    "User-Agent": f"Thing-UA=APP/Android/{APP_VERSION}/SDK/{SDK_VERSION}"
                },
                timeout=REQUEST_TIMEOUT,
            ) as response:
                payload = await response.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            # Never include the parameters: they carry the session.
            raise CloudConnectionError(
                f"{action} failed: {type(err).__name__}"
            ) from err
        if not isinstance(payload, dict):
            raise CloudConnectionError(f"{action} returned an unexpected answer")
        if not payload.get("success"):
            raise _error_from(
                str(payload.get("errorCode") or "UNKNOWN"),
                str(payload.get("errorMsg") or ""),
                login=anonymous,
            )
        return payload.get("result")

    # --- Login --------------------------------------------------------------

    async def _fresh_password(self, email: str, password: str) -> dict[str, Any]:
        """Return the login fields, with a new token because each works once."""
        token = await self._call(
            "thing.m.user.username.token.get",
            "2.0",
            {"countryCode": self.country_code, "username": email, "isUid": False},
            anonymous=True,
        )
        try:
            encrypted = encrypt_password(password, token["pbKey"])
            return {
                "countryCode": self.country_code,
                "passwd": encrypted,
                "token": token["token"],
                "ifencrypt": 1,
            }
        except (KeyError, TypeError, ValueError) as err:
            raise CloudConnectionError("The login token is malformed") from err

    async def async_login(
        self, email: str, password: str, mfa_code: str = ""
    ) -> CloudSession:
        """Log in and adopt the session.

        Raises CloudMfaRequiredError when the account wants a verification code;
        async_send_mfa_code asks for one.
        """
        result = await self._call(
            "thing.m.user.email.password.login",
            "3.0",
            {
                **await self._fresh_password(email, password),
                "email": email,
                "options": json.dumps({"group": 1, "mfaCode": mfa_code}),
            },
            anonymous=True,
        )
        if not isinstance(result, dict) or not result.get("sid"):
            raise CloudConnectionError("The login answer carries no session")
        domain = result.get("domain")
        domain = domain if isinstance(domain, dict) else {}
        # The cloud names the hosts of the account, which beats the region the
        # user picked.
        self.api_host = _bare_host(domain.get("mobileApiUrl")) or self.api_host
        self.sid = str(result["sid"])
        return CloudSession(
            uid=str(result.get("uid", "")),
            sid=self.sid,
            ecode=str(result.get("ecode", "")),
            partner_identity=str(result.get("partnerIdentity", "")),
            api_host=self.api_host,
            mqtt_host=_bare_host(domain.get("mobileMqttsUrl")),
        )

    async def async_send_mfa_code(self, email: str, password: str) -> None:
        """Have the cloud e-mail a verification code."""
        await self._call(
            "thing.m.user.username.mfa.code.get",
            "1.0",
            {
                **await self._fresh_password(email, password),
                "username": email,
                "options": json.dumps({"group": 1, "mfaCode": "null"}),
            },
            anonymous=True,
        )

    # --- Devices ------------------------------------------------------------

    async def async_list_devices(self) -> list[dict[str, Any]]:
        """Return the devices of the account, owned and shared."""
        devices: dict[str, dict[str, Any]] = {}

        def collect(records: Any) -> None:
            for record in records if isinstance(records, list) else []:
                if not isinstance(record, dict):
                    continue
                if device_id := record.get("devId") or record.get("deviceId"):
                    devices.setdefault(str(device_id), record)

        homes = await self._call("m.life.home.space.list")
        for home in homes if isinstance(homes, list) else []:
            if not (gid := str(home.get("gid") or "")):
                continue
            await self._collect_home(gid, collect)
        try:
            collect(await self._call("tuya.m.my.shared.device.list"))
        except CloudAuthError:
            raise
        except CloudApiError:
            # An account without shared devices may refuse the call.
            pass
        return list(devices.values())

    async def _collect_home(self, gid: str, collect: Callable[[Any], None]) -> None:
        """Collect the devices of a home, whichever listing it supports."""
        attempts: tuple[tuple[str, str, dict[str, Any] | None], ...] = (
            ("tuya.m.location.get", "2.0", {"gid": gid}),
            ("tuya.m.location.get", "1.0", {"gid": gid}),
            ("tuya.m.my.group.device.list", "1.0", None),
        )
        for action, version, post_data in attempts:
            try:
                result = await self._call(
                    action, version, post_data, extra={"gid": gid}
                )
            except CloudAuthError:
                raise
            except CloudApiError:
                continue
            for item in result if isinstance(result, list) else []:
                if isinstance(item, dict) and "deviceList" in item:
                    collect(item["deviceList"])
                else:
                    collect([item])

    async def async_get_device(self, device_id: str) -> dict[str, Any]:
        """Return the record of a device, with ``dps`` and ``localKey``."""
        result = await self._call("tuya.m.device.get", post_data={"devId": device_id})
        if not isinstance(result, dict):
            raise CloudConnectionError("The device record is malformed")
        return result

    async def async_publish_dps(self, device_id: str, dps: dict[str, Any]) -> None:
        """Write data points through the cloud."""
        await self._call(
            "tuya.m.device.dp.publish",
            post_data={"devId": device_id, "gwId": device_id, "dps": dps},
        )

    async def async_get_rssi(self, device_id: str) -> int | None:
        """Return the Wi-Fi signal in dBm as the cloud knows it."""
        result = await self._call(
            "tuya.m.device.upgrade.rssi.info.query", post_data={"devId": device_id}
        )
        value = result.get("value") if isinstance(result, dict) else None
        try:
            return int(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    async def async_get_lullabies(self, device_id: str) -> list[dict[str, Any]]:
        """Return the audio catalogue of a device."""
        result = await self._call(
            "tuya.m.audio.by.code.get",
            post_data={"devId": device_id, "code": LULLABY_BIZ_CODE},
        )
        entries = result.get("audioInfoVOList") if isinstance(result, dict) else None
        return [entry for entry in entries or [] if isinstance(entry, dict)]
