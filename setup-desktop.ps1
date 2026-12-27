<#
.SYNOPSIS
    Build the Windows desktop client and prepare Jinja's local environments.
.DESCRIPTION
    Run from the Jinja checkout with .\setup-desktop.ps1 -Shortcut -Start.
    Use -Python C:\Path\python.exe to select a Python 3.13+ installation.
    -BuildOnly leaves Python environments and proxy settings untouched.
    -CacheDir can point to the folder containing the pinned WebView2 SDK package.
    A separate installation selected by SSE_PROXY_HOME is never modified.
#>
[CmdletBinding()]
param(
    [string] $Python,
    [string] $CacheDir,
    [switch] $BuildOnly,
    [switch] $Shortcut,
    [switch] $Start
)

$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$bin = Join-Path $root 'bin'
$hostBuild = Join-Path $root 'desktop\host\build.ps1'
$desktopIcon = Join-Path $root 'desktop\media\jinja.ico'
$proxy = Join-Path $root 'sse-dev-proxy'

function Test-JinjaPython {
    param([string] $Executable)
    if (-not (Test-Path -LiteralPath $Executable -PathType Leaf)) { return $false }
    try {
        & $Executable -I -c 'import sys; sys.exit(sys.version_info < (3,13))' *> $null
        return $LASTEXITCODE -eq 0
    } catch { return $false }
}

function Find-JinjaPython {
    if ($Python) {
        $names = @($Python)
    } else {
        $names = @((Join-Path $root '.venv\Scripts\python.exe'), 'py.exe', 'python.exe')
    }
    foreach ($name in $names) {
        $command = Get-Command -Name $name -CommandType Application -ErrorAction SilentlyContinue |
            Select-Object -First 1
        if ($command -and (Test-JinjaPython $command.Source)) { return $command.Source }
    }
    throw 'Python 3.13 or newer is required. Pass -Python with the path to python.exe.'
}

function Initialize-JinjaEnvironment {
    param([string] $Folder, [string] $Manifest, [string] $Name)
    $venv = Join-Path $Folder '.venv'
    $interpreter = Join-Path $venv 'Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $venv)) {
        $base = Find-JinjaPython
        Write-Output "Creating the $Name environment."
        & $base -I -m venv $venv *> $null
        if ($LASTEXITCODE -ne 0) { throw "Could not create the $Name environment." }
    }
    if (-not (Test-JinjaPython $interpreter)) {
        throw "The existing $Name environment needs Python 3.13 or newer. No files were replaced."
    }

    # Check installed versions and markers against project dependency declarations.
    # Avoid packaging any local settings in a wheel or printing private pip URLs.
    $check = @'
import pathlib, subprocess, sys, tomllib
from importlib.metadata import PackageNotFoundError, version
from pip._vendor.packaging.requirements import Requirement
manifest = pathlib.Path(sys.argv[1])
data = manifest.read_text(encoding='utf-8-sig')
if manifest.name == 'pyproject.toml':
    specs = tomllib.loads(data)['project']['dependencies']
else:
    specs = [s.strip() for s in data.splitlines() if s.strip() and not s.lstrip().startswith('#')]
reqs = [Requirement(s) for s in specs]
def satisfied(req):
    if req.marker and not req.marker.evaluate():
        return True
    try:
        return req.specifier.contains(version(req.name), prereleases=True)
    except PackageNotFoundError:
        return False
pip = [sys.executable, '-I', '-m', 'pip', '--disable-pip-version-check', '--no-input']
def healthy():
    return all(map(satisfied, reqs)) and subprocess.call(pip + ['check']) == 0
if not healthy():
    subprocess.check_call(pip + ['install', '--only-binary=:all:', *specs])
    if not healthy():
        sys.exit(1)
'@
    Write-Output "Checking $Name dependencies."
    & $interpreter -I -B -c $check (Join-Path $Folder $Manifest) *> $null
    if ($LASTEXITCODE -ne 0) {
        throw "Could not prepare the $Name dependencies. Check Python, pip and package index access."
    }
}

function New-JinjaSetting {
    param([string] $Path, [string] $Content)
    if (Test-Path -LiteralPath $Path) { return }
    # CreateNew cannot truncate an existing file, even during concurrent setup.
    $file = [IO.File]::Open($Path, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
    try {
        $bytes = [Text.Encoding]::UTF8.GetBytes($Content + [Environment]::NewLine)
        $file.Write($bytes, 0, $bytes.Length)
    } finally { $file.Dispose() }
}

if (-not (Test-Path -LiteralPath $hostBuild -PathType Leaf)) {
    throw 'Place setup-desktop.ps1 at the Jinja checkout root alongside the desktop folder.'
}
if (-not $BuildOnly) {
    Initialize-JinjaEnvironment $root 'requirements.txt' 'Jinja'
    if ($env:SSE_PROXY_HOME) {
        Write-Output 'Using the external SSE proxy installation. Setup left it unchanged.'
    } elseif ((Test-Path -LiteralPath (Join-Path $proxy 'pyproject.toml') -PathType Leaf) -and
              (Test-Path -LiteralPath (Join-Path $proxy 'sse_dev_proxy\__main__.py') -PathType Leaf)) {
        Initialize-JinjaEnvironment $proxy 'pyproject.toml' 'SSE proxy'
        $placeholder = @'
# Inert starter. Configure an upstream and its environment variable before using /v1.
host: 127.0.0.1
port: 8787
upstream_url: http://127.0.0.1:1
upstream_api_key_env: JINJA_UNCONFIGURED_NO_UPSTREAM
outbound_header_policy:
  mode: allowlist
  allow: [content-type, accept]
  set:
    User-Agent: OpenAI/Python 1.68.2
'@
        New-JinjaSetting (Join-Path $proxy 'config.local.yaml') $placeholder
        New-JinjaSetting (Join-Path $proxy 'proxy_routes.json') '{"stateless":true,"no_downgrade":true,"astra_pool":[],"alt_pool":[]}'
        Write-Output 'Bundled proxy prepared. Existing settings were preserved. New installs have no enabled routes.'
    } else {
        Write-Output 'Desktop-only install. Use SSE_PROXY_HOME for a separate proxy installation.'
    }
}

$options = @{ OutDir = $bin }
if ($CacheDir) { $options.CacheDir = $CacheDir }
if (Test-Path -LiteralPath $desktopIcon -PathType Leaf) { $options.IconPath = $desktopIcon }
& $hostBuild @options
$exe = Join-Path $bin 'Jinja.exe'
if ($Shortcut) {
    $link = Join-Path ([Environment]::GetFolderPath('DesktopDirectory')) 'Jinja.lnk'
    if (Test-Path -LiteralPath $link) {
        Write-Output 'An existing Jinja desktop shortcut was left unchanged.'
    } else {
        $shell = New-Object -ComObject WScript.Shell
        $item = $shell.CreateShortcut($link)
        $item.TargetPath = $exe
        $item.IconLocation = "$exe,0"
        $item.WorkingDirectory = $root
        $item.Description = 'Open Jinja chat and SSE controls'
        $item.Save()
        Write-Output 'Created the Jinja desktop shortcut.'
    }
}
if ($Start) { Start-Process -FilePath $exe -WorkingDirectory $root }
