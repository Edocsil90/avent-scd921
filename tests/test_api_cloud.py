"""The cloud client."""

from __future__ import annotations

import hashlib
import json
from typing import Any

import aiohttp
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
import pytest
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.avent_scd921.api_cloud import (
    AppCredentials,
    AventCloudApi,
    CloudApiError,
    CloudAuthError,
    CloudConnectionError,
    CloudInvalidMfaError,
    CloudMfaRequiredError,
    CloudSignatureError,
    CloudWrongRegionError,
    new_phone_id,
    sign_request,
)

URL = "https://a1.tuyaeu.com/api.json"
KEY = rsa.generate_private_key(65537, 2048)
PUBLIC_KEY = "".join(
    KEY.public_key()
    .public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
    .decode()
    .splitlines()[1:-1]
)


class Cloud:
    """Answers by action and remembers the requests."""

    def __init__(self, mocker: AiohttpClientMocker) -> None:
        self.answers: dict[str, list[Any]] = {
            "thing.m.user.username.token.get": [{"pbKey": PUBLIC_KEY, "token": "t"}]
        }
        self.requests: list[dict[str, Any]] = []
        self._mocker = mocker
        mocker.post(URL, side_effect=self._answer)
        mocker.post("https://a1.tuyaus.com/api.json", side_effect=self._answer)

    async def _answer(self, method: str, url: Any, data: Any) -> Any:
        from pytest_homeassistant_custom_component.test_util.aiohttp import (
            AiohttpClientMockResponse,
        )

        self.requests.append({**data, "host": url.host})
        queue = self.answers.get(data["a"], [CloudApiError("NO_ACTION", "")])
        answer = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(answer, CloudApiError):
            body: Any = {
                "success": False,
                "errorCode": answer.code,
                "errorMsg": answer.message,
            }
        else:
            body = {"success": True, "result": answer}
        return AiohttpClientMockResponse(method, url, json=body)

    def actions(self) -> list[str]:
        return [request["a"] for request in self.requests]


@pytest.fixture
def server(aioclient_mock: AiohttpClientMocker) -> Cloud:
    return Cloud(aioclient_mock)


@pytest.fixture
async def api(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> AventCloudApi:
    return AventCloudApi(
        async_get_clientsession(hass),
        AppCredentials("app", "com.example.app_AA_embedded_secret", "ch"),
        api_host="a1.tuyaeu.com",
        country_code="351",
        phone_id="phone",
        sid="old-sid",
    )


def test_signature() -> None:
    """The expected value comes from the implementation of aventproxy."""
    params = {
        "a": "tuya.m.device.get", "v": "1.0", "time": "1767225600", "sid": "",
        "postData": '{"devId": "x"}', "nd": "1", "clientId": "app", "chKey": "ch",
        "lang": "en_US", "sdkVersion": "6",
    }  # fmt: skip
    assert (
        sign_request(params, "k_1_2_3")
        == "93079374013f04372f2783c3c2e08ca348812ec7a3bbbe909c702f96086ef9be"
    )


def test_credentials() -> None:
    credentials = AppCredentials("app", "com.example.app_AA_embedded_secret", "ch")
    assert credentials.package_name == "com.example.app"
    assert "secret" not in repr(credentials)
    assert new_phone_id() != new_phone_id()


async def test_login(api: AventCloudApi, server: Cloud) -> None:
    server.answers["thing.m.user.email.password.login"] = [
        {
            "sid": "new-sid", "uid": "u", "ecode": "e", "partnerIdentity": "p",
            "domain": {
                "mobileApiUrl": "https://a1.tuyaus.com/api.json",
                "mobileMqttsUrl": "m1.tuyaus.com",
            },
        }
    ]  # fmt: skip
    session = await api.async_login("a@b.c", "pässword", "123456")
    assert (session.sid, session.api_host, session.mqtt_host) == (
        "new-sid", "a1.tuyaus.com", "m1.tuyaus.com",
    )  # fmt: skip
    assert "new-sid" not in repr(session)

    login = server.requests[-1]
    assert login["sid"] == ""
    body = json.loads(login["postData"])
    assert json.loads(body["options"])["mfaCode"] == "123456"
    sent = KEY.decrypt(bytes.fromhex(body["passwd"]), padding.PKCS1v15())
    assert sent.decode() == hashlib.md5("pässword".encode()).hexdigest()

    # From here on the client talks to the host the cloud named.
    server.answers["tuya.m.device.get"] = [{"dps": {}}]
    await api.async_get_device("d")
    assert server.requests[-1]["host"] == "a1.tuyaus.com"
    assert server.requests[-1]["sid"] == "new-sid"


async def test_mfa(api: AventCloudApi, server: Cloud) -> None:
    server.answers["thing.m.user.email.password.login"] = [
        CloudApiError("MFA_NEED_SEND_CODE", "")
    ]
    server.answers["thing.m.user.username.mfa.code.get"] = [True]
    with pytest.raises(CloudMfaRequiredError):
        await api.async_login("a@b.c", "p")
    await api.async_send_mfa_code("a@b.c", "p")
    # Each password needs a token of its own.
    assert server.actions().count("thing.m.user.username.token.get") == 2
    assert api.sid == "old-sid"


@pytest.mark.parametrize(
    ("code", "error"),
    [
        ("USER_PASSWD_WRONG", CloudAuthError),
        ("USER_NOT_EXISTS", CloudWrongRegionError),
        ("USER_SESSION_INVALID", CloudWrongRegionError),
        ("MFA_CODE_WRONG", CloudInvalidMfaError),
        ("SIGN_INVALID", CloudSignatureError),
        ("SOMETHING", CloudApiError),
    ],
)
async def test_login_errors(
    api: AventCloudApi, server: Cloud, code: str, error: type[CloudApiError]
) -> None:
    server.answers["thing.m.user.email.password.login"] = [CloudApiError(code, "m")]
    with pytest.raises(CloudApiError) as info:
        await api.async_login("a@b.c", "p", "1")
    assert type(info.value) is error


@pytest.mark.parametrize(
    "code", ["USER_SESSION_INVALID", "USER_SESSION_LOSS", "SID_INVALID"]
)
async def test_expired_session(api: AventCloudApi, server: Cloud, code: str) -> None:
    server.answers["tuya.m.device.get"] = [CloudApiError(code, "")]
    with pytest.raises(CloudAuthError):
        await api.async_get_device("d")


@pytest.mark.parametrize("token", [{}, {"pbKey": "bad", "token": "t"}, None])
async def test_bad_token(api: AventCloudApi, server: Cloud, token: Any) -> None:
    server.answers["thing.m.user.username.token.get"] = [token]
    with pytest.raises(CloudConnectionError):
        await api.async_login("a@b.c", "p")


async def test_login_without_session(api: AventCloudApi, server: Cloud) -> None:
    server.answers["thing.m.user.email.password.login"] = [{}]
    with pytest.raises(CloudConnectionError):
        await api.async_login("a@b.c", "p")


@pytest.mark.parametrize(
    "failure",
    [
        {"exc": aiohttp.ClientError},
        {"exc": TimeoutError},
        {"text": "<html>"},
        {"json": []},
    ],
)
async def test_connection_errors(
    api: AventCloudApi, aioclient_mock: AiohttpClientMocker, failure: dict[str, Any]
) -> None:
    aioclient_mock.post(URL, **failure)
    with pytest.raises(CloudConnectionError) as info:
        await api.async_get_device("d")
    assert "old-sid" not in str(info.value)


async def test_list_devices(api: AventCloudApi, server: Cloud) -> None:
    """Rooms, the group list and shared devices are merged by id."""
    server.answers |= {
        "m.life.home.space.list": [[{"gid": 1}, {"gid": None}]],
        "tuya.m.location.get": [
            [{"deviceList": [{"devId": "a", "name": "room"}, "junk"]}],
            CloudApiError("API_OR_API_VERSION_WRONG", ""),
        ],
        "tuya.m.my.group.device.list": [[{"devId": "a"}, {"deviceId": "b"}]],
        "tuya.m.my.shared.device.list": [[{"devId": "c"}, {"name": "no id"}]],
    }
    devices = await api.async_list_devices()
    assert [d.get("devId") or d.get("deviceId") for d in devices] == ["a", "b", "c"]
    assert devices[0]["name"] == "room"

    server.answers["tuya.m.my.shared.device.list"] = [CloudApiError("NOPE", "")]
    assert len(await api.async_list_devices()) == 2
    for action in ("tuya.m.my.shared.device.list", "tuya.m.my.group.device.list"):
        server.answers[action] = [CloudApiError("USER_SESSION_LOSS", "")]
        with pytest.raises(CloudAuthError):
            await api.async_list_devices()


async def test_device_calls(api: AventCloudApi, server: Cloud) -> None:
    server.answers |= {
        "tuya.m.device.dp.publish": [True],
        "tuya.m.device.upgrade.rssi.info.query": [
            {"value": "-60"},
            {"value": "x"},
            None,
        ],
        "tuya.m.audio.by.code.get": [{"audioInfoVOList": [{"id": 1}, 2]}, None],
        "tuya.m.device.get": [None],
    }
    await api.async_publish_dps("d", {"138": True})
    assert json.loads(server.requests[-1]["postData"]) == {
        "devId": "d", "gwId": "d", "dps": {"138": True},
    }  # fmt: skip
    assert [await api.async_get_rssi("d") for _ in range(3)] == [-60, None, None]
    assert await api.async_get_lullabies("d") == [{"id": 1}]
    assert await api.async_get_lullabies("d") == []
    with pytest.raises(CloudConnectionError):
        await api.async_get_device("d")
