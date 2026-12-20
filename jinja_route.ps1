param(
    [Parameter(Mandatory)][ValidateSet("chatgpt","grants","pool")][string]$Route,
    [switch]$Stream,
    [switch]$Workspace,
    [switch]$Worker,
    [ValidateSet("low","medium","high","xhigh","max","ultra","persistent")][string]$Effort = "medium",
    [switch]$Login,
    [string]$PoolHome,
    [ValidatePattern('^gpt-[a-z0-9.-]{1,64}$')][string]$Model
)
$ErrorActionPreference = "Stop"
$OutputEncoding = [Console]::InputEncoding = [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
if ($Workspace -and (!$Stream -or $Route -ne "chatgpt")) { throw "Invalid workspace route" }
if (!$Worker -and !$Workspace) { Set-Location -LiteralPath $PSScriptRoot }
$cliArgs = @("exec","--sandbox","read-only")
Remove-Item Env:CODEX_API_KEY,Env:OPENAI_BASE_URL,Env:OPENAI_API_BASE,Env:OPENAI_ADMIN_KEY -ErrorAction SilentlyContinue
if ($Route -in "chatgpt","pool") {
    if ($Route -eq "pool") {
        # Pool profiles are only ever signed in here; the proxy runs them.
        $poolRoot = Join-Path $HOME ".codex-pool"
        if (!$Login -or !$PoolHome -or (Split-Path -Parent $PoolHome) -ne $poolRoot) { throw "Invalid pool profile" }
        $env:CODEX_HOME = $PoolHome
    } else {
        if ($Login) { throw "Login is for pool profiles" }
        $env:CODEX_HOME = Join-Path $HOME ".codex-desktop"
    }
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
if ($Worker -and ($Login -or $Stream)) { throw "Invalid worker mode" }
if ($Login) {
    & $exe login
    exit $LASTEXITCODE
}
if (!$Model) { $Model = "gpt-6.3-astra" }
if ($Model) {
    $catalog = Get-Content -Raw -Encoding UTF8 -LiteralPath (Join-Path $env:CODEX_HOME "models_cache.json") | ConvertFrom-Json
    $match = @($catalog.models | Where-Object {
        $_.slug -ceq $Model -and $_.supported_in_api -eq $true -and $_.visibility -in "list","hide"
    })
    if ($match.Count -ne 1) { throw "Model outside account catalog" }
    if ($Effort -notin $match[0].supported_reasoning_levels.effort) { throw "Unsupported model effort" }
    $cliArgs += @("-m",$Model)
}
if ($Stream) {
    $cliArgs = @("app-server","--listen","stdio://",
        "-c", ('model_reasoning_effort="' + $Effort + '"'),
        "-c", "features.memories=false", "-c", "memories.use_memories=false",
        "-c", "memories.generate_memories=false", "-c", "memories.dual_write=false",
        "-c", "memories.disable_on_external_context=true")
    if ($Workspace) { $cliArgs += @("--enable","multi_agent_v2") }
} else {
    if ($Worker) {
        if ($Route -ne "chatgpt") { throw "Worker must start a new desktop session" }
        $clean = $env:JINJA_WORKER_HOME
        if (!$clean -or (Get-ChildItem -Force -LiteralPath $clean)) { throw "Fresh worker home required" }
        $data = Get-Content -Raw -LiteralPath (Join-Path $env:CODEX_HOME "auth.json") | ConvertFrom-Json
        $data.PSObject.Properties.Remove("refresh_token")
        # A missing field makes Codex reject the profile. Never carry its original value.
        if ($data.tokens) { $data.tokens | Add-Member -NotePropertyName refresh_token -NotePropertyValue "" -Force }
        [IO.File]::WriteAllText((Join-Path $clean "auth.json"), ($data | ConvertTo-Json -Depth 50 -Compress), [Text.UTF8Encoding]::new($false))
        Remove-Variable data
        $env:CODEX_HOME = $clean
        $cliArgs += @(
            "-c", ('model_reasoning_effort="' + $Effort + '"'),
            "--ephemeral",
            "-c", "features.memories=false",
            "-c", "memories.use_memories=false",
            "-c", "memories.generate_memories=false",
            "-c", "memories.dual_write=false",
            "-c", "memories.disable_on_external_context=true",
            "-c", "project_doc_max_bytes=0"
        )
    }
    $cliArgs += @("--json","--skip-git-repo-check","-")
}
if ($env:JINJA_CODEX_ARGS) {
    $extra = @($env:JINJA_CODEX_ARGS | ConvertFrom-Json)
    Remove-Item Env:JINJA_CODEX_ARGS
    foreach ($arg in $extra) {
        if ($arg -notin @("--enable","--disable","shell_snapshot","multi_agent","apps","web_search_request","-c","memories.use_memories=false","memories.generate_memories=false")) {
            throw "Unsupported CLI argument"
        }
    }
    $cliArgs += $extra
}
& $exe @cliArgs
exit $LASTEXITCODE
