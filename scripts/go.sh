#!/usr/bin/env bash
# Runs the Go toolchain for the agent inside the official golang image (no local Go install needed).
# Example: ./scripts/go.sh test ./...
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
exec docker run --rm -v "$ROOT/agent:/src" -v teraops-gomod:/go/pkg/mod -v teraops-gocache:/root/.cache/go-build \
  -w /src -e GOOS="${GOOS:-}" -e GOARCH="${GOARCH:-}" -e CGO_ENABLED="${CGO_ENABLED:-0}" \
  golang:1.26.12-bookworm go "$@"
