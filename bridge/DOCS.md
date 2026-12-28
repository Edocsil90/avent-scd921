# Philips Avent SCD971/SCD921 Bridge

Brings the video of the SCD971 and the SCD921 to Home Assistant. It works together with the
**Philips Avent SCD971/SCD921** integration and is of no use without it.

## How to use

1. Install and set up the integration first.
2. Start this app. There is nothing to configure: it reads the file the
   integration writes, and the integration looks for it on this machine.
3. Open the camera entity of your monitor.

The log says `serving a monitor` once the app has found your monitor. If it
says `waiting for the integration to write the state file`, the integration is
not set up yet.

The camera only streams while somebody is watching.

## Options

- **Log level**: choose `debug` to look into a problem.

## Other programs

Frigate, VLC and others can open the stream at
`rtsp://homeassistant:PASSWORD@HOME_ASSISTANT_IP:38554/DEVICE_ID`. The password
and the device id are in `.avent_bridge_state.json`, in the configuration folder
of Home Assistant. That file also holds a session of your account: do not share
it.
