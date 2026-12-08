$ErrorActionPreference = 'Stop'
$script = Join-Path $PSScriptRoot 'start-telegram-web.ps1'
$tokens = $null
$errors = $null
[void][System.Management.Automation.Language.Parser]::ParseFile($script, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw ($errors | Out-String) }
$source = Get-Content -Raw -LiteralPath $script
foreach ($required in @('SupportsShouldProcess', 'telegram-web-profile', 'GetActiveTcpListeners',
    '--remote-debugging-port=9333', '--remote-debugging-address=127.0.0.1', 'https://web.telegram.org/k/')) {
    if (-not $source.Contains($required)) { throw "Missing: $required" }
}
foreach ($forbidden in @('Copy-Item', 'Remove-Item', '--headless', 'web_collector.py', 'send_message')) {
    if ($source.Contains($forbidden)) { throw "Unexpected operation: $forbidden" }
}
Write-Output 'Telegram Web launcher static checks passed.'
