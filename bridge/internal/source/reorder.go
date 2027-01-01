package source

import (
	"time"

	"github.com/pion/rtp"
)

const (
	// maxHeld and maxHold bound the wait for a packet that is late or lost. A
	// retransmission needs a round trip or two, which is little on a home network.
	maxHeld = 256
	maxHold = 150 * time.Millisecond
)

// reorder puts packets back in order. UDP delivers some late, and RTSP over TCP
// passes the order on as it is.
type reorder struct {
	started bool
	next    uint16
	held    map[uint16]*rtp.Packet
	since   time.Time
	missing int // packets that never came
}

// push takes a packet and returns those that are ready. lost says that packets
// in front of them never came.
func (r *reorder) push(packet *rtp.Packet, now time.Time) (ready []*rtp.Packet, lost bool) {
	if !r.started {
		r.started, r.next, r.held = true, packet.SequenceNumber, map[uint16]*rtp.Packet{}
	}
	if int16(packet.SequenceNumber-r.next) < 0 {
		return nil, false // a duplicate, or later than we could wait
	}
	if len(r.held) == 0 {
		r.since = now
	}
	r.held[packet.SequenceNumber] = packet

	if r.held[r.next] == nil && (len(r.held) >= maxHeld || now.Sub(r.since) > maxHold) {
		lost = true
		first := packet.SequenceNumber
		for number := range r.held {
			if int16(number-first) < 0 {
				first = number
			}
		}
		r.missing += int(first - r.next)
		r.next = first
	}
	for r.held[r.next] != nil {
		ready = append(ready, r.held[r.next])
		delete(r.held, r.next)
		r.next++
	}
	if len(ready) > 0 {
		r.since = now
	}
	return ready, lost
}
