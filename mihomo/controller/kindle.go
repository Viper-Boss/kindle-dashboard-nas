// SPDX-License-Identifier: AGPL-3.0-only
package config

import (
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"os"
	"strings"
)

// Both initial startup and live reload must use the private credential file.
// Never start an unauthenticated controller when that file is inaccessible.
func kindleController(path string, listeners []map[string]any) (string, error) {
	info, err := os.Lstat(path)
	if err != nil || !info.Mode().IsRegular() || info.Mode().Perm()&0077 != 0 || info.Size() > 256 {
		return "", errors.New("controller credential must be a private regular file")
	}
	raw, err := os.ReadFile(path)
	key := strings.TrimSpace(string(raw))
	if err != nil || len(key) < 32 || strings.ContainsAny(key, "\r\n") {
		return "", errors.New("invalid controller credential")
	}
	for _, listener := range listeners {
		if listener["name"] == "__kindle_service_probe" {
			sum := sha256.Sum256([]byte("kindle-service-probe:" + key))
			listener["users"] = []any{map[string]any{
				"username": "kindle-probe", "password": hex.EncodeToString(sum[:]),
			}}
		}
	}
	return key, nil
}
