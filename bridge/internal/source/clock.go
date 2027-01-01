package source

import "time"

const (
	// maxDrift is how far the timestamps may be from the wall clock.
	maxDrift = 500 * time.Millisecond
	// settle is how long they may stay behind it. What a stall of the network
	// holds up comes in a burst at the end of it, with the right spacing.
	settle = 2 * time.Second
)

// clock turns the timestamps of successive WebRTC sessions into one that only
// goes forward, so that an RTSP client survives a reconnection. It keeps the
// spacing of the monitor while that agrees with the wall clock, and jumps to
// the wall clock when it does not: after a gap, a new session or an odd value.
type clock struct {
	rate uint32
	// slew stretches the spacing by up to 2% towards the wall clock, so that the
	// clocks of the monitor and of this machine never end in a jump. That is
	// invisible in a picture. Sound needs gapless timestamps.
	slew    bool
	epoch   time.Time
	started bool
	fresh   bool // the next value belongs to a new session
	in      uint32
	out     uint32
	behind  time.Time
	jumps   int
}

func (c *clock) stamp(in uint32, now time.Time) uint32 {
	elapsed := now.Sub(c.epoch)
	wall := uint32(uint64(elapsed.Microseconds()) * uint64(c.rate) / 1_000_000)
	if !c.started {
		c.started, c.fresh, c.in, c.out = true, false, in, wall
		return c.out
	}
	step := int32(in - c.in)
	c.in = in
	if c.fresh {
		c.fresh = false
		return c.jump(wall)
	}
	if step == 0 {
		return c.out
	}
	next := c.out + uint32(step)
	drift := int32(next - wall)
	limit := int32(maxDrift.Seconds() * float64(c.rate))
	if step < 0 || drift > limit {
		c.jumps++
		return c.jump(wall)
	}
	if drift >= -limit {
		c.behind = time.Time{}
	} else if c.behind.IsZero() {
		c.behind = now
	} else if now.Sub(c.behind) > settle {
		c.jumps++
		return c.jump(wall)
	}
	if c.slew {
		next -= uint32(min(max(drift/64, -step/50), step/50))
	}
	c.out = next
	return next
}

func (c *clock) jump(wall uint32) uint32 {
	c.behind = time.Time{}
	if int32(wall-c.out) <= 0 {
		wall = c.out + 1
	}
	c.out = wall
	return wall
}
