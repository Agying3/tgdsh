param(
    [Parameter(Position = 0, Mandatory = $true)]
    [ValidateSet('init', 'start', 'stop', 'status')]
    [string]$Command
)

$ErrorActionPreference = 'Stop'
$Python = Get-Command py -ErrorAction SilentlyContinue
if ($Python) {
    & py -3 (Join-Path $PSScriptRoot 'windows_runtime.py') $Command
} else {
    & python (Join-Path $PSScriptRoot 'windows_runtime.py') $Command
}
exit $LASTEXITCODE
