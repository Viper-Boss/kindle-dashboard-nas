#!/bin/sh
set -eu
# Upstream v1.19.36 pins old Go modules for Go 1.20 compatibility. This build
# targets Go 1.27 and retains the upstream gVisor feature while applying fixes.
go get github.com/klauspost/compress@v1.21.0 \
  github.com/andybalholm/brotli@v1.3.0 \
  golang.org/x/crypto@v0.62.0 \
  golang.org/x/net@v0.65.0 \
  github.com/gobwas/ws@v1.6.1 \
  golang.org/x/sys@v0.51.0 \
  golang.org/x/text@v0.45.0 \
  github.com/insomniacslk/dhcp@v0.0.0-20261014062924-c6bb46ad3f3a
go mod tidy
