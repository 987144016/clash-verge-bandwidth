param([string]$Python = 'python')

$ErrorActionPreference = 'Stop'
$sourceDirectory = $PSScriptRoot
$buildDirectory = Join-Path $sourceDirectory 'build'
$distDirectory = Join-Path $sourceDirectory 'dist'
$framework = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319'
$compiler = Join-Path $framework 'csc.exe'
$overlay = Join-Path $buildDirectory 'ClashClickSurface.exe'

if (-not (Test-Path -LiteralPath $compiler -PathType Leaf)) {
    throw 'The Windows x64 .NET Framework 4 C# compiler is required.'
}

$null = New-Item -ItemType Directory -Force -Path $buildDirectory
$references = @(
    'System.Drawing.dll'
    'System.Windows.Forms.dll'
    'WPF\UIAutomationClient.dll'
    'WPF\UIAutomationTypes.dll'
    'WPF\WindowsBase.dll'
) | ForEach-Object { '/reference:' + (Join-Path $framework $_) }

& $compiler /nologo /target:winexe /codepage:65001 "/out:$overlay" @references (Join-Path $sourceDirectory 'ClashClickSurface.cs')
if ($LASTEXITCODE -ne 0) {
    throw 'The Windows click surface could not be compiled.'
}

Push-Location -LiteralPath $sourceDirectory
try {
    & $Python -m PyInstaller --noconfirm --onefile --windowed --name ClashBandwidthSetup `
        --icon (Join-Path $sourceDirectory 'clash-bandwidth.ico') --add-binary "$overlay;." `
        --distpath $distDirectory --workpath $buildDirectory --specpath $buildDirectory `
        (Join-Path $sourceDirectory 'setup_entry.py')
    if ($LASTEXITCODE -ne 0) {
        throw 'The Windows installer could not be packaged.'
    }
    Get-Item -LiteralPath (Join-Path $distDirectory 'ClashBandwidthSetup.exe')
} finally {
    Pop-Location
}
