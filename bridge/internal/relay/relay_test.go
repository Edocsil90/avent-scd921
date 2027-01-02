package relay

import (
	"bufio"
	_ "embed"
	"encoding/base64"
	"net"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/bluenviron/gortsplib/v5"
	"github.com/bluenviron/gortsplib/v5/pkg/base"
	"github.com/bluenviron/gortsplib/v5/pkg/description"
	"github.com/bluenviron/gortsplib/v5/pkg/format"
	"github.com/pion/rtp"

	"aventbridge/internal/fake"
	"aventbridge/internal/source"
	"aventbridge/internal/state"
)

//go:embed testdata/video.h264
var video []byte

const password = "p/ss"

func start(t *testing.T, idle time.Duration, adjust ...func(*source.Source)) (*fake.World, *Server) {
	t.Helper()
	retryDelays = []time.Duration{50 * time.Millisecond}
	world, err := fake.New(video)
	if err != nil {
		t.Fatal(err)
	}
	probe, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	address := probe.Addr().String()
	probe.Close()
	server := &Server{Address: address, Idle: idle, NewRunner: func(device state.Device, media *source.Media) Runner {
		result := &source.Source{
			Device: device, Media: media, Client: world.Client(), Broker: world.Broker, TLSConfig: world.TLS, Loopback: true,
		}
		for _, change := range adjust {
			change(result)
		}
		return result
	}}
	if err := server.Start(); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		server.Close()
		world.Close()
		if problem := world.Problem.Load(); problem != nil {
			t.Error(*problem)
		}
	})
	server.Update([]state.Device{world.Device(password)})
	return world, server
}

type viewer struct {
	client    *gortsplib.Client
	keyframes atomic.Int32
	audio     atomic.Int32
	session   *description.Session

	mu       sync.Mutex
	number   *uint16
	disorder bool
}

func watch(t *testing.T, address string) (*viewer, error) {
	t.Helper()
	url, err := base.ParseURL(address)
	if err != nil {
		t.Fatal(err)
	}
	protocol := gortsplib.ProtocolTCP
	v := &viewer{client: &gortsplib.Client{Scheme: url.Scheme, Host: url.Host, Protocol: &protocol}}
	if err := v.client.Start(); err != nil {
		return nil, err
	}
	t.Cleanup(v.client.Close)
	v.session, _, err = v.client.Describe(url)
	if err != nil {
		return nil, err
	}
	var h264 *format.H264
	medi := v.session.FindFormat(&h264)
	var g711 *format.G711
	sound := v.session.FindFormat(&g711)
	if medi == nil || sound == nil || !g711.MULaw || g711.SampleRate != 8000 {
		t.Fatal("the stream needs H.264 and PCMU at 8 kHz")
	}
	if err := v.client.SetupAll(v.session.BaseURL, v.session.Medias); err != nil {
		return nil, err
	}
	decoder, err := h264.CreateDecoder()
	if err != nil {
		t.Fatal(err)
	}
	v.client.OnPacketRTP(medi, h264, func(packet *rtp.Packet) {
		v.mu.Lock()
		if v.number != nil && packet.SequenceNumber != *v.number+1 {
			v.disorder = true
		}
		number := packet.SequenceNumber
		v.number = &number
		v.mu.Unlock()
		unit, _, err := decoder.Decode2(packet)
		if err != nil {
			return
		}
		seen := map[byte]bool{}
		for _, nalu := range unit {
			seen[nalu[0]&0x1F] = true
		}
		if seen[5] && seen[7] && seen[8] {
			v.keyframes.Add(1)
		}
	})
	v.client.OnPacketRTP(sound, g711, func(*rtp.Packet) { v.audio.Add(1) })
	_, err = v.client.Play(nil)
	return v, err
}

func eventually(t *testing.T, what string, condition func() bool) {
	t.Helper()
	for deadline := time.Now().Add(15 * time.Second); time.Now().Before(deadline); time.Sleep(10 * time.Millisecond) {
		if condition() {
			return
		}
	}
	t.Fatal("never happened: " + what)
}

func TestStream(t *testing.T) {
	world, server := start(t, 300*time.Millisecond)
	time.Sleep(100 * time.Millisecond)
	if world.Offers.Load() != 0 {
		t.Fatal("the camera ran without a viewer")
	}

	first, err := watch(t, world.URL(server.Address, password))
	if err != nil {
		t.Fatal(err)
	}
	eventually(t, "video and sound", func() bool { return first.keyframes.Load() > 0 && first.audio.Load() > 10 })
	eventually(t, "a keyframe request", func() bool { return world.Keyframes.Load() > 0 })
	if !world.HD.Load() {
		t.Error("the bridge did not ask for the full resolution")
	}

	// A second viewer shares the session and learns the parameter sets at once.
	second, err := watch(t, world.URL(server.Address, password))
	if err != nil {
		t.Fatal(err)
	}
	var h264 *format.H264
	second.session.FindFormat(&h264)
	if h264.SPS == nil || h264.PPS == nil {
		t.Error("the description lacks the parameter sets")
	}
	eventually(t, "video for the second viewer", func() bool { return second.keyframes.Load() > 0 })
	if world.Offers.Load() != 1 {
		t.Errorf("%d sessions for two viewers", world.Offers.Load())
	}

	// The monitor drops out. The viewers stay, and get a stream without a seam.
	before := first.keyframes.Load()
	world.CutVideo()
	eventually(t, "video after a reconnection", func() bool {
		return world.Offers.Load() == 2 && first.keyframes.Load() > before
	})
	if first.disorder {
		t.Error("the numbering of the packets has gaps")
	}

	first.client.Close()
	second.client.Close()
	eventually(t, "the end of the session", func() bool { return world.Ended.Load() > 0 })

	third, err := watch(t, world.URL(server.Address, password))
	if err != nil {
		t.Fatal(err)
	}
	eventually(t, "video after a rest", func() bool { return third.keyframes.Load() > 0 })
}

// A program such as go2rtc shows one RTSP connection on many screens, and does
// not pass on that a new one waits for a keyframe.
func TestRegularKeyframes(t *testing.T) {
	world, server := start(t, time.Second, func(s *source.Source) { s.KeyframeInterval = 500 * time.Millisecond })
	world.Sparse.Store(true)
	viewer, err := watch(t, world.URL(server.Address, password))
	if err != nil {
		t.Fatal(err)
	}
	eventually(t, "regular keyframes", func() bool { return viewer.keyframes.Load() > 4 })
}

func TestKeyframeUntilItComes(t *testing.T) {
	world, server := start(t, time.Second)
	world.Sparse.Store(true)
	first, err := watch(t, world.URL(server.Address, password))
	if err != nil {
		t.Fatal(err)
	}
	eventually(t, "video", func() bool { return first.keyframes.Load() > 0 })
	time.Sleep(1500 * time.Millisecond) // the requests of the start are over

	world.Ignore.Store(3)
	count := world.Keyframes.Load()
	second, err := watch(t, world.URL(server.Address, password))
	if err != nil {
		t.Fatal(err)
	}
	eventually(t, "a keyframe after lost requests", func() bool { return second.keyframes.Load() > 0 })
	if asked := world.Keyframes.Load() - count; asked != 4 {
		t.Errorf("%d requests, want 4", asked)
	}
	time.Sleep(1500 * time.Millisecond)
	if asked := world.Keyframes.Load() - count; asked != 4 {
		t.Error("the bridge kept asking after the keyframe")
	}
}

func TestPacketsWithoutPictures(t *testing.T) {
	world, server := start(t, time.Second)
	viewer, err := watch(t, world.URL(server.Address, password))
	if err != nil {
		t.Fatal(err)
	}
	eventually(t, "video", func() bool { return viewer.keyframes.Load() > 0 })
	world.Blank.Store(true)
	eventually(t, "a new session", func() bool { return world.Offers.Load() == 2 })
	world.Blank.Store(false)
	count := viewer.keyframes.Load()
	eventually(t, "video again", func() bool { return viewer.keyframes.Load() > count })
}

func TestNewViewerDoesNotWait(t *testing.T) {
	world, server := start(t, time.Minute)
	retryDelays = []time.Duration{50 * time.Millisecond, time.Hour}
	world.Refuse.Store(true)
	if _, err := watch(t, world.URL(server.Address, password)); err != nil {
		t.Fatal(err)
	}
	time.Sleep(500 * time.Millisecond) // two attempts failed, the next is far off
	world.Refuse.Store(false)
	viewer, err := watch(t, world.URL(server.Address, password))
	if err != nil {
		t.Fatal(err)
	}
	eventually(t, "video for the new viewer", func() bool { return viewer.keyframes.Load() > 0 })
}

func TestAccess(t *testing.T) {
	world, server := start(t, time.Second)
	for address, want := range map[string]string{
		world.URL(server.Address, ""):       "401",
		world.URL(server.Address, "wrong"):  "401",
		world.URL(server.Address, "") + "x": "404",
	} {
		if _, err := watch(t, address); err == nil || !strings.Contains(err.Error(), want) && !strings.Contains(err.Error(), "auth") {
			t.Errorf("%s: %v", address, err)
		}
	}
	if world.Offers.Load() != 0 {
		t.Error("a refused client woke the camera")
	}
	server.Update([]state.Device{world.Device("")})
	if _, err := watch(t, world.URL(server.Address, "")); err != nil {
		t.Errorf("without a password: %v", err)
	}
}

// The password must never cross the network in a form that can be read back.
func TestOnlyDigest(t *testing.T) {
	world, server := start(t, time.Second)
	address, err := base.ParseURL(world.URL(server.Address, password))
	if err != nil {
		t.Fatal(err)
	}
	user := address.User.Username()
	address.User = nil
	conn, err := net.Dial("tcp", server.Address)
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	conn.SetDeadline(time.Now().Add(5 * time.Second))
	reader := bufio.NewReader(conn)
	describe := func(header base.Header) base.Response {
		request, err := base.Request{Method: base.Describe, URL: address, Header: header}.Marshal()
		if err != nil {
			t.Fatal(err)
		}
		if _, err := conn.Write(request); err != nil {
			t.Fatal(err)
		}
		var response base.Response
		if err := response.Unmarshal(reader); err != nil {
			t.Fatal(err)
		}
		return response
	}
	response := describe(base.Header{"CSeq": {"1"}})
	offered := response.Header["WWW-Authenticate"]
	if response.StatusCode != base.StatusUnauthorized || len(offered) != 1 || !strings.HasPrefix(offered[0], "Digest ") {
		t.Errorf("status %d, offered %q", response.StatusCode, offered)
	}
	login := base64.StdEncoding.EncodeToString([]byte(user + ":" + password))
	response = describe(base.Header{"CSeq": {"2"}, "Authorization": {"Basic " + login}})
	if response.StatusCode != base.StatusUnauthorized {
		t.Errorf("the right password over Basic got status %d", response.StatusCode)
	}
	if world.Offers.Load() != 0 {
		t.Error("a refused client woke the camera")
	}
}

func TestNewSession(t *testing.T) {
	world, server := start(t, time.Second)
	world.Expired.Store(true)
	viewer, err := watch(t, world.URL(server.Address, password))
	if err != nil {
		t.Fatal(err)
	}
	time.Sleep(200 * time.Millisecond)
	if world.Offers.Load() != 0 || viewer.keyframes.Load() != 0 {
		t.Fatal("the cloud accepted an expired session")
	}
	// The integration signs in again. The stream restarts for the next client.
	world.Expired.Store(false)
	device := world.Device(password)
	device.Cloud.Ecode = "new"
	server.Update([]state.Device{device})
	if err := viewer.client.Wait(); err == nil {
		t.Error("the viewer of the old session was not disconnected")
	}
	viewer, err = watch(t, world.URL(server.Address, password))
	if err != nil {
		t.Fatal(err)
	}
	eventually(t, "video with the new session", func() bool { return viewer.keyframes.Load() > 0 })

	// The same content changes nothing, and an empty file ends everything.
	server.Update([]state.Device{device})
	count := viewer.keyframes.Load()
	eventually(t, "more video", func() bool { return viewer.keyframes.Load() > count })
	server.Update(nil)
	if _, err := watch(t, world.URL(server.Address, password)); err == nil {
		t.Error("a removed monitor still streams")
	}
}
