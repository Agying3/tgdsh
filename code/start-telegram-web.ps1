<#
.SYNOPSIS
Open Telegram Web in an independent Edge profile for manual sign-in.
.DESCRIPTION
Run with -WhatIf to inspect the executable, profile and launch arguments without
starting a browser. A listener on port 9333 prevents another launch; its owner
and profile are not assumed. Sign in manually in the browser window.
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param()

$ErrorActionPreference = 'Stop'
if (-not $env:LOCALAPPDATA) { throw 'LOCALAPPDATA is not set.' }
$profilePath = Join-Path $env:LOCALAPPDATA 'DSHTargetBot\telegram-web-profile'
$candidates = @(
    (Join-Path $env:LOCALAPPDATA 'Microsoft\Edge\Application\msedge.exe')
    (Join-Path $env:ProgramFiles 'Microsoft\Edge\Application\msedge.exe')
)
$programFilesX86 = [Environment]::GetEnvironmentVariable('ProgramFiles(x86)')
if ($programFilesX86) { $candidates += Join-Path $programFilesX86 'Microsoft\Edge\Application\msedge.exe' }
$edge = $candidates | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1
if (-not $edge) { throw 'Microsoft Edge was not found in its standard installation locations.' }

$arguments = @(
    ('--user-data-dir="{0}"' -f $profilePath),
    '--remote-debugging-port=9333',
    '--remote-debugging-address=127.0.0.1',
    '--no-first-run',
    'https://web.telegram.org/k/'
)
Write-Output "Edge: $edge"
Write-Output "Profile: $profilePath"
Write-Output "Arguments: $($arguments -join ' ')"

# Refuse any listening service, including one bound to all interfaces.
$listeners = [System.Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners()
if (@($listeners | Where-Object { $_.Port -eq 9333 }).Count -gt 0) {
    Write-Warning 'Port 9333 already has a listener. Check its identity before using it; no browser was started.'
    exit 2
}
if ($PSCmdlet.ShouldProcess($profilePath, 'Launch Edge with an independent Telegram Web profile')) {
    Start-Process -FilePath $edge -ArgumentList $arguments | Out-Null
    Write-Output 'Edge launch requested. Sign in manually if prompted.'
}
