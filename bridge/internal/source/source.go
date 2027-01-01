// Package source receives the camera of a monitor over WebRTC.
package source

import (
	"context"
	"crypto/tls"
	"errors"
	"fmt"
	"log/slog"
	"regexp"
	"slices"
	"strings"
	"sync/atomic"
	"time"

	"github.com/pion/interceptor"
	"github.com/pion/rtcp"
	"github.com/pion/webrtc/v4"

	"aventbridge/internal/state"
	"aventbridge/internal/tuya"
)

const (
	connectTimeout = 25 * time.Second
	// mediaTimeout ends a session that connected but gives no pictures.
	mediaTimeout = 8 * time.Second
	// A keyframe request travels over UDP and can get lost, so it is repeated
	// until a keyframe comes: every second at first, then less often.
	keyframeRetry    = time.Second
	keyframeAttempts = 5
	keyframePatience = 5 * time.Second
	// pictureTimeout is how long packets may come without a picture before a
	// keyframe is asked for.
	pictureTimeout = time.Second
)

// Source is the camera of one monitor.
type Source struct {
	Device state.Device
	Media  *Media
	// KeyframeInterval is the longest time without a keyframe, or 0 to leave it
	// to the monitor.
	KeyframeInterval time.Duration

	// For tests.
	Client    *tuya.Client
	Broker    string
	TLSConfig *tls.Config
	Loopback  bool

	wanted atomic.Bool
}

// RequestKeyframe asks the monitor for a keyframe, because it sends few of its
// own and a new viewer sees nothing before one.
func (s *Source) RequestKeyframe() { s.wanted.Store(true) }

// Extensions make the offer longer than the monitor accepts.
var extensions = regexp.MustCompile(`a=extmap[^\r\n]*\r\n`)

func (s *Source) api() (*webrtc.API, error) {
	media := &webrtc.MediaEngine{}
	for _, codec := range []webrtc.RTPCodecParameters{
		{RTPCodecCapability: webrtc.RTPCodecCapability{MimeType: webrtc.MimeTypePCMU, ClockRate: 8000}, PayloadType: 0},
		{RTPCodecCapability: webrtc.RTPCodecCapability{MimeType: webrtc.MimeTypePCMA, ClockRate: 8000}, PayloadType: 8},
	} {
		if err := media.RegisterCodec(codec, webrtc.RTPCodecTypeAudio); err != nil {
			return nil, err
		}
	}
	feedback := []webrtc.RTCPFeedback{{Type: "ccm", Parameter: "fir"}, {Type: "nack"}, {Type: "nack", Parameter: "pli"}}
	for index, profile := range []string{"42001f", "42e01f", "640032"} {
		if err := media.RegisterCodec(webrtc.RTPCodecParameters{
			RTPCodecCapability: webrtc.RTPCodecCapability{
				MimeType:     webrtc.MimeTypeH264,
				ClockRate:    90000,
				SDPFmtpLine:  "level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=" + profile,
				RTCPFeedback: feedback,
			},
			PayloadType: webrtc.PayloadType(96 + index),
		}, webrtc.RTPCodecTypeVideo); err != nil {
			return nil, err
		}
	}
	interceptors := &interceptor.Registry{}
	if err := webrtc.ConfigureNack(media, interceptors); err != nil {
		return nil, err
	}
	if err := webrtc.ConfigureRTCPReports(interceptors); err != nil {
		return nil, err
	}
	setting := webrtc.SettingEngine{}
	setting.SetIncludeLoopbackCandidate(s.Loopback)
	setting.SetInterfaceFilter(func(name string) bool {
		// The monitor cannot reach the networks of the containers.
		return !slices.ContainsFunc([]string{"docker", "hassio", "br-", "veth"}, func(prefix string) bool {
			return strings.HasPrefix(name, prefix)
		})
	})
	return webrtc.NewAPI(
		webrtc.WithMediaEngine(media),
		webrtc.WithInterceptorRegistry(interceptors),
		webrtc.WithSettingEngine(setting),
	), nil
}

// Run holds one WebRTC session and returns why it ended.
func (s *Source) Run(ctx context.Context) error {
	log := slog.With("device", s.Device.Name)
	started := time.Now()
	ctx, cancel := context.WithCancelCause(ctx)
	defer cancel(nil)

	client := s.Client
	if client == nil {
		client = &tuya.Client{Session: s.Device.Cloud}
	}
	if err := client.ResolveAccount(ctx); err != nil {
		return err
	}
	config, err := client.RTCConfig(ctx, s.Device.ID)
	if err != nil {
		return err
	}
	streamType, err := config.StreamType()
	if err != nil {
		return err
	}
	if err := s.Media.Reset(); err != nil {
		return err
	}

	api, err := s.api()
	if err != nil {
		return err
	}
	var servers []webrtc.ICEServer
	for _, server := range config.P2P.ICEs {
		if server.URLs != "" {
			servers = append(servers, webrtc.ICEServer{
				URLs: []string{server.URLs}, Username: server.Username, Credential: server.Credential,
			})
		}
	}
	peer, err := api.NewPeerConnection(webrtc.Configuration{ICEServers: servers, BundlePolicy: webrtc.BundlePolicyMaxBundle})
	if err != nil {
		return fmt.Errorf("WebRTC: %w", err)
	}
	defer peer.Close()

	connected := make(chan struct{})
	peer.OnConnectionStateChange(func(state webrtc.PeerConnectionState) {
		switch state {
		case webrtc.PeerConnectionStateConnected:
			select {
			case <-connected:
			default:
				close(connected)
			}
		case webrtc.PeerConnectionStateFailed, webrtc.PeerConnectionStateClosed:
			cancel(errors.New("the WebRTC connection broke"))
		}
	})
	var lastPicture atomic.Int64
	peer.OnTrack(func(track *webrtc.TrackRemote, _ *webrtc.RTPReceiver) {
		log.Debug("track", "codec", track.Codec().MimeType)
		if track.Kind() == webrtc.RTPCodecTypeAudio {
			s.readAudio(track)
		} else {
			s.readVideo(peer, track, log, &lastPicture)
		}
	})

	// The handler runs on the goroutine of the MQTT client, one call at a time,
	// so these need no lock. Candidates can overtake the answer.
	answered := false
	var early []string
	add := func(candidate string) {
		if err := peer.AddICECandidate(webrtc.ICECandidateInit{Candidate: candidate}); err != nil {
			log.Debug("unusable candidate", "error", err)
		}
	}
	signal, err := tuya.OpenSignal(ctx, client.Session, s.Device.ID, config, tuya.Handler{
		Answer: func(sdp string) {
			if answered {
				return
			}
			if err := peer.SetRemoteDescription(webrtc.SessionDescription{Type: webrtc.SDPTypeAnswer, SDP: sdp}); err != nil {
				cancel(fmt.Errorf("the answer of the monitor: %w", err))
				return
			}
			answered = true
			for _, candidate := range early {
				add(candidate)
			}
		},
		Candidate: func(candidate string) {
			if answered {
				add(candidate)
			} else {
				early = append(early, candidate)
			}
		},
		Disconnect: func() { cancel(errors.New("the monitor ended the session")) },
	}, s.Broker, s.TLSConfig)
	if err != nil {
		return err
	}
	defer signal.Close()

	// The monitor expects the audio section first.
	receive := webrtc.RTPTransceiverInit{Direction: webrtc.RTPTransceiverDirectionRecvonly}
	for _, kind := range []webrtc.RTPCodecType{webrtc.RTPCodecTypeAudio, webrtc.RTPCodecTypeVideo} {
		if _, err := peer.AddTransceiverFromKind(kind, receive); err != nil {
			return err
		}
	}
	offer, err := peer.CreateOffer(nil)
	if err != nil {
		return err
	}
	// Candidates are only gathered from SetLocalDescription on. They wait here
	// until the offer is on its way.
	candidates := make(chan string, 64)
	peer.OnICECandidate(func(candidate *webrtc.ICECandidate) {
		if candidate != nil {
			select {
			case candidates <- candidate.ToJSON().Candidate:
			default:
			}
		}
	})
	if err := peer.SetLocalDescription(offer); err != nil {
		return err
	}
	if err := signal.Offer(ctx, extensions.ReplaceAllString(offer.SDP, ""), streamType); err != nil {
		return err
	}

	timeout := time.NewTimer(connectTimeout)
	defer timeout.Stop()
	watchdog := time.NewTicker(time.Second)
	defer watchdog.Stop()
	lost := signal.Lost()
	for {
		select {
		case <-ctx.Done():
			return context.Cause(ctx)
		case candidate := <-candidates:
			if err := signal.Candidate(ctx, candidate); err != nil {
				return err
			}
		case <-timeout.C:
			return errors.New("the monitor did not connect: is it on, and online in the app?")
		case <-connected:
			connected = nil
			timeout.Stop()
			lastPicture.Store(time.Now().UnixNano())
			log.Info("connected to the monitor", "path", path(peer), "after", time.Since(started).Round(10*time.Millisecond))
			if err := signal.RequestHD(ctx); err != nil {
				log.Debug("cannot ask for the full resolution", "error", err)
			}
			s.RequestKeyframe()
		case <-lost:
			// The media does not need the broker.
			lost = nil
			if connected != nil {
				return errors.New("the connection to the MQTT broker broke")
			}
		case <-watchdog.C:
			if connected == nil && time.Since(time.Unix(0, lastPicture.Load())) > mediaTimeout {
				return errors.New("the monitor stopped sending video")
			}
		}
	}
}

func (s *Source) readVideo(peer *webrtc.PeerConnection, track *webrtc.TrackRemote, log *slog.Logger, lastPicture *atomic.Int64) {
	var asked time.Time
	unanswered := 0
	picture := time.Now()
	keyframe := picture
	stats := &s.Media.stats
	*stats = newStats(picture, s.Media.videoClock)
	defer func() { stats.report(log, time.Now(), s.Media.videoClock) }()
	for {
		packet, _, err := track.ReadRTP()
		if err != nil {
			return // the session ended
		}
		now := time.Now()
		out := s.Media.Video(packet, now)
		if out.Picture {
			picture = now
			lastPicture.Store(now.UnixNano())
		}
		if out.Keyframe {
			keyframe, unanswered = now, 0
			s.wanted.Store(false)
		}
		if out.Lost || now.Sub(picture) > pictureTimeout || s.KeyframeInterval > 0 && now.Sub(keyframe) > s.KeyframeInterval {
			s.wanted.Store(true)
		}
		wait := keyframeRetry
		if unanswered >= keyframeAttempts {
			wait = keyframePatience
		}
		if s.wanted.Load() && now.Sub(asked) > wait {
			asked = now
			unanswered++
			stats.requests++
			if err := peer.WriteRTCP([]rtcp.Packet{&rtcp.PictureLossIndication{MediaSSRC: uint32(track.SSRC())}}); err != nil {
				log.Debug("cannot ask for a keyframe", "error", err)
			}
		}
		if now.Sub(stats.since) > reportInterval {
			stats.report(log, now, s.Media.videoClock)
		}
	}
}

func (s *Source) readAudio(track *webrtc.TrackRemote) {
	alaw := track.Codec().MimeType == webrtc.MimeTypePCMA
	for {
		packet, _, err := track.ReadRTP()
		if err != nil {
			return
		}
		s.Media.Audio(packet, alaw, time.Now())
	}
}

// path says whether the media stays on the network or takes a relay.
func path(peer *webrtc.PeerConnection) string {
	for _, transceiver := range peer.GetTransceivers() {
		if receiver := transceiver.Receiver(); receiver != nil && receiver.Transport() != nil {
			pair, err := receiver.Transport().ICETransport().GetSelectedCandidatePair()
			if err != nil || pair == nil {
				continue
			}
			if pair.Local.Typ == webrtc.ICECandidateTypeRelay || pair.Remote.Typ == webrtc.ICECandidateTypeRelay {
				return "relay"
			}
			return "direct"
		}
	}
	return "unknown"
}
