$ErrorActionPreference = 'Stop'
$scriptPath = Join-Path $PSScriptRoot 'gotd-windows.ps1'
$tokens = $null
$parseErrors = $null
[void][System.Management.Automation.Language.Parser]::ParseFile($scriptPath, [ref]$tokens, [ref]$parseErrors)
if ($parseErrors.Count -gt 0) { throw ($parseErrors | Out-String) }
$source = Get-Content -Raw -LiteralPath $scriptPath
$required = @(
    "'validate', 'start', 'stop', 'status', 'whoami', 'folders', 'chats', 'history'",
    'socks5://127.0.0.1:',
    'DSHTargetBot',
    'gotd-cli',
    'gotd.cli.yaml',
    'runtime',
    'watch.jsonl',
    "'--output', 'json', 'watch'",
    'ProxyTCPReachable',
    'session_present',
    'WhatIfPreference',
    '$cliRoot = Join-Path $appRoot ''gotd-cli''',
    '$runtimeRoot = Join-Path $cliRoot ''runtime''',
    '$configPath = Join-Path $cliRoot ''gotd.cli.yaml''',
    '$sessionFiles = @(Get-ChildItem -LiteralPath $cliRoot',
    '$pidPath = Join-Path $runtimeRoot ''watch.pid''',
    '$logPath = Join-Path $runtimeRoot ''watch.jsonl''',
    'start requires -Peer',
    'unbounded account-wide watch is disabled',
    '$watchRunning = ($null -ne $ownedProcess)',
    'Get-OwnedWatchProcess',
    '$proc.CommandLine.Contains($configPath)',
    "'(?:^|\s)watch(?:\s|$)'"
)
foreach ($item in $required) {
    if (-not $source.Contains($item)) { throw "Required gotd safety/config item missing: $item" }
}
$forbidden = @(
    "'send'",
    "'reply'",
    "'delete'",
    "'forward'",
    "'upload'",
    "'invite'",
    "'ban'",
    "'subscribe'",
    'TYPESAFE_API_KEY',
    'TELEGRAM_API_HASH'
)
foreach ($item in $forbidden) {
    if ($source.Contains($item)) { throw "Forbidden CLI or credential path found: $item" }
}
if ($source -match "ValidateSet\([^\r\n]*'init'|ValidateSet\([^\r\n]*'login'|tg\.exe[^\r\n]*\s(init|login)\b") {
    throw 'Wrapper must reuse the active gotd config/session and must not initialize or start another login.'
}

$cli = Join-Path $env:LOCALAPPDATA 'DSHTargetBot\gotd-cli\tg.exe'
if (Test-Path -LiteralPath $cli) {
    $output = & $scriptPath validate -WhatIf
    if ($LASTEXITCODE -ne 0 -or ($output -join [Environment]::NewLine) -notmatch 'No gotd command was run') {
        throw 'WhatIf validation must return success without invoking gotd.'
    }
    $expectedConfig = Join-Path $env:LOCALAPPDATA 'DSHTargetBot\gotd-cli\gotd.cli.yaml'
    $expectedRuntime = Join-Path $env:LOCALAPPDATA 'DSHTargetBot\gotd-cli\runtime'
    $dryRunText = $output -join [Environment]::NewLine
    if (-not $dryRunText.Contains($expectedConfig) -or -not $dryRunText.Contains($expectedRuntime)) {
        throw 'WhatIf must point to the active QR config/session root and its runtime child directory.'
    }
    $status = & $scriptPath status -WhatIf
    if ($LASTEXITCODE -ne 0 -or ($status -join [Environment]::NewLine) -notmatch [regex]::Escape($expectedConfig)) {
        throw 'status WhatIf must use the shared QR config path.'
    }
}
$commandLine = Get-Command pwsh -ErrorAction Stop
$missingPeer = & $commandLine.Source -NoProfile -File $scriptPath start 2>&1
if ($LASTEXITCODE -eq 0 -or ($missingPeer -join [Environment]::NewLine) -notmatch 'start requires -Peer') {
    throw 'start without an explicit peer must fail closed.'
}
Write-Output 'gotd Windows offline checks passed.'
