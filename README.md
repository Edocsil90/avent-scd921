# Philips Avent SCD971 and SCD921 for Home Assistant

A Home Assistant integration (HACS) and a video bridge for the **Philips Avent Connected Baby Monitors SCD971 and SCD921**. They bring the camera, the temperature and the alerts into Home Assistant, and control the night light, the lullabies and privacy mode, over the local network whenever possible.

The interface is available in English and Portuguese.

> [!WARNING]
> This is an unofficial project, not affiliated with Philips or Tuya. **It does not replace the parent unit or the supervision of an adult.** An alert can arrive late or not at all.

> [!NOTE]
> Version 0.2.1. On a real **SCD971/26** (firmware 1.5.0), signing in, the temperature, the state of the monitor and the video work. Local control, the alerts, the lullabies and SenseIQ have only been tested against a **simulated** monitor so far. Nobody has tried a real SCD921 yet. Reports are welcome.

## What you get

| Entity | What it does | Data point |
|---|---|---|
| Camera | Live H.264 video and audio; still pictures for notifications | — |
| Room temperature | °C | 207 |
| Wi-Fi signal | dBm, read from the cloud (see [Limitations](#limitations)) | — |
| Night light | On, off and brightness | 138, 158 |
| Lullabies | Media player: play, pause, stop, tracks 1 to 15, volume | 201, 202, 209 |
| Privacy mode | Turns the camera off | 237 |
| Sound detection, Motion detection | Turn on the detectors of the monitor | 139, 134 |
| Sound or crying, Motion | Alerts, with a configurable cooldown | 141, 250, 212 |

Monitors with **SenseIQ**, such as the SCD971, also get:

| Entity | What it does | Data point |
|---|---|---|
| Baby in crib | Whether SenseIQ sees the baby | 3 |
| Breathing rate | Breaths per minute | 3 |
| Sleep stage | Awake, light sleep, deep sleep, out of bed, settling | 4 |
| Sleep session | Length of the current or the last session, with the time in each stage | 4 |
| Cry detection, SenseIQ | Turn these functions of the monitor on or off | 12, 1 |

### Supported models

| Product id | Models | Status |
|---|---|---|
| `7d9t0rygsm7ztnww` | SCD971, SCD973, SCD974 | Used with an SCD971/26 |
| `kzm54lhabeeucq5a` | SCD921, SCD923 | Not tried on a real monitor |

Models that share a product id look the same to the integration. For other models there is [aventproxy](https://github.com/thekoma/aventproxy).

## How it works

```
                    ┌──────────────── Home Assistant ────────────────┐
 monitor ◄ TCP 6668 ┤ avent_scd921 integration ─► .avent_bridge_state.json
   │                └──────▲──────────────────────────────┬──────────┘
   │                       │ RTSP :38554                  │ fsnotify
   └── WebRTC (H.264) ──► avent-bridge ◄──────────────────┘
                           │
                           └─ MQTT/HTTPS ─ cloud (only to negotiate the session)
```

- **Control:** commands go straight to the monitor (Tuya protocol 3.3 or 3.4, AES). If that fails, they go through the cloud.
- **State:** the monitor pushes changes over the local network, and the cloud is polled every 30 seconds. Without internet the controls keep working, even if Home Assistant restarts.
- **Video:** the session is negotiated through the cloud, but the picture comes straight from the monitor when both are on the same network. The log of the bridge says `path=direct` or `path=relay`. The camera only streams while somebody is watching.

## Installation

You need Home Assistant 2026.7 or later (earlier versions have critical security flaws) and your Baby Monitor+ account. There are two parts: the **integration**, and the **video bridge**, which only the camera needs.

### 1. Integration

[![Open the repository in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=Edocsil90&repository=avent-scd921&category=integration)

1. Use the button, or open **⋮ → Custom repositories** in HACS and add `https://github.com/Edocsil90/avent-scd921` with the type *Integration*. Install it.
2. Restart Home Assistant.
3. Go to **Settings → Devices & services → Add integration** and choose **Philips Avent SCD971/SCD921**. The setup asks for the [application credentials](#application-credentials) and for your account.

Without HACS, copy `custom_components/avent_scd921` to the `custom_components` folder of your configuration.

### 2. Video bridge on Home Assistant OS

[![Add the app repository](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2FEdocsil90%2Favent-scd921)

1. Use the button, or go to **Settings → Apps → Install app → ⋮ → Repositories** and add `https://github.com/Edocsil90/avent-scd921`.
2. Install **Philips Avent SCD971/SCD921 Bridge**. Your machine builds it, which takes a few minutes.
3. Start it, and turn on **Start on boot** and **Watchdog**.

There is nothing to configure. The log says `serving a monitor` when it works.

### 2. Video bridge with Docker

For Home Assistant Container, or to run the bridge on another machine such as a NAS. It needs a 64-bit Intel, AMD or ARM processor.

```bash
git clone https://github.com/Edocsil90/avent-scd921.git
cd avent-scd921
cp .env.example .env      # set HA_CONFIG to your configuration folder
docker compose up -d --build
docker compose logs -f avent-bridge
```

The bridge waits for `.avent_bridge_state.json`, which the integration creates, and picks up changes by itself. For a test installation with Home Assistant included: `docker compose --profile homeassistant up -d --build`.

**On another machine,** the bridge reads the configuration folder over the network. With Home Assistant OS, install the *Samba share* app and mount its `config` share, as root:

```bash
mkdir -p /opt/homeassistant/config
# /root/.ha-smb holds username=... and password=..., with mode 600
echo '//HA_IP/config /opt/homeassistant/config cifs credentials=/root/.ha-smb,uid=0,gid=0,file_mode=0600,dir_mode=0700,ro,_netdev,nofail 0 0' >> /etc/fstab
mount -a
```

Then set **Address of the video bridge** in the options of the integration to the IP address of that machine, and let it start after Home Assistant. File system notifications do not cross a network share, so the bridge also checks the file every 15 seconds.

**On Proxmox,** prefer a small VM to an LXC: recent versions of Docker can fail to start containers in an unprivileged LXC.

### Monitor and Home Assistant on different VLANs

1. Give the monitor a fixed IP address.
2. If your firewall separates the networks, allow traffic from Home Assistant (and from the bridge, if it runs elsewhere) to the monitor, on all ports, together with the return traffic. The video uses changing UDP ports.
3. Set **IP address of the monitor** in the options of the integration, because automatic discovery does not cross networks.

Never open a port to the internet for this.

## Configuration

### Application credentials

The cloud only accepts requests signed with the credentials of the mobile application. This repository does not include them, and the setup asks for them once:

| Field | Content |
|---|---|
| App key | `appKey`, 20 characters |
| Signing key | `{package}_{certificate SHA-256}_{embedded key}_{app secret}` |
| Channel key | `chKey`, 8 characters |

They belong to the Baby Monitor+ app and are the same for all its users. They are not in this repository because they are not ours to distribute. The [aventproxy](https://github.com/thekoma/aventproxy) project documents them:

1. **App key and signing key:** its [key extractor](https://github.com/thekoma/aventproxy/tree/main/tools/apk-key-extractor) reads them from the APK of the app, on any computer with Docker. Copy `app_key` and `signing_key` from the file it writes.
2. **Channel key:** the extractor does not return it. aventproxy lists the value among its [constants](https://github.com/thekoma/aventproxy/blob/main/custom_components/philips_avent/const.py), together with the other two.

You only do this once. The setup removes quotes, spaces and line breaks, so a key that spans several lines can be pasted as it is.

**Is my account safe?** These credentials identify the app, not a person, and give no access to an account. Your e-mail address, your password and the verification code do that, and Home Assistant sends them only to the cloud the app itself uses. What you have to protect is on your own machine: see [Security](#security).

### Account

| Field | Content |
|---|---|
| Region | Europe, Americas or China: where the account was created |
| Country calling code | Of the country chosen when the account was created, for example `351` for Portugal |
| E-mail and password | Those of the Baby Monitor+ app |
| Save the password | See [Session renewal](#session-renewal) |

If the cloud asks for a verification code, it arrives by e-mail and the setup asks for it next. To add a second monitor, run the setup again.

### Options

| Option | Default | Effect |
|---|---|---|
| Address and port of the video bridge | `127.0.0.1`, `38554` | Where Home Assistant gets the video |
| Protect the stream with a password | on | Without it, anyone on the network can watch the camera |
| IP address of the monitor | automatic | Set it if automatic discovery does not work |
| Alert cooldown | 30 s | How long a sensor stays on after the last alert |
| Snapshot interval | 30 s | How long a still picture is reused while nobody is watching |

### Session renewal

The cloud has no refresh token: a new session takes the password and, usually, a code sent by e-mail.

- **With the password saved**, the integration signs in by itself when the session expires. If the cloud demands a code, Home Assistant asks you for it.
- **Without it**, Home Assistant asks you to sign in again.

Local control continues in the meantime. A saved password is stored unencrypted in `.storage` and in your backups, so the option is off by default.

## Examples

The entity names depend on the name of your monitor and on your language; check them on the device page.

**Notification with a picture when the baby cries:**

```yaml
triggers:
  - trigger: state
    entity_id: binary_sensor.nursery_sound_or_crying
    to: "on"
actions:
  - action: camera.snapshot
    target: { entity_id: camera.nursery_camera }
    data: { filename: /config/www/baby.jpg }
  - action: notify.mobile_app_phone
    data:
      title: Sound in the nursery
      message: "Temperature: {{ states('sensor.nursery_room_temperature') }} °C"
      data: { image: /local/baby.jpg }
```

Files in `/config/www` can be opened without signing in by anyone who can reach Home Assistant and knows the address.

**White noise (track 10) at a low volume:**

```yaml
actions:
  - action: media_player.volume_set
    target: { entity_id: media_player.nursery_lullabies }
    data: { volume_level: 0.2 }
  - action: media_player.play_media
    target: { entity_id: media_player.nursery_lullabies }
    data: { media_content_type: music, media_content_id: "10" }
```

**Frigate, VLC or go2rtc:** the address is `rtsp://homeassistant:PASSWORD@IP:38554/ID`. The password and the ID are in `.avent_bridge_state.json`. A permanent client such as Frigate keeps the camera streaming all the time. In go2rtc 1.10 or later, add `#keyframe=play` to the end of the address, so that a second screen gets a picture at once.

## Limitations

- **SenseIQ is not a medical device**, and neither is this integration. Never rely on the breathing rate or on *Baby in crib* for the safety of a child.
- **Baby in crib turns off after a minute of silence** when the monitor is connected locally: it stops reporting when the baby leaves, instead of saying so.

- **Watching the camera can interrupt a lullaby.** aventproxy found that a WebRTC session pauses the lullaby that is playing. Pictures on dashboards open a session too: raise the *snapshot interval* if this bothers you.
- **Repeated alerts can get lost without the local connection.** Some monitors, among them the SCD921, report alerts as a fixed text without a time, and the cloud keeps that text. If alerts only arrive through the cloud, a second one looks the same as the first.
- **Not every monitor tells crying from other sounds.** The `alert_type` attribute says `cry` when it does. On monitors with SenseIQ, turn on *Cry detection*.
- **The Wi-Fi signal may never change.** Several models always return −75 dBm.
- **Only the local protocols 3.3 and 3.4.** If the monitor announces 3.5, the log says so and everything goes through the cloud.
- **Video needs the cloud** to start, though not to continue.
- **No two-way audio.**
- **No sound in the HLS player** of Home Assistant, which does not accept PCMU. WebRTC (the go2rtc included in Home Assistant) supports the format.

## Troubleshooting

| Symptom | What to check |
|---|---|
| "The cloud refused the application credentials" | The three credentials, without spaces; the signing key has four parts joined with `_` |
| "This account does not exist in the chosen region" | The region and the calling code the account was created with |
| Everything goes through the cloud | Home Assistant and the monitor have to be on the same network, with UDP ports 6666 and 6667 open for discovery. Otherwise, set the IP address in the options |
| No video | The log of the app, or `docker compose logs avent-bridge`. For more detail, set the log level to `debug` in the options of the app or in `.env` |
| The video stutters or freezes | The `video` line that the log gets every minute. The documentation of the app explains it |
| `path=relay` in the log | The bridge cannot reach the monitor directly: check that both are on the same network, and the client isolation of your Wi-Fi |
| Alerts that never arrive | The detection switches have to be on: *Motion detection*, *Sound detection* and *Cry detection* |

To report a problem, attach the file from **⋮ → Download diagnostics** on the device page. Keys, session, account, addresses and sleep data are removed from it.

## Security

- `.avent_bridge_state.json` holds a live session of your account. Only its owner can read it, but it is also part of the Home Assistant backups: encrypt them, and never share the file or a backup.
- The bridge only accepts Digest logins, so the RTSP password does not cross the network in the clear. The video itself is not encrypted. Do not open port 38554 to the internet.
- The bridge sees the Home Assistant configuration folder read-only. With Docker Compose it also runs without capabilities and on a read-only file system.
- It runs as root, because only root can read the state file. `PUID` and `PGID` in `.env` change that if another user owns your configuration folder.

Found a vulnerability? See the [security policy](SECURITY.md).

## Removal

1. In **Settings → Devices & services**, delete the integration. This erases the session from the disk.
2. Uninstall the bridge app, or run `docker compose down --rmi local`.
3. Remove the integration in HACS and restart Home Assistant.

## Development

```bash
python3.14 -m venv .venv && . .venv/bin/activate
pip install -r requirements_test.txt
pytest --cov && ruff check . && mypy
cd bridge && go vet ./... && go test -race ./...
```

`tests/conftest.py` simulates the monitor on the local network, and `bridge/internal/fake` simulates the cloud, the broker and the camera. The code follows the rules of the [Integration Quality Scale](https://developers.home-assistant.io/docs/core/integration-quality-scale/); `quality_scale.yaml` holds the self-assessment. Only the Home Assistant project awards tiers, and only to core integrations.

## Credits

The protocol research and the data point documentation come from [aventproxy](https://github.com/thekoma/aventproxy), by thekoma and contributors (MIT). The code in this repository was written anew. The test vectors of the local protocol come from [tinytuya](https://github.com/jasonacox/tinytuya).

[MIT](LICENSE) license.
