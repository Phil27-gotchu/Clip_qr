[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
$repo = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$tempRoot = Join-Path $env:LOCALAPPDATA "Temp\opencode"
if (-not (Test-Path $tempRoot -PathType Container)) {
    throw "Approved temp directory is unavailable: $tempRoot"
}

$runId = "clipqr-receive-build-{0}-{1}" -f (Get-Date -Format "yyyyMMdd-HHmmss"), ([guid]::NewGuid().ToString("N").Substring(0, 8))
$stageRoot = Join-Path $tempRoot $runId
$stage = Join-Path $stageRoot "source"
New-Item -ItemType Directory -Path $stage -ErrorAction Stop | Out-Null

# Copy only source/build inputs. This deliberately excludes .git, worktrees,
# build/dist, caches, and local configuration/secrets. The original checkout is
# only read; all build outputs and generated icons land in this unique stage.
foreach ($name in @(
    "clipqr", "ClipQR.cmd", "requirements-windows.txt", "LICENSE", "README.md",
    "clipqr_assets.py", "clipqr_gui.py", "clipqr_gui.pyw", "clipqr_lan.py",
    "clipqr_qr.py", "clipqr_style.py", "clipqr_tray.py", "clipqr_wifi.py",
    "tools\receive_package_hook.py"
)) {
    $destination = Join-Path $stage $name
    New-Item -ItemType Directory -Path (Split-Path $destination -Parent) -Force | Out-Null
    Copy-Item -LiteralPath (Join-Path $repo $name) -Destination $destination
}
foreach ($directory in @("packaging\windows", "resources\windows")) {
    $source = Join-Path $repo $directory
    if (Test-Path $source -PathType Container) {
        $destination = Join-Path $stage $directory
        New-Item -ItemType Directory -Path (Split-Path $destination -Parent) -Force | Out-Null
        Copy-Item -LiteralPath $source -Destination $destination -Recurse
    }
}
foreach ($module in Get-ChildItem -LiteralPath (Join-Path $repo "clipqr_receive") -Recurse -File -Filter "*.py") {
    $destination = Join-Path $stage $module.FullName.Substring($repo.Length + 1)
    New-Item -ItemType Directory -Path (Split-Path $destination -Parent) -Force | Out-Null
    Copy-Item -LiteralPath $module.FullName -Destination $destination
}

$requirements = Join-Path $stage "requirements-windows.txt"
$buildScript = Join-Path $stage "packaging\windows\build.ps1"
if (-not (Test-Path $requirements -PathType Leaf) -or -not (Test-Path $buildScript -PathType Leaf)) {
    throw "Staged source is missing required Windows build inputs."
}

$isccCandidates = @(
    (Join-Path ${env:ProgramFiles(x86)} "Inno Setup 6\ISCC.exe"),
    (Join-Path $env:ProgramFiles "Inno Setup 6\ISCC.exe"),
    (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe")
)
$isccCommand = Get-Command ISCC.exe -ErrorAction SilentlyContinue
$isccPath = if ($isccCommand) { $isccCommand.Source } else { $null }
if (-not $isccPath) {
    $isccPath = $isccCandidates | Where-Object { $_ -and (Test-Path $_ -PathType Leaf) } | Select-Object -First 1
}
$installerAvailable = [bool]$isccPath
if ($installerAvailable) {
    # build.ps1 also checks PATH and the x86 default. Expose an already
    # installed, verified standard-location compiler without installing it.
    $env:PATH = "$(Split-Path -Parent $isccPath);$env:PATH"
}
Write-Host "Staged build directory: $stage"
Write-Host "Inno Setup: $(if ($installerAvailable) { $isccPath } else { 'not found in PATH or standard locations' })"

$uv = Get-Command uv -ErrorAction Stop
$transcript = Join-Path $stageRoot "build.log"
$stderrLog = Join-Path $stageRoot "build.stderr.log"
Push-Location $stage
try {
    # Keep the requested isolated, no-project invocation intact.
    $buildProcess = Start-Process -FilePath $uv.Source -ArgumentList @(
        "run", "--isolated", "--no-project", "--python", "3.12",
        "--with-requirements", "requirements-windows.txt", "powershell",
        "-NoProfile", "-File", "packaging/windows/build.ps1",
        "-Target", "all", "-Version", "1.1.0"
    ) -WorkingDirectory $stage -PassThru -Wait `
        -RedirectStandardOutput $transcript -RedirectStandardError $stderrLog
    $buildExitCode = $buildProcess.ExitCode
} finally {
    Pop-Location
}

if (Test-Path $transcript) { Get-Content $transcript | Write-Host }
if (Test-Path $stderrLog) { Get-Content $stderrLog | Write-Host }
$portable = Test-Path (Join-Path $stage "dist\ClipQR-Portable-1.1.0-x64.zip") -PathType Leaf
$standalone = Test-Path (Join-Path $stage "dist\ClipQR-Standalone-1.1.0-x64.exe") -PathType Leaf
$appExe = Test-Path (Join-Path $stage "dist\ClipQR\ClipQR.exe") -PathType Leaf
$installer = Test-Path (Join-Path $stage "dist\ClipQR-Setup-1.1.0-x64.exe") -PathType Leaf
Write-Host "Smoke/build artifacts: app=$appExe standalone=$standalone portable=$portable (build exit $buildExitCode)"
Write-Host "Installer: $(if ($installer) { 'created' } elseif (-not $installerAvailable) { 'not built: Inno Setup unavailable' } else { 'not created; see build log' })"
Write-Host "Artifact paths: app=$(Join-Path $stage 'dist\ClipQR\ClipQR.exe'); standalone=$(Join-Path $stage 'dist\ClipQR-Standalone-1.1.0-x64.exe'); portable=$(Join-Path $stage 'dist\ClipQR-Portable-1.1.0-x64.zip')"

function Invoke-ReceivePackageSmoke {
    param(
        [Parameter(Mandatory = $true)][string]$Label,
        [Parameter(Mandatory = $true)][string]$Executable
    )
    $previousSmoke = $env:CLIPQR_RECEIVE_PACKAGE_SMOKE
    try {
        $env:CLIPQR_RECEIVE_PACKAGE_SMOKE = "1"
        $result = Start-Process -FilePath $Executable -ArgumentList "--smoke-test" -PassThru -Wait
        Write-Host "$Label Receive import/pin smoke: exit $($result.ExitCode) ($Executable)"
        return $result.ExitCode
    } finally {
        $env:CLIPQR_RECEIVE_PACKAGE_SMOKE = $previousSmoke
    }
}

$receiveSmokeResults = @{}
if ($appExe) {
    $receiveSmokeResults["onedir"] = Invoke-ReceivePackageSmoke "Onedir" (Join-Path $stage "dist\ClipQR\ClipQR.exe")
} else { Write-Host "Onedir Receive import/pin smoke: skipped (app executable missing)" }
if ($standalone) {
    $receiveSmokeResults["standalone"] = Invoke-ReceivePackageSmoke "Standalone" (Join-Path $stage "dist\ClipQR-Standalone-1.1.0-x64.exe")
} else { Write-Host "Standalone Receive import/pin smoke: skipped (executable missing)" }
if ($portable) {
    $portableSmokeRoot = Join-Path $stageRoot ("portable-smoke-" + [guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Path $portableSmokeRoot -ErrorAction Stop | Out-Null
    Expand-Archive -LiteralPath (Join-Path $stage "dist\ClipQR-Portable-1.1.0-x64.zip") -DestinationPath $portableSmokeRoot -ErrorAction Stop
    $portableExe = Join-Path $portableSmokeRoot "ClipQR.exe"
    if (-not (Test-Path $portableExe -PathType Leaf)) {
        throw "Extracted portable archive is missing ClipQR.exe: $portableSmokeRoot"
    }
    $receiveSmokeResults["portable"] = Invoke-ReceivePackageSmoke "Extracted portable" $portableExe
} else { Write-Host "Extracted portable Receive import/pin smoke: skipped (archive missing)" }
Write-Host "Package smoke actions: imports, pinned versions, and local relay framing; no network, Downloads, or clipboard access."
Write-Host "Build log: $transcript"
if ($buildExitCode -ne 0) { exit $buildExitCode }
if (-not ($appExe -and $standalone -and $portable)) {
    throw "Build reported success but one or more required smoke/portable artifacts are missing."
}
foreach ($kind in @("onedir", "standalone", "portable")) {
    if (-not $receiveSmokeResults.ContainsKey($kind)) { throw "$kind Receive package smoke did not run." }
    if ($receiveSmokeResults[$kind] -ne 0) { throw "$kind Receive package smoke failed with exit code $($receiveSmokeResults[$kind])." }
}
if (-not $installer) { throw "Build reported success but the requested installer artifact is missing." }
