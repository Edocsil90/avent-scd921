// Package tuya talks to the cloud: the signed HTTP API of the mobile application
// and the MQTT broker that carries the WebRTC signalling.
package tuya

import (
	"context"
	"crypto/hmac"
	"crypto/md5"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"net/url"
	"slices"
	"strconv"
	"strings"
	"time"

	"github.com/google/uuid"

	"aventbridge/internal/state"
)

const (
	appVersion = "1.8.0"
	sdkVersion = "6.7.0"
)

// ErrSession means that the cloud no longer accepts the session. Only the
// integration can get a new one.
var ErrSession = errors.New("the cloud session expired")

var signedParams = []string{
	"a", "appVersion", "chKey", "clientId", "deviceId", "et", "h5Token", "isH5", "lang", "lat",
	"lon", "n4h5", "os", "postData", "requestId", "sid", "sp", "time", "ttid", "v",
}

// Client calls the API with the session of one account.
type Client struct {
	Session state.Cloud
	// HTTP and URL are for tests.
	HTTP *http.Client
	URL  string
}

func md5Hex(text string) string {
	sum := md5.Sum([]byte(text))
	return hex.EncodeToString(sum[:])
}

// Sign returns the HMAC-SHA256 signature of a request.
func Sign(params map[string]string, key string) string {
	var parts []string
	for _, name := range signedParams { // sorted already
		value := params[name]
		if value == "" {
			continue
		}
		if name == "postData" {
			sum := md5Hex(value)
			value = sum[8:16] + sum[0:8] + sum[24:32] + sum[16:24]
		}
		parts = append(parts, name+"="+value)
	}
	mac := hmac.New(sha256.New, []byte(key))
	mac.Write([]byte(strings.Join(parts, "||")))
	return hex.EncodeToString(mac.Sum(nil))
}

// Call runs an action and decodes its result into out, unless out is nil.
func (c *Client) Call(ctx context.Context, action string, data, out any) error {
	params := map[string]string{
		"a":                 action,
		"v":                 "1.0",
		"time":              strconv.FormatInt(time.Now().Unix(), 10),
		"appVersion":        appVersion,
		"channel":           "oem",
		"chKey":             c.Session.ChKey,
		"clientId":          c.Session.AppKey,
		"deviceCoreVersion": sdkVersion,
		"deviceId":          c.Session.PhoneID,
		"et":                "0.0.1",
		"lang":              "en_US",
		"nd":                "1",
		"os":                "Android",
		"osSystem":          "14",
		"platform":          "home_assistant",
		"requestId":         uuid.NewString(),
		"sdkVersion":        sdkVersion,
		"sid":               c.Session.SID,
		"ttid":              "sdk_international@" + c.Session.AppKey,
	}
	if data != nil {
		body, err := json.Marshal(data)
		if err != nil {
			return err
		}
		params["postData"] = string(body)
	}
	params["sign"] = Sign(params, c.Session.SigningKey)
	form := url.Values{}
	for name, value := range params {
		form.Set(name, value)
	}

	ctx, cancel := context.WithTimeout(ctx, 15*time.Second)
	defer cancel()
	address := c.URL
	if address == "" {
		address = "https://" + c.Session.APIHost + "/api.json"
	}
	request, err := http.NewRequestWithContext(ctx, http.MethodPost, address, strings.NewReader(form.Encode()))
	if err != nil {
		return err
	}
	request.Header.Set("Content-Type", "application/x-www-form-urlencoded")
	request.Header.Set("User-Agent", "Thing-UA=APP/Android/"+appVersion+"/SDK/"+sdkVersion)
	client := c.HTTP
	if client == nil {
		client = http.DefaultClient
	}
	response, err := client.Do(request)
	if err != nil {
		return fmt.Errorf("%s: %w", action, err)
	}
	defer response.Body.Close()

	var answer struct {
		Success   bool            `json:"success"`
		Result    json.RawMessage `json:"result"`
		ErrorCode string          `json:"errorCode"`
		ErrorMsg  string          `json:"errorMsg"`
	}
	if err := json.NewDecoder(io.LimitReader(response.Body, 4<<20)).Decode(&answer); err != nil {
		return fmt.Errorf("%s: HTTP %d without JSON", action, response.StatusCode)
	}
	if !answer.Success {
		if strings.Contains(answer.ErrorCode, "SESSION") || strings.Contains(answer.ErrorCode, "SID_INVALID") {
			return ErrSession
		}
		return fmt.Errorf("%s: %s (%s)", action, answer.ErrorCode, answer.ErrorMsg)
	}
	if out == nil {
		return nil
	}
	if err := json.Unmarshal(answer.Result, out); err != nil {
		return fmt.Errorf("%s: unexpected result", action)
	}
	return nil
}

// ICEServer is a STUN or TURN server. The offer hands the list to the monitor
// as it came, so the fields keep their form.
type ICEServer struct {
	URLs       string `json:"urls"`
	Credential string `json:"credential,omitempty"`
	Username   string `json:"username,omitempty"`
	TTL        int    `json:"ttl,omitempty"`
}

// RTCConfig is what the cloud says about a WebRTC session.
type RTCConfig struct {
	Auth   string `json:"auth"`
	MotoID string `json:"motoId"`
	Skill  string `json:"skill"`
	P2P    struct {
		ICEs []ICEServer `json:"ices"`
	} `json:"p2pConfig"`
}

type videoSkill struct {
	StreamType int `json:"streamType"`
	Codec      int `json:"codecType"` // 2: H.264, 4: H.265
	Width      int `json:"width"`
	Height     int `json:"height"`
}

// StreamType returns the number of the stream with the most pixels.
func (c *RTCConfig) StreamType() (int, error) {
	var skill struct {
		Videos []videoSkill `json:"videos"`
	}
	// Without a description, 1 is what the monitors take for the main stream.
	if c.Skill == "" || json.Unmarshal([]byte(c.Skill), &skill) != nil || len(skill.Videos) == 0 {
		return 1, nil
	}
	best := slices.MaxFunc(skill.Videos, func(a, b videoSkill) int { return a.Width*a.Height - b.Width*b.Height })
	if best.Codec == 4 {
		return 0, errors.New("the monitor sends H.265, which an SCD921 does not: this bridge only carries H.264")
	}
	return best.StreamType, nil
}

// RTCConfig prepares a session with a monitor, in the order of the application.
func (c *Client) RTCConfig(ctx context.Context, deviceID string) (*RTCConfig, error) {
	id := map[string]string{"devId": deviceID}
	// The first and the last call only announce the session. The monitor
	// connects without them, so only an expired session counts.
	if err := c.Call(ctx, "smartlife.m.p2p.main.pre.link.get", id, nil); errors.Is(err, ErrSession) {
		return nil, err
	}
	var config RTCConfig
	if err := c.Call(ctx, "smartlife.m.rtc.config.get", id, &config); err != nil {
		return nil, err
	}
	if config.MotoID == "" || config.Auth == "" {
		return nil, errors.New("the cloud offers no WebRTC session for this monitor")
	}
	if err := c.Call(ctx, "smartlife.m.rtc.session.init", id, nil); errors.Is(err, ErrSession) {
		return nil, err
	}
	return &config, nil
}

// ResolveAccount asks the cloud for the user id and the MQTT host of the
// account. They decide where the monitor answers, and the cloud can move an
// account; if it does not say, the values of the state file stay.
func (c *Client) ResolveAccount(ctx context.Context) error {
	var user struct {
		ID     string `json:"id"`
		Domain struct {
			MQTT string `json:"mobileMqttsUrl"`
		} `json:"domain"`
	}
	if err := c.Call(ctx, "smartlife.m.user.info.get", nil, &user); err != nil {
		if errors.Is(err, ErrSession) {
			return err
		}
		slog.Debug("no account information", "error", err)
		return nil
	}
	if user.ID != "" {
		c.Session.UID = user.ID
	}
	if user.Domain.MQTT != "" {
		c.Session.MQTTHost = user.Domain.MQTT
	}
	return nil
}
