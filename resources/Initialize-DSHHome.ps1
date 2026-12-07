[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [string]$DshHome,
    [string]$DshPackageRoot = (Join-Path $env:LOCALAPPDATA 'DSHTargetBot\dsh-npm\node_modules\@deepseek-ai\dsh')
)

$ErrorActionPreference = 'Stop'
if (-not $env:LOCALAPPDATA) {
    throw 'LOCALAPPDATA is not set; pass an explicit user-private DSH_HOME path.'
}
$DshHome = if ($DshHome) { $DshHome } else { Join-Path $env:LOCALAPPDATA 'DSHTargetBot\dsh-home' }
$resolved = [System.IO.Path]::GetFullPath($DshHome)
$localRoot = [System.IO.Path]::GetFullPath((Join-Path $env:LOCALAPPDATA 'DSHTargetBot'))
if (-not $resolved.StartsWith($localRoot + [System.IO.Path]::DirectorySeparatorChar,
        [System.StringComparison]::OrdinalIgnoreCase)) {
    throw 'DSH_HOME must be inside the current user LOCALAPPDATA\DSHTargetBot directory.'
}

$manifestPath = Join-Path $DshPackageRoot 'package.json'
$cliPath = Join-Path $DshPackageRoot 'lib\bin.js'
if (-not (Test-Path -LiteralPath $manifestPath) -or -not (Test-Path -LiteralPath $cliPath)) {
    throw "DSH package was not found at $DshPackageRoot. Install @deepseek-ai/dsh@0.2.2-rc.5 first."
}
$package = Get-Content -Raw -LiteralPath $manifestPath | ConvertFrom-Json
if ($package.version -ne '0.2.2-rc.5') {
    throw "This setup is validated for @deepseek-ai/dsh@0.2.2-rc.5; found $($package.version)."
}
$node = Get-Command node -ErrorAction SilentlyContinue
if (-not $node) { throw 'Node.js was not found on PATH.' }
$templatePath = Join-Path (Split-Path $PSScriptRoot -Parent) 'dsh\cordis.patch.yml'
if (-not (Test-Path -LiteralPath $templatePath)) { throw "Template not found: $templatePath" }
$profilePath = Join-Path $resolved 'profiles\web'
$overlayDir = Join-Path $resolved 'overlays'
$overlayPath = Join-Path $overlayDir 'windows-foundation-web.yml'

if ($PSCmdlet.ShouldProcess($resolved, 'Create private DSH_HOME and initialize web profile')) {
    New-Item -ItemType Directory -Path $resolved -Force | Out-Null
    $userName = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
    & icacls $resolved /inheritance:r /grant:r "${userName}:(OI)(CI)F" | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Could not restrict DSH_HOME permissions with icacls.' }
    $env:DSH_HOME = $resolved
    & $node.Source $cliPath --profile web --dump-default-config | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "DSH profile initialization failed with exit code $LASTEXITCODE." }
    if (-not (Test-Path -LiteralPath $overlayPath)) {
        New-Item -ItemType Directory -Path $overlayDir -Force | Out-Null
        Copy-Item -LiteralPath $templatePath -Destination $overlayPath
        & icacls $overlayPath /inheritance:r /grant:r "${userName}:F" | Out-Null
        if ($LASTEXITCODE -ne 0) { throw 'Could not restrict profile patch permissions with icacls.' }
    }
    Write-Output "DSH_HOME=$resolved"
    Write-Output "Profile: $profilePath"
    Write-Output "Overlay: $overlayPath"
    Write-Output 'Set DSH_HOME in each PowerShell session before launching DSH.'
}
