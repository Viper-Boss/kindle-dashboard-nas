// SPDX-License-Identifier: AGPL-3.0-only
package config

import (
	"os"
	"strings"
	"testing"
)

func TestKindleController(t *testing.T) {
	path := t.TempDir() + "/key"
	listeners := []map[string]any{{"name": "__kindle_service_probe"}}
	if _, err := kindleController(path, listeners); err == nil {
		t.Fatal("accepted missing file")
	}
	key := strings.Repeat("a", 64)
	if err := os.WriteFile(path, []byte(key), 0600); err != nil {
		t.Fatal(err)
	}
	if got, err := kindleController(path, listeners); err != nil || got != key || listeners[0]["users"] == nil {
		t.Fatal("credential injection failed")
	}
	if err := os.Chmod(path, 0644); err != nil {
		t.Fatal(err)
	}
	if _, err := kindleController(path, listeners); err == nil {
		t.Fatal("accepted unsafe permissions")
	}
}
