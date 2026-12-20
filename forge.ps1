param(
    [ValidateSet('demo','demo-cut','run','resume','status','verify','rollback','doctor','apply')]
    [string]$Action = 'demo',
    [string]$Plan,
    [ValidateRange(0,32)][int]$PauseAfter = 0
)
$ErrorActionPreference = 'Stop'
$cli = Join-Path $PSScriptRoot 'forge.py'
if ($Action -in @('run','apply')) {
    if (!$Plan) { throw 'A file path is required.' }
    & python -B -X utf8 $cli --pause-after $PauseAfter $Action $Plan
} else {
    & python -B -X utf8 $cli --pause-after $PauseAfter $Action
}
exit $LASTEXITCODE
