[CmdletBinding()]
param(
    [string] $OutDir = (Join-Path $PSScriptRoot '..\..\bin'),
    [string] $IconPath = '',
    [string] $CacheDir = (Join-Path $PSScriptRoot '..\..\.build\WebView2')
)

$ErrorActionPreference = 'Stop'
$compiler = Join-Path $env:SystemRoot 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path -LiteralPath $compiler -PathType Leaf)) {
    throw 'Building Jinja requires the Windows .NET Framework C# compiler.'
}
if ($IconPath) { $IconPath = (Resolve-Path -LiteralPath $IconPath).Path }
$OutDir = (New-Item -ItemType Directory -Path $OutDir -Force).FullName
$CacheDir = (New-Item -ItemType Directory -Path $CacheDir -Force).FullName

# Pin and verify the WebView2 SDK. The browser runtime is supplied by Windows.
$version = '1.0.4402.50'
$expected = 'CE932A5FC2E49A050839434EEC3D31F8FF0B7CB8E2FFCC79CB541B256F4B1F2B'
$packageName = "microsoft.web.webview2.$version.nupkg"
$package = Join-Path $CacheDir $packageName
if (-not (Test-Path -LiteralPath $package -PathType Leaf)) {
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    $url = "https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/$version/$packageName"
    Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $package
}
if ((Get-FileHash -LiteralPath $package -Algorithm SHA256).Hash -ne $expected) {
    throw 'Cached WebView2 SDK checksum mismatch. Choose a clean cache directory and try again.'
}
Add-Type -AssemblyName System.IO.Compression.FileSystem
$entries = [ordered]@{
    'lib/net462/Microsoft.Web.WebView2.Core.dll'     = 'Microsoft.Web.WebView2.Core.dll'
    'lib/net462/Microsoft.Web.WebView2.WinForms.dll' = 'Microsoft.Web.WebView2.WinForms.dll'
    'runtimes/win-x64/native/WebView2Loader.dll'     = 'WebView2Loader.dll'
    'LICENSE.txt'                                   = 'WebView2-LICENSE.txt'
    'NOTICE.txt'                                    = 'WebView2-NOTICE.txt'
}
$zip = [IO.Compression.ZipFile]::OpenRead($package)
try {
    foreach ($entry in $entries.GetEnumerator()) {
        $file = $zip.GetEntry($entry.Key)
        if ($null -eq $file) { throw 'Incomplete WebView2 SDK.' }
        [IO.Compression.ZipFileExtensions]::ExtractToFile($file, (Join-Path $OutDir $entry.Value), $true)
    }
} finally {
    $zip.Dispose()
}

$exe = Join-Path $OutDir 'Jinja.exe'
$options = @(
    '/nologo', '/target:winexe', '/platform:x64', '/optimize+', '/codepage:65001',
    '/reference:System.dll', '/reference:System.Core.dll', '/reference:System.Drawing.dll',
    '/reference:System.Windows.Forms.dll',
    "/reference:$OutDir\Microsoft.Web.WebView2.Core.dll",
    "/reference:$OutDir\Microsoft.Web.WebView2.WinForms.dll",
    "/win32manifest:$PSScriptRoot\app.manifest", "/out:$exe"
)
if ($IconPath) { $options += "/win32icon:$IconPath" }
& $compiler @options "$PSScriptRoot\Jinja.cs"
if ($LASTEXITCODE -ne 0) { throw 'Jinja desktop compilation failed.' }
Write-Output "Built $exe"
