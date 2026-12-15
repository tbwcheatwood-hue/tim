# Update T.I.M. on Windows from a GitHub Release.
#
#   powershell -ExecutionPolicy Bypass -File scripts\update_windows.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\update_windows.ps1 -CheckOnly
#   powershell -ExecutionPolicy Bypass -File scripts\update_windows.ps1 -Version v1.2.0
#   powershell -ExecutionPolicy Bypass -File scripts\update_windows.ps1 -NoRestart
#
# The script reads the newest GitHub Release, downloads T.I.M.-Setup.exe from it,
# checks the SHA256 checksum from the release (checksum asset, release notes, or
# the asset digest), then runs the installer silently. An installer with no
# checksum, or a checksum that does not match, is never run.
#
# -CheckOnly shows the plan and the latest release. It changes nothing.
# -Version <tag> installs a named release tag instead of the newest release.
# -NoRestart leaves T.I.M. closed after the update.
# -ApiBase points at another GitHub API root. It is for tests only.
param(
    [switch]$CheckOnly,
    [switch]$NoRestart,
    [string]$Version = "",
    [string]$ApiBase = "https://api.github.com/repos/tbwcheatwood-hue/tim"
)

$ErrorActionPreference = "Stop"

$HealthUrl = "http://127.0.0.1:8844/api/health"

function Stop-WithError([string]$Message) {
    [Console]::Error.WriteLine($Message)
    exit 1
}

function Get-LocalVersion([string]$VersionFile) {
    if (-not (Test-Path -LiteralPath $VersionFile)) {
        throw "app\version.py was not found. Run this script from the T.I.M. checkout."
    }
    $line = Select-String -Path $VersionFile -Pattern '^\s*BASE_VERSION\s*=\s*"([^"]+)"' | Select-Object -First 1
    if (-not $line) {
        throw "app\version.py has no BASE_VERSION."
    }
    return $line.Matches[0].Groups[1].Value
}

function Get-GitHubHeaders {
    $headers = @{ "User-Agent" = "T.I.M.-Updater"; "Accept" = "application/vnd.github+json" }
    if ($env:GITHUB_TOKEN) {
        $headers["Authorization"] = "Bearer $($env:GITHUB_TOKEN)"
    }
    return $headers
}

function Get-Release([string]$Base, [string]$Tag) {
    if ($Tag) {
        try {
            return Invoke-RestMethod -Uri "$Base/releases/tags/$Tag" -Headers (Get-GitHubHeaders) -UseBasicParsing -TimeoutSec 15
        }
        catch {
            if ($Tag -notmatch '^v') {
                try {
                    return Invoke-RestMethod -Uri "$Base/releases/tags/v$Tag" -Headers (Get-GitHubHeaders) -UseBasicParsing -TimeoutSec 15
                }
                catch {
                    throw "Release $Tag was not found on GitHub, or GitHub could not be reached."
                }
            }
            throw "Release $Tag was not found on GitHub, or GitHub could not be reached."
        }
    }
    try {
        return Invoke-RestMethod -Uri "$Base/releases/latest" -Headers (Get-GitHubHeaders) -UseBasicParsing -TimeoutSec 15
    }
    catch {
        throw "GitHub could not be reached, or the repository has no releases yet. Check the connection, then try again."
    }
}

function Select-InstallerAsset($Release) {
    $assets = @($Release.assets)
    $installer = $assets | Where-Object { $_.name -match '(?i)setup\.exe$' } | Select-Object -First 1
    if (-not $installer) {
        throw "Release $($Release.tag_name) has no installer (Setup.exe) file. Publish T.I.M.-Setup.exe with the release first."
    }
    return $installer
}

function Select-ChecksumAsset($Release) {
    $assets = @($Release.assets)
    return $assets | Where-Object { $_.name -notmatch '(?i)\.exe$' -and $_.name -match '(?i)(sha256|checksums?)' } | Select-Object -First 1
}

function Find-Sha256ForFile([string]$Text, [string]$FileName) {
    if (-not $Text) {
        return ""
    }
    $lines = @($Text -split "`r?`n" | Where-Object { $_.Trim() })
    foreach ($line in $lines) {
        $trim = $line.Trim()
        if ($trim -match '(?i)^([a-f0-9]{64})\s+\*?(.+?)\s*$') {
            if ($Matches[2].Trim() -eq $FileName) {
                return $Matches[1].ToLowerInvariant()
            }
            continue
        }
        if ($lines.Count -eq 1 -and $trim -match '(?i)^([a-f0-9]{64})$') {
            return $Matches[1].ToLowerInvariant()
        }
        if ($trim -match '(?i)sha256[:\s]+`?([a-f0-9]{64})') {
            return $Matches[1].ToLowerInvariant()
        }
    }
    return ""
}

function Get-ExpectedSha256($Release, [string]$ChecksumText) {
    $installer = Select-InstallerAsset $Release
    $expected = Find-Sha256ForFile $ChecksumText $installer.name
    if (-not $expected) {
        $expected = Find-Sha256ForFile ([string]$Release.body) $installer.name
    }
    if (-not $expected) {
        $digest = ""
        if ($installer.PSObject.Properties.Name -contains "digest") {
            $digest = [string]$installer.digest
        }
        if ($digest -match '(?i)^sha256:([a-f0-9]{64})$') {
            $expected = $Matches[1].ToLowerInvariant()
        }
    }
    if (-not $expected) {
        throw "Release $($Release.tag_name) has no SHA256 checksum for $($installer.name). The installer was not downloaded or run."
    }
    return $expected
}

function Test-Sha256([string]$Path, [string]$Expected) {
    if (-not $Expected -or -not (Test-Path -LiteralPath $Path)) {
        return $false
    }
    $actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $Path).Hash.ToLowerInvariant()
    return ($actual -eq $Expected.ToLowerInvariant())
}

function Save-ReleaseFile([string]$Uri, [string]$Path) {
    Invoke-WebRequest -Uri $Uri -OutFile $Path -UseBasicParsing -Headers @{ "User-Agent" = "T.I.M.-Updater" }
}

function Get-InstallerArguments {
    return "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART"
}

function Wait-TimHealth([int]$Seconds) {
    $deadline = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $deadline) {
        try {
            $response = Invoke-WebRequest -UseBasicParsing -TimeoutSec 3 $HealthUrl
            if ($response.StatusCode -eq 200) {
                return $true
            }
        }
        catch { }
        Start-Sleep -Milliseconds 500
    }
    return $false
}

function Start-TimApp([string]$RootPath) {
    $launcher = Join-Path $PSScriptRoot "tim-launch.ps1"
    if (Test-Path $launcher) {
        & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $launcher
    }
    else {
        $pythonw = Join-Path $RootPath ".venv\Scripts\pythonw.exe"
        if (-not (Test-Path $pythonw)) {
            throw "No .venv\Scripts\pythonw.exe was found, so T.I.M. cannot start."
        }
        Start-Process -FilePath $pythonw -ArgumentList @("-m", "app.desktop") -WorkingDirectory $RootPath
    }
}

# ----- main -----

$Root = Split-Path -Parent $PSScriptRoot
if (-not (Test-Path (Join-Path $Root "app\version.py"))) {
    Stop-WithError "Run this script from the T.I.M. checkout: scripts\update_windows.ps1"
}
Set-Location $Root
$LocalVersion = Get-LocalVersion (Join-Path $Root "app\version.py")

if ($CheckOnly) {
    Write-Output "T.I.M. version: $LocalVersion"
    Write-Output "GitHub releases: $ApiBase"
    Write-Output "Check only. Nothing will change."
    $Wanted = if ($Version) { $Version } else { "the newest release" }
    Write-Output "Plan: find $Wanted, download T.I.M.-Setup.exe, verify its SHA256 checksum, then run it silently."
    try {
        $release = Get-Release $ApiBase $Version
        $tagVersion = ([string]$release.tag_name).TrimStart("v")
        $state = if ($tagVersion -eq $LocalVersion) { "the version already installed" } else { "different from $LocalVersion" }
        Write-Output "Release: $($release.tag_name) ($state)."
        $installer = Select-InstallerAsset $release
        $checksumAsset = Select-ChecksumAsset $release
        $source = "none"
        if ($checksumAsset) {
            $source = $checksumAsset.name
        }
        elseif (Find-Sha256ForFile ([string]$release.body) $installer.name) {
            $source = "release notes"
        }
        else {
            $digest = ""
            if ($installer.PSObject.Properties.Name -contains "digest") { $digest = [string]$installer.digest }
            if ($digest -match '(?i)^sha256:[a-f0-9]{64}$') { $source = "asset digest" }
        }
        Write-Output "Installer: $($installer.name)"
        Write-Output "Checksum source: $source"
        if ($source -eq "none") {
            Write-Output "This release cannot be installed by this script: it has no SHA256 checksum."
        }
    }
    catch {
        Write-Output ("Release check skipped: " + $_.Exception.Message)
    }
    if ($NoRestart) {
        Write-Output "After install: skipped (-NoRestart), T.I.M. stays closed."
    }
    else {
        Write-Output "After install: start T.I.M. with scripts\tim-launch.ps1 and wait for $HealthUrl."
    }
    Write-Output "No files were downloaded or changed."
    exit 0
}

try {
    $release = Get-Release $ApiBase $Version
    $Tag = [string]$release.tag_name
    $TagVersion = $Tag.TrimStart("v")
    Write-Output "T.I.M. is at version $LocalVersion."
    Write-Output "Release: $Tag."
    if (-not $Version) {
        $UpToDate = ($TagVersion -eq $LocalVersion)
        try {
            if ([version]$LocalVersion -ge [version]$TagVersion) {
                $UpToDate = $true
            }
        }
        catch { }
        if ($UpToDate) {
            Write-Output "T.I.M. $LocalVersion is already the latest release."
            exit 0
        }
    }

    $installer = Select-InstallerAsset $release
    $checksumAsset = Select-ChecksumAsset $release
    $Work = Join-Path ([System.IO.Path]::GetTempPath()) ("tim-update-" + (Get-Date -Format "yyyyMMdd-HHmmss"))
    New-Item -ItemType Directory -Path $Work -Force | Out-Null

    $checksumText = ""
    if ($checksumAsset) {
        $checksumPath = Join-Path $Work ([System.IO.Path]::GetFileName($checksumAsset.name))
        Save-ReleaseFile $checksumAsset.browser_download_url $checksumPath
        $checksumText = Get-Content -LiteralPath $checksumPath -Raw -ErrorAction SilentlyContinue
    }
    $expected = Get-ExpectedSha256 $release $checksumText

    $installerName = [System.IO.Path]::GetFileName($installer.name)
    $installerPath = Join-Path $Work $installerName
    Write-Output "Downloading $installerName..."
    Save-ReleaseFile $installer.browser_download_url $installerPath
    if (-not (Test-Sha256 $installerPath $expected)) {
        Remove-Item -LiteralPath $installerPath -Force -ErrorAction SilentlyContinue
        throw "The installer checksum does not match the release. The installer was not run."
    }
    Write-Output "Checksum OK (SHA256)."

    Write-Output "Running the installer silently..."
    $installerArgs = Get-InstallerArguments
    $process = Start-Process -FilePath $installerPath -ArgumentList $installerArgs -Wait -PassThru
    if ($process.ExitCode -ne 0 -and $process.ExitCode -ne 3010) {
        throw "The installer finished with code $($process.ExitCode)."
    }
    Remove-Item -LiteralPath $Work -Recurse -Force -ErrorAction SilentlyContinue
    Write-Output "Installed T.I.M. $TagVersion."

    if ($NoRestart) {
        Write-Output "T.I.M. was not started (-NoRestart). Open it from the Desktop or Start Menu shortcut."
    }
    else {
        Write-Output "Starting T.I.M...."
        Start-TimApp $Root
        if (-not (Wait-TimHealth 45)) {
            throw "T.I.M. did not answer on $HealthUrl after 45 seconds. Open it from the Desktop or Start Menu shortcut and read the log in the data folder."
        }
        Write-Output "T.I.M. is running on $HealthUrl"
    }
}
catch {
    Stop-WithError $_.Exception.Message
}
