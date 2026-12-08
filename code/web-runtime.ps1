param(
  [Parameter(Mandatory=$true)][ValidateSet('start','stop','status')][string]$Action,
  [string]$Python = 'python',
  [string]$Groups = (Join-Path $env:LOCALAPPDATA 'DSHTargetBot\gotd-cli\groups.json'),
  [string]$Cdp = 'http://127.0.0.1:9333'
)
$ErrorActionPreference = 'Stop'
$data = Join-Path $env:LOCALAPPDATA 'DSHTargetBot\web-runtime'
$runner = Join-Path $PSScriptRoot 'web_runtime.py'
if ($Action -eq 'status') { & $Python $runner status --data-dir $data --groups $Groups --cdp $Cdp; exit $LASTEXITCODE }
if ($Action -eq 'stop') { & $Python $runner stop --data-dir $data --groups $Groups --cdp $Cdp; exit $LASTEXITCODE }
$current = & $Python $runner status --data-dir $data --groups $Groups --cdp $Cdp | ConvertFrom-Json
if ($current.running) { Write-Output 'already running'; exit 0 }
$args = @($runner,'run','--data-dir',$data,'--groups',$Groups,'--cdp',$Cdp)
Start-Process -FilePath $Python -ArgumentList $args -WorkingDirectory $PSScriptRoot -WindowStyle Hidden | Out-Null
Start-Sleep -Milliseconds 500
$current = & $Python $runner status --data-dir $data --groups $Groups --cdp $Cdp | ConvertFrom-Json
if (-not $current.running) { throw 'Web runtime failed to acquire its single-instance lock.' }
Write-Output 'started'
