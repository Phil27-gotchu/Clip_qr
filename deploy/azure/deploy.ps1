[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$ResourceGroup,
    [Parameter(Mandatory = $true)][string]$ContainerApp,
    [Parameter(Mandatory = $true)][string]$ImageRepo,
    [string]$Tag = "",
    [switch]$DryRun,
    [switch]$Deploy,
    [string]$LiveUrl = "",
    [switch]$AllowDirty,
    [ValidateRange(5, 120)][int]$StartupTimeoutSeconds = 30,
    [ValidateRange(10, 900)][int]$LiveTimeoutSeconds = 180
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$requiredMobileFiles = @("index.html", "app.js", "style.css", "hash.js", "check.html", "check.js")
if ($DryRun -and $Deploy) { throw "Use either -DryRun or -Deploy." }

function Invoke-Native {
    param(
        [Parameter(Mandatory = $true)][string]$FilePath,
        [Parameter(Mandatory = $true)][string[]]$Arguments,
        [switch]$AllowFailure
    )
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $raw = & $FilePath @Arguments 2>&1
        $exitCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previous
    }
    $lines = @($raw | ForEach-Object { $_.ToString() })
    if (-not $AllowFailure -and $exitCode -ne 0) {
        $detail = ($lines -join [Environment]::NewLine)
        throw "$FilePath $($Arguments[0]) failed with exit code $exitCode. $detail"
    }
    return [pscustomobject]@{
        ExitCode = $exitCode
        Output   = $lines
    }
}

function Get-FileSha256 {
    param([Parameter(Mandatory = $true)][string]$Path)
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        $stream = [System.IO.File]::OpenRead($Path)
        try {
            $bytes = $sha.ComputeHash($stream)
        } finally {
            $stream.Dispose()
        }
    } finally {
        $sha.Dispose()
    }
    return ([System.BitConverter]::ToString($bytes).Replace("-", "").ToLowerInvariant())
}

function Invoke-CurlGet {
    param(
        [Parameter(Mandatory = $true)][string]$CurlPath,
        [Parameter(Mandatory = $true)][string]$Url,
        [Parameter(Mandatory = $true)][int]$TimeoutSeconds,
        [string]$OutputPath = ""
    )
    $curlArgs = @(
        "--silent", "--show-error", "--max-time", [string]$TimeoutSeconds,
        "--noproxy", "localhost,127.0.0.1,::1",
        "--write-out", "`n__CLIPQR_HTTP_CODE__%{http_code}"
    )
    if ($OutputPath) { $curlArgs += @("--output", $OutputPath) }
    $curlArgs += $Url
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $raw = & $CurlPath @curlArgs 2>&1
        $exitCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previous
    }
    $text = (@($raw | ForEach-Object { $_.ToString() }) -join "`n")
    if ($exitCode -ne 0) {
        return [pscustomobject]@{ Ok = $false; Status = 0; Body = ""; Error = "curl exited with code $exitCode" }
    }
    $marker = "__CLIPQR_HTTP_CODE__"
    $markerIndex = $text.LastIndexOf($marker)
    if ($markerIndex -lt 0) {
        return [pscustomobject]@{ Ok = $false; Status = 0; Body = ""; Error = "curl response did not include an HTTP status" }
    }
    $body = $text.Substring(0, $markerIndex)
    if ($body.EndsWith("`r`n")) {
        $body = $body.Substring(0, $body.Length - 2)
    } elseif ($body.EndsWith("`n")) {
        $body = $body.Substring(0, $body.Length - 1)
    }
    $statusText = $text.Substring($markerIndex + $marker.Length).Trim()
    if ($statusText -notmatch '^\d{3}$') {
        return [pscustomobject]@{ Ok = $false; Status = 0; Body = ""; Error = "curl returned an invalid HTTP status" }
    }
    return [pscustomobject]@{ Ok = $true; Status = [int]$statusText; Body = $body; Error = "" }
}

function Assert-VersionResponse {
    param(
        [Parameter(Mandatory = $true)][string]$Json,
        [Parameter(Mandatory = $true)][string]$MobileRoot,
        [Parameter(Mandatory = $true)][string]$ExpectedRevision,
        [Parameter(Mandatory = $true)][string]$Label
    )
    try {
        $document = $Json | ConvertFrom-Json -ErrorAction Stop
    } catch {
        throw "$Label /version returned invalid JSON."
    }
    if ($null -eq $document -or $document -isnot [System.Management.Automation.PSCustomObject]) {
        throw "$Label /version response must be a JSON object."
    }
    $proto = $document.PSObject.Properties["proto"]
    $build = $document.PSObject.Properties["build"]
    if ($null -eq $proto -or
        ($proto.Value -isnot [int] -and $proto.Value -isnot [long]) -or $proto.Value -ne 2) {
        throw "$Label /version does not identify protocol 2."
    }
    if ($null -eq $build -or $build.Value -cne $ExpectedRevision) {
        throw "$Label /version build does not match expected '$ExpectedRevision' (stale image)."
    }
    $filesProperty = $document.PSObject.Properties["files"]
    if ($null -eq $filesProperty -or $null -eq $filesProperty.Value) {
        throw "$Label /version response is missing the 'files' object."
    }
    $files = $filesProperty.Value
    if ($files -isnot [System.Management.Automation.PSCustomObject]) {
        throw "$Label /version 'files' must be a JSON object mapping file names to SHA-256 hex hashes."
    }
    $reported = @{}
    foreach ($entry in $files.PSObject.Properties) {
        $name = [string]$entry.Name
        if ($name -notmatch '^[A-Za-z0-9][A-Za-z0-9._-]*$') {
            throw "$Label /version reported an invalid mobile file name '$name'."
        }
        $value = $entry.Value
        $hash = $null
        if ($value -is [string]) {
            $hash = $value
        } elseif ($value -is [System.Management.Automation.PSCustomObject]) {
            $shaProperty = $value.PSObject.Properties["sha256"]
            if ($null -ne $shaProperty -and $shaProperty.Value -is [string]) {
                $hash = [string]$shaProperty.Value
            }
        }
        if ($null -eq $hash -or $hash -notmatch '^[0-9a-fA-F]{64}$') {
            throw "$Label /version hash for '$name' is not a 64-character SHA-256 hex string."
        }
        $reported[$name] = $hash.ToLowerInvariant()
    }
    foreach ($required in $requiredMobileFiles) {
        if (-not $reported.ContainsKey($required)) {
            throw "$Label /version is missing required mobile file '$required'."
        }
    }
    foreach ($name in @($reported.Keys)) {
        $localPath = Join-Path $MobileRoot $name
        if (-not (Test-Path -LiteralPath $localPath -PathType Leaf)) {
            throw "$Label /version reports '$name', which is not present in local mobile/."
        }
        $expected = Get-FileSha256 -Path $localPath
        if ($reported[$name] -ne $expected) {
            throw "$Label /version hash mismatch for '$name': remote=$($reported[$name]) local=$expected (stale or mismatched image)."
        }
    }
}

function Assert-ServedScripts {
    param(
        [Parameter(Mandatory = $true)][string]$CurlPath,
        [Parameter(Mandatory = $true)][string]$BaseUrl,
        [Parameter(Mandatory = $true)][string]$MobileRoot
    )
    # Compare response bytes, not PowerShell's decoded command output. A
    # correct /version response does not rule out a stale proxy/CDN script.
    $temporary = [System.IO.Path]::GetTempFileName()
    try {
        foreach ($name in @("app.js", "hash.js")) {
            $asset = Invoke-CurlGet -CurlPath $CurlPath -Url "$BaseUrl/$name" `
                -TimeoutSeconds 10 -OutputPath $temporary
            if (-not $asset.Ok -or $asset.Status -ne 200) {
                throw "$BaseUrl/$name could not be verified (HTTP $($asset.Status))."
            }
            $served = Get-FileSha256 -Path $temporary
            $expected = Get-FileSha256 -Path (Join-Path $MobileRoot $name)
            if ($served -ne $expected) {
                throw "$BaseUrl/$name does not match the local file (stale response)."
            }
        }
    } finally {
        Remove-Item -LiteralPath $temporary -Force
    }
}

function Test-LoopbackImage {
    param(
        [Parameter(Mandatory = $true)][string]$DockerPath,
        [Parameter(Mandatory = $true)][string]$CurlPath,
        [Parameter(Mandatory = $true)][string]$ImageRef,
        [Parameter(Mandatory = $true)][string]$RepoRoot,
        [Parameter(Mandatory = $true)][string]$GitSha,
        [Parameter(Mandatory = $true)][int]$StartupTimeoutSeconds
    )
    $listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, 0)
    $listener.Start()
    try {
        $port = ([System.Net.IPEndPoint]$listener.LocalEndpoint).Port
    } finally {
        $listener.Stop()
    }
    $containerName = "clipqr-smoke-" + [guid]::NewGuid().ToString("N").Substring(0, 12)
    $origin = "https://localhost:$port"
    $started = $false
    try {
        Invoke-Native -FilePath $DockerPath -Arguments @(
            "run", "--detach", "--name", $containerName,
            "--platform", "linux/amd64",
            "--publish", "127.0.0.1:${port}:8080",
            "--env", "CLIPQR_SIGNALING_ORIGIN=$origin",
            $ImageRef
        ) | Out-Null
        $started = $true
        $baseUrl = "http://localhost:$port"
        $deadline = (Get-Date).AddSeconds($StartupTimeoutSeconds)
        $healthy = $false
        $lastHealthProblem = "no response yet"
        while ((Get-Date) -lt $deadline) {
            $health = Invoke-CurlGet -CurlPath $CurlPath -Url "$baseUrl/healthz" -TimeoutSeconds 3
            if ($health.Ok -and $health.Status -eq 200 -and $health.Body.Trim() -eq "ok") {
                $healthy = $true
                break
            }
            if ($health.Ok) {
                $lastHealthProblem = "/healthz returned HTTP $($health.Status)."
            } else {
                $lastHealthProblem = "/healthz failed: $($health.Error)."
            }
            $state = Invoke-Native -FilePath $DockerPath -Arguments @("inspect", "--format", "{{.State.Status}}", $containerName) -AllowFailure
            if ($state.ExitCode -eq 0 -and (($state.Output -join "").Trim() -eq "exited")) {
                $logs = Invoke-Native -FilePath $DockerPath -Arguments @("logs", "--tail", "20", $containerName) -AllowFailure
                $tail = ($logs.Output -join [Environment]::NewLine)
                throw "Local smoke container exited before /healthz became ready. $tail"
            }
            Start-Sleep -Seconds 1
        }
        if (-not $healthy) {
            throw "Local smoke /healthz was not ready within $StartupTimeoutSeconds seconds: $lastHealthProblem"
        }
        $version = Invoke-CurlGet -CurlPath $CurlPath -Url "$baseUrl/version" -TimeoutSeconds 10
        if (-not $version.Ok) {
            throw "Local smoke GET /version failed: $($version.Error)"
        }
        if ($version.Status -eq 404) {
            throw "Local image does not expose GET /version (HTTP 404); refusing to treat the image as verifiable."
        }
        if ($version.Status -ne 200) {
            throw "Local smoke GET /version returned HTTP $($version.Status)."
        }
        $mobileRoot = Join-Path $RepoRoot "mobile"
        Assert-VersionResponse -Json $version.Body -MobileRoot $mobileRoot -ExpectedRevision $GitSha -Label "Local image"
        Assert-ServedScripts -CurlPath $CurlPath -BaseUrl $baseUrl -MobileRoot $mobileRoot
    } finally {
        if ($started) {
            Invoke-Native -FilePath $DockerPath -Arguments @("rm", "--force", $containerName) -AllowFailure | Out-Null
        }
    }
}

function Test-LiveEndpoint {
    param(
        [Parameter(Mandatory = $true)][string]$CurlPath,
        [Parameter(Mandatory = $true)][string]$BaseUrl,
        [Parameter(Mandatory = $true)][string]$MobileRoot,
        [Parameter(Mandatory = $true)][string]$GitSha,
        [Parameter(Mandatory = $true)][int]$TimeoutSeconds
    )
    $uri = $null
    if (-not [System.Uri]::TryCreate($BaseUrl, [System.UriKind]::Absolute, [ref]$uri)) {
        throw "Live smoke URL is not an absolute URI: $BaseUrl"
    }
    if ($uri.UserInfo) {
        throw "Live smoke URL must not contain credentials or userinfo."
    }
    if ($uri.Scheme -ne "https" -and -not ($uri.Scheme -eq "http" -and $uri.IsLoopback)) {
        throw "Live smoke URL must use https (plain http is allowed only for loopback)."
    }
    if ($uri.Query -or $uri.Fragment) {
        throw "Live smoke URL must not include a query string or fragment."
    }
    $base = $uri.GetLeftPart([System.UriPartial]::Path).TrimEnd("/")
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    $lastProblem = "no response yet"
    while ((Get-Date) -lt $deadline) {
        $health = Invoke-CurlGet -CurlPath $CurlPath -Url "$base/healthz" -TimeoutSeconds 10
        if (-not ($health.Ok -and $health.Status -eq 200 -and $health.Body.Trim() -eq "ok")) {
            if ($health.Ok) {
                $lastProblem = "/healthz returned HTTP $($health.Status)."
            } else {
                $lastProblem = "/healthz failed: $($health.Error)."
            }
            Start-Sleep -Seconds 2
            continue
        }
        $version = Invoke-CurlGet -CurlPath $CurlPath -Url "$base/version" -TimeoutSeconds 10
        if (-not $version.Ok) {
            $lastProblem = "/version failed: $($version.Error)."
            Start-Sleep -Seconds 2
            continue
        }
        if ($version.Status -eq 404) {
            throw "Live $base/version returned HTTP 404; the running image does not expose the required version endpoint."
        }
        if ($version.Status -ne 200) {
            $lastProblem = "/version returned HTTP $($version.Status)."
            Start-Sleep -Seconds 2
            continue
        }
        try {
            Assert-VersionResponse -Json $version.Body -MobileRoot $MobileRoot -ExpectedRevision $GitSha -Label "Live $base"
            Assert-ServedScripts -CurlPath $CurlPath -BaseUrl $base -MobileRoot $MobileRoot
            return
        } catch {
            $lastProblem = $_.Exception.Message
            Start-Sleep -Seconds 2
        }
    }
    throw "Live verification failed or remained stale after $TimeoutSeconds seconds: $lastProblem"
}

# Resolve repository paths and validate parameters.
foreach ($item in @(
    @("ResourceGroup", $ResourceGroup),
    @("ContainerApp", $ContainerApp),
    @("ImageRepo", $ImageRepo)
)) {
    if ([string]::IsNullOrWhiteSpace($item[1])) {
        throw "-$($item[0]) must not be empty."
    }
}
if ($ResourceGroup -match '[\r\n]' -or $ResourceGroup.StartsWith("-")) {
    throw "-ResourceGroup contains invalid characters."
}
if ($ContainerApp -notmatch '^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$' -or $ContainerApp.Length -gt 32) {
    throw "-ContainerApp must be a valid Azure Container Apps name (lowercase letters, digits, hyphens; max 32 characters)."
}
if ($ImageRepo -notmatch '^ghcr\.io/[a-z0-9](?:[a-z0-9._-]*[a-z0-9])?(?:/[a-z0-9](?:[a-z0-9._-]*[a-z0-9])?)+$') {
    throw "-ImageRepo must be a lowercase ghcr.io repository without a tag or digest, e.g. ghcr.io/owner/clipqr-signal."
}

$repoRoot = (Resolve-Path (Join-Path (Join-Path $PSScriptRoot "..") "..")).Path
$dockerfile = Join-Path (Join-Path $repoRoot "signaling") "Dockerfile"
$mobileRoot = Join-Path $repoRoot "mobile"
if (-not (Test-Path -LiteralPath $dockerfile -PathType Leaf)) {
    throw "Missing Dockerfile: $dockerfile"
}
foreach ($name in $requiredMobileFiles) {
    if (-not (Test-Path -LiteralPath (Join-Path $mobileRoot $name) -PathType Leaf)) {
        throw "Missing required mobile file: $(Join-Path $mobileRoot $name)"
    }
}

$dockerCommand = Get-Command docker -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $dockerCommand) { throw "docker is required to build and verify the signaling image." }
$gitCommand = Get-Command git -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $gitCommand) { throw "git is required to resolve the commit SHA." }
$curlCommand = Get-Command curl.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $curlCommand) {
    $curlCommand = Get-Command curl -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
}
if (-not $curlCommand) { throw "curl is required for loopback and live /healthz, /version checks." }
$dockerPath = $dockerCommand.Source
$gitPath = $gitCommand.Source
$curlPath = $curlCommand.Source

$previous = $ErrorActionPreference
$ErrorActionPreference = "Continue"
try {
    $shaRaw = & $gitPath -C $repoRoot rev-parse HEAD 2>$null
    $shaExit = $LASTEXITCODE
} finally {
    $ErrorActionPreference = $previous
}
if ($shaExit -ne 0) {
    throw "Could not resolve git HEAD in $repoRoot."
}
$gitSha = (@($shaRaw) -join "").Trim().ToLowerInvariant()
if ($gitSha -notmatch '^[0-9a-f]{40}$') {
    throw "Resolved git SHA is not a 40-character lowercase hex value: '$gitSha'."
}

if ([string]::IsNullOrWhiteSpace($Tag)) {
    $Tag = $gitSha
}
if ($Tag -notmatch '^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$') {
    throw "-Tag must be a valid Docker tag: letters, digits, '.', '_', '-' (max 128 characters, not starting with '.' or '-')."
}
$imageRef = "$ImageRepo`:$Tag"

# Refuse uncommitted image inputs so the SHA tag cannot silently misrepresent
# the contents of the image. -AllowDirty is only for local DryRun inspection.
$dirtyPaths = @(
    ".dockerignore",
    "signaling/Dockerfile",
    "signaling/requirements.txt",
    "signaling/server.py",
    "mobile",
    ":(exclude)mobile/node_modules"
)
$previous = $ErrorActionPreference
$ErrorActionPreference = "Continue"
try {
    $dirtyRaw = & $gitPath -C $repoRoot status --porcelain --untracked-files=all -- @dirtyPaths 2>$null
    $dirtyExit = $LASTEXITCODE
} finally {
    $ErrorActionPreference = $previous
}
if ($dirtyExit -ne 0) {
    throw "Could not inspect git status for image inputs."
}
$dirtyLines = @($dirtyRaw | Where-Object { -not [string]::IsNullOrWhiteSpace($_.ToString()) })
$isDirty = $dirtyLines.Count -gt 0
if ($isDirty) {
    if (-not $AllowDirty) {
        throw "Image inputs have uncommitted changes; commit them or rerun with -AllowDirty -DryRun for local inspection only."
    }
    if ($Deploy) {
        throw "-AllowDirty is only valid with -DryRun; refusing to push or deploy a dirty working tree."
    }
    Write-Warning "Working tree has uncommitted image inputs; building local SHA-tagged image for DryRun inspection only."
}

$azPath = $null
if ($Deploy) {
    $azCommand = Get-Command az -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $azCommand) { throw "Azure CLI (az) is required with -Deploy." }
    $azPath = $azCommand.Source
    Write-Host "Checking Azure CLI login and target container app..."
    $account = Invoke-Native -FilePath $azPath -Arguments @("account", "show", "--query", "id", "-o", "tsv", "--only-show-errors") -AllowFailure
    if ($account.ExitCode -ne 0 -or [string]::IsNullOrWhiteSpace(($account.Output -join ""))) {
        throw "Azure CLI is not authenticated; run 'az login' and ensure the containerapp extension is installed."
    }
    $appCheck = Invoke-Native -FilePath $azPath -Arguments @(
        "containerapp", "show", "--name", $ContainerApp, "--resource-group", $ResourceGroup,
        "--query", "name", "-o", "tsv", "--only-show-errors"
    ) -AllowFailure
    if ($appCheck.ExitCode -ne 0 -or [string]::IsNullOrWhiteSpace(($appCheck.Output -join ""))) {
        throw "Azure Container App '$ContainerApp' in resource group '$ResourceGroup' was not found or could not be read. Create it first; see deploy/azure/README.md."
    }
}

Write-Host "Git SHA: $gitSha"
Write-Host "Image: $imageRef"
Write-Host "Building linux/amd64 signaling image locally (no pull, labels pinned to commit)..."
Invoke-Native -FilePath $dockerPath -Arguments @("info", "--format", "{{.ServerVersion}}") | Out-Null
Invoke-Native -FilePath $dockerPath -Arguments @(
    "build", "--pull=false", "--platform", "linux/amd64",
    "-f", $dockerfile,
    "--build-arg", "GIT_SHA=$gitSha",
    "--build-arg", "VERSION=$Tag",
    "-t", $imageRef,
    $repoRoot
) | Out-Null

Write-Host "Running loopback-only smoke check (/healthz and /version)..."
Test-LoopbackImage -DockerPath $dockerPath -CurlPath $curlPath -ImageRef $imageRef -RepoRoot $repoRoot -GitSha $gitSha -StartupTimeoutSeconds $StartupTimeoutSeconds
Write-Host "Local smoke passed: /version hashes match local mobile/ files."

if (-not $Deploy) {
    if (-not [string]::IsNullOrWhiteSpace($LiveUrl)) {
        Write-Host "DryRun: live URL smoke skipped."
    }
    Write-Host "DryRun complete: skipped ghcr.io push, digest update, Azure login/update, and live smoke."
    exit 0
}

Write-Host "Pushing $imageRef to ghcr.io using existing Docker credentials..."
$push = Invoke-Native -FilePath $dockerPath -Arguments @("push", $imageRef) -AllowFailure
if ($push.ExitCode -ne 0) {
    $pushDetail = ($push.Output | Select-Object -Last 20) -join [Environment]::NewLine
    throw "docker push failed for $imageRef (exit $($push.ExitCode)). Ensure 'docker login ghcr.io' is authenticated with package write permission. $pushDetail"
}

$inspect = Invoke-Native -FilePath $dockerPath -Arguments @("image", "inspect", "--format", "{{json .RepoDigests}}", $imageRef)
$repoDigestsText = ($inspect.Output -join "").Trim()
try {
    $repoDigests = $repoDigestsText | ConvertFrom-Json -ErrorAction Stop
} catch {
    throw "Could not parse RepoDigests from local Docker image $imageRef."
}
$digest = $null
foreach ($entry in @($repoDigests)) {
    $entryText = [string]$entry
    if ($entryText -match ("^" + [regex]::Escape($ImageRepo) + "@(sha256:[0-9a-f]{64})$")) {
        $digest = $Matches[1]
    }
}
if ($null -eq $digest) {
    throw "Could not resolve a pushed sha256 digest for $ImageRepo from Docker RepoDigests."
}
$pinnedImage = "$ImageRepo@$digest"
Write-Host "Pinned image: $pinnedImage"

Write-Host "Updating container app '$ContainerApp' in '$ResourceGroup' by digest..."
$update = Invoke-Native -FilePath $azPath -Arguments @(
    "containerapp", "update", "--name", $ContainerApp, "--resource-group", $ResourceGroup,
    "--image", $pinnedImage, "--only-show-errors"
) -AllowFailure
if ($update.ExitCode -ne 0) {
    $updateDetail = ($update.Output | Select-Object -Last 15) -join [Environment]::NewLine
    throw "az containerapp update failed with exit code $($update.ExitCode). $updateDetail"
}
$verifyImage = Invoke-Native -FilePath $azPath -Arguments @(
    "containerapp", "show", "--name", $ContainerApp, "--resource-group", $ResourceGroup,
    "--query", "properties.template.containers[0].image", "-o", "tsv", "--only-show-errors"
)
$configuredImage = ($verifyImage.Output -join "").Trim()
if ($configuredImage -ne $pinnedImage) {
    throw "Container app image verification failed: expected '$pinnedImage', found '$configuredImage'."
}
Write-Host "Container app now references the immutable digest."

$baseUrl = $LiveUrl
if ([string]::IsNullOrWhiteSpace($baseUrl)) {
    $fqdnResult = Invoke-Native -FilePath $azPath -Arguments @(
        "containerapp", "show", "--name", $ContainerApp, "--resource-group", $ResourceGroup,
        "--query", "properties.configuration.ingress.fqdn", "-o", "tsv", "--only-show-errors"
    )
    $fqdn = ($fqdnResult.Output -join "").Trim()
    if ([string]::IsNullOrWhiteSpace($fqdn)) {
        throw "Container app has no ingress FQDN; pass -LiveUrl."
    }
    $baseUrl = "https://$fqdn"
}
Write-Host "Verifying live endpoint $baseUrl (GET /healthz, /version, and sender scripts; no credentials sent)..."
Test-LiveEndpoint -CurlPath $curlPath -BaseUrl $baseUrl -MobileRoot $mobileRoot -GitSha $gitSha -TimeoutSeconds $LiveTimeoutSeconds
Write-Host "Live verification passed: /version matches local mobile/ files and commit $gitSha."

Write-Host "Done: $ContainerApp -> $pinnedImage"
