#Requires -Version 5.1
<#
.SYNOPSIS
  Bootstrap Model Depot on Windows 11.

.DESCRIPTION
  Installs WSL2 and Docker Desktop if missing, verifies GPU passthrough,
  resolves a pinned llama-swap image, writes .env, starts the stack, and
  creates desktop shortcuts. Reboots are handled by a scheduled resume task.

  Machine facts are parameters or existing .env values. Nothing is hardcoded
  to a specific GPU, disk or RAM size.
#>
[CmdletBinding()]
param(
    [string]$ModelsDir = "",
    [int]$MemoryGB = 0,
    [ValidateSet("stack", "docker", "all")]
    [string]$StopScope = "stack",
    [switch]$SkipDockerInstall,
    [switch]$InstallHostExporter,
    [switch]$ConfigureMemory,
    [switch]$Verify,
    [switch]$Resume
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
Set-Location -LiteralPath $RepoRoot

# The scheduled resume task runs outside a visible console. Keep a transcript
# so a failed reboot/resume can be diagnosed after the fact.
try {
    Start-Transcript -Path (Join-Path $env:TEMP "model-depot-bootstrap.log") -Append | Out-Null
} catch { }

$ResumeTaskName = "Model-Depot-Bootstrap"

function Write-Step([string]$Message) {
    Write-Host "[bootstrap] $Message"
}

function Fail([string]$Message) {
    Write-Host "[bootstrap] ERROR: $Message" -ForegroundColor Red
    exit 1
}

function Test-Admin {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Ensure-Admin {
    if (Test-Admin) { return }
    Write-Step "requesting administrator privileges"
    $argList = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$PSCommandPath`"")
    foreach ($key in $ScriptParams.Keys) {
        $value = $ScriptParams[$key]
        if ($value -is [switch] -or $value -is [bool]) {
            if ($value) { $argList += "-$key" }
        } else {
            $argList += "-$key"
            $argList += "`"$value`""
        }
    }
    Start-Process -FilePath "powershell.exe" -Verb RunAs -ArgumentList ($argList -join " ")
    exit 0
}

function Write-Utf8NoBom([string]$Path, [string]$Text) {
    $encoding = [System.Text.UTF8Encoding]::new($false)
    [System.IO.File]::WriteAllText($Path, $Text, $encoding)
}

function Read-DotEnv {
    $path = Join-Path $RepoRoot ".env"
    $values = @{}
    if (Test-Path -LiteralPath $path) {
        foreach ($line in Get-Content -LiteralPath $path) {
            $trim = $line.Trim()
            if ($trim -eq "" -or $trim.StartsWith("#")) { continue }
            $index = $trim.IndexOf("=")
            if ($index -lt 1) { continue }
            $values[$trim.Substring(0, $index).Trim()] = $trim.Substring($index + 1).Trim()
        }
    }
    return $values
}

function New-Secret {
    $bytes = New-Object byte[] 32
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    $rng.GetBytes($bytes)
    $rng.Dispose()
    return ([Convert]::ToBase64String($bytes)).Replace("+", "-").Replace("/", "_").TrimEnd("=")
}

function Resolve-HostPath([string]$Path) {
    if ([System.IO.Path]::IsPathRooted($Path)) { return $Path }
    return (Join-Path $RepoRoot $Path)
}

function Refresh-Path {
    $machine = [Environment]::GetEnvironmentVariable("Path", "Machine")
    $user = [Environment]::GetEnvironmentVariable("Path", "User")
    $env:Path = "$machine;$user"
}

function Wait-Docker([int]$Seconds = 300) {
    $deadline = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $deadline) {
        & docker info *> $null
        if ($LASTEXITCODE -eq 0) { return $true }
        Start-Sleep -Seconds 3
    }
    return $false
}

function Start-DockerDesktop {
    & docker desktop start *> $null
    if ($LASTEXITCODE -eq 0) { return }

    # At logon the scheduled task can race Docker Desktop: the CLI is not
    # ready yet and com.docker.service is still stopped. Start the service
    # first (the task is elevated), then the GUI in the user session.
    $service = Get-Service -Name "com.docker.service" -ErrorAction SilentlyContinue
    if ($service -and $service.Status -ne "Running") {
        try { Start-Service -Name "com.docker.service" -ErrorAction SilentlyContinue } catch { }
    }
    $exe = Join-Path $env:ProgramFiles "Docker\Docker\Docker Desktop.exe"
    if (Test-Path -LiteralPath $exe) {
        Start-Process -FilePath $exe | Out-Null
    }
}

function Pull-Image([string]$Reference) {
    & docker image inspect $Reference *> $null
    if ($LASTEXITCODE -eq 0) {
        Write-Step "image already present: $Reference"
        return
    }

    Write-Step "pulling $Reference (timeout 20 min)"
    try {
        $process = Start-Process -FilePath "docker" -ArgumentList @("pull", $Reference) -NoNewWindow -PassThru
    } catch {
        Fail "could not start docker pull: $_"
    }
    $finished = $process.WaitForExit(1200000)
    if (-not $finished) {
        Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue
        Write-Step "docker pull timed out after 20 min; checking whether the image is complete"
    } elseif ($process.ExitCode -ne 0) {
        Write-Step "docker pull returned $($process.ExitCode); checking whether the image is present"
    }

    # Docker Desktop has been seen to leave the CLI hung after a large image
    # finished downloading. Trust the image store, not the pull process.
    & docker image inspect $Reference *> $null
    if ($LASTEXITCODE -ne 0) {
        Fail "docker pull $Reference failed"
    }
}

function Register-ResumeTask {
    $parts = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$PSCommandPath`"", "-Resume")
    foreach ($key in $ScriptParams.Keys) {
        if ($key -eq "Resume") { continue }
        $value = $ScriptParams[$key]
        if ($value -is [switch] -or $value -is [bool]) {
            if ($value) { $parts += "-$key" }
        } else {
            $parts += "-$key"
            $parts += "`"$value`""
        }
    }
    $argument = $parts -join " "
    $action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $argument
    $trigger = New-ScheduledTaskTrigger -AtLogOn
    $principal = New-ScheduledTaskPrincipal -UserId ([Security.Principal.WindowsIdentity]::GetCurrent().Name) -RunLevel Highest
    Register-ScheduledTask -TaskName $ResumeTaskName -Action $action -Trigger $trigger -Principal $principal -Force | Out-Null
    Write-Step "registered resume task: $ResumeTaskName"
}

function Remove-ResumeTask {
    Unregister-ScheduledTask -TaskName $ResumeTaskName -Confirm:$false -ErrorAction SilentlyContinue
}

function Ensure-FirewallRule([string]$Name, [int]$Port) {
    $existing = Get-NetFirewallRule -DisplayName $Name -ErrorAction SilentlyContinue
    if (-not $existing) {
        New-NetFirewallRule -DisplayName $Name -Direction Inbound -Action Allow `
            -Protocol TCP -LocalPort $Port -Profile Private | Out-Null
        Write-Step "firewall rule added for TCP $Port (Private profile)"
    }
}

function Get-GpuInfo {
    $vendor = "none"
    $driverMajor = 0
    $name = ""
    if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
        $line = (& nvidia-smi --query-gpu=name,driver_version --format=csv,noheader 2>$null | Select-Object -First 1)
        if ($line) {
            $parts = $line -split ","
            $vendor = "nvidia"
            $name = $parts[0].Trim()
            if ($parts.Count -ge 2) {
                $driverMajor = [int](($parts[1].Trim() -split "\.")[0])
            }
        }
    }
    if ($vendor -eq "none") {
        try {
            $amd = Get-CimInstance Win32_VideoController | Where-Object { $_.Name -match "AMD|Radeon" } | Select-Object -First 1
            if ($amd) { $vendor = "amd"; $name = $amd.Name }
        } catch { }
    }
    return @{ vendor = $vendor; name = $name; driver_major = $driverMajor }
}

function Resolve-Image([hashtable]$Gpu) {
    if ($Gpu.vendor -eq "nvidia") {
        if ($Gpu.driver_major -ge 580) {
            return "ghcr.io/mostlygeek/llama-swap:unified-cuda13"
        }
        return "ghcr.io/mostlygeek/llama-swap:unified-cuda"
    }
    if ($Gpu.vendor -eq "amd") {
        return "ghcr.io/mostlygeek/llama-swap:unified-vulkan"
    }
    return "ghcr.io/mostlygeek/llama-swap:cpu"
}

function Install-DockerDesktop {
    if ($SkipDockerInstall) {
        Fail "Docker is missing and -SkipDockerInstall was set."
    }

    Write-Step "installing Docker Desktop"
    $winget = Get-Command winget -ErrorAction SilentlyContinue
    if ($winget) {
        & winget install -e --id Docker.DockerDesktop --silent `
            --accept-package-agreements --accept-source-agreements
        if ($LASTEXITCODE -ne 0) {
            Write-Step "winget installer returned $LASTEXITCODE; falling back to the official installer"
        }
    }

    Refresh-Path
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        $url = "https://desktop.docker.com/win/main/amd64/Docker%20Desktop%20Installer.exe"
        $installer = Join-Path $env:TEMP "DockerDesktopInstaller.exe"
        Write-Step "downloading Docker Desktop installer"
        Invoke-WebRequest -Uri $url -OutFile $installer -UseBasicParsing
        $process = Start-Process -FilePath $installer `
            -ArgumentList @("install", "--quiet", "--accept-license", "--backend=wsl-2") `
            -Wait -PassThru
        if ($process.ExitCode -ne 0) {
            Fail "Docker Desktop installer exited with $($process.ExitCode)"
        }
    }

    Refresh-Path
    $group = Get-LocalGroup -Name "docker-users" -ErrorAction SilentlyContinue
    if ($group) {
        try {
            Add-LocalGroupMember -Group "docker-users" -Member $env:USERNAME -ErrorAction SilentlyContinue
        } catch { }
    }
}

function Set-WslConfigMemory([int]$Gigabytes) {
    $path = Join-Path $env:USERPROFILE ".wslconfig"
    $lines = @()
    if (Test-Path -LiteralPath $path) {
        $lines = @(Get-Content -LiteralPath $path)
    }
    $output = New-Object System.Collections.Generic.List[string]
    $inWsl2 = $false
    $wroteMemory = $false
    foreach ($line in $lines) {
        $trim = $line.Trim()
        if ($trim -match '^\[(.+)\]$') {
            if ($inWsl2 -and -not $wroteMemory) {
                $output.Add("memory=${Gigabytes}GB")
                $wroteMemory = $true
            }
            $inWsl2 = $matches[1].Trim() -ieq "wsl2"
            $output.Add($line)
            continue
        }
        if ($inWsl2 -and $trim -match '^memory\s*=') {
            if (-not $wroteMemory) {
                $output.Add("memory=${Gigabytes}GB")
                $wroteMemory = $true
            }
            continue
        }
        $output.Add($line)
    }
    if ($inWsl2 -and -not $wroteMemory) {
        $output.Add("memory=${Gigabytes}GB")
        $wroteMemory = $true
    }
    if (-not $wroteMemory) {
        if ($output.Count -gt 0 -and $output[$output.Count - 1].Trim() -ne "") {
            $output.Add("")
        }
        $output.Add("[wsl2]")
        $output.Add("memory=${Gigabytes}GB")
    }
    Write-Utf8NoBom $path (($output -join "`n") + "`n")
}

function Set-DockerMemory([int]$Gigabytes) {
    # Docker Desktop with the WSL2 backend derives RAM from %UserProfile%\
    # .wslconfig, not from MemoryMiB in settings-store.json.
    try {
        Set-WslConfigMemory $Gigabytes
        $wslConfig = Join-Path $env:USERPROFILE ".wslconfig"
        Write-Step "updated $wslConfig (memory=${Gigabytes}GB); restarting WSL"
        & wsl --shutdown *> $null
        Start-Sleep -Seconds 5
        Start-DockerDesktop
        if (-not (Wait-Docker 300)) {
            Write-Step "Docker did not restart after the memory change"
            return $false
        }
        $raw = & docker info --format "{{.MemTotal}}" 2>$null
        $memGb = 0
        if ($raw) { $memGb = [math]::Round([int64]$raw / 1GB, 1) }
        if ($memGb -gt 0 -and $memGb -lt ($Gigabytes * 0.9)) {
            Write-Step "Docker reports $memGb GB after the change; expected about $Gigabytes GB"
            return $false
        }
        if ($memGb -gt 0) { Write-Step "Docker memory: $memGb GB" }
        return $true
    } catch {
        Write-Step "could not change Docker memory programmatically: $_"
        return $false
    }
}

function Install-HostExporter {
    $version = "0.32.2"
    $msi = Join-Path $env:TEMP "windows_exporter-$version-amd64.msi"
    $url = "https://github.com/prometheus-community/windows_exporter/releases/download/v$version/windows_exporter-$version-amd64.msi"
    Write-Step "installing windows_exporter $version"
    try {
        Invoke-WebRequest -Uri $url -OutFile $msi -UseBasicParsing
        $process = Start-Process -FilePath "msiexec.exe" `
            -ArgumentList @("/i", "`"$msi`"", "/qn") -Wait -PassThru
        if ($process.ExitCode -ne 0) {
            Write-Step "windows_exporter installer exited with $($process.ExitCode)"
            return
        }
        Start-Service windows_exporter -ErrorAction SilentlyContinue
        Ensure-FirewallRule "Model Depot - windows_exporter" 9182
    } catch {
        Write-Step "windows_exporter install failed: $_"
    }
}

# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

$ScriptParams = $PSBoundParameters
Ensure-Admin

$existing = Read-DotEnv
$hostRamGb = [math]::Round((Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory / 1GB, 0)

if ([Environment]::OSVersion.Version.Build -lt 22000) {
    Fail "Windows 11 (build 22000+) is required for Docker Desktop + WSL2 GPU."
}

Write-Step "repository: $RepoRoot"
Write-Step "host RAM: $hostRamGb GB"
if (-not $Resume) {
    $cpu = Get-CimInstance Win32_Processor | Select-Object -First 1
    $hypervisor = $false
    try { $hypervisor = [bool](Get-CimInstance Win32_ComputerSystem).HypervisorPresent } catch { }
    if ($cpu.VirtualizationFirmwareEnabled -eq $false -and -not $hypervisor) {
        Fail "Virtualization is disabled in BIOS/UEFI. Enable VT-x/AMD-V, then rerun."
    }
}

# --- model directory -------------------------------------------------------
if (-not $ModelsDir) {
    if ($existing.ContainsKey("MODELS_DIR")) { $ModelsDir = $existing["MODELS_DIR"] } else { $ModelsDir = "./models" }
}
$ModelsDir = $ModelsDir.Replace("\", "/")
$modelsPath = Resolve-HostPath $ModelsDir
New-Item -ItemType Directory -Force -Path $modelsPath | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $RepoRoot "config\data") | Out-Null

# --- WSL2 ------------------------------------------------------------------
if (-not $Resume) {
    $wslStatus = 0
    try {
        & wsl --status *> $null
        $wslStatus = $LASTEXITCODE
    } catch {
        $wslStatus = 1
    }

    if ($wslStatus -ne 0) {
        Write-Step "installing WSL2"
        try {
            & wsl --install --no-distribution
        } catch {
            Fail "wsl --install failed: $_"
        }
        if ($LASTEXITCODE -ne 0) {
            Fail "wsl --install failed. Enable virtualization and retry."
        }
        Write-Step "WSL2 installed; a reboot is required"
        Register-ResumeTask
        exit 0
    }

    try {
        & wsl --update *> $null
        & wsl --set-default-version 2 *> $null
    } catch {
        Fail "WSL2 is not usable: $_"
    }
}

# --- Docker Desktop --------------------------------------------------------
Refresh-Path
if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    Install-DockerDesktop
    Refresh-Path
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        Write-Step "Docker installed; sign out or reboot to finish"
        Register-ResumeTask
        exit 0
    }
}

if (-not (Wait-Docker 20)) {
    $dockerReady = $false
    for ($attempt = 1; $attempt -le 3; $attempt++) {
        Write-Step "starting Docker Desktop (attempt $attempt/3)"
        Start-DockerDesktop
        if (Wait-Docker 120) {
            $dockerReady = $true
            break
        }
    }
    if (-not $dockerReady) {
        if (-not $Resume) {
            Write-Step "Docker did not start; a reboot or sign-out may be required"
            Register-ResumeTask
            exit 0
        }
        Fail "Docker engine is not ready. Open Docker Desktop and check its status."
    }
}

# --- GPU and image ---------------------------------------------------------
$gpu = Get-GpuInfo
Write-Step "GPU: $($gpu.vendor) $($gpu.name) (driver major $($gpu.driver_major))"

if ($gpu.vendor -eq "nvidia") {
    Write-Step "checking GPU passthrough"
    & docker run --rm --gpus all nvidia/cuda:12.4.0-base-ubuntu22.04 nvidia-smi *> $null
    if ($LASTEXITCODE -ne 0) {
        Fail "GPU is not available inside Docker. Update the NVIDIA driver and ensure Docker Desktop uses WSL2."
    }
    Write-Step "GPU passthrough works"
} elseif ($gpu.vendor -eq "none") {
    Write-Step "no GPU detected; the stack will run CPU-only"
}

$imageTag = Resolve-Image $gpu
$imageRef = ""
if ($existing.ContainsKey("LLAMA_SWAP_IMAGE") -and $existing["LLAMA_SWAP_IMAGE"] -match "@sha256:") {
    $imageRef = $existing["LLAMA_SWAP_IMAGE"]
    Write-Step "keeping pinned image $imageRef"
    Pull-Image $imageRef
} else {
    Pull-Image $imageTag
    $digest = (& docker inspect --format "{{index .RepoDigests 0}}" $imageTag 2>$null | Select-Object -First 1)
    if ($digest) {
        $imageRef = $digest
    } else {
        $imageRef = $imageTag
    }
    Write-Step "image: $imageRef"
}

# --- memory ----------------------------------------------------------------
$memoryTarget = $MemoryGB
if ($memoryTarget -le 0) {
    $memoryTarget = [math]::Floor($hostRamGb * 0.8)
}
$current = (& docker info --format "{{.MemTotal}}" 2>$null)
$currentGb = 0
if ($current) { $currentGb = [math]::Round([int64]$current / 1GB, 1) }
if ($currentGb -gt 0 -and $currentGb -lt $memoryTarget) {
    Write-Step "Docker memory is $currentGb GB; target is $memoryTarget GB"
    if ($ConfigureMemory) {
        if (-not (Set-DockerMemory $memoryTarget)) {
            Write-Step "set memory manually: Docker Desktop -> Settings -> Resources -> $memoryTarget GB"
        }
    } else {
        Write-Step "set memory manually: Docker Desktop -> Settings -> Resources -> $memoryTarget GB"
        Write-Step "or rerun with -ConfigureMemory (experimental)"
    }
} elseif ($currentGb -gt 0) {
    Write-Step "Docker memory: $currentGb GB"
}

# --- .env ------------------------------------------------------------------
$port = if ($existing.ContainsKey("LLAMA_SWAP_PORT")) { $existing["LLAMA_SWAP_PORT"] } else { "8080" }
$controlPort = if ($existing.ContainsKey("CONTROL_PORT")) { $existing["CONTROL_PORT"] } else { "9095" }
$captureBufferMb = if ($existing.ContainsKey("CAPTURE_BUFFER_MB") -and $existing["CAPTURE_BUFFER_MB"]) { $existing["CAPTURE_BUFFER_MB"] } else { "0" }
$captureRetentionHours = if ($existing.ContainsKey("CAPTURE_RETENTION_HOURS") -and $existing["CAPTURE_RETENTION_HOURS"]) { $existing["CAPTURE_RETENTION_HOURS"] } else { "24" }
$swapPublicUrl = if ($existing.ContainsKey("LLAMA_SWAP_PUBLIC_URL")) { $existing["LLAMA_SWAP_PUBLIC_URL"] } else { "" }
$apiKey = if ($existing.ContainsKey("API_KEY") -and $existing["API_KEY"]) { $existing["API_KEY"] } else { New-Secret }
$grafanaPassword = if ($existing.ContainsKey("GRAFANA_ADMIN_PASSWORD") -and $existing["GRAFANA_ADMIN_PASSWORD"]) { $existing["GRAFANA_ADMIN_PASSWORD"] } else { New-Secret }
if (-not $PSBoundParameters.ContainsKey("StopScope") -and $existing.ContainsKey("STOP_SCOPE")) {
    $StopScope = $existing["STOP_SCOPE"]
}
if ($StopScope -notin @("stack", "docker", "all")) {
    $StopScope = "stack"
}

$envLines = @(
    "# Generated by bootstrap.ps1. Machine-specific; do not commit.",
    "PLATFORM=windows",
    "RUNTIME=docker",
    "PUID=0",
    "PGID=0",
    "MODELS_DIR=$ModelsDir",
    "GPU_VENDOR=$($gpu.vendor)",
    "LLAMA_SWAP_IMAGE=$imageRef",
    "LLAMA_SWAP_PORT=$port",
    "CONTROL_PORT=$controlPort",
    "STOP_SCOPE=$StopScope",
    "API_KEY=$apiKey",
    "GRAFANA_ADMIN_PASSWORD=$grafanaPassword",
    "CAPTURE_BUFFER_MB=$captureBufferMb",
    "CAPTURE_RETENTION_HOURS=$captureRetentionHours",
    "LLAMA_SWAP_PUBLIC_URL=$swapPublicUrl",
    "MONITORING=on",
    "PROMETHEUS_PORT=9090",
    "GRAFANA_PORT=3000",
    "LOKI_PORT=3100",
    "CONTAINER_METRICS=auto"
)
Write-Utf8NoBom (Join-Path $RepoRoot ".env") (($envLines -join "`n") + "`n")
Write-Utf8NoBom (Join-Path $RepoRoot "config\api_key") $apiKey
Write-Step ".env written"

Ensure-FirewallRule "Model Depot API" ([int]$port)

if ($InstallHostExporter) {
    Install-HostExporter
}

# --- start -----------------------------------------------------------------
Write-Step "starting the stack"
& (Join-Path $RepoRoot "platforms\windows\server.ps1") start
if (-not $?) {
    Fail "server.ps1 start failed"
}

& (Join-Path $RepoRoot "platforms\windows\server.ps1") install-shortcuts

if ($Verify) {
    & (Join-Path $RepoRoot "platforms\windows\server.ps1") verify
    if (-not $?) { Fail "verify failed" }
}

Remove-ResumeTask
Write-Step "done"
Write-Step "API:   http://localhost:$port/v1"
Write-Step "UI:    http://localhost:$port/ui"
Write-Step "models: $ModelsDir"
Write-Step "add a model, then run: .\platforms\windows\server.ps1 refresh"
