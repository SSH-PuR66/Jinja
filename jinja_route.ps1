param(
    [Parameter(Mandatory)][ValidateSet("chatgpt","grants")][string]$Route,
    [switch]$Stream,
    [switch]$Worker,
    [ValidatePattern('^gpt-[a-z0-9.-]{1,64}$')][string]$Model
)
$ErrorActionPreference = "Stop"
$OutputEncoding = [Console]::InputEncoding = [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
if (!$Worker) { Set-Location -LiteralPath $PSScriptRoot }
$cliArgs = @("exec","--sandbox","read-only")
Remove-Item Env:CODEX_API_KEY,Env:OPENAI_BASE_URL,Env:OPENAI_API_BASE,Env:OPENAI_ADMIN_KEY -ErrorAction SilentlyContinue
if ($Route -eq "chatgpt") {
    $env:CODEX_HOME = Join-Path $HOME ".codex-desktop"
    Remove-Item Env:OPENAI_API_KEY -ErrorAction SilentlyContinue
    # Desktop injects its private resources folder into PATH. Normal terminals don't.
    $package = Get-AppxPackage -Name OpenAI.Codex -ErrorAction SilentlyContinue |
        Sort-Object Version -Descending | Select-Object -First 1
    if ($package.InstallLocation) {
        $exe = Join-Path $package.InstallLocation 'app\resources\codex.exe'
    }
    if (!$exe -or !(Test-Path -LiteralPath $exe -PathType Leaf)) {
        throw "Desktop Codex unavailable"
    }

} else {
    $env:CODEX_HOME = Join-Path $HOME ".codex"
    $exe = "$env:APPDATA\npm\codex.ps1"
    if (!$env:OPENAI_API_KEY) { throw "Grants key unavailable" }
}
if (!$Model) { $Model = "gpt-6.3-astra" }
if ($Model) {
    $catalog = Get-Content -Raw -Encoding UTF8 -LiteralPath (Join-Path $env:CODEX_HOME "models_cache.json") | ConvertFrom-Json
    $match = @($catalog.models | Where-Object {
        $_.slug -ceq $Model -and $_.supported_in_api -eq $true -and $_.visibility -in "list","hide"
    })
    if ($match.Count -ne 1) { throw "Model outside account catalog" }
    $cliArgs += @("-m",$Model)
}
if ($Stream) {
    $cliArgs = @("app-server","--listen","stdio://")
} else {
    if ($Worker) {
        if ($Route -ne "chatgpt") { throw "Worker must start a new desktop session" }
        $cliArgs += @(
            "--ephemeral",
            "-c", "features.memories=false",
            "-c", "memories.use_memories=false",
            "-c", "memories.generate_memories=false"
        )
    }
    $cliArgs += @("--json","--skip-git-repo-check","-")
}
if ($env:JINJA_CODEX_ARGS) {
    $extra = @($env:JINJA_CODEX_ARGS | ConvertFrom-Json)
    Remove-Item Env:JINJA_CODEX_ARGS
    foreach ($arg in $extra) {
        if ($arg -notin @("--enable","--disable","shell_snapshot","multi_agent","apps","web_search_request")) {
            throw "Unsupported CLI argument"
        }
    }
    $cliArgs += $extra
}
& $exe @cliArgs
exit $LASTEXITCODE
