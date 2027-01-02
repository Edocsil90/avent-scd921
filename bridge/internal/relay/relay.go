// Package relay publishes the monitors as RTSP streams.
//
// A monitor only streams while somebody watches: a session in the background
// would use its uplink all day, and it interrupts a lullaby that is playing.
package relay

import (
	"context"
	"errors"
	"log/slog"
	"sync"
	"time"

	"github.com/bluenviron/gortsplib/v5"
	"github.com/bluenviron/gortsplib/v5/pkg/description"
	"github.com/bluenviron/gortsplib/v5/pkg/format"
	"github.com/pion/rtp"

	"aventbridge/internal/source"
	"aventbridge/internal/state"
	"aventbridge/internal/tuya"
)

// Runner is a source.Source, or a stand-in for tests.
type Runner interface {
	Run(ctx context.Context) error
	RequestKeyframe()
}

// NewRunner creates the source of a monitor.
type NewRunner func(device state.Device, media *source.Media) Runner

var retryDelays = []time.Duration{2 * time.Second, 5 * time.Second, 15 * time.Second, 30 * time.Second, time.Minute}

// monitor is one stream of the server.
type monitor struct {
	device state.Device
	idle   time.Duration
	runner Runner
	stream *gortsplib.ServerStream
	video  *format.H264
	medias [2]*description.Media

	mu      sync.Mutex
	viewers map[*gortsplib.ServerSession]struct{}
	timer   *time.Timer
	stop    context.CancelFunc
	done    chan struct{}
	closed  bool

	// arrived tells a source that waits before its next attempt of a new viewer.
	arrived chan struct{}
}

func newMonitor(server *gortsplib.Server, device state.Device, idle time.Duration, create NewRunner) (*monitor, error) {
	m := &monitor{
		device:  device,
		idle:    idle,
		video:   &format.H264{PayloadTyp: source.VideoPayloadType, PacketizationMode: 1},
		viewers: map[*gortsplib.ServerSession]struct{}{},
		arrived: make(chan struct{}, 1),
	}
	m.medias = [2]*description.Media{
		{Type: description.MediaTypeVideo, Formats: []format.Format{m.video}},
		{Type: description.MediaTypeAudio, Formats: []format.Format{&format.G711{
			PayloadTyp: source.AudioPayloadType, MULaw: true, SampleRate: 8000, ChannelCount: 1,
		}}},
	}
	m.stream = &gortsplib.ServerStream{
		Server: server,
		Desc:   &description.Session{Title: device.Name, Medias: m.medias[:]},
	}
	if err := m.stream.Initialize(); err != nil {
		return nil, err
	}
	m.runner = create(device, source.NewMedia(m))
	return m, nil
}

// Parameters implements source.Sink.
func (m *monitor) Parameters(sps, pps []byte) {
	m.video.SafeSetParams(sps, pps)
	m.stream.ReloadDesc()
}

// Video implements source.Sink.
func (m *monitor) Video(packet *rtp.Packet) { _ = m.stream.WritePacketRTP(m.medias[0], packet) }

// Audio implements source.Sink.
func (m *monitor) Audio(packet *rtp.Packet) { _ = m.stream.WritePacketRTP(m.medias[1], packet) }

// wake starts the source, if it does not run, for a client that may play.
func (m *monitor) wake() {
	m.mu.Lock()
	defer m.mu.Unlock()
	if m.closed {
		return
	}
	if m.stop == nil {
		ctx, cancel := context.WithCancel(context.Background())
		previous := m.done
		m.stop, m.done = cancel, make(chan struct{})
		go m.run(ctx, previous, m.done)
	}
	m.rest()
}

// rest plans the stop of a source without viewers. The caller holds the lock.
func (m *monitor) rest() {
	if m.timer != nil {
		m.timer.Stop()
		m.timer = nil
	}
	if len(m.viewers) == 0 && m.stop != nil {
		var timer *time.Timer
		timer = time.AfterFunc(m.idle, func() {
			m.mu.Lock()
			defer m.mu.Unlock()
			if m.timer == timer && m.stop != nil {
				slog.Info("nobody is watching, stopping the stream", "device", m.device.Name)
				m.stop()
				m.stop = nil
			}
		})
		m.timer = timer
	}
}

func (m *monitor) play(session *gortsplib.ServerSession) {
	m.wake()
	m.mu.Lock()
	m.viewers[session] = struct{}{}
	m.rest()
	m.mu.Unlock()
	select {
	case m.arrived <- struct{}{}:
	default:
	}
	m.runner.RequestKeyframe()
}

func (m *monitor) leave(session *gortsplib.ServerSession) {
	m.mu.Lock()
	defer m.mu.Unlock()
	if _, ok := m.viewers[session]; ok {
		delete(m.viewers, session)
		m.rest()
	}
}

// run keeps a source running until the context ends. The one before it may
// still be closing, and they share the media, so it waits for that first.
func (m *monitor) run(ctx context.Context, previous, done chan struct{}) {
	defer close(done)
	if previous != nil {
		<-previous
	}
	log := slog.With("device", m.device.Name)
	failures := 0
	for {
		log.Info("starting the stream")
		select {
		case <-m.arrived: // it is for this attempt
		default:
		}
		started := time.Now()
		err := m.runner.Run(ctx)
		if ctx.Err() != nil {
			return
		}
		if time.Since(started) > time.Minute {
			failures = 0
		}
		delay := retryDelays[min(failures, len(retryDelays)-1)]
		if errors.Is(err, tuya.ErrSession) {
			// Asking again changes nothing. The new session comes with the state
			// file, which replaces this monitor.
			delay = time.Minute
			log.Error("the cloud session expired: sign in again in Home Assistant")
		} else {
			log.Warn("the stream ended", "reason", err, "retry", delay)
		}
		failures++
		again := time.After(delay)
		arrived := m.arrived
		if errors.Is(err, tuya.ErrSession) {
			arrived = nil
		}
		for waiting := true; waiting; {
			select {
			case <-ctx.Done():
				return
			case <-arrived:
				// Somebody new waits for a picture: do not take long.
				arrived = nil
				again = time.After(min(delay, retryDelays[0]))
			case <-again:
				waiting = false
			}
		}
	}
}

// close ends the stream and disconnects its viewers.
func (m *monitor) close() {
	m.mu.Lock()
	m.closed = true
	if m.timer != nil {
		m.timer.Stop()
	}
	if m.stop != nil {
		m.stop()
		m.stop = nil
	}
	done := m.done
	m.mu.Unlock()
	if done != nil {
		<-done
	}
	m.stream.Close()
}
