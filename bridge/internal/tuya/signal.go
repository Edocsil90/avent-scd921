package tuya

import (
	"context"
	"crypto/rand"
	"crypto/tls"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"sync"
	"time"

	mqtt "github.com/eclipse/paho.mqtt.golang"

	"aventbridge/internal/state"
)

const (
	protocolSignal  = 302
	protocolControl = 312
	mqttTimeout     = 10 * time.Second
)

type header struct {
	Type          string `json:"type"`
	From          string `json:"from"`
	To            string `json:"to"`
	SubDevID      string `json:"sub_dev_id"`
	SessionID     string `json:"sessionid"`
	MotoID        string `json:"moto_id"`
	TransactionID string `json:"tid"`
	Seq           int    `json:"seq"`
	Rtx           int    `json:"rtx"`
}

type envelope struct {
	Protocol int    `json:"protocol"`
	Pv       string `json:"pv"`
	T        int64  `json:"t"`
	Data     struct {
		Header  header          `json:"header"`
		Message json.RawMessage `json:"msg"`
	} `json:"data"`
}

// Handler receives what the monitor says in a session. The calls come one at a
// time and must not block.
type Handler struct {
	Answer     func(sdp string)
	Candidate  func(candidate string)
	Disconnect func()
}

// Signal is the MQTT side of one WebRTC session.
type Signal struct {
	client    mqtt.Client
	topic     string
	uid       string
	deviceID  string
	motoID    string
	auth      string
	ices      []ICEServer
	sessionID string

	closing sync.Once
	lost    chan struct{}
}

// credentials derives the MQTT login from the session, as the application does.
func credentials(session state.Cloud) (username, password, clientID string) {
	tail := md5Hex(md5Hex(session.AppKey) + session.Ecode)[16:]
	username = fmt.Sprintf("%s_v1_%s_%s_mb_%s%s", session.PartnerIdentity, session.AppKey, session.ChKey, session.SID, tail)
	password = md5Hex(md5Hex(session.SigningKey) + session.Ecode)[8:24]
	name, _, _ := strings.Cut(session.SigningKey, "_")
	clientID = fmt.Sprintf("%s_mb_%s_%s_DEFAULT", name, session.PhoneID, md5Hex(session.UID+"sdkfasodifca"))
	return username, password, clientID
}

// OpenSignal connects to the broker and listens for the monitor. The broker and
// the TLS configuration are for tests; empty means the broker of the account.
func OpenSignal(ctx context.Context, session state.Cloud, deviceID string, config *RTCConfig, handler Handler, broker string, tlsConfig *tls.Config) (*Signal, error) {
	id := make([]byte, 16)
	if _, err := rand.Read(id); err != nil {
		return nil, err
	}
	s := &Signal{
		topic:     fmt.Sprintf("/av/moto/%s/u/%s", config.MotoID, deviceID),
		uid:       session.UID,
		deviceID:  deviceID,
		motoID:    config.MotoID,
		auth:      config.Auth,
		ices:      config.P2P.ICEs,
		sessionID: hex.EncodeToString(id),
		lost:      make(chan struct{}),
	}
	if broker == "" {
		if session.MQTTHost == "" {
			return nil, errors.New("the state file names no MQTT host: sign in again in Home Assistant")
		}
		broker = "ssl://" + session.MQTTHost + ":8883"
	}
	if tlsConfig == nil {
		tlsConfig = &tls.Config{MinVersion: tls.VersionTLS12}
	}
	username, password, clientID := credentials(session)
	options := mqtt.NewClientOptions().
		AddBroker(broker).
		SetUsername(username).
		SetPassword(password).
		SetClientID(clientID).
		SetTLSConfig(tlsConfig).
		SetConnectTimeout(mqttTimeout).
		SetKeepAlive(60 * time.Second).
		SetAutoReconnect(false).
		SetConnectionLostHandler(func(mqtt.Client, error) { close(s.lost) })
	s.client = mqtt.NewClient(options)
	if err := wait(ctx, s.client.Connect()); err != nil {
		return nil, fmt.Errorf("MQTT connection: %w", err)
	}
	receive := func(_ mqtt.Client, message mqtt.Message) { s.receive(message.Payload(), handler) }
	if err := wait(ctx, s.client.Subscribe("/av/u/"+session.UID, 1, receive)); err != nil {
		s.client.Disconnect(0)
		return nil, fmt.Errorf("MQTT subscription: %w", err)
	}
	return s, nil
}

func wait(ctx context.Context, token mqtt.Token) error {
	timer := time.NewTimer(mqttTimeout)
	defer timer.Stop()
	select {
	case <-token.Done():
		return token.Error()
	case <-ctx.Done():
		return ctx.Err()
	case <-timer.C:
		return errors.New("no answer from the broker")
	}
}

func (s *Signal) receive(payload []byte, handler Handler) {
	var message envelope
	if json.Unmarshal(payload, &message) != nil || message.Data.Header.SessionID != s.sessionID {
		return // state changes of the account, or another session
	}
	var body struct {
		SDP       string `json:"sdp"`
		Candidate string `json:"candidate"`
	}
	_ = json.Unmarshal(message.Data.Message, &body)
	switch message.Data.Header.Type {
	case "answer":
		handler.Answer(body.SDP)
	case "candidate":
		// The monitor writes candidates as SDP lines.
		if candidate := strings.TrimPrefix(strings.TrimSpace(body.Candidate), "a="); candidate != "" {
			handler.Candidate(candidate)
		}
	case "disconnect":
		handler.Disconnect()
	}
}

func (s *Signal) send(ctx context.Context, protocol int, kind string, body any) error {
	raw, err := json.Marshal(body)
	if err != nil {
		return err
	}
	message := envelope{Protocol: protocol, Pv: "2.2", T: time.Now().UnixMilli()}
	message.Data.Header = header{Type: kind, From: s.uid, To: s.deviceID, SessionID: s.sessionID, MotoID: s.motoID}
	message.Data.Message = raw
	payload, err := json.Marshal(message)
	if err != nil {
		return err
	}
	if err := wait(ctx, s.client.Publish(s.topic, 1, false, payload)); err != nil {
		return fmt.Errorf("MQTT %s: %w", kind, err)
	}
	return nil
}

// The messages keep the order of the fields in the application, in case the
// parser of the monitor is particular about it.
type (
	replay struct {
		IsReplay int `json:"is_replay"`
	}
	offerMessage struct {
		Mode              string      `json:"mode"`
		SDP               string      `json:"sdp"`
		StreamType        int         `json:"stream_type"`
		Auth              string      `json:"auth"`
		Token             []ICEServer `json:"token"`
		Replay            replay      `json:"replay"`
		DataChannelEnable bool        `json:"datachannel_enable"`
	}
	candidateMessage struct {
		Mode      string `json:"mode"`
		Candidate string `json:"candidate"`
	}
	controlMessage struct {
		Mode  string `json:"mode"`
		Value int    `json:"cmdValue"`
	}
	disconnectMessage struct {
		Mode string `json:"mode"`
	}
)

const mode = "webrtc"

// Offer sends the offer.
func (s *Signal) Offer(ctx context.Context, sdp string, streamType int) error {
	return s.send(ctx, protocolSignal, "offer", offerMessage{
		Mode: mode, SDP: sdp, StreamType: streamType, Auth: s.auth, Token: s.ices,
	})
}

// Candidate sends one ICE candidate.
func (s *Signal) Candidate(ctx context.Context, candidate string) error {
	return s.send(ctx, protocolSignal, "candidate", candidateMessage{Mode: mode, Candidate: "a=" + candidate})
}

// RequestHD asks for the full resolution.
func (s *Signal) RequestHD(ctx context.Context) error {
	return s.send(ctx, protocolControl, "resolution", controlMessage{Mode: mode, Value: 0})
}

// Lost is closed when the connection to the broker breaks.
func (s *Signal) Lost() <-chan struct{} { return s.lost }

// Close tells the monitor that the session ended, so that it stops sending, and
// leaves the broker.
func (s *Signal) Close() {
	s.closing.Do(func() {
		ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
		defer cancel()
		if s.client.IsConnected() {
			_ = s.send(ctx, protocolSignal, "disconnect", disconnectMessage{Mode: mode})
		}
		s.client.Disconnect(100)
	})
}
