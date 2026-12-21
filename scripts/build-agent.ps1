<#
.SYNOPSIS
  Cross-compiles the agent for linux/amd64 and windows/amd64 into dist/ (inside the golang image).
#>
param([string]$Version = "0.2.0")
$ErrorActionPreference = "Stop"
$root = (Split-Path -Parent $PSScriptRoot) -replace '\\', '/'
$image = "golang:1.26.12-bookworm"
$ldflags = "-s -w -X teraops/agent/internal/client.Version=$Version"
foreach ($target in @(@("linux", "amd64", ""), @("windows", "amd64", ".exe"))) {
    $goos, $goarch, $ext = $target
    $out = "/work/dist/teraops-agent-$goos-$goarch$ext"
    docker run --rm -v "${root}:/work" -v teraops-gomod:/go/pkg/mod -v teraops-gocache:/root/.cache/go-build `
        -w /work/agent -e CGO_ENABLED=0 -e GOOS=$goos -e GOARCH=$goarch $image `
        go build -buildvcs=false -trimpath -ldflags $ldflags -o $out ./cmd/teraops-agent
    if ($LASTEXITCODE -ne 0) { throw "build failed for $goos/$goarch" }
    Write-Host "built dist/teraops-agent-$goos-$goarch$ext"
}
Copy-Item (Join-Path $PSScriptRoot "..\agent\deploy\agent.example.yaml") (Join-Path $PSScriptRoot "..\dist\agent.example.yaml") -Force
Copy-Item (Join-Path $PSScriptRoot "..\agent\deploy\teraops-agent.service") (Join-Path $PSScriptRoot "..\dist\teraops-agent.service") -Force
$sums = Get-ChildItem -File (Join-Path $PSScriptRoot "..\dist") | Where-Object { $_.Name -ne "SHA256SUMS" } | ForEach-Object {
    $hash = (Get-FileHash $_.FullName -Algorithm SHA256).Hash.ToLower()
    "$hash  $($_.Name)"
}
$sums | Set-Content -Encoding ascii (Join-Path $PSScriptRoot "..\dist\SHA256SUMS")
