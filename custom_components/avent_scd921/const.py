"""Constants for the Philips Avent SCD971/SCD921 integration."""

from __future__ import annotations

from datetime import timedelta
from typing import Final

DOMAIN: Final = "avent_scd921"
MANUFACTURER: Final = "Philips Avent"
DEFAULT_MODEL: Final = "Connected Baby Monitor"

# --- Config entry data -------------------------------------------------------
CONF_APP_KEY: Final = "app_key"
CONF_CH_KEY: Final = "ch_key"
CONF_COUNTRY_CODE: Final = "country_code"
CONF_DEVICE_NAME: Final = "device_name"
CONF_ECODE: Final = "ecode"
CONF_LAN_VERSION: Final = "lan_version"
CONF_LAST_LAN_HOST: Final = "last_lan_host"
CONF_LOCAL_KEY: Final = "local_key"
CONF_MFA_CODE: Final = "mfa_code"
CONF_MQTT_HOST: Final = "mqtt_host"
CONF_API_HOST: Final = "api_host"
CONF_PARTNER: Final = "partner_identity"
CONF_PHONE_ID: Final = "phone_id"
CONF_PRODUCT_ID: Final = "product_id"
CONF_REMEMBER_PASSWORD: Final = "remember_password"
CONF_RTSP_PASSWORD: Final = "rtsp_password"
CONF_SID: Final = "sid"
CONF_SIGNING_KEY: Final = "signing_key"
CONF_TRACK_IDS: Final = "track_ids"
CONF_UID: Final = "uid"

# --- Options -----------------------------------------------------------------
CONF_ALERT_COOLDOWN: Final = "alert_cooldown"
CONF_LAN_HOST: Final = "lan_host"
CONF_RTSP_AUTH: Final = "rtsp_auth"
CONF_RTSP_HOST: Final = "rtsp_host"
CONF_RTSP_PORT: Final = "rtsp_port"
CONF_SNAPSHOT_INTERVAL: Final = "snapshot_interval"

DEFAULT_ALERT_COOLDOWN: Final = 30
DEFAULT_RTSP_HOST: Final = "127.0.0.1"
DEFAULT_RTSP_PORT: Final = 38554
DEFAULT_SNAPSHOT_INTERVAL: Final = 30
RTSP_USERNAME: Final = "homeassistant"

# --- Cloud -------------------------------------------------------------------
# A Tuya account lives in exactly one data centre and its session is rejected by
# the others.
REGION_HOSTS: Final[dict[str, str]] = {
    "eu": "a1.tuyaeu.com",
    "us": "a1.tuyaus.com",
    "cn": "a1.tuyacn.com",
}
REGION_COUNTRY_CODES: Final[dict[str, str]] = {"eu": "351", "us": "1", "cn": "86"}

# The phone calling code goes into the login call. Only used to pre-fill the
# form from Home Assistant's own country setting.
COUNTRY_CALLING_CODES: Final[dict[str, str]] = {
    "AR": "54", "AT": "43", "AU": "61", "BE": "32", "BG": "359", "BR": "55",
    "CA": "1", "CH": "41", "CL": "56", "CN": "86", "CO": "57", "CY": "357",
    "CZ": "420", "DE": "49", "DK": "45", "EE": "372", "ES": "34", "FI": "358",
    "FR": "33", "GB": "44", "GR": "30", "HR": "385", "HU": "36", "IE": "353",
    "IL": "972", "IS": "354", "IT": "39", "LT": "370", "LU": "352", "LV": "371",
    "MT": "356", "MX": "52", "NL": "31", "NO": "47", "NZ": "64", "PL": "48",
    "PT": "351", "RO": "40", "RS": "381", "SE": "46", "SI": "386", "SK": "421",
    "TR": "90", "UA": "380", "US": "1", "ZA": "27",
}  # fmt: skip
US_REGION_COUNTRIES: Final = frozenset(
    {"AR", "AU", "BR", "CA", "CL", "CO", "MX", "NZ", "US"}
)

# Several models share a product id, so it names the family, not the exact model.
# The second one was read from an SCD971/26, the first from an SCD921/26.
PRODUCT_MODELS: Final[dict[str, str]] = {
    "kzm54lhabeeucq5a": "SCD921/SCD923",
    "7d9t0rygsm7ztnww": "SCD971/SCD973/SCD974",
}
SENSEIQ_PRODUCT_IDS: Final = frozenset({"7d9t0rygsm7ztnww"})

UPDATE_INTERVAL: Final = timedelta(seconds=30)
RSSI_INTERVAL: Final = timedelta(minutes=5)

# --- Data points (DPS) -------------------------------------------------------
DPS_SENSEIQ_SWITCH: Final = "1"
DPS_SENSEIQ_STATUS: Final = "3"
DPS_SLEEP_SESSION: Final = "4"
DPS_CRY_SWITCH: Final = "12"
DPS_MOTION_SWITCH: Final = "134"
DPS_NIGHT_LIGHT: Final = "138"
DPS_SOUND_SWITCH: Final = "139"
DPS_SOUND_EVENT: Final = "141"
DPS_BRIGHTNESS: Final = "158"
DPS_LULLABY_CONTROL: Final = "201"
DPS_LULLABY_PLAY: Final = "202"
DPS_TEMPERATURE: Final = "207"
DPS_LULLABY_VOLUME: Final = "209"
DPS_ALARM_RECORD: Final = "212"
DPS_PRIVACY: Final = "237"
DPS_LULLABY_STATE: Final = "246"
DPS_LULLABY_CURRENT: Final = "248"
DPS_MOTION_EVENT: Final = "250"

# The monitor reports 1 to 100 for the lamp and for the lullaby volume.
BRIGHTNESS_SCALE: Final = (1, 100)

# --- Lullabies ---------------------------------------------------------------
# Tracks 1 to 15, in the order of the app.
LULLABIES: Final = (
    "Baa Baa Black Sheep",
    "Brahms' Lullaby",
    "Rock-a-Bye Baby",
    "Golden Slumbers",
    "Hush Little Baby",
    "Mother's Shh",
    "Calming River",
    "Heartbeat",
    "Vacuum Cleaner",
    "White Noise",
    "Garden Bird Song",
    "Valley Wind",
    "Ocean Shore",
    "Night-time Nature",
    "Rain Shower",
)
LULLABY_BIZ_CODE: Final = "phi-no-bm"

# DPS 202 does not take the track number: it takes a catalogue id, and those
# differ between units. The ids normally come from the cloud catalogue; these
# blocks, (id of track 1, step), were observed by the aventproxy project and are
# the fallback for when the cloud has never answered. The first one was seen on
# an SCD923 with the same product id and firmware (1.4.0) as an SCD921.
LULLABY_ID_BLOCKS: Final = (
    (3219038, 1),
    (3542154, 1),
    (12072916, 1),
    (12552458, 1),
    (18768536, -1),
    (19204255, -1),
)
# The Premium monitors number the catalogue backwards.
LULLABY_FALLBACK_BLOCKS: Final[dict[str, int]] = {"7d9t0rygsm7ztnww": 4}
