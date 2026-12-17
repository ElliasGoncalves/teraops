# Running the agent as a Windows service

These steps are templates. Run them yourself in an elevated PowerShell on the device.

```powershell
# 1. Copy the binary and pair (creates C:\ProgramData\TeraOps\agent.yaml with dry_run on)
New-Item -ItemType Directory -Force C:\ProgramData\TeraOps | Out-Null
Copy-Item .\teraops-agent-windows-amd64.exe "C:\Program Files\TeraOps\teraops-agent.exe"
& "C:\Program Files\TeraOps\teraops-agent.exe" pair --server http://<SERVER_HOST>:7951 --code XXXX-XXXX `
    --config C:\ProgramData\TeraOps\agent.yaml

# 2. Restrict the config folder to Administrators and SYSTEM (it holds the device token)
icacls C:\ProgramData\TeraOps /inheritance:r /grant:r "Administrators:(OI)(CI)F" "SYSTEM:(OI)(CI)F"

# 3. Register a service with the built-in service manager
sc.exe create TeraOpsAgent start= auto DisplayName= "TeraOps agent" `
    binPath= "\"C:\Program Files\TeraOps\teraops-agent.exe\" run --config C:\ProgramData\TeraOps\agent.yaml"
sc.exe failure TeraOpsAgent reset= 86400 actions= restart/10000/restart/10000/restart/60000
sc.exe start TeraOpsAgent
```

The agent binary does not implement the Windows service control protocol yet, so `sc.exe` may report a
start timeout even though the process runs. Until that is added (see `docs/roadmap.md`), the reliable
option is a Task Scheduler task:

```powershell
$action = New-ScheduledTaskAction -Execute "C:\Program Files\TeraOps\teraops-agent.exe" `
    -Argument "run --config C:\ProgramData\TeraOps\agent.yaml"
$trigger = New-ScheduledTaskTrigger -AtStartup
$settings = New-ScheduledTaskSettingsSet -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero)
Register-ScheduledTask -TaskName "TeraOps agent" -Action $action -Trigger $trigger -Settings $settings `
    -User "SYSTEM" -RunLevel Highest
```

Run as a normal user instead (no admin) for metrics and update checks only; power limits, shutdown and
reboot then fail with "access denied", which TeraOps reports as a failed action.
