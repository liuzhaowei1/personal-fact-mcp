param(
    [ValidateSet("start", "stop", "status", "restart", "logs")]
    [string]$Action = "status",
    [string]$ConfigPath = "",
    [int]$Port = 0,
    [int]$TailLines = 40
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
if (-not $ConfigPath) {
    $localCfg = Join-Path $ProjectRoot "config.local.toml"
    $sandboxCfg = Join-Path $ProjectRoot "config.sandbox.toml"
    if (Test-Path $localCfg) { $ConfigPath = $localCfg }
    elseif (Test-Path $sandboxCfg) { $ConfigPath = $sandboxCfg }
    else { $ConfigPath = Join-Path $ProjectRoot "config.example.toml" }
}
$PythonExe = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $PythonExe)) {
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if (-not $cmd) { throw "Python executable not found. Create .venv first." }
    $PythonExe = $cmd.Source
}
$CacheDir = Join-Path $ProjectRoot ".index_cache"
New-Item -ItemType Directory -Force -Path $CacheDir | Out-Null
$PidFile = Join-Path $CacheDir "server.pid"
$LogFile = Join-Path $CacheDir "server.log"

if ($Port -le 0) {
    try {
        $resolvedPort = (& $PythonExe -c "import sys; from fact_mcp.config import load_config; print(load_config(sys.argv[1]).server.listen_port)" $ConfigPath).Trim()
        if ($resolvedPort -match '^\d+$') { $Port = [int]$resolvedPort } else { $Port = 8795 }
    } catch {
        $Port = 8795
    }
}

function Get-SavedPid {
    if (-not (Test-Path $PidFile)) { return $null }
    $raw = (Get-Content $PidFile -Raw).Trim()
    if (-not $raw) { return $null }
    if ($raw -match '^\d+$') { return [int]$raw }
    try {
        $obj = $raw | ConvertFrom-Json
        if ($obj.pid) { return [int]$obj.pid }
    } catch {}
    return $null
}

function Test-FactMcpProcess([int]$PidVal) {
    try {
        $cim = Get-CimInstance Win32_Process -Filter "ProcessId = $PidVal" -ErrorAction SilentlyContinue
        if (-not $cim) { return $false }
        return ($cim.CommandLine -like "*fact_mcp.server*")
    } catch {
        return [bool](Get-Process -Id $PidVal -ErrorAction SilentlyContinue)
    }
}

function Get-HealthzPid([int]$TargetPort) {
    try {
        $resp = Invoke-RestMethod -Uri "http://127.0.0.1:$TargetPort/healthz" -TimeoutSec 1
        if ($resp.service -eq "personal-fact-mcp") { return [int]$resp.pid }
    } catch {}
    return $null
}

function Test-ServerRunning {
    $pidVal = Get-SavedPid
    if (-not $pidVal) { return $false }
    return (Test-FactMcpProcess $pidVal)
}

function Start-Server {
    if (Test-ServerRunning) {
        $pidVal = Get-SavedPid
        Write-Output "personal-fact-mcp already running (PID $pidVal, port $Port)."
        return
    }
    $existingHealth = Get-HealthzPid $Port
    if ($existingHealth) {
        throw "Another personal-fact-mcp instance (PID $existingHealth) is already listening on 127.0.0.1:$Port."
    }
    $escapedCfg = $ConfigPath.Replace('"', '\"')
    $argStr = "-m fact_mcp.server --config `"$escapedCfg`" --transport streamable-http --host 127.0.0.1 --port $Port"
    $p = Start-Process -FilePath $PythonExe -ArgumentList $argStr -WorkingDirectory $ProjectRoot -RedirectStandardOutput $LogFile -RedirectStandardError (Join-Path $CacheDir "server.err.log") -WindowStyle Hidden -PassThru
    $meta = @{ pid = $p.Id; port = $Port; cmd_hint = "fact_mcp.server" } | ConvertTo-Json -Compress
    Set-Content -Path $PidFile -Value $meta -Encoding Ascii -NoNewline
    for ($i = 0; $i -lt 60; $i++) {
        $hPid = Get-HealthzPid $Port
        if ($hPid -eq $p.Id) {
            Write-Output "personal-fact-mcp started (PID $($p.Id)) on http://127.0.0.1:$Port/mcp (config: $ConfigPath)"
            return
        }
        if ($p.HasExited) {
            Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
            throw "Server exited early (code $($p.ExitCode)). Check $LogFile and server.err.log."
        }
        Start-Sleep -Milliseconds 250
    }
    throw "Server (PID $($p.Id)) did not pass /healthz on 127.0.0.1:$Port within 15s."
}

function Stop-Server {
    $pidVal = Get-SavedPid
    if ($pidVal -and (Test-FactMcpProcess $pidVal)) {
        Stop-Process -Id $pidVal -Force -ErrorAction SilentlyContinue
        Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
        Write-Output "personal-fact-mcp stopped (PID $pidVal)."
    } else {
        Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
        Write-Output "personal-fact-mcp is not running (no matching fact_mcp.server PID)."
    }
}

switch ($Action) {
    "start"   { Start-Server }
    "stop"    { Stop-Server }
    "restart" { Stop-Server; Start-Server }
    "status"  {
        if (Test-ServerRunning) {
            $pidVal = Get-SavedPid
            $hPid = Get-HealthzPid $Port
            Write-Output "RUNNING (PID $pidVal, healthz_pid=$hPid, endpoint http://127.0.0.1:$Port/mcp)"
        } else {
            Write-Output "STOPPED"
            exit 1
        }
    }
    "logs"    {
        if (Test-Path $LogFile) { Get-Content $LogFile -Tail $TailLines } else { Write-Output "No log file at $LogFile" }
    }
}
