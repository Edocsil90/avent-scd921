package source

import (
	"fmt"
	"log/slog"
	"time"
)

// reportInterval is how often the log gets a summary of a running stream.
const reportInterval = time.Minute

// stats describe the video since the last report. What gets lost on the way
// from the monitor is invisible further on, because the bridge numbers the
// packets anew.
type stats struct {
	since     time.Time
	bytes     int
	lost      int // packets
	damaged   int // times that pictures were dropped for it
	pictures  int
	keyframes int
	requests  int // for a keyframe
	last      time.Time
	pause     time.Duration // the longest between two pictures
	jumps     int           // of the clock, before this report
}

func newStats(now time.Time, clock clock) stats { return stats{since: now, jumps: clock.jumps} }

func (s *stats) picture(now time.Time) {
	s.pictures++
	if !s.last.IsZero() {
		s.pause = max(s.pause, now.Sub(s.last))
	}
	s.last = now
}

func (s *stats) report(log *slog.Logger, now time.Time, clock clock) {
	seconds := now.Sub(s.since).Seconds()
	if seconds < 1 {
		return
	}
	log.Info("video",
		"fps", fmt.Sprintf("%.1f", float64(s.pictures)/seconds),
		"kbps", int(float64(s.bytes)*8/1000/seconds),
		"lost", s.lost, "damaged", s.damaged,
		"longest_pause", s.pause.Round(time.Millisecond),
		"keyframes", s.keyframes, "requested", s.requests, "clock_jumps", clock.jumps-s.jumps)
	last := s.last
	*s = newStats(now, clock)
	s.last = last
}
