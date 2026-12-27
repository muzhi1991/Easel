$ErrorActionPreference = 'Stop'
# 不要用 $Profile：它是 PowerShell 的自动变量（当前用户的配置脚本路径），
# 覆写它会遮蔽自动变量，PSScriptAnalyzer 也会直接报警。
$ProfileName = 'easel'
$Root = Split-Path -Parent $PSScriptRoot
$LogFile = Join-Path $env:TEMP 'easel-gateway.log'
$ErrorLogFile = Join-Path $env:TEMP 'easel-gateway.error.log'
$ConfigDir = Join-Path $HOME ".openclaw-$ProfileName"

# 对原生命令做 stderr 重定向必须先把 ErrorActionPreference 降到 Continue：
# 本文件顶部是 'Stop'，而 PS 5.1 在 Stop 下会把原生命令 stderr 的每一行包成
# ErrorRecord 抛出 NativeCommandError —— 脚本级终止，轮不到读 $LASTEXITCODE。
function Invoke-NativeCapturePS([string]$Exe, [string[]]$Arguments) {
    $prev = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $out = (& $Exe @Arguments 2>&1 | Where-Object { $_ -isnot [System.Management.Automation.ErrorRecord] } | Out-String)
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prev
    }
    return [pscustomobject]@{ Ok = ($code -eq 0); Output = $out; Code = $code }
}

# ---- gateway 端口：问 Easel 的解析器，不要在这里再抄一份 ----------------------
# 这里曾经用 PowerShell 重新实现过一遍 OpenClaw 的 resolveGatewayPort（FNV-1a 哈希、
# 配置文件读取、环境变量优先级）。那样一来同一个端口就有三份独立实现：这里、
# easel/gateway_endpoint.py、以及 OpenClaw 自己。三份只要有一份跟不上版本变化就错配，
# 旧版 start 带 --force —— 错配的后果不是探不通，而是**杀掉占用那个端口的别人家
# gateway**（Linux 侧实测发生过：老版 OpenClaw 不认 profile 哈希端口、照旧绑 18789，
# --force 就把默认 profile 的健康进程干掉了）。单一真相源在 Python 那边，这里只负责问。
function Get-EaselPython {
    # 优先用项目内 venv：gateway.ps1 可能被 easel CLI 以外的方式调起，此时 PATH 上
    # 未必有正确的 python。回退链与 agents/sync.sh 一致。
    $venv = Join-Path $Root '.venv\Scripts\python.exe'
    if (Test-Path $venv) { return @($venv, @()) }
    $py = (Get-Command python -ErrorAction SilentlyContinue).Source
    if ($py) { return @($py, @()) }
    $pyLauncher = (Get-Command py -ErrorAction SilentlyContinue).Source
    if ($pyLauncher) { return @($pyLauncher, @('-3')) }
    return @($null, @())
}

$pyExe, $pyPre = Get-EaselPython
if (-not $pyExe) {
    Write-Error '[easel] 找不到 Python，无法解析 gateway 端口；请先运行 setup.ps1。'
    exit 1
}
# PS 5.1 按 [Console]::OutputEncoding 解码原生命令 stdout（中文系统是 OEM 936），
# 而 Python 输出 UTF-8；这里只取端口和启动预算，仍统一设好编码以免将来扩展时踩坑。
$prevEnc = [Console]::OutputEncoding
$prevPyPath = $env:PYTHONPATH
try {
    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
    $env:PYTHONPATH = $Root
    $probe = Invoke-NativeCapturePS $pyExe ($pyPre + @('-c',
        'from easel.gateway_endpoint import resolve_gateway_port; from easel.timeouts import gateway_start_timeout; print(resolve_gateway_port(), gateway_start_timeout())'))
} finally {
    [Console]::OutputEncoding = $prevEnc
    $env:PYTHONPATH = $prevPyPath
}
$Port = 0
$GatewayStartTimeoutSec = 0
if ($probe.Ok -and $probe.Output.Trim() -match '^([0-9]+) ([0-9]+)$') {
    [void][int]::TryParse($Matches[1], [ref]$Port)
    [void][int]::TryParse($Matches[2], [ref]$GatewayStartTimeoutSec)
}
if ($Port -le 0) {
    Write-Error "[easel] 无法解析 gateway 端口和启动超时（Python 探针退出码 $($probe.Code)），请检查 $pyExe 能否导入 easel.gateway_endpoint 和 easel.timeouts。"
    exit 1
}
if ($Port -gt 65535 -or $GatewayStartTimeoutSec -le 0) {
    Write-Error '[easel] Python 探针返回无效的 gateway 端口或启动超时，已取消操作。'
    exit 1
}
# 把解析结果**无条件**钉给 OpenClaw：gateway 进程只认 OPENCLAW_GATEWAY_PORT。
# 以前只在 EASEL_GATEWAY_PORT 显式设置时才透传，于是平时探测端口与实际绑定端口是
# 两份独立推导。无条件透传后两边同源，启动时也不允许强占其他进程的端口。
$env:OPENCLAW_GATEWAY_PORT = "$Port"

function Test-Gateway {
    try { Invoke-WebRequest "http://127.0.0.1:$Port/healthz" -UseBasicParsing -TimeoutSec 2 | Out-Null; return $true }
    catch { return $false }
}

function Test-EaselGatewayCommand([string]$CommandLine) {
    # Accept only the node entrypoint and argument order used by this launcher.
    # A quoted path may contain spaces. Never accept a second profile override.
    $node = '(?i:"(?:[^"]*[\\/])?node(?:\.exe)?"|(?:[^\s"]*[\\/])?node(?:\.exe)?)'
    $entry = 'openclaw(?:\.m?js|[\\/]dist[\\/]entry\.js)?'
    $scriptPath = '(?:"(?:[^"]*[\\/])?' + $entry + '"|(?:[^\s"]*[\\/])?' + $entry + ')'
    $name = [regex]::Escape($ProfileName)
    $value = '(?:"' + $name + '"|''' + $name + '''|' + $name + ')'
    $pattern = '^\s*' + $node + '\s+' + $scriptPath + '\s+--profile(?:\s+|=)' + $value +
               '\s+gateway(?:\s+run)?(?:\s+--(?:force|allow-unconfigured|bind\s+loopback))*\s*$'
    return $CommandLine -cmatch $pattern
}

function Get-GatewayProcess {
    Get-CimInstance Win32_Process -ErrorAction Stop -Filter "Name = 'node.exe'" |
        Where-Object { Test-EaselGatewayCommand $_.CommandLine }
}

function Get-GatewayListenerIds {
    try {
        $listeners = @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction Stop)
        return $listeners | Where-Object { $_.LocalPort -eq $Port -and $_.State -eq 'Listen' } |
            Select-Object -ExpandProperty OwningProcess -Unique
    } catch {
        # Match only the local endpoint, including bracketed IPv6.
        try {
            $rows = @(netstat.exe -ano)
            if ($LASTEXITCODE -ne 0) { throw "netstat exit $LASTEXITCODE" }
        } catch {
            Write-Warning "[easel] 无法查询端口 $Port 的监听进程，已取消停止。"
            exit 3
        }
        $owners = foreach ($row in $rows) {
            if ($row -match "^\s*TCP\s+\S+:$Port\s+\S+\s+LISTENING\s+(\d+)\s*$") {
                [int]$matches[1]
            }
        }
        return $owners | Sort-Object -Unique
    }
}

function Stop-Gateway {
    try { $candidates = @(Get-GatewayProcess) }
    catch {
        Write-Warning "[easel] 无法通过 CIM 查询端口 $Port 的 Gateway 候选进程，已取消停止。$_"
        exit 3
    }
    if ($candidates.Count -gt 1) {
        Write-Warning "[easel] 无法唯一确认 $ProfileName 的 Gateway 进程，已取消强制停止，请手动核对。"
        exit 3
    }
    $owners = @(Get-GatewayListenerIds)
    if (!$candidates.Count -and !$owners.Count) {
        Write-Host "[easel] 网关当前未运行（端口 $Port）。"
        return
    }
    $target = $candidates[0]
    if (!$target -or $owners.Count -ne 1 -or $owners[0] -ne $target.ProcessId) {
        Write-Warning "[easel] 无法确认 $ProfileName 的 Gateway 正在监听端口 $Port，已取消停止。"
        exit 3
    }
    try { $current = Get-CimInstance Win32_Process -ErrorAction Stop -Filter "ProcessId = $($target.ProcessId)" }
    catch {
        Write-Warning "[easel] 无法通过 CIM 复核端口 $Port 的 Gateway 进程，已取消停止。$_"
        exit 3
    }
    $owners = @(Get-GatewayListenerIds)
    if (!$current -or !$target.CreationDate -or $current.CreationDate -ne $target.CreationDate -or
        $current.CommandLine -cne $target.CommandLine -or $current.ProcessId -ne $target.ProcessId -or
        $owners.Count -ne 1 -or $owners[0] -ne $target.ProcessId) {
        Write-Warning "[easel] Gateway 进程或端口 $Port 的监听归属已变化，已取消停止。"
        exit 3
    }
    Stop-Process -Id $target.ProcessId -Force
    Write-Host '[easel] Gateway stopped'
}

switch ($args[0]) {
    'start' {
        if (Test-Gateway) { Write-Host '[easel] Gateway already running'; break }
        New-Item -ItemType Directory -Force -Path $ConfigDir | Out-Null
        Write-Host "[easel] Starting Easel gateway (profile: $ProfileName, port: $Port)..."
        $command = "openclaw --profile $ProfileName gateway run --allow-unconfigured --bind loopback"
        Start-Process powershell -ArgumentList '-NoProfile','-ExecutionPolicy','Bypass','-Command', $command `
            -WorkingDirectory $Root -RedirectStandardOutput $LogFile -RedirectStandardError $ErrorLogFile -WindowStyle Hidden | Out-Null
        $ready = $false
        $polls = [int]($GatewayStartTimeoutSec * 2)
        $startupWatch = [System.Diagnostics.Stopwatch]::StartNew()
        for ($i = 1; $i -le $polls -and -not $ready; $i++) {
            if ($startupWatch.Elapsed.TotalSeconds -ge $GatewayStartTimeoutSec) { break }
            if (Test-Gateway) { $ready = $true; break }
            if (($i % 20) -eq 0) {
                Write-Host "[easel] Gateway still starting... ($([int]$startupWatch.Elapsed.TotalSeconds)s)"
            }
            Start-Sleep -Milliseconds 500
        }
        if ($ready) { Write-Host '[easel] Gateway started' }
        else { Write-Error "Gateway 启动失败；请检查 $LogFile 和 $ErrorLogFile"; exit 1 }
    }
    'stop' { Stop-Gateway }
    'restart' { Stop-Gateway; Start-Sleep -Seconds 2; & $PSCommandPath start }
    'status' {
        if (Test-Gateway) { Write-Host "[easel] Gateway running (profile: $ProfileName, port: $Port)" }
        else { Write-Host "[easel] Gateway not running (profile: $ProfileName, port: $Port)" }
    }
    'logs' { Get-Content $LogFile -Wait }
    default { Write-Host 'Usage: gateway.ps1 {start|stop|restart|status|logs}'; exit 1 }
}
