<#
.SYNOPSIS
  End-to-end smoke test of TeraOps on this machine.

.DESCRIPTION
  Brings up a separate, throw-away stack (compose project "teraops-smoke", ports 17950/17951 on 127.0.0.1)
  with the simulator, then checks:
    1. the stack is healthy and the web app is served
    2. a test admin is created through the API test helper, and logs in with password + TOTP
    3. simulated devices pair and report; GPU metrics appear in the history API (Prometheus)
    4. a simulated hot GPU fires GpuTemperatureCritical and a disconnected device fires DeviceOffline
    5. a power-limit change with step-up runs as a dry-run on a simulated device and is audited
    6. the real Windows agent runs on this machine in dry-run as a normal user process, pairs with the
       local API and reports real metrics (and "Linux only" for physical disks); it is stopped at the end
    7. physical disks: the simulated gpu-server reports two SATA SSDs on / and /data with SMART OK, per-disk
       history and top disk users; the backup HDD's rising CRC count fires DiskCrcErrorsIncreasing
  Everything is removed afterwards (containers, volumes, generated secrets, agent state) unless -KeepStack.

  Safety: the real agent is paired with a config that has dry_run: true and every action disabled, and it is
  started with --dry-run. No action is ever sent to it. Secrets are generated into .runtime\ (gitignored) and
  never printed.

.PARAMETER KeepStack
  Leave the smoke stack running for inspection (remove it later with -Cleanup).

.PARAMETER Cleanup
  Only tear down a stack left by -KeepStack.

.PARAMETER SkipAgent
  Skip the real Windows agent step.
#>
param(
    [switch]$KeepStack,
    [switch]$Cleanup,
    [switch]$SkipAgent,
    [int]$WebPort = 17950,
    [int]$ApiPort = 17951
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$root = Split-Path -Parent $PSScriptRoot
$project = "teraops-smoke"
$runtime = Join-Path $root ".runtime\smoke"
$envFile = Join-Path $runtime "smoke.env"
$agentDir = Join-Path $runtime "agent"
$base = "http://localhost:$WebPort"
$apiDirect = "http://127.0.0.1:$ApiPort"
$results = New-Object System.Collections.Generic.List[object]
$script:agentProc = $null

function Invoke-Compose {
    # A plain function (no param block) so that "-d" or "-T" reach docker instead of PowerShell.
    $Rest = [string[]]$args
    # Docker writes progress to stderr; in Windows PowerShell that must not count as an error.
    $ErrorActionPreference = "Continue"
    $out = & docker compose -p $project --env-file $envFile --profile simulator -f (Join-Path $root "docker-compose.yml") @Rest 2>&1
    if ($LASTEXITCODE -ne 0) {
        $out | Select-Object -Last 15 | ForEach-Object { Write-Host "    $_" }
        throw "docker compose $($Rest -join ' ') failed ($LASTEXITCODE)"
    }
    $out | Where-Object { $_ -isnot [System.Management.Automation.ErrorRecord] }
}

function Remove-Stack {
    if ($script:agentProc -and -not $script:agentProc.HasExited) {
        Stop-Process -Id $script:agentProc.Id -Force
        Write-Host "  stopped the TeraOps agent process ($($script:agentProc.Id))"
    }
    $ErrorActionPreference = "Continue"
    if (Test-Path $envFile) {
        & docker compose -p $project --env-file $envFile --profile simulator -f (Join-Path $root "docker-compose.yml") down -v --remove-orphans 2>&1 | Out-Null
    }
    if (Test-Path $runtime) { Remove-Item -Recurse -Force $runtime }
}

if ($Cleanup) { Remove-Stack; Write-Host "Smoke stack removed."; exit 0 }

# --- Helpers ---

function Add-Result([string]$name, [bool]$ok, [string]$detail = "") {
    $results.Add([pscustomobject]@{ Step = $name; Result = $(if ($ok) { "PASS" } else { "FAIL" }); Detail = $detail })
    $color = if ($ok) { "Green" } else { "Red" }
    Write-Host ("  [{0}] {1} {2}" -f $(if ($ok) { "PASS" } else { "FAIL" }), $name, $detail) -ForegroundColor $color
}

function Wait-Until([scriptblock]$Condition, [int]$TimeoutSeconds, [int]$IntervalSeconds = 3) {
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        try { $value = & $Condition; if ($value) { return $value } } catch { }
        Start-Sleep -Seconds $IntervalSeconds
    }
    return $null
}

function Set-EnvValue([string]$path, [string]$key, [string]$value) {
    $lines = [System.Collections.Generic.List[string]](Get-Content -LiteralPath $path)
    $found = $false
    for ($i = 0; $i -lt $lines.Count; $i++) {
        if ($lines[$i] -match "^$([regex]::Escape($key))=") { $lines[$i] = "$key=$value"; $found = $true }
    }
    if (-not $found) { $lines.Add("$key=$value") }
    [System.IO.File]::WriteAllLines($path, $lines, (New-Object System.Text.UTF8Encoding($false)))
}

function ConvertFrom-Base32([string]$text) {
    $alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
    $bits = 0; $value = 0
    $out = New-Object System.Collections.Generic.List[byte]
    foreach ($ch in $text.TrimEnd("=").ToUpperInvariant().ToCharArray()) {
        $value = (([int]$value -shl 5) -bor $alphabet.IndexOf($ch)) -band 0xFFFF
        $bits += 5
        if ($bits -ge 8) { $bits -= 8; $out.Add([byte](($value -shr $bits) -band 0xFF)) }
    }
    return ,$out.ToArray()
}

$script:lastTotpCounter = 0
function Get-Totp([string]$secret) {
    # A TOTP code is accepted once: wait for a new 30-second window when the last one is used.
    while ($true) {
        $counter = [int64][math]::Floor([DateTimeOffset]::UtcNow.ToUnixTimeSeconds() / 30)
        if ($counter -gt $script:lastTotpCounter) { break }
        Start-Sleep -Seconds 2
    }
    $script:lastTotpCounter = $counter
    $msg = [BitConverter]::GetBytes($counter)
    if ([BitConverter]::IsLittleEndian) { [Array]::Reverse($msg) }
    $hmac = New-Object System.Security.Cryptography.HMACSHA1 -ArgumentList (, (ConvertFrom-Base32 $secret))
    $hash = $hmac.ComputeHash($msg)
    $offset = $hash[19] -band 0x0F
    # Cast to [int] first: Windows PowerShell shifts a [byte] within 8 bits.
    $code = (([int]$hash[$offset] -band 0x7F) -shl 24) -bor ([int]$hash[$offset + 1] -shl 16) -bor ([int]$hash[$offset + 2] -shl 8) -bor [int]$hash[$offset + 3]
    return ($code % 1000000).ToString("D6")
}

$session = New-Object Microsoft.PowerShell.Commands.WebRequestSession
function Invoke-Api([string]$Method, [string]$Path, $Body = $null, [hashtable]$Headers = @{}) {
    $h = @{ "Origin" = $base }
    $csrf = $session.Cookies.GetCookies($base) | Where-Object { $_.Name -eq "teraops_csrf" }
    if ($csrf) { $h["X-CSRF-Token"] = $csrf.Value }
    foreach ($k in $Headers.Keys) { $h[$k] = $Headers[$k] }
    $params = @{ Uri = "$base$Path"; Method = $Method; Headers = $h; WebSession = $session; UseBasicParsing = $true }
    if ($null -ne $Body) {
        $params["Body"] = [System.Text.Encoding]::UTF8.GetBytes(($Body | ConvertTo-Json -Depth 10 -Compress))
        $params["ContentType"] = "application/json"
    }
    try {
        $resp = Invoke-WebRequest @params
        # Decode as UTF-8 explicitly: Windows PowerShell guesses Latin-1 without a charset.
        $text = [System.Text.Encoding]::UTF8.GetString($resp.RawContentStream.ToArray())
        $json = if ($text) { $text | ConvertFrom-Json } else { $null }
        return [pscustomobject]@{ Status = [int]$resp.StatusCode; Json = $json }
    } catch [System.Net.WebException] {
        $r = $_.Exception.Response
        if (-not $r) { throw }
        $json = $null
        try { $json = $_.ErrorDetails.Message | ConvertFrom-Json } catch { }
        return [pscustomobject]@{ Status = [int]$r.StatusCode; Json = $json }
    }
}

function Get-Device([string]$name) {
    $r = Invoke-Api GET "/v1/devices"
    return $r.Json.data | Where-Object { $_.name -eq $name } | Select-Object -First 1
}

# --- Run ---

$started = Get-Date
Write-Host "TeraOps smoke test (project $project, web $base, api $apiDirect)"
try {
    # 0. Fresh secrets and settings for the throw-away stack.
    Remove-Stack
    New-Item -ItemType Directory -Force -Path $runtime | Out-Null
    Copy-Item (Join-Path $root ".env.example") $envFile
    & (Join-Path $PSScriptRoot "gen-secrets.ps1") -EnvFile $envFile | Out-Null
    $overrides = [ordered]@{
        TERAOPS_ENV = "production"; PUBLIC_BASE_URL = $base; AGENT_API_URL = $apiDirect; COOKIE_SECURE = "false"
        SIMULATOR_ENABLED = "true"; TEST_HELPERS_ENABLED = "true"; TERAOPS_WEB_PORT = "$WebPort"; TERAOPS_API_PORT = "$ApiPort"; TERAOPS_NET_PREFIX = "172.29.80"
    }
    foreach ($k in $overrides.Keys) { Set-EnvValue $envFile $k $overrides[$k] }

    # 1. Stack up.
    Write-Host "Starting the stack (this builds images on the first run)..."
    Invoke-Compose up -d --build --wait --wait-timeout 300 | Out-Null
    $health = Wait-Until { (Invoke-WebRequest "$base/health" -UseBasicParsing).StatusCode -eq 200 } 60
    $index = Invoke-WebRequest "$base/" -UseBasicParsing
    Add-Result "Stack healthy, web app served" ([bool]$health -and $index.Content -match "TeraOps") ""
    # Behind an authenticating proxy the manifest must be fetched with cookies, and must be a real manifest.
    $manifestLink = $index.Content -match '<link[^>]*rel="manifest"[^>]*crossorigin="use-credentials"'
    $manifest = Invoke-WebRequest "$base/manifest.webmanifest" -UseBasicParsing
    $manifestType = $manifest.Headers["Content-Type"]
    Add-Result "Manifest link sends credentials, served as a manifest" ($manifestLink -and $manifestType -like "application/manifest+json*") "content type $manifestType"
    $openapi = Invoke-Api GET "/v1/openapi.json"
    Add-Result "API docs disabled in production" ($openapi.Status -eq 404) "status $($openapi.Status)"

    # 2. Test admin and login.
    $username = "smokeadmin"
    $bytes = New-Object byte[] 24
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $password = [Convert]::ToBase64String($bytes)
    $admin = Invoke-Api POST "/v1/internal/test/admin" @{ username = $username; password = $password }
    $totpSecret = $admin.Json.data.totp_secret
    Add-Result "Test admin created via API test helper" ($admin.Status -eq 201 -and $totpSecret) "status $($admin.Status)"
    $login = Invoke-Api POST "/v1/auth/login" @{ username = $username; password = $password; totp_code = (Get-Totp $totpSecret) }
    $me = Invoke-Api GET "/v1/auth/me"
    Add-Result "Login with password + TOTP" ($login.Status -eq 200 -and $me.Json.data.user.username -eq $username) "status $($login.Status)"
    $wrong = Invoke-Api POST "/v1/auth/login" @{ username = $username; password = "wrong-password-123"; totp_code = "000000" }
    Add-Result "Wrong password rejected" ($wrong.Status -eq 401) "status $($wrong.Status)"

    # 3. Simulated devices pair and report.
    $gpuServer = Wait-Until { $d = Get-Device "gpu-server"; if ($d -and $d.online) { $d } } 120
    $all = (Invoke-Api GET "/v1/devices").Json.data
    $sim = @($all | Where-Object { $_.simulated })
    Add-Result "Simulated devices paired and online" ([bool]$gpuServer -and $sim.Count -ge 5) "$($sim.Count) simulated devices (incl. mock rigs)"
    $gpuCount = if ($gpuServer) { $gpuServer.summary.gpu_count } else { 0 }
    Add-Result "gpu-server reports 5 GPUs" ($gpuCount -eq 5) "gpu_count $gpuCount"
    $history = Wait-Until {
        $h = Invoke-Api GET "/v1/devices/$($gpuServer.id)/history?metric=gpu_temperature&range=1h"
        $withPoints = @($h.Json.data.series | Where-Object { $_.points.Count -gt 0 })
        if ($withPoints.Count -eq 5) { $h }
    } 120 5
    Add-Result "GPU metrics in history (remote write -> Prometheus -> API)" ([bool]$history) ""
    $labels = Wait-Until {
        $d = (Invoke-Api GET "/v1/devices/$($gpuServer.id)").Json.data
        if ($d.gpu_labels -and @($d.gpu_labels.PSObject.Properties).Count -eq 5) { $d }
    } 60 3
    $gpu3 = if ($labels) { $labels.metrics.gpus | Where-Object { $_.index -eq 3 } } else { $null }
    $label3 = if ($gpu3) { $labels.gpu_labels.($gpu3.uuid) } else { "" }
    Add-Result "GPU service labels pre-filled by UUID" ($label3 -eq "Tributune worker 1") "GPU 3: $label3"
    # A browser on localhost sends cookies from every local project: nginx must accept a large Cookie header and
    # forward only the TeraOps cookies to the API (decision D-50).
    $own = $session.Cookies.GetCookies($base) | Where-Object { $_.Name -eq "teraops_session" }
    $junk = "other_app=" + ("x" * 20000) + "; teraops_session=" + $own.Value + "; another_app=1"
    # HttpWebRequest sends a manual Cookie header as is (Invoke-WebRequest replaces it with its own cookies).
    $req = [System.Net.HttpWebRequest]::Create("$base/v1/auth/me")
    $req.Headers.Add("Cookie", $junk)
    $req.Timeout = 20000
    try {
        $resp = $req.GetResponse()
        $bigStatus = [int]$resp.StatusCode
        $resp.Close()
    } catch [System.Net.WebException] {
        $bigStatus = if ($_.Exception.Response) { [int]$_.Exception.Response.StatusCode } else { 0 }
    }
    Add-Result "Large localhost cookies accepted" ($bigStatus -eq 200) "status $bigStatus with a 20 KB Cookie header"
    $rig = Get-Device "rig-1"
    Add-Result "Mock HiveOS rig present" ([bool]$rig -and $rig.summary.hashrate_hs -gt 0) ""

    # 7. Physical disks on the simulated gpu-server.
    $dd = Wait-Until {
        $r = (Invoke-Api GET "/v1/devices/$($gpuServer.id)/disks").Json.data
        if (@($r.disks | Where-Object { $_.present -and $_.smart.state -eq "ok" }).Count -eq 2) { $r }
    } 90 3
    $ssds = if ($dd) { @($dd.disks | Where-Object { $_.kind_label -eq "SATA SSD" -and $_.health -eq "ok" }) } else { @() }
    $mounts = @($ssds | ForEach-Object { $_.mounts }) -join ","
    $diskOk = $ssds.Count -eq 2 -and ($mounts -split ",") -contains "/" -and ($mounts -split ",") -contains "/data"
    Add-Result "gpu-server reports 2 SATA SSDs with SMART OK" $diskOk "mounts $mounts"
    $dataDisk = $ssds | Where-Object { $_.mounts -contains "/data" } | Select-Object -First 1
    $diskHist = if ($dataDisk) { Wait-Until {
        $t = Invoke-Api GET "/v1/devices/$($gpuServer.id)/history?metric=disk_temperature&range=1h&disk=$($dataDisk.id)"
        $io = Invoke-Api GET "/v1/devices/$($gpuServer.id)/history?metric=disk_throughput&range=1h&disk=$($dataDisk.id)"
        $dirs = @($io.Json.data.series | Where-Object { $_.points.Count -gt 0 } | ForEach-Object { $_.labels.direction })
        if (@($t.Json.data.series).Count -eq 1 -and @($t.Json.data.series[0].points).Count -gt 0 -and $dirs -contains "read" -and $dirs -contains "write") { $t }
    } 120 5 } else { $null }
    Add-Result "Per-disk history (temperature, read/write)" ([bool]$diskHist) $(if ($dataDisk) { $dataDisk.id } else { "" })
    $top = if ($dd) { @($dd.top) } else { @() }
    Add-Result "Top disk users reported" ($top.Count -gt 0) "$($top.Count) entries, first $($top[0].kind) $($top[0].name)"
    $card = Get-Device "gpu-server"
    Add-Result "Device card has disk max temperature" ($card.summary.disk_count -eq 2 -and $card.summary.disk_max_temperature_c -gt 0 -and $card.summary.disks_unhealthy -eq 0 -and $card.summary.disk_temperature_level -eq "ok") "max $($card.summary.disk_max_temperature_c) C, level $($card.summary.disk_temperature_level)"

    # 4. Alerts: hot GPU and a device going offline.
    Invoke-Compose exec -T simulator python /app/teraops_sim.py hot-gpu gpu-server 2 87 | Out-Null
    Invoke-Compose exec -T simulator python /app/teraops_sim.py offline notebook-2 | Out-Null
    $offlineAt = Get-Date
    $hot = Wait-Until {
        $a = Invoke-Api GET "/v1/alerts?status=firing"
        $a.Json.data | Where-Object { $_.alertname -eq "GpuTemperatureCritical" -and $_.device_name -eq "gpu-server" }
    } 150 5
    Add-Result "Hot GPU fires GpuTemperatureCritical" ([bool]$hot) $(if ($hot) { $hot.summary } else { "" })
    Invoke-Compose exec -T simulator python /app/teraops_sim.py cool gpu-server | Out-Null

    # 5. Dry-run power limit with step-up, then the audit trail.
    $detail = (Invoke-Api GET "/v1/devices/$($gpuServer.id)").Json.data
    $uuid = ($detail.metrics.gpus | Where-Object { $_.index -eq 2 }).uuid
    $noStep = Invoke-Api POST "/v1/devices/$($gpuServer.id)/actions" @{ action = "set_power_limit"; params = @{ gpu_uuid = $uuid; watts = 105 } }
    Add-Result "Action without step-up refused" ($noStep.Status -eq 403 -and $noStep.Json.error.code -eq "STEP_UP_REQUIRED") "status $($noStep.Status)"
    $step = Invoke-Api POST "/v1/auth/step-up" @{ password = $password; totp_code = (Get-Totp $totpSecret); action = "set_power_limit"; target = $gpuServer.id }
    $token = $step.Json.data.step_up_token
    $act = Invoke-Api POST "/v1/devices/$($gpuServer.id)/actions" @{ action = "set_power_limit"; params = @{ gpu_uuid = $uuid; watts = 105 } } @{ "X-Step-Up-Token" = $token }
    $cmdId = $act.Json.data.id
    $cmd = Wait-Until { $c = (Invoke-Api GET "/v1/commands/$cmdId").Json.data; if ($c.status -ne "sent" -and $c.status -ne "pending") { $c } } 60 2
    $expected = "would run: nvidia-smi -i $uuid -pl 105"
    Add-Result "Power limit runs as dry-run" ($cmd -and $cmd.status -eq "dry_run" -and $cmd.result.message -eq $expected) $(if ($cmd) { "$($cmd.status): $($cmd.result.message)" } else { "status $($act.Status), command $cmdId" })
    $reuse = Invoke-Api POST "/v1/devices/$($gpuServer.id)/actions" @{ action = "set_power_limit"; params = @{ gpu_uuid = $uuid; watts = 105 } } @{ "X-Step-Up-Token" = $token }
    Add-Result "Step-up token is single use" ($reuse.Status -eq 403) "status $($reuse.Status)"
    $audit = (Invoke-Api GET "/v1/audit?device_id=$($gpuServer.id)&limit=50").Json.data
    $requested = $audit | Where-Object { $_.action -eq "action_set_power_limit" -and $_.result -eq "requested" }
    $dry = $audit | Where-Object { $_.action -eq "action_set_power_limit_result" -and $_.result -eq "dry_run" }
    Add-Result "Audit has the request and the dry-run result" ([bool]$requested -and [bool]$dry) ""

    # 6. The real Windows agent on this machine, dry-run, normal user process.
    if (-not $SkipAgent) {
        $exe = Join-Path $root "dist\teraops-agent-windows-amd64.exe"
        if (-not (Test-Path $exe)) { & (Join-Path $PSScriptRoot "build-agent.ps1") | Out-Null }
        New-Item -ItemType Directory -Force -Path $agentDir | Out-Null
        $cfg = Join-Path $agentDir "agent.yaml"
        $pc = Invoke-Api POST "/v1/devices/pairing-codes" @{ name = "this-desktop"; device_type = "desktop" }
        $ErrorActionPreference = "Continue"  # the agent logs to stderr
        & $exe pair --server $apiDirect --code $pc.Json.data.code --config $cfg 2>&1 | Out-Null
        $paired = $LASTEXITCODE -eq 0
        $ErrorActionPreference = "Stop"
        $cfgText = Get-Content -Raw $cfg
        $safe = ($cfgText -match "(?m)^dry_run:\s*true") -and -not ($cfgText -match "(?m)^\s+(shutdown|reboot|apply_security_updates):\s*true")
        Add-Result "Real agent paired (config dry_run, no actions enabled)" ($paired -and $safe) ""
        $script:agentProc = Start-Process -FilePath $exe -ArgumentList @("run", "--dry-run", "--config", "`"$cfg`"") `
            -PassThru -WindowStyle Hidden -RedirectStandardError (Join-Path $agentDir "agent.log") -RedirectStandardOutput (Join-Path $agentDir "agent.out")
        $desk = Wait-Until { $d = Get-Device "this-desktop"; if ($d -and $d.online -and $null -ne $d.summary.cpu_usage_percent) { $d } } 90 3
        $detail = if ($desk) { (Invoke-Api GET "/v1/devices/$($desk.id)").Json.data } else { $null }
        $metricsOk = $detail -and $detail.metrics.memory.total_bytes -gt 0 -and $detail.capabilities.dry_run -eq $true -and @($detail.capabilities.actions).Count -eq 0
        $summaryText = if ($desk) { "cpu $($desk.summary.cpu_usage_percent)%, ram $($desk.summary.memory_used_percent)%, gpus $($desk.summary.gpu_count), os $($detail.os)" } else { "" }
        Add-Result "Real agent online with real metrics (dry-run, no actions)" ([bool]$metricsOk) $summaryText
        $deskDisks = if ($desk) { (Invoke-Api GET "/v1/devices/$($desk.id)/disks").Json.data } else { $null }
        $note = if ($deskDisks -and $deskDisks.monitor) { $deskDisks.monitor.note } else { "" }
        Add-Result "Real Windows agent reports physical disks as Linux only" ($note -eq "linux_only" -and @($deskDisks.disks).Count -eq 0) "note $note"
        $deskHistory = Wait-Until {
            $h = Invoke-Api GET "/v1/devices/$($desk.id)/history?metric=cpu&range=1h"
            if (@($h.Json.data.series | Where-Object { $_.points.Count -gt 0 }).Count -gt 0) { $h }
        } 90 5
        Add-Result "Real agent metrics in history" ([bool]$deskHistory) ""
        Stop-Process -Id $script:agentProc.Id -Force
        $script:agentProc.WaitForExit(10000) | Out-Null
        Add-Result "Real agent stopped" ($script:agentProc.HasExited) "pid $($script:agentProc.Id)"
    }

    # 4b. Offline alert (DeviceOffline needs 2 minutes of the device being down).
    $remaining = 240 - [int]((Get-Date) - $offlineAt).TotalSeconds
    $offline = Wait-Until {
        $a = Invoke-Api GET "/v1/alerts?status=firing"
        $a.Json.data | Where-Object { $_.alertname -eq "DeviceOffline" -and $_.device_name -eq "notebook-2" }
    } ([math]::Max(30, $remaining)) 5
    Add-Result "Disconnected device fires DeviceOffline" ([bool]$offline) ""

    # 7b. The simulated backup HDD's CRC count rises two minutes after the simulator starts.
    $crc = Wait-Until {
        $a = Invoke-Api GET "/v1/alerts?status=firing"
        $a.Json.data | Where-Object { $_.alertname -eq "DiskCrcErrorsIncreasing" -and $_.device_name -eq "backup-server" }
    } 240 5
    Add-Result "Rising CRC count fires DiskCrcErrorsIncreasing" ([bool]$crc) $(if ($crc) { $crc.summary } else { "" })
} catch {
    Add-Result "Unexpected error" $false $_.Exception.Message
} finally {
    if ($KeepStack) {
        if ($script:agentProc -and -not $script:agentProc.HasExited) { Stop-Process -Id $script:agentProc.Id -Force }
        Write-Host "Stack kept running. Remove it with: scripts\smoke-test.ps1 -Cleanup"
    } else {
        Write-Host "Tearing down the smoke stack..."
        Remove-Stack
    }
}

$failed = @($results | Where-Object { $_.Result -eq "FAIL" }).Count
$elapsed = [int]((Get-Date) - $started).TotalSeconds
Write-Host ""
$results | Format-Table -AutoSize | Out-String | Write-Host
Write-Host ("{0} checks, {1} failed, {2}s" -f $results.Count, $failed, $elapsed)
if ($failed -gt 0) { exit 1 }
exit 0
