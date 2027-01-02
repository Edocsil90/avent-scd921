// The bridge republishes the camera of a Philips Avent SCD921 as RTSP.
package main

import (
	"context"
	"encoding/json"
	"fmt"
	"log/slog"
	"net"
	"os"
	"os/signal"
	"syscall"
	"time"

	"aventbridge/internal/relay"
	"aventbridge/internal/source"
	"aventbridge/internal/state"
)

// version is set by the build.
var version = "dev"

func setting(name, fallback string) string {
	if value := os.Getenv(name); value != "" {
		return value
	}
	return fallback
}

// applyOptions takes over the options of the Home Assistant app, which the
// Supervisor writes to a file. The bridge runs without that file elsewhere.
func applyOptions(path string) error {
	if path == "" {
		return nil
	}
	data, err := os.ReadFile(path)
	if err != nil {
		return err
	}
	var options struct {
		LogLevel         string `json:"log_level"`
		IdleTimeout      *int   `json:"idle_timeout"`
		KeyframeInterval *int   `json:"keyframe_interval"`
	}
	if err := json.Unmarshal(data, &options); err != nil {
		return fmt.Errorf("the options of the app: %w", err)
	}
	if options.LogLevel != "" {
		if err := os.Setenv("AVENT_LOG_LEVEL", options.LogLevel); err != nil {
			return err
		}
	}
	for name, seconds := range map[string]*int{
		"AVENT_IDLE_TIMEOUT": options.IdleTimeout, "AVENT_KEYFRAME_INTERVAL": options.KeyframeInterval,
	} {
		if seconds != nil {
			if err := os.Setenv(name, fmt.Sprintf("%ds", *seconds)); err != nil {
				return err
			}
		}
	}
	return nil
}

func main() {
	address := setting("AVENT_RTSP_ADDRESS", "0.0.0.0:38554")
	if len(os.Args) > 1 {
		switch os.Args[1] {
		case "healthcheck":
			if err := healthcheck(address); err != nil {
				fmt.Fprintln(os.Stderr, err)
				os.Exit(1)
			}
			return
		case "version":
			fmt.Println(version)
			return
		}
		fmt.Fprintln(os.Stderr, "usage: avent-bridge [healthcheck|version]")
		os.Exit(2)
	}
	if err := run(address); err != nil {
		slog.Error("cannot start", "error", err)
		os.Exit(1)
	}
}

func run(address string) error {
	if err := applyOptions(os.Getenv("AVENT_OPTIONS_FILE")); err != nil {
		return err
	}
	var level slog.Level
	if err := level.UnmarshalText([]byte(setting("AVENT_LOG_LEVEL", "info"))); err != nil {
		return fmt.Errorf("AVENT_LOG_LEVEL: %w", err)
	}
	slog.SetDefault(slog.New(slog.NewTextHandler(os.Stdout, &slog.HandlerOptions{Level: level})))
	idle, err := time.ParseDuration(setting("AVENT_IDLE_TIMEOUT", "30s"))
	if err != nil {
		return fmt.Errorf("AVENT_IDLE_TIMEOUT: %w", err)
	}
	keyframes, err := time.ParseDuration(setting("AVENT_KEYFRAME_INTERVAL", "3s"))
	if err != nil {
		return fmt.Errorf("AVENT_KEYFRAME_INTERVAL: %w", err)
	}

	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	server := &relay.Server{
		Address: address,
		Idle:    idle,
		NewRunner: func(device state.Device, media *source.Media) relay.Runner {
			return &source.Source{Device: device, Media: media, KeyframeInterval: keyframes}
		},
	}
	if err := server.Start(); err != nil {
		return err
	}
	defer server.Close()
	slog.Info("listening", "version", version, "address", address)

	watcher := &state.Watcher{
		Path:     setting("AVENT_STATE_FILE", "/config/.avent_bridge_state.json"),
		OnChange: server.Update,
	}
	watcher.Run(ctx)
	slog.Info("stopping")
	return nil
}

// healthcheck asks the running bridge for its RTSP options. The image has no
// shell, so the bridge does it itself.
func healthcheck(address string) error {
	host, port, err := net.SplitHostPort(address)
	if err != nil {
		return err
	}
	if ip := net.ParseIP(host); host == "" || ip != nil && ip.IsUnspecified() {
		host = "127.0.0.1"
	}
	conn, err := net.DialTimeout("tcp", net.JoinHostPort(host, port), 3*time.Second)
	if err != nil {
		return err
	}
	defer conn.Close()
	_ = conn.SetDeadline(time.Now().Add(3 * time.Second))
	if _, err := fmt.Fprint(conn, "OPTIONS rtsp://localhost/ RTSP/1.0\r\nCSeq: 1\r\n\r\n"); err != nil {
		return err
	}
	answer := make([]byte, 8)
	if _, err := conn.Read(answer); err != nil {
		return err
	}
	if string(answer) != "RTSP/1.0" {
		return fmt.Errorf("unexpected answer %q", answer)
	}
	return nil
}
