"""Setup, reauthentication, reconfiguration and options."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch

from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.avent_scd921.api_cloud import (
    CloudApiError,
    CloudAuthError,
    CloudConnectionError,
    CloudInvalidMfaError,
    CloudMfaRequiredError,
    CloudSignatureError,
    CloudWrongRegionError,
)
from custom_components.avent_scd921.const import DOMAIN

from .conftest import DEVICE_ID, ENTRY_DATA, SESSION, SIGNING_KEY

APP = {"app_key": " appkey ", "signing_key": SIGNING_KEY, "ch_key": "chkey"}
ACCOUNT = {
    "region": "eu",
    "country_code": "+351",
    "email": "parent@example.com",
    "password": "hunter2",
    "remember_password": False,
}
MFA = CloudMfaRequiredError("MFA_NEED_SEND_CODE", "")


@pytest.fixture(autouse=True)
def _no_setup() -> Any:
    with (
        patch("custom_components.avent_scd921.async_setup_entry", return_value=True),
        patch("custom_components.avent_scd921.async_unload_entry", return_value=True),
        patch("custom_components.avent_scd921.async_remove_entry"),
    ):
        yield


async def _to_account(hass: HomeAssistant) -> str:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["step_id"] == "user"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], APP)
    assert result["step_id"] == "account"
    return result["flow_id"]


async def test_full_flow(hass: HomeAssistant, cloud: MagicMock) -> None:
    """Credentials, account, a wrong code, the right code, and an entry."""
    hass.config.country = "PT"
    flow_id = await _to_account(hass)
    cloud.async_login.side_effect = MFA
    result = await hass.config_entries.flow.async_configure(flow_id, ACCOUNT)
    assert result["step_id"] == "mfa"
    cloud.async_send_mfa_code.assert_awaited_once_with("parent@example.com", "hunter2")

    cloud.async_login.side_effect = CloudInvalidMfaError("MFA_CODE_WRONG", "")
    result = await hass.config_entries.flow.async_configure(flow_id, {"mfa_code": "1"})
    assert result["errors"] == {"base": "invalid_mfa"}

    cloud.async_login.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        flow_id, {"mfa_code": " 123456 "}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Nursery"
    assert result["result"].unique_id == DEVICE_ID
    cloud.async_login.assert_awaited_with("parent@example.com", "hunter2", "123456")
    data = result["data"]
    assert data["app_key"] == "appkey"
    assert data["country_code"] == "351"
    assert data["sid"] == SESSION.sid
    assert data["local_key"] == ENTRY_DATA["local_key"]
    assert len(data["rtsp_password"]) >= 24
    assert "password" not in data


async def test_signing_key_needs_four_parts(
    hass: HomeAssistant, cloud: MagicMock
) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**APP, "signing_key": "secret"}
    )
    assert result["errors"] == {"signing_key": "invalid_signing_key"}


@pytest.mark.parametrize(
    ("error", "key"),
    [
        (CloudAuthError("USER_PASSWD_WRONG", ""), "invalid_auth"),
        (CloudSignatureError("SIGN_INVALID", ""), "invalid_app_credentials"),
        (CloudWrongRegionError("USER_NOT_EXISTS", ""), "wrong_region"),
        (CloudConnectionError("x"), "cannot_connect"),
        (CloudApiError("ODD", ""), "cloud_error"),
    ],
)
async def test_login_errors_recover(
    hass: HomeAssistant, cloud: MagicMock, error: Exception, key: str
) -> None:
    flow_id = await _to_account(hass)
    cloud.async_login.side_effect = error
    result = await hass.config_entries.flow.async_configure(flow_id, ACCOUNT)
    assert result["errors"] == {"base": key}
    cloud.async_login.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        flow_id, {**ACCOUNT, "remember_password": True}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["password"] == "hunter2"


@pytest.mark.parametrize(
    ("country", "region", "code"),
    [("BR", "us", "55"), ("CN", "cn", "86"), ("JP", "eu", "351"), (None, "eu", "351")],
)
async def test_defaults_follow_the_country(
    hass: HomeAssistant, cloud: MagicMock, country: str | None, region: str, code: str
) -> None:
    hass.config.country = country
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(result["flow_id"], APP)
    schema = result["data_schema"].schema
    suggested = {str(k): (k.description or {}).get("suggested_value") for k in schema}
    assert (suggested["region"], suggested["country_code"]) == (region, code)


async def test_choose_between_monitors(hass: HomeAssistant, cloud: MagicMock) -> None:
    cloud.async_list_devices.return_value = [
        {"devId": "one", "productId": "kzm54lhabeeucq5a", "name": "One"},
        {"devId": "two", "productId": "kzm54lhabeeucq5a", "name": "Two"},
        {"devId": "plug", "productId": "other"},
    ]
    flow_id = await _to_account(hass)
    result = await hass.config_entries.flow.async_configure(flow_id, ACCOUNT)
    assert result["step_id"] == "device"
    options = next(iter(result["data_schema"].schema.values())).config["options"]
    assert [option["value"] for option in options] == ["one", "two"]

    working = cloud.async_get_device.side_effect
    cloud.async_get_device.side_effect = CloudConnectionError("x")
    result = await hass.config_entries.flow.async_configure(flow_id, {"device": "two"})
    assert result["errors"] == {"base": "cannot_connect"}
    cloud.async_get_device.side_effect = working
    result = await hass.config_entries.flow.async_configure(flow_id, {"device": "two"})
    assert result["result"].unique_id == "two"


async def test_unknown_product_is_offered(
    hass: HomeAssistant, cloud: MagicMock
) -> None:
    """A new product id does not lock an owner out, but the owner confirms it."""
    cloud.async_list_devices.return_value = [{"devId": "new", "productId": "new"}]
    flow_id = await _to_account(hass)
    result = await hass.config_entries.flow.async_configure(flow_id, ACCOUNT)
    assert result["step_id"] == "device"


@pytest.mark.parametrize("devices", [True, False])
async def test_nothing_to_add(
    hass: HomeAssistant, cloud: MagicMock, entry: MockConfigEntry, devices: bool
) -> None:
    if not devices:
        cloud.async_list_devices.return_value = []
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    # The credentials of the first monitor are filled in for the second.
    schema = result["data_schema"].schema
    assert next(k for k in schema if k == "app_key").description == {
        "suggested_value": "appkey"
    }
    flow_id = result["flow_id"]
    await hass.config_entries.flow.async_configure(flow_id, APP)
    result = await hass.config_entries.flow.async_configure(flow_id, ACCOUNT)
    assert result["reason"] == ("already_configured" if devices else "no_devices")


async def test_reauth(
    hass: HomeAssistant, cloud: MagicMock, entry: MockConfigEntry
) -> None:
    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    flow_id = result["flow_id"]
    form = {"password": "new", "remember_password": True}
    cloud.async_login.side_effect = CloudAuthError("USER_PASSWD_WRONG", "")
    result = await hass.config_entries.flow.async_configure(flow_id, form)
    assert result["errors"] == {"base": "invalid_auth"}
    cloud.async_login.side_effect = MFA
    result = await hass.config_entries.flow.async_configure(flow_id, form)
    assert result["step_id"] == "mfa"
    cloud.async_login.side_effect = None
    result = await hass.config_entries.flow.async_configure(flow_id, {"mfa_code": "1"})
    assert result["reason"] == "reauth_successful"
    assert entry.data["sid"] == SESSION.sid
    assert entry.data["password"] == "new"
    # What does not come from the login stays.
    for key in ("phone_id", "rtsp_password", "local_key"):
        assert entry.data[key] == ENTRY_DATA[key]


async def test_reauth_with_another_account(
    hass: HomeAssistant, cloud: MagicMock, entry: MockConfigEntry
) -> None:
    hass.config_entries.async_update_entry(entry, data={**entry.data, "uid": "other"})
    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"password": "p", "remember_password": False}
    )
    assert result["reason"] == "wrong_account"
    assert entry.data["sid"] == "sid-1"


@pytest.mark.parametrize("owned", [True, False])
async def test_reconfigure(
    hass: HomeAssistant, cloud: MagicMock, entry: MockConfigEntry, owned: bool
) -> None:
    if not owned:
        cloud.async_list_devices.return_value = [{"devId": "other"}]
    result = await entry.start_reconfigure_flow(hass)
    assert result["step_id"] == "user"
    flow_id = result["flow_id"]
    await hass.config_entries.flow.async_configure(flow_id, {**APP, "app_key": "new"})
    result = await hass.config_entries.flow.async_configure(
        flow_id, {**ACCOUNT, "region": "us"}
    )
    assert result["reason"] == ("reconfigure_successful" if owned else "wrong_account")
    assert entry.data["app_key"] == ("new" if owned else "appkey")
    assert entry.data["phone_id"] == "phone-1"


async def test_options(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await hass.config_entries.async_setup(entry.entry_id)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["step_id"] == "init"
    options = {
        "rtsp_host": "192.0.2.5",
        "rtsp_port": 8554,
        "rtsp_auth": True,
        "lan_host": "192.0.2.10",
        "alert_cooldown": 60,
        "snapshot_interval": 0,
    }
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], options
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == options
    assert type(entry.options["rtsp_port"]) is int


async def test_keys_copied_from_a_file(hass: HomeAssistant, cloud: MagicMock) -> None:
    """Quotes, spaces and line breaks around the pieces of a key do not matter."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    first, second = SIGNING_KEY[:20], SIGNING_KEY[20:]
    pasted = f'(\n    "{first}"\n    "{second}"\n)'
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**APP, "app_key": '"appkey"', "signing_key": pasted}
    )
    result = await hass.config_entries.flow.async_configure(result["flow_id"], ACCOUNT)
    assert result["data"]["signing_key"] == SIGNING_KEY
    assert result["data"]["app_key"] == "appkey"
