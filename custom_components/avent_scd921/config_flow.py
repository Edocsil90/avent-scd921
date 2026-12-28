"""Config flow: app credentials, account, verification code and monitor."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
import logging
import re
import secrets
from typing import Any

from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD, CONF_REGION
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from homeassistant.loader import async_get_integration
import voluptuous as vol

from .api_cloud import (
    AppCredentials,
    AventCloudApi,
    CloudApiError,
    CloudAuthError,
    CloudConnectionError,
    CloudInvalidMfaError,
    CloudMfaRequiredError,
    CloudSession,
    CloudSignatureError,
    CloudWrongRegionError,
    new_phone_id,
)
from .const import (
    CONF_ALERT_COOLDOWN,
    CONF_API_HOST,
    CONF_APP_KEY,
    CONF_CH_KEY,
    CONF_COUNTRY_CODE,
    CONF_DEVICE_NAME,
    CONF_LAN_HOST,
    CONF_LOCAL_KEY,
    CONF_MFA_CODE,
    CONF_PHONE_ID,
    CONF_PRODUCT_ID,
    CONF_REMEMBER_PASSWORD,
    CONF_RTSP_AUTH,
    CONF_RTSP_HOST,
    CONF_RTSP_PASSWORD,
    CONF_RTSP_PORT,
    CONF_SIGNING_KEY,
    CONF_SNAPSHOT_INTERVAL,
    CONF_UID,
    COUNTRY_CALLING_CODES,
    DEFAULT_ALERT_COOLDOWN,
    DEFAULT_RTSP_HOST,
    DEFAULT_RTSP_PORT,
    DEFAULT_SNAPSHOT_INTERVAL,
    DOMAIN,
    PRODUCT_MODELS,
    REGION_COUNTRY_CODES,
    REGION_HOSTS,
    US_REGION_COUNTRIES,
)
from .coordinator import session_data

_LOGGER = logging.getLogger(__name__)

_PASSWORD_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))
_EMAIL_SELECTOR = TextSelector(
    TextSelectorConfig(type=TextSelectorType.EMAIL, autocomplete="username")
)

APP_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_APP_KEY): TextSelector(),
        vol.Required(CONF_SIGNING_KEY): _PASSWORD_SELECTOR,
        vol.Required(CONF_CH_KEY): TextSelector(),
    }
)
ACCOUNT_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_REGION): SelectSelector(
            SelectSelectorConfig(
                options=list(REGION_HOSTS), translation_key=CONF_REGION
            )
        ),
        vol.Required(CONF_COUNTRY_CODE): TextSelector(),
        vol.Required(CONF_EMAIL): _EMAIL_SELECTOR,
        vol.Required(CONF_PASSWORD): _PASSWORD_SELECTOR,
        vol.Required(CONF_REMEMBER_PASSWORD, default=False): bool,
    }
)
REAUTH_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_PASSWORD): _PASSWORD_SELECTOR,
        vol.Required(CONF_REMEMBER_PASSWORD, default=False): bool,
    }
)
MFA_SCHEMA = vol.Schema({vol.Required(CONF_MFA_CODE): TextSelector()})


def _number(minimum: int, maximum: int, unit: str | None = None) -> Any:
    config = NumberSelectorConfig(min=minimum, max=maximum, mode=NumberSelectorMode.BOX)
    if unit:
        config["unit_of_measurement"] = unit
    return vol.All(NumberSelector(config), vol.Coerce(int))


OPTIONS_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_RTSP_HOST, default=DEFAULT_RTSP_HOST): TextSelector(),
        vol.Required(CONF_RTSP_PORT, default=DEFAULT_RTSP_PORT): _number(1, 65535),
        vol.Required(CONF_RTSP_AUTH, default=True): bool,
        vol.Optional(CONF_LAN_HOST): TextSelector(),
        vol.Required(CONF_ALERT_COOLDOWN, default=DEFAULT_ALERT_COOLDOWN): _number(
            5, 3600, "s"
        ),
        vol.Required(
            CONF_SNAPSHOT_INTERVAL, default=DEFAULT_SNAPSHOT_INTERVAL
        ): _number(0, 3600, "s"),
    }
)


def _error_key(err: Exception) -> str:
    """Return the form error for a failed cloud call."""
    match err:
        case CloudInvalidMfaError():
            return "invalid_mfa"
        case CloudAuthError():
            return "invalid_auth"
        case CloudSignatureError():
            return "invalid_app_credentials"
        case CloudWrongRegionError():
            return "wrong_region"
        case CloudConnectionError():
            return "cannot_connect"
    return "cloud_error"


class AventConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up, reauthenticate and reconfigure a monitor."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialise the flow."""
        self._data: dict[str, Any] = {}
        self._password = ""
        self._remember = False
        self._api: AventCloudApi | None = None
        self._devices: dict[str, dict[str, Any]] = {}

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> AventOptionsFlow:
        """Return the options flow."""
        return AventOptionsFlow()

    # --- Steps -----------------------------------------------------------------

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the credentials of the mobile application."""
        errors: dict[str, str] = {}
        if user_input is not None:
            values = {key: _clean(value) for key, value in user_input.items()}
            # {package}_{certificate}_{embedded key}_{app secret}
            if values[CONF_SIGNING_KEY].count("_") >= 3:
                self._data.update(values)
                return await self.async_step_account()
            errors[CONF_SIGNING_KEY] = "invalid_signing_key"

        suggested = user_input or self._data
        if not suggested and (entries := self._async_current_entries()):
            # A second monitor uses the same application.
            suggested = dict(entries[0].data)
        integration = await async_get_integration(self.hass, DOMAIN)
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(APP_SCHEMA, suggested),
            errors=errors,
            description_placeholders={
                "docs": f"{integration.documentation}#application-credentials"
            },
        )

    async def async_step_account(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the Baby Monitor+ account."""
        errors: dict[str, str] = {}
        placeholders = {"error": ""}
        if user_input is not None:
            self._data[CONF_REGION] = user_input[CONF_REGION]
            self._data[CONF_COUNTRY_CODE] = (
                user_input[CONF_COUNTRY_CODE].strip().lstrip("+0")
            )
            self._data[CONF_EMAIL] = user_input[CONF_EMAIL].strip()
            self._password = user_input[CONF_PASSWORD]
            self._remember = user_input[CONF_REMEMBER_PASSWORD]
            self._create_api(REGION_HOSTS[user_input[CONF_REGION]])
            if result := await self._try(self._begin_login, errors, placeholders):
                return result

        return self.async_show_form(
            step_id="account",
            data_schema=self.add_suggested_values_to_schema(
                ACCOUNT_SCHEMA, user_input or {**self._account_defaults(), **self._data}
            ),
            errors=errors,
            description_placeholders=placeholders,
        )

    async def async_step_mfa(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the code the cloud sent by e-mail."""
        errors: dict[str, str] = {}
        placeholders = {"error": "", "email": self._data[CONF_EMAIL]}
        if user_input is not None:

            async def complete() -> ConfigFlowResult:
                assert self._api
                return await self._finish_login(
                    await self._api.async_login(
                        self._data[CONF_EMAIL],
                        self._password,
                        user_input[CONF_MFA_CODE].strip(),
                    )
                )

            if result := await self._try(complete, errors, placeholders):
                return result
        return self.async_show_form(
            step_id="mfa",
            data_schema=MFA_SCHEMA,
            errors=errors,
            description_placeholders=placeholders,
        )

    async def async_step_device(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Let the user pick one of several monitors."""
        errors: dict[str, str] = {}
        placeholders = {"error": ""}
        if user_input is not None:

            async def create() -> ConfigFlowResult:
                return await self._create_entry(user_input["device"])

            if result := await self._try(create, errors, placeholders):
                return result
        options = [
            SelectOptionDict(
                value=device_id, label=f"{_name(record)} ({device_id[:6]}…)"
            )
            for device_id, record in self._devices.items()
        ]
        return self.async_show_form(
            step_id="device",
            data_schema=vol.Schema(
                {
                    vol.Required("device"): SelectSelector(
                        SelectSelectorConfig(
                            options=options, mode=SelectSelectorMode.LIST
                        )
                    )
                }
            ),
            errors=errors,
            description_placeholders=placeholders,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Start again when the session expired."""
        self._data = dict(entry_data)
        self._create_api(entry_data[CONF_API_HOST])
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the password again."""
        errors: dict[str, str] = {}
        placeholders = {"error": "", "email": self._data[CONF_EMAIL]}
        if user_input is not None:
            self._password = user_input[CONF_PASSWORD]
            self._remember = user_input[CONF_REMEMBER_PASSWORD]
            if result := await self._try(self._begin_login, errors, placeholders):
                return result
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=self.add_suggested_values_to_schema(
                REAUTH_SCHEMA, {CONF_REMEMBER_PASSWORD: CONF_PASSWORD in self._data}
            ),
            errors=errors,
            description_placeholders=placeholders,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the application credentials, the region or the account."""
        self._data = dict(self._get_reconfigure_entry().data)
        return await self.async_step_user()

    # --- Login -----------------------------------------------------------------

    def _account_defaults(self) -> dict[str, Any]:
        country = self.hass.config.country or ""
        region = "eu"
        if country == "CN":
            region = "cn"
        elif country in US_REGION_COUNTRIES:
            region = "us"
        return {
            CONF_REGION: region,
            CONF_COUNTRY_CODE: COUNTRY_CALLING_CODES.get(
                country, REGION_COUNTRY_CODES[region]
            ),
        }

    def _create_api(self, api_host: str) -> None:
        # The cloud knows a client by its phone id, so an entry keeps its own.
        self._data.setdefault(CONF_PHONE_ID, new_phone_id())
        self._api = AventCloudApi(
            async_get_clientsession(self.hass),
            AppCredentials(
                self._data[CONF_APP_KEY],
                self._data[CONF_SIGNING_KEY],
                self._data[CONF_CH_KEY],
            ),
            api_host=api_host,
            country_code=self._data[CONF_COUNTRY_CODE],
            phone_id=self._data[CONF_PHONE_ID],
        )

    async def _try(
        self,
        action: Callable[[], Awaitable[ConfigFlowResult]],
        errors: dict[str, str],
        placeholders: dict[str, str],
    ) -> ConfigFlowResult | None:
        """Run a step that talks to the cloud, turning a failure into a form error."""
        try:
            return await action()
        except (CloudApiError, CloudConnectionError) as err:
            errors["base"] = _error_key(err)
            placeholders["error"] = getattr(err, "code", "")
            _LOGGER.debug("The cloud refused a step of the setup: %s", err)
        return None

    async def _begin_login(self) -> ConfigFlowResult:
        assert self._api
        email = self._data[CONF_EMAIL]
        try:
            session = await self._api.async_login(email, self._password)
        except CloudMfaRequiredError:
            await self._api.async_send_mfa_code(email, self._password)
            return await self.async_step_mfa()
        return await self._finish_login(session)

    async def _finish_login(self, session: CloudSession) -> ConfigFlowResult:
        assert self._api
        self._data.update(session_data(session), **{CONF_UID: session.uid})
        self._data.pop(CONF_PASSWORD, None)
        if self._remember:
            self._data[CONF_PASSWORD] = self._password

        if self.source == SOURCE_REAUTH:
            entry = self._get_reauth_entry()
            if entry.data[CONF_UID] != session.uid:
                return self.async_abort(reason="wrong_account")
            return self.async_update_reload_and_abort(entry, data=self._data)

        devices = {
            str(record.get("devId") or record.get("deviceId")): record
            for record in await self._api.async_list_devices()
        }
        if self.source == SOURCE_RECONFIGURE:
            entry = self._get_reconfigure_entry()
            if entry.unique_id not in devices:
                return self.async_abort(reason="wrong_account")
            return self.async_update_reload_and_abort(entry, data=self._data)

        configured = self._async_current_ids()
        # The product id is shared with sibling models and a new batch may bring
        # another one, so without a match the user decides.
        matching = {
            device_id: record
            for device_id, record in devices.items()
            if record.get("productId") in PRODUCT_MODELS
        }
        self._devices = {
            device_id: record
            for device_id, record in (matching or devices).items()
            if device_id not in configured
        }
        if not self._devices:
            return self.async_abort(
                reason="already_configured" if devices else "no_devices"
            )
        if len(self._devices) == 1 and matching:
            return await self._create_entry(next(iter(self._devices)))
        return await self.async_step_device()

    async def _create_entry(self, device_id: str) -> ConfigFlowResult:
        assert self._api
        await self.async_set_unique_id(device_id)
        self._abort_if_unique_id_configured()
        record = await self._api.async_get_device(device_id)
        name = _name({**self._devices[device_id], **record})
        return self.async_create_entry(
            title=name,
            data={
                **self._data,
                CONF_DEVICE_NAME: name,
                CONF_LOCAL_KEY: record.get("localKey") or "",
                CONF_PRODUCT_ID: record.get("productId") or "",
                CONF_RTSP_PASSWORD: secrets.token_urlsafe(24),
            },
        )


def _clean(value: str) -> str:
    """Drop what surrounds a key that was copied from a file, over several lines."""
    return re.sub(r"[\s\"'()]+", "", value)


def _name(record: dict[str, Any]) -> str:
    return str(record.get("name") or record.get("deviceName") or "Philips Avent")


class AventOptionsFlow(OptionsFlowWithReload):
    """Change the addresses, the cooldown and the snapshot interval."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the options."""
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                OPTIONS_SCHEMA, self.config_entry.options
            ),
        )
