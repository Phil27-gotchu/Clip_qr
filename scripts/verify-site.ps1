<#
.SYNOPSIS
    Verify that the web files served by a ClipQR signaling site match a pinned git commit.

.DESCRIPTION
    Downloads /, /check, /app.js, /style.css, /hash.js, /check.js, and /version
    from the target site and compares each file's exact SHA-256 against the raw
    git blob bytes at -Commit (never working-tree line-ending conversions).
    Reproduces server.py's in-memory SRI injection for / (index.html).

.EXAMPLE
    .\scripts\verify-site.ps1
    .\scripts\verify-site.ps1 -Url https://clipqr.example -Commit 86badd8596c03957b33001df49d355c47a80b871
#>
[CmdletBinding()]
param(
    [string]$Url = "https://clipqr-signal.grayfield-3920d90d.centralindia.azurecontainerapps.io",
    [string]$Commit = "86badd8596c03957b33001df49d355c47a80b871",
    [string]$Repo = "Phil27-gotchu/Clip_qr",
    [string]$LocalSourceDir = "",
    [int]$TimeoutSeconds = 45
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

if ($Commit -cnotmatch '^[0-9a-f]{40}$') {
    throw "Commit must be a pinned 40-character lowercase hex SHA (got '$Commit')."
}

$uri = $null
if (-not [System.Uri]::TryCreate($Url, [System.UriKind]::Absolute, [ref]$uri)) {
    throw "Invalid URL: $Url"
}
if ($uri.UserInfo -or $uri.Query -or $uri.Fragment) {
    throw "URL must be a bare origin without credentials, query, or fragment."
}
if ($uri.Scheme -ne "https" -and -not ($uri.Scheme -eq "http" -and $uri.IsLoopback)) {
    throw "URL must use https:// (plain http:// is allowed only for loopback testing)."
}
$baseUrl = $uri.GetLeftPart([System.UriPartial]::Path).TrimEnd("/")

$curlCmd = Get-Command curl.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $curlCmd) {
    $curlCmd = Get-Command curl -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
}
if (-not $curlCmd) {
    throw "curl is required."
}
$curlPath = $curlCmd.Source

function Get-BytesSha256Hex {
    param([Parameter(Mandatory = $true)][byte[]]$Bytes)
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        $hash = $sha.ComputeHash($Bytes)
    } finally {
        $sha.Dispose()
    }
    return ([System.BitConverter]::ToString($hash).Replace("-", "").ToLowerInvariant())
}

function Get-BytesSha256Base64 {
    param([Parameter(Mandatory = $true)][byte[]]$Bytes)
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        $hash = $sha.ComputeHash($Bytes)
    } finally {
        $sha.Dispose()
    }
    return [System.Convert]::ToBase64String($hash)
}

function Download-Bytes {
    param([Parameter(Mandatory = $true)][string]$TargetUrl)
    $tmp = [System.IO.Path]::GetTempFileName()
    try {
        $prev = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            $status = & $curlPath --silent --show-error --fail-with-body --max-time $TimeoutSeconds `
                --noproxy "localhost,127.0.0.1,::1" `
                --header "Cache-Control: no-store" `
                --output $tmp `
                --write-out "%{http_code}" `
                $TargetUrl 2>$null
            $exit = $LASTEXITCODE
        } finally {
            $ErrorActionPreference = $prev
        }
        $code = (@($status) -join "").Trim()
        if ($exit -ne 0 -or $code -ne "200") {
            return [pscustomobject]@{ Ok = $false; Status = $code; Bytes = [byte[]]@() }
        }
        $bytes = [System.IO.File]::ReadAllBytes($tmp)
        return [pscustomobject]@{ Ok = $true; Status = $code; Bytes = $bytes }
    } finally {
        if (Test-Path -LiteralPath $tmp) {
            Remove-Item -LiteralPath $tmp -Force
        }
    }
}

$repoRoot = $null
$useGit = $false
if ([string]::IsNullOrWhiteSpace($LocalSourceDir)) {
    $gitCmd = Get-Command git -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($gitCmd) {
        $prev = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            $candidate = & $gitCmd.Source rev-parse --show-toplevel 2>$null
            if ($LASTEXITCODE -eq 0 -and $candidate) {
                $candidateRoot = (@($candidate) -join "").Trim()
                & $gitCmd.Source -C $candidateRoot cat-file -e "${Commit}^{commit}" 2>$null
                if ($LASTEXITCODE -eq 0) {
                    $repoRoot = $candidateRoot
                    $useGit = $true
                    $gitPath = $gitCmd.Source
                }
            }
        } finally {
            $ErrorActionPreference = $prev
        }
    }
}

function Get-ExpectedFileBytes {
    param([Parameter(Mandatory = $true)][string]$FileName)
    if (-not [string]::IsNullOrWhiteSpace($LocalSourceDir)) {
        $path = Join-Path $LocalSourceDir $FileName
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
            throw "Missing local expected file: $path"
        }
        return [System.IO.File]::ReadAllBytes($path)
    }
    if ($useGit) {
        $tmp = [System.IO.Path]::GetTempFileName()
        try {
            $spec = "${Commit}:mobile/${FileName}"
            $psi = [System.Diagnostics.ProcessStartInfo]::new()
            $psi.FileName = $gitPath
            $psi.Arguments = "-C `"$repoRoot`" show $spec"
            $psi.UseShellExecute = $false
            $psi.RedirectStandardOutput = $true
            $psi.RedirectStandardError = $true
            $proc = [System.Diagnostics.Process]::Start($psi)
            $fs = [System.IO.File]::Create($tmp)
            try {
                $proc.StandardOutput.BaseStream.CopyTo($fs)
            } finally {
                $fs.Dispose()
            }
            $err = $proc.StandardError.ReadToEnd()
            $proc.WaitForExit()
            if ($proc.ExitCode -ne 0) {
                throw "git show $spec failed: $err"
            }
            return [System.IO.File]::ReadAllBytes($tmp)
        } finally {
            if (Test-Path -LiteralPath $tmp) {
                Remove-Item -LiteralPath $tmp -Force
            }
        }
    }
    $rawUrl = "https://raw.githubusercontent.com/$Repo/$Commit/mobile/$FileName"
    $dl = Download-Bytes -TargetUrl $rawUrl
    if (-not $dl.Ok) {
        throw "Could not download reference file $rawUrl (HTTP $($dl.Status))."
    }
    return $dl.Bytes
}

$files = @(
    @{ Name = "index.html"; Route = "/" },
    @{ Name = "check.html"; Route = "/check" },
    @{ Name = "app.js";     Route = "/app.js" },
    @{ Name = "style.css";  Route = "/style.css" },
    @{ Name = "hash.js";    Route = "/hash.js" },
    @{ Name = "check.js";   Route = "/check.js" }
)
$expectedSet = @($files | ForEach-Object { $_.Name })

Write-Host "Target: $baseUrl"
Write-Host "Pinned commit: $Commit"
if (-not [string]::IsNullOrWhiteSpace($LocalSourceDir)) {
    Write-Host "Reference source: local directory ($LocalSourceDir)"
} elseif ($useGit) {
    Write-Host "Reference source: local git object database"
} else {
    Write-Host "Reference source: https://raw.githubusercontent.com/$Repo/$Commit/mobile/"
}
Write-Host ""

$expectedRaw = @{}
$expectedHashes = @{}
foreach ($item in $files) {
    $name = $item.Name
    $bytes = Get-ExpectedFileBytes -FileName $name
    $expectedRaw[$name] = $bytes
    $expectedHashes[$name] = Get-BytesSha256Hex -Bytes $bytes
}

# Reproduce server.py's in-memory SRI injection for / (index.html).
$utf8NoBom = [System.Text.UTF8Encoding]::new($false)
$indexText = $utf8NoBom.GetString($expectedRaw["index.html"]).Replace("`r`n", "`n").Replace("`r", "`n")
foreach ($script in @("app.js", "hash.js")) {
    $b64 = Get-BytesSha256Base64 -Bytes $expectedRaw[$script]
    $src = "src=`"/$script`""
    $indexText = $indexText.Replace($src, "$src integrity=`"sha256-$b64`"")
}
$expectedServedIndexBytes = $utf8NoBom.GetBytes($indexText)
$expectedServedIndexHash = Get-BytesSha256Hex -Bytes $expectedServedIndexBytes

$failures = 0

foreach ($item in $files) {
    $name = $item.Name
    $route = $item.Route
    $target = "$baseUrl$route"
    $dl = Download-Bytes -TargetUrl $target
    if (-not $dl.Ok) {
        Write-Host ("MISSING   {0,-12} ({1}) HTTP {2}" -f $route, $name, $dl.Status)
        $failures++
        continue
    }
    $actualHash = Get-BytesSha256Hex -Bytes $dl.Bytes
    $expHash = if ($name -eq "index.html") { $expectedServedIndexHash } else { $expectedHashes[$name] }
    $note = if ($name -eq "index.html") { " (with SRI attributes)" } else { "" }
    if ($actualHash -ceq $expHash) {
        Write-Host ("MATCH     {0,-12} ({1}){2} {3}" -f $route, $name, $note, $actualHash)
    } else {
        Write-Host ("MISMATCH  {0,-12} ({1}){2}" -f $route, $name, $note)
        Write-Host ("          expected: {0}" -f $expHash)
        Write-Host ("          actual:   {0}" -f $actualHash)
        $failures++
    }
}

Write-Host ""
Write-Host "Checking /version (self-reported by the server):"
$verDl = Download-Bytes -TargetUrl "$baseUrl/version"
if (-not $verDl.Ok) {
    Write-Host ("MISSING   /version HTTP {0}" -f $verDl.Status)
    $failures++
} else {
    try {
        $verJson = $utf8NoBom.GetString($verDl.Bytes) | ConvertFrom-Json -ErrorAction Stop
    } catch {
        Write-Host "MISMATCH  /version invalid JSON"
        $failures++
        $verJson = $null
    }
    if ($null -ne $verJson) {
        $protoProp = $verJson.PSObject.Properties["proto"]
        $buildProp = $verJson.PSObject.Properties["build"]
        $filesProp = $verJson.PSObject.Properties["files"]
        if ($null -eq $protoProp -or $protoProp.Value -ne 2) {
            Write-Host "MISMATCH  /version proto is not 2"
            $failures++
        } else {
            Write-Host "MATCH     /version proto = 2"
        }
        if ($null -eq $buildProp -or $buildProp.Value -cne $Commit) {
            $gotBuild = if ($null -eq $buildProp) { "<missing>" } else { [string]$buildProp.Value }
            Write-Host "MISMATCH  /version build expected=$Commit actual=$gotBuild"
            $failures++
        } else {
            Write-Host "MATCH     /version build = $Commit"
        }
        if ($null -eq $filesProp -or $filesProp.Value -isnot [System.Management.Automation.PSCustomObject]) {
            Write-Host "MISMATCH  /version files object missing or invalid"
            $failures++
        } else {
            $reportedNames = @($filesProp.Value.PSObject.Properties | ForEach-Object { [string]$_.Name })
            foreach ($name in $expectedSet) {
                if ($reportedNames -notcontains $name) {
                    Write-Host "MISSING   /version files.$name"
                    $failures++
                    continue
                }
                $reportedHash = ([string]$filesProp.Value.PSObject.Properties[$name].Value).ToLowerInvariant()
                if ($reportedHash -ceq $expectedHashes[$name]) {
                    Write-Host ("MATCH     /version files.{0,-10} {1}" -f $name, $reportedHash)
                } else {
                    Write-Host ("MISMATCH  /version files.{0,-10} expected={1} actual={2}" -f $name, $expectedHashes[$name], $reportedHash)
                    $failures++
                }
            }
            foreach ($name in $reportedNames) {
                if ($expectedSet -notcontains $name) {
                    Write-Host "UNEXPECTED /version files.$name"
                    $failures++
                }
            }
        }
    }
}

Write-Host ""
if ($failures -gt 0) {
    Write-Host "FAILED: $failures check(s) did not match."
    exit 1
}

Write-Host "PASSED: all served web files and /version entries match commit $Commit."
Write-Host "Note: this only covers the bytes received during this check. It does not prove"
Write-Host "what server code is running or that other visitors receive the same files."
exit 0
