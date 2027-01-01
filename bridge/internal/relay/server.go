package relay

import (
	"errors"
	"log/slog"
	"net"
	"reflect"
	"strings"
	"sync"
	"time"

	"github.com/bluenviron/gortsplib/v5"
	"github.com/bluenviron/gortsplib/v5/pkg/auth"
	"github.com/bluenviron/gortsplib/v5/pkg/base"
	"github.com/bluenviron/gortsplib/v5/pkg/liberrors"

	"aventbridge/internal/state"
)

// Server serves rtsp://<address>/<device id>, over TCP only: ffmpeg, and with it
// Home Assistant, falls back to it, and one port is all a firewall has to know.
type Server struct {
	// Address to listen on, for example "0.0.0.0:38554".
	Address string
	// Idle is how long a stream runs on without viewers.
	Idle time.Duration
	// NewRunner creates the sources.
	NewRunner NewRunner

	rtsp     *gortsplib.Server
	mu       sync.RWMutex
	monitors map[string]*monitor
}

// Start opens the port.
func (s *Server) Start() error {
	s.monitors = map[string]*monitor{}
	s.rtsp = &gortsplib.Server{
		Handler:     s,
		RTSPAddress: s.Address,
		// A keyframe at full resolution takes some 200 packets at once.
		WriteQueueSize: 1024,
		// Not Basic, which the library also offers by default: it sends the
		// password almost in the clear. Not SHA-256, which ffmpeg cannot do.
		AuthMethods: []auth.Method{auth.MethodDigestMD5},
	}
	return s.rtsp.Start()
}

// Close ends all streams.
func (s *Server) Close() {
	s.Update(nil)
	s.rtsp.Close()
}

// Update takes the monitors of the state file. Those that did not change keep
// their viewers.
func (s *Server) Update(devices []state.Device) {
	wanted := map[string]state.Device{}
	for _, device := range devices {
		wanted[device.ID] = device
	}

	var ended []*monitor
	s.mu.Lock()
	for id, current := range s.monitors {
		if device, ok := wanted[id]; ok && reflect.DeepEqual(device, current.device) {
			delete(wanted, id)
			continue
		}
		delete(s.monitors, id)
		ended = append(ended, current)
	}
	s.mu.Unlock()
	for _, monitor := range ended {
		monitor.close()
	}

	for id, device := range wanted {
		monitor, err := newMonitor(s.rtsp, device, s.Idle, s.NewRunner)
		if err != nil {
			slog.Error("cannot serve a monitor", "device", device.Name, "error", err)
			continue
		}
		if device.RTSP.Password == "" && !loopback(s.Address) {
			slog.Warn("this stream has no password, anyone on the network can watch it", "device", device.Name)
		}
		s.mu.Lock()
		s.monitors[id] = monitor
		s.mu.Unlock()
		slog.Info("serving a monitor", "device", device.Name, "url", "rtsp://"+s.Address+"/"+id)
	}
}

func loopback(address string) bool {
	host, _, err := net.SplitHostPort(address)
	if err != nil {
		return false
	}
	ip := net.ParseIP(host)
	return host == "localhost" || ip != nil && ip.IsLoopback()
}

var errNotFound = errors.New("no such stream")

// find returns the monitor of a request after checking its login.
func (s *Server) find(conn *gortsplib.ServerConn, request *base.Request, path string) (*monitor, *base.Response, error) {
	s.mu.RLock()
	monitor := s.monitors[strings.Trim(path, "/")]
	s.mu.RUnlock()
	if monitor == nil {
		return nil, &base.Response{StatusCode: base.StatusNotFound}, errNotFound
	}
	login := monitor.device.RTSP
	if login.Password != "" && !conn.VerifyCredentials(request, login.Username, login.Password) {
		return nil, &base.Response{StatusCode: base.StatusUnauthorized}, liberrors.ErrServerAuth{}
	}
	return monitor, nil, nil
}

// OnDescribe implements gortsplib.ServerHandlerOnDescribe. It answers before the
// monitor is connected, because clients give up on a DESCRIBE long before they
// give up on a stream.
func (s *Server) OnDescribe(ctx *gortsplib.ServerHandlerOnDescribeCtx) (*base.Response, *gortsplib.ServerStream, error) {
	monitor, response, err := s.find(ctx.Conn, ctx.Request, ctx.Path)
	if err != nil {
		return response, nil, err
	}
	monitor.wake()
	return &base.Response{StatusCode: base.StatusOK}, monitor.stream, nil
}

// OnSetup implements gortsplib.ServerHandlerOnSetup.
func (s *Server) OnSetup(ctx *gortsplib.ServerHandlerOnSetupCtx) (*base.Response, *gortsplib.ServerStream, error) {
	monitor, response, err := s.find(ctx.Conn, ctx.Request, ctx.Path)
	if err != nil {
		return response, nil, err
	}
	ctx.Session.SetUserData(monitor)
	return &base.Response{StatusCode: base.StatusOK}, monitor.stream, nil
}

// OnPlay implements gortsplib.ServerHandlerOnPlay.
func (s *Server) OnPlay(ctx *gortsplib.ServerHandlerOnPlayCtx) (*base.Response, error) {
	if monitor, ok := ctx.Session.UserData().(*monitor); ok {
		monitor.play(ctx.Session)
	}
	return &base.Response{StatusCode: base.StatusOK}, nil
}

// OnSessionClose implements gortsplib.ServerHandlerOnSessionClose.
func (s *Server) OnSessionClose(ctx *gortsplib.ServerHandlerOnSessionCloseCtx) {
	if monitor, ok := ctx.Session.UserData().(*monitor); ok {
		monitor.leave(ctx.Session)
	}
}
