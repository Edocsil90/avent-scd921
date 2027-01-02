package source

import (
	"testing"
	"time"

	"github.com/pion/rtp"
)

func TestClock(t *testing.T) {
	epoch := time.Now()
	c := clock{rate: 90000, epoch: epoch}
	at := func(ms int) time.Time { return epoch.Add(time.Duration(ms) * time.Millisecond) }
	for _, step := range []struct {
		name string
		in   uint32
		ms   int
		want uint32
	}{
		{"the first follows the wall clock", 4_000_000_000, 100, 9000},
		{"the spacing of the monitor wins over jitter", 4_000_003_600, 155, 12600},
		{"one frame has one time", 4_000_003_600, 160, 12600},
		{"a new session continues", 5, 2000, 180000},
		{"a jump ahead is cut", 90_000_000, 2040, 183600},
		{"it never goes back", 6, 2040, 183601},
	} {
		if got := c.stamp(step.in, at(step.ms)); got != step.want {
			t.Errorf("%s: %d, want %d", step.name, got, step.want)
		}
	}
}

// pictures runs a clock over 25 pictures a second, each with its time of arrival
// in milliseconds, and returns the smallest and the largest step that comes out.
func pictures(c *clock, count int, rate float64, arrival func(ms float64) float64) (least, most, behind float64) {
	c.rate, c.epoch = 90000, time.Now()
	least = 1e9
	var previous uint32
	for i := range count {
		ms := float64(i) * 40
		at := arrival(ms)
		out := c.stamp(uint32(ms*90*rate), c.epoch.Add(time.Duration(at*1e6)))
		if i > 0 {
			step := float64(int32(out-previous)) / 90
			least, most = min(least, step), max(most, step)
		}
		previous = out
		behind = at - float64(out)/90
	}
	return least, most, behind
}

func TestSmoothClock(t *testing.T) {
	stall := func(length float64) func(float64) float64 {
		return func(ms float64) float64 {
			if ms >= 4000 && ms < 4000+length {
				return 4000 + length + ms/1000 // all at once
			}
			return ms
		}
	}
	for _, test := range []struct {
		name    string
		count   int
		rate    float64
		arrival func(float64) float64
	}{
		{"a stall of half a second", 500, 1, stall(500)},
		{"a stall of five seconds", 500, 1, stall(5000)},
		{"a slow monitor, for six hours", 540_000, 0.9998, stall(0)},
		{"a fast monitor, for six hours", 540_000, 1.0002, stall(0)},
	} {
		c := clock{slew: true}
		least, most, behind := pictures(&c, test.count, test.rate, test.arrival)
		if least < 39 || most > 41 || c.jumps != 0 || max(behind, -behind) > 100 {
			t.Errorf("%s: steps of %.1f to %.1f ms, %d jumps, %.0f ms behind", test.name, least, most, c.jumps, behind)
		}
	}
	// Time that the monitor does not count is made up for, once.
	c := clock{slew: true}
	_, _, behind := pictures(&c, 500, 1, func(ms float64) float64 {
		if ms >= 4000 {
			ms += 3000
		}
		return ms
	})
	if c.jumps != 1 || max(behind, -behind) > 100 {
		t.Errorf("after a gap: %d jumps, %.0f ms behind", c.jumps, behind)
	}
}

func TestReorder(t *testing.T) {
	var r reorder
	now := time.Now()
	push := func(number uint16, after time.Duration) (got []uint16, lost bool) {
		now = now.Add(after)
		ready, lost := r.push(&rtp.Packet{Header: rtp.Header{SequenceNumber: number}}, now)
		for _, packet := range ready {
			got = append(got, packet.SequenceNumber)
		}
		return got, lost
	}
	for _, step := range []struct {
		number uint16
		after  time.Duration
		want   []uint16
		lost   bool
	}{
		{65534, 0, []uint16{65534}, false},
		{0, 0, nil, false}, // early, across the end of the range
		{65535, 0, []uint16{65535, 0}, false},
		{65535, 0, nil, false}, // a duplicate
		{2, 0, nil, false},
		{3, 200 * time.Millisecond, []uint16{2, 3}, true}, // 1 never came
		{1, 0, nil, false},                                // now it is too late
	} {
		got, lost := push(step.number, step.after)
		if len(got) != len(step.want) || lost != step.lost {
			t.Fatalf("%d: %v %v, want %v %v", step.number, got, lost, step.want, step.lost)
		}
		for i := range got {
			if got[i] != step.want[i] {
				t.Fatalf("%d: %v, want %v", step.number, got, step.want)
			}
		}
	}
}

type recorder struct {
	video, audio []*rtp.Packet
	parameters   int
}

func (r *recorder) Parameters(_, _ []byte)   { r.parameters++ }
func (r *recorder) Video(packet *rtp.Packet) { r.video = append(r.video, packet) }
func (r *recorder) Audio(packet *rtp.Packet) { r.audio = append(r.audio, packet) }

func TestVideo(t *testing.T) {
	sink := &recorder{}
	media := NewMedia(sink)
	var number uint16
	send := func(timestamp uint32, marker bool, payload ...byte) Outcome {
		number++
		return media.Video(&rtp.Packet{
			Header: rtp.Header{SequenceNumber: number, Timestamp: timestamp, Marker: marker}, Payload: payload,
		}, time.Now())
	}
	if err := media.Reset(); err != nil {
		t.Fatal(err)
	}
	send(1, false, 0x67, 1, 2, 3) // SPS
	send(1, false, 0x68, 4)       // PPS
	if out := send(1, true, 0x65, 9); !out.Keyframe || !out.Picture || out.Lost {
		t.Fatal("no keyframe")
	}
	if sink.parameters != 1 || len(sink.video) != 1 {
		t.Fatal(sink.parameters, len(sink.video))
	}

	// A later keyframe without parameter sets gets the known ones.
	send(3601, true, 0x65, 9)
	last := sink.video[len(sink.video)-1]
	if last.Payload[0]&0x1F != 24 || len(last.Payload) < 1+2+4+2+2+2+2 {
		t.Fatalf("the parameter sets are missing: %x", last.Payload)
	}

	// Two packets get lost. The frame they belong to does not go out.
	count := len(sink.video)
	number += 2
	send(7201, false, 0x61, 1)
	time.Sleep(maxHold + 10*time.Millisecond)
	if out := send(7201, true, 0x61, 2); !out.Lost || out.Picture {
		t.Fatal("the loss went unnoticed")
	}
	if len(sink.video) != count {
		t.Fatal("a damaged frame went out")
	}
	if media.stats.lost != 2 || media.stats.damaged != 1 {
		t.Errorf("%+v", media.stats)
	}
	if send(10800, true, 0x06, 1).Picture {
		t.Error("side information passed for a picture")
	}
	count = len(sink.video)
	send(10801, true, 0x61, 3)
	if len(sink.video) != count+1 {
		t.Fatal("the frame after it is missing")
	}

	// The next session starts at other numbers; the stream goes on.
	previous := sink.video[len(sink.video)-1]
	number = 40000
	if err := media.Reset(); err != nil {
		t.Fatal(err)
	}
	send(99, true, 0x61, 4)
	next := sink.video[len(sink.video)-1]
	if next.SequenceNumber != previous.SequenceNumber+1 || int32(next.Timestamp-previous.Timestamp) <= 0 {
		t.Fatalf("%v after %v", next.Header, previous.Header)
	}
}

func TestAudio(t *testing.T) {
	sink := &recorder{}
	media := NewMedia(sink)
	if err := media.Reset(); err != nil {
		t.Fatal(err)
	}
	packet := func(number uint16) *rtp.Packet {
		return &rtp.Packet{Header: rtp.Header{SequenceNumber: number}, Payload: []byte{0xD5}}
	}
	media.Audio(packet(1), false, time.Now())
	media.Audio(packet(2), true, time.Now())
	if sink.audio[0].Payload[0] != 0xD5 {
		t.Error("µ-law was changed")
	}
	// 0xD5 is silence in A-law, which µ-law writes as 0xFF or a step away.
	if got := sink.audio[1].Payload[0]; got < 0xFC && got != 0x7F {
		t.Errorf("A-law silence became %#x", got)
	}
}
