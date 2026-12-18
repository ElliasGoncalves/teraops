<#
.SYNOPSIS
  Runs the Go toolchain for the agent inside the official golang image (no local Go install needed).
.EXAMPLE
  .\scripts\go.ps1 test ./...
  .\scripts\go.ps1 build ./cmd/teraops-agent
#>
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$agent = (Join-Path $root "agent") -replace '\\', '/'
$image = "golang:1.26.12-bookworm"
$envArgs = @()
foreach ($name in "GOOS", "GOARCH", "CGO_ENABLED") {
    $value = [Environment]::GetEnvironmentVariable($name)
    if ($value) { $envArgs += @("-e", "$name=$value") }
}
docker run --rm -v "${agent}:/src" -v teraops-gomod:/go/pkg/mod -v teraops-gocache:/root/.cache/go-build `
    -w /src @envArgs $image go @args
exit $LASTEXITCODE
