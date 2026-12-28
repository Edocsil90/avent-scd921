package state

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

const valid = `{"version": 1, "devices": [{"device_id": "bf01", "name": "Nursery",
	"rtsp": {"username": "homeassistant", "password": "p"},
	"cloud": {"api_host": "a1.example", "signing_key": "k", "sid": "SID"}}]}`

func TestParse(t *testing.T) {
	devices, err := Parse([]byte(valid))
	if err != nil || len(devices) != 1 || devices[0].Name != "Nursery" || devices[0].Cloud.SID != "SID" {
		t.Fatal(devices, err)
	}
	for name, data := range map[string]string{
		"damaged":    valid[:60],
		"version":    strings.Replace(valid, `"version": 1`, `"version": 2`, 1),
		"path":       strings.Replace(valid, "bf01", "../x", 1),
		"no session": strings.Replace(valid, `"SID"`, `""`, 1),
	} {
		if _, err := Parse([]byte(data)); err == nil {
			t.Errorf("%s: accepted", name)
		} else if strings.Contains(err.Error(), "SID") {
			t.Errorf("%s: the error quotes the file: %v", name, err)
		}
	}
}

// replace writes the file the way the integration does.
func replace(t *testing.T, path, data string) {
	t.Helper()
	temporary := path + ".new"
	if err := os.WriteFile(temporary, []byte(data), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Rename(temporary, path); err != nil {
		t.Fatal(err)
	}
}

func TestWatcher(t *testing.T) {
	for name, poll := range map[string]time.Duration{"notifications": time.Hour, "polling": 20 * time.Millisecond} {
		t.Run(name, func(t *testing.T) {
			path := filepath.Join(t.TempDir(), ".avent_bridge_state.json")
			changes := make(chan int, 10)
			watcher := &Watcher{Path: path, Poll: poll, OnChange: func(d []Device) { changes <- len(d) }}
			ctx, cancel := context.WithCancel(context.Background())
			defer cancel()
			go watcher.Run(ctx)

			expect := func(want int) {
				t.Helper()
				select {
				case got := <-changes:
					if got != want {
						t.Fatalf("%d devices, want %d", got, want)
					}
				case <-time.After(3 * time.Second):
					t.Fatal("no change reported")
				}
			}
			expect(0) // the integration has not run yet
			replace(t, path, valid)
			expect(1)
			replace(t, path, valid)      // the same content is no change
			replace(t, path, "{damaged") // and damage keeps what was there
			select {
			case got := <-changes:
				t.Fatalf("change to %d devices", got)
			case <-time.After(400 * time.Millisecond):
			}
			if err := os.Remove(path); err != nil {
				t.Fatal(err)
			}
			expect(0)
		})
	}
}
