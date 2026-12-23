[CmdletBinding()]
param(
    [ValidateSet("all", "portable", "installer")]
    [string]$Target = "all",
    [string]$Version = "0.0.0"
)

$ErrorActionPreference = "Stop"
$root = (Resolve-Path (Join-Path $PSScriptRoot "../..")).Path
Set-Location $root
$dist = Join-Path $root "dist"
$app = Join-Path $dist "ClipQR"

if ($Version -notmatch '^\d+\.\d+\.\d+$') {
    throw "Version must be numeric X.Y.Z without a leading v."
}
if (-not (Test-Path (Join-Path $root "clipqr_tray.py"))) {
    throw "clipqr_tray.py is required at the repository root."
}
if (-not [Environment]::Is64BitOperatingSystem) { throw "Windows x64 is required." }

New-Item -ItemType Directory -Force $dist | Out-Null
$stage = Join-Path $root "build/windows/stage"
New-Item -ItemType Directory -Force $stage | Out-Null
Copy-Item (Join-Path $root "clipqr") (Join-Path $stage "clipqr_module.py") -Force

@'
from pathlib import Path
from clipqr_tray import icon_image
image = icon_image(size=256, light_taskbar=True, active=False)
image.save(Path("packaging/windows/clipqr.ico"), format="ICO", sizes=[(16,16),(24,24),(32,32),(48,48),(64,64),(128,128),(256,256)])
'@ | python -
if ($LASTEXITCODE -ne 0) { throw "Could not generate the application icon." }

python -m PyInstaller --noconfirm --clean --distpath $dist --workpath (Join-Path $root "build/windows/pyinstaller") (Join-Path $PSScriptRoot "clipqr.spec")
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed." }

$exe = Join-Path $app "ClipQR.exe"
if (-not (Test-Path $exe)) { throw "PyInstaller did not produce $exe." }
$standalone = Join-Path $dist "ClipQR-Standalone-$Version-x64.exe"
Move-Item (Join-Path $dist "ClipQR-Standalone.exe") $standalone -Force
foreach ($binary in @($exe, $standalone)) {
    $smoke = Start-Process -FilePath $binary -ArgumentList "--smoke-test" -PassThru -Wait
    if ($smoke.ExitCode -ne 0) { throw "$binary smoke test failed with exit code $($smoke.ExitCode)." }
}

if ($Target -in @("all", "portable")) {
    $zip = Join-Path $dist "ClipQR-Portable-$Version-x64.zip"
    if (Test-Path $zip) { Remove-Item $zip -Force }
    Compress-Archive -Path (Join-Path $app "*") -DestinationPath $zip
}
if ($Target -in @("all", "installer")) {
    $iscc = Get-Command ISCC.exe -ErrorAction SilentlyContinue
    $isccPath = if ($iscc) { $iscc.Source } else { $null }
    if (-not $iscc) {
        $defaultIscc = Join-Path ${env:ProgramFiles(x86)} "Inno Setup 6\ISCC.exe"
        if (Test-Path $defaultIscc) { $isccPath = $defaultIscc }
    }
    if (-not $isccPath) { throw "Inno Setup 6 (ISCC.exe) is required to build the installer." }
    & $isccPath "/DAppVersion=$Version" "/DSourceDir=$app" "/DOutputDir=$dist" (Join-Path $PSScriptRoot "clipqr.iss")
    if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed." }
}

Write-Host "Build output: $app"
Write-Host $standalone
if ($Target -in @("all", "portable")) {
    $zip = Join-Path $dist "ClipQR-Portable-$Version-x64.zip"
    if (-not (Test-Path $zip)) { throw "Portable archive was not created: $zip" }
    Write-Host $zip
}
if ($Target -in @("all", "installer")) {
    $setup = Join-Path $dist "ClipQR-Setup-$Version-x64.exe"
    if (-not (Test-Path $setup)) { throw "Installer was not created: $setup" }
    Write-Host $setup
}
