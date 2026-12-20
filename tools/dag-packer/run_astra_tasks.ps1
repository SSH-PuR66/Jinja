#requires -Version 5.1
[CmdletBinding()]
param(
    [string]$BundlesDir, [string]$AliasMap, [string]$Spec,
    [string]$ProxyUrl, [string]$Model = 'gpt-6.3-astra',
    [string]$Effort = 'medium', [string]$WorkerCmd,
    [switch]$DryRun, [switch]$SkipPassing, [switch]$ProbeRoutes
)
$ErrorActionPreference = 'Stop'
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (!(Test-Path -LiteralPath $python)) { $python = 'python' }
$options = @('-B', (Join-Path $PSScriptRoot 'astra_tasks.py'), '--model', $Model, '--effort', $Effort)
foreach ($name in 'BundlesDir','Spec','AliasMap','ProxyUrl','WorkerCmd') {
    if ($PSBoundParameters[$name]) {
        $options += @("--$name", $PSBoundParameters[$name])
    }
}
if ($DryRun) { $options += '--dry' }
if ($SkipPassing) { $options += '--skip' }
if ($ProbeRoutes) { $options += '--probe' }
& $python @options
exit $LASTEXITCODE
