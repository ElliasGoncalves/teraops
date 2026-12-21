#!/bin/sh
# Cross-compiles the agent for linux/amd64 and windows/amd64 into dist/ (inside the golang image).
# -buildvcs=false: the version comes from this script, not from git. It also avoids git's "dubious ownership"
# error when the script runs under sudo (root in the container, checkout owned by another user).
set -eu
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
VERSION="${1:-0.1.0}"
for target in linux/amd64 windows/amd64; do
  goos="${target%/*}"; goarch="${target#*/}"; ext=""
  [ "$goos" = windows ] && ext=".exe"
  docker run --rm -v "$ROOT:/work" -v teraops-gomod:/go/pkg/mod -v teraops-gocache:/root/.cache/go-build \
    -w /work/agent -e CGO_ENABLED=0 -e GOOS="$goos" -e GOARCH="$goarch" golang:1.26.12-bookworm \
    go build -buildvcs=false -trimpath -ldflags "-s -w -X teraops/agent/internal/client.Version=$VERSION" \
    -o "/work/dist/teraops-agent-$goos-$goarch$ext" ./cmd/teraops-agent
  echo "built dist/teraops-agent-$goos-$goarch$ext"
done
cp "$ROOT/agent/deploy/agent.example.yaml" "$ROOT/agent/deploy/teraops-agent.service" "$ROOT/dist/"
(cd "$ROOT/dist" && sha256sum teraops-agent-* agent.example.yaml teraops-agent.service > SHA256SUMS)
