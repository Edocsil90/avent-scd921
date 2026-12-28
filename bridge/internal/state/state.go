// Package state reads the file in which the Home Assistant integration keeps
// what the bridge needs, and reports when it changes.
package state

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"log/slog"
	"os"
	"path/filepath"
	"regexp"
	"time"

	"github.com/fsnotify/fsnotify"
)

// Version is the version of the file this bridge understands.
const Version = 1

// Device is one monitor. Everything in Cloud but the hosts is a secret, and so
// is the password: never log a Device.
type Device struct {
	ID    string `json:"device_id"`
	Name  string `json:"name"`
	RTSP  RTSP   `json:"rtsp"`
	Cloud Cloud  `json:"cloud"`
}

// RTSP holds the login of the stream. Without a password the stream is open.
type RTSP struct {
	Username string `json:"username"`
	Password string `json:"password"`
}

// Cloud is a session of the mobile application.
type Cloud struct {
	APIHost         string `json:"api_host"`
	MQTTHost        string `json:"mqtt_host"`
	AppKey          string `json:"app_key"`
	ChKey           string `json:"ch_key"`
	SigningKey      string `json:"signing_key"`
	PhoneID         string `json:"phone_id"`
	UID             string `json:"uid"`
	SID             string `json:"sid"`
	Ecode           string `json:"ecode"`
	PartnerIdentity string `json:"partner_identity"`
}

// The id becomes a path of the RTSP server.
var validID = regexp.MustCompile(`^[A-Za-z0-9_-]+$`)

// Parse reads the content of the file.
func Parse(data []byte) ([]Device, error) {
	var file struct {
		Version int      `json:"version"`
		Devices []Device `json:"devices"`
	}
	if err := json.Unmarshal(data, &file); err != nil {
		// The error of the decoder can quote the file, so it stays out.
		return nil, errors.New("the state file is not valid JSON")
	}
	if file.Version != Version {
		return nil, fmt.Errorf("the state file has version %d, this bridge reads %d: update both", file.Version, Version)
	}
	for _, device := range file.Devices {
		if !validID.MatchString(device.ID) {
			return nil, errors.New("the state file names a device with an invalid id")
		}
		if device.Cloud.SID == "" || device.Cloud.APIHost == "" || device.Cloud.SigningKey == "" {
			return nil, fmt.Errorf("the state file has no cloud session for %s", device.ID)
		}
	}
	return file.Devices, nil
}

// Watcher follows the file.
type Watcher struct {
	Path string
	// Poll is how often to look at the file besides the notifications, which do
	// not cross network shares. Default: 15 seconds.
	Poll time.Duration
	// OnChange receives the monitors at the start and after every change.
	OnChange func([]Device)

	last    []byte
	started bool
	failure string
}

// settle is how long to wait after a notification, for one write causes several.
const settle = 200 * time.Millisecond

// Run follows the file until the context ends.
func (w *Watcher) Run(ctx context.Context) {
	if w.Poll == 0 {
		w.Poll = 15 * time.Second
	}
	// The integration replaces the file, which ends a watch on the file itself.
	// So the watch is on its folder.
	var events chan fsnotify.Event
	if watcher, err := fsnotify.NewWatcher(); err == nil {
		defer watcher.Close()
		if err := watcher.Add(filepath.Dir(w.Path)); err != nil {
			slog.Warn("no notifications for the state file, polling only", "error", err)
		} else {
			events = watcher.Events
			go func() {
				for err := range watcher.Errors {
					slog.Debug("file notifications", "error", err)
				}
			}()
		}
	}

	w.check()
	poll := time.NewTicker(w.Poll)
	defer poll.Stop()
	var wait <-chan time.Time
	for {
		select {
		case <-ctx.Done():
			return
		case event := <-events:
			if filepath.Base(event.Name) == filepath.Base(w.Path) {
				wait = time.After(settle)
			}
		case <-wait:
			wait = nil
			w.check()
		case <-poll.C:
			w.check()
		}
	}
}

// check reads the file and reports a change. A file that cannot be read keeps
// the monitors as they were.
func (w *Watcher) check() {
	data, err := os.ReadFile(w.Path)
	if errors.Is(err, fs.ErrNotExist) {
		data, err = nil, nil
	}
	if err != nil {
		w.warn(err.Error())
		return
	}
	if w.started && bytes.Equal(data, w.last) {
		return
	}
	var devices []Device
	if len(data) > 0 {
		if devices, err = Parse(data); err != nil {
			w.warn(err.Error())
			return
		}
	} else if !w.started {
		slog.Info("waiting for the integration to write the state file", "path", w.Path)
	}
	w.last, w.started, w.failure = data, true, ""
	w.OnChange(devices)
}

func (w *Watcher) warn(reason string) {
	if reason != w.failure {
		w.failure = reason
		slog.Error("cannot use the state file", "reason", reason)
	}
}
