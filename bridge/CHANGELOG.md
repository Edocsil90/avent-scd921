# Changelog

## 0.1.2

- Ask the monitor for a keyframe every 3 seconds. Without regular keyframes, the
  HLS player of Home Assistant gave up, and a second screen could stay black.
- Repeat a request for a keyframe until one comes. Before, one lost request left
  the picture damaged.
- Reconnect when packets arrive but no picture comes out of them.
- Keep the pictures evenly spaced after a stall of the network.
- A new viewer no longer waits for the next planned attempt, up to a minute away.
- New options: how long the camera keeps running without viewers, and how often to
  ask for a keyframe.
- Every minute, the log sums up the video: pictures per second, lost packets,
  the longest pause and more.

## 0.1.1

- The stream only accepts Digest logins. Basic, which sends the password almost in
  the clear, is refused.
- Update the WebRTC libraries.

## 0.1.0

- First version.
