package main

import (
	"os"
	"path/filepath"
	"testing"
)

func TestApplyOptions(t *testing.T) {
	t.Setenv("AVENT_LOG_LEVEL", "info")
	path := filepath.Join(t.TempDir(), "options.json")
	write := func(data string) {
		if err := os.WriteFile(path, []byte(data), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	if err := applyOptions(""); err != nil {
		t.Error(err)
	}
	if err := applyOptions(path); err == nil {
		t.Error("a missing file went unnoticed")
	}
	write("{")
	if err := applyOptions(path); err == nil {
		t.Error("a damaged file went unnoticed")
	}
	write(`{"log_level": "debug"}`)
	if err := applyOptions(path); err != nil || os.Getenv("AVENT_LOG_LEVEL") != "debug" {
		t.Error(err, os.Getenv("AVENT_LOG_LEVEL"))
	}
	write(`{}`)
	if err := applyOptions(path); err != nil || os.Getenv("AVENT_LOG_LEVEL") != "debug" {
		t.Error("an empty file changed the level")
	}
}
