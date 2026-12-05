param(
    [ValidateSet("start", "stop", "status", "restart")]
    [string]$Action = "status",
    [string]$ServerUrl = "http://127.0.0.1:8795",
    [string]$PythonPath = "",
    [string]$TokenFile = ""
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$DaemonScript = Join-Path $ProjectRoot "src\fact_mcp\approval_daemon_win.py"
$CacheDir = Join-Path $ProjectRoot ".index_cache"
New-Item -ItemType Directory -Force -Path $CacheDir | Out-Null
$PidFile = Join-Path $CacheDir "win_approval.pid"
if (-not $TokenFile) {
    $TokenFile = Join-Path $CacheDir "approval.token"
}
$StatusUrl = "$($ServerUrl.TrimEnd('/'))/internal/approval/status"

function Get-CurrentDesktopName {
    try {
        if (-not ("FactMcpDesktopProbe" -as [type])) {
            Add-Type -TypeDefinition @'
using System;
using System.Text;
using System.Runtime.InteropServices;
public static class FactMcpDesktopProbe {
    [DllImport("kernel32.dll")]
    private static extern uint GetCurrentThreadId();
    [DllImport("user32.dll")]
    private static extern IntPtr GetThreadDesktop(uint dwThreadId);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    private static extern bool GetUserObjectInformationW(IntPtr hObj, int nIndex, StringBuilder pvInfo, int nLength, out int lpnLengthNeeded);
    public static string GetName() {
        IntPtr hDesk = GetThreadDesktop(GetCurrentThreadId());
        if (hDesk == IntPtr.Zero) return "";
        StringBuilder sb = new StringBuilder(256);
        int needed = 0;
        if (!GetUserObjectInformationW(hDesk, 2, sb, 256, out needed)) return "";
        return sb.ToString();
    }
}
'@
        }
        return [FactMcpDesktopProbe]::GetName()
    } catch {
        return ""
    }
}

function Resolve-Pythonw {
    if ($PythonPath -and (Test-Path $PythonPath)) { return $PythonPath }
    $venvPyw = Join-Path $ProjectRoot ".venv\Scripts\pythonw.exe"
    if (Test-Path $venvPyw) { return $venvPyw }
    $cmd = Get-Command pythonw.exe -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $py = Get-Command py.exe -ErrorAction SilentlyContinue
    if ($py) {
        $resolved = (& $py.Source -3 -c "import pathlib, sys; p = pathlib.Path(sys.executable).with_name('pythonw.exe'); print(p if p.exists() else sys.executable)").Trim()
        if ($resolved -and (Test-Path $resolved)) { return $resolved }
    }
    $pyExe = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($pyExe) { return $pyExe.Source }
    throw "Unable to locate pythonw.exe or python.exe. Pass -PythonPath explicitly."
}

function Get-ApprovalHeaders {
    $headers = @{}
    if ($env:FACT_MCP_APPROVAL_TOKEN) {
        $headers["X-Approval-Token"] = $env:FACT_MCP_APPROVAL_TOKEN.Trim()
    } elseif (Test-Path $TokenFile) {
        $tok = (Get-Content $TokenFile -Raw).Trim()
        if ($tok) { $headers["X-Approval-Token"] = $tok }
    }
    return $headers
}

function Test-AgentConnected {
    try {
        $resp = Invoke-RestMethod -Uri $StatusUrl -Headers (Get-ApprovalHeaders) -TimeoutSec 2
        return ($resp.agent_connected -eq $true)
    } catch {
        return $false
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

function Test-DaemonProcess([int]$PidVal) {
    try {
        $cim = Get-CimInstance Win32_Process -Filter "ProcessId = $PidVal" -ErrorAction SilentlyContinue
        if (-not $cim) { return $false }
        return ($cim.CommandLine -like "*approval_daemon_win.py*")
    } catch {
        return [bool](Get-Process -Id $PidVal -ErrorAction SilentlyContinue)
    }
}

function Start-Daemon {
    if ($env:FACT_MCP_ALLOW_NON_DEFAULT_DESKTOP -ne "1") {
        $desk = Get-CurrentDesktopName
        if ($desk -and ($desk -ne "Default")) {
            throw "Current Windows desktop is '$desk' (not 'Default'). Approval dialogs would be invisible. Run this script from a normal interactive Windows PowerShell/Terminal (not from an IDE sandbox or background service)."
        }
    }
    if (Test-AgentConnected) {
        Write-Output "win-approval-daemon already connected to $StatusUrl"
        return
    }
    $pyw = Resolve-Pythonw
    $env:FACT_MCP_SERVER_URL = $ServerUrl
    $env:FACT_MCP_TOKEN_FILE = $TokenFile
    $escapedScript = $DaemonScript.Replace('"', '\"')
    $isPythonw = ([System.IO.Path]::GetFileName($pyw).ToLowerInvariant() -eq "pythonw.exe")
    if ($isPythonw) {
        $p = Start-Process -FilePath $pyw -ArgumentList "`"$escapedScript`"" -WorkingDirectory $env:TEMP -PassThru
    } else {
        $p = Start-Process -FilePath $pyw -ArgumentList "`"$escapedScript`"" -WorkingDirectory $env:TEMP -WindowStyle Hidden -PassThru
    }
    $meta = @{ pid = $p.Id; cmd_hint = "approval_daemon_win.py" } | ConvertTo-Json -Compress
    Set-Content -Path $PidFile -Value $meta -Encoding Ascii -NoNewline
    for ($i = 0; $i -lt 30; $i++) {
        if ($p.HasExited) {
            throw "win-approval-daemon exited early with code $($p.ExitCode). Check $env:TEMP\fact_mcp_approval_daemon.log"
        }
        if (Test-AgentConnected) {
            Write-Output "win-approval-daemon started (PID $($p.Id)) and connected to $StatusUrl"
            return
        }
        Start-Sleep -Milliseconds 200
    }
    throw "win-approval-daemon (PID $($p.Id)) did not connect to $StatusUrl within 6s (check token at $TokenFile)"
}

function Stop-Daemon {
    $pidVal = Get-SavedPid
    if ($pidVal -and (Test-DaemonProcess $pidVal)) {
        Stop-Process -Id $pidVal -Force -ErrorAction SilentlyContinue
        Write-Output "win-approval-daemon stopped (PID $pidVal)."
    } else {
        Write-Output "win-approval-daemon stopped (no matching daemon PID)."
    }
    Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
}

switch ($Action) {
    "start"   { Start-Daemon }
    "stop"    { Stop-Daemon }
    "restart" { Stop-Daemon; Start-Daemon }
    "status"  {
        if (Test-AgentConnected) {
            $pidVal = Get-SavedPid
            Write-Output "CONNECTED (PID $pidVal -> $StatusUrl)"
        } else {
            Write-Output "DISCONNECTED"
            exit 1
        }
    }
}
