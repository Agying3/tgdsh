[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [Parameter(Position = 0)]
    [ValidateSet('validate', 'init', 'login', 'start', 'stop', 'status', 'whoami', 'folders', 'chats', 'history')]
    [string]$Command = 'status',
    [ValidateRange(1, 65535)] [int]$ProxyPort = 10808,
    [string]$Peer
)
$ErrorActionPreference = 'Stop'
$appRoot = Join-Path $env:LOCALAPPDATA 'DSHTargetBot'
$gotdRoot = Join-Path $appRoot 'gotd'
$configPath = Join-Path $gotdRoot 'gotd.cli.yaml'
$pidPath = Join-Path $gotdRoot 'watch.pid'
$logPath = Join-Path $gotdRoot 'watch.jsonl'
$proxyUrl = 'socks5://127.0.0.1:{0}' -f $ProxyPort

function Find-TgCli {
    $installed = Join-Path $appRoot 'gotd-cli\tg.exe'
    if (Test-Path -LiteralPath $installed -PathType Leaf) { return $installed }
    $cmd = Get-Command tg.exe, tg -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($cmd) { return $cmd.Source }
    throw 'gotd/cli binary tg.exe was not found.'
}
function Test-ProxyListener {
    $client = [System.Net.Sockets.TcpClient]::new()
    try {
        $pending = $client.BeginConnect('127.0.0.1', $ProxyPort, $null, $null)
        if (-not $pending.AsyncWaitHandle.WaitOne(800)) { return $false }
        $client.EndConnect($pending)
        return $true
    } catch { return $false } finally { $client.Dispose() }
}
function Protect-GotdDirectory {
    New-Item -ItemType Directory -Path $gotdRoot -Force | Out-Null
    $identity = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
    & icacls $gotdRoot /inheritance:r /grant:r ('{0}:(OI)(CI)F' -f $identity) | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Could not restrict gotd data directory ACL.' }
}
function Get-OwnedWatchProcess {
    try {
        $watchPid = [int](Get-Content -Raw -LiteralPath $pidPath -ErrorAction Stop).Trim()
        $proc = Get-CimInstance Win32_Process -Filter ('ProcessId={0}' -f $watchPid) -ErrorAction Stop
        if ($proc -and $proc.ExecutablePath -and
            [System.IO.Path]::GetFullPath($proc.ExecutablePath) -ieq [System.IO.Path]::GetFullPath($script:tgExe) -and
            $proc.CommandLine.Contains($configPath) -and
            $proc.CommandLine -match '(?:^|\s)watch(?:\s|$)') { return $proc }
        return $null
    } catch { return $null }
}
function Assert-ValidPeer([string]$Value) {
    if ($Value -notmatch '^(?:@[A-Za-z0-9_]{5,32}|-100\d{5,}|\d{5,}|https://t\.me/[A-Za-z0-9_]{5,32})$') {
        throw 'Peer must be a Telegram username, numeric peer id, or t.me username link.'
    }
}

$script:tgExe = Find-TgCli
$proxyReady = if ($WhatIfPreference) { $false } else { Test-ProxyListener }
$sessionFiles = @(Get-ChildItem -LiteralPath $gotdRoot -Filter 'gotd.session.*.json' -File -ErrorAction SilentlyContinue)
if ($WhatIfPreference) {
    Write-Output ('CLI={0}' -f $script:tgExe)
    Write-Output ('Config={0}' -f $configPath)
    Write-Output ('SessionDirectory={0}' -f $gotdRoot)
    Write-Output ('Proxy={0}' -f $proxyUrl)
    Write-Output ('ProxyTCPReachable={0}' -f $proxyReady)
    Write-Output ('Command={0}' -f $Command)
    Write-Output 'No gotd command was run.'
    exit 0
}

if ($Command -eq 'start') {
    if (-not $Peer) { throw 'start requires -Peer; unbounded account-wide watch is disabled.' }
    Assert-ValidPeer $Peer
}
if ($Command -eq 'history' -and $Peer) { Assert-ValidPeer $Peer }

switch ($Command) {
    'validate' {
        [pscustomobject]@{ cli=$script:tgExe; configured=(Test-Path -LiteralPath $configPath -PathType Leaf); session_present=($sessionFiles.Count -gt 0); proxy_tcp_reachable=$proxyReady; proxy=$proxyUrl } | ConvertTo-Json -Compress
        exit 0
    }
    'status' {
        $ownedProcess = Get-OwnedWatchProcess
        $ownedPid = if ($ownedProcess) { $ownedProcess.ProcessId } else { $null }
        $watchRunning = ($null -ne $ownedProcess)
        [pscustomobject]@{ configured=(Test-Path -LiteralPath $configPath -PathType Leaf); session_present=($sessionFiles.Count -gt 0); watch_running=$watchRunning; watch_pid=$ownedPid; proxy_tcp_reachable=$proxyReady; proxy=$proxyUrl; log=$logPath } | ConvertTo-Json -Compress
        exit 0
    }
    'init' {
        if (Test-Path -LiteralPath $configPath) { throw 'Existing gotd config will not be overwritten.' }
        if (-not $proxyReady) { throw ('No TCP listener at {0}; start v2rayN SOCKS5 inbound first.' -f $proxyUrl) }
        if ($PSCmdlet.ShouldProcess($configPath, 'Create isolated gotd config with loopback SOCKS5')) {
            Protect-GotdDirectory
            & $script:tgExe --config $configPath --proxy $proxyUrl init
            $code = $LASTEXITCODE
            if ($code -ne 0) { throw ('tg init failed: {0}' -f $code) }
            $identity = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
            & icacls $configPath /inheritance:r /grant:r ('{0}:F' -f $identity) | Out-Null
            if ($LASTEXITCODE -ne 0) { throw 'Could not restrict gotd config ACL.' }
        }
    }
    'login' {
        if (-not (Test-Path -LiteralPath $configPath)) { throw 'Run init first.' }
        if (-not $proxyReady) { throw 'SOCKS5 TCP listener is unavailable; login was not started.' }
        $matching = @(Get-CimInstance Win32_Process -Filter "Name='tg.exe'" -ErrorAction SilentlyContinue | Where-Object { $_.ExecutablePath -and [System.IO.Path]::GetFullPath($_.ExecutablePath) -ieq [System.IO.Path]::GetFullPath($script:tgExe) })
        if ($matching.Count -gt 0) { throw 'A gotd process is active; refusing to overlap its QR/login flow.' }
        if ($PSCmdlet.ShouldProcess($gotdRoot, 'Start isolated foreground gotd QR login')) {
            Protect-GotdDirectory
            & $script:tgExe --config $configPath --proxy $proxyUrl login 1>$null
            $code = $LASTEXITCODE
            if ($code -ne 0) { throw ('tg login failed: {0}' -f $code) }
        }
    }
    'start' {
        if (-not (Test-Path -LiteralPath $configPath)) { throw 'Run init first.' }
        if ($sessionFiles.Count -eq 0) { throw 'No private gotd session found; complete foreground login first.' }
        if (-not $proxyReady) { throw 'SOCKS5 TCP listener is unavailable; watch was not started.' }
        if (Get-OwnedWatchProcess) { Write-Output 'gotd watch is already running.'; exit 0 }
        $matching = @(Get-CimInstance Win32_Process -Filter "Name='tg.exe'" -ErrorAction SilentlyContinue | Where-Object { $_.ExecutablePath -and [System.IO.Path]::GetFullPath($_.ExecutablePath) -ieq [System.IO.Path]::GetFullPath($script:tgExe) })
        if ($matching.Count -gt 0) { throw 'A gotd process is active; refusing to overlap its session.' }
        if ($PSCmdlet.ShouldProcess('gotd watch', 'Start read-only Telegram event stream')) {
            Protect-GotdDirectory
            $cliArgs = @('--config', $configPath, '--proxy', $proxyUrl, '--output', 'json', 'watch')
            if ($Peer) { $cliArgs += $Peer }
            $proc = Start-Process -FilePath $script:tgExe -ArgumentList $cliArgs -WorkingDirectory $gotdRoot -RedirectStandardOutput $logPath -RedirectStandardError ($logPath + '.stderr') -WindowStyle Hidden -PassThru
            Set-Content -LiteralPath $pidPath -Value $proc.Id -Encoding ascii
            $identity = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
            & icacls $pidPath /inheritance:r /grant:r ('{0}:F' -f $identity) | Out-Null
            if ($LASTEXITCODE -ne 0) { throw 'Could not restrict watch PID ACL.' }
            Write-Output ('gotd watch started; pid={0}; log={1}' -f $proc.Id, $logPath)
        }
    }
    'stop' {
        $ownedProcess = Get-OwnedWatchProcess
        if (-not $ownedProcess) { Write-Output 'No owned gotd watch process is running.'; exit 0 }
        $watchPid = [int]$ownedProcess.ProcessId
        if ($PSCmdlet.ShouldProcess(('owned watch process {0}' -f $watchPid), 'Stop gotd event stream')) {
            Stop-Process -Id $watchPid
            Remove-Item -LiteralPath $pidPath -Force
            Write-Output 'gotd watch stopped.'
        }
    }
    'whoami' {
        if (-not $proxyReady) { throw 'SOCKS5 TCP listener is unavailable.' }
        & $script:tgExe --config $configPath --proxy $proxyUrl whoami
        exit $LASTEXITCODE
    }
    'folders' {
        if (-not $proxyReady) { throw 'SOCKS5 TCP listener is unavailable.' }
        & $script:tgExe --config $configPath --proxy $proxyUrl folders list
        exit $LASTEXITCODE
    }
    'chats' {
        if (-not $proxyReady) { throw 'SOCKS5 TCP listener is unavailable.' }
        & $script:tgExe --config $configPath --proxy $proxyUrl chats list
        exit $LASTEXITCODE
    }
    'history' {
        if (-not $Peer) { throw 'history requires -Peer and is read-only.' }
        if (-not $proxyReady) { throw 'SOCKS5 TCP listener is unavailable.' }
        & $script:tgExe --config $configPath --proxy $proxyUrl history $Peer
        exit $LASTEXITCODE
    }
}
