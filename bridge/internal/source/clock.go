package source

import "time"

// maxDrift is how far the timestamps may be from the wall clock.
const maxDrift = 300 * time.Millisecond

// clock turns the timestamps of successive WebRTC sessions into one that only
// goes forward, so that an RTSP client survives a reconnection. It keeps the
// spacing of the monitor while that agrees with the wall clock, and jumps to
// the wall clock when it does not: after a gap, a new session or an odd value.
type clock struct {
	rate    uint32
	epoch   time.Time
	started bool
	in      uint32
	out     uint32
}

func (c *clock) stamp(in uint32, now time.Time) uint32 {
	elapsed := now.Sub(c.epoch)
	wall := uint32(uint64(elapsed.Microseconds()) * uint64(c.rate) / 1_000_000)
	if !c.started {
		c.started, c.in, c.out = true, in, wall
		return c.out
	}
	step := int32(in - c.in)
	c.in = in
	if step == 0 {
		return c.out
	}
	next := c.out + uint32(step)
	drift := int32(next - wall)
	limit := int32(maxDrift.Seconds() * float64(c.rate))
	if step < 0 || drift > limit || drift < -limit {
		next = wall
		if int32(next-c.out) <= 0 {
			next = c.out + 1
		}
	}
	c.out = next
	return next
}
