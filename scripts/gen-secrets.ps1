<#
.SYNOPSIS
  Fills the empty secrets in .env with freshly generated values.

.DESCRIPTION
  Creates .env from .env.example when it does not exist, then generates a value for every
  secret key that is empty. Existing values are never overwritten (rotating COMMAND_SIGNING_KEY
  would break every paired agent). Values are written straight into .env and never printed.

.PARAMETER EnvFile
  Path of the env file. Defaults to .env at the repository root.
#>
param(
    [string]$EnvFile = (Join-Path (Split-Path -Parent $PSScriptRoot) ".env")
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$example = Join-Path $root ".env.example"

function New-RandomBytes([int]$count) {
    $bytes = New-Object byte[] $count
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    return ,$bytes
}

function ConvertTo-Base64Url([byte[]]$bytes) {
    return [Convert]::ToBase64String($bytes).TrimEnd('=').Replace('+', '-').Replace('/', '_')
}

function New-Hex([int]$count) {
    return -join ((New-RandomBytes $count) | ForEach-Object { $_.ToString("x2") })
}

function New-P256Scalar {
    # A scalar below the P-256 group order: any 32 bytes whose first byte is below 0xFF and that
    # are not all zero qualify, because the order starts with 0xFFFFFFFF.
    while ($true) {
        $b = New-RandomBytes 32
        if ($b[0] -lt 0xFF -and ($b | Where-Object { $_ -ne 0 })) { return ConvertTo-Base64Url $b }
    }
}

$generators = [ordered]@{
    "POSTGRES_PASSWORD"          = { New-Hex 24 }
    "SECRET_KEY"                 = { ConvertTo-Base64Url (New-RandomBytes 48) }
    "COMMAND_SIGNING_KEY"        = { ConvertTo-Base64Url (New-RandomBytes 32) }
    "VAPID_PRIVATE_KEY"          = { New-P256Scalar }
    "ALERTMANAGER_WEBHOOK_TOKEN" = { ConvertTo-Base64Url (New-RandomBytes 32) }
    "SIMULATOR_TOKEN"            = { ConvertTo-Base64Url (New-RandomBytes 32) }
    "GRAFANA_ADMIN_PASSWORD"     = { New-Hex 16 }
}

if (-not (Test-Path $EnvFile)) {
    if (-not (Test-Path $example)) { throw ".env.example not found at $example" }
    Copy-Item $example $EnvFile
    Write-Host "Created $EnvFile from .env.example"
}

$lines = [System.Collections.Generic.List[string]]::new()
foreach ($l in [System.IO.File]::ReadAllLines($EnvFile)) { $lines.Add($l) }

$filled = @()
foreach ($key in $generators.Keys) {
    $index = -1
    for ($i = 0; $i -lt $lines.Count; $i++) {
        if ($lines[$i] -match "^\s*$key\s*=") { $index = $i; break }
    }
    if ($index -ge 0) {
        $current = ($lines[$index] -split "=", 2)[1].Trim()
        if ($current -ne "") { continue }
        $lines[$index] = "$key=" + (& $generators[$key])
    } else {
        $lines.Add("$key=" + (& $generators[$key]))
    }
    $filled += $key
}

$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
[System.IO.File]::WriteAllText($EnvFile, (($lines -join "`n") + "`n"), $utf8NoBom)

if ($filled.Count -gt 0) {
    Write-Host ("Generated: " + ($filled -join ", "))
} else {
    Write-Host "All secrets already set; nothing changed."
}
