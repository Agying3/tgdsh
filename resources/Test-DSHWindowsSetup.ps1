[CmdletBinding()]
param(
    [switch]$RunPackageReadOnlyChecks,
    [string]$DshPackageRoot = (Join-Path $env:LOCALAPPDATA 'DSHTargetBot\dsh-npm\node_modules\@deepseek-ai\dsh')
)

$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path $PSScriptRoot -Parent
$initializer = Join-Path $PSScriptRoot 'Initialize-DSHHome.ps1'
$integrationDoc = Join-Path $repoRoot 'dsh\WINDOWS-INTEGRATION.md'
$deploymentDoc = Join-Path $repoRoot 'dsh\WINDOWS-DSH-NPM.md'
foreach ($path in @($initializer, $integrationDoc, $deploymentDoc)) {
    if (-not (Test-Path -LiteralPath $path)) { throw "Required deployment file is missing: $path" }
}

$scriptText = Get-Content -Raw -LiteralPath $initializer
foreach ($required in @('LOCALAPPDATA', 'profiles\web', 'overlays', 'windows-foundation-web.yml',
                        '0.2.2-rc.5', 'dump-default-config', 'Copy-Item', 'Test-Path')) {
    if (-not $scriptText.Contains($required)) { throw "Initializer is missing required guard or path: $required" }
}
foreach ($forbidden in @('SetEnvironmentVariable', 'TYPESAFE_API_KEY', 'Remove-Item', 'npm install')) {
    if ($scriptText.Contains($forbidden)) { throw "Initializer unexpectedly contains a side effect: $forbidden" }
}
if ($scriptText -notmatch 'if\s*\(-not\s*\(Test-Path\s+-LiteralPath\s+\$overlayPath\)\)') {
    throw 'Initializer must preserve an existing overlay instead of replacing it.'
}
$docText = Get-Content -Raw -LiteralPath $deploymentDoc
foreach ($required in @('dsh-home', '--profile sdk', '--profile headless', 'stdio JSON-RPC',
                        'TYPESAFE_API_KEY', 'pending', '源码版本')) {
    if (-not $docText.Contains($required)) { throw "Deployment documentation is missing: $required" }
}

if ($RunPackageReadOnlyChecks) {
    $manifest = Join-Path $DshPackageRoot 'package.json'
    $cli = Join-Path $DshPackageRoot 'lib\bin.js'
    if (-not (Test-Path -LiteralPath $manifest) -or -not (Test-Path -LiteralPath $cli)) {
        throw "Installed DSH package not found at $DshPackageRoot"
    }
    $package = Get-Content -Raw -LiteralPath $manifest | ConvertFrom-Json
    if ($package.version -ne '0.2.2-rc.5') { throw "Unexpected DSH version: $($package.version)" }
    $node = Get-Command node -ErrorAction Stop
    $env:DSH_HOME = Join-Path $env:TEMP 'dsh-deployment-test-isolated-home'
    $env:DSH_TELEMETRY_MODE = 'DISABLED'
    foreach ($args in @(@('--version'), @('--profile', 'headless', '--help'),
                        @('--profile', 'sdk', '--help'), @('--profile', 'sdk', '--dump-default-config'))) {
        & $node.Source $cli @args *> $null
        if ($LASTEXITCODE -ne 0) { throw "Read-only DSH CLI check failed: $($args -join ' ')" }
    }
}

Write-Output 'Windows DSH npm deployment checks passed.'
