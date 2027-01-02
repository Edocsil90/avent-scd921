// Package fake stands in for the cloud, its MQTT broker and the monitor, so that
// the tests run the whole path from the signed request to the RTSP client.
package fake

import (
	"bufio"
	"bytes"
	"crypto/tls"
	"encoding/json"
	"fmt"
	"net"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"github.com/eclipse/paho.mqtt.golang/packets"
	"github.com/pion/rtcp"
	"github.com/pion/webrtc/v4"
	"github.com/pion/webrtc/v4/pkg/media"
	"github.com/pion/webrtc/v4/pkg/media/h264reader"

	"aventbridge/internal/state"
	"aventbridge/internal/tuya"
)

// World is a cloud with one monitor.
type World struct {
	Session  state.Cloud
	DeviceID string
	Broker   string
	TLS      *tls.Config

	// Expired makes the cloud refuse the session.
	Expired atomic.Bool
	// Refuse makes it answer with an error that may pass.
	Refuse atomic.Bool
	// Offers counts the sessions, Ended those the bridge closed properly.
	Offers, Ended atomic.Int32
	// Keyframes counts the requests for one.
	Keyframes atomic.Int32
	// Sparse makes the monitor send a keyframe at the start and on request only.
	// Ignore is how many requests get lost on the way.
	Sparse atomic.Bool
	Ignore atomic.Int32
	// Blank makes it send packets that hold no picture.
	Blank atomic.Bool
	// HD is set when the bridge asked for the full resolution.
	HD atomic.Bool
	// Problem is the first thing the bridge did wrong.
	Problem atomic.Pointer[string]

	video    []byte
	api      *httptest.Server
	listener net.Listener
	mu       sync.Mutex
	peer     *webrtc.PeerConnection
	asked    atomic.Bool
	client   net.Conn
}

// New starts a world whose monitor sends an H.264 file (Annex B) in a loop.
func New(video []byte) (*World, error) {
	w := &World{
		DeviceID: "bf0000000000000000ab",
		Session: state.Cloud{
			APIHost: "unused", MQTTHost: "unused", AppKey: "app", ChKey: "ch", SigningKey: "com.example_a_b_c",
			PhoneID: "phone", UID: "old", SID: "sid", Ecode: "ecode", PartnerIdentity: "partner",
		},
		video: video,
	}
	w.api = httptest.NewTLSServer(http.HandlerFunc(w.serveAPI))
	w.TLS = w.api.Client().Transport.(*http.Transport).TLSClientConfig
	listener, err := tls.Listen("tcp", "127.0.0.1:0", w.api.TLS)
	if err != nil {
		return nil, err
	}
	w.listener = listener
	w.Broker = "ssl://" + listener.Addr().String()
	go func() {
		for {
			conn, err := listener.Accept()
			if err != nil {
				return
			}
			go w.serveMQTT(conn)
		}
	}()
	return w, nil
}

// Client returns a client of this cloud.
func (w *World) Client() *tuya.Client {
	return &tuya.Client{Session: w.Session, HTTP: w.api.Client(), URL: w.api.URL}
}

// Close ends the world.
func (w *World) Close() {
	w.CutVideo()
	w.listener.Close()
	w.api.Close()
}

// CutVideo ends the WebRTC session from the side of the monitor.
func (w *World) CutVideo() {
	w.mu.Lock()
	defer w.mu.Unlock()
	if w.peer != nil {
		w.peer.Close()
		w.peer = nil
	}
}

// Hangup sends the message with which a monitor ends a session.
func (w *World) Hangup(sessionID string) { w.reply(sessionID, "disconnect", map[string]any{}) }

func (w *World) wrong(format string, args ...any) {
	text := fmt.Sprintf(format, args...)
	w.Problem.CompareAndSwap(nil, &text)
}

func (w *World) serveAPI(out http.ResponseWriter, request *http.Request) {
	_ = request.ParseForm()
	params := map[string]string{}
	for name := range request.PostForm {
		params[name] = request.PostForm.Get(name)
	}
	if params["sign"] != tuya.Sign(params, w.Session.SigningKey) {
		w.wrong("wrong signature for %s", params["a"])
	}
	if w.Expired.Load() {
		_, _ = fmt.Fprint(out, `{"success":false,"errorCode":"USER_SESSION_LOSS","errorMsg":"expired"}`)
		return
	}
	if w.Refuse.Load() {
		_, _ = fmt.Fprint(out, `{"success":false,"errorCode":"BUSY","errorMsg":"try later"}`)
		return
	}
	result := "true"
	switch params["a"] {
	case "smartlife.m.user.info.get":
		result = `{"id":"uid","domain":{"mobileMqttsUrl":"unused"}}`
	case "smartlife.m.rtc.config.get":
		result = `{"auth":"AUTH","motoId":"moto","p2pConfig":{"ices":[{"urls":"stun:127.0.0.1:9"}]},
			"skill":"{\"videos\":[{\"streamType\":2,\"codecType\":2,\"width\":1920,\"height\":1080}]}"}`
	case "smartlife.m.p2p.main.pre.link.get", "smartlife.m.rtc.session.init":
	default:
		w.wrong("unknown action %s", params["a"])
	}
	_, _ = fmt.Fprintf(out, `{"success":true,"result":%s}`, result)
}

// serveMQTT is as much of a broker as one client needs.
func (w *World) serveMQTT(conn net.Conn) {
	defer conn.Close()
	reader := bufio.NewReader(conn)
	for {
		packet, err := packets.ReadPacket(reader)
		if err != nil {
			return
		}
		switch packet := packet.(type) {
		case *packets.ConnectPacket:
			if !strings.HasPrefix(packet.Username, "partner_v1_app_ch_mb_sid") || len(packet.Password) != 16 {
				w.wrong("wrong MQTT login %s", packet.Username)
			}
			w.mu.Lock()
			w.client = conn
			w.mu.Unlock()
			w.write(conn, packets.NewControlPacket(packets.Connack))
		case *packets.SubscribePacket:
			if packet.Topics[0] != "/av/u/uid" {
				w.wrong("wrong topic %s", packet.Topics[0])
			}
			ack := packets.NewControlPacket(packets.Suback).(*packets.SubackPacket)
			ack.MessageID, ack.ReturnCodes = packet.MessageID, []byte{1}
			w.write(conn, ack)
		case *packets.PublishPacket:
			ack := packets.NewControlPacket(packets.Puback).(*packets.PubackPacket)
			ack.MessageID = packet.MessageID
			w.write(conn, ack)
			if packet.TopicName != "/av/moto/moto/u/"+w.DeviceID {
				w.wrong("wrong topic %s", packet.TopicName)
			}
			w.receive(packet.Payload)
		case *packets.PingreqPacket:
			w.write(conn, packets.NewControlPacket(packets.Pingresp))
		case *packets.DisconnectPacket:
			return
		}
	}
}

func (w *World) write(conn net.Conn, packet packets.ControlPacket) {
	var buffer bytes.Buffer
	_ = packet.Write(&buffer)
	_, _ = conn.Write(buffer.Bytes())
}

func (w *World) reply(sessionID, kind string, body map[string]any) {
	body["mode"] = "webrtc"
	payload, _ := json.Marshal(map[string]any{
		"protocol": 302,
		"data": map[string]any{
			"header": map[string]any{"type": kind, "from": w.DeviceID, "to": "uid", "sessionid": sessionID},
			"msg":    body,
		},
	})
	message := packets.NewControlPacket(packets.Publish).(*packets.PublishPacket)
	message.TopicName, message.Payload = "/av/u/uid", payload
	w.mu.Lock()
	conn := w.client
	w.mu.Unlock()
	w.write(conn, message)
}

func (w *World) receive(payload []byte) {
	var message struct {
		Protocol int `json:"protocol"`
		Data     struct {
			Header struct {
				Type    string `json:"type"`
				Session string `json:"sessionid"`
			} `json:"header"`
			Msg struct {
				SDP        string `json:"sdp"`
				Auth       string `json:"auth"`
				StreamType int    `json:"stream_type"`
				Candidate  string `json:"candidate"`
			} `json:"msg"`
		} `json:"data"`
	}
	if err := json.Unmarshal(payload, &message); err != nil {
		w.wrong("unreadable message: %v", err)
		return
	}
	body, session := message.Data.Msg, message.Data.Header.Session
	switch message.Data.Header.Type {
	case "offer":
		w.Offers.Add(1)
		if body.Auth != "AUTH" || body.StreamType != 2 || strings.Contains(body.SDP, "extmap") ||
			strings.Index(body.SDP, "m=audio") > strings.Index(body.SDP, "m=video") {
			w.wrong("the monitor would refuse this offer: %s", payload)
		}
		// A message of another session must not disturb this one.
		w.Hangup("another")
		if err := w.answer(session, body.SDP); err != nil {
			w.wrong("the monitor cannot answer: %v", err)
		}
	case "candidate":
		w.mu.Lock()
		peer := w.peer
		w.mu.Unlock()
		if peer != nil {
			_ = peer.AddICECandidate(webrtc.ICECandidateInit{Candidate: strings.TrimPrefix(body.Candidate, "a=")})
		}
	case "resolution":
		w.HD.Store(message.Protocol == 312)
	case "disconnect":
		w.Ended.Add(1)
		w.CutVideo()
	}
}

func (w *World) answer(session, offer string) error {
	setting := webrtc.SettingEngine{}
	setting.SetIncludeLoopbackCandidate(true)
	engine := &webrtc.MediaEngine{}
	if err := engine.RegisterDefaultCodecs(); err != nil {
		return err
	}
	peer, err := webrtc.NewAPI(webrtc.WithSettingEngine(setting), webrtc.WithMediaEngine(engine)).
		NewPeerConnection(webrtc.Configuration{})
	if err != nil {
		return err
	}
	w.mu.Lock()
	w.peer = peer
	w.mu.Unlock()
	video, _ := webrtc.NewTrackLocalStaticSample(webrtc.RTPCodecCapability{MimeType: webrtc.MimeTypeH264}, "v", "m")
	audio, _ := webrtc.NewTrackLocalStaticSample(webrtc.RTPCodecCapability{MimeType: webrtc.MimeTypePCMU}, "a", "m")
	sender, err := peer.AddTrack(video)
	if err != nil {
		return err
	}
	if _, err := peer.AddTrack(audio); err != nil {
		return err
	}
	go func() {
		for {
			reports, _, err := sender.ReadRTCP()
			if err != nil {
				return
			}
			for _, report := range reports {
				if _, ok := report.(*rtcp.PictureLossIndication); ok {
					w.Keyframes.Add(1)
					if w.Ignore.Add(-1) < 0 {
						w.asked.Store(true)
					}
				}
			}
		}
	}()
	// The candidates overtake the answer, as they can on the real broker.
	peer.OnICECandidate(func(candidate *webrtc.ICECandidate) {
		if candidate != nil {
			w.reply(session, "candidate", map[string]any{"candidate": "a=" + candidate.ToJSON().Candidate + "\r\n"})
		}
	})
	peer.OnConnectionStateChange(func(state webrtc.PeerConnectionState) {
		if state == webrtc.PeerConnectionStateConnected {
			go w.play(peer, video, audio)
		}
	})
	if err := peer.SetRemoteDescription(webrtc.SessionDescription{Type: webrtc.SDPTypeOffer, SDP: offer}); err != nil {
		return err
	}
	answer, err := peer.CreateAnswer(nil)
	if err != nil {
		return err
	}
	if err := peer.SetLocalDescription(answer); err != nil {
		return err
	}
	time.Sleep(50 * time.Millisecond)
	w.reply(session, "answer", map[string]any{"sdp": answer.SDP})
	return nil
}

func (w *World) play(peer *webrtc.PeerConnection, video, audio *webrtc.TrackLocalStaticSample) {
	const frame = 40 * time.Millisecond
	ticker := time.NewTicker(frame)
	defer ticker.Stop()
	sent := 0
	for {
		reader, err := h264reader.NewReader(bytes.NewReader(w.video))
		if err != nil {
			w.wrong("the test video: %v", err)
			return
		}
		for {
			nal, err := reader.NextNAL()
			if err != nil {
				break
			}
			keyframe := nal.UnitType == h264reader.NalUnitTypeCodedSliceIdr
			picture := keyframe || nal.UnitType == h264reader.NalUnitTypeCodedSliceNonIdr
			if w.Sparse.Load() {
				if w.asked.Swap(false) {
					sent = 0
					break // the file starts with a keyframe
				}
				if keyframe && sent > 0 {
					continue
				}
			}
			if picture && w.Blank.Load() {
				nal.Data = []byte{byte(h264reader.NalUnitTypeSEI), 0x80}
			}
			duration := time.Duration(0)
			if picture {
				duration = frame
			}
			if video.WriteSample(media.Sample{Data: nal.Data, Duration: duration}) != nil {
				return
			}
			if !picture {
				continue
			}
			sent++
			_ = audio.WriteSample(media.Sample{Data: bytes.Repeat([]byte{0xFF}, 320), Duration: frame})
			<-ticker.C
			if peer.ConnectionState() == webrtc.PeerConnectionStateClosed {
				return
			}
		}
	}
}

// Device describes the monitor the way the state file does.
func (w *World) Device(password string) state.Device {
	return state.Device{
		ID: w.DeviceID, Name: "Nursery", Cloud: w.Session,
		RTSP: state.RTSP{Username: "homeassistant", Password: password},
	}
}

// URL returns the address of the monitor on an RTSP server.
func (w *World) URL(address, password string) string {
	result := url.URL{Scheme: "rtsp", Host: address, Path: "/" + w.DeviceID}
	if password != "" {
		result.User = url.UserPassword("homeassistant", password)
	}
	return result.String()
}
