#Requires -Version 5.1
<#
.SYNOPSIS
  Model Depot host controller for Windows.

.DESCRIPTION
  start | stop | status | refresh | doctor | verify | install-shortcuts | open-ui | logs

  Machine facts come from .env. Nothing here is specific to one server model.
#>
[CmdletBinding()]
param(
    [Parameter(Position = 0)]
    [ValidateSet("start", "stop", "stop-all", "status", "refresh", "doctor", "verify", "preflight", "install-shortcuts", "open-ui", "logs")]
    [string]$Command = "status",

    [Parameter(Position = 1)]
    [string]$Model = "",

    [switch]$WithMonitoring,
    [switch]$WithoutMonitoring,
    [int]$Swaps = 3,
    [switch]$Quick,
    [switch]$Json,
    [switch]$Force
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
Set-Location -LiteralPath $RepoRoot

function Write-Step([string]$Message) {
    Write-Host "[model-depot] $Message"
}

function Test-Admin {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Invoke-ElevatedScript([string]$Script) {
    $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($Script))
    try {
        $process = Start-Process -FilePath "powershell.exe" -Verb RunAs `
            -ArgumentList @("-NoProfile", "-ExecutionPolicy", "Bypass", "-EncodedCommand", $encoded) `
            -Wait -PassThru
        return ($process.ExitCode -eq 0)
    } catch {
        Write-Step "elevation cancelled or failed: $_"
        return $false
    }
}

function Stop-WithError([string]$Message) {
    Write-Host "[model-depot] ERROR: $Message" -ForegroundColor Red
    exit 1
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
            $key = $trim.Substring(0, $index).Trim()
            $value = $trim.Substring($index + 1).Trim()
            if ($value.Length -ge 2 -and $value.StartsWith('"') -and $value.EndsWith('"')) {
                $value = $value.Substring(1, $value.Length - 2)
            }
            $values[$key] = $value
        }
    }
    return $values
}

function Get-Config([string]$Key, [string]$Default) {
    if ($script:Config.ContainsKey($Key) -and $script:Config[$Key] -ne "") {
        return [string]$script:Config[$Key]
    }
    return $Default
}

function Resolve-RepoPath([string]$Path) {
    if ([System.IO.Path]::IsPathRooted($Path)) { return $Path }
    return (Join-Path $RepoRoot $Path)
}

function Write-Utf8NoBom([string]$Path, [string]$Text) {
    $encoding = [System.Text.UTF8Encoding]::new($false)
    [System.IO.File]::WriteAllText($Path, $Text, $encoding)
}

$script:Config = Read-DotEnv
$ModelsDir = Get-Config "MODELS_DIR" "./models"
$LlamaSwapPort = Get-Config "LLAMA_SWAP_PORT" "8080"
$ControlPort = Get-Config "CONTROL_PORT" "9095"
$StopScope = Get-Config "STOP_SCOPE" "stack"
$ApiKey = Get-Config "API_KEY" ""
$Monitoring = Get-Config "MONITORING" "on"

function Use-Monitoring {
    if ($WithoutMonitoring) { return $false }
    if ($WithMonitoring) { return $true }
    return $Monitoring -eq "on"
}

function Get-DetectedGpuVendor {
    if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) { return "nvidia" }
    try {
        $amd = Get-CimInstance Win32_VideoController |
            Where-Object { $_.Name -match "AMD|Radeon" } |
            Select-Object -First 1
        if ($amd) { return "amd" }
    } catch { }
    return "none"
}

function Invoke-Compose {
    param([string[]]$Arguments)

    if (-not (Test-Path -LiteralPath (Join-Path $RepoRoot ".env"))) {
        Stop-WithError ".env is missing. Run .\platforms\windows\bootstrap.ps1 first."
    }

    $composeArgs = @("compose", "--env-file", ".env", "-f", "compose.yaml")

    $gpuVendor = Get-Config "GPU_VENDOR" "auto"
    if ($gpuVendor -eq "auto") { $gpuVendor = Get-DetectedGpuVendor }
    if ($gpuVendor -eq "nvidia") {
        $composeArgs += @("-f", "compose.nvidia.yaml")
    } elseif ($gpuVendor -eq "amd" -and (Get-Config "PLATFORM" "windows") -eq "linux") {
        $composeArgs += @("-f", "compose.amd.yaml")
    }

    if (Use-Monitoring) { $composeArgs += @("--profile", "monitoring") }
    if ((Get-Config "CONTAINER_METRICS" "auto") -eq "cadvisor") {
        $composeArgs += @("--profile", "cadvisor")
    }

    if (-not $Arguments) { $Arguments = @() }
    $all = $composeArgs + $Arguments
    # PowerShell 5.1 with ErrorActionPreference=Stop can turn native stderr
    # progress from `docker compose build` into a terminating NativeCommandError
    # even when the command succeeds. Judge only by the exit code.
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        # Out-Host keeps native stdout out of this function's return value; the
        # exit code is the only thing callers should see.
        & docker @all | Out-Host
    } finally {
        $ErrorActionPreference = $previous
    }
    if ($LASTEXITCODE -ne 0) {
        throw "docker compose failed with exit code $LASTEXITCODE"
    }
}

function Ensure-Docker {
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        Stop-WithError "Docker is not installed. Run .\platforms\windows\bootstrap.ps1"
    }

    & docker info *> $null
    if ($LASTEXITCODE -eq 0) { return }

    $wslService = Get-Service -Name "wslservice" -ErrorAction SilentlyContinue
    if ($wslService -and $wslService.Status -ne "Running") {
        try { Start-Service -Name "wslservice" -ErrorAction Stop } catch {
            Write-Step "wslservice not started (admin may be required): $_"
        }
    }

    Write-Step "starting Docker Desktop"
    & docker desktop start *> $null
    if ($LASTEXITCODE -ne 0) {
        $exe = Join-Path $env:ProgramFiles "Docker\Docker\Docker Desktop.exe"
        if (-not (Test-Path -LiteralPath $exe)) {
            Stop-WithError "Docker Desktop is installed but could not be started."
        }
        Start-Process -FilePath $exe | Out-Null
    }

    $deadline = (Get-Date).AddSeconds(180)
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Seconds 3
        & docker info *> $null
        if ($LASTEXITCODE -eq 0) { return }
    }
    Stop-WithError "Docker engine did not become ready within 180 seconds."
}

function Get-DockerMemoryBytes {
    try {
        $raw = & docker info --format "{{.MemTotal}}" 2>$null
        if ($raw) { return [int64]$raw }
    } catch { }
    return [int64]0
}

function Write-Resources {
    $modelsPath = Resolve-RepoPath $ModelsDir
    New-Item -ItemType Directory -Force -Path $modelsPath | Out-Null
    New-Item -ItemType Directory -Force -Path (Join-Path $RepoRoot "config\data") | Out-Null

    $hostRam = [int64]0
    try { $hostRam = [int64](Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory } catch { }
    $dockerRam = Get-DockerMemoryBytes
    $budget = $hostRam
    if ($dockerRam -gt 0) { $budget = $dockerRam }
    if ($budget -gt 0) { $budget = [math]::Max([int64]0, $budget - 2GB) }

    $gpu = $null
    if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
        try {
            $line = (& nvidia-smi --query-gpu=name,memory.total,memory.free --format=csv,noheader,nounits 2>$null | Select-Object -First 1)
            if ($line) {
                $parts = $line -split ","
                if ($parts.Count -ge 3) {
                    $gpu = [ordered]@{
                        vendor             = "nvidia"
                        name               = $parts[0].Trim()
                        memory_total_bytes = [int64]([double]$parts[1].Trim() * 1MB)
                        memory_free_bytes  = [int64]([double]$parts[2].Trim() * 1MB)
                    }
                }
            }
        } catch { }
    }

    $data = [ordered]@{
        platform                    = "windows"
        memory_model                = "discrete"
        system_memory_total_bytes   = $hostRam
        system_memory_budget_bytes  = $budget
        accelerator                 = $gpu
    }
    $json = $data | ConvertTo-Json -Depth 5
    Write-Utf8NoBom (Join-Path $RepoRoot "config\resources.json") $json

    $targetsDir = Join-Path $RepoRoot "core\monitoring\prometheus\targets"
    New-Item -ItemType Directory -Force -Path $targetsDir | Out-Null
    $hostTarget = @"
- targets: ["host.docker.internal:9182"]
  labels:
    instance: windows-host
"@
    Write-Utf8NoBom (Join-Path $targetsDir "host.yml") $hostTarget

    Write-Utf8NoBom (Join-Path $RepoRoot "config\api_key") $ApiKey

    $gpuLabel = if ($gpu) { "$($gpu.name), $([math]::Round($gpu.memory_total_bytes / 1GB, 1)) GB" } else { "no NVIDIA GPU" }
    Write-Step "resources: RAM budget $([math]::Round($budget / 1GB, 1)) GB, GPU $gpuLabel"
}

function Wait-ForHealth {
    $uri = "http://localhost:$LlamaSwapPort/health"
    $deadline = (Get-Date).AddSeconds(120)
    while ((Get-Date) -lt $deadline) {
        try {
            Invoke-WebRequest -Uri $uri -UseBasicParsing -TimeoutSec 2 | Out-Null
            return
        } catch {
            Start-Sleep -Seconds 2
        }
    }
    Stop-WithError "llama-swap did not become healthy. Check: docker compose logs llama-swap"
}

function Invoke-Api {
    param(
        [string]$Method,
        [string]$Path,
        [object]$Body,
        [int]$TimeoutSec = 30
    )
    $headers = @{}
    if ($ApiKey) { $headers["Authorization"] = "Bearer $ApiKey" }
    $params = @{
        Method      = $Method
        Uri         = "http://localhost:$LlamaSwapPort$Path"
        Headers     = $headers
        TimeoutSec  = $TimeoutSec
        ErrorAction = "Stop"
    }
    if ($null -ne $Body) {
        $params["ContentType"] = "application/json"
        $params["Body"] = ($Body | ConvertTo-Json -Depth 10)
    }
    return Invoke-RestMethod @params
}

function Invoke-ControlApi {
    param(
        [string]$Method,
        [string]$Path,
        [object]$Body,
        [int]$TimeoutSec = 30
    )
    $params = @{
        Method      = $Method
        Uri         = "http://localhost:$ControlPort$Path"
        TimeoutSec  = $TimeoutSec
        ErrorAction = "Stop"
    }
    if ($null -ne $Body) {
        $params["ContentType"] = "application/json"
        $params["Body"] = ($Body | ConvertTo-Json -Depth 10)
    }
    return Invoke-RestMethod @params
}

function Start-Stack {
    Ensure-Docker
    Write-Resources
    Write-Step "building control image"
    Invoke-Compose -Arguments @("build", "control")
    Write-Step "rendering llama-swap config"
    Invoke-Compose -Arguments @("run", "--rm", "--no-deps", "control", "python", "scan.py", "--once")
    Write-Step "starting stack"
    Invoke-Compose -Arguments @("up", "-d", "--remove-orphans")
    Wait-ForHealth
    Write-Step "started"
    Show-Status
    return $true
}

function Test-ModelDepotPorts {
    $ports = @(8080, 9095, 3000, 9090, 3100, 9182, 8081)
    try {
        $listeners = @(Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue |
            Where-Object { $ports -contains [int]$_.LocalPort })
    } catch {
        Write-Step "port check unavailable: $_"
        return $true
    }
    if ($listeners.Count -eq 0) {
        Write-Step "no Model Depot ports are listening"
        return $true
    }
    $listening = ($listeners | ForEach-Object { [int]$_.LocalPort } | Sort-Object -Unique) -join ", "
    Write-Step "WARN: ports still listening: $listening"
    return $false
}

function Stop-Stack {
    $composeFailed = $false
    if (Test-Path -LiteralPath (Join-Path $RepoRoot ".env")) {
        & docker info *> $null
        if ($LASTEXITCODE -eq 0) {
            try {
                Invoke-Compose -Arguments @("down", "--remove-orphans")
            } catch {
                Write-Step "compose down: $_"
                $composeFailed = $true
            }
        } else {
            Write-Step "Docker is not running; compose stack is already stopped"
        }
    }

    if ($StopScope -in @("docker", "all")) {
        Write-Step "stopping Docker Desktop (STOP_SCOPE=$StopScope)"
        & docker desktop stop *> $null
        if ($LASTEXITCODE -ne 0) {
            Get-Process -Name "Docker Desktop" -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
        }
    }

    if ($StopScope -eq "all") {
        Write-Step "shutting down WSL (STOP_SCOPE=all)"
        & wsl --shutdown *> $null
    }

    Write-Step "stopped (scope: $StopScope)"
    Test-ModelDepotPorts | Out-Null
    return (-not $composeFailed)
}

function Stop-All {
    if (-not $Force) {
        Stop-WithError "stop-all stops Docker Desktop and WSL, including other projects. Rerun with -Force if that is intended."
    }

    $stackOk = Stop-Stack

    Write-Step "stopping Docker Desktop"
    & docker desktop stop *> $null
    if ($LASTEXITCODE -ne 0) {
        Get-Process -Name "Docker Desktop" -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
    }

    Write-Step "shutting down WSL"
    & wsl --shutdown *> $null

    $serviceScript = @'
$ErrorActionPreference = "Stop"
$failed = $false
$exporter = Get-Service -Name "windows_exporter" -ErrorAction SilentlyContinue
if ($exporter) {
    try {
        if ($exporter.Status -ne "Stopped") {
            Stop-Service -Name "windows_exporter" -Force -ErrorAction Stop
        }
        Set-Service -Name "windows_exporter" -StartupType Manual -ErrorAction Stop
        Write-Host "windows_exporter stopped; StartupType=Manual"
    } catch {
        Write-Host "windows_exporter: $_"
        $failed = $true
    }
}
$wsl = Get-Service -Name "wslservice" -ErrorAction SilentlyContinue
if ($wsl) {
    try {
        if ($wsl.Status -ne "Stopped") {
            Stop-Service -Name "wslservice" -Force -ErrorAction Stop
        }
        Set-Service -Name "wslservice" -StartupType Manual -ErrorAction Stop
        Write-Host "wslservice stopped; StartupType=Manual"
    } catch {
        Write-Host "wslservice: $_"
        $failed = $true
    }
}
if ($failed) { exit 1 }
'@
    if (Test-Admin) {
        & powershell.exe -NoProfile -ExecutionPolicy Bypass -Command $serviceScript
        $servicesOk = ($LASTEXITCODE -eq 0)
    } else {
        Write-Step "requesting admin for windows_exporter and wslservice"
        $servicesOk = Invoke-ElevatedScript $serviceScript
    }
    if (-not $servicesOk) {
        Write-Step "WARN: windows_exporter or wslservice could not be stopped; see the elevated log"
    }

    Write-Step "stopped everything: stack, Docker Desktop, WSL; services are Manual"
    Test-ModelDepotPorts | Out-Null
    return ($stackOk -and $servicesOk)
}

function Show-Status {
    try { Invoke-Compose -Arguments @("ps") } catch { Write-Step "compose status unavailable: $_" }

    try {
        $models = Invoke-Api -Method GET -Path "/v1/models"
        $ids = @($models.data | ForEach-Object { $_.id })
        Write-Step "models ($($ids.Count)): $($ids -join ', ')"
    } catch {
        Write-Step "models: endpoint not reachable"
    }

    try {
        $running = Invoke-Api -Method GET -Path "/running"
        $loaded = @($running.running | Where-Object { $_.state -eq "ready" } | ForEach-Object { $_.model })
        if ($loaded.Count -gt 0) {
            Write-Step "loaded: $($loaded -join ', ')"
        } else {
            Write-Step "loaded: none"
        }
    } catch { }

    Write-Step "llama-swap UI: http://localhost:$LlamaSwapPort/ui"
    Write-Step "control:      http://localhost:$ControlPort/"
    if (Use-Monitoring) {
        Write-Step "grafana:      http://localhost:$(Get-Config 'GRAFANA_PORT' '3000')/"
        Write-Step "prometheus:   http://localhost:$(Get-Config 'PROMETHEUS_PORT' '9090')/"
    }
}

function Update-ResourcesAndScan {
    Ensure-Docker
    Write-Resources
    Invoke-Compose -Arguments @("build", "control")
    Invoke-Compose -Arguments @("run", "--rm", "--no-deps", "control", "python", "scan.py", "--once")
    Write-Step "refresh complete"
}

function Test-ControlReadiness {
    try {
        Invoke-WebRequest -UseBasicParsing -Uri "http://localhost:$ControlPort/readyz" -TimeoutSec 5 | Out-Null
        Write-Host "  [ok] control ready (/readyz)" -ForegroundColor Green
        return 0
    } catch {
        $body = $_.ErrorDetails.Message
        if (-not $body -and $_.Exception.Response) {
            try {
                $reader = New-Object System.IO.StreamReader($_.Exception.Response.GetResponseStream())
                $body = $reader.ReadToEnd()
                $reader.Dispose()
            } catch { }
        }
        if ($body) {
            try {
                $data = $body | ConvertFrom-Json
                Write-Host "  [FAIL] control not ready: $($data.code)" -ForegroundColor Red
                foreach ($name in $data.checks.PSObject.Properties.Name) {
                    $check = $data.checks.$name
                    if (-not $check.ok) {
                        Write-Host "         ${name}: $($check.error)" -ForegroundColor Red
                    }
                }
                return 1
            } catch { }
        }
        Write-Host "  [WARN] control unreachable on :$ControlPort; run start" -ForegroundColor Yellow
        return 3
    }
}

function Test-Doctor {
    $fatal = 0
    Write-Step "doctor"

    if (-not (Test-Path -LiteralPath (Join-Path $RepoRoot ".env"))) {
        Write-Host "  [FAIL] .env missing" -ForegroundColor Red
        $fatal++
    } else {
        Write-Host "  [ok] .env present" -ForegroundColor Green
    }

    if (Get-Command docker -ErrorAction SilentlyContinue) {
        & docker info *> $null
        if ($LASTEXITCODE -eq 0) {
            Write-Host "  [ok] Docker engine reachable" -ForegroundColor Green
        } else {
            Write-Host "  [FAIL] Docker engine not reachable" -ForegroundColor Red
            $fatal++
        }
    } else {
        Write-Host "  [FAIL] docker not installed" -ForegroundColor Red
        $fatal++
    }

    $mem = Get-DockerMemoryBytes
    if ($mem -gt 0) {
        $memGb = [math]::Round($mem / 1GB, 1)
        if ($memGb -lt 8) {
            Write-Host "  [WARN] Docker memory is $memGb GB; CPU models may not fit" -ForegroundColor Yellow
        } else {
            Write-Host "  [ok] Docker memory $memGb GB" -ForegroundColor Green
        }
    }

    if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
        $gpu = (& nvidia-smi --query-gpu=name,memory.total --format=csv,noheader 2>$null | Select-Object -First 1)
        if ($gpu) {
            Write-Host "  [ok] GPU: $gpu" -ForegroundColor Green
        } else {
            Write-Host "  [WARN] nvidia-smi present but no GPU reported" -ForegroundColor Yellow
        }
    } else {
        Write-Host "  [WARN] nvidia-smi not found (CPU-only host?)" -ForegroundColor Yellow
    }

    if (-not $Quick) {
        Write-Step "checking GPU inside a container"
        & docker run --rm --gpus all nvidia/cuda:12.4.0-base-ubuntu22.04 nvidia-smi *> $null
        if ($LASTEXITCODE -eq 0) {
            Write-Host "  [ok] GPU passthrough works" -ForegroundColor Green
        } else {
            Write-Host "  [FAIL] GPU is not available inside Docker" -ForegroundColor Red
            $fatal++
        }
    }

    try {
        $listeners = Get-NetTCPConnection -LocalPort ([int]$LlamaSwapPort) -State Listen -ErrorAction SilentlyContinue
        if ($listeners) {
            Write-Host "  [WARN] port $LlamaSwapPort is already in use" -ForegroundColor Yellow
        } else {
            Write-Host "  [ok] port $LlamaSwapPort is free" -ForegroundColor Green
        }
    } catch { }

    $ready = Test-ControlReadiness
    if ($ready -eq 1) {
        $fatal++
    }

    $foreign = @()
    try {
        $foreign = @(& docker ps --format "{{.Names}}" 2>$null | Where-Object { $_ -and $_ -notmatch "model-depot" })
    } catch { }
    if ($foreign.Count -gt 0 -and $StopScope -ne "stack") {
        Write-Host "  [WARN] other containers are running and STOP_SCOPE=$StopScope" -ForegroundColor Yellow
        Write-Host "         stop will affect: $($foreign -join ', ')" -ForegroundColor Yellow
    }

    if (Use-Monitoring) {
        $svc = Get-Service -Name "windows_exporter" -ErrorAction SilentlyContinue
        if ($svc) {
            Write-Host "  [ok] windows_exporter service present" -ForegroundColor Green
        } else {
            Write-Host "  [WARN] windows_exporter not installed; host metrics will be empty" -ForegroundColor Yellow
        }
    }

    if (Test-Path -LiteralPath (Join-Path $RepoRoot "config\inventory.json")) {
        Write-Host "  [ok] inventory present" -ForegroundColor Green
    } else {
        Write-Host "  [WARN] inventory missing; run refresh" -ForegroundColor Yellow
    }

    if ($fatal -gt 0) {
        Write-Host "doctor found $fatal fatal issue(s)" -ForegroundColor Red
        exit 1
    }
    Write-Host "doctor: no fatal issues" -ForegroundColor Green
}

function Get-PreflightResult {
    param([string]$Id)
    $path = "/preflight/" + [uri]::EscapeDataString($Id)
    try {
        return Invoke-ControlApi -Method GET -Path $path -TimeoutSec 30
    } catch {
        $body = $_.ErrorDetails.Message
        if ($body) {
            try { return ($body | ConvertFrom-Json) } catch { }
        }
        throw
    }
}

function Show-Preflight {
    param([string]$Id, [switch]$AsJson)
    if (-not $Id) { Stop-WithError "usage: server.ps1 preflight <model-id> [-Json]" }
    try {
        $result = Get-PreflightResult $Id
    } catch {
        Stop-WithError "preflight failed: $_"
    }
    if ($AsJson) {
        $result | ConvertTo-Json -Depth 8
    } elseif ($result.ok) {
        Write-Host ("  [ok] {0}: {1}" -f $result.model, $result.message) -ForegroundColor Green
    } else {
        Write-Host ("  [FAIL] {0}: {1} - {2}" -f $result.model, $result.code, $result.message) -ForegroundColor Red
        foreach ($tip in @($result.suggestions)) {
            if ($tip) { Write-Host "         try: $tip" }
        }
    }
    if (-not $result.ok) { exit 2 }
}

function Test-Verify {
    Write-Step "verify"
    try {
        $models = Invoke-Api -Method GET -Path "/v1/models"
    } catch {
        Stop-WithError "cannot read /v1/models: $_"
    }

    $ids = @($models.data | ForEach-Object { $_.id })
    if ($ids.Count -eq 0) { Stop-WithError "no models are listed" }

    $failed = 0
    Write-Step "preflight"
    $runnable = @()
    foreach ($id in $ids) {
        try {
            $preflight = Get-PreflightResult $id
        } catch {
            Write-Host ("  [FAIL] {0}: preflight unavailable: {1}" -f $id, $_) -ForegroundColor Red
            $failed++
            continue
        }
        if (-not $preflight.ok) {
            Write-Host ("  [FAIL] {0}: {1} - {2}" -f $id, $preflight.code, $preflight.message) -ForegroundColor Red
            $failed++
            continue
        }
        $runnable += $id
    }
    if ($runnable.Count -eq 0) { Stop-WithError "preflight rejected every model" }
    $ids = $runnable
    Write-Step "models: $($ids.Count)"

    foreach ($id in $ids) {
        $body = @{
            model      = $id
            messages   = @(@{ role = "user"; content = "Reply with OK" })
            max_tokens = 1
            stream     = $false
        }
        $watch = [System.Diagnostics.Stopwatch]::StartNew()
        try {
            Invoke-Api -Method POST -Path "/v1/chat/completions" -Body $body -TimeoutSec 600 | Out-Null
            $watch.Stop()
            Write-Host ("  [ok] {0} cold start {1:n1}s" -f $id, $watch.Elapsed.TotalSeconds) -ForegroundColor Green
        } catch {
            $watch.Stop()
            Write-Host ("  [FAIL] {0} after {1:n1}s: {2}" -f $id, $watch.Elapsed.TotalSeconds, $_) -ForegroundColor Red
            $failed++
        }
    }

    Write-Step "swap test ($Swaps rounds)"
    for ($round = 0; $round -lt $Swaps; $round++) {
        $id = $ids[$round % $ids.Count]
        $body = @{
            model      = $id
            messages   = @(@{ role = "user"; content = "Say OK" })
            max_tokens = 1
            stream     = $false
        }
        try {
            Invoke-Api -Method POST -Path "/v1/chat/completions" -Body $body -TimeoutSec 600 | Out-Null
            Write-Host "  [ok] round $($round + 1): $id" -ForegroundColor Green
        } catch {
            Write-Host "  [FAIL] round $($round + 1) $id : $_" -ForegroundColor Red
            $failed++
        }
    }

    Write-Step "unload check"
    try {
        Invoke-Api -Method POST -Path "/api/models/unload" -TimeoutSec 60 | Out-Null
        Start-Sleep -Seconds 3
        $running = Invoke-Api -Method GET -Path "/running"
        $ready = @($running.running | Where-Object { $_.state -eq "ready" })
        if ($ready.Count -eq 0) {
            Write-Host "  [ok] no model is ready after unload" -ForegroundColor Green
        } else {
            Write-Host "  [FAIL] still ready: $($ready.model -join ', ')" -ForegroundColor Red
            $failed++
        }
    } catch {
        Write-Host "  [WARN] unload check failed: $_" -ForegroundColor Yellow
    }

    if ($failed -gt 0) {
        Write-Host "verify: $failed failure(s)" -ForegroundColor Red
        exit 1
    }
    Write-Host "verify: ok" -ForegroundColor Green
}

function Install-Shortcuts {
    $desktop = [Environment]::GetFolderPath("Desktop")
    $shell = New-Object -ComObject WScript.Shell

    function New-Shortcut([string]$Name, [string]$Arguments) {
        $path = Join-Path $desktop "$Name.lnk"
        $shortcut = $shell.CreateShortcut($path)
        $shortcut.TargetPath = "powershell.exe"
        $shortcut.Arguments = "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`" $Arguments"
        $shortcut.WorkingDirectory = $RepoRoot
        $shortcut.IconLocation = "shell32.dll,13"
        $shortcut.Save()
        Write-Step "shortcut: $path"
    }

    New-Shortcut "Model Depot - Start" "start"
    New-Shortcut "Model Depot - Stop" "stop"
    New-Shortcut "Model Depot - Status" "open-ui"
    New-Shortcut "Model Depot - Refresh" "refresh"
}

function Open-Ui {
    Start-Process "http://localhost:$LlamaSwapPort/ui"
}

function Show-Logs {
    Invoke-Compose -Arguments @("logs", "--tail", "200", "-f", "llama-swap", "control")
}

try {
    switch ($Command) {
        "start" { Start-Stack | Out-Null; exit 0 }
        "stop" { if (Stop-Stack) { exit 0 } else { exit 1 } }
        "stop-all" { if (Stop-All) { exit 0 } else { exit 1 } }
        "status" { Ensure-Docker; Show-Status }
        "refresh" { Update-ResourcesAndScan }
        "doctor" { Test-Doctor }
        "verify" { Test-Verify }
        "preflight" { Show-Preflight -Id $Model -AsJson:$Json }
        "install-shortcuts" { Install-Shortcuts }
        "open-ui" { Open-Ui }
        "logs" { Show-Logs }
    }
} catch {
    Write-Host "[model-depot] ERROR: $_" -ForegroundColor Red
    exit 1
}
