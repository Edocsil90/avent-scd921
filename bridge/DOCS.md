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
- **Keep the camera running**: how long the camera stays connected after the last
  viewer leaves. Connecting takes a few seconds, so a higher value makes the
  picture open at once more often. It also uses your network for longer, and a
  connected camera can interrupt a lullaby.
- **Full picture every**: how often to ask the monitor for a full picture, a
  keyframe. HLS and a second screen cannot start without one. Try a higher value if
  the video stutters on a weak Wi-Fi, and 0 to leave it to the monitor.

## When the video stutters

While somebody is watching, the log gets a line every minute:

`video device=Nursery fps=14.9 kbps=1210 lost=35 damaged=4 longest_pause=812ms keyframes=20 requested=21 clock_jumps=0`

- `lost`: packets that never arrived from the monitor. More than a few point to its
  Wi-Fi. A browser does not see them, and reports no loss.
- `longest_pause`: the longest time between two pictures. A high value without
  losses also points to the Wi-Fi, or to the monitor.
- If these values are good, the problem is between Home Assistant and the screen.

## Other programs

Frigate, VLC and others can open the stream at
`rtsp://homeassistant:PASSWORD@HOME_ASSISTANT_IP:38554/DEVICE_ID`. The password
and the device id are in `.avent_bridge_state.json`, in the configuration folder
of Home Assistant. That file also holds a session of your account: do not share
it.
